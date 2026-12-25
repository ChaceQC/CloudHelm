"""Domain autopilot handlers for Stage 1.2: auto-start, auto-plan, auto-continue, and dependency unlock."""

from __future__ import annotations

from collections.abc import Callable, Mapping
import hashlib
from typing import Any

from sqlalchemy import select

from database.uow import UnitOfWork, require_transaction
from modules.agent_runtime.operation_tables import agent_operation_waits
from modules.agent_runtime.registration import active_work_item_run
from modules.agent_runtime.tables import agent_runs, agent_sessions
from modules.agent_runtime.task_entry import TaskAgentApplication
from modules.collaboration.application import TaskApplication
from modules.collaboration.tables import task_wait_conditions, tasks, work_items
from modules.operations.investigation_tables import incident_investigations
from modules.projects.tables import projects
from modules.workflow.autopilot import (
    AutopilotContext, AutopilotOutcome, enqueue_autopilot, register_autopilot_handler,
)
from modules.workspaces.handoff_tables import workspace_handoffs
from modules.workspaces.operations import read_workspace_operation
from packages.contracts.p1.workspace_candidates import CandidateFreezeReceipt
from packages.contracts.p2.runtime import RuntimeStartRequest
from packages.contracts.p2.task_agent import StartTaskAgentRequest
from packages.contracts.p2.work_item_run import WorkItemRequirements
from packages.contracts.p2.work_plan import SetWorkPlanRequest, WorkPlan

_AUTO_CONTINUE_REASONS = frozenset({
    "agent_continue_required",
    "turn_limit_reached",
    "agent_run_deadline_exceeded",
    "agent_output_token_limit",
})
_RECOVERABLE_PAUSED_REASONS = frozenset({
    "model_request_failed",
    "turn_timeout",
    "agent_turn_failed",
    "agent_run_cancelled",
    "task_paused",
    "agent_output_token_limit",
    "turn_limit_reached",
    "agent_run_deadline_exceeded",
    "agent_continue_required",
})
_WAIT_TRANSITION_REASONS = frozenset({
    "agent_workspace_preparing",
    "agent_operation_waiting",
    "agent_reply_waiting",
})
_STOP_PROPAGATION_CODES = frozenset({
    "model_budget_exhausted",
    "agent_budget_currency_unsupported",
    "model_pricing_unavailable",
    "agent_model_configuration_not_configured",
    "agent_model_configuration_disabled",
    "agent_model_secret_unavailable",
    "task_paused",
    "task_cancelled",
    "task_not_active",
    "task_progress_closed",
    "input_not_current",
    "workspace_handoff_active",
    "permission_denied",
    "permission_revision_changed",
    "identity_not_current",
})


_candidate_ready_hook: Callable[[AutopilotContext, str, Mapping[str, Any]], AutopilotOutcome] | None = None


def register_candidate_ready_hook(
    hook: Callable[[AutopilotContext, str, Mapping[str, Any]], AutopilotOutcome] | None,
) -> None:
    global _candidate_ready_hook
    _candidate_ready_hook = hook


def _short_hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:24]


def _agent_starter(ctx: AutopilotContext) -> TaskAgentApplication:
    runtime = ctx.runtime
    if runtime is None:
        raise RuntimeError("autopilot_runtime_missing")
    engineering_registration = None
    preview_installation = None
    if runtime.engineering is not None:
        registry = getattr(runtime.engineering, "registry", None)
        engineering_registration = getattr(registry, "registration", None)
        preview_installation = getattr(runtime.engineering, "preview_installation", None)
    elif runtime.agent_runtime is not None:
        engineering_registration = getattr(runtime.agent_runtime, "engineering_registration", None)
        preview_installation = getattr(runtime.agent_runtime, "preview_installation", None)
    return TaskAgentApplication(
        runtime.engine,
        runtime.control_engine,
        runtime.client,
        engineering_registration=engineering_registration,
        preview_installation=preview_installation,
        runtime_role="worker",
    )


def _task_app(ctx: AutopilotContext) -> TaskApplication:
    runtime = ctx.runtime
    if runtime is None:
        raise RuntimeError("autopilot_runtime_missing")
    if runtime.tasks is not None:
        return runtime.tasks
    return TaskApplication(runtime.engine, runtime.control_engine, runtime.client)


