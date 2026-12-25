"""项目级操作列表与单 ID 直查入口，统一权限校验、快路由与兜底查表。"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from sqlalchemy import func, select

from database.uow import UnitOfWork
from modules.collaboration.errors import TaskBoundaryError
from modules.delivery.deployment_application import delivery_context
from modules.operations.project_operation_collectors import (
    collect_build_operations,
    collect_development_operations,
    collect_github_actions_operations,
    collect_source_operations,
    collect_source_push_operations,
    collect_workspace_operations,
)
from modules.operations.project_operation_details import (
    detail_build,
    detail_development,
    detail_github_actions,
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
    fetch_env_bindings,
    fetch_project_name,
    fetch_task_titles,
    to_utc,
)
from packages.contracts.p1.project_operations import (
    ProjectOperationDetailView,
    ProjectOperationKind,
    ProjectOperationListView,
    ProjectOperationSummary,
)

_LIST_COLLECTORS: dict[ProjectOperationKind, Callable[[Any, CollectorContext, int], list[ProjectOperationSummary]]] = {
    "build": collect_build_operations,
    "workspace": collect_workspace_operations,
    "development": collect_development_operations,
    "source": collect_source_operations,
    "deployment": collect_deployment_operations,
    "source_push": collect_source_push_operations,
    "github_actions": collect_github_actions_operations,
    "restart": collect_restart_operations,
    "backup": collect_backup_operations,
    "restore": collect_restore_operations,
}

_DETAIL_LOADERS: dict[ProjectOperationKind, Callable[[Any, Any, str, str], ProjectOperationDetailView | None]] = {
    "build": detail_build,
    "workspace": detail_workspace,
    "development": detail_development,
    "source": detail_source,
    "deployment": detail_deployment,
    "source_push": detail_source_push,
    "github_actions": detail_github_actions,
    "restart": detail_restart,
    "backup": detail_backup,
    "restore": detail_restore,
}

_ALL_KINDS: tuple[ProjectOperationKind, ...] = tuple(_LIST_COLLECTORS.keys())
_ENV_KINDS = frozenset({"deployment", "restart", "backup", "restore"})
_TASK_OWNER_KINDS = frozenset({"task", "workspace", "development_environment"})
_PREFIX_ORDER: tuple[tuple[str, ProjectOperationKind], ...] = (
    ("build-operation-", "build"),
    ("workspace-dev-env-", "development"),
    ("workspace-", "workspace"),
    ("source-import-", "source"),
    ("deployment-", "deployment"),
    ("plan-", "deployment"),
    ("source-push-", "source_push"),
    ("actions-", "github_actions"),
    ("restart-", "restart"),
    ("backup-", "backup"),
    ("restore-", "restore"),
)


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
    if kind is not None and kind not in _LIST_COLLECTORS:
        raise TaskBoundaryError("operation_kind_invalid", status_code=422)
    with UnitOfWork(engine) as uow:
        delivery_context(uow, actor, project_id, "resource.read")
        db = uow.connection
        now = to_utc(db.scalar(select(func.clock_timestamp())))
        selected_kinds = (kind,) if kind is not None else _ALL_KINDS
        ctx = CollectorContext(
            project_id=project_id,
            project_name=fetch_project_name(db, project_id),
            env_bindings=fetch_env_bindings(db, project_id) if any(k in _ENV_KINDS for k in selected_kinds) else {},
            now=now,
        )
        collected: list[ProjectOperationSummary] = []
        for item_kind in selected_kinds:
            collected.extend(_LIST_COLLECTORS[item_kind](db, ctx, limit))
        collected.sort(key=lambda item: (item.created_at, item.operation_id), reverse=True)
        trimmed = collected[:limit]
        task_ids = [item.task_id for item in trimmed if item.owner_kind in _TASK_OWNER_KINDS and item.task_id]
        titles = fetch_task_titles(db, project_id, task_ids)
        enriched = tuple(
            item.model_copy(update={"owner_name": titles.get(item.task_id)})
            if item.owner_kind in _TASK_OWNER_KINDS and item.task_id in titles
            else item
            for item in trimmed
        )
        return ProjectOperationListView(items=enriched)


def _probe_order(operation_id: str) -> tuple[ProjectOperationKind, ...]:
    preferred = next((kind for prefix, kind in _PREFIX_ORDER if operation_id.startswith(prefix)), None)
    if preferred is None:
        return _ALL_KINDS
    return (preferred, *(kind for kind in _ALL_KINDS if kind != preferred))


def get_project_operation(
    engine,
    actor,
    project_id: str,
    operation_id: str,
) -> ProjectOperationDetailView:
    with UnitOfWork(engine) as uow:
        delivery_context(uow, actor, project_id, "resource.read")
        for kind in _probe_order(operation_id):
            detail = _DETAIL_LOADERS[kind](uow, actor, project_id, operation_id)
            if detail is not None:
                return detail
    raise TaskBoundaryError("operation_not_found", status_code=404)
