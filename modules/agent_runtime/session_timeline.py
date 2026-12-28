"""会话级对话时间线、脱敏工具 IO 查询与跨 Run 连续 SSE 增量读取。"""

from __future__ import annotations

import asyncio
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from types import TracebackType
from typing import Any, Self

from sqlalchemy import and_, case, func, or_, select, update
from sqlalchemy.engine import Connection

from database.notifications import AGENT_INPUTS_CHANNEL, AGENT_STREAM_CHANNEL
from database.uow import UnitOfWork, require_transaction
from modules.common.errors import TaskBoundaryError
from modules.identity.actors import validate_actor
from modules.identity.authorization import authorize_current
from modules.tasks.guards import read_task, task_resource
from packages.contracts.agent.sessions import (
    AgentSessionStreamFrame,
    AgentSessionStreamStatus,
    AgentSessionTimelinePage,
    AgentSessionTurnItem,
    AgentToolIoView,
)
from .session_inputs import list_pending_inputs_in_uow
from .stream_store import (
    MAX_STREAM_CHUNKS,
    STREAM_READ_BATCH_LIMIT,
    _build_session_status_metrics,
    _build_stream_frame,
)
from .tables import agent_run_stream_chunks, agent_runs, agent_session_turns, agent_sessions, agent_tool_io

SESSION_STREAM_MAX_CURSOR = 9_007_199_254_740_991

_MAX_TIMELINE_LIMIT = 256
_MAX_TOOL_DURATION_MS = 86_400_000
_RUN_QUERY_CHUNK_SIZE = 128
_ACTIVE_RUN_STATES = frozenset({"queued", "running"})
_TERMINAL_TASK_STATES = frozenset({"completed", "cancelled"})

__all__ = (
    "SESSION_STREAM_MAX_CURSOR",
    "AgentSessionStreamBatch",
    "SessionStreamSubscription",
    "pause_session_in_uow",
    "read_session_timeline",
    "read_session_tool_io",
    "read_session_stream_batch",
)


@dataclass(frozen=True, slots=True)
class AgentSessionStreamBatch:
    """单次会话级流增量读取结果，附带所属项目与会话终态判定。"""

    status: AgentSessionStreamStatus
    chunks: tuple[AgentSessionStreamFrame, ...]
    project_id: str
    session_terminal: bool


