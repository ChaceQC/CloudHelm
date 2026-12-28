"""Bounded, redacted ephemeral display stream storage and read-only SSE polling."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from decimal import Decimal
import json
import math
import time
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from database.notifications import AGENT_STREAM_CHANNEL, notify_in_uow
from database.uow import UnitOfWork
from modules.common.errors import TaskBoundaryError
from modules.tasks.guards import read_task, task_resource
from modules.identity.actors import validate_actor
from modules.identity.authorization import authorize_current
from packages.contracts.agent.sessions import (
    AgentSessionInputView,
    AgentSessionMetrics,
    AgentSessionStreamFrame,
    AgentSessionStreamStatus,
)
from modules.common.text_safety import safe_context_text
from .tables import agent_run_stream_chunks, agent_runs, agent_session_inputs, agent_sessions

MAX_STREAM_CHUNKS = 4096
MAX_TEXT_CHUNK_CHARS = 2000
# 低于 PostgreSQL agent_run_stream_chunks 16384 字节上限的安全载荷上限。
MAX_PAYLOAD_BYTES = 12288
COALESCE_CHARS = 800
COALESCE_SECONDS = 0.20
DELAYED_FLUSH_SECONDS = 0.25
STREAM_READ_BATCH_LIMIT = 256
_MAX_PENDING_INPUTS = 64

_INPUT_MODES = frozenset({"steer", "queue"})
_INPUT_STATES = frozenset({"pending", "injected", "consumed", "cancelled"})
_SESSION_STATES = frozenset({
    "idle",
    "queued",
    "running",
    "waiting_input",
    "waiting_external",
    "paused",
    "failed",
    "completed",
})
_TOOL_DISPLAY_KINDS = frozenset({"diff", "terminal", "code", "search", "subagent", "json"})


@dataclass(frozen=True, slots=True)
class AgentRunStreamBatch:
    """一次增量日志流读取的结果，附带所属项目 ID 供订阅权限变更频道。"""

    status: AgentSessionStreamStatus
    chunks: tuple[AgentSessionStreamFrame, ...]
    project_id: str

    def __iter__(self):
        yield self.status
        yield self.chunks


def sanitize_display_text(value: str) -> str:
    """Redact credentials/tokens and strip NUL bytes while preserving readability."""
    cleaned = value.replace("\x00", "")
    return safe_context_text(cleaned)


def _jsonb_text_bytes(payload: dict[str, Any]) -> int:
    """Approximate PostgreSQL jsonb::text UTF-8 byte length (including ': ' and ', ' separators)."""
    return len(json.dumps(payload, ensure_ascii=False, separators=(", ", ": ")).encode("utf-8"))


def _split_text_for_payload(
    text: str,
    *,
    max_payload_bytes: int = MAX_PAYLOAD_BYTES,
    max_chars: int = MAX_TEXT_CHUNK_CHARS,
) -> list[str]:
    """Slice text so every chunk fits both char and UTF-8 JSONB byte bounds."""
    pieces: list[str] = []
    pos = 0
    total = len(text)
    while pos < total:
        end = min(total, pos + max_chars)
        piece = text[pos:end]
        if _jsonb_text_bytes({"text": piece}) <= max_payload_bytes:
            pieces.append(piece)
            pos = end
            continue
        lo, hi = 1, end - pos
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if _jsonb_text_bytes({"text": text[pos:pos + mid]}) <= max_payload_bytes:
                lo = mid
            else:
                hi = mid - 1
        pieces.append(text[pos:pos + lo])
        pos += lo
    return pieces


def _fit_payload_bytes(payload: dict[str, Any], *, max_payload_bytes: int = MAX_PAYLOAD_BYTES) -> dict[str, Any]:
    if _jsonb_text_bytes(payload) <= max_payload_bytes:
        return payload
    adjusted = dict(payload)
    for field in ("text", "output_summary", "arguments_summary", "summary"):
        val = adjusted.get(field)
        if isinstance(val, str) and val:
            lo, hi = 0, len(val)
            while lo < hi:
                mid = (lo + hi + 1) // 2
                adjusted[field] = val[:mid]
                if _jsonb_text_bytes(adjusted) <= max_payload_bytes:
                    lo = mid
                else:
                    hi = mid - 1
            adjusted[field] = val[:lo]
            if _jsonb_text_bytes(adjusted) <= max_payload_bytes:
                return adjusted
    pending = adjusted.get("pending_inputs")
    if isinstance(pending, list) and pending:
        trimmed = [dict(item) for item in pending if isinstance(item, dict)]
        for item in trimmed:
            content = item.get("content")
            if isinstance(content, str) and len(content) > 512:
                item["content"] = content[:512]
        adjusted["pending_inputs"] = trimmed
        while trimmed and _jsonb_text_bytes(adjusted) > max_payload_bytes:
            trimmed.pop()
            adjusted["pending_inputs"] = trimmed
    return adjusted


def _trim_id(value: Any, limit: int = 160) -> str | None:
    if not isinstance(value, str):
        return None
    trimmed = value.replace("\x00", "").strip()
    return trimmed[:limit] if trimmed else None


def _bounded_float(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float, Decimal)):
        number = float(value)
        return number if math.isfinite(number) and number >= 0.0 else None
    return None


def _normalize_metrics_dict(raw: Any) -> dict[str, Any] | None:
    if isinstance(raw, AgentSessionMetrics):
        dumped = raw.model_dump(mode="json", exclude_none=True)
        return dumped or None
    if not isinstance(raw, dict):
        return None
    fields: dict[str, Any] = {}
    for key in ("context_tokens", "input_tokens", "cached_input_tokens", "output_tokens"):
        val = raw.get(key)
        if type(val) is int and val >= 0:
            fields[key] = val
    window = raw.get("context_window_tokens")
    if type(window) is int and window >= 1:
        fields["context_window_tokens"] = window
    for key in ("ttft_ms", "generation_ms"):
        val = raw.get(key)
        if type(val) is int and 0 <= val <= 86_400_000:
            fields[key] = val
    for key in ("context_usage_ratio", "output_tps"):
        val = _bounded_float(raw.get(key))
        if val is not None:
            fields[key] = val
    if not fields:
        return None
    try:
        model = AgentSessionMetrics(**fields)
    except ValueError:
        return None
    return model.model_dump(mode="json", exclude_none=True) or None


def _parse_metrics_model(raw: Any) -> AgentSessionMetrics | None:
    normalized = _normalize_metrics_dict(raw)
    if normalized is None:
        return None
    try:
        return AgentSessionMetrics.model_validate(normalized)
    except ValueError:
        return None


def _serialize_pending_inputs(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, (list, tuple)):
        return []
    serialized: list[dict[str, Any]] = []
    for item in raw[:_MAX_PENDING_INPUTS]:
        if isinstance(item, AgentSessionInputView):
            dumped = item.model_dump(mode="json")
        elif isinstance(item, dict):
            candidate = dict(item)
            if candidate.get("sender_kind") == "parent_agent":
                candidate["sender_kind"] = "agent"
            try:
                dumped = AgentSessionInputView.model_validate(candidate).model_dump(mode="json")
            except ValueError:
                continue
        else:
            continue
        content = dumped.get("content")
        if isinstance(content, str):
            sanitized = sanitize_display_text(content).strip()
            if not sanitized:
                continue
            dumped["content"] = sanitized[:16384]
        serialized.append(dumped)
    return serialized


def _parse_pending_inputs(raw: Any) -> tuple[AgentSessionInputView, ...] | None:
    if not isinstance(raw, list):
        return None
    items: list[AgentSessionInputView] = []
    for entry in raw[:_MAX_PENDING_INPUTS]:
        if not isinstance(entry, dict):
            continue
        try:
            items.append(AgentSessionInputView.model_validate(entry))
        except ValueError:
            continue
    return tuple(items)


def _build_session_status_metrics(
    context_tokens: Any,
    context_window_tokens: Any,
    output_tps: Any,
) -> AgentSessionMetrics | None:
    ctx_tokens = context_tokens if type(context_tokens) is int and context_tokens >= 0 else None
    ctx_window = context_window_tokens if type(context_window_tokens) is int and context_window_tokens >= 1 else None
    tps = _bounded_float(output_tps)
    if ctx_tokens is None and ctx_window is None and tps is None:
        return None
    ratio = (
        round(ctx_tokens / ctx_window, 6)
        if ctx_tokens is not None and ctx_window is not None and ctx_window > 0
        else None
    )
    return AgentSessionMetrics(
        context_tokens=ctx_tokens,
        context_window_tokens=ctx_window,
        context_usage_ratio=ratio,
        output_tps=tps,
    )


class AgentRunStreamWriter:
    """Coalesced, strictly bounded best-effort display chunk writer for one active Run."""

    def __init__(self, engine, run_id: str, *, session_id: str | None = None) -> None:
        self._engine = engine
        self._run_id = run_id
        self._session_id = _trim_id(session_id)
        self._seq = 0
        self._initialized = False
        self._truncated = False
        self._pending_kind: str | None = None
        self._pending_parts: list[str] = []
        self._pending_len = 0
        self._last_flush = time.monotonic()
        self._timer_task: asyncio.Task[None] | None = None
        self._lock = asyncio.Lock()

    async def emit_request_started(
        self,
        *,
        request_sequence: int,
        request_record_id: str,
        model_name: str,
        api_protocol: str,
        reasoning_effort: str | None,
        service_tier: str | None,
    ) -> None:
        async with self._lock:
            await self._flush_locked()
            await self._append_locked("request_started", {
                "request_sequence": request_sequence,
                "request_record_id": request_record_id,
                "model_name": model_name,
                "api_protocol": api_protocol,
                "reasoning_effort": reasoning_effort,
                "service_tier": service_tier,
            })

    async def emit(self, event: dict[str, Any]) -> None:
        kind = event.get("kind")
        if not isinstance(kind, str):
            return
        async with self._lock:
            if self._truncated:
                return
            if kind == "flush":
                await self._flush_locked()
                return
            if kind in {"thinking_delta", "text_delta"}:
                text = event.get("text")
                if not isinstance(text, str) or not text:
                    return
                if self._pending_kind is not None and self._pending_kind != kind:
                    await self._flush_locked()
                self._pending_kind = kind
                self._pending_parts.append(text)
                self._pending_len += len(text)
                now = time.monotonic()
                if self._pending_len >= COALESCE_CHARS or (now - self._last_flush) >= COALESCE_SECONDS:
                    await self._flush_locked()
                else:
                    self._ensure_timer_locked()
                return

            await self._flush_locked()
            await self._emit_structured_locked(kind, event)

    async def _emit_structured_locked(self, kind: str, event: dict[str, Any]) -> None:
        if kind == "handoff_started":
            await self._append_locked("handoff_started", {})
        elif kind == "request_retry":
            raw_reason = _trim_id(event.get("reason"), limit=120) or "transient_error"
            reason = raw_reason.replace(":", "_").replace(" ", "_")
            attempt = event.get("attempt")
            max_attempts = event.get("max_attempts")
            delay_ms = event.get("delay_ms")
            attempt_val = attempt if type(attempt) is int and attempt >= 0 else 0
            max_val = max_attempts if type(max_attempts) is int and max_attempts >= 0 else 0
            delay_val = min(86_400_000, delay_ms) if type(delay_ms) is int and delay_ms >= 0 else 0
            summary = sanitize_display_text(
                f"model_request_retry:{reason}:{attempt_val}/{max_val}:{delay_val}"
            )[:512]
            await self._append_locked("request_started", {"summary": summary})
        elif kind == "tool_call":
            await self._emit_tool_call_locked(event)
        elif kind == "tool_result":
            await self._emit_tool_result_locked(event)
        elif kind == "user_message":
            text = event.get("text")
            input_mode = event.get("input_mode")
            input_state = event.get("input_state")
            await self._append_locked("user_message", {
                "text": sanitize_display_text(text)[:4096] if isinstance(text, str) and text else None,
                "input_id": _trim_id(event.get("input_id")),
                "input_mode": input_mode if input_mode in _INPUT_MODES else None,
                "input_state": input_state if input_state in _INPUT_STATES else None,
            })
        elif kind == "input_queue":
            await self._append_locked("input_queue", {
                "pending_inputs": _serialize_pending_inputs(event.get("pending_inputs")),
            })
        elif kind == "metrics":
            raw_metrics = event.get("metrics") if "metrics" in event else event
            normalized = _normalize_metrics_dict(raw_metrics)
            if normalized is not None:
                await self._append_locked("metrics", {"metrics": normalized})
        elif kind == "status":
            session_state = event.get("session_state")
            summary = event.get("summary")
            text = event.get("text")
            await self._append_locked("status", {
                "session_state": session_state if session_state in _SESSION_STATES else None,
                "summary": sanitize_display_text(summary)[:512] if isinstance(summary, str) and summary else None,
                "text": sanitize_display_text(text)[:4096] if isinstance(text, str) and text else None,
            })
        elif kind == "subagent":
            child_title = event.get("child_title")
            child_state = event.get("child_state")
            summary = event.get("summary")
            await self._append_locked("subagent", {
                "child_session_id": _trim_id(event.get("child_session_id")),
                "child_title": sanitize_display_text(child_title)[:160] if isinstance(child_title, str) and child_title else None,
                "child_state": child_state if child_state in _SESSION_STATES else None,
                "summary": sanitize_display_text(summary)[:512] if isinstance(summary, str) and summary else None,
            })

    async def _emit_tool_call_locked(self, event: dict[str, Any]) -> None:
        args_summary = event.get("arguments_summary")
        display_kind = event.get("display_kind")
        has_full_io = event.get("has_full_io")
        await self._append_locked("tool_call", {
            "tool_call_id": _trim_id(event.get("tool_call_id")),
            "tool_name": _trim_id(event.get("tool_name")),
            "action": _trim_id(event.get("action")),
            "display_kind": display_kind if display_kind in _TOOL_DISPLAY_KINDS else None,
            "has_full_io": has_full_io if isinstance(has_full_io, bool) else None,
            "tool_status": event.get("tool_status") if event.get("tool_status") in {"streaming", "executing"} else "executing",
            "arguments_summary": (
                sanitize_display_text(args_summary)[:2048]
                if isinstance(args_summary, str) and args_summary
                else None
            ),
        })

    async def _emit_tool_result_locked(self, event: dict[str, Any]) -> None:
        summary = event.get("summary")
        output_summary = event.get("output_summary")
        duration_ms = event.get("duration_ms")
        ok = event.get("ok")
        display_kind = event.get("display_kind")
        has_full_io = event.get("has_full_io")
        await self._append_locked("tool_result", {
            "tool_call_id": _trim_id(event.get("tool_call_id")),
            "tool_name": _trim_id(event.get("tool_name")),
            "action": _trim_id(event.get("action")),
            "display_kind": display_kind if display_kind in _TOOL_DISPLAY_KINDS else None,
            "has_full_io": has_full_io if isinstance(has_full_io, bool) else None,
            "tool_status": event.get("tool_status") if event.get("tool_status") in {"returned", "retry", "deferred"} else "returned",
            "operation_id": _trim_id(event.get("operation_id")),
            "summary": sanitize_display_text(summary)[:512] if isinstance(summary, str) and summary else None,
            "output_summary": (
                sanitize_display_text(output_summary)[:4096]
                if isinstance(output_summary, str) and output_summary
                else None
            ),
            "duration_ms": duration_ms if type(duration_ms) is int and 0 <= duration_ms <= 86_400_000 else None,
            "ok": ok if isinstance(ok, bool) else None,
        })

    async def flush(self) -> None:
        async with self._lock:
            await self._flush_locked()

    async def close(self) -> None:
        try:
            async with self._lock:
                self._cancel_timer_locked()
                await self._flush_locked()
        except Exception:
            return

    def _ensure_timer_locked(self) -> None:
        if self._timer_task is not None and not self._timer_task.done():
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._timer_task = loop.create_task(self._delayed_flush())

    def _cancel_timer_locked(self) -> None:
        task = self._timer_task
        self._timer_task = None
        if task is not None and not task.done():
            task.cancel()

    async def _delayed_flush(self) -> None:
        try:
            await asyncio.sleep(DELAYED_FLUSH_SECONDS)
            async with self._lock:
                self._timer_task = None
                await self._flush_locked()
        except asyncio.CancelledError:
            return
        except Exception:
            return

    async def _flush_locked(self) -> None:
        self._cancel_timer_locked()
        if not self._pending_parts or self._pending_kind is None:
            self._pending_kind = None
            self._pending_parts = []
            self._pending_len = 0
            return
        kind = self._pending_kind
        joined = sanitize_display_text("".join(self._pending_parts))
        self._pending_kind = None
        self._pending_parts = []
        self._pending_len = 0
        self._last_flush = time.monotonic()
        if not joined:
            return
        for piece in _split_text_for_payload(joined):
            if self._truncated:
                break
            await self._append_locked(kind, {"text": piece})

    def _sync_initial_seq(self, connection) -> tuple[int, bool]:
        if self._initialized:
            return self._seq, self._truncated
        existing = connection.scalar(
            select(func.coalesce(func.max(agent_run_stream_chunks.c.seq), 0)).where(
                agent_run_stream_chunks.c.run_id == self._run_id,
            )
        )
        seq = int(existing or 0)
        return seq, seq >= MAX_STREAM_CHUNKS

    def _notify_channels(self, connection) -> None:
        notify_in_uow(connection, AGENT_STREAM_CHANNEL, self._run_id)
        if self._session_id:
            notify_in_uow(connection, AGENT_STREAM_CHANNEL, self._session_id)

    def _append_sync(self, kind: str, compact_payload: dict[str, Any]) -> tuple[int, bool, bool] | None:
        with UnitOfWork(self._engine) as uow:
            seq, truncated = self._sync_initial_seq(uow.connection)
            if truncated:
                return seq, True, True
            if seq >= MAX_STREAM_CHUNKS - 1:
                next_seq = MAX_STREAM_CHUNKS
                uow.connection.execute(
                    pg_insert(agent_run_stream_chunks).values(
                        run_id=self._run_id,
                        seq=next_seq,
                        kind="truncated",
                        payload_json={"summary": "agent_stream_truncated"},
                    ).on_conflict_do_nothing()
                )
                self._notify_channels(uow.connection)
                return next_seq, True, True
            next_seq = seq + 1
            uow.connection.execute(
                pg_insert(agent_run_stream_chunks).values(
                    run_id=self._run_id,
                    seq=next_seq,
                    kind=kind,
                    payload_json=compact_payload,
                ).on_conflict_do_nothing()
            )
            self._notify_channels(uow.connection)
            return next_seq, False, True

    async def _append_locked(self, kind: str, payload: dict[str, Any]) -> None:
        if self._truncated:
            return
        compact_payload = _fit_payload_bytes({k: v for k, v in payload.items() if v is not None})
        try:
            outcome = await asyncio.to_thread(self._append_sync, kind, compact_payload)
            if outcome is not None:
                self._seq, self._truncated, self._initialized = outcome
        except Exception:
            # Display stream is strictly observational and must never disrupt the Run.
            return


def _build_stream_frame(session_id: str, run_id: str, row: Any) -> AgentSessionStreamFrame:
    payload = row["payload_json"] if isinstance(row["payload_json"], dict) else {}
    raw_text = payload.get("text")
    raw_summary = payload.get("summary")
    raw_args_summary = payload.get("arguments_summary")
    raw_output_summary = payload.get("output_summary")
    raw_duration = payload.get("duration_ms")
    raw_ok = payload.get("ok")
    raw_has_full_io = payload.get("has_full_io")
    raw_input_mode = payload.get("input_mode")
    raw_input_state = payload.get("input_state")
    raw_display_kind = payload.get("display_kind")
    raw_child_title = payload.get("child_title")
    raw_child_state = payload.get("child_state")
    raw_session_state = payload.get("session_state")
    kind = "status" if row["kind"] == "handoff_started" else row["kind"]
    return AgentSessionStreamFrame(
        session_id=session_id,
        run_id=run_id,
        seq=row["seq"],
        kind=kind,
        created_at=row["created_at"],
        request_sequence=payload.get("request_sequence"),
        request_record_id=_trim_id(payload.get("request_record_id")),
        model_name=_trim_id(payload.get("model_name")),
        api_protocol=payload.get("api_protocol"),
        reasoning_effort=payload.get("reasoning_effort"),
        service_tier=payload.get("service_tier"),
        text=raw_text[:4096] if isinstance(raw_text, str) else None,
        input_id=_trim_id(payload.get("input_id")),
        input_mode=raw_input_mode if raw_input_mode in _INPUT_MODES else None,
        input_state=raw_input_state if raw_input_state in _INPUT_STATES else None,
        pending_inputs=_parse_pending_inputs(payload.get("pending_inputs")),
        tool_call_id=_trim_id(payload.get("tool_call_id")),
        tool_name=_trim_id(payload.get("tool_name")),
        action=_trim_id(payload.get("action")),
        display_kind=raw_display_kind if raw_display_kind in _TOOL_DISPLAY_KINDS else None,
        tool_status=payload.get("tool_status"),
        operation_id=_trim_id(payload.get("operation_id")),
        summary=raw_summary[:512] if isinstance(raw_summary, str) and raw_summary else None,
        arguments_summary=raw_args_summary[:2048] if isinstance(raw_args_summary, str) and raw_args_summary else None,
        output_summary=raw_output_summary[:4096] if isinstance(raw_output_summary, str) and raw_output_summary else None,
        has_full_io=raw_has_full_io if isinstance(raw_has_full_io, bool) else None,
        duration_ms=raw_duration if type(raw_duration) is int and 0 <= raw_duration <= 86_400_000 else None,
        ok=raw_ok if isinstance(raw_ok, bool) else None,
        child_session_id=_trim_id(payload.get("child_session_id")),
        child_title=raw_child_title[:160] if isinstance(raw_child_title, str) and raw_child_title else None,
        child_state=raw_child_state if raw_child_state in _SESSION_STATES else None,
        session_state=raw_session_state if raw_session_state in _SESSION_STATES else None,
        metrics=_parse_metrics_model(payload.get("metrics")),
    )


def _query_run_stream_rows(connection, task_id: str, run_id: str, after: int) -> tuple[Any, int, list[Any]]:
    run = connection.execute(
        select(
            agent_runs.c.run_id, agent_runs.c.session_id, agent_runs.c.state, agent_runs.c.request_count,
            agent_sessions.c.state.label("session_state"), agent_sessions.c.last_context_tokens,
            agent_sessions.c.last_context_window_tokens, agent_sessions.c.last_output_tps,
        )
        .join(agent_sessions)
        .where(
            agent_runs.c.run_id == run_id,
            agent_sessions.c.task_id == task_id,
            agent_sessions.c.deleted_at.is_(None),
        )
    ).mappings().one_or_none()
    if run is None:
        raise TaskBoundaryError("agent_run_not_found", status_code=404)
    pending_count = int(
        connection.scalar(
            select(func.count()).select_from(agent_session_inputs).where(
                agent_session_inputs.c.session_id == run["session_id"],
                agent_session_inputs.c.state == "pending",
            )
        )
        or 0
    )
    rows = connection.execute(
        select(
            agent_run_stream_chunks.c.seq, agent_run_stream_chunks.c.kind,
            agent_run_stream_chunks.c.payload_json, agent_run_stream_chunks.c.created_at,
        )
        .where(agent_run_stream_chunks.c.run_id == run_id, agent_run_stream_chunks.c.seq > after)
        .order_by(agent_run_stream_chunks.c.seq.asc())
        .limit(STREAM_READ_BATCH_LIMIT)
    ).mappings().all()
    return run, pending_count, list(rows)


def read_run_stream_batch(
    engine,
    actor,
    task_id: str,
    run_id: str,
    *,
    after: int,
) -> AgentRunStreamBatch:
    """在单次短事务内校验权限并按 seq > after 增量补读展示日志片段。"""
    validate_actor(actor)
    with UnitOfWork(engine) as uow:
        task = read_task(uow.connection, task_id, for_update=False)
        project_id = task["project_id"]
        resource = task_resource(task)
        authorize_current(uow, actor, resource, "resource.read")
        authorize_current(uow, actor, resource, "operation.query")
        run, pending_input_count, rows = _query_run_stream_rows(uow.connection, task_id, run_id, after)

    chunks = tuple(_build_stream_frame(run["session_id"], run_id, row) for row in rows)
    cursor = chunks[-1].seq if chunks else after
    status = AgentSessionStreamStatus(
        session_id=run["session_id"],
        run_id=run_id,
        state=run["session_state"],
        request_count=run["request_count"],
        cursor=cursor,
        pending_input_count=pending_input_count,
        metrics=_build_session_status_metrics(
            run["last_context_tokens"],
            run["last_context_window_tokens"],
            run["last_output_tps"],
        ),
    )
    return AgentRunStreamBatch(status=status, chunks=chunks, project_id=project_id)
