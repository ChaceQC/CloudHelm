"""决定开发任务下一步：分工、派发、等待结果或交给集成。"""

from __future__ import annotations

from collections.abc import Mapping
import hashlib
from typing import Any

from pydantic import ValidationError
from sqlalchemy import func, select, update

from database.uow import UnitOfWork, require_transaction
from modules.agent_runtime.registration import active_work_item_run
from modules.agent_runtime.tables import agent_runs, agent_sessions
from modules.agent_runtime.task_entry import TaskAgentApplication
from modules.collaboration.agent_start import AUTO_CONTINUE_REASONS, agent_starter, recover_work_item_run, start_work_item_run
from modules.collaboration.agent_waits import has_open_agent_wait, resume_task_waits_in_uow
from modules.collaboration.autopilot import admit_task, enqueue_autopilot, has_active_handoff, task_app, task_is_current
from modules.collaboration.errors import TaskBoundaryError
from modules.collaboration.interface_proposals import apply_interface_proposal_decision_in_uow
from modules.collaboration.proposal_tables import interface_change_notices, interface_change_proposals
from modules.collaboration.tables import tasks, work_items
from modules.collaboration.work_dependencies import refresh_work_dependencies
from modules.workflow.autopilot import AutopilotContext, AutopilotOutcome, register_autopilot_handler
from modules.workspaces.operations import read_workspace_operation
from packages.contracts.agent.runtime import RuntimeStartRequest
from packages.contracts.tasks.proposals import InterfaceChangeDecision
from packages.contracts.tasks.work_items import WorkItemRequirements
from packages.contracts.tasks.work_plan import SetWorkPlanRequest, WorkPlan
from packages.contracts.workspaces.candidates import CandidateFreezeReceipt

_RECOVERABLE_PAUSED_REASONS = frozenset({
    "model_request_failed",
    "turn_timeout",
    "agent_turn_failed",
    "agent_run_cancelled",
    "task_paused",
    "workspace_handoff_active",
    *AUTO_CONTINUE_REASONS,
})


def _short_hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:24]


def _session_recoverable_for_resume(connection, session_id: str) -> bool:
    """人工恢复时，按最近一轮的中断原因判断能否继续。"""
    reason = connection.scalar(
        select(agent_runs.c.result_json["turn"]["reason_code"].astext)
        .where(agent_runs.c.session_id == session_id)
        .order_by(agent_runs.c.created_at.desc(), agent_runs.c.run_id.desc())
        .limit(1)
    )
    return reason in _RECOVERABLE_PAUSED_REASONS


def _ready_dev_targets(
    connection,
    task: Mapping[str, Any],
    *,
    require_depends_on: bool = False,
    allow_paused_recoverable: bool = False,
) -> list[tuple[str, str | None, int]]:
    task_id = task["task_id"]
    rows = connection.execute(
        select(work_items)
        .where(work_items.c.task_id == task_id, work_items.c.declaration_id == task["declaration_id"])
        .order_by(work_items.c.work_item_id)
    ).mappings().all()
    targets: list[tuple[str, str | None, int]] = []
    allowed_states = {"ready", "running", "submitted"} if allow_paused_recoverable else {"ready"}
    for row in rows:
        req = WorkItemRequirements.model_validate(row["run_requirements_json"])
        assignment = req.assignment
        if (assignment is None or assignment.key == "integration"
                or assignment.transferred_to is not None or row["state"] not in allowed_states):
            continue
        if require_depends_on and not assignment.depends_on:
            continue
        item_id = row["work_item_id"]
        owner_session_id = row["owner_session_id"]
        if owner_session_id is None and row["state"] != "ready":
            continue
        if active_work_item_run(connection, task_id, item_id, owner_session_id) is not None:
            continue
        if has_open_agent_wait(connection, task_id, item_id):
            continue
        if owner_session_id is None:
            targets.append((item_id, None, 0))
            continue
        session = connection.execute(select(
            agent_sessions.c.state, agent_sessions.c.version, agent_sessions.c.deleted_at,
        ).where(agent_sessions.c.session_id == owner_session_id)).mappings().one_or_none()
        if session is None or session["deleted_at"] is not None:
            continue
        if row["state"] == "submitted":
            can_resume = (
                allow_paused_recoverable
                and session["state"] == "paused"
                and _session_recoverable_for_resume(connection, owner_session_id)
            )
        else:
            can_resume = (
                session["state"] == "idle"
                or (
                    allow_paused_recoverable
                    and session["state"] == "paused"
                    and _session_recoverable_for_resume(connection, owner_session_id)
                )
            )
        if can_resume:
            targets.append((item_id, owner_session_id, session["version"]))
    return targets


