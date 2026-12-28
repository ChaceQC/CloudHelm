"""Public Task-facing commands for specialist Agent roles (reviewer/verifier) and single-Run cancel."""

from __future__ import annotations

from hashlib import sha256
from uuid import uuid4

from sqlalchemy import select

from database.commands import lock_and_get, save_result
from database.notifications import AGENT_INPUTS_CHANNEL, AGENT_STREAM_CHANNEL, notify_in_uow
from database.readiness import assert_runtime_ready
from database.uow import UnitOfWork
from modules.tasks.command_support import TaskCommandContext, lock_task_access, update_task
from modules.common.errors import TaskBoundaryError
from modules.tasks.guards import check_ordinary_progress, task_resource
from modules.tasks.records import contract_digest
from modules.tasks.store import close_waiting_conditions_in_uow
from modules.tasks.tables import task_wait_conditions
from modules.agent_runtime.work_item_run import build_work_item_run_spec, read_work_item_run_inputs
from modules.identity.actors import validate_actor
from modules.identity.authorization import authorize_current
from modules.sync.events import append_event
from modules.tool_gateway.web_tools import filter_protocol_tools_in_uow
from packages.contracts.agent.review_agent import ReviewContext
from packages.contracts.agent.runtime import ContextPackage, RunPolicy, RuntimeStartRequest
from packages.contracts.agent.sessions import (
    AGENT_RUN_EVENT_SCHEMA,
    TASK_AGENT_EVENT_SCHEMA,
    AgentRunEventPayload,
    CancelAgentRunRequest,
    CancelAgentRunResult,
    StartReviewAgentRequest,
    StartVerificationAgentRequest,
    StopAgentSessionRequest,
    StopAgentSessionResult,
    TaskAgentCommandResult,
)
from packages.contracts.agent.tool_protocol import (
    NAMED_REVIEW_TOOL_PROTOCOL_REVISION,
    NAMED_TOOL_PROTOCOLS,
    NAMED_VERIFY_TOOL_PROTOCOL_REVISION,
)
from packages.contracts.agent.turns import RuntimeInput, TurnResult
from packages.contracts.agent.verification_agent import VerificationContext
from packages.contracts.common.primitives import Contract, Identifier
from packages.contracts.common.references import EngineeringRef
from packages.contracts.identity.auth import CommandEnvelope, CommandIntent, request_digest
from modules.agent_runtime.admission import check_new_run_budget
from modules.agent_runtime.model_config_store import (
    load_binding_for_policy,
    resolve_effective_run_options,
    resolve_selection_in_uow,
)
from modules.agent_runtime.operation_tables import agent_operation_waits
from modules.agent_runtime.registration import enqueue_prepared_run_in_uow, lock_run_work_item
from modules.agent_runtime.review import read_review_evidence_in_uow
from modules.agent_runtime.session_inputs import cancel_pending_inputs_in_uow
from modules.agent_runtime.session_timeline import pause_session_in_uow
from modules.agent_runtime.subagents import release_cancelled_subagent_work_item_in_uow
from modules.common.text_safety import safe_context_text
from modules.agent_runtime.session_store import (
    interrupt_queued_run_in_uow,
    request_active_run_cancel_in_uow,
)
from modules.agent_runtime.tables import agent_runs, agent_sessions
from modules.agent_runtime.verification import load_verification_context_in_uow


class _SessionStopDigestBody(Contract):
    session_id: Identifier
    request: StopAgentSessionRequest


def _close_session_waits_in_uow(connection, *, task_id: str, session_id: str, control_revision: int) -> int:
    waiting_ids = connection.scalars(
        select(agent_operation_waits.c.wait_condition_id)
        .join(
            task_wait_conditions,
            task_wait_conditions.c.wait_condition_id == agent_operation_waits.c.wait_condition_id,
        )
        .where(
            agent_operation_waits.c.session_id == session_id,
            task_wait_conditions.c.task_id == task_id,
            task_wait_conditions.c.state == "waiting",
        )
    ).all()
    if waiting_ids:
        close_waiting_conditions_in_uow(
            connection,
            task_id=task_id,
            wait_condition_ids=list(waiting_ids),
            control_revision=control_revision,
        )
    return len(waiting_ids)


