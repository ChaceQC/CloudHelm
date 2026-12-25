"""手动启动与 Worker 派发共用任务锁、命令记录和 Run 入队事务。"""

from hashlib import sha256
from uuid import uuid4

from sqlalchemy import select, update

from database.commands import get_by_id, lock_and_get, save_result
from database.readiness import assert_runtime_ready
from database.uow import UnitOfWork
from modules.agent_runtime.operation_tables import agent_operation_waits
from modules.agent_runtime.tables import agent_runs, agent_sessions
from modules.collaboration.autopilot import has_active_handoff, progress_blocker
from modules.collaboration.command_support import TaskAccessContext, TaskCommandContext, lock_task_access
from modules.collaboration.errors import TaskBoundaryError
from modules.collaboration.facts import read_declaration
from modules.collaboration.guards import task_resource
from modules.collaboration.lifecycle_commands import ready_initial_work_item
from modules.collaboration.records import validate_declaration_references
from modules.collaboration.tables import task_wait_conditions, work_items
from modules.identity.actors import validate_actor
from modules.operations.investigation_tables import incident_investigations
from modules.projects.tables import projects
from modules.workflow.autopilot import AutopilotContext, AutopilotOutcome
from packages.contracts.p0.identity_contracts import CommandEnvelope, CommandIntent, request_digest
from packages.contracts.p2.task_agent import StartTaskAgentRequest, TaskAgentCommandResult

AUTO_CONTINUE_REASONS = frozenset({
    "agent_continue_required", "turn_limit_reached", "agent_run_deadline_exceeded", "agent_output_token_limit",
})


def agent_starter(ctx: AutopilotContext):
    from modules.agent_runtime.task_entry import TaskAgentApplication

    runtime = ctx.runtime
    if runtime.engineering is not None:
        registry = getattr(runtime.engineering, "registry", None)
        registration = getattr(registry, "registration", None)
        preview = getattr(runtime.engineering, "preview_installation", None)
    else:
        registration = getattr(runtime.agent_runtime, "engineering_registration", None)
        preview = getattr(runtime.agent_runtime, "preview_installation", None)
    return TaskAgentApplication(runtime.engine, runtime.control_engine, runtime.client,
        engineering_registration=registration, preview_installation=preview, runtime_role="worker")


def lock_agent_start(uow, actor, task_id, runtime_role) -> TaskAccessContext:
    validate_actor(actor)
    assert_runtime_ready(uow.connection, role=runtime_role)
    task, authorization = lock_task_access(uow, actor, task_id, "task.command")
    return TaskAccessContext(uow, actor, task, authorization)


def start_agent_in_uow(access, request, key, starter, *, command_id=None, pending=False, manual=False):
    uow, task = access.uow, access.task
    resource = task_resource(task)
    intent = CommandIntent(
        request_schema_revision="p2-task-agent-start-r3", caller=access.actor.principal,
        scope=resource.scope, target=resource.target_scope, action="task.command",
        expected_resource_revision=request.expected_version,
    )
    envelope = CommandEnvelope(
        **intent.model_dump(), command_id=command_id or uuid4().hex,
        idempotency_key=key, request_digest=request_digest(intent, request),
    )
    previous = lock_and_get(uow.connection, envelope)
    if previous is not None:
        return previous.status_code, TaskAgentCommandResult.model_validate(previous.result)
    context = TaskCommandContext(uow, access.actor, task, access.authorization, envelope)
    try:
        with uow.connection.begin_nested():
            if has_active_handoff(uow.connection, task["task_id"]):
                raise TaskBoundaryError("workspace_write_ownership_conflict")
            if pending:
                # 任务可能在第一个工作项就绪前暂停。恢复时和首次派发一起提交。
                declaration = read_declaration(uow.connection, task)
                validate_declaration_references(uow.connection, task["project_id"], declaration)
                ready_initial_work_item(uow.connection, task)
            result = starter.queue_run_in_uow(context, request)
            if manual and request.session_id is not None:
                uow.connection.execute(update(agent_sessions).where(
                    agent_sessions.c.session_id == request.session_id,
                ).values(auto_continue_rounds=0))
            return 202, result
    except TaskBoundaryError as error:
        result = TaskAgentCommandResult(command_id=envelope.command_id, task_id=task["task_id"],
                                        code=error.code, state="rejected")
        save_result(uow.connection, envelope, result, status_code=error.status_code,
                    authorization=access.authorization.envelope)
        return error.status_code, result


def _rejection(code: str) -> AutopilotOutcome:
    if code in {"task_paused", "input_not_current", "workspace_write_ownership_conflict",
                "rework_needs_decision", "model_budget_exhausted", "model_pricing_unavailable",
                "agent_budget_currency_unsupported", "agent_model_secret_unavailable",
                "agent_model_configuration_not_configured", "agent_model_configuration_disabled",
                "agent_model_configuration_not_found", "agent_model_configuration_unsupported"}:
        return AutopilotOutcome("waiting_user", code)
    if code in {"agent_operation_waiting", "agent_work_item_has_active_run"}:
        return AutopilotOutcome("waiting_external", code)
    return AutopilotOutcome("failed", code)


def _command_id(ctx, key):
    return "auto-run-" + sha256(f"{ctx.workflow_id}:{key}".encode("utf-8")).hexdigest()


