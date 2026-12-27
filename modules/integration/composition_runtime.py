"""在工程队列执行一次组合。重启后从原工作区操作和候选记录继续。"""

from functools import partial

from sqlalchemy import select

from database.commands import commands, get_by_id
from database.uow import UnitOfWork
from modules.tasks.autopilot import enqueue_autopilot
from modules.tasks.command_support import TaskCommandContext, lock_task_access, update_task
from modules.common.errors import TaskBoundaryError
from modules.tasks.guards import check_ordinary_progress, read_task, task_resource
from modules.tasks.records import contract_digest
from modules.tasks.work_dependencies import block_composition
from modules.identity.actors import actor_for_command
from modules.identity.authorization import authorize_current
from modules.common.errors import IdentityError
from modules.sync.tables import event_log
from modules.workflow.engineering import engineering_binding_matches
from modules.workspaces.commands import accept_workspace_command_in_uow
from modules.workspaces.operations import read_workspace_operation, read_workspace_row
from modules.workspaces.receipts import read_workspace_registration
from modules.common.errors import WorkspaceFileError
from packages.contracts.integration.composition import CompositionView
from packages.contracts.workflow.commands import EngineeringWorkflowDispatch
from packages.contracts.workspaces.candidates import workspace_runtime_scope_id
from .combine_files import CombineFilesError, combine_files
from .composition import SCHEMA, current_selection, latest_composition, record_composition
from .composition_workspace import apply_files


def _load_plan(connection, operation_id):
    raw = connection.scalar(select(event_log.c.payload).where(
        event_log.c.correlation_id == operation_id,
        event_log.c.schema_version == SCHEMA,
        event_log.c.event_type == "task.composition_queued",
    ).order_by(event_log.c.created_at.desc(), event_log.c.event_id.desc()).limit(1))
    if raw is None:
        raise TaskBoundaryError("composition_not_found", status_code=404)
    plan = CompositionView.model_validate(raw)
    dispatch = EngineeringWorkflowDispatch(command_id=plan.command_id, operation_id=operation_id,
        workflow_id="engineering-" + operation_id, business_kind="project", business_id=operation_id,
        advance_revision=plan.version, workflow_name="integration.compose.v1", request_digest=contract_digest(plan))
    if not engineering_binding_matches(connection, dispatch):
        raise TaskBoundaryError("composition_binding_mismatch")
    return plan


def _inputs(uow, plan):
    actor = actor_for_command(uow, plan.command_id)
    task, _ = lock_task_access(uow, actor, plan.task_id, "workspace.write")
    for action in ("task.command", "candidate.submit", "operation.query"):
        authorize_current(uow, actor, task_resource(task), action)
    check_ordinary_progress(task, expected_version=task["version"], expected_control_revision=plan.control_revision,
                            expected_input_validity_revision=plan.input_validity_revision)
    candidate_ids = {item.key: item.candidate_id for item in plan.sources}
    row, item, sources, selections, source, input_ref = current_selection(uow.connection, task, candidate_ids)
    if (sources != plan.sources or input_ref != plan.input_set_ref or row["work_item_id"] != plan.work_item_id
            or item.dependency_candidates != candidate_ids):
        raise TaskBoundaryError("composition_inputs_changed")
    return source, selections, row


def _workspace_guard_for_plan(task, plan, workspace) -> dict[str, object]:
    """按锁定的任务、组合计划与工作区行构造内部工作区命令前置条件。"""
    return {
        "expected_version": task["version"],
        "expected_control_revision": plan.control_revision,
        "expected_input_validity_revision": plan.input_validity_revision,
        "input_set_ref": plan.input_set_ref,
        "expected_workspace_revision": workspace["workspace_revision"],
        "expected_write_generation": workspace["write_generation"],
    }


def _submit(engineering, plan, step, request_type, **fields):
    """子操作和原工作流共享恢复入口。即使上次结果未返回，也始终先查原编号。"""
    key = plan.operation_id + "-" + step
    with UnitOfWork(engineering.engine) as uow:
        actor = actor_for_command(uow, plan.command_id)
        task, _ = lock_task_access(uow, actor, plan.task_id, "workspace.write")
        op = uow.connection.scalar(select(commands.c.result_json["operation_id"].astext).where(
            commands.c.project_id == plan.project_id, commands.c.resource_id == plan.task_id,
            commands.c.idempotency_key == key, commands.c.subject_id == actor.principal.subject_id,
            commands.c.caller_kind == actor.principal.kind, commands.c.delegator_id == actor.principal.delegator_id))
        if op is not None:
            intent, _ = read_workspace_operation(uow.connection, op)
            if intent.composition_command_id != plan.command_id:
                raise TaskBoundaryError("composition_binding_mismatch")
            registered = read_workspace_registration(uow.connection, intent)
            if registered is not None:
                if not registered.applicable:
                    raise TaskBoundaryError("composition_inputs_changed")
                return registered
        else:
            workspace = read_workspace_row(uow.connection, plan.workspace_id, for_update=True)
            request = request_type(**_workspace_guard_for_plan(task, plan, workspace), **fields)
            accepted = accept_workspace_command_in_uow(uow, actor, plan.task_id, request, idempotency_key=key,
                workspace_id=plan.workspace_id, runtime_scope_for=workspace_runtime_scope_id)
            if accepted.status_code != 202:
                raise TaskBoundaryError(accepted.body.code)
            op = accepted.body.operation_id
    return _execute_operation(engineering, op)


