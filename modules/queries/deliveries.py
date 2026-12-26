"""项目交付分页列表查询：支持按任务、发布、环境与故障筛选并批量计算当前所处阶段。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from sqlalchemy import and_, func, or_, select

from database.uow import UnitOfWork
from modules.collaboration.tables import tasks
from modules.delivery.deployment_tables import (
    delivery_config_todos,
    deployment_approvals,
    deployment_plans,
)
from modules.identity.actors import Actor
from modules.projects.queries import get_project
from modules.projects.tables import project_deliveries
from modules.queries._helpers import scoped_agent_task_id
from modules.queries.pagination import (
    decode_cursor,
    desc_cursor_filter,
    encode_cursor,
    validate_page_limit,
)
from modules.releases.tables import release_validations, releases
from modules.workflow.tables import autopilot_jobs
from packages.contracts.queries.pages import DeliveryPage, DeliverySummaryItem


def _batch_delivery_status(
    connection, project_id: str, rows: Sequence[Mapping[str, Any]],
) -> dict[str, tuple[str | None, str | None, str | None, str | None]]:
    """批量推导每条交付的 (resolved_release_id, current_kind, current_state, reason_code)。"""
    delivery_ids = tuple(row["delivery_id"] for row in rows)
    task_ids = tuple(dict.fromkeys(row["task_id"] for row in rows if row["task_id"]))

    # 1. 批量补全关联 Release（若 project_deliveries.release_id 尚未回写）
    rel_by_delivery: dict[str, str] = {}
    rel_by_task: dict[str, str] = {}
    r = releases.c
    missing_rel_deliveries = tuple(row["delivery_id"] for row in rows if row["release_id"] is None)
    if missing_rel_deliveries or task_ids:
        conds = []
        if missing_rel_deliveries:
            conds.append(r.delivery_id.in_(missing_rel_deliveries))
        if task_ids:
            conds.append(r.task_id.in_(task_ids))
        for rrow in connection.execute(
            select(r.release_id, r.delivery_id, r.task_id)
            .where(r.project_id == project_id, or_(*conds))
            .order_by(r.created_at.desc(), r.release_id.desc())
        ).mappings():
            if rrow["delivery_id"]:
                rel_by_delivery.setdefault(rrow["delivery_id"], rrow["release_id"])
            if rrow["task_id"]:
                rel_by_task.setdefault(rrow["task_id"], rrow["release_id"])

    resolved_releases: dict[str, str | None] = {}
    for row in rows:
        did = row["delivery_id"]
        rid = row["release_id"] or rel_by_delivery.get(did) or (rel_by_task.get(row["task_id"]) if row["task_id"] else None)
        resolved_releases[did] = rid

    # 2. 批量查最新 autopilot_jobs（按 delivery 与 task）
    j = autopilot_jobs.c
    job_by_delivery: dict[str, Mapping[str, Any]] = {}
    for jrow in connection.execute(
        select(j.subject_id, j.state, j.reason_code)
        .where(
            j.project_id == project_id,
            j.subject_kind == "delivery",
            j.subject_id.in_(delivery_ids),
        )
        .distinct(j.subject_id)
        .order_by(j.subject_id, j.created_at.desc(), j.workflow_id.desc())
    ).mappings():
        job_by_delivery[jrow["subject_id"]] = jrow

    job_by_task: dict[str, Mapping[str, Any]] = {}
    if task_ids:
        for jrow in connection.execute(
            select(j.subject_id, j.state, j.reason_code)
            .where(
                j.project_id == project_id,
                j.subject_kind == "task",
                j.subject_id.in_(task_ids),
            )
            .distinct(j.subject_id)
            .order_by(j.subject_id, j.created_at.desc(), j.workflow_id.desc())
        ).mappings():
            job_by_task[jrow["subject_id"]] = jrow

    # 3. 批量查开放缺配置待办与最新部署计划
    todos_by_delivery: set[str] = set()
    todos_by_release: set[str] = set()
    rel_ids = tuple(dict.fromkeys(rid for rid in resolved_releases.values() if rid))
    if rel_ids or delivery_ids:
        td = delivery_config_todos.c
        t_conds = [td.delivery_id.in_(delivery_ids)]
        if rel_ids:
            t_conds.append(td.release_id.in_(rel_ids))
        for trow in connection.execute(
            select(td.delivery_id, td.release_id).where(
                td.project_id == project_id,
                td.state == "open",
                or_(*t_conds),
            )
        ).mappings():
            if trow["delivery_id"]:
                todos_by_delivery.add(trow["delivery_id"])
            if trow["release_id"]:
                todos_by_release.add(trow["release_id"])

    plan_by_release: dict[str, Mapping[str, Any]] = {}
    if rel_ids:
        dp, da = deployment_plans.c, deployment_approvals.c
        rel_expr = dp.value_json["release_id"].astext
        for prow in connection.execute(
            select(
                rel_expr.label("release_id"),
                dp.plan_id,
                da.plan_id.label("approved_plan_id"),
            )
            .select_from(
                deployment_plans.outerjoin(
                    deployment_approvals,
                    and_(da.project_id == dp.project_id, da.plan_id == dp.plan_id),
                )
            )
            .where(dp.project_id == project_id, rel_expr.in_(rel_ids))
            .distinct(rel_expr)
            .order_by(rel_expr, dp.created_at.desc(), dp.plan_id.desc())
        ).mappings():
            plan_by_release[prow["release_id"]] = prow

    # 4. 批量查最新 release_validations（无 release 时判断验证状态）
    val_by_delivery: dict[str, Mapping[str, Any]] = {}
    rv = release_validations.c
    for vrow in connection.execute(
        select(rv.delivery_id, rv.state, rv.revoked_reason, rv.value_json["reason_code"].astext.label("reason_code"))
        .where(rv.project_id == project_id, rv.delivery_id.in_(delivery_ids))
        .distinct(rv.delivery_id)
        .order_by(rv.delivery_id, rv.created_at.desc(), rv.operation_id.desc())
    ).mappings():
        if vrow["delivery_id"]:
            val_by_delivery[vrow["delivery_id"]] = vrow

    result: dict[str, tuple[str | None, str | None, str | None, str | None]] = {}
    for row in rows:
        did = row["delivery_id"]
        tid = row["task_id"]
        tstate = row["task_state"]
        rid = resolved_releases[did]
        djob = job_by_delivery.get(did)
        tjob = job_by_task.get(tid) if tid else None

        if tid is not None and tstate is not None and tstate != "completed":
            reason = None
            if tstate == "paused":
                reason = "task_paused"
            elif tstate == "waiting_input":
                reason = "task_waiting_input"
            elif tjob is not None and tjob["state"] in {"waiting_user", "waiting_external", "failed"}:
                reason = tjob["reason_code"]
            result[did] = (rid, "task", tstate, reason)
        elif rid is None:
            val = val_by_delivery.get(did)
            if val is not None and val["state"] != "succeeded":
                result[did] = (None, "release_check", val["state"], val["revoked_reason"] or val["reason_code"])
            elif djob is not None and djob["state"] != "completed":
                result[did] = (None, "autopilot", djob["state"], djob["reason_code"])
            elif tjob is not None and tjob["state"] != "completed":
                result[did] = (None, "autopilot", tjob["state"], tjob["reason_code"])
            elif tid is not None and tstate == "completed":
                result[did] = (None, "task", "completed", None)
            else:
                result[did] = (None, "build", "accepted", None)
        else:
            bindings = row["binding_ids"] or []
            if not bindings:
                result[did] = (rid, "release", "created", None)
            elif did in todos_by_delivery or rid in todos_by_release:
                result[did] = (rid, "deployment_plan", "config_needed", "deployment_configuration_required")
            elif djob is not None and djob["state"] in {"waiting_user", "waiting_external", "failed"}:
                result[did] = (rid, "autopilot", djob["state"], djob["reason_code"])
            elif rid in plan_by_release:
                prow = plan_by_release[rid]
                if prow["approved_plan_id"] is None:
                    result[did] = (rid, "deployment_plan", "approval_pending", "deployment_manual_approval_required")
                else:
                    result[did] = (rid, "deployment", "execution_registered", None)
            else:
                result[did] = (rid, "release", "created", None)
    return result


def list_deliveries(
    uow: UnitOfWork,
    actor: Actor,
    project_id: str,
    *,
    limit: int = 20,
    after: str | None = None,
    task_id: str | None = None,
    release_id: str | None = None,
    binding_id: str | None = None,
    incident_id: str | None = None,
) -> DeliveryPage:
    """按创建时间降序游标分页返回项目交付列表，支持按任务、发布、环境与故障筛选。"""
    limit = validate_page_limit(limit)
    cursor = decode_cursor(after) if after is not None else None
    get_project(uow, actor, project_id)
    connection = uow.connection
    scoped_task = scoped_agent_task_id(uow, actor)

    d, t = project_deliveries.c, tasks.c
    base_from = project_deliveries.outerjoin(
        tasks,
        and_(t.project_id == d.project_id, t.task_id == d.task_id, t.deleted_at.is_(None)),
    )
    filters = [
        d.project_id == project_id,
        or_(d.task_id.is_(None), t.task_id.is_not(None)),
    ]
    if scoped_task is not None:
        filters.append(d.task_id == scoped_task)
    if task_id is not None:
        filters.append(d.task_id == task_id)
    if incident_id is not None:
        filters.append(d.incident_id == incident_id)
    if binding_id is not None:
        filters.append(d.binding_ids.contains([binding_id]))
    if release_id is not None:
        r = releases.c
        rel_deliveries = select(r.delivery_id).where(
            r.project_id == project_id,
            r.release_id == release_id,
            r.delivery_id.is_not(None),
        )
        rel_tasks = select(r.task_id).where(
            r.project_id == project_id,
            r.release_id == release_id,
            r.task_id.is_not(None),
        )
        filters.append(
            or_(
                d.release_id == release_id,
                d.delivery_id.in_(rel_deliveries),
                d.task_id.in_(rel_tasks),
            )
        )

    total_count = connection.scalar(
        select(func.count(d.delivery_id)).select_from(base_from).where(*filters)
    ) or 0

    stmt = (
        select(
            d.delivery_id,
            d.project_id,
            d.origin,
            d.source_revision_id,
            d.source_commit,
            d.target_branch,
            d.task_id,
            d.release_id,
            d.incident_id,
            d.parent_delivery_id,
            d.binding_ids,
            d.created_at,
            t.state.label("task_state"),
        )
        .select_from(base_from)
        .where(*filters)
    )
    if cursor is not None:
        stmt = stmt.where(desc_cursor_filter(d.created_at, d.delivery_id, cursor))
    rows = connection.execute(
        stmt.order_by(d.created_at.desc(), d.delivery_id.desc()).limit(limit + 1)
    ).mappings().all()

    has_more = len(rows) > limit
    page_rows = rows[:limit]
    if not page_rows:
        return DeliveryPage(items=(), next_cursor=None, total_count=int(total_count))

    status_map = _batch_delivery_status(connection, project_id, page_rows)
    items: list[DeliverySummaryItem] = []
    for row in page_rows:
        did = row["delivery_id"]
        rid, c_kind, c_state, c_reason = status_map.get(did, (row["release_id"], None, None, None))
        bindings = tuple(str(b) for b in (row["binding_ids"] or ()) if isinstance(b, str))[:32]
        items.append(
            DeliverySummaryItem(
                delivery_id=did,
                project_id=row["project_id"],
                origin=row["origin"],
                source_revision_id=row["source_revision_id"],
                source_commit=row["source_commit"],
                target_branch=row["target_branch"],
                task_id=row["task_id"],
                release_id=rid,
                incident_id=row["incident_id"],
                parent_delivery_id=row["parent_delivery_id"],
                binding_ids=bindings,
                current_kind=c_kind,
                current_state=c_state,
                reason_code=c_reason,
                created_at=row["created_at"],
            )
        )

    last_row = page_rows[-1]
    next_cursor = encode_cursor(last_row["created_at"], last_row["delivery_id"]) if has_more else None
    return DeliveryPage(items=tuple(items), next_cursor=next_cursor, total_count=int(total_count))
