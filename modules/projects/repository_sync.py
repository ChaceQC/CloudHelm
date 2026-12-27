"""在调用方事务内同步仓库变更引起的项目修订号推进。"""

from __future__ import annotations

from sqlalchemy import update
from sqlalchemy.engine import Connection

from database.uow import require_transaction
from modules.projects.tables import projects


def update_project_repository_state_in_uow(
    connection: Connection,
    *,
    project_id: str,
    expected_revision: int,
    new_revision: int,
) -> None:
    """仓库导入、推送配置或推送请求入队时，在同一事务内按原修订号推进项目修订号。"""
    require_transaction(connection)
    connection.execute(
        update(projects)
        .where(projects.c.project_id == project_id, projects.c.revision == expected_revision)
        .values(revision=new_revision)
    )
