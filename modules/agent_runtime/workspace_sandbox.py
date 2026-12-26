"""Current-authority Gateway for bounded in-sandbox test, lint, HTTP probe and exec tools."""

from sqlalchemy import select

from database.uow import UnitOfWork
from modules.collaboration.command_support import lock_task_access
from modules.collaboration.errors import TaskBoundaryError
from modules.collaboration.tables import work_items
from modules.identity.actors import actor_for_command
from modules.identity.errors import IdentityError
from modules.sandboxes.development_queries import read_development_environment
from modules.sandboxes.development_tables import workspace_development_environment_operations as environment_operations
from modules.workspaces.operations import pending_workspace_operations, read_workspace_operation, read_workspace_row
from modules.workspaces.queries import workspace_read_spec_in_uow
from modules.workspaces.safe_paths import WorkspaceFileError
from packages.contracts.agent.workspace_sandbox import validate_sandbox_argv
from packages.contracts.agent.workspace_tools import WorkspaceReadFile
from packages.contracts.projects.descriptor import (
    DESCRIPTOR_FILENAME,
    MAX_DESCRIPTOR_BYTES,
    ProjectDescriptor,
    parse_project_descriptor_bytes,
)
from .admission import RunDisqualified, current_run


def _read_workspace_descriptor(
    workspace_reader, spec, expected_manifest_digest: str,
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
            raise TaskBoundaryError("workspace_project_descriptor_invalid")
        if not part.get("truncated") or not part.get("next_start_line"):
            break
        start_line = part["next_start_line"]
        start_column = part.get("next_start_column") or 1
    try:
        return parse_project_descriptor_bytes("".join(chunks).encode("utf-8"))
    except ValueError:
        raise TaskBoundaryError("workspace_project_descriptor_invalid") from None


class WorkspaceSandboxGateway:
    """Enforces current Run/task/workspace/environment authorization around isolated sandbox execution."""

    def __init__(self, engine, runner, *, workspace_reader=None):
        self.engine, self.runner, self.workspace_reader = engine, runner, workspace_reader

    def execute(self, run_id, name, query):
        try:
            initial_spec, initial_environment_revision = None, None
            for stage in range(2):
                with UnitOfWork(self.engine) as uow:
                    task, _, run, request, _ = current_run(uow, run_id)
                    actor = actor_for_command(uow, run["source_command_id"])
                    task, _ = lock_task_access(uow, actor, task["task_id"], "workspace.write")
                    workspace = read_workspace_row(uow.connection, query.workspace_id)
                    if (workspace["project_id"] != task["project_id"]
                            or workspace["task_id"] != task["task_id"]
                            or workspace["work_item_id"] != request.context.work_item_id):
                        raise TaskBoundaryError("agent_workspace_not_found", status_code=404)
                    item_state = uow.connection.scalar(select(work_items.c.state).where(
                        work_items.c.task_id == task["task_id"],
                        work_items.c.work_item_id == request.context.work_item_id))
                    if item_state not in {"ready", "running", "submitted"}:
                        raise TaskBoundaryError("workspace_work_item_closed")
                    spec = workspace_read_spec_in_uow(uow, actor, query.workspace_id)
                    if spec.binding.workspace_revision != query.expected_workspace_revision:
                        raise TaskBoundaryError("workspace_revision_conflict")
                    if spec.binding.write_generation != query.expected_write_generation:
                        raise TaskBoundaryError("workspace_write_generation_conflict")
                    for pending in pending_workspace_operations(uow.connection, task["task_id"]):
                        intent, _ = read_workspace_operation(uow.connection, pending.operation_ref.object_id)
                        if intent.result.workspace_id == query.workspace_id and intent.request.kind == "mutate":
                            raise TaskBoundaryError("workspace_operation_pending")
                    environment = read_development_environment(uow.connection, query.environment_id, for_update=True)
                    if (environment["project_id"] != task["project_id"]
                            or environment["task_id"] != task["task_id"]
                            or environment["work_item_id"] != request.context.work_item_id
                            or environment["workspace_id"] != query.workspace_id):
                        raise TaskBoundaryError("agent_workspace_environment_not_found", status_code=404)
                    if environment["binding_json"] != spec.binding.model_dump(mode="json"):
                        raise TaskBoundaryError("workspace_development_binding_stale")
                    if environment["source_manifest_digest"] != query.expected_manifest_digest:
                        raise TaskBoundaryError("workspace_manifest_mismatch")
                    if environment["state"] != "ready":
                        raise TaskBoundaryError("agent_workspace_environment_not_ready")
                    pending_env = uow.connection.scalar(select(environment_operations.c.operation_id).where(
                        environment_operations.c.environment_id == query.environment_id,
                        environment_operations.c.operation_state.in_(("pending", "unknown"))).limit(1))
                    if pending_env is not None:
                        raise TaskBoundaryError("workspace_development_operation_pending")
                    if stage == 0:
                        initial_spec, initial_environment_revision = spec, environment["environment_revision"]
                    elif spec != initial_spec or environment["environment_revision"] != initial_environment_revision:
                        raise TaskBoundaryError("agent_workspace_check_environment_changed")
                if stage == 0:
                    if name == "sandbox.exec":
                        extra_executables: tuple[str, ...] = ()
                        if self.workspace_reader is not None:
                            descriptor = _read_workspace_descriptor(
                                self.workspace_reader, spec, query.expected_manifest_digest,
                            )
                            if descriptor is not None:
                                if not descriptor.effective_sandbox_enabled():
                                    raise TaskBoundaryError("sandbox_exec_disabled_by_project_descriptor")
                                extra_executables = descriptor.allowed_executables()
                        try:
                            validate_sandbox_argv(query.argv, extra_executables=extra_executables)
                        except ValueError as error:
                            raise TaskBoundaryError(str(error)) from None
                    if self.runner is None:
                        raise TaskBoundaryError("agent_workspace_sandbox_unavailable")
                    try:
                        result = self.runner(spec, name, query)
                    except (TaskBoundaryError, WorkspaceFileError, IdentityError):
                        raise
                    except Exception:
                        raise TaskBoundaryError("agent_workspace_sandbox_unavailable") from None
            return result
        except RunDisqualified:
            raise
        except (TaskBoundaryError, WorkspaceFileError, IdentityError) as error:
            return {"status": "rejected", "code": error.code}
