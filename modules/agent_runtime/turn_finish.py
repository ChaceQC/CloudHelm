"""Run 收尾事务：归档历史、核验交付、更新会话状态并兜底衔接等待或新输入。"""

from __future__ import annotations

from contextlib import nullcontext
from typing import Any

from sqlalchemy import func, select, update

from database.commands import get_by_id
from database.notifications import AGENT_STREAM_CHANNEL, notify_in_uow
from database.uow import UnitOfWork
from modules.common.errors import IdentityError, TaskBoundaryError
from modules.common.text_safety import safe_context_text
from modules.identity.actors import actor_for_command
from modules.sync.events import append_event
from modules.tasks.command_support import TaskCommandContext, command_result, lock_task_access, update_task
from modules.tasks.guards import read_task
from modules.workspaces.handoff_gates import active_handoff
from modules.workspaces.tables import current_workspaces as workspaces
from packages.contracts.agent.runtime import ReadonlyRuntimeInput, RuntimeStartRequest
from packages.contracts.agent.sessions import AGENT_RUN_EVENT_SCHEMA, AgentRunEventPayload
from packages.contracts.agent.turns import TurnResult
from packages.contracts.common.references import EngineeringRef
from packages.contracts.tasks.requests import TASK_EVENT_SCHEMA
from .agent_start import AUTO_CONTINUE_REASONS
from .agent_waits import resume_ready_waits_in_uow
from .development import (
    promote_unannounced_submitted_candidate_in_uow,
    resolve_candidate_handoff_in_uow,
    restore_untouched_candidate_in_uow,
)
from .input_scope import request_for_current_input
from .operations import operation_payload_digest, register_wait_in_uow
from .review import resolve_review_handoff_in_uow
from .run_results import archive_history, finish_readonly
from .sdk_protocol import CONTINUOUS_CHAT_ROLES
from .session_inputs import cancel_pending_inputs_in_uow, enqueue_pending_input_continuation_in_uow
from .stream_store import mark_archived_stream_seq_in_uow
from .subagent_ops import notify_parent_subagent_waits_in_uow, release_cancelled_subagent_work_item_in_uow
from .tables import agent_runs, agent_sessions
from .verification import resolve_verification_handoff_in_uow

_IDLE_CONTINUE_REASONS = frozenset({
    "agent_candidate_ready",
    "agent_verification_report_ready",
    "agent_verification_continue_required",
    "agent_review_feedback_ready",
    "agent_review_continue_required",
    *AUTO_CONTINUE_REASONS,
})
_DELIVERY_REASONS = frozenset({
    "agent_candidate_ready",
    "agent_verification_report_ready",
    "agent_review_feedback_ready",
})


def _resolve_interruption(
    uow, task, run, request, *, failure: str | None, handoff: dict[str, Any] | None,
    pending: tuple[tuple[str, str], ...], authorized: bool,
) -> tuple[bool, str | None, RuntimeStartRequest]:
    run_cancelled = (
        run.get("cancel_requested_at") is not None
        or failure == "agent_run_cancelled"
        or (handoff is not None and handoff.get("reason") == "agent_run_cancelled")
    )
    current = (
        not run_cancelled and authorized and task["state"] in {"active", "paused"}
        and not task["ordinary_progress_closed"]
        and task["cancel_requested_at"] is None and task["input_status"] == "valid"
        and task["control_revision"] == request.runtime_input.expected_task_control_revision
    )
    if current:
        try:
            request = request_for_current_input(uow.connection, task, request)
        except TaskBoundaryError:
            current = False
    interruption = None
    if run_cancelled:
        interruption = "agent_run_cancelled"
    elif not current:
        interruption = "agent_result_requires_review"
    elif request.policy.role in {"developer", "subagent_write"}:
        workspace_id = uow.connection.scalar(select(workspaces.c.workspace_id).where(
            workspaces.c.task_id == task["task_id"],
            workspaces.c.work_item_id == request.context.work_item_id,
        ))
        if workspace_id is not None and active_handoff(uow.connection, workspace_id) is not None:
            interruption = "workspace_handoff_active"
    if interruption is None and not pending and (
        task["state"] == "paused" or failure == "task_paused"
        or (handoff is not None and handoff.get("reason") == "task_paused")
    ):
        interruption = "task_paused"
    return run_cancelled, interruption, request


