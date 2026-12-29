"""会话级对话时间线（正序/倒序/尾部）、脱敏工具 IO 查询与单调会话游标 SSE 增量读取。"""

from __future__ import annotations

import asyncio
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from types import TracebackType
from typing import Any, Self

from sqlalchemy import case, func, select, update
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
from .billing_totals import read_session_token_totals
from .session_inputs import list_pending_inputs_in_uow
from .stream_store import (
    STREAM_READ_BATCH_LIMIT,
    _build_stream_frame,
    build_session_metrics_from_row,
)
from .tables import agent_run_stream_chunks, agent_runs, agent_session_turns, agent_sessions, agent_tool_io

SESSION_STREAM_MAX_CURSOR = 9_007_199_254_740_991

_MAX_TIMELINE_LIMIT = 256
_MAX_TOOL_DURATION_MS = 86_400_000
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
    """单次会话级流增量读取结果，附带所属项目、终态判定与游标过期重置信号。"""

    status: AgentSessionStreamStatus
    chunks: tuple[AgentSessionStreamFrame, ...]
    project_id: str
    session_terminal: bool
    reset_required: bool = False


def _as_utc(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.astimezone(UTC)
    return value


def _validate_cursor(value: int, *, minimum: int = 0) -> None:
    if type(value) is not int or value < minimum or value > SESSION_STREAM_MAX_CURSOR:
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
    s = agent_sessions.c
    session = uow.connection.execute(
        select(
            s.session_id,
            s.state,
            s.last_context_tokens,
            s.last_context_window_tokens,
            s.last_output_tps,
            s.last_stream_seq,
            s.archived_stream_seq,
            s.stream_retained_from,
            s.last_input_tokens,
            s.last_cached_input_tokens,
            s.last_cache_write_tokens,
            s.last_output_tokens,
            s.last_ttft_ms,
            s.last_generation_ms,
        )
        .where(
            s.session_id == session_id,
            s.task_id == task_id,
            s.deleted_at.is_(None),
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


def _row_to_turn_item(row: Mapping[str, Any]) -> AgentSessionTurnItem:
    return AgentSessionTurnItem(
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


def _select_turn_columns():
    t = agent_session_turns.c
    return select(
        t.session_id,
        t.turn_seq,
        t.run_id,
        t.kind,
        t.input_id,
        t.tool_call_id,
        t.child_session_id,
        t.payload_json,
        t.created_at,
    )


def read_session_timeline(
    engine,
    actor,
    task_id: str,
    session_id: str,
    *,
    after: int | None = None,
    before: int | None = None,
    tail: bool = False,
    limit: int = 100,
) -> AgentSessionTimelinePage:
    """按正序（after）、倒序翻旧（before）或尾部最新页（tail）读取时间线、待发输入与流衔接水位。"""
    validate_actor(actor)
    if not isinstance(tail, bool):
        raise TaskBoundaryError("request_schema_invalid", status_code=422)
    if after is not None:
        _validate_cursor(after, minimum=0)
    if before is not None:
        _validate_cursor(before, minimum=1)
    if after is not None and before is not None:
        raise TaskBoundaryError("request_schema_invalid", status_code=422)
    if tail and (after is not None or before is not None):
        raise TaskBoundaryError("request_schema_invalid", status_code=422)
    if type(limit) is not int or limit < 1 or limit > _MAX_TIMELINE_LIMIT:
        raise TaskBoundaryError("request_schema_invalid", status_code=422)

    t = agent_session_turns.c
    with UnitOfWork(engine) as uow:
        _, session = _authorize_session_read_in_uow(uow, actor, task_id, session_id)
        latest_turn_seq = int(
            uow.connection.scalar(
                select(func.coalesce(func.max(t.turn_seq), 0)).where(t.session_id == session_id)
            )
            or 0
        )
        has_active_run = (
            uow.connection.scalar(
                select(agent_runs.c.run_id)
                .where(
                    agent_runs.c.session_id == session_id,
                    agent_runs.c.state.in_(tuple(_ACTIVE_RUN_STATES)),
                )
                .limit(1)
            )
            is not None
        )
        stream_cursor = (
            int(session["archived_stream_seq"] or 0)
            if has_active_run
            else int(session["last_stream_seq"] or 0)
        )
        pending_inputs = list_pending_inputs_in_uow(uow.connection, session_id)

        if tail or before is not None:
            query = _select_turn_columns().where(t.session_id == session_id)
            if before is not None:
                query = query.where(t.turn_seq < before)
            rows = uow.connection.execute(
                query.order_by(t.turn_seq.desc()).limit(limit + 1)
            ).mappings().all()
            has_older = len(rows) > limit
            page_rows = list(reversed(rows[:limit]))
            items = tuple(_row_to_turn_item(row) for row in page_rows)
            prev_cursor = items[0].turn_seq if has_older and items else None
            if tail:
                has_more = False
                next_cursor = None
            else:
                has_more = bool(items) and items[-1].turn_seq < latest_turn_seq
                next_cursor = items[-1].turn_seq if has_more and items else None
        else:
            effective_after = after if after is not None else 0
            rows = uow.connection.execute(
                _select_turn_columns()
                .where(t.session_id == session_id, t.turn_seq > effective_after)
                .order_by(t.turn_seq.asc())
                .limit(limit + 1)
            ).mappings().all()
            has_more = len(rows) > limit
            page_rows = rows[:limit]
            items = tuple(_row_to_turn_item(row) for row in page_rows)
            next_cursor = items[-1].turn_seq if has_more and items else None
            if effective_after > 0 and items:
                older_exists = (
                    uow.connection.scalar(
                        select(t.turn_seq)
                        .where(t.session_id == session_id, t.turn_seq < items[0].turn_seq)
                        .limit(1)
                    )
                    is not None
                )
                has_older = older_exists
                prev_cursor = items[0].turn_seq if older_exists else None
            else:
                has_older = False
                prev_cursor = None

    return AgentSessionTimelinePage(
        session_id=session_id,
        task_id=task_id,
        items=items,
        pending_inputs=pending_inputs,
        next_cursor=next_cursor,
        has_more=has_more,
        prev_cursor=prev_cursor,
        has_older=has_older,
        latest_turn_seq=latest_turn_seq,
        stream_cursor=stream_cursor,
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


def _read_current_session_run_in_uow(connection: Connection, session_id: str) -> Mapping[str, Any] | None:
    r = agent_runs.c
    active_priority = case((r.state.in_(tuple(_ACTIVE_RUN_STATES)), 0), else_=1)
    return connection.execute(
        select(r.run_id, r.state, r.request_count)
        .where(r.session_id == session_id)
        .order_by(active_priority.asc(), r.created_at.desc(), r.run_id.desc())
        .limit(1)
    ).mappings().one_or_none()


def read_session_stream_batch(
    engine,
    actor,
    task_id: str,
    session_id: str,
    *,
    after: int = 0,
) -> AgentSessionStreamBatch:
    """在单次短事务内按单调会话游标 session_seq 增量读取实时帧、状态、指标与待发输入。"""
    validate_actor(actor)
    _validate_cursor(after, minimum=0)
    c = agent_run_stream_chunks.c
    with UnitOfWork(engine) as uow:
        task, session = _authorize_session_read_in_uow(uow, actor, task_id, session_id)
        project_id = task["project_id"]
        task_state = task["state"]
        session_state = session["state"]
        retained_from = int(session["stream_retained_from"] or 0)
        last_stream_seq = int(session["last_stream_seq"] or 0)
        archived_stream_seq = int(session["archived_stream_seq"] or 0)

        current_run = _read_current_session_run_in_uow(uow.connection, session_id)
        has_active_run = current_run is not None and current_run["state"] in _ACTIVE_RUN_STATES
        cumulative_usage = read_session_token_totals(uow.connection, (session_id,)).get(session_id)
        metrics = build_session_metrics_from_row(session, cumulative_usage=cumulative_usage)
        pending_inputs = list_pending_inputs_in_uow(uow.connection, session_id)

        reset_required = after < retained_from
        if reset_required:
            chunk_rows: list[Mapping[str, Any]] = []
        else:
            chunk_rows = list(
                uow.connection.execute(
                    select(
                        c.run_id,
                        c.session_seq,
                        c.kind,
                        c.payload_json,
                        c.created_at,
                    )
                    .where(
                        c.session_id == session_id,
                        c.session_seq > after,
                    )
                    .order_by(c.session_seq.asc())
                    .limit(STREAM_READ_BATCH_LIMIT)
                ).mappings().all()
            )

    frames = tuple(
        _build_stream_frame(
            session_id,
            row["run_id"],
            {
                "seq": int(row["session_seq"]),
                "kind": row["kind"],
                "payload_json": row["payload_json"],
                "created_at": _as_utc(row["created_at"]),
            },
        )
        for row in chunk_rows
    )
    if reset_required:
        cursor = max(retained_from, archived_stream_seq if has_active_run else last_stream_seq)
    else:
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
        not reset_required
        and not has_active_run
        and (session_state == "completed" or task_state in _TERMINAL_TASK_STATES)
        and len(frames) < STREAM_READ_BATCH_LIMIT
    )
    return AgentSessionStreamBatch(
        status=status,
        chunks=frames,
        project_id=project_id,
        session_terminal=session_terminal,
        reset_required=reset_required,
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
