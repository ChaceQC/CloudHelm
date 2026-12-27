"""发布域钩子注册：为项目、构建、推送和协作域提供发布归属与推进回调。"""

from __future__ import annotations

from sqlalchemy import select

from modules.releases.requests import (
    notify_delivery_after_build_in_uow,
    record_development_result,
    resume_after_push_in_uow,
)
from modules.releases.tables import releases
from modules.workflow.hooks import register_hook


def _list_task_release_ids(connection, project_id: str, task_id: str) -> list[str]:
    return list(
        connection.scalars(
            select(releases.c.release_id)
            .where(
                releases.c.project_id == project_id,
                releases.c.task_id == task_id,
            )
            .order_by(releases.c.created_at.desc(), releases.c.release_id.desc())
            .limit(8)
        ).all()
    )


def _read_release_delivery_owner(connection, release_id: str) -> tuple[str | None, str | None] | None:
    rel = connection.execute(
        select(releases.c.delivery_id, releases.c.task_id).where(
            releases.c.release_id == release_id,
        )
    ).one_or_none()
    if rel is None:
        return None
    return rel.delivery_id, rel.task_id


def register_releases_hooks() -> None:
    """注册发布域对外提供的命名钩子。"""
    register_hook("releases.list_task_release_ids", _list_task_release_ids)
    register_hook("releases.notify_delivery_after_build_in_uow", notify_delivery_after_build_in_uow)
    register_hook("releases.read_release_delivery_owner", _read_release_delivery_owner)
    register_hook("releases.record_development_result", record_development_result)
    register_hook("releases.resume_after_push_in_uow", resume_after_push_in_uow)
