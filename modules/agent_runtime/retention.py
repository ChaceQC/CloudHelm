"""在调用方事务内按批次清理已结束 Run 的历史日志流分片。"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime

from sqlalchemy import delete, select, tuple_
from sqlalchemy.engine import Connection

from database.uow import require_transaction
from .tables import agent_run_stream_chunks, agent_runs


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