def _start_ready_dev_work_items(
    ctx: AutopilotContext,
    starter: TaskAgentApplication,
    *,
    key_prefix: str,
    require_depends_on: bool = False,
    allow_paused_recoverable: bool = False,
    pending_items: frozenset[str] = frozenset(),
) -> AutopilotOutcome:
    with UnitOfWork(ctx.runtime.control_engine) as uow:
        task = uow.connection.execute(select(tasks).where(
            tasks.c.task_id == ctx.subject_id,
        )).mappings().one_or_none()
        if not task_is_current(task, ctx):
            return AutopilotOutcome("completed", "task_not_current")
        targets = _ready_dev_targets(
            uow.connection,
            task,
            require_depends_on=require_depends_on,
            allow_paused_recoverable=allow_paused_recoverable,
        )
    if pending_items:
        targets = [target for target in targets if target[0] not in pending_items]
    if not targets:
        return AutopilotOutcome("waiting_external", "no_ready_work_items")

    for item_id, session_id, session_version in targets:
        outcome = start_work_item_run(
            ctx, starter, item_id, role="developer",
            session_id=session_id, expected_session_version=session_version,
            idempotency_key=f"{key_prefix}-{_short_hash(item_id)}",
        )
        if outcome.reason_code != "agent_run_queued":
            return outcome
    return AutopilotOutcome("waiting_external", "developers_queued")


def handle_start_initial(ctx: AutopilotContext) -> AutopilotOutcome:
    return start_work_item_run(
        ctx, agent_starter(ctx), idempotency_key=f"auto-init-{_short_hash(ctx.workflow_id)}",
    )


def _handle_coordinator_plan(
    ctx: AutopilotContext, run_id: str, run_row: Mapping[str, Any],
) -> AutopilotOutcome:
    result_json = run_row["result_json"] if isinstance(run_row["result_json"], dict) else {}
    handoff = result_json.get("handoff") if isinstance(result_json.get("handoff"), dict) else {}
    if run_row["state"] != "succeeded" or handoff.get("reason") != "agent_plan_ready" or not handoff.get("plan"):
        return AutopilotOutcome("failed", "coordinator_plan_not_ready")
    try:
        plan = WorkPlan.model_validate(handoff["plan"])
    except ValidationError:
        return AutopilotOutcome("failed", "work_plan_invalid")

    with UnitOfWork(ctx.runtime.control_engine) as uow:
        task = uow.connection.execute(select(tasks).where(
            tasks.c.task_id == ctx.subject_id,
        )).mappings().one_or_none()
        if not task_is_current(task, ctx):
            return AutopilotOutcome("completed", "task_not_current")
        rows = uow.connection.execute(select(
            work_items.c.work_item_id, work_items.c.run_requirements_json,
        ).where(work_items.c.task_id == ctx.subject_id, work_items.c.declaration_id == task["declaration_id"],
                work_items.c.state != "cancelled")).mappings().all()
        already_planned = len(rows) > 1 or any(
            isinstance(row["run_requirements_json"], dict) and row["run_requirements_json"].get("assignment") is not None
            for row in rows
        )
        plan_request = SetWorkPlanRequest(
            expected_version=task["version"],
            expected_control_revision=task["control_revision"],
            expected_input_validity_revision=task["input_validity_revision"],
            plan=plan,
        )

    if not already_planned:
        saved = task_app(ctx).set_work_plan(
            ctx.actor, ctx.subject_id, plan_request,
            idempotency_key=f"auto-plan-{_short_hash(run_id)}",
        )
        if saved.status_code != 200:
            return AutopilotOutcome("failed", saved.body.code)

    return _start_ready_dev_work_items(
        ctx, agent_starter(ctx), key_prefix=f"auto-dev-{_short_hash(run_id)}",
    )


def _continue_agent_run(
    ctx: AutopilotContext, run_id: str, run_row: Mapping[str, Any], start_req: RuntimeStartRequest, *, resuming: bool,
) -> AutopilotOutcome:
    if run_row["state"] != ("interrupted" if resuming else "succeeded"):
        return AutopilotOutcome("failed", "agent_run_not_succeeded")
    role = start_req.policy.role
    session_id = start_req.runtime_input.session_id
    work_item_id = start_req.context.work_item_id
    with UnitOfWork(ctx.runtime.control_engine) as uow:
        task = uow.connection.execute(select(tasks).where(
            tasks.c.task_id == ctx.subject_id,
        )).mappings().one_or_none()
        if not task_is_current(task, ctx):
            return AutopilotOutcome("completed", "task_not_current")
        session = uow.connection.execute(select(agent_sessions).where(
            agent_sessions.c.session_id == session_id,
            agent_sessions.c.task_id == ctx.subject_id,
        )).mappings().one_or_none()
        expected_state = "paused" if resuming else "idle"
        if session is None or session["deleted_at"] is not None or session["state"] != expected_state:
            return AutopilotOutcome("waiting_external", "agent_session_not_idle")
        if session["version"] != start_req.runtime_input.expected_session_version + 1:
            return AutopilotOutcome("completed", "agent_run_not_current")
        item = uow.connection.execute(select(work_items).where(
            work_items.c.task_id == ctx.subject_id,
            work_items.c.declaration_id == task["declaration_id"],
            work_items.c.work_item_id == work_item_id,
        )).mappings().one_or_none()
        allowed_item_states = {"ready", "running", "submitted"} if role == "developer" else {"ready", "running"}
        if (item is None or item["state"] not in allowed_item_states
                or role == "developer" and item["owner_session_id"] != session_id):
            return AutopilotOutcome("waiting_user", "agent_work_item_not_continuable")
        if active_work_item_run(uow.connection, ctx.subject_id, work_item_id, session_id) is not None:
            return AutopilotOutcome("waiting_external", "agent_work_item_has_active_run")
        if has_open_agent_wait(uow.connection, ctx.subject_id, work_item_id):
            return AutopilotOutcome("waiting_external", "agent_operation_waiting")
        session_version = session["version"]

    return start_work_item_run(
        ctx, agent_starter(ctx), work_item_id, role=role,
        session_id=session_id, expected_session_version=session_version,
        idempotency_key=f"auto-cont-{_short_hash(run_id)}",
        queued_code=f"{role}_continuation_queued",
        automatic_continuation=not resuming,
    )


