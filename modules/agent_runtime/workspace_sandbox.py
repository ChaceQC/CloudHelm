"""Current-authority Gateway for bounded in-sandbox test, lint, HTTP probe and exec tools."""

from __future__ import annotations

from sqlalchemy import select

from database.uow import UnitOfWork
from modules.tasks.command_support import lock_task_access
from modules.common.errors import TaskBoundaryError
from modules.tasks.tables import work_items
from modules.identity.actors import actor_for_command
from modules.common.errors import IdentityError
from modules.sandboxes.development_queries import WorkspaceDevelopmentError, read_development_environment
from modules.sandboxes.development_receipts import apply_synced_observation_in_uow
from modules.sandboxes.development_tables import workspace_development_environment_operations as environment_operations
from modules.workspaces.operations import pending_workspace_operations, read_workspace_operation, read_workspace_row
from modules.workspaces.queries import workspace_read_spec_in_uow
from modules.common.errors import WorkspaceFileError
from packages.contracts.agent.workspace_sandbox import SandboxCommandError, validate_sandbox_argv
from packages.contracts.agent.workspace_tools import WorkspaceReadFile
from packages.contracts.projects.descriptor import (
    DESCRIPTOR_FILENAME,
    MAX_DESCRIPTOR_BYTES,
    ProjectDescriptor,
    diagnose_project_descriptor_bytes,
    parse_project_descriptor_bytes,
)

from modules.common.errors import RunDisqualified
from modules.agent_runtime.admission import current_run
from .tool_errors import rejected_response

_NOT_READY_HINTS: dict[str, str] = {
    "suspended": "开发环境当前已挂起，请先调用 workspace_control_environment(action='resume') 恢复环境。",
    "preparing": "开发环境仍在准备中，请等待准备完成后再执行检查。",
    "disposed": "开发环境已销毁，请重新调用 workspace_prepare_environment 创建环境。",
    "failed": "开发环境处于异常状态，请先调用 workspace_control_environment(action='resume') 恢复或重建环境。",
}


def _read_workspace_descriptor(
    workspace_reader,
    spec,
    expected_manifest_digest: str | None,
) -> ProjectDescriptor | None:
    """在数据库事务外读取并解析当前工作区中的 cloudhelm.project.json。"""
    chunks: list[str] = []
    total_bytes = 0
    start_line = 1
    start_column = 1
    for page_index in range(16):
        try:
            part = workspace_reader(
                spec,
                "workspace.read_file",
                WorkspaceReadFile(
                    workspace_id=spec.binding.workspace_id,
                    expected_manifest_digest=expected_manifest_digest,
                    path=DESCRIPTOR_FILENAME,
                    start_line=start_line,
                    start_column=start_column,
                    max_lines=160,
                ),
            )
        except WorkspaceFileError as error:
            if page_index == 0 and error.code == "workspace_code_file_not_found":
                return None
            raise
        content = part.get("content", "") if isinstance(part, dict) else ""
        chunks.append(content)
        total_bytes += len(content.encode("utf-8"))
        if total_bytes > MAX_DESCRIPTOR_BYTES:
            raise TaskBoundaryError(
                "workspace_project_descriptor_invalid",
                details={
                    "path": DESCRIPTOR_FILENAME,
                    "diagnostics": [{"loc": "$", "type": "too_large", "msg": "Descriptor exceeds 32 KiB limit"}],
                    "hint": f"{DESCRIPTOR_FILENAME} 超出 32 KiB 上限，请精简配置后重试。",
                },
            )
        if not part.get("truncated") or not part.get("next_start_line"):
            break
        start_line = part["next_start_line"]
        start_column = part.get("next_start_column") or 1
    raw_bytes = "".join(chunks).encode("utf-8")
    try:
        return parse_project_descriptor_bytes(raw_bytes)
    except ValueError:
        diagnostics = diagnose_project_descriptor_bytes(raw_bytes)
        raise TaskBoundaryError(
            "workspace_project_descriptor_invalid",
            details={
                "path": DESCRIPTOR_FILENAME,
                "diagnostics": diagnostics,
                "hint": f"{DESCRIPTOR_FILENAME} 校验失败，请按 diagnostics 逐项修正。",
            },
        ) from None


def _environment_state_details(
    spec,
    environment: dict | None,
    *,
    pending_operation_id: str | None = None,
    hint: str | None = None,
    **extra,
) -> dict[str, object]:
    details: dict[str, object] = {
        "current_environment_state": None if environment is None else environment.get("state"),
        "current_workspace_revision": spec.binding.workspace_revision,
        "current_write_generation": spec.binding.write_generation,
        "pending_operation_id": pending_operation_id,
    }
    if hint:
        details["hint"] = hint
    for key, value in extra.items():
        if value is not None:
            details[key] = value
    return details