def _resolve_deliveries_in_uow(
    uow, task, actor, authorization, stored, run, request, handoff, *,
    current: bool, run_cancelled: bool, failure: str | None, authorized: bool,
    has_pending: bool = False,
) -> tuple[dict[str, Any] | None, Any, tuple[EngineeringRef, ...]]:
    candidate_restored = False
    if current and failure is None and handoff is not None:
        if not has_pending:
            handoff = promote_unannounced_submitted_candidate_in_uow(uow, task, run, request, handoff)
        try:
            with uow.connection.begin_nested():
                candidate_restored = bool(resolve_candidate_handoff_in_uow(uow, run, request, handoff, task=task))
                resolve_verification_handoff_in_uow(uow, run, request, handoff)
                resolve_review_handoff_in_uow(uow, run, request, handoff)
        except (TaskBoundaryError, IdentityError) as error:
            extra = (
                {"report_id": None} if request.context.verification
                else {"review": None} if request.context.review
                else {"candidate_operation_id": None}
            )
            handoff = {**handoff, "reason": error.code, **extra}
    elif (
        (run_cancelled or failure is not None)
        and authorized and request.policy.role == "developer"
        and task["state"] == "active" and not task["ordinary_progress_closed"]
        and task["cancel_requested_at"] is None and task["input_status"] == "valid"
        and task["control_revision"] == request.runtime_input.expected_task_control_revision
    ):
        try:
            with uow.connection.begin_nested():
                candidate_restored = restore_untouched_candidate_in_uow(uow, task, request)
        except (TaskBoundaryError, IdentityError):
            candidate_restored = False

    if candidate_restored and authorized:
        from packages.contracts.tasks.results import TaskChangedEvent

        envelope = get_by_id(uow.connection, stored["source_command_id"]).envelope
        task_ctx = TaskCommandContext(uow, actor, task, authorization, envelope)
        update_task(task_ctx)
        task = task_ctx.task
        append_event(
            uow.connection, command_id=stored["source_command_id"], project_id=task["project_id"],
            aggregate_kind="task", aggregate_id=task["task_id"], aggregate_version=task["version"],
            event_id="agent-run-submitted-" + run["run_id"], event_type="task.work_item_submitted",
            schema_version=TASK_EVENT_SCHEMA,
            payload=TaskChangedEvent(result=command_result(task_ctx, "ready", "work_item_candidate_submitted")),
        )
    delivery_refs: tuple[EngineeringRef, ...] = ()
    if current and failure is None and handoff is not None and handoff.get("reason") in _DELIVERY_REASONS:
        revision = (
            "agent-review-r1" if request.context.review
            else "agent-verification-r1" if request.context.verification
            else "agent-development-r1"
        )
        delivery_refs = (EngineeringRef(
            kind="delivery", object_id=run["run_id"], revision=revision,
            authority="agent-runtime", digest=operation_payload_digest(handoff), digest_algorithm="sha256",
        ),)
    return handoff, task, delivery_refs


def _resolve_session_state(
    *, current: bool, run_cancelled: bool, failure: str | None,
    has_pending: bool, role: str, reason: str | None,
) -> str:
    if run_cancelled or not current:
        return "paused"
    if failure is not None:
        return "failed"
    if has_pending:
        return "waiting_external"
    if reason == "agent_waiting_input" and role in CONTINUOUS_CHAT_ROLES:
        return "waiting_input"
    if reason is None or reason in _IDLE_CONTINUE_REASONS:
        return "idle"
    return "paused"


def _register_pending_waits_in_uow(
    uow, run_id: str, session_id: str, pending: tuple[tuple[str, str], ...], *, preparation_uow, subagent_bridge=None,
) -> tuple[tuple[EngineeringRef, ...], bool]:
    try:
        with uow.connection.begin_nested():
            waits = tuple(
                register_wait_in_uow(uow, run_id, call_id, op_id, subagent_bridge=subagent_bridge)
                for call_id, op_id in pending
            )
        return waits, True
    except (IdentityError, TaskBoundaryError):
        if preparation_uow is not None:
            raise
        uow.connection.execute(update(agent_runs).where(agent_runs.c.run_id == run_id).values(state="interrupted"))
        uow.connection.execute(update(agent_sessions).where(agent_sessions.c.session_id == session_id).values(state="paused"))
        return (), False


