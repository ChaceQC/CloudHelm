"""决定开发任务下一步主控路由：启动、复核提案、承接运行结束、推进候选与恢复进度。"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from sqlalchemy import func, select, update

from database.uow import UnitOfWork, require_transaction
from modules.agent_runtime.registration import active_work_item_run
from modules.agent_runtime.tables import agent_runs, agent_sessions
from modules.agent_runtime.agent_start import AUTO_CONTINUE_REASONS, recover_work_item_run, start_work_item_run
from modules.collaboration.task_entry import agent_starter
from modules.agent_runtime.agent_waits import has_open_agent_wait, resume_task_waits_in_uow
from modules.tasks.autopilot import admit_task, enqueue_autopilot, task_is_current
from modules.tasks.store import mark_proposal_reviewing_in_uow
from modules.workspaces.handoff_gates import has_active_handoff
from modules.orchestration.development_workflow_steps import (
    continue_agent_run,
    continue_developer_for_interface_notices,
    handle_coordinator_plan,
    handle_coordinator_proposal_decision,
    has_active_agent,
    has_pending_modify_notice,
    pending_operation_items,
    resume_composition,
    resume_from_merge_entry,
    resume_single_work_item,
    session_recoverable_for_resume,
    short_hash,
    start_ready_dev_work_items,
)
from modules.tasks.proposal_tables import interface_change_proposals
from modules.tasks.tables import tasks, work_items
from modules.workflow.autopilot import AutopilotContext, register_autopilot_handler
from modules.common.outcomes import AutopilotOutcome
from modules.workspaces.operations import read_workspace_operation
from packages.contracts.agent.runtime import RuntimeStartRequest
from packages.contracts.tasks.work_items import WorkItemRequirements
from packages.contracts.workspaces.candidates import CandidateFreezeReceipt


@dataclass(frozen=True, slots=True)
class _ResumeSnapshot:
    task: Mapping[str, Any]
    pending_items: frozenset[str]
    busy: AutopilotOutcome | None
    merge_entry: Any
    rows: list[Mapping[str, Any]]
    has_session: bool
    latest_coord_run: Mapping[str, Any] | None
    coord_can_continue: bool


def handle_start_initial(ctx: AutopilotContext) -> AutopilotOutcome:
    return start_work_item_run(ctx, agent_starter(ctx), idempotency_key=f"auto-init-{short_hash(ctx.workflow_id)}")


def _mark_proposal_reviewing(ctx: AutopilotContext, integration_id: str, proposal_id: str) -> None:
    p = interface_change_proposals.c
    with UnitOfWork(ctx.runtime.engine) as uow:
        coord_run_id = uow.connection.scalar(
            select(agent_runs.c.run_id)
            .join(agent_sessions, agent_sessions.c.session_id == agent_runs.c.session_id)
            .where(
                agent_sessions.c.task_id == ctx.subject_id, agent_sessions.c.work_item_id == integration_id,
                agent_runs.c.start_json["policy"]["role"].astext == "coordinator",
                agent_runs.c.state.in_(("queued", "running")),
            )
            .order_by(agent_runs.c.created_at.desc(), agent_runs.c.run_id.desc()).limit(1)
        )
        mark_proposal_reviewing_in_uow(uow.connection, proposal_id, coord_run_id)


def handle_review_interface_proposal(ctx: AutopilotContext) -> AutopilotOutcome:
    """若有待复核的接口变更提案且协调工作项空闲，启动一轮轻量协调 Agent 复核。"""
    p = interface_change_proposals.c
    with UnitOfWork(ctx.runtime.control_engine) as uow:
        task = uow.connection.execute(select(tasks).where(tasks.c.task_id == ctx.subject_id)).mappings().one_or_none()
        if not task_is_current(task, ctx):
            return AutopilotOutcome("completed", "task_not_current")
        integration_row = uow.connection.execute(
            select(work_items).where(
                work_items.c.task_id == ctx.subject_id, work_items.c.declaration_id == task["declaration_id"],
                work_items.c.state != "cancelled",
                work_items.c.run_requirements_json["assignment"]["key"].astext == "integration",
            ).limit(1)
        ).mappings().one_or_none()
        if integration_row is None:
            return AutopilotOutcome("completed", "work_plan_not_found")
        integration_id = integration_row["work_item_id"]
        if active_work_item_run(uow.connection, ctx.subject_id, integration_id) is not None:
            return AutopilotOutcome("waiting_external", "coordinator_already_active")
        proposal = uow.connection.execute(
            select(p.proposal_id, p.state).where(p.task_id == ctx.subject_id, p.state == "open")
            .order_by(p.created_at.asc(), p.proposal_id.asc()).limit(1)
        ).mappings().one_or_none()
        if proposal is None:
            return AutopilotOutcome("completed", "no_open_interface_proposals")
        proposal_id = proposal["proposal_id"]

    key = f"review-proposal-{short_hash(f'{ctx.workflow_id}:{proposal_id}')}"
    outcome = start_work_item_run(
        ctx, agent_starter(ctx), integration_id, role="coordinator",
        idempotency_key=key, queued_code="coordinator_proposal_review_queued",
    )
    if outcome.reason_code == "coordinator_proposal_review_queued":
        _mark_proposal_reviewing(ctx, integration_id, proposal_id)
    return outcome


def enqueue_after_agent_run_in_uow(uow, client, task, run, role, state, reason) -> None:
    if task["state"] != "active" or role not in {"developer", "coordinator"}:
        return
    # 用户可能在旧 Run 写入中断结果前点了恢复。此时恢复流程看见活跃 Run，需等它退出后再派发。
    resumed = state == "interrupted" and reason == "task_paused"
    should_enqueue = resumed or (
        state == "succeeded"
        and reason in {*AUTO_CONTINUE_REASONS, "agent_plan_ready", "agent_candidate_ready", "agent_proposal_decided"}
    )
    if not should_enqueue and role == "developer" and state == "succeeded":
        start_json = run.get("start_json") if isinstance(run, Mapping) else None
        context_json = start_json.get("context") if isinstance(start_json, Mapping) else None
        work_item_id = context_json.get("work_item_id") if isinstance(context_json, Mapping) else None
        if isinstance(work_item_id, str) and work_item_id:
            should_enqueue = has_pending_modify_notice(uow.connection, task["task_id"], work_item_id)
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

    if start_req.policy.role == "coordinator" and reason == "agent_plan_ready":
        return handle_coordinator_plan(ctx, run_id, run_row, start_run=start_work_item_run)
    if start_req.policy.role == "coordinator" and reason == "agent_proposal_decided":
        return handle_coordinator_proposal_decision(ctx, run_id, run_row, start_run=start_work_item_run)
    if start_req.policy.role == "developer" and run_row["state"] == "succeeded":
        notice_outcome = continue_developer_for_interface_notices(ctx, run_id, start_req, start_run=start_work_item_run)
        if notice_outcome is not None:
            return notice_outcome
    if start_req.policy.role == "developer" and reason == "agent_candidate_ready":
        return handle_candidate_progress(ctx)
    if start_req.policy.role in {"developer", "coordinator"} and reason in {*AUTO_CONTINUE_REASONS, "task_paused"}:
        return continue_agent_run(
            ctx, run_id, run_row, start_req, resuming=reason == "task_paused", start_run=start_work_item_run,
        )
    return AutopilotOutcome("completed", "autopilot_run_no_action")


def handle_candidate_progress(ctx: AutopilotContext) -> AutopilotOutcome:
    from modules.orchestration.integration_handlers import advance_current_candidate

    unlocked = start_ready_dev_work_items(
        ctx, agent_starter(ctx), key_prefix=f"auto-cand-{short_hash(ctx.workflow_id)}",
        require_depends_on=True, start_run=start_work_item_run,
    )
    if unlocked.reason_code != "no_ready_work_items":
        return unlocked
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


def _load_coordinator_resume_state(connection, task_id: str) -> tuple[Mapping[str, Any] | None, bool]:
    latest = connection.execute(
        select(
            agent_runs.c.run_id, agent_runs.c.session_id, agent_runs.c.state, agent_runs.c.result_json,
            agent_sessions.c.state.label("session_state"), agent_sessions.c.version.label("session_version"),
        )
        .join(agent_sessions, agent_sessions.c.session_id == agent_runs.c.session_id)
        .where(
            agent_sessions.c.task_id == task_id, agent_sessions.c.deleted_at.is_(None),
            agent_runs.c.start_json["policy"]["role"].astext == "coordinator",
        )
        .order_by(agent_runs.c.created_at.desc(), agent_runs.c.run_id.desc()).limit(1)
    ).mappings().one_or_none()
    if latest is None:
        return None, False
    coord_res = latest["result_json"] if isinstance(latest["result_json"], dict) else {}
    coord_turn = coord_res.get("turn") if isinstance(coord_res.get("turn"), dict) else {}
    coord_state = latest["session_state"]
    can_continue = (coord_state == "idle" and coord_turn.get("reason_code") != "agent_rework_suggested") or (
        coord_state == "paused" and session_recoverable_for_resume(connection, latest["session_id"])
    )
    return latest, can_continue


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
            # 原 Run 可能已提交候选或分工，后续步骤由它的完成事件唤醒。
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
                work_items.c.state != "cancelled",
            ).order_by(work_items.c.work_item_id)
        ).mappings().all())
        has_session = uow.connection.scalar(
            select(agent_sessions.c.session_id)
            .where(agent_sessions.c.task_id == ctx.subject_id, agent_sessions.c.deleted_at.is_(None)).limit(1)
        ) is not None
        latest_coord_run, coord_can_continue = _load_coordinator_resume_state(uow.connection, ctx.subject_id)
        return None, _ResumeSnapshot(
            task=task, pending_items=pending_items, busy=busy, merge_entry=merge_entry, rows=rows,
            has_session=has_session, latest_coord_run=latest_coord_run, coord_can_continue=coord_can_continue,
        )


def _resume_unplanned_task(
    ctx: AutopilotContext, starter, snapshot: _ResumeSnapshot, initial_row: Mapping[str, Any], key: str,
) -> AutopilotOutcome:
    if not snapshot.has_session and initial_row["state"] in {"pending", "ready"}:
        return start_work_item_run(ctx, starter, idempotency_key=key)
    if snapshot.task["collaboration_mode"] == "multi":
        latest = snapshot.latest_coord_run
        if latest is not None:
            res = latest["result_json"] if isinstance(latest["result_json"], dict) else {}
            handoff = res.get("handoff") if isinstance(res.get("handoff"), dict) else {}
            if latest["state"] == "succeeded" and handoff.get("reason") == "agent_plan_ready" and handoff.get("plan"):
                return handle_coordinator_plan(ctx, latest["run_id"], latest, start_run=start_work_item_run)
            if snapshot.coord_can_continue and initial_row["state"] in {"pending", "ready", "running", "submitted"}:
                return start_work_item_run(
                    ctx, starter, initial_row["work_item_id"], role="coordinator",
                    session_id=latest["session_id"], expected_session_version=latest["session_version"],
                    idempotency_key=key, queued_code="coordinator_continuation_queued",
                )
        return AutopilotOutcome("waiting_user", "task_resume_no_action")
    return resume_single_work_item(ctx, initial_row, key, start_run=start_work_item_run)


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

    parsed = [(row, WorkItemRequirements.model_validate(row["run_requirements_json"])) for row in snapshot.rows]
    items_by_key = {
        req.assignment.key: (row, req) for row, req in parsed
        if req.assignment is not None and req.assignment.transferred_to is None
    }
    if items_by_key:
        review_outcome = handle_review_interface_proposal(ctx)
        # 同行的运行或等待只能阻止自己的工作项和最终组合，独立的开发项仍可继续。
        started = start_ready_dev_work_items(
            ctx, starter, key_prefix=f"auto-resume-dev-{short_hash(ctx.workflow_id)}",
            allow_paused_recoverable=True, pending_items=snapshot.pending_items, start_run=start_work_item_run,
        )
        if started.reason_code != "no_ready_work_items":
            return started
        if review_outcome.reason_code in {"coordinator_proposal_review_queued", "coordinator_already_active"}:
            return review_outcome
        return snapshot.busy or resume_composition(ctx, snapshot.task, items_by_key)

    if snapshot.busy is not None:
        return snapshot.busy
    if len(parsed) == 1 and parsed[0][1].assignment is None:
        return _resume_unplanned_task(ctx, starter, snapshot, parsed[0][0], key)
    return AutopilotOutcome("waiting_user", "task_resume_no_action")


def register_development_autopilot_handlers() -> None:
    register_autopilot_handler("task.start_initial", handle_start_initial, admit_task)
    register_autopilot_handler("task.resume_progress", handle_resume_progress, admit_task)
    register_autopilot_handler("task.after_agent_run", handle_after_agent_run, admit_task)
    register_autopilot_handler("task.after_candidate", handle_candidate_progress, admit_task)
    register_autopilot_handler("task.review_interface_proposal", handle_review_interface_proposal, admit_task)


__all__ = [
    "enqueue_after_agent_run_in_uow", "enqueue_candidate_progress_in_uow",
    "handle_after_agent_run", "handle_candidate_progress", "handle_resume_progress",
    "handle_review_interface_proposal", "handle_start_initial",
    "register_development_autopilot_handlers", "start_work_item_run",
]