def _task_is_current(task: Mapping[str, Any] | None, ctx: AutopilotContext) -> bool:
    if task is None or task["deleted_at"] is not None or task["is_internal"]:
        return False
    if (task["state"] != "active" or task["ordinary_progress_closed"]
            or task["cancel_requested_at"] is not None or task["input_status"] != "valid"):
        return False
    if ctx.expected_control_revision is not None and task["control_revision"] != ctx.expected_control_revision:
        return False
    if (ctx.expected_input_validity_revision is not None
            and task["input_validity_revision"] != ctx.expected_input_validity_revision):
        return False
    return True


def _has_open_wait(connection, task_id: str, work_item_id: str) -> bool:
    stmt = (
        select(agent_operation_waits.c.wait_condition_id)
        .join(agent_runs, agent_runs.c.run_id == agent_operation_waits.c.from_run_id)
        .join(task_wait_conditions)
        .where(
            task_wait_conditions.c.task_id == task_id,
            task_wait_conditions.c.state != "closed",
            agent_runs.c.start_json["context"]["work_item_id"].astext == work_item_id,
            agent_operation_waits.c.continuation_run_id.is_(None),
        )
        .limit(1)
    )
    return connection.scalar(stmt) is not None


def _has_active_handoff(connection, task_id: str) -> bool:
    return connection.scalar(select(workspace_handoffs.c.handoff_id).where(
        workspace_handoffs.c.task_id == task_id,
        workspace_handoffs.c.state != "agent_owned",
    ).limit(1)) is not None


def _start_work_item_run(
    ctx: AutopilotContext,
    starter: TaskAgentApplication,
    work_item_id: str,
    *,
    role: str,
    session_id: str | None = None,
    expected_session_version: int = 0,
    idempotency_key: str,
    human_message: str | None = None,
) -> tuple[str, str]:
    with UnitOfWork(ctx.runtime.control_engine) as uow:
        task = uow.connection.execute(select(tasks).where(
            tasks.c.task_id == ctx.subject_id,
        )).mappings().one_or_none()
        if not _task_is_current(task, ctx):
            return "skipped", "task_not_current"
        if _has_active_handoff(uow.connection, ctx.subject_id):
            return "skipped", "workspace_handoff_active"
        request = StartTaskAgentRequest(
            expected_version=task["version"],
            expected_control_revision=task["control_revision"],
            expected_input_validity_revision=task["input_validity_revision"],
            work_item_id=work_item_id,
            role=role,
            session_id=session_id,
            expected_session_version=expected_session_version,
            human_message=human_message,
        )
    status, result = starter.start(ctx.actor, ctx.subject_id, request, idempotency_key=idempotency_key)
    if status == 202:
        return "succeeded", result.code
    return "skipped", result.code


def _consecutive_auto_continue_rounds(connection, session_id: str) -> int:
    rows = connection.execute(
        select(
            agent_runs.c.state,
            agent_runs.c.start_json,
            agent_runs.c.result_json,
        )
        .where(agent_runs.c.session_id == session_id)
        .order_by(agent_runs.c.created_at.desc(), agent_runs.c.run_id.desc())
        .limit(64)
    ).mappings().all()
    count = 0
    for row in rows:
        if row["state"] != "succeeded" or not isinstance(row["result_json"], dict):
            break
        turn = row["result_json"].get("turn")
        reason = turn.get("reason_code") if isinstance(turn, dict) else None
        if reason in _WAIT_TRANSITION_REASONS:
            continue
        if reason not in _AUTO_CONTINUE_REASONS:
            break
        count += 1
        start = row["start_json"] if isinstance(row["start_json"], dict) else {}
        context = start.get("context") if isinstance(start.get("context"), dict) else {}
        if context.get("human_message"):
            break
    return count


