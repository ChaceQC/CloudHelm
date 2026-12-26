"""交付部署、服务重启与环境备份还原类项目级操作的轻量列表投影。"""

from __future__ import annotations

from typing import Any

from sqlalchemy import and_, select

from modules.delivery.deployment_tables import (
    deployment_approvals,
    deployment_closeouts,
    deployment_plans,
    environment_revisions,
)
from modules.delivery.remote_tables import remote_closeouts, remote_results
from modules.maintenance.tables import environment_backups, environment_restarts, environment_restores
from modules.operations.tables import incidents
from modules.queries.project_operation_support import (
    CollectorContext,
    OperationRecords,
    clean_text,
    latest_utc,
    operation_fields,
    pick_deployment_step_results,
    to_utc,
)
from modules.sync.tables import event_log
from packages.contracts.queries.project_operations import ProjectOperationSummary


def _deployment_runtime_maps(
    db, op_ids: list[str],
) -> tuple[dict[str, dict[str, dict[str, Any]]], dict[str, tuple[str | None, Any]], set[str]]:
    if not op_ids:
        return {}, {}, set()
    rr = remote_results.c
    res_rows = db.execute(
        select(
            rr.operation_id,
            rr.step_id,
            rr.value_json["status"].astext.label("status"),
            rr.value_json["reason_code"].astext.label("reason_code"),
            rr.value_json["observed_at"].astext.label("observed_at"),
        ).where(rr.operation_id.in_(op_ids))
    ).mappings().all()
    ev = event_log.c
    ev_ids = [f"deployment-cancel-{oid}" for oid in op_ids] + [f"deployment-stop-{oid}" for oid in op_ids]
    cancel_map: dict[str, tuple[str | None, Any]] = {}
    stop_set: set[str] = set()
    for erow in db.execute(
        select(ev.event_id, ev.payload["status"].astext.label("status"), ev.created_at).where(ev.event_id.in_(ev_ids))
    ).mappings().all():
        eid = erow["event_id"]
        if eid.startswith("deployment-stop-"):
            stop_set.add(eid.removeprefix("deployment-stop-"))
        elif eid.startswith("deployment-cancel-"):
            cancel_map[eid.removeprefix("deployment-cancel-")] = (erow["status"], erow["created_at"])
    return pick_deployment_step_results(res_rows), cancel_map, stop_set


def _deployment_status(row, op_id, env_info, step_ids, step_res, cancel_map, stop_set) -> tuple[str, Any]:
    if op_id is None:
        return "approval_pending", None
    if row["env_revision"] is None:
        status = "awaiting_remote_agent"
    elif row["closed_at"] is not None:
        status = "closed_retained"
    elif row["remote_closeout_id"] is not None:
        status = "closeout_pending"
    elif any(v["status"] == "unknown" for v in step_res.values()):
        status = "needs_reconciliation"
    elif "service_update" in step_res and step_res["service_update"]["status"] == "failed_known":
        status = "partially_applied"
    elif any(v["status"] == "failed_known" for v in step_res.values()):
        status = "failed_known"
    elif step_ids and all(sid in step_res and step_res[sid]["status"] == "succeeded" for sid in step_ids):
        status = "succeeded"
    elif env_info is not None and env_info.active_operation_id == op_id:
        status = "execution_registered"
    else:
        status = "awaiting_remote_agent"
    cancel_ts = None
    if status not in ("succeeded", "closeout_pending", "closed_retained"):
        c_status, cancel_ts = cancel_map.get(op_id, (None, None))
        if c_status == "cancel_requested" and op_id in stop_set:
            status = "stopped"
        elif c_status:
            status = c_status
    return status, cancel_ts


