"""新故障只触发一轮自动调查，使用项目指定的调查预算和默认模型。"""

from decimal import Decimal
from hashlib import sha256

from sqlalchemy import select

from database.uow import UnitOfWork
from modules.collaboration.agent_start import agent_starter
from modules.collaboration.errors import TaskBoundaryError
from modules.operations.autopilot import admit_incident
from modules.operations.investigation import queue_investigation
from modules.projects.tables import projects
from modules.workflow.autopilot import AutopilotContext, AutopilotOutcome, register_autopilot_handler
from packages.contracts.operations.investigation import InvestigationRequest
from packages.contracts.tasks.requests import TaskBudget


def handle_incident_auto_investigate(ctx: AutopilotContext) -> AutopilotOutcome:
    starter = agent_starter(ctx)
    key = "auto-investigate-" + sha256(ctx.subject_id.encode("utf-8")).hexdigest()
    try:
        with UnitOfWork(starter.engine) as uow:
            project = uow.connection.execute(select(
                projects.c.incident_investigation_budget_amount,
                projects.c.default_budget_currency, projects.c.delivery_policy,
            ).where(projects.c.project_id == ctx.project_id)).one_or_none()
            if project is None:
                return AutopilotOutcome("failed", "project_not_found")
            amount = project.incident_investigation_budget_amount
            actions = project.delivery_policy.get("incident_actions", ["investigate"])
            if "investigate" not in actions or Decimal(amount) <= 0:
                return AutopilotOutcome("waiting_user", "incident_auto_investigation_disabled")
            body = InvestigationRequest(budget=TaskBudget(amount=amount, currency=project.default_budget_currency))
            result = queue_investigation(
                uow, starter, ctx.actor, ctx.project_id, ctx.subject_id, body, key, automatic=True,
            )
    except TaskBoundaryError as error:
        if error.code == "incident_not_active":
            return AutopilotOutcome("completed", error.code)
        return AutopilotOutcome("waiting_user", error.code)
    if result is None:
        return AutopilotOutcome("completed", "investigation_already_started")
    return AutopilotOutcome("waiting_external", "incident_investigation_queued")


def register_operations_autopilot_handlers() -> None:
    register_autopilot_handler("incident.auto_investigate", handle_incident_auto_investigate, admit_incident)