def _session_recoverable_for_resume(connection, session_id: str) -> bool:
    """判断 paused 会话是否由瞬时失败或可续跑中断导致，仅用于人工触发的 /resume。"""
    latest = connection.execute(
        select(agent_runs.c.state, agent_runs.c.result_json)
        .where(agent_runs.c.session_id == session_id)
        .order_by(agent_runs.c.created_at.desc(), agent_runs.c.run_id.desc())
        .limit(1)
    ).mappings().one_or_none()
    if latest is None or latest["state"] not in {"failed", "interrupted", "succeeded"}:
        return False
    result_json = latest["result_json"]
    if not isinstance(result_json, dict):
        return False
    turn = result_json.get("turn")
    if not isinstance(turn, dict):
        return False
    reason = turn.get("reason_code")
    return isinstance(reason, str) and reason in _RECOVERABLE_PAUSED_REASONS


def _ready_dev_targets(
    connection,
    task_id: str,
    *,
    require_depends_on: bool = False,
    allow_paused_recoverable: bool = False,
) -> list[tuple[str, str | None, int]]:
    rows = connection.execute(
        select(work_items)
        .where(work_items.c.task_id == task_id)
        .order_by(work_items.c.work_item_id)
    ).mappings().all()
    targets: list[tuple[str, str | None, int]] = []
    allowed_states = {"ready", "running"} if allow_paused_recoverable else {"ready"}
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
        if _has_open_wait(connection, task_id, item_id):
            continue
        if owner_session_id is None:
            targets.append((item_id, None, 0))
            continue
        session = connection.execute(select(
            agent_sessions.c.state, agent_sessions.c.version, agent_sessions.c.deleted_at,
        ).where(agent_sessions.c.session_id == owner_session_id)).mappings().one_or_none()
        if session is None or session["deleted_at"] is not None:
            continue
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
    check_continue_limit: bool = False,
    allow_paused_recoverable: bool = False,
) -> AutopilotOutcome:
    with UnitOfWork(ctx.runtime.control_engine) as uow:
        task = uow.connection.execute(select(tasks).where(
            tasks.c.task_id == ctx.subject_id,
        )).mappings().one_or_none()
        if not _task_is_current(task, ctx):
            return AutopilotOutcome("skipped", "task_not_current")
        raw_targets = _ready_dev_targets(
            uow.connection,
            ctx.subject_id,
            require_depends_on=require_depends_on,
            allow_paused_recoverable=allow_paused_recoverable,
        )
        targets: list[tuple[str, str | None, int]] = list(raw_targets)
    if not targets:
        return AutopilotOutcome("skipped", "no_ready_work_items")

    queued = 0
    last_skip: str | None = None
    for item_id, session_id, session_version in targets:
        suffix = f"{item_id}:v{session_version}" if session_id is not None else item_id
        key = f"{key_prefix}-{_short_hash(suffix)}"
        outcome, code = _start_work_item_run(
            ctx, starter, item_id, role="developer",
            session_id=session_id, expected_session_version=session_version,
            idempotency_key=key,
        )
        if outcome == "succeeded":
            queued += 1
        else:
            last_skip = code
            if code in _STOP_PROPAGATION_CODES:
                return AutopilotOutcome("skipped", code)
    if queued:
        return AutopilotOutcome("succeeded", "developers_queued")
    return AutopilotOutcome("skipped", last_skip or "no_ready_work_items")