def _interrupt_queued_session_stop_in_uow(
    context: TaskCommandContext,
    *,
    session,
    run_row,
    cancel_reason: str,
) -> tuple[StopAgentSessionResult, str]:
    uow, task, envelope = context.uow, context.task, context.envelope
    task_id, session_id, run_id = task["task_id"], session["session_id"], run_row["run_id"]
    history_ref = EngineeringRef(
        kind="history",
        object_id=session_id,
        revision=str(session["version"] + 1),
        digest=session["history_key"] or ("sha256:" + sha256(b"[]").hexdigest()),
        digest_algorithm="sha256",
    )
    turn = TurnResult(
        run_id=run_id,
        outcome="continue_required",
        history_delta=history_ref,
        request_records=(),
        wait_condition_refs=(),
        delivery_refs=(),
        reason_code="agent_run_cancelled",
    )
    run_result = {
        "state": "interrupted",
        "turn": turn.model_dump(mode="json"),
        "fenced_control_revision": task["control_revision"],
        "handoff": {
            "reason": "agent_run_cancelled",
            "summary": f"本轮执行尚未启动即已停止：{cancel_reason}",
            "next_action": "如需继续执行，可直接在会话中发送新消息。",
            "candidate_operation_id": None,
        },
    }
    interrupt_queued_run_in_uow(
        uow.connection,
        run_id=run_id,
        session_id=session_id,
        session_version=session["version"],
        cancel_reason=cancel_reason,
        run_result=run_result,
    )
    notify_in_uow(uow.connection, AGENT_STREAM_CHANNEL, run_id)
    notify_in_uow(uow.connection, AGENT_STREAM_CHANNEL, session_id)
    if session["session_kind"] == "subagent_write":
        release_cancelled_subagent_work_item_in_uow(uow, task=task, session=session)
    update_task(context)
    result = StopAgentSessionResult(
        command_id=envelope.command_id,
        task_id=task_id,
        session_id=session_id,
        code="agent_session_stopped",
        state="stopped",
        run_id=run_id,
    )
    save_result(uow.connection, envelope, result, status_code=200, authorization=context.authorization.envelope)
    append_event(
        uow.connection,
        command_id=envelope.command_id,
        project_id=task["project_id"],
        aggregate_kind="agent_run",
        aggregate_id=run_id,
        aggregate_version=run_row["request_count"] + 2,
        event_id="agent-run-finished-" + run_id,
        event_type="agent_run.finished",
        schema_version=AGENT_RUN_EVENT_SCHEMA,
        payload=AgentRunEventPayload(
            run_id=run_id,
            session_id=session_id,
            task_id=task_id,
            state="interrupted",
            outcome="continue_required",
            reason_code="agent_run_cancelled",
        ),
    )
    return result, run_row["workflow_id"]


def _stop_idle_session_in_uow(
    context: TaskCommandContext,
    *,
    session,
    had_pending_work: bool,
) -> StopAgentSessionResult:
    uow, task, envelope = context.uow, context.task, context.envelope
    task_id, session_id = task["task_id"], session["session_id"]
    if had_pending_work:
        if session["state"] not in {"completed", "paused"}:
            pause_session_in_uow(uow.connection, session_id=session_id)
        notify_in_uow(uow.connection, AGENT_STREAM_CHANNEL, session_id)
        if session["session_kind"] == "subagent_write":
            release_cancelled_subagent_work_item_in_uow(uow, task=task, session=session)
        update_task(context)
        result = StopAgentSessionResult(
            command_id=envelope.command_id,
            task_id=task_id,
            session_id=session_id,
            code="agent_session_stopped",
            state="stopped",
            run_id=None,
        )
    else:
        result = StopAgentSessionResult(
            command_id=envelope.command_id,
            task_id=task_id,
            session_id=session_id,
            code="agent_session_already_idle",
            state="already_idle",
            run_id=None,
        )
    save_result(uow.connection, envelope, result, status_code=200, authorization=context.authorization.envelope)
    return result


