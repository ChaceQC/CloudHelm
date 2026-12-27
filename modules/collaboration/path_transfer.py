"""Transfer one assigned file under the task command's existing lock."""

from sqlalchemy import select, update

from modules.agent_runtime.operation_tables import agent_operation_waits
from modules.agent_runtime.registration import active_work_item_run, read_agent_workspace
from modules.agent_runtime.tables import agent_runs
from modules.tasks.command_support import TaskCommandContext, command_result, record_event, update_task
from modules.common.errors import TaskBoundaryError
from modules.tasks.guards import read_declaration
from modules.tasks.guards import MAX_REVISION, check_ordinary_progress
from modules.tasks.store import update_work_item_by_id_in_uow
from modules.tasks.tables import task_wait_conditions, work_items
from modules.tasks.work_dependencies import refresh_work_dependencies
from modules.tasks.writable_paths import glob_covered_by, is_glob_allowed, read_writable_policy
from modules.sandboxes.development_tables import workspace_development_environment_operations as development_operations
from modules.workspaces.operations import pending_workspace_operations, read_workspace_operation
from packages.contracts.tasks.work_items import WorkItemRequirements
from packages.contracts.tasks.work_plan import TransferPathRequest


def _require_idle_items(connection, task_id, item_ids):
    workspace_ids = []
    for item_id in item_ids:
        if active_work_item_run(connection, task_id, item_id) is not None:
            raise TaskBoundaryError("agent_work_item_has_active_run")
        workspace = read_agent_workspace(connection, task_id, item_id)
        if workspace is not None:
            workspace_ids.append(workspace.workspace_id)
    waiting = select(agent_operation_waits.c.wait_condition_id).join(agent_runs,
        agent_runs.c.run_id == agent_operation_waits.c.from_run_id).join(task_wait_conditions).where(
        task_wait_conditions.c.task_id == task_id, task_wait_conditions.c.state != "closed",
        agent_runs.c.start_json["context"]["work_item_id"].astext.in_(item_ids),
        agent_operation_waits.c.continuation_run_id.is_(None))
    if connection.scalar(waiting.limit(1)):
        raise TaskBoundaryError("agent_operation_waiting")
    if not workspace_ids:
        return
    for pending in pending_workspace_operations(connection, task_id):
        operation, _ = read_workspace_operation(connection, pending.operation_ref.object_id)
        if operation.result.workspace_id in workspace_ids:
            raise TaskBoundaryError("workspace_operation_pending")
    if connection.scalar(select(development_operations.c.operation_id).where(
        development_operations.c.workspace_id.in_(workspace_ids),
        development_operations.c.operation_state.in_(("pending", "unknown")),
    ).limit(1)):
        raise TaskBoundaryError("workspace_operation_pending")


def transfer_path(context: TaskCommandContext, request: TransferPathRequest):
    connection, task = context.uow.connection, context.task
    check_ordinary_progress(task, expected_version=request.expected_version,
        expected_control_revision=request.expected_control_revision,
        expected_input_validity_revision=request.expected_input_validity_revision)
    keys = request.from_key, request.to_key
    rows = connection.execute(select(work_items).where(
        work_items.c.task_id == task["task_id"], work_items.c.declaration_id == task["declaration_id"],
        work_items.c.run_requirements_json["assignment"]["key"].astext.in_(keys),
    ).with_for_update()).all()
    if len(rows) != 2 or "integration" in keys:
        raise TaskBoundaryError("work_plan_transfer_invalid", status_code=422)
    items = {}
    for row in rows:
        if row.state in {"accepted", "failed", "cancelled"}:
            raise TaskBoundaryError("workspace_work_item_closed")
        if row.revision == MAX_REVISION:
            raise TaskBoundaryError("revision_exhausted")
        requirements = WorkItemRequirements.model_validate(row.run_requirements_json)
        items[requirements.assignment.key] = row, requirements
    declaration = read_declaration(connection, task)
    project_globs, protected_globs = read_writable_policy(connection, task["project_id"], declaration)
    source = items[request.from_key][1].assignment
    target = items[request.to_key][1].assignment
    if source.transferred_to is not None or target.transferred_to is not None:
        raise TaskBoundaryError("work_plan_transfer_invalid", status_code=422)
    path = request.path
    if (
        not is_glob_allowed(path, project_globs, protected_globs)
        or not is_glob_allowed(path, source.writable_globs, protected_globs)
    ):
        raise TaskBoundaryError("workspace_path_not_assigned")
    new_source_globs = tuple(item for item in source.writable_globs if not glob_covered_by(item, (path,)))
    if not new_source_globs:
        raise TaskBoundaryError("work_plan_last_path", status_code=422)
    if glob_covered_by(path, target.writable_globs):
        new_target_globs = target.writable_globs
    else:
        kept_target = tuple(item for item in target.writable_globs if not glob_covered_by(item, (path,)))
        new_target_globs = (*kept_target, path)
    if len(new_target_globs) > 128:
        raise TaskBoundaryError("work_plan_too_large", status_code=422)
    _require_idle_items(connection, task["task_id"], tuple(row.work_item_id for row in rows))

    update_task(context)
    for key, (row, requirements) in items.items():
        assignment = requirements.assignment
        globs = new_source_globs if key == request.from_key else new_target_globs
        assignment = assignment.model_copy(update={"writable_globs": globs, "plan_revision": context.task["version"]})
        updated = requirements.model_copy(update={"assignment": assignment, "submitted_candidate_id": None})
        update_work_item_by_id_in_uow(connection, row.work_item_id, {
            "revision": row.revision + 1,
            "state": "ready" if row.state in {"running", "submitted"} else row.state,
            "run_requirements_json": updated.model_dump(mode="json"),
        })
    refresh_work_dependencies(connection, task["task_id"])
    result = command_result(context, "planned", "work_plan_path_transferred")
    record_event(context, result, "task.work_plan_path_transferred", path_transfer=request)
    return result, 200
