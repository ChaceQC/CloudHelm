"""通用开发环境沙箱测试、Lint、HTTP 探测与直接命令执行器。"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from pathlib import Path

from modules.agent_runtime.source_context import safe_context_text
from packages.contracts.p1.development_environment import WorkspaceDevelopmentEnvironmentSpec
from packages.contracts.p1.project_descriptor import (
    DESCRIPTOR_FILENAME,
    ProjectDescriptor,
    parse_project_descriptor_bytes,
)
from packages.contracts.p1.workspace_git import content_digest
from packages.contracts.p2.workspace_sandbox import (
    SandboxExec,
    WorkspaceHttpProbe,
    WorkspaceRunLint,
    WorkspaceRunTest,
    validate_sandbox_argv,
)

from .toolchain import ProbeFailure
from .workspace_development_journal import WorkspaceDevelopmentJournal
from .workspace_development_probe import probe_service_http
from .workspace_development_source import observe_workspace_source

MAX_OUTPUT_CHARS = 8192
_BARE_TOKEN = re.compile(r"\b(?:sk-[A-Za-z0-9_-]{16,}|gh[pou]_[A-Za-z0-9]{20,}|Bearer\s+[A-Za-z0-9._~+/=-]{16,})")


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
        raise ProbeFailure("project_descriptor_required")
    try:
        return parse_project_descriptor_bytes(candidate.read_bytes())
    except (OSError, ValueError):
        raise ProbeFailure("workspace_project_descriptor_invalid") from None


def _relative_to_workdir(path: str, working_dir: str) -> str:
    if working_dir != "." and path.startswith(working_dir + "/"):
        return path[len(working_dir) + 1:]
    return path


def _target_in_scope(target: str, working_dir: str, allowed_paths: tuple[str, ...]) -> bool:
    if not allowed_paths or target == ".":
        return True
    candidates = [target]
    if working_dir != "." and not target.startswith(working_dir + "/") and target != working_dir:
        candidates.append(f"{working_dir}/{target}")
    return any(
        candidate == prefix or candidate.startswith(prefix + "/")
        for candidate in candidates
        for prefix in allowed_paths
    )


def resolve_test_argv(
    query: WorkspaceRunTest,
    descriptor: ProjectDescriptor,
) -> tuple[str | None, str, tuple[str, ...], int]:
    """按 ProjectCommandSpec 解析测试目标服务、工作目录、完整命令和超时。"""
    spec = next((item for item in descriptor.test_commands() if item.id == query.suite_id), None)
    if spec is None:
        raise ProbeFailure("workspace_test_suite_not_declared")
    target_service = query.service or spec.service
    timeout = min(query.timeout_seconds, spec.timeout_seconds)
    argv = list(spec.command)
    if query.target_path is not None:
        if not _target_in_scope(query.target_path, spec.working_dir, spec.paths):
            raise ProbeFailure("workspace_test_target_out_of_scope")
        argv.append(_relative_to_workdir(query.target_path, spec.working_dir))
    elif spec.paths:
        for raw_path in spec.paths:
            rel_path = _relative_to_workdir(raw_path, spec.working_dir)
            if rel_path not in spec.command:
                argv.append(rel_path)
    if query.filter_expr:
        if "vitest" in spec.command or "jest" in spec.command:
            argv.extend(["-t", query.filter_expr])
        elif spec.command[0] == "go" and len(spec.command) > 1 and spec.command[1] == "test":
            argv.extend(["-run", query.filter_expr])
        elif spec.command[0] == "cargo":
            argv.append(query.filter_expr)
        else:
            argv.extend(["-k", query.filter_expr])
    return target_service, _container_workdir(spec.working_dir), tuple(argv), timeout


def resolve_lint_argv(
    query: WorkspaceRunLint,
    descriptor: ProjectDescriptor,
) -> tuple[str | None, str, tuple[str, ...], int]:
    """按 ProjectCommandSpec 解析静态检查目标服务、工作目录、完整命令和超时。"""
    spec = next((item for item in descriptor.lint_commands() if item.id == query.target_id), None)
    if spec is None:
        raise ProbeFailure("workspace_lint_target_not_declared")
    target_service = query.service or spec.service
    timeout = min(query.timeout_seconds, spec.timeout_seconds)
    raw_paths = query.paths or spec.paths
    normalized = tuple(_relative_to_workdir(item, spec.working_dir) for item in raw_paths)
    argv = list(spec.command)
    if query.paths:
        argv.extend(normalized)
    elif normalized:
        for rel_path in normalized:
            if rel_path not in spec.command:
                argv.append(rel_path)
    return target_service, _container_workdir(spec.working_dir), tuple(argv), timeout


def resolve_sandbox_argv(
    query: SandboxExec,
    descriptor: ProjectDescriptor,
) -> tuple[str | None, str, tuple[str, ...], int]:
    if not descriptor.effective_sandbox_enabled():
        raise ProbeFailure("sandbox_exec_disabled_by_project_descriptor")
    try:
        argv = validate_sandbox_argv(query.argv, extra_executables=descriptor.allowed_executables())
    except ValueError as error:
        raise ProbeFailure(str(error)) from None
    return query.service, _container_workdir(query.working_dir), argv, query.timeout_seconds


def validate_http_probe(query: WorkspaceHttpProbe, descriptor: ProjectDescriptor) -> dict:
    declared = next((item for item in descriptor.http_probe_services() if item.service == query.service), None)
    if declared is not None:
        if query.method not in declared.allowed_methods:
            raise ProbeFailure("workspace_http_probe_method_not_allowed")
        host, port = declared.host, declared.port
    elif query.service in descriptor.services:
        svc = descriptor.services[query.service]
        port = svc.healthcheck.port or (svc.ports[0] if svc.ports else None)
        if port is None:
            raise ProbeFailure("workspace_http_probe_port_not_declared")
        host = query.service
    else:
        raise ProbeFailure("workspace_http_probe_service_not_declared")
    body = json.dumps(query.body_json, ensure_ascii=False) if query.body_json is not None else query.body_text
    if body is not None and len(body.encode("utf-8")) > 16384:
        raise ProbeFailure("workspace_http_probe_body_too_large")
    return {
        "service": query.service,
        "host": host,
        "port": port,
        "method": query.method,
        "path": query.path,
        "headers": dict(query.headers),
        "body": body,
        "is_json": query.body_json is not None,
        "timeout": query.timeout_seconds,
    }


def _select_container(
    containers: dict[str, dict],
    target_service: str | None,
    descriptor: ProjectDescriptor,
    environment_spec: WorkspaceDevelopmentEnvironmentSpec,
) -> tuple[str, dict]:
    if target_service is not None:
        selected = containers.get(target_service)
        if selected is None or not selected.get("running"):
            raise ProbeFailure("workspace_sandbox_service_not_available")
        return target_service, selected
    preferred: list[str] = []
    entry = descriptor.effective_entry_service()
    if entry:
        preferred.append(entry)
    preferred.extend(environment_spec.services)
    for name in preferred:
        info = containers.get(name)
        if info is not None and info.get("running") and info.get("mount_workspace"):
            return name, info
    for name, info in sorted(containers.items()):
        if info.get("running") and info.get("mount_workspace"):
            return name, info
    for name, info in sorted(containers.items()):
        if info.get("running"):
            return name, info
    raise ProbeFailure("workspace_check_container_unavailable")


def _seal_sandbox_evidence(result: dict) -> dict:
    payload = {k: v for k, v in result.items() if k != "evidence_digest"}
    encoded = json.dumps(payload, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode("ascii")
    result["evidence_digest"] = content_digest(encoded)
    return result


def _exec_in_ready_container(controller, spec, query, *, tool_name: str, prepare_fn):
    with controller._storage() as storage:
        controller._check_storage(storage)
        with WorkspaceDevelopmentJournal(storage).environment(query.environment_id) as session:
            environment = session.read_environment()
            if (
                environment is None
                or environment.get("state") != "ready"
                or environment.get("binding") != spec.binding.model_dump(mode="json")
            ):
                raise ProbeFailure("workspace_check_environment_not_ready")
            prepare_id = environment.get("prepare_operation_id")
            environment_spec = WorkspaceDevelopmentEnvironmentSpec.model_validate(environment["spec"])
        source = observe_workspace_source(storage, spec.binding)
        if source.manifest_digest != query.expected_manifest_digest:
            raise ProbeFailure("workspace_check_source_stale")
        descriptor = load_descriptor_for_storage(storage, spec.binding)
        target_service, workdir, argv, timeout = prepare_fn(query, descriptor)
        containers = controller.service_containers(spec.binding, query.environment_id)
        service_name, target = _select_container(containers, target_service, descriptor, environment_spec)
        started_at = datetime.now(UTC).isoformat()
        runtime = controller._runtime(environment_spec, prepare_id)
        runtime._open_runtime_directories(storage, create=False)
        client = runtime._make_client(create=False)
        timed_out = False
        try:
            process = client.run(
                "exec", "-w", workdir, target["container_id"], *argv,
                timeout=timeout, required=False,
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
        exit_code = None if (process is None or timed_out) else process.returncode
        stdout_text, stdout_truncated = _truncate_text(raw_stdout)
        stderr_text, stderr_truncated = _truncate_text(raw_stderr)
        diagnostic_hint = None
        if exit_code not in (None, 0):
            combined_err = (stderr_text + "\n" + stdout_text).lower()
            if exit_code == 127 or "executable file not found" in combined_err or "not found in $path" in combined_err:
                diagnostic_hint = (
                    f"目标容器 {service_name} 中未安装命令 {argv[0]}，请检查 cloudhelm.project.json 的 dev_environment.image 或 service 配置。"
                )
        result = {
            "status": "passed" if exit_code == 0 else ("unknown" if timed_out else "failed"),
            "tool": tool_name,
            "evidence_scope": "developer_self_check_only",
            "binding": spec.binding.model_dump(mode="json"),
            "source_manifest_digest": source.manifest_digest,
            "environment_id": query.environment_id,
            "service": service_name,
            "container_id": target["container_id"],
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


def _run_host_http_probe(controller, spec, query: WorkspaceHttpProbe) -> dict:
    """从 Runner 宿主机侧直连目标服务容器 IP + 端口发起 HTTP 探测，不依赖容器内 Python。"""
    with controller._storage() as storage:
        controller._check_storage(storage)
        with WorkspaceDevelopmentJournal(storage).environment(query.environment_id) as session:
            environment = session.read_environment()
            if (
                environment is None
                or environment.get("state") != "ready"
                or environment.get("binding") != spec.binding.model_dump(mode="json")
            ):
                raise ProbeFailure("workspace_check_environment_not_ready")
        source = observe_workspace_source(storage, spec.binding)
        if source.manifest_digest != query.expected_manifest_digest:
            raise ProbeFailure("workspace_check_source_stale")
        descriptor = load_descriptor_for_storage(storage, spec.binding)
        probe_spec = validate_http_probe(query, descriptor)
        containers = controller.service_containers(spec.binding, query.environment_id)
        target = containers.get(query.service)
        if target is None or not target.get("running") or not target.get("ip_address"):
            raise ProbeFailure("workspace_http_probe_service_unavailable")

        started_at = datetime.now(UTC).isoformat()
        headers = dict(probe_spec["headers"])
        body_bytes = probe_spec["body"].encode("utf-8") if probe_spec["body"] is not None else None
        if body_bytes is not None and "content-type" not in {k.lower() for k in headers}:
            headers["Content-Type"] = "application/json" if probe_spec["is_json"] else "text/plain; charset=utf-8"

        timed_out = False
        probe_out = None
        err_text = ""
        try:
            probe_out = probe_service_http(
                target["ip_address"],
                probe_spec["port"],
                probe_spec["path"],
                method=probe_spec["method"],
                headers=headers,
                body=body_bytes,
                timeout=float(probe_spec["timeout"]),
            )
        except ProbeFailure as error:
            err_text = error.category
            timed_out = "timeout" in error.category

        after = observe_workspace_source(storage, spec.binding)
        if after.manifest_digest != source.manifest_digest:
            raise ProbeFailure("workspace_check_source_changed")

        if probe_out is not None:
            body_text, body_truncated = _truncate_text(probe_out.get("body"))
            result = {
                "status": "passed",
                "tool": "workspace.http_probe",
                "evidence_scope": "developer_self_check_only",
                "binding": spec.binding.model_dump(mode="json"),
                "source_manifest_digest": source.manifest_digest,
                "environment_id": query.environment_id,
                "service": query.service,
                "container_id": target["container_id"],
                "working_dir": "/workspace",
                "exit_code": 0,
                "timed_out": False,
                "http_status": probe_out["status_code"],
                "response_headers": probe_out["headers"],
                "response_body": body_text,
                "response_truncated": bool(probe_out["truncated"]) or body_truncated,
                "stdout": "",
                "stderr": "",
                "stdout_truncated": False,
                "stderr_truncated": False,
                "started_at": started_at,
                "finished_at": datetime.now(UTC).isoformat(),
            }
        else:
            result = {
                "status": "unknown" if timed_out else "failed",
                "tool": "workspace.http_probe",
                "evidence_scope": "developer_self_check_only",
                "binding": spec.binding.model_dump(mode="json"),
                "source_manifest_digest": source.manifest_digest,
                "environment_id": query.environment_id,
                "service": query.service,
                "container_id": target["container_id"],
                "working_dir": "/workspace",
                "exit_code": None if timed_out else 1,
                "timed_out": timed_out,
                "stdout": "",
                "stderr": err_text,
                "stdout_truncated": False,
                "stderr_truncated": False,
                "started_at": started_at,
                "finished_at": datetime.now(UTC).isoformat(),
            }
        return _seal_sandbox_evidence(result)


def run_workspace_sandbox_tool(controller, spec, name: str, query) -> dict:
    """在指定服务的隔离开发容器内执行测试、Lint、HTTP 探测或允许列表命令。"""
    if name == "workspace.run_test":
        return _exec_in_ready_container(controller, spec, query, tool_name=name, prepare_fn=resolve_test_argv)
    if name == "workspace.run_lint":
        return _exec_in_ready_container(controller, spec, query, tool_name=name, prepare_fn=resolve_lint_argv)
    if name == "sandbox.exec":
        return _exec_in_ready_container(controller, spec, query, tool_name=name, prepare_fn=resolve_sandbox_argv)
    if name == "workspace.http_probe":
        return _run_host_http_probe(controller, spec, query)
    raise ProbeFailure("workspace_sandbox_tool_unknown")
