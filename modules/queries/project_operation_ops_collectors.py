"""交付部署、服务重启与环境备份还原类项目级操作的轻量列表投影。"""

from __future__ import annotations

from sqlalchemy import and_, select

from database.json_access import json_path, json_text
from modules.delivery.deployment_queries import project_deployments_batch
from modules.delivery.deployment_store import (
    approval_operation_id,
    plan_binding_id,
    plan_release_id,
)
from modules.delivery.deployment_tables import (
    deployment_approvals,
    deployment_closeouts,
    deployment_plans,
    environment_revisions,
)
from modules.delivery.remote_tables import remote_closeouts
from modules.maintenance.tables import environment_backups, environment_restarts, environment_restores
from modules.operations.tables import incidents
from modules.queries.project_operation_support import (
    CollectorContext,
    OperationRecords,
    clean_text,
    latest_utc,
    operation_fields,
    to_utc,
)
from packages.contracts.queries.project_operations import ProjectOperationSummary


def collect_deployment_operations(db, ctx: CollectorContext, records: OperationRecords) -> list[ProjectOperationSummary]:
    dp, da = deployment_plans.c, deployment_approvals.c
    er, dc, rc = environment_revisions.c, deployment_closeouts.c, remote_closeouts.c
    approval_op = approval_operation_id()
    rows = db.execute(
        select(
            dp.plan_id,
            dp.delivery_id.label("plan_delivery_id"),
            plan_release_id().label("release_id"),
            plan_binding_id().label("binding_id"),
            json_text(dp.value_json, "binding", "environment_id").label("plan_env_id"),
            json_text(dp.value_json, "recovery_of").label("recovery_of"),
            json_text(dp.value_json, "rollback_source_deployment_id").label("rollback_source_deployment_id"),
            json_text(dp.value_json, "rollback_skip_migrations").label("plan_rollback_skip_migrations"),
            json_path(dp.value_json, "steps").label("steps_json"),
            json_text(dp.value_json, "step_inputs", "service_update", "rollback_skip_migrations").label("rollback_flag"),
            da.plan_id.label("approved_plan_id"),
            approval_op.label("operation_id"),
            da.created_at.label("approved_at"),
            er.environment_revision.label("env_revision"),
            er.created_at.label("registered_at"),
            dc.created_at.label("closed_at"),
            rc.id.label("remote_closeout_id"),
            json_text(rc.value_json, "observed_at").label("remote_closeout_at"),
        )
        .select_from(
            deployment_plans
            .outerjoin(deployment_approvals, and_(da.plan_id == dp.plan_id, da.project_id == dp.project_id))
            .outerjoin(environment_revisions, and_(er.plan_id == dp.plan_id, er.operation_id == approval_op))
            .outerjoin(deployment_closeouts, and_(dc.operation_id == approval_op, dc.project_id == dp.project_id))
            .outerjoin(remote_closeouts, rc.id == approval_op)
        )
        .where(dp.project_id == ctx.project_id, dp.plan_id.in_(records.keys()))
    ).mappings().all()
    if not rows:
        return []

    active_ops_by_binding = {
        bid: info.active_operation_id
        for bid, info in ctx.env_bindings.items()
    }
    projections = project_deployments_batch(
        db, ctx.project_id, rows, active_ops_by_binding=active_ops_by_binding,
    )

    items: list[ProjectOperationSummary] = []
    for row in rows:
        plan_id = row["plan_id"]
        binding_id = row["binding_id"]
        env_info = ctx.env_bindings.get(binding_id)
        env_id = env_info.environment_id if env_info else row["plan_env_id"]
        proj = projections[plan_id]
        step_reason = next(
            (v.reason_code for v in proj.step_results.values() if v.status in {"failed_known", "unknown"} and v.reason_code),
            None,
        )
        is_rollback = bool(
            row["rollback_source_deployment_id"] is not None
            or row["rollback_flag"] == "true"
            or row["plan_rollback_skip_migrations"] == "true"
        )
        action = "recovery" if row["recovery_of"] else ("rollback" if is_rollback else "deploy")
        label = {"recovery": "恢复部署", "rollback": "回滚部署", "deploy": "部署发布"}[action]
        updated = latest_utc(
            row["approved_at"],
            row["registered_at"],
            row["closed_at"],
            row["remote_closeout_at"],
            proj.cancel_at,
            *(v.observed_at for v in proj.step_results.values()),
        )
        items.append(
            ProjectOperationSummary(
                **operation_fields(records[plan_id]),
                owner_name=clean_text(env_id, 160),
                object_id=plan_id,
                object_name=clean_text(row["release_id"], 160),
                delivery_id=row["plan_delivery_id"],
                action=action,
                state=proj.effective_status,
                code=clean_text(step_reason, 128),
                summary=clean_text(f"{label} {row['release_id']} -> {env_id}", 512),
                created_at=to_utc(records[plan_id]["created_at"]),
                updated_at=updated,
            )
        )
    return items


