"""故障自动处置对外主入口及回滚、修复事务外执行收尾。"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from sqlalchemy import select

from database.uow import UnitOfWork
from modules.common.errors import TaskBoundaryError
from modules.common.errors import IdentityError
from modules.operations.remediation_context import (
    REMEDIATION_REASON_LABELS,
    SOURCE_UNVERIFIED_CODES,
    append_summary_attempt,
    ensure_remediation_state,
    now_utc,
    stop_and_notify,
    sync_remediation_on_recovery,
    sync_remediation_on_recovery_in_uow,
    update_remediation_state,
)
from modules.operations.remediation_events import (
    enqueue_auto_remediation,
    on_deployment_failed_in_uow,
    on_deployment_succeeded_in_uow,
    on_repair_rework_limit_reached_in_uow,
    on_restart_result_in_uow,
    record_rework_attempt_in_uow,
)
from modules.operations.remediation_policy import plan_remediation_step
from modules.operations.response_tables import incident_remediation_states
from modules.operations.tables import incidents
from modules.workflow.autopilot import AutopilotContext
from modules.common.outcomes import AutopilotOutcome
from packages.contracts.operations.incidents import Incident

__all__ = [
    "REMEDIATION_REASON_LABELS",
    "ensure_remediation_state",
    "enqueue_auto_remediation",
    "sync_remediation_on_recovery_in_uow",
    "sync_remediation_on_recovery",
    "on_restart_result_in_uow",
    "on_deployment_succeeded_in_uow",
    "on_deployment_failed_in_uow",
    "record_rework_attempt_in_uow",
    "on_repair_rework_limit_reached_in_uow",
    "execute_auto_remediation",
]


def _engineering_registration(runtime):
    if getattr(runtime, "engineering", None) is not None:
        registry = getattr(runtime.engineering, "registry", None)
        if registry is not None:
            return getattr(registry, "registration", None)
    if getattr(runtime, "agent_runtime", None) is not None:
        return getattr(runtime.agent_runtime, "engineering_registration", None)
    return None


def _extract_job_info(
    job: AutopilotContext | Mapping[str, Any],
) -> tuple[str, str, str, str | None, str | None, str | None]:
    if isinstance(job, Mapping):
        return (
            str(job["project_id"]),
            str(job["subject_id"]),
            str(job.get("source_command_id") or ""),
            job.get("trigger_kind"),
            job.get("related_object_kind"),
            job.get("related_object_id"),
        )
    return (
        job.project_id,
        job.subject_id,
        job.source_command_id,
        job.trigger_kind,
        job.related_object_kind,
        job.related_object_id,
    )


def _finalize_rollback_execution(
    runtime,
    project_id: str,
    incident_id: str,
    binding_id: str,
    attempt_no: int,
) -> AutopilotOutcome:
    from modules.delivery.rollback import execute_preauthorized_rollback

    rb = execute_preauthorized_rollback(
        runtime,
        project_id,
        binding_id,
        incident_id=incident_id,
        idempotency_key=f"auto-remediate-rollback-{incident_id}-{attempt_no}",
    )
    with UnitOfWork(runtime.engine) as uow:
        db = uow.connection
        now = now_utc(db)
        inc_row = db.execute(
            select(incidents).where(
                incidents.c.project_id == project_id,
                incidents.c.incident_id == incident_id,
            ).with_for_update()
        ).mappings().one()
        incident = Incident.model_validate(inc_row["value_json"])
        state = db.execute(
            select(incident_remediation_states)
            .where(incident_remediation_states.c.incident_id == incident_id)
            .with_for_update()
        ).mappings().one()
        if rb.approved:
            summary = append_summary_attempt(
                state["summary_json"],
                kind="rollback",
                outcome="queued",
                target_id=rb.operation_id or rb.plan_id,
                detail=rb.release_id,
                now=now,
            )
            update_remediation_state(
                db, incident_id, now,
                status="waiting_action",
                rollback_count=int(state["rollback_count"]) + 1,
                last_action_kind="rollback",
                last_response_id=rb.response_id,
                stop_reason=None,
                pending_todo_kind=None,
                pending_target_id=rb.operation_id or rb.plan_id,
                summary_json=summary,
            )
            return AutopilotOutcome("waiting_external", "auto_rollback_queued")

        if rb.code in {"deployment_target_capacity_exceeded", "remote_target_capacity_unavailable"}:
            update_remediation_state(
                db, incident_id, now,
                status="waiting_observation",
                pending_todo_kind="waiting_host_capacity",
                stop_reason=None,
            )
            return AutopilotOutcome("waiting_external", "waiting_host_capacity")

        todo_map = {
            "migration_risk_confirmation_required": "rollback_migration_risk_confirmation_required",
            "config_needed": "deployment_configuration_required",
            "no_safe_rollback_target": "rollback_target_unavailable",
            "manual_approval_required": "rollback_approval_required",
        }
        todo_kind = todo_map.get(rb.outcome, rb.code or "manual_intervention_required")
        summary = append_summary_attempt(
            state["summary_json"],
            kind="rollback",
            outcome=rb.outcome,
            target_id=rb.plan_id or rb.todo_id,
            detail=rb.risk_summary or rb.code,
            now=now,
        )
        return stop_and_notify(
            db, incident, dict(state),
            status="waiting_human",
            stop_reason=rb.code,
            pending_todo_kind=todo_kind,
            pending_target_id=rb.todo_id or rb.plan_id,
            summary=summary,
            extra_detail=rb.risk_summary,
            now=now,
        )


def _invoke_repair_creation(runtime, project_id: str, incident_id: str, plan: Mapping[str, Any]):
    from modules.operations.repair import create_incident_repair

    registration = _engineering_registration(runtime)
    incident: Incident = plan["incident"]
    grantor = plan["grantor"]
    if registration is None or grantor is None:
        return None, "engineering_runtime_unavailable"
    try:
        repair = create_incident_repair(
            runtime.engine,
            registration,
            grantor,
            project_id,
            incident_id,
            idempotency_key=f"auto-remediate-repair-{incident_id}-{plan['attempt_no']}",
            target_services=incident.affected_services,
            origin="automatic",
            budget_override=plan["remaining_budget"],
            rework_limit=plan["remaining_rework"],
            dbos_client=runtime.client,
            auto_start=True,
            claim_and_acknowledge=False,
        )
        return repair, None
    except (TaskBoundaryError, IdentityError) as error:
        return None, error.code


def _finalize_repair_execution(runtime, project_id: str, incident_id: str, plan: Mapping[str, Any]) -> AutopilotOutcome:
    repair, error_code = _invoke_repair_creation(runtime, project_id, incident_id, plan)

    with UnitOfWork(runtime.engine) as uow:
        db = uow.connection
        now = now_utc(db)
        inc_row = db.execute(
            select(incidents).where(
                incidents.c.project_id == project_id,
                incidents.c.incident_id == incident_id,
            ).with_for_update()
        ).mappings().one()
        latest_incident = Incident.model_validate(inc_row["value_json"])
        state = db.execute(
            select(incident_remediation_states)
            .where(incident_remediation_states.c.incident_id == incident_id)
            .with_for_update()
        ).mappings().one()

        if repair is not None:
            summary = append_summary_attempt(
                state["summary_json"],
                kind="repair",
                outcome="queued",
                target_id=repair.task_id,
                detail=repair.maintenance_branch,
                now=now,
            )
            update_remediation_state(
                db, incident_id, now,
                status="waiting_action",
                repair_count=int(state["repair_count"]) + 1,
                last_action_kind="repair",
                last_response_id=repair.response_id,
                stop_reason=None,
                pending_todo_kind=None,
                pending_target_id=repair.task_id,
                summary_json=summary,
            )
            return AutopilotOutcome("waiting_external", "auto_repair_queued")

        assert error_code is not None
        if error_code in {
            "repair_environment_busy",
            "target_observation_missing",
            "target_observation_stale",
            "executor_takeover_observation_pending",
        }:
            todo = (
                "monitoring_disconnected"
                if "observation" in error_code or "takeover" in error_code
                else "environment_busy"
            )
            update_remediation_state(db, incident_id, now, status="waiting_observation", pending_todo_kind=todo)
            return AutopilotOutcome("waiting_external", error_code)

        todo_kind = "source_unverified" if error_code in SOURCE_UNVERIFIED_CODES else "manual_intervention_required"
        summary = append_summary_attempt(
            state["summary_json"],
            kind="repair",
            outcome="blocked",
            detail=error_code,
            now=now,
        )
        return stop_and_notify(
            db, latest_incident, dict(state),
            status="waiting_human",
            stop_reason=error_code,
            pending_todo_kind=todo_kind,
            summary=summary,
            now=now,
        )


def execute_auto_remediation(runtime, job: AutopilotContext | Mapping[str, Any]) -> AutopilotOutcome:
    """执行故障自动处置编排：短事务决策并按需在事务外执行回滚预检或修复任务创建。"""
    project_id, incident_id, _, trigger_kind, _, related_object_id = _extract_job_info(job)
    outcome, action_plan = plan_remediation_step(
        runtime,
        project_id,
        incident_id,
        trigger_kind=trigger_kind,
        related_object_id=related_object_id,
    )
    if outcome is not None:
        return outcome
    assert action_plan is not None
    if action_plan["action"] == "rollback":
        return _finalize_rollback_execution(
            runtime, project_id, incident_id, action_plan["binding_id"], action_plan["attempt_no"],
        )
    return _finalize_repair_execution(runtime, project_id, incident_id, action_plan)
