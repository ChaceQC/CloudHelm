"""开发容器与预览域钩子注册：提供工作区活跃开发容器操作检查。"""

from __future__ import annotations

from sqlalchemy import select

from modules.sandboxes.development_queries import pending_development_operations
from modules.sandboxes.development_tables import workspace_development_environment_operations
from modules.workflow.hooks import register_hook


def _has_pending_workspace_dev_operations(connection, task_id: str, workspace_id: str) -> bool:
    pending = {
        fact.operation_ref.object_id
        for fact in pending_development_operations(connection, task_id)
    }
    if not pending:
        return False
    return (
        connection.scalar(
            select(workspace_development_environment_operations.c.operation_id)
            .where(
                workspace_development_environment_operations.c.workspace_id == workspace_id,
                workspace_development_environment_operations.c.operation_id.in_(pending),
            )
            .limit(1)
        )
        is not None
    )


def register_sandboxes_hooks() -> None:
    """注册开发容器与预览域对外提供的命名钩子。"""
    register_hook("sandboxes.has_pending_workspace_dev_operations", _has_pending_workspace_dev_operations)
