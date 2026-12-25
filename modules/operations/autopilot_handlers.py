"""运维自治处理器：新故障建单时自动触发只读调查任务（兼容无探针故障与多探针环境）。"""

from __future__ import annotations

from decimal import Decimal
import hashlib

from sqlalchemy import select

from database.uow import UnitOfWork
from modules.agent_runtime.autopilot_handlers import _agent_starter
from modules.agent_runtime.model_config_store import resolve_selection_in_uow
from modules.collaboration.errors import TaskBoundaryError
from modules.operations.application import read_incident
from modules.operations.autopilot import admit_incident
from modules.operations.investigation import start_investigation
from modules.operations.investigation_tables import incident_investigations
from modules.projects.tables import projects
from modules.workflow.autopilot import AutopilotContext, AutopilotOutcome, register_autopilot_handler
from packages.contracts.p1.investigation import InvestigationRequest
from packages.contracts.p1.task_requests import TaskBudget


def _short_hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:24]


def handle_incident_auto_investigate(ctx: AutopilotContext) -> AutopilotOutcome:
    """当新故障存在线上版本、项目启用了调查预算且已配置默认模型时，自动启动一轮只读调查。"""
    runtime = ctx.runtime
    if runtime is None:
        raise RuntimeError("autopilot_runtime_missing")

    with UnitOfWork(runtime.control_engine) as uow:
        item = read_incident(uow.connection, ctx.project_id, ctx.subject_id)
        if item.status not in {"investigating", "observing"}:
            return AutopilotOutcome("completed", "incident_not_active")
        link = uow.connection.execute(
            select(incident_investigations).where(
                incident_investigations.c.incident_id == ctx.subject_id,
            )
        ).mappings().one_or_none()
        if link is None or not (link["report_json"] or {}).get("release_id"):
            return AutopilotOutcome("waiting_user", "investigation_release_missing")
        if link["task_id"]:
            return AutopilotOutcome("completed", "investigation_already_started")
        project = uow.connection.execute(
            select(
                projects.c.incident_investigation_budget_amount,
                projects.c.default_budget_currency,
                projects.c.delivery_policy,
            ).where(projects.c.project_id == ctx.project_id)
        ).mappings().one_or_none()
        if project is None:
            return AutopilotOutcome("failed", "project_not_found")
        budget_amount = project["incident_investigation_budget_amount"]
        if "investigate" not in project["delivery_policy"].get("incident_actions", ["investigate"]) or Decimal(budget_amount) <= 0:
            return AutopilotOutcome("waiting_user", "incident_auto_investigation_disabled")
        try:
            resolve_selection_in_uow(uow.connection, ctx.project_id)
        except TaskBoundaryError as error:
            return AutopilotOutcome("waiting_user", error.code)
        body = InvestigationRequest(
            budget=TaskBudget(amount=budget_amount, currency=project["default_budget_currency"]),
        )

    starter = _agent_starter(ctx)
    start_investigation(
        starter,
        ctx.actor,
        ctx.project_id,
        ctx.subject_id,
        body,
        key=f"auto-investigate-{_short_hash(ctx.subject_id)}",
    )
    return AutopilotOutcome("waiting_external", "incident_investigation_queued")


def register_operations_autopilot_handlers() -> None:
    register_autopilot_handler("incident.auto_investigate", handle_incident_auto_investigate, admit_incident)