def _lock_and_check_in_uow(uow, run_id, query, *, allow_stale_binding: bool = False):
    task, _, run, request, _ = current_run(uow, run_id)
    actor = actor_for_command(uow, run["source_command_id"])
    task, _ = lock_task_access(uow, actor, task["task_id"], "workspace.write")
    workspace = read_workspace_row(uow.connection, query.workspace_id)
    if (
        workspace["project_id"] != task["project_id"]
        or workspace["task_id"] != task["task_id"]
        or workspace["work_item_id"] != request.context.work_item_id
    ):
        raise TaskBoundaryError(
            "agent_workspace_not_found",
            status_code=404,
            details={"workspace_id": query.workspace_id, "hint": "当前工作项下未找到该工作区。"},
        )
    item_state = uow.connection.scalar(select(work_items.c.state).where(
        work_items.c.task_id == task["task_id"],
        work_items.c.work_item_id == request.context.work_item_id,
    ))
    if item_state not in {"ready", "running", "submitted"}:
        raise TaskBoundaryError(
            "workspace_work_item_closed",
            details={"work_item_state": item_state, "hint": "当前工作项已关闭，不能再执行沙箱检查。"},
        )
    spec = workspace_read_spec_in_uow(uow, actor, query.workspace_id)
    for pending in pending_workspace_operations(uow.connection, task["task_id"]):
        intent, _ = read_workspace_operation(uow.connection, pending.operation_ref.object_id)
        if intent.result.workspace_id == query.workspace_id and intent.request.kind == "mutate":
            raise TaskBoundaryError(
                "workspace_operation_pending",
                details={
                    "current_workspace_revision": spec.binding.workspace_revision,
                    "current_write_generation": spec.binding.write_generation,
                    "pending_operation_id": pending.operation_ref.object_id,
                    "hint": "工作区仍有未完成的写入操作，请等待其结束后再执行沙箱检查。",
                },
            )
    try:
        environment = read_development_environment(uow.connection, query.environment_id, for_update=True)
    except WorkspaceDevelopmentError as error:
        if error.code == "workspace_development_environment_not_found":
            raise TaskBoundaryError(
                "agent_workspace_environment_not_found",
                status_code=404,
                details=_environment_state_details(
                    spec,
                    None,
                    environment_id=query.environment_id,
                    hint="未找到对应的开发环境，请先调用 workspace_prepare_environment。",
                ),
            ) from None
        raise
    if (
        environment["project_id"] != task["project_id"]
        or environment["task_id"] != task["task_id"]
        or environment["work_item_id"] != request.context.work_item_id
        or environment["workspace_id"] != query.workspace_id
    ):
        raise TaskBoundaryError(
            "agent_workspace_environment_not_found",
            status_code=404,
            details=_environment_state_details(
                spec,
                None,
                environment_id=query.environment_id,
                hint="开发环境与当前工作区不匹配，请核对 environment_id。",
            ),
        )
    pending_env = uow.connection.scalar(select(environment_operations.c.operation_id).where(
        environment_operations.c.environment_id == query.environment_id,
        environment_operations.c.operation_state.in_(("pending", "unknown")),
    ).limit(1))
    if pending_env is not None:
        raise TaskBoundaryError(
            "workspace_development_operation_pending",
            details=_environment_state_details(
                spec,
                environment,
                pending_operation_id=pending_env,
                hint="开发环境已有进行中的操作，请等待其完成后再执行检查。",
            ),
        )
    if environment["state"] != "ready":
        hint = _NOT_READY_HINTS.get(
            environment["state"],
            "开发环境当前未就绪，请先准备或恢复环境后再执行检查。",
        )
        raise TaskBoundaryError(
            "agent_workspace_environment_not_ready",
            details=_environment_state_details(spec, environment, hint=hint),
        )
    binding_stale = environment["binding_json"] != spec.binding.model_dump(mode="json")
    if binding_stale and not allow_stale_binding:
        raise TaskBoundaryError(
            "workspace_development_binding_stale",
            details=_environment_state_details(
                spec,
                environment,
                environment_workspace_revision=environment["workspace_revision"],
                environment_write_generation=environment["write_generation"],
                hint="工作区代码已有新改动，请先调用 workspace_control_environment(action='resume') 同步开发环境。",
            ),
        )
    return spec, dict(environment), binding_stale


