"""新故障的自动调查与自动处置编排入口，按项目策略和预算推进或降级。"""

from decimal import Decimal
from hashlib import sha256

from sqlalchemy import func, select, update

from database.uow import UnitOfWork
from modules.collaboration.agent_start import agent_starter
from modules.collaboration.errors import TaskBoundaryError
from modules.delivery.deployment_tables import environment_bindings
from modules.identity.locking import lock_current_subject, lock_project_policy
from modules.operations.autopilot import admit_incident, admit_incident_remediation
from modules.operations.investigation import queue_investigation
from modules.operations.remediation import (
    enqueue_auto_remediation,
    ensure_remediation_state,
    execute_auto_remediation,
    sync_remediation_on_recovery,
)
from modules.operations.response_tables import incident_remediation_states
from modules.operations.tables import incidents
from modules.projects.tables import projects
from modules.workflow.autopilot import AutopilotContext, AutopilotOutcome, register_autopilot_handler
from packages.contracts.operations.incidents import Incident
from packages.contracts.operations.investigation import InvestigationRequest
from packages.contracts.tasks.requests import TaskBudget

_MODEL_UNAVAILABLE_CODES = frozenset({
    "agent_model_configuration_not_configured",
    "agent_model_configuration_disabled",
    "agent_model_configuration_not_found",
    "agent_model_configuration_unsupported",
    "agent_model_secret_unavailable",
    "model_pricing_unavailable",
    "model_budget_exhausted",
    "agent_budget_currency_unsupported",
})


def _fallback_to_remediation(
    ctx: AutopilotContext,
    *,
    trigger_key: str,
    trigger_kind: str,
    reason_code: str,
) -> AutopilotOutcome:
    with UnitOfWork(ctx.runtime.engine) as uow:
        db = uow.connection
        now = db.scalar(select(func.clock_timestamp()))
        row = db.execute(
            select(incident_remediation_states)
            .where(incident_remediation_states.c.incident_id == ctx.subject_id)
            .with_for_update()
        ).mappings().one_or_none()
        if row is not None:
            summary = dict(row["summary_json"] or {})
            summary["investigation_skipped_reason"] = reason_code
            db.execute(
                update(incident_remediation_states)
                .where(incident_remediation_states.c.incident_id == ctx.subject_id)
                .values(summary_json=summary, updated_at=now)
            )
        wf_id = enqueue_auto_remediation(
            db,
            client=ctx.runtime.client,
            project_id=ctx.project_id,
            incident_id=ctx.subject_id,
            trigger_key=trigger_key,
            command_id=ctx.source_command_id,
            now=now,
            trigger_kind=trigger_kind,
        )
    if wf_id is not None:
        return AutopilotOutcome("ready", "incident_remediation_queued")
    return AutopilotOutcome("waiting_user", reason_code)


def handle_incident_auto_investigate(ctx: AutopilotContext) -> AutopilotOutcome:
    starter = agent_starter(ctx)
    key = "auto-investigate-" + sha256(ctx.subject_id.encode("utf-8")).hexdigest()
    try:
        with UnitOfWork(starter.engine) as uow:
            db = uow.connection
            # 严格遵守全局锁序：用户/策略 -> environment_bindings -> incidents -> incident_remediation_states。
            lock_current_subject(uow, ctx.actor)
            lock_project_policy(uow, ctx.project_id)
            project = db.execute(select(
                projects.c.incident_investigation_budget_amount,
                projects.c.default_budget_amount,
                projects.c.default_budget_currency,
                projects.c.max_auto_rework_attempts,
                projects.c.delivery_policy,
            ).where(projects.c.project_id == ctx.project_id)).mappings().one_or_none()
            if project is None:
                return AutopilotOutcome("failed", "project_not_found")
            binding_id = db.scalar(select(incidents.c.binding_id).where(
                incidents.c.project_id == ctx.project_id,
                incidents.c.incident_id == ctx.subject_id,
            ))
            if binding_id is None:
                return AutopilotOutcome("failed", "incident_not_found")
            # 按 environment_bindings -> incidents -> incident_remediation_states 顺序加锁，避免与观测和故障评估死锁。
            db.execute(
                select(environment_bindings.c.binding_id)
                .where(
                    environment_bindings.c.project_id == ctx.project_id,
                    environment_bindings.c.binding_id == binding_id,
                )
                .with_for_update(key_share=True)
            ).one_or_none()
            inc_val = db.scalar(
                select(incidents.c.value_json)
                .where(
                    incidents.c.project_id == ctx.project_id,
                    incidents.c.incident_id == ctx.subject_id,
                )
                .with_for_update()
            )
            if inc_val is None:
                return AutopilotOutcome("failed", "incident_not_found")
            incident = Incident.model_validate(inc_val)
            now = db.scalar(select(func.clock_timestamp()))
            state = ensure_remediation_state(db, incident, project, now)
            if incident.status in {"resolved", "closed"}:
                sync_remediation_on_recovery(db, ctx.subject_id, now)
                return AutopilotOutcome("completed", "incident_not_active")

            amount = project["incident_investigation_budget_amount"]
            actions = list((project["delivery_policy"] or {}).get("incident_actions", ["investigate"]))
            has_other_actions = bool({"restart", "rollback", "repair"} & set(actions))
            if "investigate" not in actions or Decimal(amount) <= 0:
                if has_other_actions and ctx.runtime.client is not None:
                    wf_id = enqueue_auto_remediation(
                        db,
                        client=ctx.runtime.client,
                        project_id=ctx.project_id,
                        incident_id=ctx.subject_id,
                        trigger_key="no_investigation",
                        command_id=ctx.source_command_id,
                        now=now,
                        trigger_kind="investigation_disabled",
                    )
                    if wf_id is not None:
                        return AutopilotOutcome("ready", "incident_remediation_queued")
                return AutopilotOutcome("waiting_user", "incident_auto_investigation_disabled")
            if int(state["investigate_count"]) >= 1:
                return AutopilotOutcome("completed", "investigation_already_started")

            body = InvestigationRequest(
                budget=TaskBudget(amount=amount, currency=project["default_budget_currency"]),
            )
            result = queue_investigation(
                uow, starter, ctx.actor, ctx.project_id, ctx.subject_id, body, key, automatic=True,
            )
            if result is not None:
                db.execute(
                    update(incident_remediation_states)
                    .where(incident_remediation_states.c.incident_id == ctx.subject_id)
                    .values(
                        status="waiting_action",
                        investigate_count=int(state["investigate_count"]) + 1,
                        last_action_kind="investigation",
                        last_response_id=result.response_id,
                        updated_at=now,
                    )
                )
    except TaskBoundaryError as error:
        if error.code == "incident_not_active":
            return AutopilotOutcome("completed", error.code)
        if error.code in _MODEL_UNAVAILABLE_CODES:
            return _fallback_to_remediation(
                ctx,
                trigger_key=f"inv-unavailable-{error.code}",
                trigger_kind="investigation_unavailable",
                reason_code=error.code,
            )
        return AutopilotOutcome("waiting_user", error.code)
    if result is None:
        return AutopilotOutcome("completed", "investigation_already_started")
    return AutopilotOutcome("waiting_external", "incident_investigation_queued")


def handle_incident_auto_remediate(ctx: AutopilotContext) -> AutopilotOutcome:
    return execute_auto_remediation(ctx.runtime, ctx)


def register_operations_autopilot_handlers() -> None:
    register_autopilot_handler("incident.auto_investigate", handle_incident_auto_investigate, admit_incident)
    register_autopilot_handler("incident.auto_remediate", handle_incident_auto_remediate, admit_incident_remediation)
