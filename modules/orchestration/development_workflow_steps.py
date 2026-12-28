"""开发任务推进辅助步骤：工作项派发、会话续跑与合入恢复。"""

from __future__ import annotations

from collections.abc import Callable, Mapping
import hashlib
from typing import Any

from sqlalchemy import select

from database.uow import UnitOfWork
from modules.agent_runtime.agent_start import AUTO_CONTINUE_REASONS, start_work_item_run
from modules.agent_runtime.agent_waits import has_open_agent_wait
from modules.agent_runtime.registration import active_work_item_run
from modules.agent_runtime.tables import agent_runs, agent_sessions
from modules.collaboration.task_entry import agent_starter
from modules.common.outcomes import AutopilotOutcome
from modules.tasks.autopilot import task_is_current
from modules.tasks.tables import tasks, work_items
from modules.workflow.autopilot import AutopilotContext
from modules.workspaces.operations import read_workspace_operation
from packages.contracts.agent.runtime import RuntimeStartRequest

RECOVERABLE_PAUSED_REASONS = frozenset({
    "model_request_failed", "turn_timeout", "agent_turn_failed",
    "agent_run_cancelled", "task_paused", "workspace_handoff_active",
    *AUTO_CONTINUE_REASONS,
})


def short_hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:24]


def session_recoverable_for_resume(connection, session_id: str) -> bool:
    """人工恢复时，按最近一轮的中断原因判断能否继续。"""
    reason = connection.scalar(
        select(agent_runs.c.result_json["turn"]["reason_code"].astext)
        .where(agent_runs.c.session_id == session_id)
        .order_by(agent_runs.c.created_at.desc(), agent_runs.c.run_id.desc()).limit(1)
    )
    return reason in RECOVERABLE_PAUSED_REASONS


def pending_operation_items(connection, task_id: str) -> frozenset[str]:
    from modules.sandboxes.development_tables import (
        workspace_development_environment_operations as dev_operations,
        workspace_development_environments as environments,
    )
    from modules.workspaces.operations import pending_workspace_operations

    items = set(connection.scalars(
        select(environments.c.work_item_id).join(dev_operations).where(
            dev_operations.c.task_id == task_id, dev_operations.c.operation_state == "pending",
        )
    ))
    for operation in pending_workspace_operations(connection, task_id):
        intent, _ = read_workspace_operation(connection, operation.operation_ref.object_id)
        items.add(intent.result.binding.work_item_id)
    return frozenset(items)


def has_active_agent(connection, task_id: str) -> bool:
    return connection.scalar(
        select(agent_runs.c.run_id)
        .join(agent_sessions, agent_sessions.c.session_id == agent_runs.c.session_id)
        .where(
            agent_sessions.c.task_id == task_id, agent_sessions.c.deleted_at.is_(None),
            agent_runs.c.state.in_(("queued", "running")),
        ).limit(1)
    ) is not None or has_open_agent_wait(connection, task_id)


def continue_agent_run(
    ctx: AutopilotContext, run_id: str, run_row: Mapping[str, Any], start_req: RuntimeStartRequest, *,
    resuming: bool, start_run: Callable[..., AutopilotOutcome] = start_work_item_run,
) -> AutopilotOutcome:
    if run_row["state"] != ("interrupted" if resuming else "succeeded"):
        return AutopilotOutcome("failed", "agent_run_not_succeeded")
    role, session_id, work_item_id = start_req.policy.role, start_req.runtime_input.session_id, start_req.context.work_item_id
    with UnitOfWork(ctx.runtime.control_engine) as uow:
        task = uow.connection.execute(select(tasks).where(tasks.c.task_id == ctx.subject_id)).mappings().one_or_none()
        if not task_is_current(task, ctx):
            return AutopilotOutcome("completed", "task_not_current")
        session = uow.connection.execute(
            select(agent_sessions).where(agent_sessions.c.session_id == session_id, agent_sessions.c.task_id == ctx.subject_id)
        ).mappings().one_or_none()
        allowed_states = {"paused"} if resuming else {"idle", "waiting_input"}
        if session is None or session["deleted_at"] is not None or session["state"] not in allowed_states:
            return AutopilotOutcome("waiting_external", "agent_session_not_idle")
        if session["version"] != start_req.runtime_input.expected_session_version + 1:
            return AutopilotOutcome("completed", "agent_run_not_current")
        item = uow.connection.execute(
            select(work_items).where(
                work_items.c.task_id == ctx.subject_id, work_items.c.declaration_id == task["declaration_id"],
                work_items.c.work_item_id == work_item_id,
            )
        ).mappings().one_or_none()
        allowed_item_states = {"ready", "running", "submitted"} if role == "developer" else {"ready", "running"}
        if item is None or item["state"] not in allowed_item_states or (role == "developer" and item["owner_session_id"] != session_id):
            return AutopilotOutcome("waiting_user", "agent_work_item_not_continuable")
        if active_work_item_run(uow.connection, ctx.subject_id, work_item_id, session_id) is not None:
            return AutopilotOutcome("waiting_external", "agent_work_item_has_active_run")
        if has_open_agent_wait(uow.connection, ctx.subject_id, work_item_id):
            return AutopilotOutcome("waiting_external", "agent_operation_waiting")
        session_version = session["version"]

    return start_run(
        ctx, agent_starter(ctx), work_item_id, role=role, session_id=session_id,
        expected_session_version=session_version, idempotency_key=f"auto-cont-{short_hash(run_id)}",
        queued_code=f"{role}_continuation_queued", automatic_continuation=not resuming,
    )