def collect_restart_operations(db, ctx: CollectorContext, records: OperationRecords) -> list[ProjectOperationSummary]:
    rs, inc = environment_restarts.c, incidents.c
    rows = db.execute(
        select(
            rs.operation_id,
            rs.incident_id,
            rs.binding_id,
            rs.status,
            rs.created_at,
            rs.updated_at,
            rs.finished_at,
            json_path(rs.value_json, "plan", "services").label("services"),
            json_text(rs.value_json, "plan", "expires_at").label("expires_at"),
            json_text(rs.value_json, "plan", "impact").label("impact"),
            json_text(rs.value_json, "plan", "binding", "environment_id").label("plan_env_id"),
            json_text(inc.value_json, "reason").label("incident_reason"),
            json_text(inc.value_json, "environment_id").label("incident_env_id"),
        )
        .select_from(environment_restarts.outerjoin(incidents, inc.incident_id == rs.incident_id))
        .where(rs.project_id == ctx.project_id, rs.operation_id.in_(records.keys()))
    ).mappings().all()
    items: list[ProjectOperationSummary] = []
    for row in rows:
        status = row["status"]
        expires_at = to_utc(row["expires_at"])
        if status in ("pending", "approved") and expires_at is not None and ctx.now >= expires_at:
            status = "expired"
        env_info = ctx.env_bindings.get(row["binding_id"])
        env_id = env_info.environment_id if env_info else (row["plan_env_id"] or row["incident_env_id"])
        services = row["services"] if isinstance(row["services"], list) else []
        summary = row["impact"] or f"重启服务 {', '.join(str(s) for s in services)}"
        items.append(
            ProjectOperationSummary(
                **operation_fields(records[row["operation_id"]]),
                owner_name=clean_text(row["incident_reason"] or env_id, 160),
                object_id=row["binding_id"],
                object_name=clean_text(env_id, 160),
                action="restart",
                state=status,
                code=None,
                summary=clean_text(summary, 512),
                created_at=to_utc(row["created_at"]),
                updated_at=latest_utc(row["finished_at"], row["updated_at"]),
            )
        )
    return items


def _effective_maintenance_status(status: str, start_before: str | None, expires_at: str | None, now) -> str:
    if status not in ("pending", "approved"):
        return status
    deadlines = [ts for raw in (start_before, expires_at) if (ts := to_utc(raw)) is not None]
    if deadlines and now >= min(deadlines):
        return "expired"
    return status


def collect_backup_operations(db, ctx: CollectorContext, records: OperationRecords) -> list[ProjectOperationSummary]:
    b = environment_backups.c
    rows = db.execute(
        select(
            b.backup_id,
            b.binding_id,
            b.operation_id,
            b.release_id,
            b.status,
            b.created_at,
            b.completed_at,
            json_text(b.manifest_json, "environment_id").label("manifest_env_id"),
            json_text(b.manifest_json, "reason_code").label("reason_code"),
            json_text(b.manifest_json, "note").label("note"),
            json_text(b.manifest_json, "plan", "start_before").label("start_before"),
            json_text(b.manifest_json, "expires_at").label("expires_at"),
        ).where(b.project_id == ctx.project_id, b.backup_id.in_(records.keys()))
    ).mappings().all()
    items: list[ProjectOperationSummary] = []
    for row in rows:
        env_info = ctx.env_bindings.get(row["binding_id"])
        env_id = env_info.environment_id if env_info else row["manifest_env_id"]
        status = _effective_maintenance_status(row["status"], row["start_before"], row["expires_at"], ctx.now)
        items.append(
            ProjectOperationSummary(
                **operation_fields(records[row["backup_id"]]),
                owner_name=clean_text(env_id, 160),
                object_id=row["backup_id"],
                object_name=clean_text(row["release_id"] or env_id, 160),
                action="backup",
                state=status,
                code=clean_text(row["reason_code"], 128),
                summary=clean_text(row["note"] or f"环境 {env_id} 在线备份", 512),
                created_at=to_utc(row["created_at"]),
                updated_at=to_utc(row["completed_at"]),
            )
        )
    return items


def collect_restore_operations(db, ctx: CollectorContext, records: OperationRecords) -> list[ProjectOperationSummary]:
    r = environment_restores.c
    rows = db.execute(
        select(
            r.restore_id,
            r.backup_id,
            r.binding_id,
            r.operation_id,
            r.status,
            r.created_at,
            r.finished_at,
            json_text(r.plan_json, "environment_id").label("plan_env_id"),
            json_text(r.plan_json, "note").label("note"),
            json_text(r.plan_json, "reason_code").label("plan_reason"),
            json_text(r.plan_json, "plan", "start_before").label("start_before"),
            json_text(r.plan_json, "expires_at").label("expires_at"),
            json_text(r.result_json, "reason_code").label("result_reason"),
        ).where(r.project_id == ctx.project_id, r.restore_id.in_(records.keys()))
    ).mappings().all()
    items: list[ProjectOperationSummary] = []
    for row in rows:
        env_info = ctx.env_bindings.get(row["binding_id"])
        env_id = env_info.environment_id if env_info else row["plan_env_id"]
        status = _effective_maintenance_status(row["status"], row["start_before"], row["expires_at"], ctx.now)
        items.append(
            ProjectOperationSummary(
                **operation_fields(records[row["restore_id"]]),
                owner_name=clean_text(env_id, 160),
                object_id=row["restore_id"],
                object_name=clean_text(row["backup_id"], 160),
                action="restore",
                state=status,
                code=clean_text(row["result_reason"] or row["plan_reason"], 128),
                summary=clean_text(row["note"] or f"从备份 {row['backup_id']} 还原环境 {env_id}", 512),
                created_at=to_utc(row["created_at"]),
                updated_at=to_utc(row["finished_at"]),
            )
        )
    return items