class WorkspaceSandboxGateway:
    """Enforces current Run/task/workspace/environment authorization around isolated sandbox execution."""

    def __init__(self, engine, runner, *, workspace_reader=None, sync_environment=None):
        self.engine = engine
        self.runner = runner
        self.workspace_reader = workspace_reader
        self.sync_environment = sync_environment

    def _sync_stale_environment(self, run_id, query, spec, environment):
        try:
            observation = self.sync_environment(spec, environment)
        except WorkspaceFileError as error:
            if error.code == "workspace_development_sync_requires_resume":
                aspects = error.details.get("changed_aspects")
                reason = error.details.get("reason")
                raise TaskBoundaryError(
                    "workspace_development_sync_requires_resume",
                    details=_environment_state_details(
                        spec,
                        environment,
                        changed_aspects=aspects,
                        reason=reason,
                        hint=(
                            f"{reason} 请调用 workspace_control_environment(action='resume') 刷新开发环境。"
                            if reason
                            else "检测到锁文件、Dockerfile 或服务拓扑变动，请调用 workspace_control_environment(action='resume') 刷新开发环境。"
                        ),
                    ),
                ) from None
            raise
        except (TaskBoundaryError, IdentityError):
            raise
        except Exception:
            raise TaskBoundaryError(
                "workspace_development_binding_stale",
                details=_environment_state_details(
                    spec,
                    environment,
                    hint="增量同步开发环境失败，请调用 workspace_control_environment(action='resume') 刷新开发环境。",
                ),
            ) from None

        with UnitOfWork(self.engine) as uow:
            rechecked_spec, rechecked_env, _ = _lock_and_check_in_uow(
                uow, run_id, query, allow_stale_binding=True,
            )
            if (
                rechecked_spec != spec
                or rechecked_env["environment_revision"] != environment["environment_revision"]
            ):
                raise TaskBoundaryError(
                    "agent_workspace_check_environment_changed",
                    details=_environment_state_details(
                        rechecked_spec,
                        rechecked_env,
                        hint="同步开发环境期间工作区或环境版本发生变化，请重试。",
                    ),
                )
            updated = apply_synced_observation_in_uow(uow, rechecked_env, rechecked_spec, observation)
            return rechecked_spec, dict(updated)

    def execute(self, run_id, name, query):
        try:
            with UnitOfWork(self.engine) as uow:
                spec, environment, binding_stale = _lock_and_check_in_uow(
                    uow,
                    run_id,
                    query,
                    allow_stale_binding=(self.sync_environment is not None),
                )

            if binding_stale:
                spec, environment = self._sync_stale_environment(run_id, query, spec, environment)

            initial_spec = spec
            initial_environment_revision = environment["environment_revision"]
            manifest_digest = environment["source_manifest_digest"]

            if name == "sandbox.exec":
                extra_executables: tuple[str, ...] = ()
                if self.workspace_reader is not None:
                    descriptor = _read_workspace_descriptor(
                        self.workspace_reader, spec, manifest_digest,
                    )
                    if descriptor is not None:
                        if not descriptor.effective_sandbox_enabled():
                            raise TaskBoundaryError(
                                "sandbox_exec_disabled_by_project_descriptor",
                                details={"hint": "项目配置关闭了 sandbox_exec，请改用已声明的测试或检查工具。"},
                            )
                        extra_executables = descriptor.allowed_executables()
                try:
                    validate_sandbox_argv(
                        query.argv,
                        extra_executables=extra_executables,
                        working_dir=query.working_dir,
                    )
                except SandboxCommandError as error:
                    raise TaskBoundaryError(error.code, details=error.details) from None
                except ValueError as error:
                    raise TaskBoundaryError(str(error)) from None

            if self.runner is None:
                raise TaskBoundaryError(
                    "agent_workspace_sandbox_unavailable",
                    details={"hint": "当前未配置沙箱执行器，无法运行容器检查。"},
                )
            try:
                result = self.runner(
                    spec, name, query,
                    expected_manifest_digest=manifest_digest,
                )
            except (TaskBoundaryError, WorkspaceFileError, IdentityError):
                raise
            except Exception:
                raise TaskBoundaryError(
                    "agent_workspace_sandbox_unavailable",
                    details={"hint": "沙箱执行器调用异常，请确认开发环境容器正常后重试。"},
                ) from None

            with UnitOfWork(self.engine) as uow:
                post_spec, post_env, _ = _lock_and_check_in_uow(
                    uow, run_id, query, allow_stale_binding=False,
                )
                if (
                    post_spec != initial_spec
                    or post_env["environment_revision"] != initial_environment_revision
                ):
                    raise TaskBoundaryError(
                        "agent_workspace_check_environment_changed",
                        details=_environment_state_details(
                            post_spec,
                            post_env,
                            hint="执行沙箱检查期间工作区或开发环境已变更，请重新执行。",
                        ),
                    )
            return result
        except RunDisqualified:
            raise
        except (TaskBoundaryError, WorkspaceFileError, IdentityError) as error:
            return rejected_response(error)
