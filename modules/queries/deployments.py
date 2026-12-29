"""项目部署计划分页列表查询：全状态 SQL 下推、索引游标分页与本页批量投影。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from sqlalchemy import DateTime, and_, case, func, or_, select

from database.json_access import json_int, json_path, json_text
from database.uow import UnitOfWork
from modules.common.errors import TaskBoundaryError
from modules.tasks.tables import task_declarations, tasks
from modules.delivery.deployment_queries import project_deployments_batch
from modules.delivery.deployment_store import (
    approval_operation_id,
    plan_binding_id,
    plan_config_revision_id,
    plan_release_id,
)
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
_STEP_DEPENDENT_STATUSES = frozenset({
    "awaiting_remote_agent",
    "execution_registered",
    "needs_reconciliation",
    "failed_known",
    "partially_applied",
    "succeeded",
})


def _project_batch_plans(
    connection, project_id: str, rows: Sequence[Mapping[str, Any]],
) -> list[DeploymentPlanSummary]:
    if not rows:
        return []

    projections = project_deployments_batch(connection, project_id, rows)
    release_ids = tuple(dict.fromkeys(r["release_id"] for r in rows if r["release_id"]))
    release_task_titles: dict[str, str] = {}
    if release_ids:
        rel, t, td = releases.c, tasks.c, task_declarations.c
        for rrow in connection.execute(
            select(rel.release_id, func.coalesce(t.display_title, json_text(td.declaration_json, "title")).label("title"))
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
        plan_id = row["plan_id"]
        approved = row["approved_plan_id"] is not None
        proj = projections[plan_id]
        step_reason = next(
            (
                item.reason_code
                for item in proj.step_results.values()
                if item.status in {"failed_known", "unknown"} and item.reason_code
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
                plan_id=plan_id,
                object_id=plan_id,
                digest=row["digest"],
                binding_id=row["binding_id"],
                environment_id=row["env_environment_id"] or row["plan_env_id"],
                target_id=row["target_id"],
                release_id=row["release_id"],
                delivery_id=row["plan_delivery_id"] or resolved_deliveries[idx],
                config_revision_id=row["config_revision_id"],
                operation_id=row["operation_id"],
                status=proj.execution_status,
                cancellation_status=proj.cancellation_status,
                approved=approved,
                approval_source=approval_source,
                preauthorization_revision=preauth_rev,
                reason_code=step_reason,
                task_title=release_task_titles.get(row["release_id"]),
                created_at=row["created_at"],
            )
        )
    return summaries


def _base_plan_select(project_id: str, binding_id: str | None):
    dp, da = deployment_plans.c, deployment_approvals.c
    er, dc, rc, eb = (
        environment_revisions.c,
        deployment_closeouts.c,
        remote_closeouts.c,
        environment_bindings.c,
    )
    approval_op = approval_operation_id()
    binding_col = plan_binding_id()
    base_from = (
        deployment_plans
        .outerjoin(deployment_approvals, and_(da.project_id == dp.project_id, da.plan_id == dp.plan_id))
        .outerjoin(environment_revisions, and_(er.plan_id == dp.plan_id, er.operation_id == approval_op))
        .outerjoin(deployment_closeouts, and_(dc.project_id == dp.project_id, dc.operation_id == approval_op))
        .outerjoin(remote_closeouts, rc.id == approval_op)
        .outerjoin(environment_bindings, and_(eb.project_id == dp.project_id, eb.binding_id == binding_col))
    )
    filters = [dp.project_id == project_id]
    if binding_id is not None:
        filters.append(binding_col == binding_id)
    columns = (
        dp.plan_id,
        dp.digest,
        dp.created_at,
        dp.delivery_id.label("plan_delivery_id"),
        binding_col.label("binding_id"),
        eb.environment_id.label("env_environment_id"),
        eb.active_operation_id.label("active_operation_id"),
        json_text(dp.value_json, "binding", "environment_id").label("plan_env_id"),
        json_text(dp.value_json, "binding", "target_id").label("target_id"),
        plan_release_id().label("release_id"),
        plan_config_revision_id().label("config_revision_id"),
        json_path(dp.value_json, "steps").label("steps_json"),
        da.plan_id.label("approved_plan_id"),
        approval_op.label("operation_id"),
        json_int(da.value_json, "preauthorization_revision").label("preauthorization_revision"),
        er.environment_revision.label("env_revision"),
        dc.created_at.label("closed_at"),
        rc.id.label("remote_closeout_id"),
    )
    return base_from, filters, columns


def _status_filter_clause(project_id: str, status: str):
    """构造与内存投影完全等价的 SQL 状态过滤谓词，覆盖全部 11 种状态。"""
    dp, da = deployment_plans.c, deployment_approvals.c
    er, dc, rc, eb = (
        environment_revisions.c,
        deployment_closeouts.c,
        remote_closeouts.c,
        environment_bindings.c,
    )
    approval_op = approval_operation_id()

    if status == "approval_pending":
        return da.plan_id.is_(None)
    if status == "closed_retained":
        return and_(da.plan_id.is_not(None), er.environment_revision.is_not(None), dc.created_at.is_not(None))
    if status == "closeout_pending":
        return and_(
            da.plan_id.is_not(None),
            er.environment_revision.is_not(None),
            dc.created_at.is_(None),
            rc.id.is_not(None),
        )

    if status in _CANCEL_STATUSES:
        ev = event_log.c
        cancel_req_exists = (
            select(1)
            .where(
                ev.project_id == dp.project_id,
                ev.aggregate_kind == "deployment",
                ev.aggregate_id == approval_op,
                ev.event_type == "deployment.cancel_requested",
                json_text(ev.payload, "status") == "cancel_requested",
            )
            .correlate(deployment_plans, deployment_approvals)
            .exists()
        )
        cancel_stopped_exists = (
            select(1)
            .where(
                ev.project_id == dp.project_id,
                ev.aggregate_kind == "deployment",
                ev.aggregate_id == approval_op,
                ev.event_type == "deployment.cancel_requested",
                json_text(ev.payload, "status") == "stopped",
            )
            .correlate(deployment_plans, deployment_approvals)
            .exists()
        )
        stop_ev_exists = (
            select(1)
            .where(
                ev.project_id == dp.project_id,
                ev.aggregate_kind == "deployment",
                ev.aggregate_id == approval_op,
                ev.event_type == "deployment.stopped",
            )
            .correlate(deployment_plans, deployment_approvals)
            .exists()
        )
        if status == "cancel_requested":
            return and_(
                da.plan_id.is_not(None),
                cancel_req_exists,
                ~stop_ev_exists,
                rc.id.is_(None),
            )
        return and_(
            da.plan_id.is_not(None),
            or_(
                cancel_stopped_exists,
                and_(cancel_req_exists, or_(stop_ev_exists, rc.id.is_not(None))),
            ),
        )

    # 其余 6 种执行态需要按 (operation_id, step_id) 终态优先归并 delivery_remote_results
    rr = remote_results.c
    rr_status = json_text(rr.value_json, "status")
    rr_obs_at = json_text(rr.value_json, "observed_at").cast(DateTime(timezone=True))
    step_rank = case(
        (rr_status.in_(("succeeded", "failed_known")), 0),
        (rr_status == "unknown", 1),
        else_=2,
    )
    project_ops = select(approval_operation_id()).where(da.project_id == project_id)
    latest_steps = (
        select(
            rr.operation_id.label("operation_id"),
            rr.step_id.label("step_id"),
            rr_status.label("status"),
        )
        .where(rr.operation_id.in_(project_ops), rr.step_id.is_not(None))
        .distinct(rr.operation_id, rr.step_id)
        .order_by(rr.operation_id, rr.step_id, step_rank.asc(), rr_obs_at.asc().nullsfirst())
        .cte("deployment_latest_steps")
    )

    has_unknown = (
        select(1)
        .where(latest_steps.c.operation_id == approval_op, latest_steps.c.status == "unknown")
        .correlate(deployment_approvals)
        .exists()
    )
    svc_update_failed = (
        select(1)
        .where(
            latest_steps.c.operation_id == approval_op,
            latest_steps.c.step_id == "service_update",
            latest_steps.c.status == "failed_known",
        )
        .correlate(deployment_approvals)
        .exists()
    )
    has_failed = (
        select(1)
        .where(latest_steps.c.operation_id == approval_op, latest_steps.c.status == "failed_known")
        .correlate(deployment_approvals)
        .exists()
    )

    plan_steps = (
        func.jsonb_array_elements(json_path(dp.value_json, "steps"))
        .table_valued("value")
        .render_derived(name="plan_step")
    )
    step_id_expr = plan_steps.c.value.op("->>")("step_id")
    has_any_step = (
        select(1)
        .select_from(plan_steps)
        .where(step_id_expr.is_not(None), step_id_expr != "")
        .correlate(deployment_plans)
        .exists()
    )
    missing_succeeded_step = (
        select(1)
        .select_from(plan_steps)
        .where(
            step_id_expr.is_not(None),
            step_id_expr != "",
            ~select(1)
            .where(
                latest_steps.c.operation_id == approval_op,
                latest_steps.c.step_id == step_id_expr,
                latest_steps.c.status == "succeeded",
            )
            .correlate(deployment_approvals, plan_steps)
            .exists(),
        )
        .correlate(deployment_plans, deployment_approvals)
        .exists()
    )
    all_steps_succeeded = and_(has_any_step, ~missing_succeeded_step)

    computed_status = case(
        (da.plan_id.is_(None), "approval_pending"),
        (er.environment_revision.is_(None), "awaiting_remote_agent"),
        (dc.created_at.is_not(None), "closed_retained"),
        (rc.id.is_not(None), "closeout_pending"),
        (has_unknown, "needs_reconciliation"),
        (svc_update_failed, "partially_applied"),
        (has_failed, "failed_known"),
        (all_steps_succeeded, "succeeded"),
        (and_(eb.active_operation_id.is_not(None), eb.active_operation_id == approval_op), "execution_registered"),
        else_="awaiting_remote_agent",
    )
    return and_(da.plan_id.is_not(None), computed_status == status)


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
    """按创建时间降序游标分页返回部署计划摘要，全部 11 种状态过滤均在 SQL 层完成。"""
    limit = validate_page_limit(limit)
    cursor = decode_cursor(after) if after is not None else None
    if status is not None and status not in (_EXECUTION_STATUSES | _CANCEL_STATUSES):
        raise TaskBoundaryError("invalid_deployment_status", status_code=422)

    get_project(uow, actor, project_id)
    connection = uow.connection
    dp = deployment_plans.c
    base_from, filters, columns = _base_plan_select(project_id, binding_id)
    if status is not None:
        filters.append(_status_filter_clause(project_id, status))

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