def _has_pending_modify_notice(connection, task_id: str, work_item_id: str) -> bool:
    n = interface_change_notices.c
    return connection.scalar(
        select(n.notice_id)
        .where(
            n.task_id == task_id,
            n.recipient_work_item_id == work_item_id,
            n.state == "pending",
            n.effect.in_(("modify", "recheck")),
        )
        .limit(1)
    ) is not None


def _wake_affected_developers(
    ctx: AutopilotContext,
    starter: TaskAgentApplication,
    affected_work_item_ids: list[str],
    *,
    key_prefix: str,
) -> AutopilotOutcome:
    if not affected_work_item_ids:
        return AutopilotOutcome("completed", "interface_proposal_approved")
    with UnitOfWork(ctx.runtime.control_engine) as uow:
        task = uow.connection.execute(
            select(tasks).where(tasks.c.task_id == ctx.subject_id)
        ).mappings().one_or_none()
        if not task_is_current(task, ctx):
            return AutopilotOutcome("completed", "task_not_current")
        pending_items = _pending_operation_items(uow.connection, ctx.subject_id)
        rows = uow.connection.execute(
            select(work_items)
            .where(
                work_items.c.task_id == ctx.subject_id,
                work_items.c.declaration_id == task["declaration_id"],
                work_items.c.work_item_id.in_(affected_work_item_ids),
            )
            .order_by(work_items.c.work_item_id)
        ).mappings().all()
        targets: list[tuple[str, str | None, int]] = []
        for row in rows:
            item_id = row["work_item_id"]
            if row["state"] not in {"ready", "running"} or item_id in pending_items:
                continue
            req = WorkItemRequirements.model_validate(row["run_requirements_json"])
            assignment = req.assignment
            if assignment is None or assignment.key == "integration" or assignment.transferred_to is not None:
                continue
            owner_session_id = row["owner_session_id"]
            if active_work_item_run(uow.connection, ctx.subject_id, item_id, owner_session_id) is not None:
                continue
            if has_open_agent_wait(uow.connection, ctx.subject_id, item_id):
                continue
            if owner_session_id is None:
                if row["state"] == "ready":
                    targets.append((item_id, None, 0))
                continue
            session = uow.connection.execute(
                select(agent_sessions.c.state, agent_sessions.c.version, agent_sessions.c.deleted_at)
                .where(agent_sessions.c.session_id == owner_session_id)
            ).mappings().one_or_none()
            if session is None or session["deleted_at"] is not None:
                continue
            if session["state"] == "idle":
                targets.append((item_id, owner_session_id, session["version"]))
    if not targets:
        return AutopilotOutcome("completed", "interface_proposal_approved")
    for item_id, session_id, session_version in targets:
        outcome = start_work_item_run(
            ctx,
            starter,
            item_id,
            role="developer",
            session_id=session_id,
            expected_session_version=session_version,
            idempotency_key=f"{key_prefix}-{_short_hash(item_id)}",
        )
        if outcome.reason_code != "agent_run_queued":
            return outcome
    return AutopilotOutcome("waiting_external", "developers_queued")


