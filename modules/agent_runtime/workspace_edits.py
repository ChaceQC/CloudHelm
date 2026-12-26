"""Developer edits use the existing digest-only workspace operation and wait chain."""

from sqlalchemy import select

from database.commands import commands, get_by_id
from database.uow import UnitOfWork
from modules.collaboration.command_support import lock_task_access
from modules.collaboration.errors import TaskBoundaryError
from modules.collaboration.writable_paths import is_path_allowed
from modules.identity.actors import actor_for_command
from modules.identity.errors import IdentityError
from modules.workflow.engineering_enqueuers import engineering_enqueuer
from modules.workspaces.commands import accept_workspace_command_in_uow
from modules.workspaces.operations import read_workspace_operation, read_workspace_row
from modules.workspaces.queries import workspace_read_spec_in_uow
from modules.workspaces.safe_paths import WorkspaceFileError
from packages.contracts.agent.workspace_edits import WorkspaceApplyPatch, WorkspaceCreateFile, WorkspaceDeleteFile
from packages.contracts.workspaces.requests import MutateWorkspaceFileRequest, WorkspaceCommandResult
from .admission import RunDisqualified, current_run
from .operations import _digest, _identity, _receipt


def _find_previous_edit(uow, actor, task, query, prefix: str, key: str):
    # 优先核对原调用编号。框架换号后，只复用动作和完整参数摘要相同的已受理编辑。
    same_call = commands.c.idempotency_key.startswith(prefix)
    same_edit = (commands.c.idempotency_key.like("agent-tool-%" + key[len(prefix):])
                 & commands.c.result_json.contains({"kind": "mutate", "outcome": "accepted"}))
    previous_id = uow.connection.scalar(select(commands.c.command_id).where(
        same_call | same_edit, commands.c.project_id == task["project_id"],
        commands.c.resource_kind == "task", commands.c.resource_id == task["task_id"],
        commands.c.caller_kind == actor.principal.kind, commands.c.subject_id == actor.principal.subject_id,
        commands.c.delegator_id == actor.principal.delegator_id).order_by(same_call.desc()).limit(1))
    if previous_id is None:
        return None
    previous = get_by_id(uow.connection, previous_id)
    stored_key = previous.envelope.idempotency_key
    if stored_key.startswith(prefix) and stored_key != key:
        raise TaskBoundaryError("agent_tool_call_identity_conflict")
    result = WorkspaceCommandResult.model_validate(previous.result)
    if result.kind != "mutate" or result.workspace_id != query.workspace_id:
        raise TaskBoundaryError("agent_tool_call_identity_conflict")
    if result.outcome == "accepted":
        read_workspace_operation(uow.connection, result.operation_id)
    return _receipt(result)


class WorkspaceEditGateway:
    def __init__(self, engine, client, prepare_edit, stage_content):
        self.engine, self.client = engine, client
        self.prepare_edit, self.stage_content = prepare_edit, stage_content

    def submit(self, run_id, tool_call_id, name, query: WorkspaceCreateFile | WorkspaceApplyPatch | WorkspaceDeleteFile):
        try:
            prefix = "agent-tool-" + _identity(run_id, tool_call_id)
            key = prefix + "-" + _digest([name, query.model_dump(mode="json")])[7:]
            is_delete = name == "workspace.delete_file"
            with UnitOfWork(self.engine) as uow:
                task, _, run, request, _ = current_run(uow, run_id)
                actor = actor_for_command(uow, run["source_command_id"])
                task, _ = lock_task_access(uow, actor, task["task_id"], "workspace.write")
                workspace = read_workspace_row(uow.connection, query.workspace_id)
                if (workspace["project_id"] != task["project_id"]
                        or workspace["task_id"] != task["task_id"]
                        or workspace["work_item_id"] != request.context.work_item_id):
                    raise TaskBoundaryError("agent_workspace_not_found", status_code=404)
                previous = _find_previous_edit(uow, actor, task, query, prefix, key)
                if previous is not None:
                    return previous
                item = request.context.work_item_spec
                if item is None or not is_path_allowed(query.path, item.writable_globs, item.protected_globs):
                    raise TaskBoundaryError("workspace_path_not_assigned")
                spec = workspace_read_spec_in_uow(uow, actor, query.workspace_id)
                if self.prepare_edit is None or (not is_delete and self.stage_content is None):
                    raise TaskBoundaryError("agent_workspace_editor_unavailable")
            # Manifest hashing, file reads, patch calculation and staging execute outside DB locks.
            before, replacement, content = self.prepare_edit(spec, name, query)
            if replacement is not None and self.stage_content(content) != replacement.content_digest:
                raise WorkspaceFileError("workspace_mutation_content_mismatch")
            with UnitOfWork(self.engine) as uow:
                task, _, run, request, _ = current_run(uow, run_id)
                actor = actor_for_command(uow, run["source_command_id"])
                task, _ = lock_task_access(uow, actor, task["task_id"], "workspace.write")
                previous = _find_previous_edit(uow, actor, task, query, prefix, key)
                if previous is not None:
                    return previous
                if workspace_read_spec_in_uow(uow, actor, query.workspace_id) != spec:
                    raise TaskBoundaryError("workspace_revision_conflict")
                value = MutateWorkspaceFileRequest(expected_version=task["version"],
                    expected_control_revision=request.runtime_input.expected_task_control_revision,
                    expected_input_validity_revision=request.runtime_input.expected_input_validity_revision,
                    input_set_ref=request.context.input_set_ref,
                    expected_workspace_revision=query.expected_workspace_revision,
                    expected_write_generation=query.expected_write_generation,
                    expected_manifest_digest=query.expected_manifest_digest,
                    action="delete" if is_delete else "write", path=query.path,
                    expected_file=before, replacement=replacement,
                    create_parents=bool(getattr(query, "create_parents", False)) and not is_delete)
                result = accept_workspace_command_in_uow(uow, actor, task["task_id"], value,
                    idempotency_key=key, workspace_id=query.workspace_id,
                    enqueue_operation=engineering_enqueuer(self.client, "workspace"))
                return _receipt(result.body)
        except RunDisqualified:
            raise
        except (TaskBoundaryError, IdentityError, WorkspaceFileError) as error:
            return {"status": "rejected", "code": error.code}