def handle_start_initial(ctx: AutopilotContext) -> AutopilotOutcome:
    starter = _agent_starter(ctx)
    with UnitOfWork(ctx.runtime.control_engine) as uow:
        task = uow.connection.execute(select(tasks).where(
            tasks.c.task_id == ctx.subject_id,
        )).mappings().one_or_none()
        if not _task_is_current(task, ctx):
            return AutopilotOutcome("skipped", "task_not_current")
        is_investigation = uow.connection.scalar(select(incident_investigations.c.incident_id).where(
            incident_investigations.c.task_id == ctx.subject_id,
        ).limit(1)) is not None
        if is_investigation:
            return AutopilotOutcome("skipped", "task_not_autopilot_eligible")
        has_session = uow.connection.scalar(select(agent_sessions.c.session_id).where(
            agent_sessions.c.task_id == ctx.subject_id,
            agent_sessions.c.deleted_at.is_(None),
        ).limit(1)) is not None
        if has_session:
            return AutopilotOutcome("skipped", "initial_agent_already_started")
        rows = uow.connection.execute(select(work_items).where(
            work_items.c.task_id == ctx.subject_id,
        ).order_by(work_items.c.work_item_id)).mappings().all()
        if len(rows) != 1:
            return AutopilotOutcome("skipped", "initial_agent_already_started")
        initial = rows[0]
        req = WorkItemRequirements.model_validate(initial["run_requirements_json"])
        if req.assignment is not None:
            return AutopilotOutcome("skipped", "initial_agent_already_started")
        if initial["state"] != "ready":
            return AutopilotOutcome("skipped", "initial_work_item_not_ready")
        role = "coordinator" if task["collaboration_mode"] == "multi" else "developer"
        work_item_id = initial["work_item_id"]

    outcome, code = _start_work_item_run(
        ctx, starter, work_item_id, role=role,
        idempotency_key=f"auto-init-{_short_hash(ctx.workflow_id)}",
    )
    if outcome == "succeeded":
        return AutopilotOutcome(
            "succeeded",
            "initial_coordinator_queued" if role == "coordinator" else "initial_developer_queued",
        )
    return AutopilotOutcome("skipped", code)


def _handle_coordinator_plan(
    ctx: AutopilotContext, run_id: str, run_row: Mapping[str, Any],
) -> AutopilotOutcome:
    result_json = run_row["result_json"] if isinstance(run_row["result_json"], dict) else {}
    handoff = result_json.get("handoff") if isinstance(result_json.get("handoff"), dict) else {}
    if run_row["state"] != "succeeded" or handoff.get("reason") != "agent_plan_ready" or not handoff.get("plan"):
        return AutopilotOutcome("skipped", "coordinator_plan_not_ready")
    try:
        plan = WorkPlan.model_validate(handoff["plan"])
    except Exception:
        return AutopilotOutcome("skipped", "work_plan_invalid")

    with UnitOfWork(ctx.runtime.control_engine) as uow:
        task = uow.connection.execute(select(tasks).where(
            tasks.c.task_id == ctx.subject_id,
        )).mappings().one_or_none()
        if not _task_is_current(task, ctx):
            return AutopilotOutcome("skipped", "task_not_current")
        rows = uow.connection.execute(select(
            work_items.c.work_item_id, work_items.c.run_requirements_json,
        ).where(work_items.c.task_id == ctx.subject_id)).mappings().all()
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
        saved = _task_app(ctx).set_work_plan(
            ctx.actor, ctx.subject_id, plan_request,
            idempotency_key=f"auto-plan-{_short_hash(run_id)}",
        )
        if saved.status_code != 200:
            return AutopilotOutcome("skipped", saved.body.code)

    return _start_ready_dev_work_items(
        ctx, _agent_starter(ctx), key_prefix=f"auto-dev-{_short_hash(run_id)}",
    )


def _handle_developer_continue(
    ctx: AutopilotContext, run_id: str, run_row: Mapping[str, Any], start_req: RuntimeStartRequest,
) -> AutopilotOutcome:
    if run_row["state"] != "succeeded":
        return AutopilotOutcome("skipped", "agent_run_not_succeeded")
    role = start_req.policy.role
    session_id = start_req.runtime_input.session_id
    work_item_id = start_req.context.work_item_id
    with UnitOfWork(ctx.runtime.control_engine) as uow:
        task = uow.connection.execute(select(tasks).where(
            tasks.c.task_id == ctx.subject_id,
        )).mappings().one_or_none()
        if not _task_is_current(task, ctx):
            return AutopilotOutcome("skipped", "task_not_current")
        session = uow.connection.execute(select(agent_sessions).where(
            agent_sessions.c.session_id == session_id,
            agent_sessions.c.task_id == ctx.subject_id,
        )).mappings().one_or_none()
        if session is None or session["deleted_at"] is not None or session["state"] != "idle":
            return AutopilotOutcome("skipped", "agent_session_not_idle")
        item = uow.connection.execute(select(work_items).where(
            work_items.c.task_id == ctx.subject_id,
            work_items.c.work_item_id == work_item_id,
        )).mappings().one_or_none()
        if (item is None or item["state"] not in {"ready", "running"}
                or item["owner_session_id"] != session_id):
            return AutopilotOutcome("skipped", "agent_work_item_not_continuable")
        if active_work_item_run(uow.connection, ctx.subject_id, work_item_id, session_id) is not None:
            return AutopilotOutcome("skipped", "agent_work_item_has_active_run")
        if _has_open_wait(uow.connection, ctx.subject_id, work_item_id):
            return AutopilotOutcome("skipped", "agent_operation_waiting")
        session_version = session["version"]

    outcome, code = _start_work_item_run(
        ctx, _agent_starter(ctx), work_item_id, role=role,
        session_id=session_id, expected_session_version=session_version,
        idempotency_key=f"auto-cont-{_short_hash(run_id)}",
    )
    if outcome == "succeeded":
        return AutopilotOutcome("succeeded", "developer_continuation_queued")
    return AutopilotOutcome("skipped", code)


