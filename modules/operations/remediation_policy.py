"""故障自动处置降级链决策与单步动作规划。"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import select

from database.uow import UnitOfWork
from modules.agent_runtime.billing_totals import amount
from modules.common.errors import TaskBoundaryError
from modules.delivery.deployment_store import lock_binding
from modules.delivery.emergency_store import maintenance_pending
from modules.delivery.environment_state import confirmed_plan_record, resolve_environment_runtime
from modules.delivery.preauthorization import current_authorization
from modules.delivery.target_facts import target_reconciliation_pending
from modules.identity.actors import actor_for_command
from modules.common.errors import IdentityError
from modules.identity.locking import lock_current_subject, lock_project_policy
from modules.maintenance.conflicts import environment_operation_conflict
from modules.maintenance.tables import environment_restores
from modules.operations.remediation_context import (
    active_investigation_exists,
    active_repair_task_id,
    active_rollback_state,
    append_summary_attempt,
    compute_incident_costs,
    ensure_remediation_state,
    latest_recommendation,
    now_utc,
    resolve_valid_preauth,
    selectable_restart_services,
    stop_and_notify,
    sync_remediation_on_recovery,
    update_remediation_state,
)
from modules.operations.tables import incidents
from modules.projects.tables import projects
from modules.common.outcomes import AutopilotOutcome
from packages.contracts.operations.incidents import Incident
from packages.contracts.tasks.requests import TaskBudget


def choose_action(
    recommendation: str | None,
    allowed: set[str],
    state: Mapping[str, Any],
    incident: Incident,
) -> tuple[str | None, str]:
    """按诊断建议、策略预授权交集和每起事故最多 1 次配额选定本轮动作，或给出停止原因码。"""
    if incident.source == "drift" or recommendation in {"inspect_entry", "inspect", None}:
        return None, "manual_inspection_required"

    counts = {
        "restart": int(state["restart_count"]),
        "rollback": int(state["rollback_count"]),
        "repair": int(state["repair_count"]),
    }
    if recommendation == "request_restart":
        order = ("restart", "rollback", "repair")
    elif recommendation == "request_rollback":
        order = ("rollback", "repair") if counts["rollback"] >= 1 else ("rollback",)
    elif recommendation == "request_repair":
        order = ("repair",)
    else:
        return None, "manual_inspection_required"

    for action in order:
        if action in allowed and counts[action] < 1:
            return action, ""

    if any(counts[action] >= 1 for action in order if action in allowed) or (
        counts["restart"] + counts["rollback"] + counts["repair"] > 0
    ):
        return None, "remediation_limit_reached"
    return None, "remediation_not_authorized"


def _record_forbidden_restart_skip(
    connection,
    incident_id: str,
    state: dict[str, Any],
    now: datetime,
) -> dict[str, Any]:
    """记录禁止自动重启数据库或初始化服务的跳过说明（避免重复追加），并立即落库。"""
    current_summary = dict(state.get("summary_json") or {})
    attempts = current_summary.get("attempted_actions") or []
    already_recorded = any(
        isinstance(item, Mapping)
        and item.get("kind") == "restart"
        and item.get("outcome") == "skipped_forbidden_service"
        for item in attempts
    )
    if already_recorded:
        summary = current_summary
    else:
        summary = append_summary_attempt(
            current_summary,
            kind="restart",
            outcome="skipped_forbidden_service",
            detail="数据库或初始化服务禁止自动重启",
            now=now,
        )
    state["summary_json"] = summary
    update_remediation_state(connection, incident_id, now, summary_json=summary)
    return summary


def _lock_remediation_context(uow: UnitOfWork, project_id: str, incident_id: str):
    """按全局锁序锁定预授权人、项目策略、环境绑定、事故与处置状态账本。"""
    db = uow.connection
    inc_row = db.execute(
        select(incidents.c.binding_id, incidents.c.status, incidents.c.value_json).where(
            incidents.c.project_id == project_id,
            incidents.c.incident_id == incident_id,
        )
    ).mappings().one_or_none()
    if inc_row is None:
        return AutopilotOutcome("failed", "incident_not_found"), None

    preauth_grant = current_authorization(db, project_id, inc_row["binding_id"])
    if preauth_grant.scope is not None and preauth_grant.command_id is not None:
        try:
            lock_current_subject(uow, actor_for_command(uow, preauth_grant.command_id))
            lock_project_policy(uow, project_id)
        except IdentityError:
            pass
    binding_row, binding = lock_binding(db, project_id, inc_row["binding_id"])
    locked_inc = db.execute(
        select(incidents).where(
            incidents.c.project_id == project_id,
            incidents.c.incident_id == incident_id,
        ).with_for_update()
    ).mappings().one_or_none()
    if locked_inc is None:
        return AutopilotOutcome("failed", "incident_not_found"), None
    incident = Incident.model_validate(locked_inc["value_json"])
    project = db.execute(
        select(projects).where(projects.c.project_id == project_id)
    ).mappings().one_or_none()
    if project is None:
        return AutopilotOutcome("failed", "project_not_found"), None

    now = now_utc(db)
    state = ensure_remediation_state(db, incident, project, now)
    if incident.status in {"resolved", "closed"}:
        sync_remediation_on_recovery(db, incident_id, now)
        return AutopilotOutcome("completed", "incident_recovered"), None

    return None, (binding_row, binding, incident, project, now, state)


def _check_environment_blockers(
    db,
    project_id: str,
    incident_id: str,
    binding_row: Mapping[str, Any],
    binding,
    now: datetime,
):
    """检查应急模式、结果不明的数据恢复及监测通道状态。"""
    if db.scalar(select(maintenance_pending(binding.installation_id))):
        update_remediation_state(
            db, incident_id, now,
            status="waiting_human",
            stop_reason="emergency_maintenance_active",
            pending_todo_kind="manual_intervention_required",
        )
        return AutopilotOutcome("waiting_user", "manual_intervention_required"), None

    unknown_restore = db.scalar(
        select(environment_restores.c.restore_id).where(
            environment_restores.c.binding_id == binding.binding_id,
            environment_restores.c.status == "unknown",
        ).limit(1)
    )
    if unknown_restore is not None:
        update_remediation_state(
            db, incident_id, now,
            status="waiting_human",
            stop_reason="restore_result_unknown",
            pending_todo_kind="manual_intervention_required",
            pending_target_id=unknown_restore,
        )
        return AutopilotOutcome("waiting_user", "manual_intervention_required"), None

    runtime_state = resolve_environment_runtime(db, project_id, binding_row, now)
    if (
        runtime_state.observation_status in {"missing", "stale", "executor_takeover_pending"}
        or target_reconciliation_pending(db, binding.installation_id)
    ):
        update_remediation_state(
            db, incident_id, now,
            status="waiting_observation",
            pending_todo_kind="monitoring_disconnected",
        )
        return AutopilotOutcome("waiting_external", "monitoring_disconnected"), None
    return None, runtime_state


def _check_inflight_actions(
    db,
    project_id: str,
    incident_id: str,
    binding_row: Mapping[str, Any],
    binding,
    state: Mapping[str, Any],
    now: datetime,
    *,
    trigger_kind: str | None,
    related_object_id: str | None,
) -> AutopilotOutcome | None:
    """检查互斥操作冲突及仍在进行的调查、回滚或修复任务。"""
    conflict = environment_operation_conflict(
        db, binding.binding_id, active_deployment_operation_id=binding_row["active_operation_id"], now=now,
    )
    if conflict is not None:
        update_remediation_state(db, incident_id, now, status="waiting_action", pending_target_id=conflict[1])
        return AutopilotOutcome("waiting_external", "remediation_action_in_progress")

    if active_investigation_exists(db, project_id, incident_id):
        update_remediation_state(db, incident_id, now, status="waiting_action")
        return AutopilotOutcome("waiting_external", "investigation_in_progress")

    rb_state, rb_target = active_rollback_state(db, project_id, binding_row, incident_id, now)
    if rb_state == "running":
        update_remediation_state(db, incident_id, now, status="waiting_action", pending_target_id=rb_target)
        return AutopilotOutcome("waiting_external", "rollback_in_progress")
    if rb_state == "pending_approval":
        update_remediation_state(
            db, incident_id, now,
            status="waiting_human",
            pending_todo_kind="rollback_approval_required",
            pending_target_id=rb_target,
        )
        return AutopilotOutcome("waiting_user", "rollback_approval_required")

    active_repair_task = active_repair_task_id(
        db,
        project_id,
        incident_id,
        state,
        trigger_kind=trigger_kind,
        related_object_id=related_object_id,
    )
    if active_repair_task is not None:
        update_remediation_state(db, incident_id, now, status="waiting_action", pending_target_id=active_repair_task)
        return AutopilotOutcome("waiting_external", "repair_task_in_progress")
    return None


def _check_cost_and_budget(
    db,
    project_id: str,
    incident: Incident,
    project: Mapping[str, Any],
    state: dict[str, Any],
    now: datetime,
) -> tuple[AutopilotOutcome | None, str, Decimal, Decimal]:
    repair_currency = state["repair_budget_currency"] or project["default_budget_currency"] or "USD"
    repair_limit = Decimal(state["repair_budget_amount"] or "0")
    unknown_count, repair_spent = compute_incident_costs(db, project_id, incident.incident_id, repair_currency)
    spent_str = amount(repair_spent)
    update_remediation_state(db, incident.incident_id, now, repair_budget_spent=spent_str)
    state["repair_budget_spent"] = spent_str

    if unknown_count > 0:
        outcome = stop_and_notify(
            db, incident, state,
            status="stopped",
            stop_reason="remediation_cost_unknown",
            pending_todo_kind="cost_reconciliation_required",
            now=now,
        )
        return outcome, repair_currency, repair_limit, repair_spent
    if repair_spent > 0 and repair_spent >= repair_limit:
        outcome = stop_and_notify(
            db, incident, state,
            status="stopped",
            stop_reason="remediation_budget_exhausted",
            pending_todo_kind="budget_exhausted",
            now=now,
        )
        return outcome, repair_currency, repair_limit, repair_spent
    return None, repair_currency, repair_limit, repair_spent


def _attempt_preauthorized_restart(
    uow: UnitOfWork,
    project_id: str,
    binding,
    binding_row: Mapping[str, Any],
    incident: Incident,
    runtime_state,
    state: Mapping[str, Any],
    now: datetime,
) -> tuple[bool, AutopilotOutcome | None]:
    """在当前短事务内尝试预授权重启；返回 (是否因禁用服务需降级, 已决定的结果)。"""
    db = uow.connection
    confirmed_obj = confirmed_plan_record(db, binding_row)
    confirmed_plan = confirmed_obj.value if confirmed_obj is not None else None
    restart_services = selectable_restart_services(db, project_id, incident, runtime_state, confirmed_plan)
    if not restart_services:
        return True, None

    from modules.maintenance.restarts import create_preauthorized_restart_in_uow

    try:
        restart_op, response_id = create_preauthorized_restart_in_uow(
            uow,
            project_id,
            binding.binding_id,
            incident_id=incident.incident_id,
            services=restart_services,
            idempotency_key=f"auto-remediate-restart-{incident.incident_id}-{int(state['restart_count']) + 1}",
        )
    except (TaskBoundaryError, IdentityError) as error:
        if error.code == "database_or_init_service_restart_forbidden":
            return True, None
        if error.code in {"restart_environment_busy", "target_observation_missing", "target_observation_stale"}:
            todo = "monitoring_disconnected" if "observation" in error.code else "environment_busy"
            update_remediation_state(db, incident.incident_id, now, status="waiting_observation", pending_todo_kind=todo)
            return False, AutopilotOutcome("waiting_external", error.code)
        summary = append_summary_attempt(
            state["summary_json"], kind="restart", outcome="rejected", detail=error.code, now=now,
        )
        return False, stop_and_notify(
            db, incident, state,
            status="waiting_human",
            stop_reason=error.code,
            pending_todo_kind="manual_intervention_required",
            summary=summary,
            now=now,
        )

    summary = append_summary_attempt(
        state["summary_json"],
        kind="restart",
        outcome="queued",
        target_id=restart_op.operation_id,
        detail="、".join(restart_services),
        now=now,
    )
    update_remediation_state(
        db, incident.incident_id, now,
        status="waiting_action",
        restart_count=int(state["restart_count"]) + 1,
        last_action_kind="restart",
        last_response_id=response_id,
        stop_reason=None,
        pending_todo_kind=None,
        pending_target_id=restart_op.operation_id,
        summary_json=summary,
    )
    return False, AutopilotOutcome("waiting_external", "auto_restart_queued")


def _fallback_after_forbidden_restart(
    db,
    recommendation: str | None,
    allowed: set[str],
    incident: Incident,
    state: dict[str, Any],
    now: datetime,
) -> tuple[str | None, AutopilotOutcome | None]:
    """数据库或初始化服务禁止自动重启时记录跳过，并沿降级链尝试回滚或修复。"""
    summary = _record_forbidden_restart_skip(db, incident.incident_id, state, now)
    chosen, stop_reason = choose_action(recommendation, allowed - {"restart"}, state, incident)
    if chosen is not None:
        return chosen, None
    if stop_reason == "remediation_limit_reached":
        return None, stop_and_notify(
            db, incident, state,
            status="stopped",
            stop_reason="remediation_limit_reached",
            pending_todo_kind="manual_intervention_required",
            summary=summary,
            now=now,
        )
    effective_reason = (
        "database_or_init_service_restart_forbidden"
        if stop_reason == "remediation_not_authorized"
        else stop_reason
    )
    return None, stop_and_notify(
        db, incident, state,
        status="waiting_human",
        stop_reason=effective_reason,
        pending_todo_kind="manual_intervention_required",
        summary=summary,
        now=now,
    )


def _build_followup_action_plan(
    db,
    chosen: str,
    *,
    binding_id: str,
    incident: Incident,
    grantor,
    state: Mapping[str, Any],
    repair_currency: str,
    repair_limit: Decimal,
    repair_spent: Decimal,
    now: datetime,
):
    if chosen == "repair":
        remaining_budget_dec = max(Decimal(0), repair_limit - repair_spent)
        if remaining_budget_dec <= 0:
            return stop_and_notify(
                db, incident, state,
                status="stopped",
                stop_reason="remediation_budget_exhausted",
                pending_todo_kind="budget_exhausted",
                now=now,
            ), None
        remaining_rework = max(0, int(state["rework_attempts_limit"]) - int(state["rework_attempts_used"]))
        return None, {
            "action": "repair",
            "incident": incident,
            "binding_id": binding_id,
            "grantor": grantor,
            "attempt_no": int(state["repair_count"]) + 1,
            "remaining_budget": TaskBudget(amount=amount(remaining_budget_dec), currency=repair_currency),
            "remaining_rework": remaining_rework,
        }
    return None, {
        "action": "rollback",
        "incident": incident,
        "binding_id": binding_id,
        "attempt_no": int(state["rollback_count"]) + 1,
    }


def plan_remediation_step(
    runtime,
    project_id: str,
    incident_id: str,
    *,
    trigger_kind: str | None = None,
    related_object_id: str | None = None,
):
    """短事务内完成锁定、条件核对与动作选型，绝不在锁内做重 I/O。"""
    with UnitOfWork(runtime.engine) as uow:
        db = uow.connection
        early, ctx = _lock_remediation_context(uow, project_id, incident_id)
        if early is not None:
            return early, None
        assert ctx is not None
        binding_row, binding, incident, project, now, state = ctx

        env_outcome, runtime_state = _check_environment_blockers(
            db, project_id, incident_id, binding_row, binding, now,
        )
        if env_outcome is not None:
            return env_outcome, None

        inflight_outcome = _check_inflight_actions(
            db, project_id, incident_id, binding_row, binding, state, now,
            trigger_kind=trigger_kind,
            related_object_id=related_object_id,
        )
        if inflight_outcome is not None:
            return inflight_outcome, None

        cost_outcome, repair_currency, repair_limit, repair_spent = _check_cost_and_budget(
            db, project_id, incident, project, state, now,
        )
        if cost_outcome is not None:
            return cost_outcome, None

        policy_actions = set((project["delivery_policy"] or {}).get("incident_actions") or ())
        _, grantor, preauth_actions = resolve_valid_preauth(uow, project_id, binding.binding_id, now)
        allowed = policy_actions & preauth_actions & {"restart", "rollback", "repair"}
        recommendation = latest_recommendation(db, project_id, incident_id)

        if int(state["repair_count"]) >= 1 and (
            int(state["rework_attempts_used"]) >= int(state["rework_attempts_limit"])
            or trigger_kind in {"repair_rework_limit", "repair_blocked"}
        ):
            return stop_and_notify(
                db, incident, state,
                status="stopped",
                stop_reason="remediation_limit_reached",
                pending_todo_kind="manual_intervention_required",
                now=now,
            ), None

        chosen, stop_reason = choose_action(recommendation, allowed, state, incident)
        if chosen == "restart":
            restart_forbidden, restart_outcome = _attempt_preauthorized_restart(
                uow, project_id, binding, binding_row, incident, runtime_state, state, now,
            )
            if restart_outcome is not None:
                return restart_outcome, None
            if restart_forbidden:
                chosen, fallback_outcome = _fallback_after_forbidden_restart(
                    db, recommendation, allowed, incident, state, now,
                )
                if fallback_outcome is not None:
                    return fallback_outcome, None

        if chosen is None:
            target_status = "stopped" if stop_reason == "remediation_limit_reached" else "waiting_human"
            todo_kind = (
                "manual_inspection_required"
                if stop_reason == "manual_inspection_required"
                else "manual_intervention_required"
            )
            return stop_and_notify(
                db, incident, state,
                status=target_status,
                stop_reason=stop_reason,
                pending_todo_kind=todo_kind,
                now=now,
            ), None

        return _build_followup_action_plan(
            db,
            chosen,
            binding_id=binding.binding_id,
            incident=incident,
            grantor=grantor,
            state=state,
            repair_currency=repair_currency,
            repair_limit=repair_limit,
            repair_spent=repair_spent,
            now=now,
        )