def resume_from_merge_entry(ctx: AutopilotContext, task: Mapping[str, Any], entry) -> AutopilotOutcome | None:
    from modules.orchestration.autopilot_completion import _complete_after_merge
    from modules.orchestration.integration_handlers import (
        dispose_or_start_final_check,
        handle_merge_conflict_for_entry,
        process_final_check_outcome,
    )
    from modules.orchestration.integration_rework import withdraw_merge_entry
    from modules.integration.product_checks import last_check
    from modules.sync.tables import event_log

    if entry.control_revision != task["control_revision"] or entry.input_validity_revision != task["input_validity_revision"]:
        if entry.state in {"preparing", "applying"}:
            return AutopilotOutcome("waiting_external", "task_progress_already_active")
        if entry.state in {"queued", "awaiting_evidence", "conflict"}:
            withdraw_merge_entry(ctx, entry, key_suffix=f"stale-resume:{ctx.workflow_id}:{entry.attempt_id}")
        return None
    if entry.state == "merged":
        if task["rework_base_commit"] and entry.candidate.parent_commit != task["rework_base_commit"]:
            return None
        return _complete_after_merge(ctx, attempt_id=entry.attempt_id)
    if entry.state == "conflict":
        return handle_merge_conflict_for_entry(ctx, entry)
    if entry.state == "awaiting_evidence":
        with UnitOfWork(ctx.runtime.control_engine) as uow:
            final_check = last_check(
                uow.connection, event_log.c.project_id == task["project_id"],
                event_log.c.payload["task_id"].astext == ctx.subject_id,
                event_log.c.payload["subject_id"].astext == entry.attempt_id,
            )
        if final_check is None:
            return dispose_or_start_final_check(ctx, entry)
        if final_check.state in {"queued", "running"}:
            return AutopilotOutcome("waiting_external", "task_progress_already_active")
        return process_final_check_outcome(ctx, entry, final_check)
    return AutopilotOutcome("waiting_external", "task_progress_already_active")


def _lookup_session_for_single_resume(
    ctx: AutopilotContext, session_id: str, *, only_recoverable_paused: bool,
) -> tuple[AutopilotOutcome | None, int | None]:
    with UnitOfWork(ctx.runtime.control_engine) as uow:
        task = uow.connection.execute(select(tasks).where(tasks.c.task_id == ctx.subject_id)).mappings().one_or_none()
        if not task_is_current(task, ctx):
            return AutopilotOutcome("completed", "task_not_current"), None
        session = uow.connection.execute(
            select(agent_sessions).where(agent_sessions.c.session_id == session_id, agent_sessions.c.task_id == ctx.subject_id)
        ).mappings().one_or_none()
        if session is None or session["deleted_at"] is not None:
            return (None, None) if only_recoverable_paused else (AutopilotOutcome("waiting_user", "agent_session_not_found"), None)
        is_recoverable = (
            session["state"] in {"paused", "failed"}
            and session_recoverable_for_resume(uow.connection, session_id)
        )
        if only_recoverable_paused:
            return (None, session["version"]) if is_recoverable else (None, None)
        if session["state"] == "idle" or is_recoverable:
            return None, session["version"]
        if session["state"] == "waiting_external":
            return AutopilotOutcome("waiting_external", "agent_operation_waiting"), None
        if session["state"] == "waiting_input":
            return AutopilotOutcome("waiting_user", "agent_waiting_input"), None
        if session["state"] in {"queued", "running"}:
            return AutopilotOutcome("waiting_external", "agent_session_not_idle"), None
        return AutopilotOutcome("waiting_user", "agent_work_item_not_continuable"), None


def resume_single_work_item(
    ctx: AutopilotContext, item: Mapping[str, Any], idempotency_key: str, *,
    start_run: Callable[..., AutopilotOutcome] = start_work_item_run,
) -> AutopilotOutcome:
    if item["state"] == "submitted":
        session_id = item["owner_session_id"]
        if session_id is not None:
            early, version = _lookup_session_for_single_resume(ctx, session_id, only_recoverable_paused=True)
            if early is not None:
                return early
            if version is not None:
                return start_run(
                    ctx, agent_starter(ctx), item["work_item_id"], role="developer",
                    session_id=session_id, expected_session_version=version,
                    idempotency_key=idempotency_key, queued_code="developer_continuation_queued",
                )
        from modules.orchestration.integration_handlers import advance_current_candidate

        return advance_current_candidate(ctx)

    if item["state"] not in {"ready", "running"}:
        return AutopilotOutcome("waiting_user", "task_resume_no_action")

    session_id = item["owner_session_id"]
    if session_id is None:
        if item["state"] != "ready":
            return AutopilotOutcome("waiting_user", "agent_work_item_not_continuable")
        return start_run(
            ctx, agent_starter(ctx), item["work_item_id"], role="developer",
            idempotency_key=idempotency_key, queued_code="initial_developer_queued",
        )

    early, session_version = _lookup_session_for_single_resume(ctx, session_id, only_recoverable_paused=False)
    if early is not None:
        return early
    return start_run(
        ctx, agent_starter(ctx), item["work_item_id"], role="developer",
        session_id=session_id, expected_session_version=session_version,
        idempotency_key=idempotency_key, queued_code="developer_continuation_queued",
    )
