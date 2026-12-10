"""Bounded, read-only in-sandbox test/lint/HTTP-probe/exec runner for ready development containers."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from modules.agent_runtime.source_context import safe_context_text
from packages.contracts.p1.development_environment import WorkspaceDevelopmentEnvironmentSpec
from packages.contracts.p1.project_descriptor import (
    DESCRIPTOR_FILENAME,
    REFERENCE_NOTES_DESCRIPTOR,
    ProjectDescriptor,
    parse_project_descriptor_bytes,
)
from packages.contracts.p1.workspace_git import content_digest
from packages.contracts.p2.workspace_sandbox import (
    SandboxExec,
    WorkspaceHttpProbe,
    WorkspaceRunLint,
    WorkspaceRunTest,
)

from .toolchain import ProbeFailure
from .workspace_checks import SYNTAX_CHECK
from .workspace_development_journal import WorkspaceDevelopmentJournal
from .workspace_development_source import observe_workspace_source


MAX_OUTPUT_CHARS = 8192
MAX_HTTP_RESPONSE_BYTES = 8192
_BARE_TOKEN = re.compile(r"\b(?:sk-[A-Za-z0-9_-]{16,}|gh[pou]_[A-Za-z0-9]{20,}|Bearer\s+[A-Za-z0-9._~+/=-]{16,})")

_TIMED_EXEC_SCRIPT = r'''import json, os, signal, subprocess, sys
timeout_s = float(sys.argv[1])
marker = sys.argv[2]
argv = json.loads(sys.argv[3])
proc = subprocess.Popen(argv, start_new_session=True)
try:
    sys.exit(proc.wait(timeout=timeout_s))
except subprocess.TimeoutExpired:
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except OSError:
        pass
    try:
        proc.wait(timeout=1.0)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            pass
        proc.wait()
    sys.stderr.write("\n" + marker + "\n")
    sys.stderr.flush()
    sys.exit(124)
'''

_HTTP_PROBE_SCRIPT = r'''import json, sys, urllib.error, urllib.request
payload = json.loads(sys.argv[1])
url = f"http://{payload['host']}:{payload['port']}{payload['path']}"
data = payload["body"].encode("utf-8") if payload.get("body") is not None else None
headers = dict(payload.get("headers") or {})
if data is not None and "content-type" not in {k.lower() for k in headers}:
    headers["Content-Type"] = "application/json" if payload.get("is_json") else "text/plain; charset=utf-8"
class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, hdrs, newurl):
        return None
opener = urllib.request.build_opener(_NoRedirect)
req = urllib.request.Request(url, data=data, headers=headers, method=payload["method"])
blocked = {"set-cookie", "authorization", "www-authenticate"}
try:
    with opener.open(req, timeout=payload["timeout"]) as resp:
        raw = resp.read(8193)
        hdrs = {k: v[:256] for k, v in resp.headers.items() if k.lower() not in blocked}
        out = {"status_code": resp.status, "headers": hdrs, "body": raw[:8192].decode("utf-8", errors="replace"),
               "truncated": len(raw) > 8192}
except urllib.error.HTTPError as err:
    raw = err.read(8193)
    hdrs = {k: v[:256] for k, v in err.headers.items() if k.lower() not in blocked}
    out = {"status_code": err.code, "headers": hdrs, "body": raw[:8192].decode("utf-8", errors="replace"),
           "truncated": len(raw) > 8192}
print(json.dumps(out, ensure_ascii=True, sort_keys=True))
'''


def _truncate_text(raw: str | None) -> tuple[str, bool]:
    if not raw:
        return "", False
    cleaned = _BARE_TOKEN.sub("[REDACTED]", safe_context_text(raw))
    if len(cleaned) <= MAX_OUTPUT_CHARS:
        return cleaned, False
    head = MAX_OUTPUT_CHARS // 2
    tail = MAX_OUTPUT_CHARS - head - 32
    return cleaned[:head] + "\n...[truncated]...\n" + cleaned[-tail:], True


def _container_workdir(rel_dir: str) -> str:
    if not rel_dir or rel_dir == ".":
        return "/workspace"
    return "/workspace/" + rel_dir.strip("/")


def load_descriptor_for_storage(storage, binding) -> ProjectDescriptor:
    from .workspace_development_inputs import workspace_storage_id

    candidate = Path(storage.workspace_root) / workspace_storage_id(binding) / "files" / DESCRIPTOR_FILENAME
    if not candidate.is_file() or candidate.is_symlink():
        return REFERENCE_NOTES_DESCRIPTOR
    try:
        return parse_project_descriptor_bytes(candidate.read_bytes())
    except (OSError, ValueError):
        raise ProbeFailure("workspace_project_descriptor_invalid") from None


def resolve_test_argv(query: WorkspaceRunTest, descriptor: ProjectDescriptor) -> tuple[str, tuple[str, ...], int]:
    suite = next((item for item in descriptor.test_suites if item.suite_id == query.suite_id), None)
    if suite is None:
        raise ProbeFailure("workspace_test_suite_not_declared")
    target = query.target_path or suite.default_target
    if suite.allowed_path_prefix and target != "." and not (
        target == suite.allowed_path_prefix or target.startswith(suite.allowed_path_prefix + "/")
        or (suite.working_dir == suite.allowed_path_prefix and not target.startswith("/"))
    ):
        raise ProbeFailure("workspace_test_target_out_of_scope")
    if suite.working_dir != "." and target.startswith(suite.working_dir + "/"):
        target = target[len(suite.working_dir) + 1:]
    timeout = min(query.timeout_seconds, suite.timeout_seconds)
    if suite.runner == "pytest":
        argv = [
            "/environment/bin/python", "-B", "-E", "-s", "-m", "pytest",
            "-p", "no:cacheprovider", "-o", "cache_dir=/tmp/.pytest_cache",
            "-q", target,
        ]
        if query.filter_expr:
            argv.extend(["-k", query.filter_expr])
    elif suite.runner == "python_unittest":
        is_dir_target = (
            target == "."
            or (not target.endswith(".py") and ("/" in target or "." not in target))
        )
        if is_dir_target:
            argv = ["/environment/bin/python", "-B", "-E", "-s", "-m", "unittest", "discover", "-s", target]
        else:
            argv = ["/environment/bin/python", "-B", "-E", "-s", "-m", "unittest", target]
        if query.filter_expr:
            argv.extend(["-k", query.filter_expr])
    elif suite.runner == "vitest":
        argv = ["npx", "vitest", "run", target]
        if query.filter_expr:
            argv.extend(["-t", query.filter_expr])
    else:
        argv = ["npm", "test", "--", target]
    return _container_workdir(suite.working_dir), tuple(argv), timeout


def resolve_lint_argv(query: WorkspaceRunLint, descriptor: ProjectDescriptor) -> tuple[str, tuple[str, ...], int]:
    target = next((item for item in descriptor.lint_targets if item.target_id == query.target_id), None)
    if target is None:
        raise ProbeFailure("workspace_lint_target_not_declared")
    timeout = min(query.timeout_seconds, target.timeout_seconds)
    paths = query.paths or target.paths or (".",)
    normalized = tuple(
        item[len(target.working_dir) + 1:] if target.working_dir != "." and item.startswith(target.working_dir + "/") else item
        for item in paths
    )
    if target.runner == "python_syntax":
        return "/workspace", ("/environment/bin/python", "-B", "-I", "-c", SYNTAX_CHECK), timeout
    if target.runner == "ruff":
        return _container_workdir(target.working_dir), ("/environment/bin/python", "-B", "-E", "-s", "-m", "ruff", "check", *normalized), timeout
    if target.runner == "mypy":
        return _container_workdir(target.working_dir), ("/environment/bin/python", "-B", "-E", "-s", "-m", "mypy", *normalized), timeout
    if target.runner == "tsc":
        return _container_workdir(target.working_dir), ("npx", "tsc", "--noEmit"), timeout
    return _container_workdir(target.working_dir), ("npx", "eslint", *normalized), timeout


def validate_http_probe(query: WorkspaceHttpProbe, descriptor: ProjectDescriptor) -> dict:
    service = next((item for item in descriptor.http_probe_services if item.service == query.service), None)
    if service is None:
        raise ProbeFailure("workspace_http_probe_service_not_declared")
    if query.method not in service.allowed_methods:
        raise ProbeFailure("workspace_http_probe_method_not_allowed")
    body = json.dumps(query.body_json, ensure_ascii=False) if query.body_json is not None else query.body_text
    if body is not None and len(body.encode("utf-8")) > 16384:
        raise ProbeFailure("workspace_http_probe_body_too_large")
    return {
        "host": service.host,
        "port": service.port,
        "method": query.method,
        "path": query.path,
        "headers": dict(query.headers),
        "body": body,
        "is_json": query.body_json is not None,
        "timeout": query.timeout_seconds,
    }


def resolve_sandbox_argv(query: SandboxExec, descriptor: ProjectDescriptor) -> tuple[str, tuple[str, ...], int]:
    if not descriptor.sandbox_exec_enabled:
        raise ProbeFailure("sandbox_exec_disabled_by_project_descriptor")
    exe = query.argv[0]
    rest = query.argv[1:]
    if exe in {"python", "python3"}:
        resolved = ("/environment/bin/python", "-B", "-E", "-s", *rest)
    elif exe == "pytest":
        resolved = (
            "/environment/bin/python", "-B", "-E", "-s", "-m", "pytest",
            "-p", "no:cacheprovider", "-o", "cache_dir=/tmp/.pytest_cache", *rest,
        )
    elif exe in {"ruff", "mypy", "alembic"}:
        resolved = ("/environment/bin/python", "-B", "-E", "-s", "-m", exe, *rest)
    else:
        resolved = query.argv
    return _container_workdir(query.working_dir), resolved, query.timeout_seconds


def _exec_in_ready_container(controller, spec, query, *, tool_name: str, prepare_fn):
    with controller._storage() as storage:
        controller._check_storage(storage)
        with WorkspaceDevelopmentJournal(storage).environment(query.environment_id) as session:
            environment = session.read_environment()
            if (environment is None or environment.get("state") != "ready"
                    or environment.get("binding") != spec.binding.model_dump(mode="json")):
                raise ProbeFailure("workspace_check_environment_not_ready")
            prepare_id = environment.get("prepare_operation_id")
            environment_spec = WorkspaceDevelopmentEnvironmentSpec.model_validate(environment["spec"])
        readers = [reader for reader in controller.registered_readers(spec.binding)
                   if reader.operation_id == prepare_id]
        if len(readers) != 1:
            raise ProbeFailure("workspace_check_backend_unavailable")
        source = observe_workspace_source(storage, spec.binding)
        if source.manifest_digest != query.expected_manifest_digest:
            raise ProbeFailure("workspace_check_source_stale")
        descriptor = load_descriptor_for_storage(storage, spec.binding)
        workdir, argv, timeout = prepare_fn(query, descriptor)
        started_at = datetime.now(UTC).isoformat()
        runtime = controller._runtime(environment_spec, prepare_id)
        runtime._open_runtime_directories(storage, create=False)
        client = runtime._make_client(create=False)
        timeout_marker = f"__cloudhelm_sandbox_timeout_{uuid4().hex}__"
        supervised_argv = (
            "/environment/bin/python", "-B", "-I", "-c", _TIMED_EXEC_SCRIPT,
            str(timeout), timeout_marker, json.dumps(list(argv), ensure_ascii=True),
        )
        timed_out = False
        try:
            process = client.run(
                "exec", "-w", workdir, readers[0].container_id, *supervised_argv,
                timeout=timeout + 5, required=False,
            )
        except ProbeFailure as error:
            if error.category != "probe_docker_command_timeout":
                raise
            process = None
            timed_out = True
        after = observe_workspace_source(storage, spec.binding)
        if after.manifest_digest != source.manifest_digest:
            raise ProbeFailure("workspace_check_source_changed")
        raw_stdout = None if process is None else process.stdout
        raw_stderr = None if process is None else process.stderr
        if process is not None and process.returncode == 124 and raw_stderr and timeout_marker in raw_stderr:
            timed_out = True
            raw_stderr = raw_stderr.replace(timeout_marker, "").rstrip("\n")
        exit_code = None if (process is None or timed_out) else process.returncode
        stdout_text, stdout_truncated = _truncate_text(raw_stdout)
        stderr_text, stderr_truncated = _truncate_text(raw_stderr)
        diagnostic_hint = None
        if exit_code not in (None, 0):
            combined_err = (stderr_text + "\n" + stdout_text).lower()
            if exit_code == 127 or "executable file not found" in combined_err or "not found in $path" in combined_err:
                diagnostic_hint = (
                    "Requested executable is not installed in this isolated development container. "
                    "Use an installed tool (e.g. workspace_check, backend.syntax, python -m unittest, or workspace_http_probe) "
                    "or declare a matching offline container profile."
                )
            elif "no module named" in combined_err:
                diagnostic_hint = (
                    "Requested Python module is not installed in the container's offline environment. "
                    "Check workspace_dependency_plan or use standard-library unittest / workspace_check."
                )
        result = {
            "status": "passed" if exit_code == 0 else ("unknown" if timed_out else "failed"),
            "tool": tool_name,
            "evidence_scope": "developer_self_check_only",
            "binding": spec.binding.model_dump(mode="json"),
            "source_manifest_digest": source.manifest_digest,
            "environment_id": query.environment_id,
            "container_id": readers[0].container_id,
            "working_dir": workdir,
            "exit_code": exit_code,
            "timed_out": timed_out,
            "stdout": stdout_text,
            "stderr": stderr_text,
            "stdout_truncated": stdout_truncated,
            "stderr_truncated": stderr_truncated,
            "started_at": started_at,
            "finished_at": datetime.now(UTC).isoformat(),
            **({"diagnostic_hint": diagnostic_hint} if diagnostic_hint is not None else {}),
        }
        return _seal_sandbox_evidence(result)


def _seal_sandbox_evidence(result: dict) -> dict:
    payload = {k: v for k, v in result.items() if k != "evidence_digest"}
    encoded = json.dumps(payload, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode("ascii")
    result["evidence_digest"] = content_digest(encoded)
    return result


def run_workspace_sandbox_tool(controller, spec, name: str, query) -> dict:
    """Execute one bounded, read-only developer tool inside the isolated sandbox container."""
    if name == "workspace.run_test":
        return _exec_in_ready_container(controller, spec, query, tool_name=name, prepare_fn=resolve_test_argv)
    if name == "workspace.run_lint":
        return _exec_in_ready_container(controller, spec, query, tool_name=name, prepare_fn=resolve_lint_argv)
    if name == "sandbox.exec":
        return _exec_in_ready_container(controller, spec, query, tool_name=name, prepare_fn=resolve_sandbox_argv)
    if name == "workspace.http_probe":
        def _prepare_probe(probe_query: WorkspaceHttpProbe, descriptor: ProjectDescriptor):
            payload = validate_http_probe(probe_query, descriptor)
            encoded_payload = json.dumps(payload, ensure_ascii=True, sort_keys=True)
            return (
                "/workspace",
                ("/environment/bin/python", "-B", "-I", "-c", _HTTP_PROBE_SCRIPT, encoded_payload),
                probe_query.timeout_seconds + 2,
            )

        raw = _exec_in_ready_container(controller, spec, query, tool_name=name, prepare_fn=_prepare_probe)
        if raw["exit_code"] == 0 and raw["stdout"]:
            try:
                parsed = json.loads(raw["stdout"])
                raw["http_status"] = parsed.get("status_code")
                raw["response_headers"] = parsed.get("headers") or {}
                body_text, body_truncated = _truncate_text(parsed.get("body"))
                raw["response_body"] = body_text
                raw["response_truncated"] = bool(parsed.get("truncated")) or body_truncated
                raw["stdout"] = ""
                raw["stdout_truncated"] = False
            except ValueError:
                raw["status"] = "unknown"
            return _seal_sandbox_evidence(raw)
        return raw
    raise ProbeFailure("workspace_sandbox_tool_unknown")
