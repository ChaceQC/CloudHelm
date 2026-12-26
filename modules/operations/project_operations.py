"""在当前项目内按索引查询操作，状态和结果由所属模块提供。"""

from __future__ import annotations

from sqlalchemy import and_, func, select

from database.uow import UnitOfWork
from modules.collaboration.errors import TaskBoundaryError
from modules.delivery.deployment_application import delivery_context
from modules.delivery.deployment_tables import deployment_approvals
from modules.execution.operation_index import engineering_operations, read_operation
from modules.identity.actors import AuthoritativeResource
from modules.identity.authorization import authorize_current
from modules.operations.project_execution_views import collect_execution, detail_execution
from modules.operations.project_operation_collectors import (
    collect_build_operations,
    collect_check_operations,
    collect_development_operations,
    collect_github_actions_operations,
    collect_release_validation_operations,
    collect_source_operations,
    collect_source_push_operations,
    collect_workspace_operations,
)
from modules.operations.project_operation_details import (
    detail_build,
    detail_check,
    detail_development,
    detail_github_actions,
    detail_release_validation,
    detail_source,
    detail_source_push,
    detail_workspace,
)
from modules.operations.project_operation_ops_collectors import (
    collect_backup_operations,
    collect_deployment_operations,
    collect_restart_operations,
    collect_restore_operations,
)
from modules.operations.project_operation_ops_details import (
    detail_backup,
    detail_deployment,
    detail_restart,
    detail_restore,
)
from modules.operations.project_operation_support import (
    CollectorContext,
    OperationRecords,
    fetch_env_bindings,
    fetch_project_name,
    fetch_task_titles,
    to_utc,
)
from packages.contracts.identity.auth import ResourceScope
from packages.contracts.queries.project_operations import (
    ProjectOperationDetailView,
    ProjectOperationKind,
    ProjectOperationListView,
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


def _recent_operations(db, project_id, kind, limit):
    op, approval = engineering_operations.c, deployment_approvals.c
    # 批准后列表只显示执行操作，原计划 ID 仍能单独查询。
    approved_plan = and_(
        op.kind == "deployment", op.operation_id == op.record_id,
        select(1).where(approval.project_id == project_id, approval.plan_id == op.record_id).exists(),
    )
    return db.execute(select(engineering_operations).where(
        op.project_id == project_id, op.kind.in_((kind,) if kind else _READERS.keys()), ~approved_plan,
    ).order_by(op.created_at.desc(), op.operation_id.desc()).limit(limit)).mappings().all()


def list_project_operations(
    engine,
    actor,
    project_id: str,
    *,
    limit: int = 50,
    kind: ProjectOperationKind | None = None,
) -> ProjectOperationListView:
    if type(limit) is not int or not 1 <= limit <= 100:
        raise TaskBoundaryError("operation_limit_invalid", status_code=422)
    if kind is not None and kind not in _READERS:
        raise TaskBoundaryError("operation_kind_invalid", status_code=422)
    with UnitOfWork(engine) as uow:
        delivery_context(uow, actor, project_id, "resource.read")
        db = uow.connection
        authorize_current(uow, actor, AuthoritativeResource(project_id, "project", project_id), "operation.query")
        rows = _recent_operations(db, project_id, kind, limit)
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
        items = {}
        for item_kind, records in by_kind.items():
            collect, _ = _READERS[item_kind]
            for item in collect(db, ctx, records):
                items[item.operation_id] = item
        titles = fetch_task_titles(db, project_id, (row["owner_id"] for row in rows if row["owner_kind"] == "task"))
        ordered = []
        for row in rows:
            item = items.get(row["operation_id"])
            if item is None:
                raise TaskBoundaryError("operation_record_missing")
            if item.owner_kind == "task":
                item = item.model_copy(update={"owner_name": titles.get(item.owner_id)})
            ordered.append(item)
        return ProjectOperationListView(items=tuple(ordered))


def get_project_operation(
    engine,
    actor,
    project_id: str,
    operation_id: str,
) -> ProjectOperationDetailView:
    with UnitOfWork(engine) as uow:
        delivery_context(uow, actor, project_id, "resource.read")
        operation = read_operation(uow.connection, operation_id, project_id=project_id)
        if operation is None or operation["kind"] not in _READERS:
            raise TaskBoundaryError("operation_not_found", status_code=404)
        resource = AuthoritativeResource(
            project_id, operation["owner_kind"], operation["owner_id"],
            target=ResourceScope(project_id=project_id, resource_kind="operation", resource_id=operation_id),
        )
        authorize_current(uow, actor, resource, "operation.query")
        _, load = _READERS[operation["kind"]]
        detail = load(uow.connection, operation)
        if detail is None:
            raise TaskBoundaryError("operation_record_missing")
        return detail
