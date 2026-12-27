"""项目域钩子注册：为身份鉴权和初始化流程提供只读查询与建项入口。"""

from __future__ import annotations

from sqlalchemy import select

from modules.projects.bootstrap import create_project
from modules.projects.tables import projects
from modules.workflow.hooks import register_hook


def _read_project_for_auth(connection, project_id: str):
    return connection.execute(
        select(projects).where(projects.c.project_id == project_id)
    ).mappings().one_or_none()


def register_projects_hooks() -> None:
    """注册项目域对外提供的命名钩子。"""
    register_hook("projects.read_project_for_auth", _read_project_for_auth)
    register_hook("projects.create_project", create_project)
