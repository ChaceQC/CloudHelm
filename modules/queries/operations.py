"""在当前项目内按索引游标分页查询操作，批量回填所属交付 ID 与领域状态。"""

from __future__ import annotations

from collections.abc import Sequence

from sqlalchemy import and_, func, select

from database.uow import UnitOfWork
from modules.collaboration.errors import TaskBoundaryError
from modules.delivery.deployment_application import delivery_context
from modules.delivery.deployment_tables import deployment_approvals
from modules.execution.operation_index import engineering_operations, read_operation
from modules.identity.actors import AuthoritativeResource
from modules.identity.authorization import authorize_current
from modules.queries._helpers import batch_delivery_ids_by_task, resolve_plan_delivery_ids_batch
from modules.queries.pagination import decode_cursor, desc_cursor_filter, encode_cursor
from modules.queries.project_execution_views import collect_execution, detail_execution
from modules.queries.project_operation_collectors import (
    collect_build_operations,
    collect_check_operations,
    collect_development_operations,
    collect_github_actions_operations,
    collect_release_validation_operations,
    collect_source_operations,
    collect_source_push_operations,
    collect_workspace_operations,
)
from modules.queries.project_operation_details import (
    detail_build,
    detail_check,
    detail_development,
    detail_github_actions,
    detail_release_validation,
    detail_source,
    detail_source_push,
    detail_workspace,
)
from modules.queries.project_operation_ops_collectors import (
    collect_backup_operations,
    collect_deployment_operations,
    collect_restart_operations,
    collect_restore_operations,
)
from modules.queries.project_operation_ops_details import (
    detail_backup,
    detail_deployment,
    detail_restart,
    detail_restore,
)
from modules.queries.project_operation_support import (
    CollectorContext,
    OperationRecords,
    fetch_env_bindings,
    fetch_project_name,
    fetch_task_titles,
    to_utc,
)
from modules.releases.tables import releases
from modules.sync.tables import event_log
from packages.contracts.identity.auth import ResourceScope
from packages.contracts.queries.project_operations import (
    ProjectOperationDetailView,
    ProjectOperationKind,
    ProjectOperationListView,
    ProjectOperationSummary,
)

_EXECUTION_KINDS = {"merge", "preview", "preview_stop", "storage", "runner_warmup"}
_READERS = {
    **{kind: (collect_execution, detail_execution) for kind in _EXECUTION_KINDS},
    "build": (collect_build_operations, detail_build),
    "workspace": (collect_workspace_operations, detail_workspace),
    "development": (collect_development_operations, detail_development),
    "source": (collect_source_operations, detail_source),
    "deployment": (collect_deployment_operations, detail_deployment),
    "source_push": (collect_source_push_operations, detail_source_push),
    "github_actions": (collect_github_actions_operations, detail_github_actions),
    "restart": (collect_restart_operations, detail_restart),
    "backup": (collect_backup_operations, detail_backup),
    "restore": (collect_restore_operations, detail_restore),
    "final_check": (collect_check_operations, detail_check),
    "release_check": (collect_release_validation_operations, detail_release_validation),
}
_ENV_KINDS = {"deployment", "restart", "backup", "restore"}


def _attach_delivery_ids(
    db, project_id: str, items: Sequence[ProjectOperationSummary],
) -> list[ProjectOperationSummary]:
    """批量补齐操作摘要上的 delivery_id，覆盖部署、构建、发布验证及任务关联操作。"""
    if not items:
        return []
    task_ids = [
        item.task_id or (item.owner_id if item.owner_kind == "task" else None)
        for item in items
        if item.delivery_id is None
    ]
    task_deliveries = batch_delivery_ids_by_task(db, project_id, (tid for tid in task_ids if tid))

    deploy_indices: list[int] = []
    deploy_queries: list[tuple[str | None, str | None, str | None]] = []
    build_op_ids: list[str] = []
    for idx, item in enumerate(items):
        if item.delivery_id is not None:
            continue
        if item.kind == "deployment":
            deploy_indices.append(idx)
            op_id = item.operation_id if item.operation_id != item.record_id else None
            deploy_queries.append((item.record_id, op_id, item.object_name))
        elif item.kind == "build":
            build_op_ids.append(item.operation_id)

    deploy_resolved = (
        resolve_plan_delivery_ids_batch(db, project_id, deploy_queries) if deploy_queries else []
    )
    deploy_by_idx = dict(zip(deploy_indices, deploy_resolved, strict=True))

    build_deliveries: dict[str, str] = {}
    if build_op_ids:
        unique_builds = tuple(dict.fromkeys(build_op_ids))
        ev = event_log.c
        build_expr = ev.payload["build_operation_id"].astext
        for op_id, del_id in db.execute(
            select(build_expr, ev.aggregate_id)
            .where(
                ev.project_id == project_id,
                ev.aggregate_kind == "delivery",
                ev.event_type == "delivery.started",
                build_expr.in_(unique_builds),
            )
            .order_by(ev.created_at.desc())
        ):
            if op_id and del_id:
                build_deliveries.setdefault(op_id, del_id)

        missing_builds = tuple(op_id for op_id in unique_builds if op_id not in build_deliveries)
        if missing_builds:
            for op_id, del_id in db.execute(
                select(releases.c.build_operation_id, releases.c.delivery_id)
                .where(
                    releases.c.project_id == project_id,
                    releases.c.build_operation_id.in_(missing_builds),
                    releases.c.delivery_id.is_not(None),
                )
                .order_by(releases.c.created_at.desc())
            ):
                if op_id and del_id:
                    build_deliveries.setdefault(op_id, del_id)

    enriched: list[ProjectOperationSummary] = []
    for idx, item in enumerate(items):
        if item.delivery_id is not None:
            enriched.append(item)
            continue
        resolved = deploy_by_idx.get(idx)
        if not resolved and item.kind == "build":
            resolved = build_deliveries.get(item.operation_id)
        if not resolved:
            tid = item.task_id or (item.owner_id if item.owner_kind == "task" else None)
            if tid:
                resolved = task_deliveries.get(tid)
        enriched.append(item.model_copy(update={"delivery_id": resolved}) if resolved else item)
    return enriched


