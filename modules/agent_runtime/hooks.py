"""Agent 运行时域钩子注册：为下层工具网关、消息收发和人工测试提供只读查询。"""

from __future__ import annotations

from collections.abc import Sequence

from sqlalchemy import select

from modules.agent_runtime.admission import current_run
from modules.agent_runtime.tables import agent_runs, agent_sessions
from modules.tasks.tables import tasks, work_items
from modules.workflow.hooks import register_hook


def _has_active_task_run(connection, task_id: str) -> bool:
    active = connection.scalar(
        select(agent_runs.c.run_id)
        .join(agent_sessions, agent_sessions.c.session_id == agent_runs.c.session_id)
        .where(
            agent_sessions.c.task_id == task_id,
            agent_runs.c.state.in_(("queued", "running")),
        )
        .limit(1)
    )
    return active is not None


def _read_run_sender_keys(connection, run_ids: Sequence[str]) -> dict[str, str | None]:
    if not run_ids:
        return {}
    sender_expr = agent_runs.c.start_json["context"]["work_item_spec"]["assignment"]["key"].astext
    rows = connection.execute(
        select(agent_runs.c.run_id, sender_expr.label("sender_key")).where(
            agent_runs.c.run_id.in_(tuple(run_ids)),
        )
    ).all()
    return {row.run_id: row.sender_key for row in rows}


def _validate_message_participants(
    connection,
    *,
    task_id: str,
    sender_key: str,
    sender_work_item_id: str,
    sender_session_id: str,
    recipient_key: str,
) -> str | None:
    item, session = work_items.c, agent_sessions.c
    assignment = item.run_requirements_json["assignment"]
    key = assignment["key"].astext
    developer = (
        select(agent_runs.c.run_id)
        .where(
            agent_runs.c.session_id == session.session_id,
            agent_runs.c.start_json["policy"]["role"].astext == "developer",
            agent_runs.c.start_json["context"]["work_item_id"].astext == item.work_item_id,
        )
        .exists()
    )
    rows = connection.execute(
        select(key.label("key"), item.work_item_id, item.owner_session_id)
        .select_from(
            work_items.join(tasks, tasks.c.task_id == item.task_id).join(
                agent_sessions, session.session_id == item.owner_session_id
            )
        )
        .where(
            item.task_id == task_id,
            item.declaration_id == tasks.c.declaration_id,
            session.task_id == task_id,
            session.deleted_at.is_(None),
            developer,
            item.state.not_in(("accepted", "failed", "cancelled")),
            key.in_((sender_key, recipient_key)),
            assignment["transferred_to"].astext.is_(None),
        )
    )
    members = {row.key: row for row in rows}
    source, target = members.get(sender_key), members.get(recipient_key)
    if (
        source is None
        or source.work_item_id != sender_work_item_id
        or source.owner_session_id != sender_session_id
        or target is None
        or target.owner_session_id == sender_session_id
    ):
        return None
    return target.owner_session_id


def _list_peer_developer_keys(connection, *, task_id: str, exclude_session_id: str) -> list[str]:
    item = work_items.c
    key = item.run_requirements_json["assignment"]["key"].astext
    return list(
        connection.scalars(
            select(key)
            .join(agent_sessions, agent_sessions.c.session_id == item.owner_session_id)
            .where(
                item.task_id == task_id,
                item.owner_session_id != exclude_session_id,
                agent_sessions.c.deleted_at.is_(None),
                item.state.not_in(("accepted", "failed", "cancelled")),
                key != "integration",
            )
            .order_by(key)
        ).all()
    )


def register_agent_runtime_hooks() -> None:
    """注册 Agent 运行时域对外提供的命名钩子。"""
    register_hook("agent_runtime.current_run", current_run)
    register_hook("agent_runtime.has_active_task_run", _has_active_task_run)
    register_hook("agent_runtime.read_run_sender_keys", _read_run_sender_keys)
    register_hook("agent_runtime.validate_message_participants", _validate_message_participants)
    register_hook("agent_runtime.list_peer_developer_keys", _list_peer_developer_keys)
