"""在调用方事务内按批次清理终态与已归档的实时流分片及工具完整 IO。"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime

from sqlalchemy import delete, func, select, tuple_, update
from sqlalchemy.engine import Connection

from database.uow import require_transaction
from .tables import agent_run_stream_chunks, agent_runs, agent_sessions, agent_tool_io

_ARCHIVED_DELTA_KINDS = ("thinking_delta", "text_delta")

__all__ = (
    "prune_agent_run_stream_chunks_in_uow",
    "prune_archived_delta_stream_chunks_in_uow",
    "prune_agent_tool_io_in_uow",
)


def _advance_stream_retained_from_in_uow(
    connection: Connection,
    deleted_rows: Sequence[tuple[str, int]],
) -> None:
    if not deleted_rows:
        return
    max_by_session: dict[str, int] = {}
    for session_id, session_seq in deleted_rows:
        seq_val = int(session_seq)
        prev = max_by_session.get(session_id)
        if prev is None or seq_val > prev:
            max_by_session[session_id] = seq_val
    for session_id in sorted(max_by_session):
        connection.execute(
            update(agent_sessions)
            .where(agent_sessions.c.session_id == session_id)
            .values(
                stream_retained_from=func.greatest(
                    agent_sessions.c.stream_retained_from,
                    max_by_session[session_id],
                )
            )
        )


def prune_agent_run_stream_chunks_in_uow(
    connection: Connection,
    *,
    cutoff: datetime,
    batch_size: int,
    terminal_states: Sequence[str],
) -> int:
    """删除早于截止时间且所属 Run 已处于终态的一批日志流分片，并推进各会话的 stream_retained_from。"""
    require_transaction(connection)
    if batch_size <= 0 or not terminal_states:
        return 0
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
    deleted = connection.execute(
        delete(agent_run_stream_chunks)
        .where(tuple_(c.run_id, c.seq).in_(target_keys))
        .returning(c.session_id, c.session_seq)
    ).all()
    _advance_stream_retained_from_in_uow(connection, [(str(row[0]), int(row[1])) for row in deleted])
    return len(deleted)


def prune_archived_delta_stream_chunks_in_uow(
    connection: Connection,
    *,
    cutoff: datetime,
    batch_size: int,
) -> int:
    """滚动清理已归档进时间线且超过保留窗口的 thinking_delta/text_delta 旧分片，并推进 stream_retained_from。"""
    require_transaction(connection)
    if batch_size <= 0:
        return 0
    c, s = agent_run_stream_chunks.c, agent_sessions.c
    target_keys = (
        select(c.run_id, c.seq)
        .join(agent_sessions, s.session_id == c.session_id)
        .where(
            c.kind.in_(_ARCHIVED_DELTA_KINDS),
            c.session_seq <= s.archived_stream_seq,
            c.created_at < cutoff,
        )
        .order_by(c.created_at.asc(), c.session_id.asc(), c.session_seq.asc())
        .limit(batch_size)
    )
    deleted = connection.execute(
        delete(agent_run_stream_chunks)
        .where(tuple_(c.run_id, c.seq).in_(target_keys))
        .returning(c.session_id, c.session_seq)
    ).all()
    _advance_stream_retained_from_in_uow(connection, [(str(row[0]), int(row[1])) for row in deleted])
    return len(deleted)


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