def _execute_operation(engineering, operation_id):
    result = engineering.workspace_operation(operation_id)
    if result["state"] != "registered":
        raise TaskBoundaryError(result["code"])
    with UnitOfWork(engineering.engine) as uow:
        intent, _ = read_workspace_operation(uow.connection, operation_id)
        registered = read_workspace_registration(uow.connection, intent)
        if registered is None or not registered.applicable:
            raise TaskBoundaryError("composition_inputs_changed")
        return registered


def _combine(engineering, plan):
    with UnitOfWork(engineering.engine) as uow:
        source, selections, _ = _inputs(uow, plan)
        # 正常执行时为空。上次进程可能在落盘之后、结果登记之前结束。
        previous = uow.connection.scalars(select(event_log.c.payload["result"]["operation_id"].astext).where(
            event_log.c.aggregate_id == plan.workspace_id, event_log.c.event_type == "workspace.operation_accepted",
            event_log.c.payload["composition_command_id"].astext == plan.command_id))
        pending = [op for op in previous if read_workspace_registration(
            uow.connection, read_workspace_operation(uow.connection, op)[0]) is None]
    for op in pending:
        _execute_operation(engineering, op)
    with engineering.registry.admit(0) as storage, engineering._git_for_source(storage, source) as git:
        combined = combine_files(git, source, selections)
    candidate = apply_files(engineering, plan, source, combined, partial(_submit, engineering, plan))
    return candidate, combined.owners


def execute_composition(engineering, operation_id: str) -> dict:
    with UnitOfWork(engineering.engine) as uow:
        plan = _load_plan(uow.connection, operation_id)
        result = uow.connection.scalar(select(event_log.c.payload).where(
            event_log.c.project_id == plan.project_id,
            event_log.c.correlation_id == operation_id,
            event_log.c.schema_version == SCHEMA,
            event_log.c.event_type.in_(("task.composition_ready", "task.composition_blocked")),
        ).order_by(event_log.c.created_at.desc(), event_log.c.event_id.desc()).limit(1))
        if result:
            return {"operation_id": operation_id, "state": result["state"], "code": result["code"]}
    try:
        candidate, owners = _combine(engineering, plan)
        outcome = dict(state="ready", code="composition_ready", candidate_id=candidate.candidate_id,
                       candidate_commit=candidate.candidate_commit, file_owners=owners)
    except CombineFilesError as error:
        outcome = dict(state="blocked", code=error.code, conflict_path=error.path, conflict_owners=error.owners)
    except (TaskBoundaryError, WorkspaceFileError, IdentityError) as error:
        outcome = dict(state="blocked", code=error.code)
    with UnitOfWork(engineering.engine) as uow:
        actor = actor_for_command(uow, plan.command_id)
        task = read_task(uow.connection, plan.task_id, for_update=True)
        if latest_composition(uow.connection, task) != plan:
            raise TaskBoundaryError("composition_inputs_changed")
        # 组合期间来源可能已经改变。失败结果也要核对，不能覆盖新分工或触发返工。
        try:
            _, _, item = _inputs(uow, plan)
        except (TaskBoundaryError, IdentityError) as error:
            item = None
            outcome = dict(state="blocked", code=error.code)
        if item is not None and outcome["state"] == "blocked":
            block_composition(uow.connection, task, item)
        command = get_by_id(uow.connection, plan.command_id)
        context = TaskCommandContext(uow, actor, task, None, command.envelope)
        update_task(context)
        record_composition(uow.connection, context.task, plan.model_copy(update=outcome))
        if item is not None and engineering.client is not None:
            enqueue_autopilot(
                uow,
                engineering.client,
                "task.after_composition",
                plan.task_id,
                plan.command_id,
                f"auto-after-compose-{plan.operation_id}",
                trigger_kind="composition_finished",
                related_object_kind="composition",
                related_object_id=plan.operation_id,
            )
    return {"operation_id": operation_id, "state": outcome["state"], "code": outcome["code"]}
