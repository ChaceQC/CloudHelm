"""开发任务推进辅助步骤：工作项派发、协调方案与提案落地、恢复与组合续跑。"""

from __future__ import annotations

from collections.abc import Callable, Mapping
import hashlib
from typing import Any

from pydantic import ValidationError
from sqlalchemy import select, update

from database.uow import UnitOfWork
from modules.agent_runtime.registration import active_work_item_run
from modules.agent_runtime.tables import agent_runs, agent_sessions
from modules.collaboration.task_entry import TaskAgentApplication
from modules.agent_runtime.agent_start import AUTO_CONTINUE_REASONS, start_work_item_run
from modules.collaboration.task_entry import agent_starter
from modules.agent_runtime.agent_waits import has_open_agent_wait
from modules.tasks.autopilot import enqueue_autopilot, task_is_current
from modules.orchestration.task_app import task_app
from modules.common.errors import TaskBoundaryError
from modules.collaboration.proposal_decision import apply_interface_proposal_decision_in_uow
from modules.tasks.proposal_tables import interface_change_notices, interface_change_proposals
from modules.tasks.store import update_work_item_by_id_in_uow
from modules.tasks.tables import tasks, work_items
from modules.tasks.work_dependencies import refresh_work_dependencies
from modules.workflow.autopilot import AutopilotContext
from modules.common.outcomes import AutopilotOutcome
from modules.workspaces.operations import read_workspace_operation
from packages.contracts.agent.runtime import RuntimeStartRequest
from packages.contracts.tasks.proposals import InterfaceChangeDecision
from packages.contracts.tasks.work_items import WorkItemRequirements
from packages.contracts.tasks.work_plan import SetWorkPlanRequest, WorkPlan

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


def has_pending_modify_notice(connection, task_id: str, work_item_id: str) -> bool:
    n = interface_change_notices.c
    return connection.scalar(
        select(n.notice_id).where(
            n.task_id == task_id, n.recipient_work_item_id == work_item_id,
            n.state == "pending", n.effect.in_(("modify", "recheck")),
        ).limit(1)
    ) is not None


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