def handle_review_interface_proposal(ctx: AutopilotContext) -> AutopilotOutcome:
    """若有待复核的接口变更提案且协调工作项空闲，启动一轮轻量 Coordinator 复核。"""
    p = interface_change_proposals.c
    with UnitOfWork(ctx.runtime.control_engine) as uow:
        task = uow.connection.execute(
            select(tasks).where(tasks.c.task_id == ctx.subject_id)
        ).mappings().one_or_none()
        if not task_is_current(task, ctx):
            return AutopilotOutcome("completed", "task_not_current")
        integration_row = uow.connection.execute(
            select(work_items)
            .where(
                work_items.c.task_id == ctx.subject_id,
                work_items.c.declaration_id == task["declaration_id"],
                work_items.c.state != "cancelled",
                work_items.c.run_requirements_json["assignment"]["key"].astext == "integration",
            )
            .limit(1)
        ).mappings().one_or_none()
        if integration_row is None:
            return AutopilotOutcome("completed", "work_plan_not_found")
        integration_id = integration_row["work_item_id"]
        if active_work_item_run(uow.connection, ctx.subject_id, integration_id) is not None:
            return AutopilotOutcome("waiting_external", "coordinator_already_active")
        proposal = uow.connection.execute(
            select(p.proposal_id, p.state)
            .where(p.task_id == ctx.subject_id, p.state == "open")
            .order_by(p.created_at.asc(), p.proposal_id.asc())
            .limit(1)
        ).mappings().one_or_none()
        if proposal is None:
            return AutopilotOutcome("completed", "no_open_interface_proposals")
        proposal_id = proposal["proposal_id"]

    key = f"review-proposal-{_short_hash(f'{ctx.workflow_id}:{proposal_id}')}"
    outcome = start_work_item_run(
        ctx,
        agent_starter(ctx),
        integration_id,
        role="coordinator",
        idempotency_key=key,
        queued_code="coordinator_proposal_review_queued",
    )
    if outcome.reason_code == "coordinator_proposal_review_queued":
        with UnitOfWork(ctx.runtime.engine) as uow:
            coord_run_id = uow.connection.scalar(
                select(agent_runs.c.run_id)
                .join(agent_sessions, agent_sessions.c.session_id == agent_runs.c.session_id)
                .where(
                    agent_sessions.c.task_id == ctx.subject_id,
                    agent_sessions.c.work_item_id == integration_id,
                    agent_runs.c.start_json["policy"]["role"].astext == "coordinator",
                    agent_runs.c.state.in_(("queued", "running")),
                )
                .order_by(agent_runs.c.created_at.desc(), agent_runs.c.run_id.desc())
                .limit(1)
            )
            uow.connection.execute(
                update(interface_change_proposals)
                .where(p.proposal_id == proposal_id, p.state == "open")
                .values(
                    state="reviewing",
                    coordinator_run_id=coord_run_id,
                    updated_at=func.clock_timestamp(),
                )
            )
    return outcome


def _handle_coordinator_proposal_decision(
    ctx: AutopilotContext,
    run_id: str,
    run_row: Mapping[str, Any],
) -> AutopilotOutcome:
    result_json = run_row["result_json"] if isinstance(run_row["result_json"], dict) else {}
    handoff = result_json.get("handoff") if isinstance(result_json.get("handoff"), dict) else {}
    raw_decision = handoff.get("proposal_decision")
    if run_row["state"] != "succeeded" or handoff.get("reason") != "agent_proposal_decided" or not raw_decision:
        return AutopilotOutcome("failed", "interface_proposal_decision_missing")
    try:
        decision = InterfaceChangeDecision.model_validate(raw_decision)
    except ValidationError:
        return AutopilotOutcome("failed", "interface_proposal_decision_invalid")

    starter = agent_starter(ctx)
    p = interface_change_proposals.c
    n = interface_change_notices.c
    with UnitOfWork(ctx.runtime.engine) as uow:
        from modules.collaboration.command_support import lock_task_access
        from modules.identity.errors import IdentityError

        try:
            task, _ = lock_task_access(uow, ctx.actor, ctx.subject_id, "task.command")
        except (TaskBoundaryError, IdentityError):
            task = uow.connection.execute(
                select(tasks).where(tasks.c.task_id == ctx.subject_id).with_for_update()
            ).mappings().one_or_none()
        if not task_is_current(task, ctx):
            return AutopilotOutcome("completed", "task_not_current")
        existing = uow.connection.execute(
            select(p.state, p.coordinator_run_id)
            .where(p.task_id == ctx.subject_id, p.proposal_id == decision.proposal_id)
        ).mappings().one_or_none()
        if existing is not None and existing["state"] not in {"open", "reviewing"} and existing["coordinator_run_id"] == run_id:
            applied_state = existing["state"]
            affected_ids = list(
                uow.connection.scalars(
                    select(n.recipient_work_item_id).where(
                        n.proposal_id == decision.proposal_id,
                        n.effect.in_(("modify", "recheck")),
                    )
                ).all()
            )
        else:
            try:
                applied = apply_interface_proposal_decision_in_uow(
                    uow,
                    ctx.runtime.client,
                    ctx.actor,
                    task,
                    decision,
                    coordinator_run_id=run_id,
                    engineering_registration=starter.engineering_registration,
                    preview_installation=starter.preview_installation,
                )
            except TaskBoundaryError as error:
                return AutopilotOutcome("waiting_user", error.code)
            applied_state = applied["state"]
            affected_ids = list(applied["affected_work_item_ids"])

        next_open = uow.connection.scalar(
            select(p.proposal_id)
            .where(p.task_id == ctx.subject_id, p.state == "open")
            .order_by(p.created_at.asc(), p.proposal_id.asc())
            .limit(1)
        )
        if next_open is not None and ctx.runtime.client is not None:
            enqueue_autopilot(
                uow,
                ctx.runtime.client,
                "task.review_interface_proposal",
                ctx.subject_id,
                run_row["source_command_id"],
                f"review-interface-proposal-{next_open}",
                trigger_kind="interface_proposal_submitted",
                related_object_kind="interface_proposal",
                related_object_id=next_open,
            )

    if applied_state == "escalated":
        return AutopilotOutcome("waiting_user", "interface_proposal_escalated")
    if applied_state == "rejected":
        return AutopilotOutcome("completed", "interface_proposal_rejected")
    return _wake_affected_developers(
        ctx,
        starter,
        affected_ids,
        key_prefix=f"wake-prop-{_short_hash(run_id)}",
    )


