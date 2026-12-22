"""Domain autopilot handlers for Stage 1.5: automatic read-only operator investigation on incident open."""

from __future__ import annotations

from decimal import Decimal
import hashlib

from sqlalchemy import select

from database.uow import UnitOfWork
from modules.agent_runtime.autopilot_handlers import _agent_starter
from modules.agent_runtime.model_config_store import resolve_selection_in_uow
from modules.collaboration.errors import TaskBoundaryError
from modules.operations.application import read_incident
from modules.operations.investigation import start_investigation
from modules.operations.investigation_tables import incident_investigations
from modules.projects.tables import projects
from modules.workflow.autopilot import AutopilotContext, AutopilotOutcome, register_autopilot_handler
from packages.contracts.p1.investigation import InvestigationRequest
from packages.contracts.p1.task_requests import TaskBudget


def _short_hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:24]


def handle_incident_auto_investigate(ctx: AutopilotContext) -> AutopilotOutcome:
    """Start one read-only operator Agent run when a new incident has a live release, budget, and default model."""
    runtime = ctx.runtime
    if runtime is None:
        raise RuntimeError("autopilot_runtime_missing")

    with UnitOfWork(runtime.control_engine) as uow:
        item = read_incident(uow.connection, ctx.project_id, ctx.subject_id)
        if item.status not in {"investigating", "observing"}:
            return AutopilotOutcome("skipped", "incident_not_active")
        link = uow.connection.execute(select(incident_investigations).where(
            incident_investigations.c.incident_id == ctx.subject_id,
        )).mappings().one_or_none()
        if link is None or not link["report_json"].get("release_id"):
            return AutopilotOutcome("skipped", "investigation_release_missing")
        if link["task_id"]:
            return AutopilotOutcome("skipped", "investigation_already_started")
        project = uow.connection.execute(select(
            projects.c.incident_investigation_budget_amount,
            projects.c.default_budget_currency,
        ).where(projects.c.project_id == ctx.project_id)).mappings().one_or_none()
        if project is None:
            return AutopilotOutcome("skipped", "project_not_found")
        budget_amount = project["incident_investigation_budget_amount"]
        if Decimal(budget_amount) <= 0:
            return AutopilotOutcome("skipped", "incident_auto_investigation_disabled")
        try:
            resolve_selection_in_uow(uow.connection, ctx.project_id)
        except TaskBoundaryError as error:
            return AutopilotOutcome("skipped", error.code)
        body = InvestigationRequest(
            budget=TaskBudget(amount=budget_amount, currency=project["default_budget_currency"]),
        )

    starter = _agent_starter(ctx)
    start_investigation(
        starter, ctx.actor, ctx.project_id, ctx.subject_id, body,
        key=f"auto-investigate-{_short_hash(ctx.subject_id)}",
    )
    return AutopilotOutcome("succeeded", "incident_investigation_queued")


def register_operations_autopilot_handlers() -> None:
    register_autopilot_handler("incident.auto_investigate", handle_incident_auto_investigate)