def handle_after_agent_run(ctx: AutopilotContext) -> AutopilotOutcome:
    if ctx.dedupe_key.startswith("auto-unlock-"):
        return _start_ready_dev_work_items(
            ctx, _agent_starter(ctx),
            key_prefix=f"auto-unlock-{_short_hash(ctx.dedupe_key)}",
            require_depends_on=True,
        )
    if not ctx.dedupe_key.startswith("auto-after-run-"):
        return AutopilotOutcome("skipped", "autopilot_run_key_unrecognized")

    run_id = ctx.dedupe_key.removeprefix("auto-after-run-")
    with UnitOfWork(ctx.runtime.control_engine) as uow:
        run_row = uow.connection.execute(
            select(
                agent_runs.c.run_id,
                agent_runs.c.session_id,
                agent_runs.c.state,
                agent_runs.c.start_json,
                agent_runs.c.result_json,
                agent_sessions.c.task_id,
            )
            .join(agent_sessions, agent_sessions.c.session_id == agent_runs.c.session_id)
            .where(agent_runs.c.run_id == run_id)
        ).mappings().one_or_none()
    if run_row is None or run_row["task_id"] != ctx.subject_id:
        return AutopilotOutcome("skipped", "agent_run_not_found")
    start_req = RuntimeStartRequest.model_validate(run_row["start_json"])
    result_json = run_row["result_json"] if isinstance(run_row["result_json"], dict) else {}
    turn = result_json.get("turn") if isinstance(result_json.get("turn"), dict) else {}
    reason = turn.get("reason_code")

    if start_req.policy.role == "coordinator" and reason == "agent_plan_ready":
        return _handle_coordinator_plan(ctx, run_id, run_row)
    if start_req.policy.role == "developer" and reason == "agent_candidate_ready":
        unlocked = _start_ready_dev_work_items(
            ctx, _agent_starter(ctx),
            key_prefix=f"auto-cand-{_short_hash(run_id)}",
            require_depends_on=True,
        )
        if unlocked.state == "succeeded":
            return unlocked
        if _candidate_ready_hook is not None:
            return _candidate_ready_hook(ctx, run_id, run_row)
        return unlocked
    if start_req.policy.role in {"developer", "coordinator"} and reason in _AUTO_CONTINUE_REASONS:
        return _handle_developer_continue(ctx, run_id, run_row, start_req)
    return AutopilotOutcome("skipped", "autopilot_run_no_action")


def enqueue_unlocked_dependents_in_uow(uow, client, operation_id: str, registration) -> str | None:
    """When a candidate freezes and unlocks dependent dev work items, enqueue autopilot in the same UoW."""
    require_transaction(uow.connection)
    if client is None or not registration.applicable or type(registration.receipt) is not CandidateFreezeReceipt:
        return None
    intent, _ = read_workspace_operation(uow.connection, operation_id)
    task_id = intent.result.task_id
    task = uow.connection.execute(select(tasks).where(
        tasks.c.task_id == task_id, tasks.c.deleted_at.is_(None),
    )).mappings().one_or_none()
    if (task is None or task["is_internal"] or task["state"] != "active"
            or task["ordinary_progress_closed"] or task["cancel_requested_at"] is not None
            or task["input_status"] != "valid"):
        return None
    if not _ready_dev_targets(uow.connection, task_id, require_depends_on=True):
        return None
    return enqueue_autopilot(
        uow,
        client,
        "task.after_agent_run",
        task_id,
        intent.result.command_id,
        f"auto-unlock-{registration.receipt.snapshot.candidate_id}",
    )