def stop_agent_session(
    engine,
    client,
    actor,
    task_id: str,
    session_id: str,
    request: StopAgentSessionRequest,
    *,
    idempotency_key: str,
) -> tuple[int, StopAgentSessionResult]:
    """停止指定会话当前正在排队或运行的执行，并清理待消费输入与未结束等待。"""
    validate_actor(actor)
    queued_workflow_to_cancel: str | None = None
    with UnitOfWork(engine) as uow:
        assert_runtime_ready(uow.connection, role="api")
        task, authorization = lock_task_access(uow, actor, task_id, "task.command")
        resource = task_resource(task)
        intent = CommandIntent(
            request_schema_revision="task-agent-session-stop-r1",
            caller=actor.principal,
            scope=resource.scope,
            target=resource.target_scope,
            action="task.command",
            expected_resource_revision=request.expected_version,
        )
        envelope = CommandEnvelope(
            **intent.model_dump(),
            command_id=uuid4().hex,
            idempotency_key=idempotency_key,
            request_digest=request_digest(
                intent,
                _SessionStopDigestBody(session_id=session_id, request=request),
            ),
        )
        previous = lock_and_get(uow.connection, envelope)
        if previous is not None:
            return previous.status_code, StopAgentSessionResult.model_validate(previous.result)
        context = TaskCommandContext(uow, actor, task, authorization, envelope)
        try:
            with uow.connection.begin_nested():
                check_ordinary_progress(
                    task,
                    expected_version=request.expected_version,
                    expected_control_revision=request.expected_control_revision,
                    expected_input_validity_revision=request.expected_input_validity_revision,
                    allowed_states=("active", "paused"),
                )
                # 严格保持锁序：tasks -> agent_sessions -> agent_runs。
                session = uow.connection.execute(
                    select(agent_sessions).where(
                        agent_sessions.c.session_id == session_id,
                        agent_sessions.c.task_id == task_id,
                        agent_sessions.c.deleted_at.is_(None),
                    ).with_for_update()
                ).mappings().one_or_none()
                if session is None:
                    raise TaskBoundaryError("agent_session_not_found", status_code=404)
                active_run = uow.connection.execute(
                    select(agent_runs)
                    .where(
                        agent_runs.c.session_id == session_id,
                        agent_runs.c.state.in_(("queued", "running")),
                    )
                    .order_by(agent_runs.c.created_at.desc(), agent_runs.c.run_id.desc())
                    .limit(1)
                    .with_for_update()
                ).mappings().one_or_none()
                cancelled_inputs = cancel_pending_inputs_in_uow(uow.connection, session_id=session_id)
                closed_waits = _close_session_waits_in_uow(
                    uow.connection,
                    task_id=task_id,
                    session_id=session_id,
                    control_revision=task["control_revision"],
                )
                cancel_reason = (
                    safe_context_text(request.reason)[:256]
                    if request.reason
                    else "有权限的用户已停止该会话。"
                )
                if active_run is not None and active_run["state"] == "queued":
                    result, queued_workflow_to_cancel = _interrupt_queued_session_stop_in_uow(
                        context,
                        session=session,
                        run_row=active_run,
                        cancel_reason=cancel_reason,
                    )
                    status_code = 200
                elif active_run is not None:
                    run_id = active_run["run_id"]
                    request_active_run_cancel_in_uow(
                        uow.connection,
                        run_id=run_id,
                        cancel_reason=cancel_reason,
                    )
                    notify_in_uow(uow.connection, AGENT_STREAM_CHANNEL, run_id)
                    notify_in_uow(uow.connection, AGENT_STREAM_CHANNEL, session_id)
                    notify_in_uow(uow.connection, AGENT_INPUTS_CHANNEL, session_id)
                    update_task(context)
                    result = StopAgentSessionResult(
                        command_id=envelope.command_id,
                        task_id=task_id,
                        session_id=session_id,
                        code="agent_session_stop_requested",
                        state="stop_requested",
                        run_id=run_id,
                    )
                    save_result(uow.connection, envelope, result, status_code=202, authorization=authorization.envelope)
                    status_code = 202
                else:
                    result = _stop_idle_session_in_uow(
                        context,
                        session=session,
                        had_pending_work=(cancelled_inputs > 0 or closed_waits > 0),
                    )
                    status_code = 200
        except TaskBoundaryError as error:
            result = StopAgentSessionResult(
                command_id=envelope.command_id,
                task_id=task_id,
                session_id=session_id,
                code=error.code,
                state="rejected",
            )
            save_result(
                uow.connection,
                envelope,
                result,
                status_code=error.status_code,
                authorization=authorization.envelope,
            )
            return error.status_code, result

    if queued_workflow_to_cancel is not None and client is not None and hasattr(client, "cancel_workflow"):
        try:
            client.cancel_workflow(queued_workflow_to_cancel)
        except Exception:
            pass
    return status_code, result


