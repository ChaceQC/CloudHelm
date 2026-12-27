"""运维域钩子注册：统一提供故障查询、监测探针、应急预算、回合并和自动处置回调。"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from sqlalchemy import func, or_, select

from modules.agent_runtime.tables import agent_model_requests
from modules.operations.application import ensure_claimed_and_acknowledged_in_uow, read_incident
from modules.operations.backmerge import BackmergeSource, create_backmerge
from modules.operations.budget_tables import emergency_budgets
from modules.operations.drift import record_drift
from modules.operations.incidents import evaluate
from modules.operations.investigation import authorize_investigation
from modules.operations.investigation_gateway import read_investigation_tool
from modules.operations.investigation_tables import incident_investigations
from modules.operations.monitoring_activation import (
    activate_post_deployment_monitoring,
    latest_monitoring_observation,
)
from modules.operations.priority import prioritize
from modules.operations.remediation import (
    enqueue_auto_remediation,
    on_deployment_failed_in_uow,
    on_deployment_succeeded_in_uow,
    on_restart_result_in_uow,
)
from modules.operations.repair_tables import incident_repairs
from modules.operations.response_tables import incident_responses
from modules.operations.responses import record_incident_response
from modules.operations.sampling import probe_entries
from modules.operations.tables import incidents, notification_outbox
from modules.projects.tables import project_deliveries
from modules.releases.tables import releases
from modules.workflow.hooks import register_hook


def _create_backmerge_hook(uow, actor, authorization, task, entry, backmerge):
    source = BackmergeSource(**backmerge) if isinstance(backmerge, Mapping) else backmerge
    return create_backmerge(uow, actor, authorization, task, entry, source)


def _find_available_emergency_budget(
    connection,
    *,
    task_id: str,
    incident_id: str,
    currency: str,
    reserved,
    cost_expr,
) -> str | None:
    fund = emergency_budgets.c
    balance = fund.amount - func.coalesce(func.sum(cost_expr), 0)
    return connection.scalar(
        select(fund.budget_id)
        .select_from(
            emergency_budgets.join(incidents, incidents.c.incident_id == fund.incident_id).outerjoin(
                agent_model_requests
            )
        )
        .where(
            fund.task_id == task_id,
            fund.incident_id == incident_id,
            incidents.c.status.in_(("investigating", "observing")),
            fund.status == "approved",
            fund.currency == currency,
            fund.expires_at > func.clock_timestamp(),
        )
        .group_by(fund.budget_id)
        .having(balance > 0, balance >= reserved)
        .order_by(fund.expires_at, fund.budget_id)
        .limit(1)
    )


def _find_restart_incident_response_id(db, incident_id: str, operation_id: str):
    return db.scalar(
        select(incident_responses.c.response_id).where(
            incident_responses.c.incident_id == incident_id,
            incident_responses.c.kind == "restart",
            incident_responses.c.target_kind == "restart_operation",
            incident_responses.c.target_id == operation_id,
        )
    )


def _find_rollback_incident_response_id(db, incident_id: str, plan_id: str):
    return db.scalar(
        select(incident_responses.c.response_id).where(
            incident_responses.c.incident_id == incident_id,
            incident_responses.c.kind == "rollback",
            incident_responses.c.target_kind == "deployment_plan",
            incident_responses.c.target_id == plan_id,
        )
    )


def _has_unacked_incident_notices(db, incident_id: str) -> bool:
    queue = notification_outbox.c
    return bool(
        db.scalar(
            select(
                select(queue.notification_id)
                .where(
                    queue.incident_id == incident_id,
                    queue.change.in_(("opened", "escalated")),
                    queue.status == "delivered",
                    queue.acknowledged_at.is_(None),
                )
                .exists()
            )
        )
    )


def _linked_incident_ids_for_deployment(db, project_id: str, plan_val, approval) -> tuple[str, ...]:
    found: list[str] = []

    def _add(incident_id: str | None) -> None:
        if incident_id and incident_id not in found:
            found.append(incident_id)

    ir = incident_responses.c
    for inc_id in db.scalars(
        select(ir.incident_id).where(
            ir.project_id == project_id,
            ir.kind == "rollback",
            ir.target_kind == "deployment_plan",
            ir.target_id == plan_val.plan_id,
        )
    ).all():
        _add(inc_id)

    d = project_deliveries.c
    delivery_filters = [d.release_id == plan_val.release_id]
    if approval.delivery_id:
        delivery_filters.append(d.delivery_id == approval.delivery_id)
    rel_row = db.execute(
        select(releases.c.delivery_id, releases.c.task_id).where(
            releases.c.project_id == project_id,
            releases.c.release_id == plan_val.release_id,
        )
    ).one_or_none()
    if rel_row is not None:
        if rel_row.delivery_id:
            delivery_filters.append(d.delivery_id == rel_row.delivery_id)
        if rel_row.task_id:
            delivery_filters.append(d.task_id == rel_row.task_id)

    for inc_id in db.scalars(
        select(d.incident_id).where(
            d.project_id == project_id,
            d.incident_id.is_not(None),
            or_(*delivery_filters),
        )
    ).all():
        _add(inc_id)

    if rel_row is not None and rel_row.task_id:
        for inc_id in db.scalars(
            select(incident_repairs.c.incident_id).where(
                incident_repairs.c.project_id == project_id,
                incident_repairs.c.task_id == rel_row.task_id,
            )
        ).all():
            _add(inc_id)

    return tuple(found)


def _lock_investigation_for_billing(connection, incident_id: str, project_id: str) -> None:
    owner = incident_investigations.c
    connection.execute(
        select(owner.project_id)
        .where(owner.incident_id == incident_id, owner.project_id == project_id)
        .with_for_update()
    ).scalar_one()


def _read_preauth_incident_repair_info(
    connection,
    *,
    project_id: str,
    task_id: str | None,
    delivery_id: str | None,
    incident_id: str | None,
) -> dict[str, Any]:
    repair_row = None
    if task_id is not None:
        repair_row = connection.execute(
            select(
                incident_repairs.c.incident_id,
                incident_repairs.c.repository_id,
                incident_repairs.c.value_json,
            ).where(
                incident_repairs.c.project_id == project_id,
                incident_repairs.c.task_id == task_id,
            )
        ).mappings().one_or_none()
    if repair_row is None and delivery_id is not None:
        repair_row = connection.execute(
            select(
                incident_repairs.c.incident_id,
                incident_repairs.c.repository_id,
                incident_repairs.c.value_json,
            ).where(
                incident_repairs.c.project_id == project_id,
                incident_repairs.c.delivery_id == delivery_id,
            )
        ).mappings().one_or_none()

    resolved_incident_id = incident_id
    if resolved_incident_id is None and repair_row is not None:
        resolved_incident_id = repair_row["incident_id"]

    incident_binding_id = None
    if resolved_incident_id:
        incident_binding_id = connection.scalar(
            select(incidents.c.binding_id).where(
                incidents.c.project_id == project_id,
                incidents.c.incident_id == resolved_incident_id,
            )
        )

    source_revision_id = None
    if repair_row is not None:
        source_json = (repair_row["value_json"] or {}).get("source") or {}
        source_revision_id = source_json.get("source_revision_id")

    return {
        "incident_id": resolved_incident_id,
        "repository_id": repair_row["repository_id"] if repair_row is not None else None,
        "source_revision_id": source_revision_id,
        "incident_binding_id": incident_binding_id,
    }


def _read_task_repair_branch(db, task_id: str) -> dict[str, Any] | None:
    repair = incident_repairs.c
    row = db.execute(
        select(repair.project_id, repair.repository_id, repair.maintenance_branch).where(
            repair.task_id == task_id,
        )
    ).mappings().one_or_none()
    return dict(row) if row is not None else None


def _read_task_repair_commit(db, task_id: str, project_id: str, repository_id: str) -> str | None:
    repair = incident_repairs.c
    return db.scalar(
        select(repair.source_commit).where(
            repair.task_id == task_id,
            repair.project_id == project_id,
            repair.repository_id == repository_id,
        )
    )


def _read_task_repair_incident_id(db, task_id: str) -> str | None:
    return db.scalar(
        select(incident_repairs.c.incident_id).where(
            incident_repairs.c.task_id == task_id,
        )
    )


def register_operations_hooks() -> None:
    """注册运维域对外提供的命名钩子。"""
    register_hook("operations.activate_post_deployment_monitoring", activate_post_deployment_monitoring)
    register_hook("operations.authorize_investigation", authorize_investigation)
    register_hook("operations.create_backmerge", _create_backmerge_hook)
    register_hook("operations.enqueue_auto_remediation", enqueue_auto_remediation)
    register_hook("operations.ensure_claimed_and_acknowledged_in_uow", ensure_claimed_and_acknowledged_in_uow)
    register_hook("operations.evaluate_incidents", evaluate)
    register_hook("operations.find_available_emergency_budget", _find_available_emergency_budget)
    register_hook("operations.find_restart_incident_response_id", _find_restart_incident_response_id)
    register_hook("operations.find_rollback_incident_response_id", _find_rollback_incident_response_id)
    register_hook("operations.has_unacked_incident_notices", _has_unacked_incident_notices)
    register_hook("operations.latest_monitoring_observation", latest_monitoring_observation)
    register_hook("operations.linked_incident_ids_for_deployment", _linked_incident_ids_for_deployment)
    register_hook("operations.lock_investigation_for_billing", _lock_investigation_for_billing)
    register_hook("operations.on_deployment_failed_in_uow", on_deployment_failed_in_uow)
    register_hook("operations.on_deployment_succeeded_in_uow", on_deployment_succeeded_in_uow)
    register_hook("operations.on_restart_result_in_uow", on_restart_result_in_uow)
    register_hook("operations.prioritize_engineering", prioritize)
    register_hook("operations.probe_entries", probe_entries)
    register_hook("operations.read_incident", read_incident)
    register_hook("operations.read_investigation_tool", read_investigation_tool)
    register_hook("operations.read_preauth_incident_repair_info", _read_preauth_incident_repair_info)
    register_hook("operations.read_task_repair_branch", _read_task_repair_branch)
    register_hook("operations.read_task_repair_commit", _read_task_repair_commit)
    register_hook("operations.read_task_repair_incident_id", _read_task_repair_incident_id)
    register_hook("operations.record_drift", record_drift)
    register_hook("operations.record_incident_response", record_incident_response)