def _continue_after_finish_in_uow(
    uow, client, *, task, session, run, request, current: bool, state: str,
    waits: tuple[EngineeringRef, ...], reason_code: str, handoff: dict[str, Any] | None,
    engineering_registration, preview_installation, subagent_bridge=None,
) -> None:
    resumed_run_id = None
    if current:
        resumed_run_id = resume_ready_waits_in_uow(
            uow, client, session["session_id"],
            engineering_registration=engineering_registration,
            preview_installation=preview_installation,
            subagent_bridge=subagent_bridge,
        )
    continued_run_id = None
    if (
        current and not waits and resumed_run_id is None and state == "succeeded"
        and reason_code != "agent_no_progress" and client is not None
        and request.policy.role in CONTINUOUS_CHAT_ROLES
    ):
        try:
            with uow.connection.begin_nested():
                continued_run_id = enqueue_pending_input_continuation_in_uow(
                    uow, client, task=task, session=session, previous_run=run,
                    previous_request=request,
                    engineering_registration=engineering_registration,
                    preview_installation=preview_installation,
                )
        except (TaskBoundaryError, IdentityError):
            continued_run_id = None
    if session.get("parent_session_id") and not waits and resumed_run_id is None and continued_run_id is None:
        child_summary = handoff.get("summary") if isinstance(handoff, dict) and isinstance(handoff.get("summary"), str) else None
        notify_parent_subagent_waits_in_uow(
            uow, client, child_session=session, task=task,
            child_state=session["state"], child_summary=child_summary,
            engineering_registration=engineering_registration,
            preview_installation=preview_installation,
            subagent_bridge=subagent_bridge,
        )
    if not waits and resumed_run_id is None and continued_run_id is None and client is not None:
        from modules.workflow.hooks import call_hook

        if task["cancel_requested_at"] is not None:
            call_hook("collaboration.enqueue_cancellation_if_ready", uow, client, task)
        call_hook(
            "orchestration.enqueue_after_agent_run_in_uow",
            uow, client, task, run, request.policy.role, state, reason_code,
        )


