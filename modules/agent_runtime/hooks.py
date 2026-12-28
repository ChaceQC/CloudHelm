"""Agent 运行时域钩子注册：为下层工具网关和人工测试提供只读查询。"""

from __future__ import annotations

from sqlalchemy import select

from modules.agent_runtime.admission import current_run
from modules.agent_runtime.tables import agent_runs, agent_sessions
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


def register_agent_runtime_hooks() -> None:
    """注册 Agent 运行时域对外提供的命名钩子。"""
    register_hook("agent_runtime.current_run", current_run)
    register_hook("agent_runtime.has_active_task_run", _has_active_task_run)