def cancel_agent_run(engine, client, actor, task_id: str, run_id: str, request: CancelAgentRunRequest, *, idempotency_key: str):
    """Cancel one queued or running Run without cancelling the owning Task.

    Queued runs transition immediately to interrupted (and best-effort cancel their DBOS workflow).
    Running runs record a durable cancel request while retaining active session exclusivity until
    the in-flight worker stops and commits any completed tool history and model request records.
    """
    validate_actor(actor)
    queued_workflow_to_cancel: str | None = None
    with UnitOfWork(engine) as uow:
        assert_runtime_ready(uow.connection, role="api")
        task, authorization = lock_task_access(uow, actor, task_id, "task.command")
        resource = task_resource(task)
        intent = CommandIntent(
            request_schema_revision="task-agent-run-cancel-r1",
            caller=actor.principal,
            scope=resource.scope,
            target=resource.target_scope,
            action="task.command",
            expected_resource_revision=request.expected_version,
        )
        envelope = CommandEnvelope(
            **intent.model_dump(),
            command_id=uuid4().hex,
            idempotency_key=idempotency_key,
            request_digest=request_digest(intent, request),
        )
        previous = lock_and_get(uow.connection, envelope)
        if previous is not None:
            return previous.status_code, CancelAgentRunResult.model_validate(previous.result)
        context = TaskCommandContext(uow, actor, task, authorization, envelope)
        try:
            with uow.connection.begin_nested():
                check_ordinary_progress(
                    task,
                    expected_version=request.expected_version,
                    expected_control_revision=request.expected_control_revision,
                    expected_input_validity_revision=request.expected_input_validity_revision,
                )
                session_id = uow.connection.scalar(
                    select(agent_runs.c.session_id).join(agent_sessions).where(
                        agent_runs.c.run_id == run_id,
                        agent_sessions.c.task_id == task_id,
                    )
                )
                if session_id is None:
                    raise TaskBoundaryError("agent_run_not_found", status_code=404)
                # Keep the same lock order as admission.current_run: tasks -> agent_sessions -> agent_runs.
                session = uow.connection.execute(
                    select(agent_sessions).where(
                        agent_sessions.c.session_id == session_id,
                    ).with_for_update()
                ).mappings().one()
                run_row = uow.connection.execute(
                    select(agent_runs).where(
                        agent_runs.c.run_id == run_id,
                    ).with_for_update()
                ).mappings().one()
                if run_row["state"] not in {"queued", "running"}:
                    raise TaskBoundaryError("agent_run_already_finished", status_code=409)
                cancel_reason = (
                    safe_context_text(request.reason)[:256]
                    if request.reason else "Cancelled by authorized operator."
                )
                if run_row["state"] == "queued":
                    history_ref = EngineeringRef(
                        kind="history",
                        object_id=session["session_id"],
                        revision=str(session["version"] + 1),
                        digest=session["history_key"],
                        digest_algorithm="sha256",
                    )
                    turn = TurnResult(
                        run_id=run_id,
                        outcome="continue_required",
                        history_delta=history_ref,
                        request_records=(),
                        wait_condition_refs=(),
                        delivery_refs=(),
                        reason_code="agent_run_cancelled",
                    )
                    run_result = {
                        "state": "interrupted",
                        "turn": turn.model_dump(mode="json"),
                        "fenced_control_revision": task["control_revision"],
                        "handoff": {
                            "reason": "agent_run_cancelled",
                            "summary": f"Run cancelled before start: {cancel_reason}",
                            "next_action": "Inspect any prior operations and continue or start a new Session when ready.",
                            "candidate_operation_id": None,
                        },
                    }
                    interrupt_queued_run_in_uow(
                        uow.connection,
                        run_id=run_id,
                        session_id=session["session_id"],
                        session_version=session["version"],
                        cancel_reason=cancel_reason,
                        run_result=run_result,
                    )
                    notify_in_uow(uow.connection, AGENT_STREAM_CHANNEL, run_id)
                    update_task(context)
                    result = CancelAgentRunResult(
                        command_id=envelope.command_id,
                        task_id=task_id,
                        session_id=session["session_id"],
                        run_id=run_id,
                        code="agent_run_cancelled",
                        state="interrupted",
                    )
                    save_result(uow.connection, envelope, result, status_code=200, authorization=authorization.envelope)
                    append_event(
                        uow.connection,
                        command_id=envelope.command_id,
                        project_id=task["project_id"],
                        aggregate_kind="agent_run",
                        aggregate_id=run_id,
                        aggregate_version=run_row["request_count"] + 2,
                        event_id="agent-run-finished-" + run_id,
                        event_type="agent_run.finished",
                        schema_version=AGENT_RUN_EVENT_SCHEMA,
                        payload=AgentRunEventPayload(
                            run_id=run_id,
                            session_id=session["session_id"],
                            task_id=task_id,
                            state="interrupted",
                            outcome="continue_required",
                            reason_code="agent_run_cancelled",
                        ),
                    )
                    queued_workflow_to_cancel = run_row["workflow_id"]
                    status_code = 200
                else:
                    # Run is actively executing: record durable cancellation intent and keep the
                    # active session constraint held until the worker physically stops and commits history.
                    request_active_run_cancel_in_uow(
                        uow.connection,
                        run_id=run_id,
                        cancel_reason=cancel_reason,
                    )
                    notify_in_uow(uow.connection, AGENT_STREAM_CHANNEL, run_id)
                    update_task(context)
                    result = CancelAgentRunResult(
                        command_id=envelope.command_id,
                        task_id=task_id,
                        session_id=session["session_id"],
                        run_id=run_id,
                        code="agent_run_cancel_requested",
                        state="cancel_requested",
                    )
                    save_result(uow.connection, envelope, result, status_code=202, authorization=authorization.envelope)
                    status_code = 202
        except TaskBoundaryError as error:
            result = CancelAgentRunResult(
                command_id=envelope.command_id,
                task_id=task_id,
                run_id=run_id,
                code=error.code,
                state="rejected",
            )
            save_result(uow.connection, envelope, result, status_code=error.status_code, authorization=authorization.envelope)
            return error.status_code, result

    if queued_workflow_to_cancel is not None and client is not None and hasattr(client, "cancel_workflow"):
        try:
            client.cancel_workflow(queued_workflow_to_cancel)
        except Exception:
            pass
    return status_code, result


