"""在调用方事务内更新 Agent 会话、Run 取消状态与工具等待续跑绑定。"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import func, update
from sqlalchemy.engine import Connection

from database.uow import require_transaction
from .operation_tables import agent_operation_waits
from .tables import agent_runs, agent_sessions


def reset_session_continue_rounds_in_uow(connection: Connection, *, session_id: str) -> None:
    """手动启动会话时，在同一事务内将该会话的自动续跑轮次归零。"""
    require_transaction(connection)
    connection.execute(
        update(agent_sessions)
        .where(agent_sessions.c.session_id == session_id)
        .values(auto_continue_rounds=0)
    )


def increment_session_continue_rounds_in_uow(connection: Connection, *, session_id: str) -> None:
    """自动续跑入队成功后，在同一事务内将对应会话的自动续跑计数加 1。"""
    require_transaction(connection)
    connection.execute(
        update(agent_sessions)
        .where(agent_sessions.c.session_id == session_id)
        .values(auto_continue_rounds=agent_sessions.c.auto_continue_rounds + 1)
    )


def reset_task_sessions_continue_rounds_in_uow(connection: Connection, *, task_id: str) -> None:
    """恢复任务时，在同一事务内将该任务下所有未删除会话的自动续跑轮次归零。"""
    require_transaction(connection)
    connection.execute(
        update(agent_sessions)
        .where(
            agent_sessions.c.task_id == task_id,
            agent_sessions.c.deleted_at.is_(None),
        )
        .values(auto_continue_rounds=0)
    )


def soft_delete_task_sessions_in_uow(
    connection: Connection,
    *,
    task_id: str,
    deleted_at: datetime,
) -> None:
    """软删除任务时，在同一事务内标记该任务下所有未删除会话的删除时间。"""
    require_transaction(connection)
    connection.execute(
        update(agent_sessions)
        .where(
            agent_sessions.c.task_id == task_id,
            agent_sessions.c.deleted_at.is_(None),
        )
        .values(deleted_at=deleted_at)
    )


def bind_wait_continuation_run_in_uow(
    connection: Connection,
    *,
    wait_condition_id: str,
    continuation_run_id: str,
) -> None:
    """续跑 Run 入队后，在同一事务内将等待条件与该续跑 Run 关联。"""
    require_transaction(connection)
    connection.execute(
        update(agent_operation_waits)
        .where(agent_operation_waits.c.wait_condition_id == wait_condition_id)
        .values(continuation_run_id=continuation_run_id)
    )


def update_agent_run_analysis_state_in_uow(
    connection: Connection,
    *,
    run_id: str,
    cancel_reason: str,
) -> None:
    """取消部署分析时，在同一事务内为对应 Run 写入取消时间与取消原因。"""
    require_transaction(connection)
    connection.execute(
        update(agent_runs)
        .where(agent_runs.c.run_id == run_id)
        .values(cancel_requested_at=func.clock_timestamp(), cancel_reason=cancel_reason)
    )


def interrupt_queued_run_in_uow(
    connection: Connection,
    *,
    run_id: str,
    session_id: str,
    session_version: int,
    cancel_reason: str,
    run_result: dict,
) -> None:
    """取消尚未启动的排队 Run 时，在同事务内中断该 Run 并将对应会话置为 paused。"""
    require_transaction(connection)
    connection.execute(
        update(agent_runs)
        .where(agent_runs.c.run_id == run_id)
        .values(
            state="interrupted",
            cancel_requested_at=func.coalesce(agent_runs.c.cancel_requested_at, func.clock_timestamp()),
            cancel_reason=cancel_reason,
            result_json=run_result,
        )
    )
    connection.execute(
        update(agent_sessions)
        .where(agent_sessions.c.session_id == session_id)
        .values(version=session_version + 1, state="paused")
    )


def request_active_run_cancel_in_uow(
    connection: Connection,
    *,
    run_id: str,
    cancel_reason: str,
) -> None:
    """对正在执行的 Run 写入持久取消请求标记，不提前释放活跃会话锁。"""
    require_transaction(connection)
    connection.execute(
        update(agent_runs)
        .where(agent_runs.c.run_id == run_id)
        .values(
            cancel_requested_at=func.coalesce(agent_runs.c.cancel_requested_at, func.clock_timestamp()),
            cancel_reason=cancel_reason,
        )
    )