def _continue_developer_for_interface_notices(
    ctx: AutopilotContext,
    run_id: str,
    start_req: RuntimeStartRequest,
) -> AutopilotOutcome | None:
    session_id = start_req.runtime_input.session_id
    work_item_id = start_req.context.work_item_id
    with UnitOfWork(ctx.runtime.engine) as uow:
        task = uow.connection.execute(
            select(tasks).where(tasks.c.task_id == ctx.subject_id).with_for_update()
        ).mappings().one_or_none()
        if not task_is_current(task, ctx):
            return AutopilotOutcome("completed", "task_not_current")
        if not _has_pending_modify_notice(uow.connection, ctx.subject_id, work_item_id):
            return None
        session = uow.connection.execute(
            select(agent_sessions).where(
                agent_sessions.c.session_id == session_id,
                agent_sessions.c.task_id == ctx.subject_id,
            )
        ).mappings().one_or_none()
        if session is None or session["deleted_at"] is not None:
            return None
        if session["state"] != "idle" and not (
            session["state"] == "paused" and _session_recoverable_for_resume(uow.connection, session_id)
        ):
            return None
        item = uow.connection.execute(
            select(work_items)
            .where(
                work_items.c.task_id == ctx.subject_id,
                work_items.c.declaration_id == task["declaration_id"],
                work_items.c.work_item_id == work_item_id,
            )
            .with_for_update()
        ).mappings().one_or_none()
        if item is None or item["owner_session_id"] != session_id or item["state"] not in {"ready", "running", "submitted"}:
            return None
        if active_work_item_run(uow.connection, ctx.subject_id, work_item_id, session_id) is not None:
            return AutopilotOutcome("waiting_external", "agent_work_item_has_active_run")
        if has_open_agent_wait(uow.connection, ctx.subject_id, work_item_id):
            return AutopilotOutcome("waiting_external", "agent_operation_waiting")
        if item["state"] == "submitted":
            req = WorkItemRequirements.model_validate(item["run_requirements_json"])
            updated_req = req.model_copy(update={"submitted_candidate_id": None})
            uow.connection.execute(
                update(work_items)
                .where(work_items.c.work_item_id == work_item_id)
                .values(state="ready", run_requirements_json=updated_req.model_dump(mode="json"))
            )
            refresh_work_dependencies(uow.connection, ctx.subject_id)
        session_version = session["version"]

    return start_work_item_run(
        ctx,
        agent_starter(ctx),
        work_item_id,
        role="developer",
        session_id=session_id,
        expected_session_version=session_version,
        idempotency_key=f"notice-cont-{_short_hash(run_id)}",
        queued_code="developer_notice_continuation_queued",
        automatic_continuation=False,
    )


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
            should_enqueue = _has_pending_modify_notice(uow.connection, task["task_id"], work_item_id)
    if should_enqueue:
        enqueue_autopilot(
            uow,
            client,
            "task.after_agent_run",
            task["task_id"],
            run["source_command_id"],
            f"auto-after-run-{run['run_id']}",
            trigger_kind="agent_run_finished",
            related_object_kind="agent_run",
            related_object_id=run["run_id"],
        )