def collect_deployment_operations(db, ctx: CollectorContext, records: OperationRecords) -> list[ProjectOperationSummary]:
    dp, da = deployment_plans.c, deployment_approvals.c
    er, dc, rc = environment_revisions.c, deployment_closeouts.c, remote_closeouts.c
    approval_op = da.value_json["operation_id"].astext
    rows = db.execute(
        select(
            dp.plan_id,
            dp.delivery_id.label("plan_delivery_id"),
            dp.value_json["release_id"].astext.label("release_id"),
            dp.value_json["binding"]["binding_id"].astext.label("binding_id"),
            dp.value_json["binding"]["environment_id"].astext.label("plan_env_id"),
            dp.value_json["recovery_of"].astext.label("recovery_of"),
            dp.value_json["rollback_source_deployment_id"].astext.label("rollback_source_deployment_id"),
            dp.value_json["rollback_skip_migrations"].astext.label("plan_rollback_skip_migrations"),
            dp.value_json["steps"].label("steps_json"),
            dp.value_json["step_inputs"]["service_update"]["rollback_skip_migrations"].astext.label("rollback_flag"),
            approval_op.label("approval_operation_id"),
            da.created_at.label("approved_at"),
            er.environment_revision.label("env_revision"),
            er.created_at.label("registered_at"),
            dc.created_at.label("closed_at"),
            rc.id.label("remote_closeout_id"),
            rc.value_json["observed_at"].astext.label("remote_closeout_at"),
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
    op_ids = [r["approval_operation_id"] for r in rows if r["approval_operation_id"]]
    results_map, cancel_map, stop_set = _deployment_runtime_maps(db, op_ids)
    items: list[ProjectOperationSummary] = []
    for row in rows:
        op_id, binding_id = row["approval_operation_id"], row["binding_id"]
        env_info = ctx.env_bindings.get(binding_id)
        env_id = env_info.environment_id if env_info else row["plan_env_id"]
        step_ids = [s.get("step_id") for s in (row["steps_json"] or []) if isinstance(s, dict) and s.get("step_id")]
        step_res = results_map.get(op_id, {}) if op_id else {}
        status, cancel_ts = _deployment_status(row, op_id, env_info, step_ids, step_res, cancel_map, stop_set)
        reason_code = next(
            (v["reason_code"] for v in step_res.values() if v["status"] in {"failed_known", "unknown"} and v["reason_code"]),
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
            cancel_ts,
            *(v["observed_at"] for v in step_res.values()),
        )
        items.append(
            ProjectOperationSummary(
                **operation_fields(records[row["plan_id"]]),
                owner_name=clean_text(env_id, 160),
                object_id=row["plan_id"],
                object_name=clean_text(row["release_id"], 160),
                delivery_id=row["plan_delivery_id"],
                action=action,
                state=status,
                code=clean_text(reason_code, 128),
                summary=clean_text(f"{label} {row['release_id']} -> {env_id}", 512),
                created_at=to_utc(records[row["plan_id"]]["created_at"]),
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
            rs.value_json["plan"]["services"].label("services"),
            rs.value_json["plan"]["expires_at"].astext.label("expires_at"),
            rs.value_json["plan"]["impact"].astext.label("impact"),
            rs.value_json["plan"]["binding"]["environment_id"].astext.label("plan_env_id"),
            inc.value_json["reason"].astext.label("incident_reason"),
            inc.value_json["environment_id"].astext.label("incident_env_id"),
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
            b.manifest_json["environment_id"].astext.label("manifest_env_id"),
            b.manifest_json["reason_code"].astext.label("reason_code"),
            b.manifest_json["note"].astext.label("note"),
            b.manifest_json["plan"]["start_before"].astext.label("start_before"),
            b.manifest_json["expires_at"].astext.label("expires_at"),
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
            r.plan_json["environment_id"].astext.label("plan_env_id"),
            r.plan_json["note"].astext.label("note"),
            r.plan_json["reason_code"].astext.label("plan_reason"),
            r.plan_json["plan"]["start_before"].astext.label("start_before"),
            r.plan_json["expires_at"].astext.label("expires_at"),
            r.result_json["reason_code"].astext.label("result_reason"),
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
