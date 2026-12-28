"""在调用方事务内按批次清理已结束 Run 的历史日志流分片与工具完整 IO。"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime

from sqlalchemy import delete, select, tuple_
from sqlalchemy.engine import Connection

from database.uow import require_transaction
from .tables import agent_run_stream_chunks, agent_runs, agent_tool_io

__all__ = (
    "prune_agent_run_stream_chunks_in_uow",
    "prune_agent_tool_io_in_uow",
)


def prune_agent_run_stream_chunks_in_uow(
    connection: Connection,
    *,
    cutoff: datetime,
    batch_size: int,
    terminal_states: Sequence[str],
) -> int:
    """删除早于截止时间且所属 Run 已处于终态的一批日志流分片，返回删除行数。"""
    require_transaction(connection)
    c, r = agent_run_stream_chunks.c, agent_runs.c
    target_keys = (
        select(c.run_id, c.seq)
        .join(agent_runs, r.run_id == c.run_id)
        .where(
            c.created_at < cutoff,
            r.state.in_(terminal_states),
        )
        .order_by(c.created_at.asc(), c.run_id.asc(), c.seq.asc())
        .limit(batch_size)
    )
    return connection.execute(
        delete(agent_run_stream_chunks).where(tuple_(c.run_id, c.seq).in_(target_keys))
    ).rowcount


def prune_agent_tool_io_in_uow(
    connection: Connection,
    *,
    cutoff: datetime,
    batch_size: int,
    terminal_states: Sequence[str],
) -> int:
    """删除早于截止时间且所属 Run 已处于终态的一批工具完整 IO 记录，返回删除行数。"""
    require_transaction(connection)
    if batch_size <= 0 or not terminal_states:
        return 0
    io, r = agent_tool_io.c, agent_runs.c
    target_keys = (
        select(io.session_id, io.tool_call_id)
        .join(agent_runs, r.run_id == io.run_id)
        .where(
            io.created_at < cutoff,
            r.state.in_(terminal_states),
        )
        .order_by(io.created_at.asc(), io.session_id.asc(), io.tool_call_id.asc())
        .limit(batch_size)
    )
    return connection.execute(
        delete(agent_tool_io).where(tuple_(io.session_id, io.tool_call_id).in_(target_keys))
    ).rowcount