def start_specialist_run(
    engine,
    client,
    actor,
    task_id: str,
    request: StartReviewAgentRequest | StartVerificationAgentRequest,
    *,
    role: str,
    idempotency_key: str,
):
    """Start or continue a bounded read-only Reviewer or controlled Verifier Agent Session."""
    validate_actor(actor)
    is_review = role == "reviewer"
    protocol = NAMED_REVIEW_TOOL_PROTOCOL_REVISION if is_review else NAMED_VERIFY_TOOL_PROTOCOL_REVISION
    schema = "task-agent-review-start-r1" if is_review else "task-agent-verify-start-r1"
    with UnitOfWork(engine) as uow:
        assert_runtime_ready(uow.connection, role="api")
        task, authorization = lock_task_access(uow, actor, task_id, "task.command")
        resource = task_resource(task)
        intent = CommandIntent(
            request_schema_revision=schema,
            caller=actor.principal,
            scope=resource.scope,
            target=resource.target_scope,
            action="task.command",
            expected_resource_revision=request.expected_version,
        )
        envelope = CommandEnvelope(
            **intent.model_dump(),
            command_id=uuid4().hex,
            idempotency_key=idempotency_key,
            request_digest=request_digest(intent, request),
        )
        previous = lock_and_get(uow.connection, envelope)
        if previous is not None:
            return previous.status_code, TaskAgentCommandResult.model_validate(previous.result)
        context = TaskCommandContext(uow, actor, task, authorization, envelope)
        try:
            with uow.connection.begin_nested():
                check_ordinary_progress(
                    task,
                    expected_version=request.expected_version,
                    expected_control_revision=request.expected_control_revision,
                    expected_input_validity_revision=request.expected_input_validity_revision,
                )
                authorize_current(uow, actor, resource, "resource.read")
                authorize_current(uow, actor, resource, "operation.query")
                permission_scopes = ("task.command", "resource.read", "operation.query")
                if not is_review:
                    authorize_current(uow, actor, resource, "fact.archive")
                    permission_scopes += ("fact.archive",)

                item = lock_run_work_item(uow.connection, task_id, request.work_item_id, starting=True)
                inputs = read_work_item_run_inputs(uow.connection, task, item)
                input_ref, declaration = inputs.input_set_ref, inputs.declaration
                session_id, version, history_key, policy, tools, binding = _specialist_session(
                    uow, task, envelope.command_id, request, role=role, protocol=protocol, declaration=declaration,
                )
                check_new_run_budget(uow.connection, task, declaration.budget, policy,
                                     item=item, assignment=None, binding=binding)
                update_task(context)

                history = EngineeringRef(
                    kind="history",
                    object_id=session_id,
                    revision=str(version),
                    digest=history_key,
                    digest_algorithm="sha256",
                )
                run_id = f"agent-{role}-" + envelope.command_id
                human_message = safe_context_text(request.human_message) if request.human_message else None
                review_ctx = (
                    ReviewContext(candidate_id=request.candidate_id, verification_report_id=request.verification_report_id)
                    if is_review else None
                )
                verify_ctx = (
                    VerificationContext(candidate_id=request.candidate_id, round_id=request.round_id, setup=request.setup)
                    if not is_review else None
                )
                package = ContextPackage(
                    context_id="context-" + envelope.command_id,
                    context_revision="1",
                    run_id=run_id,
                    input_set_ref=input_ref,
                    work_item_id=item["work_item_id"],
                    work_item_revision=item["revision"],
                    work_item_spec=build_work_item_run_spec(uow.connection, item, inputs, None),
                    requirement_ref=declaration.requirement_ref,
                    acceptance_assets_ref=declaration.acceptance_assets_ref,
                    source_ref=declaration.source_ref,
                    baseline_commit=declaration.source_ref.revision,
                    starting_history_ref=history,
                    tool_names=tools,
                    permission_revision=authorization.envelope.permission_revision,
                    permission_scopes=permission_scopes,
                    budget_limit=declaration.budget.amount,
                    budget_currency=declaration.budget.currency,
                    review=review_ctx,
                    verification=verify_ctx,
                    human_message=human_message,
                )
                incoming = RuntimeInput(
                    task_id=task_id,
                    session_id=session_id,
                    run_id=run_id,
                    expected_session_version=version,
                    expected_task_control_revision=task["control_revision"],
                    expected_input_validity_revision=task["input_validity_revision"],
                    context_package=EngineeringRef(
                        kind="context",
                        object_id=package.context_id,
                        revision="1",
                        digest=contract_digest(package),
                        digest_algorithm="sha256",
                    ),
                    input_set=input_ref,
                    committed_history=history,
                )
                runtime_request = RuntimeStartRequest(runtime_input=incoming, context=package, policy=policy)
                if is_review:
                    read_review_evidence_in_uow(uow, actor, task, runtime_request)
                else:
                    load_verification_context_in_uow(uow, actor, task, runtime_request)

                result = TaskAgentCommandResult(
                    command_id=envelope.command_id,
                    task_id=task_id,
                    code="agent_run_queued",
                    state="queued",
                    session_id=session_id,
                    run_id=run_id,
                    workflow_id="agent-" + sha256(run_id.encode("utf-8")).hexdigest(),
                )
                save_result(uow.connection, envelope, result, status_code=202, authorization=authorization.envelope)
                enqueue_prepared_run_in_uow(
                    uow, client, envelope.command_id, runtime_request, new_session=request.session_id is None,
                )
                append_event(
                    uow.connection,
                    command_id=envelope.command_id,
                    project_id=task["project_id"],
                    aggregate_kind="task",
                    aggregate_id=task_id,
                    aggregate_version=context.task["version"],
                    event_type="task.agent_run_queued",
                    schema_version=TASK_AGENT_EVENT_SCHEMA,
                    payload=result,
                )
                return 202, result
        except TaskBoundaryError as error:
            result = TaskAgentCommandResult(
                command_id=envelope.command_id,
                task_id=task_id,
                code=error.code,
                state="rejected",
            )
            save_result(uow.connection, envelope, result, status_code=error.status_code, authorization=authorization.envelope)
            return error.status_code, result