def finish_agent_run(
    engine, client, run_id: str, history: bytes | None, failure: str | None,
    pending: tuple[tuple[str, str], ...] = (), handoff: dict[str, Any] | None = None, *,
    epoch_id: str | None = None, preparation_uow=None, checked=None,
    engineering_registration=None, preview_installation=None, subagent_bridge=None,
) -> dict[str, Any]:
    """在单一短事务内提交 Run 历史、结果、等待或新输入续跑。"""
    with (nullcontext(preparation_uow) if preparation_uow is not None else UnitOfWork(engine)) as uow:
        stored = uow.connection.execute(select(agent_runs).where(agent_runs.c.run_id == run_id)).mappings().one()
        request = RuntimeStartRequest.model_validate(stored["start_json"])
        if isinstance(request.runtime_input, ReadonlyRuntimeInput):
            return finish_readonly(uow, stored, request, history, failure, handoff, checked, epoch_id, client=client)

        actor = authorization = None
        try:
            actor = actor_for_command(uow, stored["source_command_id"])
            task, authorization = lock_task_access(uow, actor, request.runtime_input.task_id, "task.command")
            authorized = request.context.permission_revision == authorization.envelope.permission_revision
        except IdentityError:
            authorized = False
            task = read_task(uow.connection, request.runtime_input.task_id, for_update=True)

        session = uow.connection.execute(select(agent_sessions).where(
            agent_sessions.c.session_id == request.runtime_input.session_id,
        ).with_for_update()).mappings().one()
        run = uow.connection.execute(select(agent_runs).where(
            agent_runs.c.run_id == run_id,
        ).with_for_update()).mappings().one()
        if run["result_json"] is not None:
            return run["result_json"]

        run_cancelled, interruption, request = _resolve_interruption(
            uow, task, run, request, failure=failure, handoff=handoff, pending=pending, authorized=authorized,
        )
        current = interruption is None
        reference, ids = archive_history(uow.connection, request.runtime_input, history)
        if run_cancelled:
            cancel_note = run.get("cancel_reason") or "已收到取消请求，本轮执行已停止。"
            extra = (
                {"report_id": None} if request.context.verification
                else {"review": None} if request.context.review
                else {"candidate_operation_id": None}
            )
            handoff = {
                **(handoff if isinstance(handoff, dict) else {}),
                "reason": "agent_run_cancelled",
                "summary": f"本轮执行已取消：{safe_context_text(cancel_note)}",
                "next_action": "请检查已保存历史和在途操作后再决定是否继续。",
                **extra,
            }
        elif not current and handoff is not None:
            handoff = {**handoff, "reason": interruption}

        handoff, task, delivery_refs = _resolve_deliveries_in_uow(
            uow, task, actor, authorization, stored, run, request, handoff,
            current=current, run_cancelled=run_cancelled, failure=failure, authorized=authorized,
            has_pending=bool(pending),
        )
        state = "interrupted" if interruption else ("failed" if failure else "succeeded")
        handoff_reason = handoff.get("reason") if isinstance(handoff, dict) else None
        session_state = _resolve_session_state(
            current=current, run_cancelled=run_cancelled, failure=failure,
            has_pending=bool(pending), role=request.policy.role, reason=handoff_reason,
        )
        if run_cancelled or task["cancel_requested_at"] is not None:
            cancel_pending_inputs_in_uow(uow.connection, session_id=session["session_id"])
            if request.policy.role == "subagent_write":
                release_cancelled_subagent_work_item_in_uow(uow, task=task, session=session)

        next_version = session["version"] + 1
        next_epoch = epoch_id or request.policy.epoch_id
        uow.connection.execute(update(agent_runs).where(agent_runs.c.run_id == run_id).values(state=state))
        uow.connection.execute(update(agent_sessions).where(agent_sessions.c.session_id == session["session_id"]).values(
            version=next_version, state=session_state, history_key=reference.digest,
            epoch_id=next_epoch, last_activity_at=func.clock_timestamp(),
        ))
        mark_archived_stream_seq_in_uow(uow.connection, session["session_id"])
        waits: tuple[EngineeringRef, ...] = ()
        if current and pending:
            waits, ok = _register_pending_waits_in_uow(
                uow, run_id, session["session_id"], pending,
                preparation_uow=preparation_uow, subagent_bridge=subagent_bridge,
            )
            if not ok:
                current, state = False, "interrupted"

        reason_code = interruption or failure or (
            "agent_workspace_preparing" if waits and preparation_uow is not None
            else "agent_operation_waiting" if waits
            else handoff_reason if current and handoff_reason is not None
            else "agent_turn_committed" if current
            else "agent_result_requires_review"
        )
        turn = TurnResult(
            run_id=run_id,
            outcome="waiting_condition" if waits else ("submitted" if delivery_refs else "continue_required"),
            history_delta=reference, request_records=ids, wait_condition_refs=waits,
            delivery_refs=delivery_refs, reason_code=reason_code,
        )
        result: dict[str, Any] = {
            "state": state, "turn": turn.model_dump(mode="json"),
            "fenced_control_revision": task["control_revision"],
        }
        if handoff is not None:
            result["handoff"] = handoff
        uow.connection.execute(update(agent_runs).where(agent_runs.c.run_id == run_id).values(result_json=result))
        notify_in_uow(uow.connection, AGENT_STREAM_CHANNEL, run_id)
        notify_in_uow(uow.connection, AGENT_STREAM_CHANNEL, session["session_id"])
        append_event(
            uow.connection, command_id=stored["source_command_id"], project_id=task["project_id"],
            aggregate_kind="agent_run", aggregate_id=run_id, aggregate_version=run["request_count"] + 2,
            event_id="agent-run-finished-" + run_id, event_type="agent_run.finished",
            schema_version=AGENT_RUN_EVENT_SCHEMA,
            payload=AgentRunEventPayload(
                run_id=run_id, session_id=session["session_id"], task_id=task["task_id"],
                state=state, outcome=turn.outcome, reason_code=turn.reason_code,
            ),
        )
        if current and delivery_refs and (request.context.verification is not None or request.context.review is not None):
            from modules.workflow.hooks import require_hook

            receipt = require_hook("collaboration.receive_run_feedback_in_uow")(uow, run_id, run["source_command_id"])
            result["rework"] = receipt.model_dump(mode="json")
            uow.connection.execute(update(agent_runs).where(agent_runs.c.run_id == run_id).values(result_json=result))

        updated_session = {**session, "version": next_version, "state": session_state,
                           "history_key": reference.digest, "epoch_id": next_epoch}
        _continue_after_finish_in_uow(
            uow, client, task=task, session=updated_session, run=run, request=request,
            current=current, state=state, waits=waits, reason_code=reason_code, handoff=handoff,
            engineering_registration=engineering_registration, preview_installation=preview_installation,
            subagent_bridge=subagent_bridge,
        )
        return result
