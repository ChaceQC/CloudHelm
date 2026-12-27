"""工作区域钩子注册：提供人工接管状态与仓库工作区占用检查。"""

from __future__ import annotations

from sqlalchemy import select

from modules.workflow.hooks import register_hook
from modules.workspaces.handoff_gates import has_active_handoff
from modules.workspaces.tables import workspaces


def _has_repository_workspace(connection, project_id: str, repository_id: str, source_revision: str) -> bool:
    return (
        connection.scalar(
            select(workspaces.c.workspace_id)
            .where(
                workspaces.c.project_id == project_id,
                workspaces.c.source_id == repository_id,
                workspaces.c.source_revision == source_revision,
            )
            .limit(1)
        )
        is not None
    )


def register_workspaces_hooks() -> None:
    """注册工作区域对外提供的命名钩子。"""
    register_hook("workspaces.has_active_handoff", has_active_handoff)
    register_hook("workspaces.has_repository_workspace", _has_repository_workspace)