def ready_dev_targets(
    connection, task: Mapping[str, Any], *, require_depends_on: bool = False, allow_paused_recoverable: bool = False,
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
        assignment = WorkItemRequirements.model_validate(row["run_requirements_json"]).assignment
        if assignment is None or assignment.key == "integration" or assignment.transferred_to is not None or row["state"] not in allowed_states:
            continue
        if require_depends_on and not assignment.depends_on:
            continue
        item_id, owner_session_id = row["work_item_id"], row["owner_session_id"]
        if owner_session_id is None and row["state"] != "ready":
            continue
        if active_work_item_run(connection, task_id, item_id, owner_session_id) is not None or has_open_agent_wait(connection, task_id, item_id):
            continue
        if owner_session_id is None:
            targets.append((item_id, None, 0))
            continue
        session = connection.execute(
            select(agent_sessions.c.state, agent_sessions.c.version, agent_sessions.c.deleted_at)
            .where(agent_sessions.c.session_id == owner_session_id)
        ).mappings().one_or_none()
        if session is None or session["deleted_at"] is not None:
            continue
        recoverable_paused = (
            allow_paused_recoverable and session["state"] == "paused"
            and session_recoverable_for_resume(connection, owner_session_id)
        )
        can_resume = recoverable_paused if row["state"] == "submitted" else (session["state"] == "idle" or recoverable_paused)
        if can_resume:
            targets.append((item_id, owner_session_id, session["version"]))
    return targets


def start_ready_dev_work_items(
    ctx: AutopilotContext, starter: TaskAgentApplication, *, key_prefix: str,
    require_depends_on: bool = False, allow_paused_recoverable: bool = False,
    pending_items: frozenset[str] = frozenset(),
    start_run: Callable[..., AutopilotOutcome] = start_work_item_run,
) -> AutopilotOutcome:
    with UnitOfWork(ctx.runtime.control_engine) as uow:
        task = uow.connection.execute(select(tasks).where(tasks.c.task_id == ctx.subject_id)).mappings().one_or_none()
        if not task_is_current(task, ctx):
            return AutopilotOutcome("completed", "task_not_current")
        targets = ready_dev_targets(
            uow.connection, task, require_depends_on=require_depends_on,
            allow_paused_recoverable=allow_paused_recoverable,
        )
    if pending_items:
        targets = [target for target in targets if target[0] not in pending_items]
    if not targets:
        return AutopilotOutcome("waiting_external", "no_ready_work_items")

    for item_id, session_id, session_version in targets:
        outcome = start_run(
            ctx, starter, item_id, role="developer", session_id=session_id,
            expected_session_version=session_version, idempotency_key=f"{key_prefix}-{short_hash(item_id)}",
        )
        if outcome.reason_code != "agent_run_queued":
            return outcome
    return AutopilotOutcome("waiting_external", "developers_queued")


def handle_coordinator_plan(
    ctx: AutopilotContext, run_id: str, run_row: Mapping[str, Any], *,
    start_run: Callable[..., AutopilotOutcome] = start_work_item_run,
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
        task = uow.connection.execute(select(tasks).where(tasks.c.task_id == ctx.subject_id)).mappings().one_or_none()
        if not task_is_current(task, ctx):
            return AutopilotOutcome("completed", "task_not_current")
        rows = uow.connection.execute(
            select(work_items.c.work_item_id, work_items.c.run_requirements_json).where(
                work_items.c.task_id == ctx.subject_id, work_items.c.declaration_id == task["declaration_id"],
                work_items.c.state != "cancelled",
            )
        ).mappings().all()
        already_planned = len(rows) > 1 or any(
            isinstance(row["run_requirements_json"], dict) and row["run_requirements_json"].get("assignment") is not None
            for row in rows
        )
        plan_request = SetWorkPlanRequest(
            expected_version=task["version"], expected_control_revision=task["control_revision"],
            expected_input_validity_revision=task["input_validity_revision"], plan=plan,
        )

    if not already_planned:
        saved = task_app(ctx).set_work_plan(
            ctx.actor, ctx.subject_id, plan_request, idempotency_key=f"auto-plan-{short_hash(run_id)}",
        )
        if saved.status_code != 200:
            return AutopilotOutcome("failed", saved.body.code)

    return start_ready_dev_work_items(
        ctx, agent_starter(ctx), key_prefix=f"auto-dev-{short_hash(run_id)}", start_run=start_run,
    )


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
        expected_state = "paused" if resuming else "idle"
        if session is None or session["deleted_at"] is not None or session["state"] != expected_state:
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


def wake_affected_developers(
    ctx: AutopilotContext, starter: TaskAgentApplication, affected_work_item_ids: list[str], *,
    key_prefix: str, start_run: Callable[..., AutopilotOutcome] = start_work_item_run,
) -> AutopilotOutcome:
    if not affected_work_item_ids:
        return AutopilotOutcome("completed", "interface_proposal_approved")
    with UnitOfWork(ctx.runtime.control_engine) as uow:
        task = uow.connection.execute(select(tasks).where(tasks.c.task_id == ctx.subject_id)).mappings().one_or_none()
        if not task_is_current(task, ctx):
            return AutopilotOutcome("completed", "task_not_current")
        pending_items = pending_operation_items(uow.connection, ctx.subject_id)
        rows = uow.connection.execute(
            select(work_items).where(
                work_items.c.task_id == ctx.subject_id, work_items.c.declaration_id == task["declaration_id"],
                work_items.c.work_item_id.in_(affected_work_item_ids),
            ).order_by(work_items.c.work_item_id)
        ).mappings().all()
        targets: list[tuple[str, str | None, int]] = []
        for row in rows:
            item_id = row["work_item_id"]
            if row["state"] not in {"ready", "running"} or item_id in pending_items:
                continue
            assignment = WorkItemRequirements.model_validate(row["run_requirements_json"]).assignment
            if assignment is None or assignment.key == "integration" or assignment.transferred_to is not None:
                continue
            owner_session_id = row["owner_session_id"]
            if active_work_item_run(uow.connection, ctx.subject_id, item_id, owner_session_id) is not None or has_open_agent_wait(uow.connection, ctx.subject_id, item_id):
                continue
            if owner_session_id is None:
                if row["state"] == "ready":
                    targets.append((item_id, None, 0))
                continue
            session = uow.connection.execute(
                select(agent_sessions.c.state, agent_sessions.c.version, agent_sessions.c.deleted_at)
                .where(agent_sessions.c.session_id == owner_session_id)
            ).mappings().one_or_none()
            if session is not None and session["deleted_at"] is None and session["state"] == "idle":
                targets.append((item_id, owner_session_id, session["version"]))
    if not targets:
        return AutopilotOutcome("completed", "interface_proposal_approved")
    for item_id, session_id, session_version in targets:
        outcome = start_run(
            ctx, starter, item_id, role="developer", session_id=session_id,
            expected_session_version=session_version, idempotency_key=f"{key_prefix}-{short_hash(item_id)}",
        )
        if outcome.reason_code != "agent_run_queued":
            return outcome
    return AutopilotOutcome("waiting_external", "developers_queued")


def _apply_proposal_decision_tx(
    ctx: AutopilotContext, run_id: str, run_row: Mapping[str, Any],
    decision: InterfaceChangeDecision, starter: TaskAgentApplication,
) -> tuple[AutopilotOutcome | None, str, list[str]]:
    p, n = interface_change_proposals.c, interface_change_notices.c
    with UnitOfWork(ctx.runtime.engine) as uow:
        from modules.tasks.command_support import lock_task_access
        from modules.common.errors import IdentityError

        try:
            task, _ = lock_task_access(uow, ctx.actor, ctx.subject_id, "task.command")
        except (TaskBoundaryError, IdentityError):
            task = uow.connection.execute(select(tasks).where(tasks.c.task_id == ctx.subject_id).with_for_update()).mappings().one_or_none()
        if not task_is_current(task, ctx):
            return AutopilotOutcome("completed", "task_not_current"), "", []
        existing = uow.connection.execute(
            select(p.state, p.coordinator_run_id).where(p.task_id == ctx.subject_id, p.proposal_id == decision.proposal_id)
        ).mappings().one_or_none()
        if existing is not None and existing["state"] not in {"open", "reviewing"} and existing["coordinator_run_id"] == run_id:
            applied_state = existing["state"]
            affected_ids = list(uow.connection.scalars(
                select(n.recipient_work_item_id).where(n.proposal_id == decision.proposal_id, n.effect.in_(("modify", "recheck")))
            ).all())
        else:
            try:
                applied = apply_interface_proposal_decision_in_uow(
                    uow, ctx.runtime.client, ctx.actor, task, decision, coordinator_run_id=run_id,
                    engineering_registration=starter.engineering_registration, preview_installation=starter.preview_installation,
                )
            except TaskBoundaryError as error:
                return AutopilotOutcome("waiting_user", error.code), "", []
            applied_state, affected_ids = applied["state"], list(applied["affected_work_item_ids"])

        next_open = uow.connection.scalar(
            select(p.proposal_id).where(p.task_id == ctx.subject_id, p.state == "open")
            .order_by(p.created_at.asc(), p.proposal_id.asc()).limit(1)
        )
        if next_open is not None and ctx.runtime.client is not None:
            enqueue_autopilot(
                uow, ctx.runtime.client, "task.review_interface_proposal", ctx.subject_id,
                run_row["source_command_id"], f"review-interface-proposal-{next_open}",
                trigger_kind="interface_proposal_submitted", related_object_kind="interface_proposal", related_object_id=next_open,
            )
    return None, applied_state, affected_ids


def handle_coordinator_proposal_decision(
    ctx: AutopilotContext, run_id: str, run_row: Mapping[str, Any], *,
    start_run: Callable[..., AutopilotOutcome] = start_work_item_run,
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
    early_outcome, applied_state, affected_ids = _apply_proposal_decision_tx(ctx, run_id, run_row, decision, starter)
    if early_outcome is not None:
        return early_outcome
    if applied_state == "escalated":
        return AutopilotOutcome("waiting_user", "interface_proposal_escalated")
    if applied_state == "rejected":
        return AutopilotOutcome("completed", "interface_proposal_rejected")
    return wake_affected_developers(ctx, starter, affected_ids, key_prefix=f"wake-prop-{short_hash(run_id)}", start_run=start_run)


def continue_developer_for_interface_notices(
    ctx: AutopilotContext, run_id: str, start_req: RuntimeStartRequest, *,
    start_run: Callable[..., AutopilotOutcome] = start_work_item_run,
) -> AutopilotOutcome | None:
    session_id, work_item_id = start_req.runtime_input.session_id, start_req.context.work_item_id
    with UnitOfWork(ctx.runtime.engine) as uow:
        task = uow.connection.execute(select(tasks).where(tasks.c.task_id == ctx.subject_id).with_for_update()).mappings().one_or_none()
        if not task_is_current(task, ctx):
            return AutopilotOutcome("completed", "task_not_current")
        if not has_pending_modify_notice(uow.connection, ctx.subject_id, work_item_id):
            return None
        session = uow.connection.execute(
            select(agent_sessions).where(agent_sessions.c.session_id == session_id, agent_sessions.c.task_id == ctx.subject_id)
        ).mappings().one_or_none()
        if session is None or session["deleted_at"] is not None:
            return None
        if session["state"] != "idle" and not (session["state"] == "paused" and session_recoverable_for_resume(uow.connection, session_id)):
            return None
        item = uow.connection.execute(
            select(work_items).where(
                work_items.c.task_id == ctx.subject_id, work_items.c.declaration_id == task["declaration_id"],
                work_items.c.work_item_id == work_item_id,
            ).with_for_update()
        ).mappings().one_or_none()
        if item is None or item["owner_session_id"] != session_id or item["state"] not in {"ready", "running", "submitted"}:
            return None
        if active_work_item_run(uow.connection, ctx.subject_id, work_item_id, session_id) is not None:
            return AutopilotOutcome("waiting_external", "agent_work_item_has_active_run")
        if has_open_agent_wait(uow.connection, ctx.subject_id, work_item_id):
            return AutopilotOutcome("waiting_external", "agent_operation_waiting")
        if item["state"] == "submitted":
            updated_req = WorkItemRequirements.model_validate(item["run_requirements_json"]).model_copy(update={"submitted_candidate_id": None})
            update_work_item_by_id_in_uow(uow.connection, work_item_id, {
                "state": "ready",
                "run_requirements_json": updated_req.model_dump(mode="json"),
            })
            refresh_work_dependencies(uow.connection, ctx.subject_id)
        session_version = session["version"]

    return start_run(
        ctx, agent_starter(ctx), work_item_id, role="developer", session_id=session_id,
        expected_session_version=session_version, idempotency_key=f"notice-cont-{short_hash(run_id)}",
        queued_code="developer_notice_continuation_queued", automatic_continuation=False,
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


def resume_composition(
    ctx: AutopilotContext, task: Mapping[str, Any],
    items_by_key: Mapping[str, tuple[Mapping[str, Any], WorkItemRequirements]],
) -> AutopilotOutcome:
    from modules.tasks.work_dependencies import current_submissions
    from modules.orchestration.integration_handlers import (
        REWORKABLE_COMPOSITION_CODES,
        advance_current_candidate,
        handle_composition_conflict,
    )
    from modules.integration.composition import latest_composition

    dev_items = [row for key, (row, _) in items_by_key.items() if key != "integration"]
    if "integration" not in items_by_key or not dev_items or not all(row["state"] in {"submitted", "accepted"} for row in dev_items):
        return AutopilotOutcome("waiting_user", "task_resume_no_action")
    with UnitOfWork(ctx.runtime.control_engine) as uow:
        latest = latest_composition(uow.connection, task)
    if latest is not None and latest.state == "queued":
        return AutopilotOutcome("waiting_external", "task_progress_already_active")
    if latest is not None and latest.state == "blocked" and latest.code in REWORKABLE_COMPOSITION_CODES:
        submitted = current_submissions(req for _, req in items_by_key.values())
        needed = items_by_key["integration"][1].assignment.depends_on
        if needed and {src.key: src.candidate_id for src in latest.sources} == {key: submitted.get(key) for key in needed}:
            return handle_composition_conflict(ctx, latest)
    return advance_current_candidate(ctx)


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
        is_recoverable_paused = session["state"] == "paused" and session_recoverable_for_resume(uow.connection, session_id)
        if only_recoverable_paused:
            return (None, session["version"]) if is_recoverable_paused else (None, None)
        if session["state"] == "idle" or is_recoverable_paused:
            return None, session["version"]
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
