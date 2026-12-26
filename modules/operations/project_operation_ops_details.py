"""交付部署、服务重启与环境备份还原类项目级操作的单 ID 详情加载。"""

from __future__ import annotations

from sqlalchemy import func, select

from modules.delivery.deployment_queries import deployment_view
from modules.operations.backup_tables import environment_backups, environment_restores
from modules.operations.backups import _backup_view, _restore_view
from modules.operations.project_operation_support import clean_text, latest_utc, operation_fields, to_utc
from modules.operations.restart_tables import incident_restarts
from modules.operations.tables import incidents
from packages.contracts.maintenance.restart import RestartOperation
from packages.contracts.queries.project_operations import ProjectOperationDetailView, ProjectOperationSummary


def detail_deployment(db, operation) -> ProjectOperationDetailView:
    project_id, plan_id = operation["project_id"], operation["record_id"]
    view = deployment_view(db, project_id, plan_id)
    plan = view.plan.value
    effective_state = (
        view.cancellation_status
        if view.approval and view.cancellation_status and view.status not in ("succeeded", "closeout_pending", "closed_retained")
        else view.status
    )
    reason_code = next(
        (step.reason_code for step in view.step_progress if step.status in {"failed_known", "unknown"} and step.reason_code),
        None,
    )
    rollback = bool((plan.step_inputs.get("service_update") or {}).get("rollback_skip_migrations", False))
    action = "recovery" if plan.recovery_of else ("rollback" if rollback else "deploy")
    label = {"recovery": "恢复部署", "rollback": "回滚部署", "deploy": "部署发布"}[action]
    updated = latest_utc(
        view.approval.approved_at if view.approval else None,
        view.closeout_receipt.observed_at if view.closeout_receipt else None,
        *(step.observed_at for step in view.step_progress),
    )
    summary = ProjectOperationSummary(
        **operation_fields(operation), owner_name=clean_text(plan.binding.environment_id, 160),
        object_id=plan.plan_id, object_name=clean_text(plan.release_id, 160), action=action,
        state=effective_state, code=clean_text(reason_code, 128),
        summary=clean_text(f"{label} {plan.release_id} -> {plan.binding.environment_id}", 512),
        created_at=to_utc(operation["created_at"]), updated_at=updated,
    )
    return ProjectOperationDetailView(summary=summary, detail=view.model_dump(mode="json"))


def detail_restart(db, operation) -> ProjectOperationDetailView | None:
    rs, inc = incident_restarts.c, incidents.c
    row = db.execute(
        select(rs.value_json, rs.finished_at, inc.value_json["reason"].astext.label("incident_reason"))
        .select_from(incident_restarts.join(incidents, inc.incident_id == rs.incident_id))
        .where(inc.project_id == operation["project_id"], rs.operation_id == operation["record_id"])
    ).mappings().one_or_none()
    if row is None:
        return None
    now = to_utc(db.scalar(select(func.clock_timestamp())))
    view = RestartOperation.model_validate(row["value_json"])
    if view.status in ("pending", "approved") and now >= to_utc(view.plan.expires_at):
        view = view.model_copy(update={"status": "expired"})
    summary = ProjectOperationSummary(
        **operation_fields(operation),
        owner_name=clean_text(row["incident_reason"] or view.plan.binding.environment_id, 160),
        object_id=view.plan.binding.binding_id, object_name=clean_text(view.plan.binding.environment_id, 160),
        action="restart", state=view.status, code=None, summary=clean_text(view.plan.impact, 512),
        created_at=to_utc(view.created_at), updated_at=to_utc(row["finished_at"]),
    )
    return ProjectOperationDetailView(summary=summary, detail=view.model_dump(mode="json"))


def detail_backup(db, operation) -> ProjectOperationDetailView | None:
    row = db.execute(
        select(environment_backups).where(
            environment_backups.c.project_id == operation["project_id"],
            environment_backups.c.backup_id == operation["record_id"],
        )
    ).mappings().one_or_none()
    if row is None:
        return None
    view = _backup_view(row)
    summary = ProjectOperationSummary(
        **operation_fields(operation),
        owner_name=clean_text(view.environment_id, 160), object_id=view.backup_id,
        object_name=clean_text(view.release_id or view.environment_id, 160), action="backup",
        state=view.status, code=clean_text(view.reason_code, 128),
        summary=clean_text(view.note or f"环境 {view.environment_id} 在线备份", 512),
        created_at=to_utc(view.created_at), updated_at=to_utc(view.completed_at),
    )
    return ProjectOperationDetailView(summary=summary, detail=view.model_dump(mode="json"))


def detail_restore(db, operation) -> ProjectOperationDetailView | None:
    row = db.execute(
        select(environment_restores).where(
            environment_restores.c.project_id == operation["project_id"],
            environment_restores.c.restore_id == operation["record_id"],
        )
    ).mappings().one_or_none()
    if row is None:
        return None
    view = _restore_view(row)
    note = (row["plan_json"] or {}).get("note")
    summary = ProjectOperationSummary(
        **operation_fields(operation),
        owner_name=clean_text(view.environment_id, 160), object_id=view.restore_id,
        object_name=clean_text(view.backup_id, 160), action="restore", state=view.status,
        code=clean_text(view.reason_code, 128),
        summary=clean_text(note or f"从备份 {view.backup_id} 还原环境 {view.environment_id}", 512),
        created_at=to_utc(view.created_at), updated_at=to_utc(view.finished_at),
    )
    return ProjectOperationDetailView(summary=summary, detail=view.model_dump(mode="json"))