def _has_active_task_progress(connection, task_id: str) -> str | None:
    from modules.workspaces.development_tables import (
        workspace_development_environment_operations as dev_operations,
    )
    from modules.workspaces.operations import pending_workspace_operations

    has_active_run = connection.scalar(
        select(agent_runs.c.run_id)
        .join(agent_sessions, agent_sessions.c.session_id == agent_runs.c.session_id)
        .where(
            agent_sessions.c.task_id == task_id,
            agent_sessions.c.deleted_at.is_(None),
            agent_runs.c.state.in_(("queued", "running")),
        )
        .limit(1)
    ) is not None
    if has_active_run:
        return "task_progress_already_active"
    has_open_wait = connection.scalar(
        select(agent_operation_waits.c.wait_condition_id)
        .join(task_wait_conditions)
        .where(
            task_wait_conditions.c.task_id == task_id,
            task_wait_conditions.c.state != "closed",
            agent_operation_waits.c.continuation_run_id.is_(None),
        )
        .limit(1)
    ) is not None
    if has_open_wait:
        return "task_progress_already_active"
    if pending_workspace_operations(connection, task_id):
        return "task_progress_already_active"
    has_pending_dev_op = connection.scalar(select(dev_operations.c.operation_id).where(
        dev_operations.c.task_id == task_id,
        dev_operations.c.operation_state == "pending",
    ).limit(1)) is not None
    if has_pending_dev_op:
        return "task_progress_already_active"
    return None


def _resume_from_merge_entry(ctx: AutopilotContext, task: Mapping[str, Any], entry) -> AutopilotOutcome | None:
    from modules.integration.autopilot_completion import _complete_after_merge
    from modules.integration.autopilot_handlers import (
        _dispose_or_start_final_check, handle_merge_conflict_for_entry, process_final_check_outcome,
    )
    from modules.integration.autopilot_rework import withdraw_merge_entry
    from modules.integration.product_checks import last_check
    from modules.sync.tables import event_log

    if (entry.control_revision != task["control_revision"]
            or entry.input_validity_revision != task["input_validity_revision"]):
        if entry.state in {"preparing", "applying"}:
            return AutopilotOutcome("skipped", "task_progress_already_active")
        if entry.state in {"queued", "awaiting_evidence", "conflict"}:
            withdraw_merge_entry(ctx, entry, key_suffix=f"stale-resume:{ctx.workflow_id}:{entry.attempt_id}")
        return None
    if entry.state == "merged":
        return _complete_after_merge(ctx, attempt_id=entry.attempt_id, key_tag=ctx.dedupe_key)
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
            return AutopilotOutcome("skipped", "task_progress_already_active")
        return process_final_check_outcome(ctx, entry, final_check)
    return AutopilotOutcome("skipped", "task_progress_already_active")