def recover_work_item_run(connection, ctx, key, queued_code) -> AutopilotOutcome | None:
    # 派发提交后任务版本已经改变，重放时不能拿新版本重新计算原命令的摘要。
    previous = get_by_id(connection, _command_id(ctx, key))
    if previous is None:
        return None
    result = TaskAgentCommandResult.model_validate(previous.result)
    if result.task_id != ctx.subject_id or previous.envelope.caller != ctx.actor.principal:
        return AutopilotOutcome("failed", "agent_run_identity_conflict")
    if previous.status_code != 202:
        return _rejection(result.code)
    # 工具返回后创建的下一轮也会沿用 source_command_id，只查启动命令确认的那一轮。
    run = connection.execute(select(
        agent_runs.c.state, agent_runs.c.result_json["turn"]["reason_code"].astext.label("reason"),
    ).join(agent_sessions).where(
        agent_sessions.c.task_id == result.task_id,
        agent_runs.c.run_id == result.run_id, agent_runs.c.session_id == result.session_id,
        agent_runs.c.source_command_id == result.command_id, agent_runs.c.workflow_id == result.workflow_id,
    )).one_or_none()
    if run is None:
        return AutopilotOutcome("failed", "agent_run_not_found")
    if run.state in {"queued", "running"}:
        return AutopilotOutcome("waiting_external", queued_code)
    if run.state != "succeeded":
        return AutopilotOutcome("failed", run.reason or "agent_run_not_succeeded")
    if run.reason in {"agent_human_decision_required", "agent_no_progress", "agent_rework_suggested"}:
        return AutopilotOutcome("waiting_user", run.reason)
    if run.reason in AUTO_CONTINUE_REASONS or run.reason in {"agent_plan_ready", "agent_candidate_ready"}:
        return AutopilotOutcome("ready", run.reason)
    waiting = connection.scalar(select(agent_operation_waits.c.wait_condition_id).join(task_wait_conditions).where(
        agent_operation_waits.c.from_run_id == result.run_id,
        agent_operation_waits.c.continuation_run_id.is_(None), task_wait_conditions.c.state == "waiting",
    ).limit(1))
    if waiting is not None:
        return AutopilotOutcome("waiting_external", run.reason)
    return AutopilotOutcome("completed", run.reason or "agent_run_finished")


def start_work_item_run(
    ctx: AutopilotContext, starter, work_item_id: str | None = None, *, role: str | None = None,
    session_id: str | None = None, expected_session_version: int = 0, idempotency_key: str,
    human_message: str | None = None, queued_code: str = "agent_run_queued",
    automatic_continuation: bool = False,
) -> AutopilotOutcome:
    with UnitOfWork(starter.engine) as uow:
        access = lock_agent_start(uow, ctx.actor, ctx.subject_id, starter.runtime_role)
        task = access.task
        if access.authorization.envelope.permission_revision != ctx.expected_permission_revision:
            return AutopilotOutcome("waiting_user", "permission_revision_changed")
        blocked = progress_blocker(task, ctx.expected_control_revision, ctx.expected_input_validity_revision)
        if blocked is not None:
            return blocked
        initial = work_item_id is None
        if initial:
            role = "coordinator" if task["collaboration_mode"] == "multi" else "developer"
            queued_code = f"initial_{role}_queued"
        previous = recover_work_item_run(uow.connection, ctx, idempotency_key, queued_code)
        if previous is not None:
            return previous
        if automatic_continuation:
            remaining = uow.connection.scalar(select(
                projects.c.max_auto_continue_rounds - agent_sessions.c.auto_continue_rounds,
            ).select_from(projects.join(
                agent_sessions, agent_sessions.c.session_id == session_id,
            )).where(projects.c.project_id == task["project_id"]))
            if remaining is not None and remaining <= 0:
                return AutopilotOutcome("waiting_user", "auto_continue_limit_reached")
        pending = False
        if initial:
            if uow.connection.scalar(select(incident_investigations.c.incident_id).where(
                    incident_investigations.c.task_id == ctx.subject_id).limit(1)) is not None:
                return AutopilotOutcome("failed", "task_not_autopilot_eligible")
            if uow.connection.scalar(select(agent_sessions.c.session_id).where(
                    agent_sessions.c.task_id == ctx.subject_id, agent_sessions.c.deleted_at.is_(None),
            ).limit(1)) is not None:
                return AutopilotOutcome("completed", "initial_agent_already_started")
            item = uow.connection.execute(select(work_items.c.work_item_id, work_items.c.state).where(
                work_items.c.task_id == ctx.subject_id, work_items.c.declaration_id == task["declaration_id"],
                work_items.c.run_requirements_json["assignment"].astext.is_(None),
            )).one_or_none()
            if item is None or item.state not in {"pending", "ready"}:
                return AutopilotOutcome("failed", "initial_work_item_not_ready")
            work_item_id, pending = item.work_item_id, item.state == "pending"
        request = StartTaskAgentRequest(
            expected_version=task["version"], expected_control_revision=task["control_revision"],
            expected_input_validity_revision=task["input_validity_revision"],
            work_item_id=work_item_id, role=role, session_id=session_id,
            expected_session_version=expected_session_version, human_message=human_message,
        )
        status, result = start_agent_in_uow(
            access, request, idempotency_key, starter, command_id=_command_id(ctx, idempotency_key), pending=pending,
        )
        if status != 202:
            return _rejection(result.code)
        if automatic_continuation:
            uow.connection.execute(update(agent_sessions).where(
                agent_sessions.c.session_id == result.session_id,
            ).values(auto_continue_rounds=agent_sessions.c.auto_continue_rounds + 1))
        return AutopilotOutcome("waiting_external", queued_code)