def _as_utc(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.astimezone(UTC)
    return value


def _validate_cursor(after: int) -> None:
    if type(after) is not int or after < 0 or after > SESSION_STREAM_MAX_CURSOR:
        raise TaskBoundaryError("request_schema_invalid", status_code=422)


def _authorize_session_read_in_uow(
    uow: UnitOfWork,
    actor,
    task_id: str,
    session_id: str,
) -> tuple[Mapping[str, Any], Mapping[str, Any]]:
    task = read_task(uow.connection, task_id, for_update=False)
    resource = task_resource(task)
    authorize_current(uow, actor, resource, "resource.read")
    authorize_current(uow, actor, resource, "operation.query")
    session = uow.connection.execute(
        select(
            agent_sessions.c.session_id,
            agent_sessions.c.state,
            agent_sessions.c.last_context_tokens,
            agent_sessions.c.last_context_window_tokens,
            agent_sessions.c.last_output_tps,
        )
        .where(
            agent_sessions.c.session_id == session_id,
            agent_sessions.c.task_id == task_id,
            agent_sessions.c.deleted_at.is_(None),
        )
    ).mappings().one_or_none()
    if session is None:
        raise TaskBoundaryError("agent_session_not_found", status_code=404)
    return task, session


def pause_session_in_uow(connection: Connection, *, session_id: str) -> None:
    """在调用方事务内将指定会话置为 paused 并刷新最近活跃时间。"""
    require_transaction(connection)
    connection.execute(
        update(agent_sessions)
        .where(agent_sessions.c.session_id == session_id)
        .values(state="paused", last_activity_at=func.clock_timestamp())
    )


def read_session_timeline(
    engine,
    actor,
    task_id: str,
    session_id: str,
    *,
    after: int = 0,
    limit: int = 100,
) -> AgentSessionTimelinePage:
    """按 turn_seq 游标分页读取会话对话时间线与当前待消费输入队列。"""
    validate_actor(actor)
    _validate_cursor(after)
    if type(limit) is not int or limit < 1 or limit > _MAX_TIMELINE_LIMIT:
        raise TaskBoundaryError("request_schema_invalid", status_code=422)

    with UnitOfWork(engine) as uow:
        _authorize_session_read_in_uow(uow, actor, task_id, session_id)
        rows = uow.connection.execute(
            select(
                agent_session_turns.c.session_id,
                agent_session_turns.c.turn_seq,
                agent_session_turns.c.run_id,
                agent_session_turns.c.kind,
                agent_session_turns.c.input_id,
                agent_session_turns.c.tool_call_id,
                agent_session_turns.c.child_session_id,
                agent_session_turns.c.payload_json,
                agent_session_turns.c.created_at,
            )
            .where(
                agent_session_turns.c.session_id == session_id,
                agent_session_turns.c.turn_seq > after,
            )
            .order_by(agent_session_turns.c.turn_seq.asc())
            .limit(limit + 1)
        ).mappings().all()
        pending_inputs = list_pending_inputs_in_uow(uow.connection, session_id)

    has_more = len(rows) > limit
    page_rows = rows[:limit]
    items = tuple(
        AgentSessionTurnItem(
            session_id=row["session_id"],
            turn_seq=int(row["turn_seq"]),
            run_id=row["run_id"],
            kind=row["kind"],
            input_id=row["input_id"],
            tool_call_id=row["tool_call_id"],
            child_session_id=row["child_session_id"],
            payload=row["payload_json"] if isinstance(row["payload_json"], dict) else {},
            created_at=_as_utc(row["created_at"]),
        )
        for row in page_rows
    )
    next_cursor = items[-1].turn_seq if has_more and items else None
    return AgentSessionTimelinePage(
        session_id=session_id,
        task_id=task_id,
        items=items,
        pending_inputs=pending_inputs,
        next_cursor=next_cursor,
        has_more=has_more,
    )


def read_session_tool_io(
    engine,
    actor,
    task_id: str,
    session_id: str,
    tool_call_id: str,
) -> AgentToolIoView:
    """读取单次工具调用脱敏后的完整入参与输出详情。"""
    validate_actor(actor)
    with UnitOfWork(engine) as uow:
        _authorize_session_read_in_uow(uow, actor, task_id, session_id)
        row = uow.connection.execute(
            select(
                agent_tool_io.c.session_id,
                agent_tool_io.c.run_id,
                agent_tool_io.c.tool_call_id,
                agent_tool_io.c.tool_name,
                agent_tool_io.c.action,
                agent_tool_io.c.display_kind,
                agent_tool_io.c.arguments_json,
                agent_tool_io.c.output_json,
                agent_tool_io.c.ok,
                agent_tool_io.c.duration_ms,
                agent_tool_io.c.truncated,
                agent_tool_io.c.created_at,
                agent_tool_io.c.finished_at,
            )
            .where(
                agent_tool_io.c.session_id == session_id,
                agent_tool_io.c.tool_call_id == tool_call_id,
            )
        ).mappings().one_or_none()
        if row is None:
            raise TaskBoundaryError("agent_tool_io_not_found", status_code=404)

    raw_duration = row["duration_ms"]
    duration_ms = (
        min(raw_duration, _MAX_TOOL_DURATION_MS)
        if type(raw_duration) is int and raw_duration >= 0
        else None
    )
    return AgentToolIoView(
        session_id=row["session_id"],
        run_id=row["run_id"],
        tool_call_id=row["tool_call_id"],
        tool_name=row["tool_name"],
        action=row["action"],
        display_kind=row["display_kind"],
        arguments=row["arguments_json"] if isinstance(row["arguments_json"], dict) else {},
        output=row["output_json"],
        ok=row["ok"] if isinstance(row["ok"], bool) else None,
        duration_ms=duration_ms,
        truncated=bool(row["truncated"]),
        created_at=_as_utc(row["created_at"]),
        finished_at=_as_utc(row["finished_at"]) if row["finished_at"] is not None else None,
    )


def _query_cross_run_chunks(
    connection: Connection,
    runs: Sequence[Mapping[str, Any]],
    *,
    after: int,
) -> list[tuple[int, str, Mapping[str, Any]]]:
    start_run_index = after // MAX_STREAM_CHUNKS
    boundary_seq = after % MAX_STREAM_CHUNKS
    candidate_runs = [(idx, row["run_id"]) for idx, row in enumerate(runs) if idx >= start_run_index]
    if not candidate_runs:
        return []

    remaining = STREAM_READ_BATCH_LIMIT
    collected: list[tuple[int, str, Mapping[str, Any]]] = []
    for offset in range(0, len(candidate_runs), _RUN_QUERY_CHUNK_SIZE):
        if remaining <= 0:
            break
        group = candidate_runs[offset : offset + _RUN_QUERY_CHUNK_SIZE]
        index_by_run = {run_id: idx for idx, run_id in group}
        conditions = []
        later_run_ids: list[str] = []
        for idx, run_id in group:
            if idx == start_run_index:
                conditions.append(
                    and_(
                        agent_run_stream_chunks.c.run_id == run_id,
                        agent_run_stream_chunks.c.seq > boundary_seq,
                    )
                )
            else:
                later_run_ids.append(run_id)
        if later_run_ids:
            conditions.append(
                and_(
                    agent_run_stream_chunks.c.run_id.in_(later_run_ids),
                    agent_run_stream_chunks.c.seq > 0,
                )
            )
        order_expr = case(index_by_run, value=agent_run_stream_chunks.c.run_id)
        rows = connection.execute(
            select(
                agent_run_stream_chunks.c.run_id,
                agent_run_stream_chunks.c.seq,
                agent_run_stream_chunks.c.kind,
                agent_run_stream_chunks.c.payload_json,
                agent_run_stream_chunks.c.created_at,
            )
            .where(or_(*conditions) if len(conditions) > 1 else conditions[0])
            .order_by(order_expr.asc(), agent_run_stream_chunks.c.seq.asc())
            .limit(remaining)
        ).mappings().all()
        for row in rows:
            run_id = row["run_id"]
            collected.append((index_by_run[run_id], run_id, row))
        remaining -= len(rows)
    return collected


def read_session_stream_batch(
    engine,
    actor,
    task_id: str,
    session_id: str,
    *,
    after: int = 0,
) -> AgentSessionStreamBatch:
    """在单次短事务内跨 Run 按单调会话游标增量读取实时帧、状态与待发输入。"""
    validate_actor(actor)
    _validate_cursor(after)
    with UnitOfWork(engine) as uow:
        task, session = _authorize_session_read_in_uow(uow, actor, task_id, session_id)
        project_id = task["project_id"]
        task_state = task["state"]
        session_state = session["state"]
        metrics = _build_session_status_metrics(
            session["last_context_tokens"],
            session["last_context_window_tokens"],
            session["last_output_tps"],
        )
        runs = uow.connection.execute(
            select(
                agent_runs.c.run_id,
                agent_runs.c.state,
                agent_runs.c.request_count,
                agent_runs.c.created_at,
            )
            .where(agent_runs.c.session_id == session_id)
            .order_by(agent_runs.c.created_at.asc(), agent_runs.c.run_id.asc())
        ).mappings().all()
        chunk_rows = _query_cross_run_chunks(uow.connection, runs, after=after)
        pending_inputs = list_pending_inputs_in_uow(uow.connection, session_id)

    frames = tuple(
        _build_stream_frame(
            session_id,
            run_id,
            {
                "seq": run_index * MAX_STREAM_CHUNKS + int(row["seq"]),
                "kind": row["kind"],
                "payload_json": row["payload_json"],
                "created_at": _as_utc(row["created_at"]),
            },
        )
        for run_index, run_id, row in chunk_rows
    )
    active_run = next((row for row in reversed(runs) if row["state"] in _ACTIVE_RUN_STATES), None)
    current_run = active_run if active_run is not None else (runs[-1] if runs else None)
    cursor = frames[-1].seq if frames else after
    status = AgentSessionStreamStatus(
        session_id=session_id,
        run_id=current_run["run_id"] if current_run is not None else None,
        state=session_state,
        request_count=int(current_run["request_count"]) if current_run is not None else 0,
        cursor=cursor,
        pending_input_count=len(pending_inputs),
        pending_inputs=pending_inputs,
        metrics=metrics,
    )
    session_terminal = (
        active_run is None
        and (session_state == "completed" or task_state in _TERMINAL_TASK_STATES)
        and len(frames) < STREAM_READ_BATCH_LIMIT
    )
    return AgentSessionStreamBatch(
        status=status,
        chunks=frames,
        project_id=project_id,
        session_terminal=session_terminal,
    )


class SessionStreamSubscription:
    """同时订阅会话输出流与输入队列两个通知频道，先到先醒并统一释放资源。"""

    def __init__(self, notifier, session_id: str) -> None:
        initial_keys = (session_id, "auth:*")
        self._stream_sub = notifier.subscribe(AGENT_STREAM_CHANNEL, initial_keys)
        try:
            self._inputs_sub = notifier.subscribe(AGENT_INPUTS_CHANNEL, initial_keys)
        except BaseException:
            self._stream_sub.close()
            raise

    def version(self) -> tuple[int, int]:
        return (self._stream_sub.version, self._inputs_sub.version)

    def add_keys(self, keys: Iterable[str]) -> None:
        key_tuple = tuple(keys)
        if not key_tuple:
            return
        self._stream_sub.add_keys(key_tuple)
        self._inputs_sub.add_keys(key_tuple)

    async def wait_since(self, seen_versions: tuple[int, int], timeout: float) -> bool:
        stream_seen, inputs_seen = seen_versions
        if self.version() != seen_versions:
            return True
        if timeout <= 0:
            return False
        stream_task = asyncio.create_task(self._stream_sub.wait_since(stream_seen, timeout))
        inputs_task = asyncio.create_task(self._inputs_sub.wait_since(inputs_seen, timeout))
        pending: set[asyncio.Task[bool]] = {stream_task, inputs_task}
        try:
            done, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
            notified = any(task.result() for task in done)
            return notified or self.version() != seen_versions
        finally:
            for task in pending:
                task.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)

    def close(self) -> None:
        try:
            self._stream_sub.close()
        finally:
            self._inputs_sub.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()
