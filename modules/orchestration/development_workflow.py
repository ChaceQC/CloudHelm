"""决定开发任务下一步主控路由：启动、承接运行结束、推进候选与恢复进度。"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select

from database.uow import UnitOfWork, require_transaction
from modules.agent_runtime.agent_start import AUTO_CONTINUE_REASONS, recover_work_item_run, start_work_item_run
from modules.agent_runtime.agent_waits import has_open_agent_wait, resume_task_waits_in_uow
from modules.agent_runtime.registration import active_work_item_run
from modules.agent_runtime.tables import agent_runs, agent_sessions
from modules.collaboration.task_entry import agent_starter
from modules.common.outcomes import AutopilotOutcome
from modules.orchestration.development_workflow_steps import (
    continue_agent_run,
    has_active_agent,
    pending_operation_items,
    resume_from_merge_entry,
    resume_single_work_item,
    short_hash,
)
from modules.tasks.autopilot import admit_task, enqueue_autopilot, task_is_current
from modules.tasks.tables import tasks, work_items
from modules.workflow.autopilot import AutopilotContext, register_autopilot_handler
from modules.workspaces.handoff_gates import has_active_handoff
from modules.workspaces.operations import read_workspace_operation
from packages.contracts.agent.runtime import RuntimeStartRequest
from packages.contracts.workspaces.candidates import CandidateFreezeReceipt


@dataclass(frozen=True, slots=True)
class _ResumeSnapshot:
    task: Mapping[str, Any]
    pending_items: frozenset[str]
    busy: AutopilotOutcome | None
    merge_entry: Any
    rows: list[Mapping[str, Any]]
    has_session: bool


def handle_start_initial(ctx: AutopilotContext) -> AutopilotOutcome:
    return start_work_item_run(ctx, agent_starter(ctx), idempotency_key=f"auto-init-{short_hash(ctx.workflow_id)}")


def enqueue_after_agent_run_in_uow(uow, client, task, run, role, state, reason) -> None:
    if task["state"] != "active" or role != "developer":
        return
    # 用户可能在旧 Run 写入中断结果前点了恢复。此时恢复流程看见活跃 Run，需等它退出后再派发。
    resumed = state == "interrupted" and reason == "task_paused"
    should_enqueue = resumed or (
        state == "succeeded"
        and reason in {*AUTO_CONTINUE_REASONS, "agent_candidate_ready"}
    )
    if should_enqueue:
        enqueue_autopilot(
            uow, client, "task.after_agent_run", task["task_id"], run["source_command_id"],
            f"auto-after-run-{run['run_id']}", trigger_kind="agent_run_finished",
            related_object_kind="agent_run", related_object_id=run["run_id"],
        )


def handle_after_agent_run(ctx: AutopilotContext) -> AutopilotOutcome:
    if ctx.trigger_kind != "agent_run_finished" or ctx.related_object_kind != "agent_run" or not ctx.related_object_id:
        return AutopilotOutcome("failed", "autopilot_run_key_unrecognized")

    run_id = ctx.related_object_id
    with UnitOfWork(ctx.runtime.control_engine) as uow:
        run_row = uow.connection.execute(
            select(
                agent_runs.c.run_id, agent_runs.c.session_id, agent_runs.c.source_command_id,
                agent_runs.c.state, agent_runs.c.start_json, agent_runs.c.result_json, agent_sessions.c.task_id,
            )
            .join(agent_sessions, agent_sessions.c.session_id == agent_runs.c.session_id)
            .where(agent_runs.c.run_id == run_id)
        ).mappings().one_or_none()
    if run_row is None or run_row["task_id"] != ctx.subject_id:
        return AutopilotOutcome("failed", "agent_run_not_found")
    start_req = RuntimeStartRequest.model_validate(run_row["start_json"])
    result_json = run_row["result_json"] if isinstance(run_row["result_json"], dict) else {}
    turn = result_json.get("turn") if isinstance(result_json.get("turn"), dict) else {}
    reason = turn.get("reason_code")

    if start_req.policy.role == "developer" and reason == "agent_candidate_ready":
        return handle_candidate_progress(ctx)
    if start_req.policy.role == "developer" and reason in {*AUTO_CONTINUE_REASONS, "task_paused"}:
        return continue_agent_run(
            ctx, run_id, run_row, start_req, resuming=reason == "task_paused", start_run=start_work_item_run,
        )
    return AutopilotOutcome("completed", "autopilot_run_no_action")


def handle_candidate_progress(ctx: AutopilotContext) -> AutopilotOutcome:
    from modules.orchestration.integration_handlers import advance_current_candidate

    return advance_current_candidate(ctx)


def enqueue_candidate_progress_in_uow(uow, client, operation_id: str, registration) -> str | None:
    require_transaction(uow.connection)
    if client is None or not registration.applicable or type(registration.receipt) is not CandidateFreezeReceipt:
        return None
    intent, _ = read_workspace_operation(uow.connection, operation_id)
    task_id, item_id = intent.result.task_id, intent.result.binding.work_item_id
    # 组合和 Agent 还要核对本轮结果，分别由组合完成、Run 结束事件接着推进。
    if intent.composition_command_id or active_work_item_run(uow.connection, task_id, item_id) or has_open_agent_wait(uow.connection, task_id, item_id):
        return None
    task = uow.connection.execute(select(tasks).where(tasks.c.task_id == task_id, tasks.c.deleted_at.is_(None))).mappings().one_or_none()
    if task is None or task["state"] != "active" or task["ordinary_progress_closed"] or task["cancel_requested_at"] is not None or task["input_status"] != "valid":
        return None
    return enqueue_autopilot(
        uow, client, "task.after_candidate", task_id, intent.result.command_id,
        f"auto-after-candidate-{registration.receipt.snapshot.candidate_id}",
        trigger_kind="candidate_frozen", related_object_kind="candidate",
        related_object_id=registration.receipt.snapshot.candidate_id,
    )


def _load_resume_snapshot(ctx: AutopilotContext, starter, key: str) -> tuple[AutopilotOutcome | None, _ResumeSnapshot | None]:
    from modules.integration.merge_tables import merge_queue
    from packages.contracts.integration.merge_queue import MergeQueueEntry

    with UnitOfWork(ctx.runtime.control_engine) as uow:
        task = uow.connection.execute(select(tasks).where(tasks.c.task_id == ctx.subject_id)).mappings().one_or_none()
        if not task_is_current(task, ctx):
            return AutopilotOutcome("completed", "task_not_current"), None
        if has_active_handoff(uow.connection, ctx.subject_id):
            return AutopilotOutcome("waiting_user", "workspace_handoff_active"), None
        if ctx.recovering:
            # 原 Run 可能已提交候选，后续步骤由它的完成事件唤醒。
            previous = recover_work_item_run(uow.connection, ctx, key, "task_progress_already_active")
            if previous is not None:
                return previous, None
        wait_result = resume_task_waits_in_uow(
            uow, ctx.runtime.client, ctx.subject_id,
            engineering_registration=starter.engineering_registration, preview_installation=starter.preview_installation,
        )
        pending_items = pending_operation_items(uow.connection, ctx.subject_id)
        busy = None
        if wait_result is not None:
            busy = AutopilotOutcome("waiting_external" if wait_result == "agent_wait_continuation_queued" else "waiting_user", wait_result)
        elif pending_items or has_active_agent(uow.connection, ctx.subject_id):
            busy = AutopilotOutcome("waiting_external", "task_progress_already_active")

        merge_payload = uow.connection.scalar(
            select(merge_queue.c.record_json)
            .where(merge_queue.c.task_id == ctx.subject_id, merge_queue.c.state != "withdrawn")
            .order_by(merge_queue.c.position.desc()).limit(1)
        )
        merge_entry = MergeQueueEntry.model_validate(merge_payload) if merge_payload is not None else None
        rows = list(uow.connection.execute(
            select(work_items).where(
                work_items.c.task_id == ctx.subject_id, work_items.c.declaration_id == task["declaration_id"],
                work_items.c.required.is_(True),
                work_items.c.state != "cancelled",
            ).order_by(work_items.c.work_item_id)
        ).mappings().all())
        has_session = uow.connection.scalar(
            select(agent_sessions.c.session_id)
            .where(agent_sessions.c.task_id == ctx.subject_id, agent_sessions.c.deleted_at.is_(None)).limit(1)
        ) is not None
        return None, _ResumeSnapshot(
            task=task, pending_items=pending_items, busy=busy, merge_entry=merge_entry, rows=rows,
            has_session=has_session,
        )


def handle_resume_progress(ctx: AutopilotContext) -> AutopilotOutcome:
    key = f"auto-resume-run-{short_hash(ctx.workflow_id)}"
    starter = agent_starter(ctx)
    early_outcome, snapshot = _load_resume_snapshot(ctx, starter, key)
    if early_outcome is not None or snapshot is None:
        return early_outcome or AutopilotOutcome("waiting_user", "task_resume_no_action")

    if snapshot.merge_entry is not None:
        if snapshot.busy is not None:
            return snapshot.busy
        resumed = resume_from_merge_entry(ctx, snapshot.task, snapshot.merge_entry)
        if resumed is not None:
            return resumed

    if not snapshot.rows:
        return AutopilotOutcome("waiting_user", "task_resume_no_action")

    if snapshot.busy is not None:
        return snapshot.busy
    initial_row = snapshot.rows[0]
    if not snapshot.has_session and initial_row["state"] in {"pending", "ready"}:
        return start_work_item_run(ctx, starter, idempotency_key=key)
    return resume_single_work_item(ctx, initial_row, key, start_run=start_work_item_run)


def register_development_autopilot_handlers() -> None:
    register_autopilot_handler("task.start_initial", handle_start_initial, admit_task)
    register_autopilot_handler("task.resume_progress", handle_resume_progress, admit_task)
    register_autopilot_handler("task.after_agent_run", handle_after_agent_run, admit_task)
    register_autopilot_handler("task.after_candidate", handle_candidate_progress, admit_task)


__all__ = [
    "enqueue_after_agent_run_in_uow", "enqueue_candidate_progress_in_uow",
    "handle_after_agent_run", "handle_candidate_progress", "handle_resume_progress",
    "handle_start_initial",
    "register_development_autopilot_handlers", "start_work_item_run",
]