def _specialist_session(uow, task, command_id: str, request, *, role: str, protocol: str, declaration):
    if request.session_id is not None:
        session = uow.connection.execute(
            select(agent_sessions).where(
                agent_sessions.c.session_id == request.session_id,
                agent_sessions.c.task_id == task["task_id"],
                agent_sessions.c.deleted_at.is_(None),
            ).with_for_update()
        ).mappings().one_or_none()
        if session is None or session["version"] != request.expected_session_version:
            raise TaskBoundaryError("agent_session_version_conflict")
        active = uow.connection.scalar(
            select(agent_runs.c.run_id).where(
                agent_runs.c.session_id == session["session_id"],
                agent_runs.c.state.in_(("queued", "running")),
            ).limit(1)
        )
        if active is not None:
            raise TaskBoundaryError("agent_session_has_active_run")
        previous = uow.connection.scalar(
            select(agent_runs.c.start_json).where(
                agent_runs.c.session_id == session["session_id"],
            ).order_by(agent_runs.c.created_at.desc(), agent_runs.c.run_id.desc()).limit(1)
        )
        old = RuntimeStartRequest.model_validate(previous)
        if old.policy.role != role or old.context.work_item_id != request.work_item_id:
            raise TaskBoundaryError("agent_session_work_item_mismatch")
        if (request.model_config_id is not None and request.model_config_id != old.policy.model_config_id) or (
            request.model_name is not None and request.model_name != old.policy.model_name
        ) or (
            request.reasoning_effort is not None and request.reasoning_effort != old.policy.reasoning_effort
        ) or (
            request.service_tier is not None and request.service_tier != old.policy.service_tier
        ):
            raise TaskBoundaryError("agent_epoch_policy_change_requires_new_session")
        if {"max_output_tokens"} & request.model_fields_set and request.max_output_tokens is not None:
            raise TaskBoundaryError("agent_session_policy_change_requires_new_session")
        if role == "reviewer":
            if (old.context.review is None
                    or old.context.review.candidate_id != request.candidate_id
                    or old.context.review.verification_report_id != request.verification_report_id):
                raise TaskBoundaryError("agent_epoch_policy_change_requires_new_session")
        else:
            if (old.context.verification is None
                    or old.context.verification.candidate_id != request.candidate_id
                    or old.context.verification.round_id != request.round_id):
                raise TaskBoundaryError("agent_epoch_policy_change_requires_new_session")
        policy = old.policy.model_copy(update={"epoch_id": session["epoch_id"]})
        binding = load_binding_for_policy(uow.connection, policy, project_id=task["project_id"])
        tools = filter_protocol_tools_in_uow(
            uow.connection, task, policy.tool_protocol_revision, declaration=declaration,
        )
        return session["session_id"], session["version"], session["history_key"], policy, tools, binding

    if request.expected_session_version != 0:
        raise TaskBoundaryError("agent_initial_policy_required", status_code=422)
    binding = resolve_selection_in_uow(
        uow.connection,
        task["project_id"],
        model_config_id=request.model_config_id,
        model_name=request.model_name,
    )
    resolved_max_output = (
        binding.model.max_output_tokens
        if request.max_output_tokens is None
        else request.max_output_tokens
    )
    if resolved_max_output > binding.model.max_output_tokens:
        raise TaskBoundaryError("agent_model_output_limit_exceeded", status_code=422)
    secret_ref = (
        EngineeringRef(
            kind="secret_version",
            object_id=binding.config_id,
            revision=binding.secret_version_id,
            authority="model-configs",
        )
        if binding.auth_mode == "secret_store" and binding.secret_version_id is not None
        else None
    )
    effective_effort, effective_tier = resolve_effective_run_options(
        binding,
        reasoning_effort=request.reasoning_effort,
        service_tier=request.service_tier,
    )
    policy = RunPolicy(
        model_config_id=binding.config_id,
        model_config_revision=binding.config_revision,
        model_name=binding.model.model_id,
        secret_version_ref=secret_ref,
        reasoning_effort=effective_effort,
        service_tier=effective_tier,
        epoch_id=f"agent-{role}-r2",
        role=role,
        tool_protocol_revision=protocol,
        max_output_tokens=resolved_max_output,
    )
    tools = filter_protocol_tools_in_uow(uow.connection, task, protocol, declaration=declaration)
    return f"agent-{role}-session-" + command_id, 0, "sha256:" + sha256(b"[]").hexdigest(), policy, tools, binding