def handle_after_agent_run(ctx: AutopilotContext) -> AutopilotOutcome:
    if (
        ctx.trigger_kind != "agent_run_finished"
        or ctx.related_object_kind != "agent_run"
        or not ctx.related_object_id
    ):
        return AutopilotOutcome("failed", "autopilot_run_key_unrecognized")

    run_id = ctx.related_object_id
    with UnitOfWork(ctx.runtime.control_engine) as uow:
        run_row = uow.connection.execute(
            select(
                agent_runs.c.run_id,
                agent_runs.c.session_id,
                agent_runs.c.source_command_id,
                agent_runs.c.state,
                agent_runs.c.start_json,
                agent_runs.c.result_json,
                agent_sessions.c.task_id,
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
        return _handle_coordinator_plan(ctx, run_id, run_row)
    if start_req.policy.role == "coordinator" and reason == "agent_proposal_decided":
        return _handle_coordinator_proposal_decision(ctx, run_id, run_row)
    if start_req.policy.role == "developer" and run_row["state"] == "succeeded":
        notice_outcome = _continue_developer_for_interface_notices(ctx, run_id, start_req)
        if notice_outcome is not None:
            return notice_outcome
    if start_req.policy.role == "developer" and reason == "agent_candidate_ready":
        return handle_candidate_progress(ctx)
    if start_req.policy.role in {"developer", "coordinator"} and reason in {*AUTO_CONTINUE_REASONS, "task_paused"}:
        return _continue_agent_run(ctx, run_id, run_row, start_req, resuming=reason == "task_paused")
    return AutopilotOutcome("completed", "autopilot_run_no_action")


def handle_candidate_progress(ctx: AutopilotContext) -> AutopilotOutcome:
    from modules.integration.autopilot_handlers import advance_current_candidate

    unlocked = _start_ready_dev_work_items(
        ctx, agent_starter(ctx), key_prefix=f"auto-cand-{_short_hash(ctx.workflow_id)}", require_depends_on=True,
    )
    if unlocked.reason_code != "no_ready_work_items":
        return unlocked
    return advance_current_candidate(ctx)


def enqueue_candidate_progress_in_uow(uow, client, operation_id: str, registration) -> str | None:
    require_transaction(uow.connection)
    if client is None or not registration.applicable or type(registration.receipt) is not CandidateFreezeReceipt:
        return None
    intent, _ = read_workspace_operation(uow.connection, operation_id)
    task_id = intent.result.task_id
    item_id = intent.result.binding.work_item_id
    # 组合和 Agent 还要核对本轮结果，分别由组合完成、Run 结束事件接着推进。
    if (intent.composition_command_id or active_work_item_run(uow.connection, task_id, item_id)
            or has_open_agent_wait(uow.connection, task_id, item_id)):
        return None
    task = uow.connection.execute(select(tasks).where(
        tasks.c.task_id == task_id, tasks.c.deleted_at.is_(None),
    )).mappings().one_or_none()
    if (task is None or task["state"] != "active"
            or task["ordinary_progress_closed"] or task["cancel_requested_at"] is not None
            or task["input_status"] != "valid"):
        return None
    return enqueue_autopilot(
        uow,
        client,
        "task.after_candidate",
        task_id,
        intent.result.command_id,
        f"auto-after-candidate-{registration.receipt.snapshot.candidate_id}",
        trigger_kind="candidate_frozen",
        related_object_kind="candidate",
        related_object_id=registration.receipt.snapshot.candidate_id,
    )


def _pending_operation_items(connection, task_id: str) -> frozenset[str]:
    from modules.sandboxes.development_tables import (
        workspace_development_environment_operations as dev_operations,
        workspace_development_environments as environments,
    )
    from modules.workspaces.operations import pending_workspace_operations

    items = set(connection.scalars(select(environments.c.work_item_id).join(dev_operations).where(
        dev_operations.c.task_id == task_id, dev_operations.c.operation_state == "pending",
    )))
    for operation in pending_workspace_operations(connection, task_id):
        intent, _ = read_workspace_operation(connection, operation.operation_ref.object_id)
        items.add(intent.result.binding.work_item_id)
    return frozenset(items)


def _has_active_agent(connection, task_id: str) -> bool:
    return connection.scalar(
        select(agent_runs.c.run_id)
        .join(agent_sessions, agent_sessions.c.session_id == agent_runs.c.session_id)
        .where(
            agent_sessions.c.task_id == task_id,
            agent_sessions.c.deleted_at.is_(None),
            agent_runs.c.state.in_(("queued", "running")),
        )
        .limit(1)
    ) is not None or has_open_agent_wait(connection, task_id)


def _resume_from_merge_entry(ctx: AutopilotContext, task: Mapping[str, Any], entry) -> AutopilotOutcome | None:
    from modules.collaboration.autopilot_completion import _complete_after_merge
    from modules.integration.autopilot_handlers import (
        _dispose_or_start_final_check, handle_merge_conflict_for_entry, process_final_check_outcome,
    )
    from modules.integration.autopilot_rework import withdraw_merge_entry
    from modules.integration.product_checks import last_check
    from modules.sync.tables import event_log

    if (entry.control_revision != task["control_revision"]
            or entry.input_validity_revision != task["input_validity_revision"]):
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
                uow.connection,
                event_log.c.project_id == task["project_id"],
                event_log.c.payload["task_id"].astext == ctx.subject_id,
                event_log.c.payload["subject_id"].astext == entry.attempt_id,
            )
        if final_check is None:
            return _dispose_or_start_final_check(ctx, entry)
        if final_check.state in {"queued", "running"}:
            return AutopilotOutcome("waiting_external", "task_progress_already_active")
        return process_final_check_outcome(ctx, entry, final_check)
    return AutopilotOutcome("waiting_external", "task_progress_already_active")


def _resume_composition(
    ctx: AutopilotContext,
    task: Mapping[str, Any],
    items_by_key: Mapping[str, tuple[Mapping[str, Any], WorkItemRequirements]],
) -> AutopilotOutcome:
    from modules.collaboration.work_dependencies import current_submissions
    from modules.integration.autopilot_handlers import (
        _REWORKABLE_COMPOSITION_CODES, advance_current_candidate, handle_composition_conflict,
    )
    from modules.integration.composition import latest_composition

    dev_items = [row for key, (row, _) in items_by_key.items() if key != "integration"]
    if "integration" not in items_by_key or not dev_items:
        return AutopilotOutcome("waiting_user", "task_resume_no_action")
    if not all(row["state"] in {"submitted", "accepted"} for row in dev_items):
        return AutopilotOutcome("waiting_user", "task_resume_no_action")

    with UnitOfWork(ctx.runtime.control_engine) as uow:
        latest = latest_composition(uow.connection, task)
    if latest is not None and latest.state == "queued":
        return AutopilotOutcome("waiting_external", "task_progress_already_active")
    if latest is not None and latest.state == "blocked" and latest.code in _REWORKABLE_COMPOSITION_CODES:
        submitted = current_submissions(req for _, req in items_by_key.values())
        needed = items_by_key["integration"][1].assignment.depends_on
        if needed and {src.key: src.candidate_id for src in latest.sources} == {
            key: submitted.get(key) for key in needed
        }:
            return handle_composition_conflict(ctx, latest)
    return advance_current_candidate(ctx)


def _resume_single_work_item(
    ctx: AutopilotContext,
    item: Mapping[str, Any],
    idempotency_key: str,
) -> AutopilotOutcome:
    if item["state"] == "submitted":
        session_id = item["owner_session_id"]
        recoverable_version: int | None = None
        if session_id is not None:
            with UnitOfWork(ctx.runtime.control_engine) as uow:
                task = uow.connection.execute(select(tasks).where(tasks.c.task_id == ctx.subject_id)).mappings().one_or_none()
                if not task_is_current(task, ctx):
                    return AutopilotOutcome("completed", "task_not_current")
                session = uow.connection.execute(select(agent_sessions).where(
                    agent_sessions.c.session_id == session_id,
                    agent_sessions.c.task_id == ctx.subject_id,
                )).mappings().one_or_none()
                if (
                    session is not None
                    and session["deleted_at"] is None
                    and session["state"] == "paused"
                    and _session_recoverable_for_resume(uow.connection, session_id)
                ):
                    recoverable_version = session["version"]
        if recoverable_version is not None:
            return start_work_item_run(
                ctx, agent_starter(ctx), item["work_item_id"], role="developer",
                session_id=session_id, expected_session_version=recoverable_version,
                idempotency_key=idempotency_key,
                queued_code="developer_continuation_queued",
            )
        from modules.integration.autopilot_handlers import advance_current_candidate

        return advance_current_candidate(ctx)

    if item["state"] not in {"ready", "running"}:
        return AutopilotOutcome("waiting_user", "task_resume_no_action")

    session_id = item["owner_session_id"]
    if session_id is None:
        if item["state"] != "ready":
            return AutopilotOutcome("waiting_user", "agent_work_item_not_continuable")
        return start_work_item_run(
            ctx, agent_starter(ctx), item["work_item_id"], role="developer",
            idempotency_key=idempotency_key,
            queued_code="initial_developer_queued",
        )

    with UnitOfWork(ctx.runtime.control_engine) as uow:
        task = uow.connection.execute(select(tasks).where(tasks.c.task_id == ctx.subject_id)).mappings().one_or_none()
        if not task_is_current(task, ctx):
            return AutopilotOutcome("completed", "task_not_current")
        session = uow.connection.execute(select(agent_sessions).where(
            agent_sessions.c.session_id == session_id,
            agent_sessions.c.task_id == ctx.subject_id,
        )).mappings().one_or_none()
        if session is None or session["deleted_at"] is not None:
            return AutopilotOutcome("waiting_user", "agent_session_not_found")
        can_resume = (
            session["state"] == "idle"
            or (
                session["state"] == "paused"
                and _session_recoverable_for_resume(uow.connection, session_id)
            )
        )
        if not can_resume:
            if session["state"] in {"queued", "running"}:
                return AutopilotOutcome("waiting_external", "agent_session_not_idle")
            return AutopilotOutcome("waiting_user", "agent_work_item_not_continuable")
        session_version = session["version"]

    return start_work_item_run(
        ctx, agent_starter(ctx), item["work_item_id"], role="developer",
        session_id=session_id, expected_session_version=session_version,
        idempotency_key=idempotency_key,
        queued_code="developer_continuation_queued",
    )


def handle_resume_progress(ctx: AutopilotContext) -> AutopilotOutcome:
    from modules.integration.merge_tables import merge_queue
    from packages.contracts.integration.merge_queue import MergeQueueEntry

    key = f"auto-resume-run-{_short_hash(ctx.workflow_id)}"
    starter = agent_starter(ctx)
    with UnitOfWork(ctx.runtime.control_engine) as uow:
        task = uow.connection.execute(select(tasks).where(
            tasks.c.task_id == ctx.subject_id,
        )).mappings().one_or_none()
        if not task_is_current(task, ctx):
            return AutopilotOutcome("completed", "task_not_current")
        if has_active_handoff(uow.connection, ctx.subject_id):
            return AutopilotOutcome("waiting_user", "workspace_handoff_active")
        if ctx.recovering:
            # 原 Run 可能已提交候选或分工。后续步骤由它的完成事件唤醒。
            previous = recover_work_item_run(uow.connection, ctx, key, "task_progress_already_active")
            if previous is not None:
                return previous
        wait_result = resume_task_waits_in_uow(
            uow, ctx.runtime.client, ctx.subject_id, engineering_registration=starter.engineering_registration,
            preview_installation=starter.preview_installation,
        )
        pending_items = _pending_operation_items(uow.connection, ctx.subject_id)
        busy = None
        if wait_result is not None:
            state = "waiting_external" if wait_result == "agent_wait_continuation_queued" else "waiting_user"
            busy = AutopilotOutcome(state, wait_result)
        elif pending_items or _has_active_agent(uow.connection, ctx.subject_id):
            busy = AutopilotOutcome("waiting_external", "task_progress_already_active")

        merge_payload = uow.connection.scalar(select(merge_queue.c.record_json).where(
            merge_queue.c.task_id == ctx.subject_id,
            merge_queue.c.state != "withdrawn",
        ).order_by(merge_queue.c.position.desc()).limit(1))
        merge_entry = MergeQueueEntry.model_validate(merge_payload) if merge_payload is not None else None

        rows = uow.connection.execute(select(work_items).where(
            work_items.c.task_id == ctx.subject_id,
            work_items.c.declaration_id == task["declaration_id"],
            work_items.c.state != "cancelled",
        ).order_by(work_items.c.work_item_id)).mappings().all()
        has_session = uow.connection.scalar(select(agent_sessions.c.session_id).where(
            agent_sessions.c.task_id == ctx.subject_id,
            agent_sessions.c.deleted_at.is_(None),
        ).limit(1)) is not None
        latest_coord_run = uow.connection.execute(
            select(
                agent_runs.c.run_id,
                agent_runs.c.session_id,
                agent_runs.c.state,
                agent_runs.c.result_json,
                agent_sessions.c.state.label("session_state"),
                agent_sessions.c.version.label("session_version"),
            )
            .join(agent_sessions, agent_sessions.c.session_id == agent_runs.c.session_id)
            .where(
                agent_sessions.c.task_id == ctx.subject_id,
                agent_sessions.c.deleted_at.is_(None),
                agent_runs.c.start_json["policy"]["role"].astext == "coordinator",
            )
            .order_by(agent_runs.c.created_at.desc(), agent_runs.c.run_id.desc())
            .limit(1)
        ).mappings().one_or_none()
        coord_can_continue = False
        if latest_coord_run is not None:
            coord_res = (
                latest_coord_run["result_json"]
                if isinstance(latest_coord_run["result_json"], dict)
                else {}
            )
            coord_turn = coord_res.get("turn") if isinstance(coord_res.get("turn"), dict) else {}
            coord_reason = coord_turn.get("reason_code")
            coord_state = latest_coord_run["session_state"]
            coord_can_continue = (
                (coord_state == "idle" and coord_reason != "agent_rework_suggested")
                or (
                    coord_state == "paused"
                    and _session_recoverable_for_resume(uow.connection, latest_coord_run["session_id"])
                )
            )

    if merge_entry is not None:
        if busy is not None:
            return busy
        resumed = _resume_from_merge_entry(ctx, task, merge_entry)
        if resumed is not None:
            return resumed

    if not rows:
        return AutopilotOutcome("waiting_user", "task_resume_no_action")

    parsed = [(row, WorkItemRequirements.model_validate(row["run_requirements_json"])) for row in rows]
    items_by_key = {
        req.assignment.key: (row, req)
        for row, req in parsed
        if req.assignment is not None and req.assignment.transferred_to is None
    }
    if items_by_key:
        review_outcome = handle_review_interface_proposal(ctx)
        # 同行的运行或等待只能阻止自己的工作项和最终组合，独立的开发项仍可继续。
        started = _start_ready_dev_work_items(
            ctx, starter, key_prefix=f"auto-resume-dev-{_short_hash(ctx.workflow_id)}",
            allow_paused_recoverable=True, pending_items=pending_items,
        )
        if started.reason_code != "no_ready_work_items":
            return started
        if review_outcome.reason_code in {"coordinator_proposal_review_queued", "coordinator_already_active"}:
            return review_outcome
        return busy or _resume_composition(ctx, task, items_by_key)

    if busy is not None:
        return busy
    if len(parsed) == 1 and parsed[0][1].assignment is None:
        initial_row = parsed[0][0]
        if not has_session and initial_row["state"] in {"pending", "ready"}:
            return start_work_item_run(ctx, starter, idempotency_key=key)
        if task["collaboration_mode"] == "multi":
            if latest_coord_run is not None:
                res = latest_coord_run["result_json"] if isinstance(latest_coord_run["result_json"], dict) else {}
                handoff = res.get("handoff") if isinstance(res.get("handoff"), dict) else {}
                if (latest_coord_run["state"] == "succeeded"
                        and handoff.get("reason") == "agent_plan_ready" and handoff.get("plan")):
                    return _handle_coordinator_plan(ctx, latest_coord_run["run_id"], latest_coord_run)
                if coord_can_continue and initial_row["state"] in {"pending", "ready", "running", "submitted"}:
                    coord_session_id = latest_coord_run["session_id"]
                    coord_session_version = latest_coord_run["session_version"]
                    return start_work_item_run(
                        ctx,
                        starter,
                        initial_row["work_item_id"],
                        role="coordinator",
                        session_id=coord_session_id,
                        expected_session_version=coord_session_version,
                        idempotency_key=key,
                        queued_code="coordinator_continuation_queued",
                    )
            return AutopilotOutcome("waiting_user", "task_resume_no_action")
        return _resume_single_work_item(ctx, initial_row, key)

    return AutopilotOutcome("waiting_user", "task_resume_no_action")


def register_development_autopilot_handlers() -> None:
    register_autopilot_handler("task.start_initial", handle_start_initial, admit_task)
    register_autopilot_handler("task.resume_progress", handle_resume_progress, admit_task)
    register_autopilot_handler("task.after_agent_run", handle_after_agent_run, admit_task)
    register_autopilot_handler("task.after_candidate", handle_candidate_progress, admit_task)
    register_autopilot_handler("task.review_interface_proposal", handle_review_interface_proposal, admit_task)
