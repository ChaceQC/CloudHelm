"""通用开发环境沙箱测试、Lint、HTTP 探测与直接命令执行器。"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from pathlib import Path

from modules.common.text_safety import safe_context_text
from packages.contracts.agent.workspace_sandbox import (
    SandboxCommandError,
    SandboxExec,
    WorkspaceHttpProbe,
    WorkspaceRunLint,
    WorkspaceRunTest,
    validate_sandbox_argv,
)
from packages.contracts.projects.descriptor import (
    DESCRIPTOR_FILENAME,
    ProjectDescriptor,
    diagnose_project_descriptor_bytes,
    parse_project_descriptor_bytes,
)
from packages.contracts.sandboxes.development import WorkspaceDevelopmentEnvironmentSpec
from packages.contracts.workspaces.git import content_digest

from modules.builds.toolchain import ProbeFailure
from .workspace_development_journal import WorkspaceDevelopmentJournal
from .workspace_development_probe import probe_service_http
from .workspace_development_source import observe_workspace_source

MAX_OUTPUT_CHARS = 8192
_BARE_TOKEN = re.compile(r"\b(?:sk-[A-Za-z0-9_-]{16,}|gh[pou]_[A-Za-z0-9]{20,}|Bearer\s+[A-Za-z0-9._~+/=-]{16,})")


def _truncate_text(raw: str | None) -> tuple[str, bool]:
    if not raw:
        return "", False
    cleaned = _BARE_TOKEN.sub("[REDACTED]", safe_context_text(raw.replace("\x00", "")))
    if len(cleaned) <= MAX_OUTPUT_CHARS:
        return cleaned, False
    head = MAX_OUTPUT_CHARS // 2
    tail = MAX_OUTPUT_CHARS - head - 32
    return cleaned[:head] + "\n...[truncated]...\n" + cleaned[-tail:], True


def _container_workdir(rel_dir: str) -> str:
    if not rel_dir or rel_dir == ".":
        return "/workspace"
    return "/workspace/" + rel_dir.strip("/")


def load_descriptor_for_storage(storage, binding, *, allow_missing: bool = False) -> ProjectDescriptor | None:
    from .workspace_development_inputs import workspace_storage_id

    candidate = Path(storage.workspace_root) / workspace_storage_id(binding) / "files" / DESCRIPTOR_FILENAME
    if not candidate.is_file() or candidate.is_symlink():
        if allow_missing:
            return None
        raise ProbeFailure(
            "project_descriptor_required",
            details={
                "path": DESCRIPTOR_FILENAME,
                "hint": f"仓库缺少 {DESCRIPTOR_FILENAME}，请补齐项目配置或改用 sandbox_exec 执行检查。",
            },
        )
    try:
        raw = candidate.read_bytes()
    except OSError:
        raise ProbeFailure(
            "workspace_project_descriptor_invalid",
            details={
                "path": DESCRIPTOR_FILENAME,
                "hint": f"无法读取 {DESCRIPTOR_FILENAME}，请确认文件存在且可读。",
            },
        ) from None
    try:
        return parse_project_descriptor_bytes(raw)
    except ValueError:
        diagnostics = diagnose_project_descriptor_bytes(raw)
        raise ProbeFailure(
            "workspace_project_descriptor_invalid",
            details={
                "path": DESCRIPTOR_FILENAME,
                "diagnostics": diagnostics,
                "hint": f"{DESCRIPTOR_FILENAME} 校验未通过，请按 diagnostics 逐项修正。",
            },
        ) from None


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
    available = [item.id for item in descriptor.test_commands()]
    spec = next((item for item in descriptor.test_commands() if item.id == query.suite_id), None)
    if spec is None:
        raise ProbeFailure(
            "workspace_test_suite_not_declared",
            details={
                "requested_suite_id": query.suite_id,
                "available_suites": available,
                "hint": (
                    f"测试套件 {query.suite_id} 未声明，可用套件：{', '.join(available)}。"
                    if available
                    else f"cloudhelm.project.json 尚未声明任何 test_commands，可先补充配置或改用 sandbox_exec。"
                ),
            },
        )
    target_service = query.service or spec.service
    timeout = min(query.timeout_seconds, spec.timeout_seconds)
    argv = list(spec.command)
    if query.target_path is not None:
        if not _target_in_scope(query.target_path, spec.working_dir, spec.paths):
            raise ProbeFailure(
                "workspace_test_target_out_of_scope",
                details={
                    "suite_id": query.suite_id,
                    "target_path": query.target_path,
                    "allowed_paths": list(spec.paths),
                    "working_dir": spec.working_dir,
                    "hint": f"目标路径 {query.target_path} 不在测试套件 {query.suite_id} 允许的路径范围内。",
                },
            )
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
    available = [item.id for item in descriptor.lint_commands()]
    spec = next((item for item in descriptor.lint_commands() if item.id == query.target_id), None)
    if spec is None:
        raise ProbeFailure(
            "workspace_lint_target_not_declared",
            details={
                "requested_target_id": query.target_id,
                "available_targets": available,
                "hint": (
                    f"静态检查目标 {query.target_id} 未声明，可用目标：{', '.join(available)}。"
                    if available
                    else "cloudhelm.project.json 尚未声明任何 lint_commands，可先补充配置或改用 sandbox_exec。"
                ),
            },
        )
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
    descriptor: ProjectDescriptor | None,
) -> tuple[str | None, str, tuple[str, ...], int]:
    if descriptor is not None and not descriptor.effective_sandbox_enabled():
        raise ProbeFailure(
            "sandbox_exec_disabled_by_project_descriptor",
            details={"hint": "当前项目的 cloudhelm.project.json 关闭了 sandbox_exec，请改用已声明的测试或检查工具。"},
        )
    extra = descriptor.allowed_executables() if descriptor is not None else ()
    try:
        argv = validate_sandbox_argv(query.argv, extra_executables=extra, working_dir=query.working_dir)
    except SandboxCommandError as error:
        raise ProbeFailure(error.code, details=error.details) from None
    except ValueError as error:
        raise ProbeFailure(str(error)) from None
    return query.service, _container_workdir(query.working_dir), argv, query.timeout_seconds


def validate_http_probe(query: WorkspaceHttpProbe, descriptor: ProjectDescriptor) -> dict:
    available_services = sorted(set(descriptor.services) | {item.service for item in descriptor.http_probe_services()})
    declared = next((item for item in descriptor.http_probe_services() if item.service == query.service), None)
    if declared is not None:
        if query.method not in declared.allowed_methods:
            raise ProbeFailure(
                "workspace_http_probe_method_not_allowed",
                details={
                    "service": query.service,
                    "requested_method": query.method,
                    "allowed_methods": list(declared.allowed_methods),
                    "hint": f"服务 {query.service} 仅允许使用以下 HTTP 方法：{', '.join(declared.allowed_methods)}。",
                },
            )
        host, port = declared.host, declared.port
    elif query.service in descriptor.services:
        svc = descriptor.services[query.service]
        port = svc.healthcheck.port or (svc.ports[0] if svc.ports else None)
        if port is None:
            raise ProbeFailure(
                "workspace_http_probe_port_not_declared",
                details={
                    "service": query.service,
                    "available_services": available_services,
                    "hint": f"服务 {query.service} 未声明端口或 healthcheck.port，无法发起 HTTP 探测。",
                },
            )
        host = query.service
    else:
        raise ProbeFailure(
            "workspace_http_probe_service_not_declared",
            details={
                "requested_service": query.service,
                "available_services": available_services,
                "hint": (
                    f"服务 {query.service} 未在项目配置中声明，可探测服务：{', '.join(available_services)}。"
                    if available_services
                    else "项目配置尚未声明任何可探测服务。"
                ),
            },
        )
    body = json.dumps(query.body_json, ensure_ascii=False) if query.body_json is not None else query.body_text
    if body is not None and len(body.encode("utf-8")) > 16384:
        raise ProbeFailure(
            "workspace_http_probe_body_too_large",
            details={"service": query.service, "max_bytes": 16384, "hint": "HTTP 探测请求体不能超过 16 KiB。"},
        )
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
    descriptor: ProjectDescriptor | None,
    environment_spec: WorkspaceDevelopmentEnvironmentSpec,
) -> tuple[str, dict]:
    running_services = sorted(name for name, info in containers.items() if info.get("running"))
    available_services = sorted(containers.keys())
    if target_service is not None:
        selected = containers.get(target_service)
        if selected is None or not selected.get("running"):
            raise ProbeFailure(
                "workspace_sandbox_service_not_available",
                details={
                    "requested_service": target_service,
                    "running_services": running_services,
                    "available_services": available_services,
                    "hint": (
                        f"目标服务 {target_service} 当前未运行，运行中的服务有：{', '.join(running_services)}。"
                        if running_services
                        else f"目标服务 {target_service} 当前未运行，且环境中暂无运行中容器。"
                    ),
                },
            )
        return target_service, selected
    preferred: list[str] = []
    entry = descriptor.effective_entry_service() if descriptor is not None else None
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
    raise ProbeFailure(
        "workspace_check_container_unavailable",
        details={
            "running_services": running_services,
            "available_services": available_services,
            "hint": "开发环境中没有运行中的容器，请先恢复开发环境。",
        },
    )


def _seal_sandbox_evidence(result: dict) -> dict:
    payload = {k: v for k, v in result.items() if k != "evidence_digest"}
    encoded = json.dumps(payload, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode("ascii")
    result["evidence_digest"] = content_digest(encoded)
    return result


def _exec_in_ready_container(
    controller,
    spec,
    query,
    *,
    tool_name: str,
    prepare_fn,
    expected_manifest_digest: str | None = None,
    allow_missing_descriptor: bool = False,
):
    with controller._storage() as storage:
        controller._check_storage(storage)
        with WorkspaceDevelopmentJournal(storage).environment(query.environment_id) as session:
            environment = session.read_environment()
            if (
                environment is None
                or environment.get("state") != "ready"
                or environment.get("binding") != spec.binding.model_dump(mode="json")
            ):
                raise ProbeFailure(
                    "workspace_check_environment_not_ready",
                    details={
                        "environment_id": query.environment_id,
                        "current_environment_state": None if environment is None else environment.get("state"),
                        "hint": "开发环境未处于就绪状态或代码版本未同步，请先同步或恢复环境。",
                    },
                )
            prepare_id = environment.get("prepare_operation_id")
            environment_spec = WorkspaceDevelopmentEnvironmentSpec.model_validate(environment["spec"])
        source = observe_workspace_source(storage, spec.binding)
        if expected_manifest_digest is not None and source.manifest_digest != expected_manifest_digest:
            raise ProbeFailure(
                "workspace_check_source_stale",
                details={
                    "expected_manifest_digest": expected_manifest_digest,
                    "current_manifest_digest": source.manifest_digest,
                    "hint": "工作区源码已更新，请重新执行检查。",
                },
            )
        descriptor = load_descriptor_for_storage(storage, spec.binding, allow_missing=allow_missing_descriptor)
        target_service, workdir, argv, timeout = prepare_fn(query, descriptor)
        containers = controller.service_containers(spec.binding, query.environment_id)
        service_name, target = _select_container(containers, target_service, descriptor, environment_spec)
        started_at = datetime.now(UTC).isoformat()
        runtime = controller._runtime(environment_spec, prepare_id)
        runtime._open_runtime_directories(storage, create=False)
        client = runtime._make_client(create=False)
        exec_env: dict[str, str] = {"PYTHONDONTWRITEBYTECODE": "1"}
        if isinstance(query, SandboxExec) and query.env:
            exec_env.update(query.env)
        env_args: list[str] = []
        for env_key, env_val in sorted(exec_env.items()):
            env_args.extend(["-e", f"{env_key}={env_val}"])
        timed_out = False
        try:
            process = client.run(
                "exec", *env_args, "-w", workdir, target["container_id"], *argv,
                timeout=timeout, required=False,
            )
        except ProbeFailure as error:
            if error.category != "probe_docker_command_timeout":
                raise
            process = None
            timed_out = True
        after = observe_workspace_source(storage, spec.binding)
        if after.manifest_digest != source.manifest_digest:
            raise ProbeFailure(
                "workspace_check_source_changed",
                details={
                    "before_manifest_digest": source.manifest_digest,
                    "after_manifest_digest": after.manifest_digest,
                    "hint": "检查执行期间工作区文件发生变化，请重新执行。",
                },
            )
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


def _run_host_http_probe(
    controller,
    spec,
    query: WorkspaceHttpProbe,
    *,
    expected_manifest_digest: str | None = None,
) -> dict:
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
                raise ProbeFailure(
                    "workspace_check_environment_not_ready",
                    details={
                        "environment_id": query.environment_id,
                        "current_environment_state": None if environment is None else environment.get("state"),
                        "hint": "开发环境未处于就绪状态或代码版本未同步，请先同步或恢复环境。",
                    },
                )
        source = observe_workspace_source(storage, spec.binding)
        if expected_manifest_digest is not None and source.manifest_digest != expected_manifest_digest:
            raise ProbeFailure(
                "workspace_check_source_stale",
                details={
                    "expected_manifest_digest": expected_manifest_digest,
                    "current_manifest_digest": source.manifest_digest,
                    "hint": "工作区源码已更新，请重新发起探测。",
                },
            )
        descriptor = load_descriptor_for_storage(storage, spec.binding)
        probe_spec = validate_http_probe(query, descriptor)
        containers = controller.service_containers(spec.binding, query.environment_id)
        target = containers.get(query.service)
        if target is None or not target.get("running") or not target.get("ip_address"):
            running_services = sorted(name for name, info in containers.items() if info.get("running"))
            raise ProbeFailure(
                "workspace_http_probe_service_unavailable",
                details={
                    "requested_service": query.service,
                    "running_services": running_services,
                    "available_services": sorted(containers.keys()),
                    "hint": f"目标服务 {query.service} 当前未运行或无可用容器网络地址。",
                },
            )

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
            raise ProbeFailure(
                "workspace_check_source_changed",
                details={
                    "before_manifest_digest": source.manifest_digest,
                    "after_manifest_digest": after.manifest_digest,
                    "hint": "探测期间工作区文件发生变化，请重新执行。",
                },
            )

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


def run_workspace_sandbox_tool(
    controller,
    spec,
    name: str,
    query,
    *,
    expected_manifest_digest: str | None = None,
) -> dict:
    """在指定服务的隔离开发容器内执行测试、Lint、HTTP 探测或允许列表命令。"""
    if name == "workspace.run_test":
        return _exec_in_ready_container(
            controller, spec, query, tool_name=name, prepare_fn=resolve_test_argv,
            expected_manifest_digest=expected_manifest_digest,
        )
    if name == "workspace.run_lint":
        return _exec_in_ready_container(
            controller, spec, query, tool_name=name, prepare_fn=resolve_lint_argv,
            expected_manifest_digest=expected_manifest_digest,
        )
    if name == "sandbox.exec":
        return _exec_in_ready_container(
            controller, spec, query, tool_name=name, prepare_fn=resolve_sandbox_argv,
            expected_manifest_digest=expected_manifest_digest, allow_missing_descriptor=True,
        )
    if name == "workspace.http_probe":
        return _run_host_http_probe(
            controller, spec, query, expected_manifest_digest=expected_manifest_digest,
        )
    raise ProbeFailure("workspace_sandbox_tool_unknown")