def _resume_multi_work_items(
    ctx: AutopilotContext,
    task: Mapping[str, Any],
    items_by_key: Mapping[str, tuple[Mapping[str, Any], WorkItemRequirements]],
) -> AutopilotOutcome:
    from modules.collaboration.work_dependencies import current_submissions
    from modules.integration.autopilot_handlers import (
        _REWORKABLE_COMPOSITION_CODES, _handle_multi_candidate_ready, handle_composition_conflict,
    )
    from modules.integration.composition import latest_composition

    started = _start_ready_dev_work_items(
        ctx, _agent_starter(ctx),
        key_prefix=f"auto-resume-dev-{_short_hash(ctx.workflow_id)}",
        require_depends_on=False,
        check_continue_limit=True,
        allow_paused_recoverable=True,
    )
    if started.state == "succeeded" or started.reason_code != "no_ready_work_items":
        return started

    dev_items = [row for key, (row, _) in items_by_key.items() if key != "integration"]
    if "integration" not in items_by_key or not dev_items:
        return AutopilotOutcome("skipped", "task_resume_no_action")
    if not all(row["state"] in {"submitted", "accepted"} for row in dev_items):
        return AutopilotOutcome("skipped", "task_resume_no_action")

    with UnitOfWork(ctx.runtime.control_engine) as uow:
        latest = latest_composition(uow.connection, task)
    if latest is not None and latest.state == "queued":
        return AutopilotOutcome("skipped", "task_progress_already_active")
    if latest is not None and latest.state == "blocked" and latest.code in _REWORKABLE_COMPOSITION_CODES:
        submitted = current_submissions(req for _, req in items_by_key.values())
        needed = items_by_key["integration"][1].assignment.depends_on
        if needed and {src.key: src.candidate_id for src in latest.sources} == {
            key: submitted.get(key) for key in needed
        }:
            return handle_composition_conflict(ctx, latest)
    return _handle_multi_candidate_ready(ctx, ctx.workflow_id, task, items_by_key)


def _resume_single_work_item(
    ctx: AutopilotContext,
    item: Mapping[str, Any],
    req: WorkItemRequirements,
) -> AutopilotOutcome:
    from modules.integration.autopilot_handlers import _enqueue_candidate
    from modules.workspaces.tables import workspace_candidates, workspaces

    if item["state"] == "submitted":
        candidate_id = req.submitted_candidate_id
        if candidate_id is None:
            with UnitOfWork(ctx.runtime.control_engine) as uow:
                candidate_id = uow.connection.scalar(
                    select(workspace_candidates.c.candidate_id)
                    .join(workspaces, workspaces.c.workspace_id == workspace_candidates.c.workspace_id)
                    .where(
                        workspace_candidates.c.task_id == ctx.subject_id,
                        workspace_candidates.c.workspace_revision == workspaces.c.workspace_revision,
                        workspace_candidates.c.write_generation == workspaces.c.write_generation,
                    )
                    .order_by(workspace_candidates.c.created_at.desc(), workspace_candidates.c.candidate_id.desc())
                    .limit(1)
                )
        if not candidate_id:
            return AutopilotOutcome("skipped", "candidate_not_found")
        return _enqueue_candidate(ctx, candidate_id, key_source=f"{ctx.workflow_id}:{candidate_id}")

    if item["state"] not in {"ready", "running"}:
        return AutopilotOutcome("skipped", "task_resume_no_action")

    session_id = item["owner_session_id"]
    if session_id is None:
        if item["state"] != "ready":
            return AutopilotOutcome("skipped", "agent_work_item_not_continuable")
        outcome, code = _start_work_item_run(
            ctx, _agent_starter(ctx), item["work_item_id"], role="developer",
            idempotency_key=f"auto-resume-init-{_short_hash(ctx.workflow_id + ':' + item['work_item_id'])}",
        )
        return AutopilotOutcome("succeeded", "initial_developer_queued") if outcome == "succeeded" else AutopilotOutcome("skipped", code)

    with UnitOfWork(ctx.runtime.control_engine) as uow:
        task = uow.connection.execute(select(tasks).where(tasks.c.task_id == ctx.subject_id)).mappings().one_or_none()
        if not _task_is_current(task, ctx):
            return AutopilotOutcome("skipped", "task_not_current")
        session = uow.connection.execute(select(agent_sessions).where(
            agent_sessions.c.session_id == session_id,
            agent_sessions.c.task_id == ctx.subject_id,
        )).mappings().one_or_none()
        if session is None or session["deleted_at"] is not None:
            return AutopilotOutcome("skipped", "agent_session_not_idle")
        can_resume = (
            session["state"] == "idle"
            or (
                session["state"] == "paused"
                and _session_recoverable_for_resume(uow.connection, session_id)
            )
        )
        if not can_resume:
            return AutopilotOutcome("skipped", "agent_session_not_idle")
        session_version = session["version"]

    outcome, code = _start_work_item_run(
        ctx, _agent_starter(ctx), item["work_item_id"], role="developer",
        session_id=session_id, expected_session_version=session_version,
        idempotency_key=f"auto-resume-cont-{_short_hash(ctx.workflow_id + ':' + item['work_item_id'])}",
    )
    if outcome == "succeeded":
        return AutopilotOutcome("succeeded", "developer_continuation_queued")
    return AutopilotOutcome("skipped", code)


