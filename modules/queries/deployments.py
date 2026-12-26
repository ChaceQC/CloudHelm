"""项目部署计划分页列表查询：索引分页与本页批量状态投影，不调用全量 deployment_view。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import and_, func, select

from database.uow import UnitOfWork
from modules.collaboration.errors import TaskBoundaryError
from modules.collaboration.tables import task_declarations, tasks
from modules.delivery.deployment_tables import (
    deployment_approvals,
    deployment_closeouts,
    deployment_plans,
    environment_bindings,
    environment_revisions,
)
from modules.delivery.remote_tables import remote_closeouts, remote_results
from modules.identity.actors import Actor
from modules.projects.queries import get_project
from modules.queries._helpers import resolve_plan_delivery_ids_batch, trim_text
from modules.queries.pagination import (
    decode_cursor,
    desc_cursor_filter,
    encode_cursor,
    to_utc,
    validate_page_limit,
)
from modules.releases.tables import releases
from modules.sync.tables import event_log
from packages.contracts.queries.pages import DeploymentPlanPage, DeploymentPlanSummary

_EXECUTION_STATUSES = frozenset({
    "approval_pending",
    "awaiting_remote_agent",
    "execution_registered",
    "needs_reconciliation",
    "failed_known",
    "partially_applied",
    "succeeded",
    "closeout_pending",
    "closed_retained",
})
_CANCEL_STATUSES = frozenset({"cancel_requested", "stopped"})


def _pick_step_results(rows: Sequence[Mapping[str, Any]]) -> dict[str, dict[str, dict[str, Any]]]:
    grouped: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        op_id, step_id = row["operation_id"], row["step_id"]
        if not op_id or not step_id:
            continue
        grouped.setdefault(op_id, []).append({
            "step_id": step_id,
            "status": row["status"],
            "reason_code": row["reason_code"],
            "observed_at": to_utc(row["observed_at"]),
        })
    resolved: dict[str, dict[str, dict[str, Any]]] = {}
    for op_id, items in grouped.items():
        items.sort(key=lambda item: (item["observed_at"] or datetime.min.replace(tzinfo=UTC), item["step_id"]))
        latest: dict[str, dict[str, Any]] = {}
        for item in items:
            sid = item["step_id"]
            prev = latest.get(sid)
            if prev is not None and prev["status"] in {"succeeded", "failed_known"}:
                continue
            if prev is not None and prev["status"] == "unknown" and item["status"] == "running":
                continue
            latest[sid] = item
        resolved[op_id] = latest
    return resolved


def _project_batch_plans(
    connection, project_id: str, rows: Sequence[Mapping[str, Any]],
) -> list[DeploymentPlanSummary]:
    if not rows:
        return []
    op_ids = tuple(dict.fromkeys(r["operation_id"] for r in rows if r["operation_id"]))
    binding_ids = tuple(dict.fromkeys(r["binding_id"] for r in rows if r["binding_id"]))
    release_ids = tuple(dict.fromkeys(r["release_id"] for r in rows if r["release_id"]))

    env_map: dict[str, Mapping[str, Any]] = {}
    if binding_ids:
        eb = environment_bindings.c
        for erow in connection.execute(
            select(eb.binding_id, eb.environment_id, eb.active_operation_id).where(
                eb.project_id == project_id, eb.binding_id.in_(binding_ids),
            )
        ).mappings():
            env_map[erow["binding_id"]] = erow

    step_results_map: dict[str, dict[str, dict[str, Any]]] = {}
    cancel_status_map: dict[str, str] = {}
    if op_ids:
        rr = remote_results.c
        res_rows = connection.execute(
            select(
                rr.operation_id,
                rr.step_id,
                rr.value_json["status"].astext.label("status"),
                rr.value_json["reason_code"].astext.label("reason_code"),
                rr.value_json["observed_at"].astext.label("observed_at"),
            ).where(rr.operation_id.in_(op_ids))
        ).mappings().all()
        step_results_map = _pick_step_results(res_rows)

        ev = event_log.c
        ev_ids = [f"deployment-cancel-{oid}" for oid in op_ids] + [f"deployment-stop-{oid}" for oid in op_ids]
        raw_cancel: dict[str, str] = {}
        stop_set: set[str] = set()
        for erow in connection.execute(
            select(ev.event_id, ev.payload["status"].astext.label("status")).where(ev.event_id.in_(ev_ids))
        ).mappings():
            eid = erow["event_id"]
            if eid.startswith("deployment-stop-"):
                stop_set.add(eid.removeprefix("deployment-stop-"))
            elif eid.startswith("deployment-cancel-") and erow["status"]:
                raw_cancel[eid.removeprefix("deployment-cancel-")] = erow["status"]
        for oid, cstatus in raw_cancel.items():
            cancel_status_map[oid] = "stopped" if (cstatus == "cancel_requested" and oid in stop_set) else cstatus

    release_task_titles: dict[str, str] = {}
    if release_ids:
        rel, t, td = releases.c, tasks.c, task_declarations.c
        for rrow in connection.execute(
            select(rel.release_id, td.declaration_json["title"].astext.label("title"))
            .select_from(
                releases
                .join(tasks, and_(t.project_id == rel.project_id, t.task_id == rel.task_id))
                .join(task_declarations, and_(td.project_id == t.project_id, td.declaration_id == t.declaration_id))
            )
            .where(rel.project_id == project_id, rel.release_id.in_(release_ids))
        ).mappings():
            cleaned = trim_text(rrow["title"], 160)
            if cleaned:
                release_task_titles[rrow["release_id"]] = cleaned

    delivery_queries = [
        (row["plan_id"], row["operation_id"], row["release_id"])
        for row in rows
    ]
    resolved_deliveries = resolve_plan_delivery_ids_batch(connection, project_id, delivery_queries)

    summaries: list[DeploymentPlanSummary] = []
    for idx, row in enumerate(rows):
        op_id = row["operation_id"]
        approved = row["approved_plan_id"] is not None
        env_info = env_map.get(row["binding_id"])
        step_ids = [
            s.get("step_id")
            for s in (row["steps_json"] or [])
            if isinstance(s, Mapping) and s.get("step_id")
        ]
        step_res = step_results_map.get(op_id, {}) if op_id else {}
        if not approved:
            exec_status = "approval_pending"
        elif row["env_revision"] is None:
            exec_status = "awaiting_remote_agent"
        elif row["closed_at"] is not None:
            exec_status = "closed_retained"
        elif row["remote_closeout_id"] is not None:
            exec_status = "closeout_pending"
        elif any(v["status"] == "unknown" for v in step_res.values()):
            exec_status = "needs_reconciliation"
        elif "service_update" in step_res and step_res["service_update"]["status"] == "failed_known":
            exec_status = "partially_applied"
        elif any(v["status"] == "failed_known" for v in step_res.values()):
            exec_status = "failed_known"
        elif step_ids and all(sid in step_res and step_res[sid]["status"] == "succeeded" for sid in step_ids):
            exec_status = "succeeded"
        elif env_info is not None and env_info["active_operation_id"] == op_id:
            exec_status = "execution_registered"
        else:
            exec_status = "awaiting_remote_agent"

        cancel_st = cancel_status_map.get(op_id) if op_id else None
        if cancel_st and row["remote_closeout_id"] is not None:
            cancel_st = "stopped"

        reason_code = next(
            (
                v["reason_code"]
                for v in step_res.values()
                if v["status"] in {"failed_known", "unknown"} and v["reason_code"]
            ),
            None,
        )
        preauth_raw = row["preauthorization_revision"]
        preauth_rev = int(preauth_raw) if preauth_raw is not None else None
        approval_source = (
            ("preauthorization" if preauth_rev is not None else "manual")
            if approved
            else None
        )

        summaries.append(
            DeploymentPlanSummary(
                plan_id=row["plan_id"],
                object_id=row["plan_id"],
                digest=row["digest"],
                binding_id=row["binding_id"],
                environment_id=(env_info["environment_id"] if env_info else row["plan_env_id"]),
                target_id=row["target_id"],
                release_id=row["release_id"],
                delivery_id=row["plan_delivery_id"] or resolved_deliveries[idx],
                config_revision_id=row["config_revision_id"],
                operation_id=op_id,
                status=exec_status,
                cancellation_status=cancel_st,
                approved=approved,
                approval_source=approval_source,
                preauthorization_revision=preauth_rev,
                reason_code=reason_code,
                task_title=release_task_titles.get(row["release_id"]),
                created_at=row["created_at"],
            )
        )
    return summaries


def _base_plan_select(project_id: str, binding_id: str | None):
    dp, da = deployment_plans.c, deployment_approvals.c
    er, dc, rc = environment_revisions.c, deployment_closeouts.c, remote_closeouts.c
    approval_op = da.value_json["operation_id"].astext
    base_from = (
        deployment_plans
        .outerjoin(deployment_approvals, and_(da.project_id == dp.project_id, da.plan_id == dp.plan_id))
        .outerjoin(environment_revisions, and_(er.plan_id == dp.plan_id, er.operation_id == approval_op))
        .outerjoin(deployment_closeouts, and_(dc.project_id == dp.project_id, dc.operation_id == approval_op))
        .outerjoin(remote_closeouts, rc.id == approval_op)
    )
    filters = [dp.project_id == project_id]
    if binding_id is not None:
        filters.append(dp.value_json["binding"]["binding_id"].astext == binding_id)
    columns = (
        dp.plan_id,
        dp.digest,
        dp.created_at,
        dp.delivery_id.label("plan_delivery_id"),
        dp.value_json["binding"]["binding_id"].astext.label("binding_id"),
        dp.value_json["binding"]["environment_id"].astext.label("plan_env_id"),
        dp.value_json["binding"]["target_id"].astext.label("target_id"),
        dp.value_json["release_id"].astext.label("release_id"),
        dp.value_json["configuration"]["configuration"]["config_revision_id"].astext.label("config_revision_id"),
        dp.value_json["steps"].label("steps_json"),
        da.plan_id.label("approved_plan_id"),
        approval_op.label("operation_id"),
        da.value_json["preauthorization_revision"].as_integer().label("preauthorization_revision"),
        er.environment_revision.label("env_revision"),
        dc.created_at.label("closed_at"),
        rc.id.label("remote_closeout_id"),
    )
    return base_from, filters, columns


def _matches_status(summary: DeploymentPlanSummary, status: str) -> bool:
    if status in _CANCEL_STATUSES:
        return summary.cancellation_status == status
    return summary.status == status


def list_deployment_plans(
    uow: UnitOfWork,
    actor: Actor,
    project_id: str,
    *,
    limit: int = 20,
    after: str | None = None,
    binding_id: str | None = None,
    status: str | None = None,
) -> DeploymentPlanPage:
    """按创建时间降序游标分页返回部署计划摘要，支持按环境与运行状态过滤。"""
    limit = validate_page_limit(limit)
    cursor = decode_cursor(after) if after is not None else None
    if status is not None and status not in (_EXECUTION_STATUSES | _CANCEL_STATUSES):
        raise TaskBoundaryError("invalid_deployment_status", status_code=422)

    get_project(uow, actor, project_id)
    connection = uow.connection
    dp, da = deployment_plans.c, deployment_approvals.c
    base_from, filters, columns = _base_plan_select(project_id, binding_id)

    # 无状态筛选或待审批筛选：直接在 SQL 层走索引计数与分页。
    if status is None or status == "approval_pending":
        if status == "approval_pending":
            filters.append(da.plan_id.is_(None))
        total_count = connection.scalar(
            select(func.count(dp.plan_id)).select_from(base_from).where(*filters)
        ) or 0
        stmt = select(*columns).select_from(base_from).where(*filters)
        if cursor is not None:
            stmt = stmt.where(desc_cursor_filter(dp.created_at, dp.plan_id, cursor))
        rows = connection.execute(
            stmt.order_by(dp.created_at.desc(), dp.plan_id.desc()).limit(limit + 1)
        ).mappings().all()
        has_more = len(rows) > limit
        page_rows = rows[:limit]
        items = _project_batch_plans(connection, project_id, page_rows)
        next_cursor = encode_cursor(page_rows[-1]["created_at"], page_rows[-1]["plan_id"]) if has_more else None
        return DeploymentPlanPage(items=tuple(items), next_cursor=next_cursor, total_count=int(total_count))

    # 动态运行态/终态过滤：SQL 层先过滤已审批记录，批量投影后再统计与分页。
    filters.append(da.plan_id.is_not(None))
    all_rows = connection.execute(
        select(*columns)
        .select_from(base_from)
        .where(*filters)
        .order_by(dp.created_at.desc(), dp.plan_id.desc())
    ).mappings().all()
    projected = _project_batch_plans(connection, project_id, all_rows)
    matched = [
        (row, summary)
        for row, summary in zip(all_rows, projected, strict=True)
        if _matches_status(summary, status)
    ]
    total_count = len(matched)
    if cursor is not None:
        cursor_ts, cursor_id = cursor
        matched = [
            (row, summary)
            for row, summary in matched
            if (to_utc(row["created_at"]), row["plan_id"]) < (cursor_ts, cursor_id)
        ]
    has_more = len(matched) > limit
    page_slice = matched[:limit]
    items = tuple(summary for _, summary in page_slice)
    next_cursor = (
        encode_cursor(page_slice[-1][0]["created_at"], page_slice[-1][0]["plan_id"])
        if has_more
        else None
    )
    return DeploymentPlanPage(items=items, next_cursor=next_cursor, total_count=total_count)