def _recent_operations(db, project_id: str, kind: ProjectOperationKind | None, limit: int, cursor):
    op, approval = engineering_operations.c, deployment_approvals.c
    # 批准后列表只显示执行操作，原计划 ID 仍能单独查询。
    approved_plan = and_(
        op.kind == "deployment",
        op.operation_id == op.record_id,
        select(1).where(approval.project_id == project_id, approval.plan_id == op.record_id).exists(),
    )
    stmt = select(engineering_operations).where(
        op.project_id == project_id,
        op.kind.in_((kind,) if kind else _READERS.keys()),
        ~approved_plan,
    )
    if cursor is not None:
        stmt = stmt.where(desc_cursor_filter(op.created_at, op.operation_id, cursor))
    return db.execute(
        stmt.order_by(op.created_at.desc(), op.operation_id.desc()).limit(limit + 1)
    ).mappings().all()


def list_project_operations_in_uow(
    uow: UnitOfWork,
    actor,
    project_id: str,
    *,
    limit: int = 25,
    after: str | None = None,
    kind: ProjectOperationKind | None = None,
) -> ProjectOperationListView:
    if type(limit) is not int or not 1 <= limit <= 100:
        raise TaskBoundaryError("operation_limit_invalid", status_code=422)
    if kind is not None and kind not in _READERS:
        raise TaskBoundaryError("operation_kind_invalid", status_code=422)
    cursor = decode_cursor(after) if after is not None else None

    delivery_context(uow, actor, project_id, "resource.read")
    db = uow.connection
    authorize_current(uow, actor, AuthoritativeResource(project_id, "project", project_id), "operation.query")

    fetched = _recent_operations(db, project_id, kind, limit, cursor)
    has_more = len(fetched) > limit
    rows = fetched[:limit]
    if not rows:
        return ProjectOperationListView(items=(), next_cursor=None)

    by_kind: dict[str, OperationRecords] = {}
    for operation in rows:
        key = operation["operation_id"] if operation["kind"] in _EXECUTION_KINDS else operation["record_id"]
        by_kind.setdefault(operation["kind"], {})[key] = operation
    ctx = CollectorContext(
        project_id=project_id,
        project_name=fetch_project_name(db, project_id),
        env_bindings=fetch_env_bindings(db, project_id) if _ENV_KINDS.intersection(by_kind) else {},
        now=to_utc(db.scalar(select(func.clock_timestamp()))),
    )
    items: dict[str, ProjectOperationSummary] = {}
    for item_kind, records in by_kind.items():
        collect, _ = _READERS[item_kind]
        for item in collect(db, ctx, records):
            items[item.operation_id] = item
    titles = fetch_task_titles(db, project_id, (row["owner_id"] for row in rows if row["owner_kind"] == "task"))
    ordered: list[ProjectOperationSummary] = []
    for row in rows:
        item = items.get(row["operation_id"])
        if item is None:
            raise TaskBoundaryError("operation_record_missing")
        if item.owner_kind == "task":
            item = item.model_copy(update={"owner_name": titles.get(item.owner_id)})
        ordered.append(item)

    enriched = _attach_delivery_ids(db, project_id, ordered)
    last_row = rows[-1]
    next_cursor = encode_cursor(last_row["created_at"], last_row["operation_id"]) if has_more else None
    return ProjectOperationListView(items=tuple(enriched), next_cursor=next_cursor)


def get_project_operation_in_uow(
    uow: UnitOfWork,
    actor,
    project_id: str,
    operation_id: str,
) -> ProjectOperationDetailView:
    delivery_context(uow, actor, project_id, "resource.read")
    operation = read_operation(uow.connection, operation_id, project_id=project_id)
    if operation is None or operation["kind"] not in _READERS:
        raise TaskBoundaryError("operation_not_found", status_code=404)
    resource = AuthoritativeResource(
        project_id,
        operation["owner_kind"],
        operation["owner_id"],
        target=ResourceScope(project_id=project_id, resource_kind="operation", resource_id=operation_id),
    )
    authorize_current(uow, actor, resource, "operation.query")
    _, load = _READERS[operation["kind"]]
    detail = load(uow.connection, operation)
    if detail is None:
        raise TaskBoundaryError("operation_record_missing")
    enriched_summary = _attach_delivery_ids(uow.connection, project_id, (detail.summary,))[0]
    if enriched_summary != detail.summary:
        detail = detail.model_copy(update={"summary": enriched_summary})
    return detail


def list_project_operations(
    engine,
    actor,
    project_id: str,
    *,
    limit: int = 25,
    after: str | None = None,
    kind: ProjectOperationKind | None = None,
) -> ProjectOperationListView:
    with UnitOfWork(engine) as uow:
        return list_project_operations_in_uow(uow, actor, project_id, limit=limit, after=after, kind=kind)


def get_project_operation(
    engine,
    actor,
    project_id: str,
    operation_id: str,
) -> ProjectOperationDetailView:
    with UnitOfWork(engine) as uow:
        return get_project_operation_in_uow(uow, actor, project_id, operation_id)