def handle_resume_progress(ctx: AutopilotContext) -> AutopilotOutcome:
    from modules.integration.merge_tables import merge_queue
    from packages.contracts.p2.merge_queue import MergeQueueEntry

    with UnitOfWork(ctx.runtime.control_engine) as uow:
        task = uow.connection.execute(select(tasks).where(
            tasks.c.task_id == ctx.subject_id,
        )).mappings().one_or_none()
        if not _task_is_current(task, ctx):
            return AutopilotOutcome("skipped", "task_not_current")
        is_investigation = uow.connection.scalar(select(incident_investigations.c.incident_id).where(
            incident_investigations.c.task_id == ctx.subject_id,
        ).limit(1)) is not None
        if is_investigation:
            return AutopilotOutcome("skipped", "task_not_autopilot_eligible")
        if _has_active_handoff(uow.connection, ctx.subject_id):
            return AutopilotOutcome("skipped", "workspace_handoff_active")
        busy_reason = _has_active_task_progress(uow.connection, ctx.subject_id)
        if busy_reason is not None:
            return AutopilotOutcome("skipped", busy_reason)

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
        resumed = _resume_from_merge_entry(ctx, task, merge_entry)
        if resumed is not None:
            return resumed

    if not rows:
        return AutopilotOutcome("skipped", "task_resume_no_action")

    parsed = [(row, WorkItemRequirements.model_validate(row["run_requirements_json"])) for row in rows]
    items_by_key = {
        req.assignment.key: (row, req)
        for row, req in parsed
        if req.assignment is not None and req.assignment.transferred_to is None
    }
    if len(parsed) == 1 and parsed[0][1].assignment is None:
        initial_row, initial_req = parsed[0]
        if not has_session and initial_row["state"] == "pending":
            from sqlalchemy import update
            from modules.collaboration.facts import read_declaration
            from modules.collaboration.records import validate_declaration_references

            with UnitOfWork(ctx.runtime.engine) as uow:
                locked_task = uow.connection.execute(select(tasks).where(
                    tasks.c.task_id == ctx.subject_id,
                ).with_for_update()).mappings().one_or_none()
                if not _task_is_current(locked_task, ctx):
                    return AutopilotOutcome("skipped", "task_not_current")
                declaration = read_declaration(uow.connection, locked_task)
                validate_declaration_references(uow.connection, locked_task["project_id"], declaration)
                uow.connection.execute(update(work_items).where(
                    work_items.c.work_item_id == initial_row["work_item_id"],
                    work_items.c.state == "pending",
                ).values(state="ready"))
            return handle_start_initial(ctx)
        if not has_session and initial_row["state"] == "ready":
            return handle_start_initial(ctx)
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
                    outcome, code = _start_work_item_run(
                        ctx,
                        _agent_starter(ctx),
                        initial_row["work_item_id"],
                        role="coordinator",
                        session_id=coord_session_id,
                        expected_session_version=coord_session_version,
                        idempotency_key=(
                            f"auto-resume-coord-"
                            f"{_short_hash(f'{ctx.workflow_id}:{coord_session_id}:v{coord_session_version}')}"
                        ),
                    )
                    if outcome == "succeeded":
                        return AutopilotOutcome("succeeded", "coordinator_continuation_queued")
                    return AutopilotOutcome("skipped", code)
            return AutopilotOutcome("skipped", "task_resume_no_action")
        return _resume_single_work_item(ctx, initial_row, initial_req)

    if items_by_key:
        return _resume_multi_work_items(ctx, task, items_by_key)

    return AutopilotOutcome("skipped", "task_resume_no_action")


def register_agent_autopilot_handlers() -> None:
    register_autopilot_handler("task.start_initial", handle_start_initial)
    register_autopilot_handler("task.resume_progress", handle_resume_progress)
    register_autopilot_handler("task.after_agent_run", handle_after_agent_run)
