"""项目交付分页列表查询：支持按任务、发布、环境与故障筛选并批量投影真实运行阶段。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from sqlalchemy import and_, func, or_, select

from database.json_access import json_path, json_text
from database.uow import UnitOfWork
from modules.tasks.tables import task_declarations, tasks
from modules.delivery.deployment_queries import project_deployments_batch
from modules.delivery.deployment_store import (
    approval_operation_id,
    plan_binding_id,
    plan_release_id,
)
from modules.delivery.deployment_tables import (
    delivery_config_todos,
    deployment_approvals,
    deployment_closeouts,
    deployment_plans,
    environment_bindings,
    environment_revisions,
)
from modules.delivery.remote_tables import remote_closeouts
from modules.identity.actors import Actor
from modules.operations.tables import deployment_monitoring_observations
from modules.projects.queries import get_project
from modules.projects.tables import project_deliveries
from modules.queries._helpers import (
    parse_task_workflow,
    resolve_delivery_workflow_stages,
    scoped_agent_task_id,
)
from modules.queries.pagination import (
    decode_cursor,
    desc_cursor_filter,
    encode_cursor,
    validate_page_limit,
)
from modules.releases.tables import release_validations, releases
from modules.workflow.tables import autopilot_jobs
from packages.contracts.queries.pages import DeliveryPage, DeliverySummaryItem


def _summarize_release_targets(
    *,
    delivery_id: str,
    release_id: str,
    bindings: Sequence[str],
    policy: Mapping[str, Any],
    djob: Mapping[str, Any] | None,
    todos_by_key: Mapping[tuple[str | None, str, str], Any],
    plan_by_rel_binding: Mapping[tuple[str, str], Mapping[str, Any]],
    projections: Mapping[str, Any],
    mon_by_op: Mapping[str, Mapping[str, Any]],
    mon_by_rel_binding: Mapping[tuple[str, str], Mapping[str, Any]],
) -> tuple[str | None, str | None, str | None]:
    """按与单次交付进度页一致的优先级汇总多目标环境部署与首轮监测状态。"""
    if not bindings:
        return "release", "created", None

    running: tuple[str, str, str | None] | None = None
    waiting: tuple[str, str, str | None] | None = None
    failure: tuple[str, str, str | None] | None = None
    any_missing_target = False
    monitoring_entries: list[tuple[str | None, str | None]] = []

    for binding_id in bindings:
        todo_updated = todos_by_key.get((delivery_id, release_id, binding_id)) or todos_by_key.get(
            (None, release_id, binding_id)
        )
        plan_row = plan_by_rel_binding.get((release_id, binding_id))
        plan_active = bool(plan_row["active"]) if plan_row is not None else False

        if todo_updated is not None and (
            plan_row is None or (not plan_active and todo_updated >= plan_row["created_at"])
        ):
            step = ("deployment_plan", "config_needed", "deployment_configuration_required")
            waiting = waiting or step
            continue

        if plan_row is None:
            any_missing_target = True
            continue

        proj = projections[plan_row["plan_id"]]
        kind = "deployment" if proj.operation_id else "deployment_plan"
        state = proj.effective_status
        reason = proj.reason_code
        if state == "approval_pending" and not reason:
            reason = "deployment_manual_approval_required"
        step = (kind, state, reason)

        if state in ("stopped", "closed_retained", "failed_known", "partially_applied"):
            failure = failure or step
        elif state in ("execution_registered", "awaiting_remote_agent", "cancel_requested"):
            running = running or step
        elif state != "succeeded":
            waiting = waiting or step
        else:
            mon_row = mon_by_op.get(proj.operation_id) if proj.operation_id else None
            if mon_row is None:
                mon_row = mon_by_rel_binding.get((release_id, binding_id))
            if mon_row is not None:
                monitoring_entries.append((mon_row["status"], mon_row["reason_code"]))
            else:
                monitoring_entries.append(("pending_first_sample", None))

    if running or waiting or any_missing_target:
        if running is not None:
            return running
        if waiting is not None:
            return waiting
        if djob is not None and djob["state"] != "completed":
            return "autopilot", djob["state"], djob["reason_code"]
        return "release", "created", None

    if failure is not None:
        return failure

    if policy.get("monitoring") == "environment":
        for mon_status, mon_reason in monitoring_entries:
            if mon_status in ("gap", "failed"):
                return "monitoring", "waiting_user", mon_reason or f"monitoring_{mon_status}"
        for mon_status, _ in monitoring_entries:
            if mon_status != "passed":
                return "monitoring", "waiting_external", "monitoring_observation_pending"
        return "monitoring", "passed", None

    return "deployment", "succeeded", None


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
        rid = (
            row["release_id"]
            or rel_by_delivery.get(did)
            or (rel_by_task.get(row["task_id"]) if row["task_id"] else None)
        )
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

    # 3. 批量查开放缺配置待办、目标环境最新/活跃部署计划、真实部署终态与首轮监测
    rel_ids = tuple(dict.fromkeys(rid for rid in resolved_releases.values() if rid))
    all_binding_ids = tuple(
        dict.fromkeys(
            bid
            for row in rows
            if resolved_releases[row["delivery_id"]] is not None
            for bid in (row["binding_ids"] or ())
            if isinstance(bid, str) and bid
        )
    )

    todos_by_key: dict[tuple[str | None, str, str], Any] = {}
    if rel_ids and all_binding_ids:
        td = delivery_config_todos.c
        for trow in connection.execute(
            select(td.delivery_id, td.release_id, td.binding_id, td.updated_at)
            .where(
                td.project_id == project_id,
                td.state == "open",
                td.release_id.in_(rel_ids),
                td.binding_id.in_(all_binding_ids),
                or_(td.delivery_id.in_(delivery_ids), td.delivery_id.is_(None)),
            )
            .order_by(td.updated_at.desc(), td.todo_id.desc())
        ).mappings():
            todos_by_key.setdefault(
                (trow["delivery_id"], trow["release_id"], trow["binding_id"]),
                trow["updated_at"],
            )

    plan_by_rel_binding: dict[tuple[str, str], Mapping[str, Any]] = {}
    projections: dict[str, Any] = {}
    mon_by_op: dict[str, Mapping[str, Any]] = {}
    mon_by_rel_binding: dict[tuple[str, str], Mapping[str, Any]] = {}

    if rel_ids and all_binding_ids:
        dp, da = deployment_plans.c, deployment_approvals.c
        eb, er, dc, rc = (
            environment_bindings.c,
            environment_revisions.c,
            deployment_closeouts.c,
            remote_closeouts.c,
        )
        rel_col = plan_release_id()
        bid_col = plan_binding_id()
        op_col = approval_operation_id()
        active_expr = (op_col == eb.active_operation_id).is_(True)

        plan_rows = connection.execute(
            select(
                dp.plan_id,
                rel_col.label("release_id"),
                bid_col.label("binding_id"),
                dp.created_at,
                json_path(dp.value_json, "steps").label("steps_json"),
                da.plan_id.label("approved_plan_id"),
                op_col.label("operation_id"),
                active_expr.label("active"),
                eb.active_operation_id.label("active_operation_id"),
                er.environment_revision.label("env_revision"),
                dc.created_at.label("closed_at"),
                rc.id.label("remote_closeout_id"),
            )
            .select_from(
                deployment_plans
                .outerjoin(deployment_approvals, and_(da.project_id == dp.project_id, da.plan_id == dp.plan_id))
                .outerjoin(environment_bindings, and_(eb.project_id == dp.project_id, eb.binding_id == bid_col))
                .outerjoin(environment_revisions, and_(er.plan_id == dp.plan_id, er.operation_id == op_col))
                .outerjoin(deployment_closeouts, and_(dc.project_id == dp.project_id, dc.operation_id == op_col))
                .outerjoin(remote_closeouts, rc.id == op_col)
            )
            .where(
                dp.project_id == project_id,
                rel_col.in_(rel_ids),
                bid_col.in_(all_binding_ids),
            )
            .distinct(rel_col, bid_col)
            .order_by(rel_col, bid_col, active_expr.desc(), dp.created_at.desc(), dp.plan_id.desc())
        ).mappings().all()

        for prow in plan_rows:
            plan_by_rel_binding[(prow["release_id"], prow["binding_id"])] = prow

        if plan_rows:
            projections = project_deployments_batch(connection, project_id, plan_rows)

        mon = deployment_monitoring_observations.c
        for mrow in connection.execute(
            select(mon.operation_id, mon.release_id, mon.binding_id, mon.status, mon.reason_code)
            .where(
                mon.project_id == project_id,
                mon.release_id.in_(rel_ids),
                mon.binding_id.in_(all_binding_ids),
            )
            .order_by(mon.confirmed_at.desc(), mon.operation_id.desc())
        ).mappings():
            if mrow["operation_id"]:
                mon_by_op.setdefault(mrow["operation_id"], mrow)
            mon_by_rel_binding.setdefault((mrow["release_id"], mrow["binding_id"]), mrow)

    # 4. 批量查最新 release_validations（无 release 时判断验证状态）
    val_by_delivery: dict[str, Mapping[str, Any]] = {}
    rv = release_validations.c
    for vrow in connection.execute(
        select(
            rv.delivery_id,
            rv.state,
            rv.revoked_reason,
            json_text(rv.value_json, "reason_code").label("reason_code"),
        )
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
            bindings = tuple(str(b) for b in (row["binding_ids"] or ()) if isinstance(b, str) and b)
            policy = row["policy_json"] if isinstance(row["policy_json"], Mapping) else {}
            c_kind, c_state, c_reason = _summarize_release_targets(
                delivery_id=did,
                release_id=rid,
                bindings=bindings,
                policy=policy,
                djob=djob,
                todos_by_key=todos_by_key,
                plan_by_rel_binding=plan_by_rel_binding,
                projections=projections,
                mon_by_op=mon_by_op,
                mon_by_rel_binding=mon_by_rel_binding,
            )
            result[did] = (rid, c_kind, c_state, c_reason)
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

    d, t, td = project_deliveries.c, tasks.c, task_declarations.c
    base_from = (
        project_deliveries.outerjoin(
            tasks,
            and_(t.project_id == d.project_id, t.task_id == d.task_id, t.deleted_at.is_(None)),
        )
        .outerjoin(
            task_declarations,
            and_(td.project_id == t.project_id, td.declaration_id == t.declaration_id),
        )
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
            d.policy_json,
            d.created_at,
            t.state.label("task_state"),
            td.declaration_json.label("declaration_json"),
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
        workflow = parse_task_workflow(row["declaration_json"]) if row["task_id"] is not None else None
        policy_release = row["policy_json"].get("release") if isinstance(row["policy_json"], Mapping) else None
        workflow_stages = resolve_delivery_workflow_stages(
            row["origin"],
            workflow,
            policy_release=policy_release,
            binding_ids=bindings,
            include_deploy=True,
        )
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
                workflow=workflow,
                workflow_stages=workflow_stages,
                created_at=row["created_at"],
            )
        )

    last_row = page_rows[-1]
    next_cursor = encode_cursor(last_row["created_at"], last_row["delivery_id"]) if has_more else None
    return DeliveryPage(items=tuple(items), next_cursor=next_cursor, total_count=int(total_count))
