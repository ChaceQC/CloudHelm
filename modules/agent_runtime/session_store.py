"""在调用方事务内更新 Agent 会话、Run 取消状态与工具等待续跑绑定。"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import json
import math
from typing import Any

from sqlalchemy import func, insert, select, update
from sqlalchemy.engine import Connection

from database.uow import require_transaction
from modules.common.errors import TaskBoundaryError
from modules.common.text_safety import safe_context_value
from .operation_tables import agent_operation_waits
from .tables import agent_runs, agent_session_turns, agent_sessions

_TURN_PAYLOAD_SAFE_BYTES = 64512
_MAX_PG_INT32 = 2_147_483_647
_MAX_OUTPUT_TPS = Decimal("9999999999.99")
_TRUNCATE_PRIORITY_FIELDS = (
    "text",
    "output_summary",
    "arguments_summary",
    "summary",
    "content",
    "message",
    "detail",
    "next_action",
)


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


def _strip_nul(value: Any) -> Any:
    if isinstance(value, str):
        return value.replace("\x00", "")
    if isinstance(value, dict):
        return {str(k).replace("\x00", ""): _strip_nul(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_strip_nul(item) for item in value]
    return value


def _jsonb_text_bytes(payload: dict[str, Any]) -> int:
    return len(json.dumps(payload, ensure_ascii=False, separators=(", ", ": ")).encode("utf-8"))


def _shrink_string_field(data: dict[str, Any], key: str, limit: int) -> None:
    val = data.get(key)
    if not isinstance(val, str) or not val:
        return
    data[key] = ""
    if _jsonb_text_bytes(data) > limit:
        return
    lo, hi = 0, len(val)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        data[key] = val[:mid]
        if _jsonb_text_bytes(data) <= limit:
            lo = mid
        else:
            hi = mid - 1
    data[key] = val[:lo]


def _prepare_turn_payload(payload: dict[str, Any]) -> dict[str, Any]:
    sanitized = _strip_nul(safe_context_value(payload if isinstance(payload, dict) else {}))
    normalized = json.loads(json.dumps(sanitized, ensure_ascii=False, default=str))
    if not isinstance(normalized, dict):
        normalized = {}
    if _jsonb_text_bytes(normalized) <= _TURN_PAYLOAD_SAFE_BYTES:
        return normalized
    normalized["truncated"] = True
    for key in _TRUNCATE_PRIORITY_FIELDS:
        if key in normalized:
            _shrink_string_field(normalized, key, _TURN_PAYLOAD_SAFE_BYTES)
            if _jsonb_text_bytes(normalized) <= _TURN_PAYLOAD_SAFE_BYTES:
                return normalized
    for key in list(normalized.keys()):
        if key not in _TRUNCATE_PRIORITY_FIELDS and isinstance(normalized.get(key), str):
            _shrink_string_field(normalized, key, _TURN_PAYLOAD_SAFE_BYTES)
            if _jsonb_text_bytes(normalized) <= _TURN_PAYLOAD_SAFE_BYTES:
                return normalized
    removable = sorted(
        (key for key in normalized if key != "truncated"),
        key=lambda k: len(json.dumps(normalized[k], ensure_ascii=False).encode("utf-8")),
        reverse=True,
    )
    for key in removable:
        normalized.pop(key, None)
        if _jsonb_text_bytes(normalized) <= _TURN_PAYLOAD_SAFE_BYTES:
            return normalized
    return {"truncated": True}


def append_session_turn_in_uow(
    connection: Connection,
    *,
    session_id: str,
    kind: str,
    payload: dict[str, Any],
    run_id: str | None = None,
    input_id: str | None = None,
    tool_call_id: str | None = None,
    child_session_id: str | None = None,
) -> int:
    """在事务内锁会话行后追加一条脱敏且长度受控的对话时间线记录，返回递增的 turn_seq。"""
    require_transaction(connection)
    locked = connection.scalar(
        select(agent_sessions.c.session_id)
        .where(agent_sessions.c.session_id == session_id)
        .with_for_update()
    )
    if locked is None:
        raise TaskBoundaryError("agent_session_not_found", status_code=404)
    turn_seq = int(
        connection.scalar(
            select(func.coalesce(func.max(agent_session_turns.c.turn_seq), 0) + 1)
            .where(agent_session_turns.c.session_id == session_id)
        )
        or 1
    )
    connection.execute(
        insert(agent_session_turns).values(
            session_id=session_id,
            turn_seq=turn_seq,
            run_id=run_id,
            kind=kind,
            input_id=input_id,
            tool_call_id=tool_call_id,
            child_session_id=child_session_id,
            payload_json=_prepare_turn_payload(payload),
        )
    )
    connection.execute(
        update(agent_sessions)
        .where(agent_sessions.c.session_id == session_id)
        .values(last_activity_at=func.clock_timestamp())
    )
    return turn_seq


def _normalize_output_tps(value: float | Decimal | None) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, float):
        if not math.isfinite(value):
            return None
        candidate = Decimal(str(value))
    elif isinstance(value, Decimal):
        if not value.is_finite():
            return None
        candidate = value
    elif isinstance(value, int):
        candidate = Decimal(value)
    else:
        try:
            candidate = Decimal(str(value))
        except InvalidOperation:
            return None
        if not candidate.is_finite():
            return None
    if candidate < 0:
        return None
    quantized = candidate.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return min(quantized, _MAX_OUTPUT_TPS)


_UNSET = object()
_MAX_LATENCY_MS = 86_400_000


def _bounded_optional_int(value: Any, *, maximum: int = _MAX_PG_INT32) -> int | None:
    if value is None:
        return None
    if type(value) is int and 0 <= value <= maximum:
        return value
    return None


def update_session_metrics_in_uow(
    connection: Connection,
    *,
    session_id: str,
    context_tokens: int | None = None,
    context_window_tokens: int | None = None,
    output_tps: float | Decimal | None = None,
    input_tokens: Any = _UNSET,
    cached_input_tokens: Any = _UNSET,
    cache_write_tokens: Any = _UNSET,
    output_tokens: Any = _UNSET,
    ttft_ms: Any = _UNSET,
    generation_ms: Any = _UNSET,
) -> None:
    """在事务内更新会话最新的上下文占用、精确请求用量与输出速率指标，并刷新活跃时间。"""
    require_transaction(connection)
    values: dict[str, Any] = {"last_activity_at": func.clock_timestamp()}
    if type(context_tokens) is int and 0 <= context_tokens <= _MAX_PG_INT32:
        values["last_context_tokens"] = context_tokens
    if type(context_window_tokens) is int and 1 <= context_window_tokens <= _MAX_PG_INT32:
        values["last_context_window_tokens"] = context_window_tokens
    tps = _normalize_output_tps(output_tps)
    if tps is not None:
        values["last_output_tps"] = tps
    for col_name, raw_val, cap in (
        ("last_input_tokens", input_tokens, _MAX_PG_INT32),
        ("last_cached_input_tokens", cached_input_tokens, _MAX_PG_INT32),
        ("last_cache_write_tokens", cache_write_tokens, _MAX_PG_INT32),
        ("last_output_tokens", output_tokens, _MAX_PG_INT32),
        ("last_ttft_ms", ttft_ms, _MAX_LATENCY_MS),
        ("last_generation_ms", generation_ms, _MAX_LATENCY_MS),
    ):
        if raw_val is not _UNSET:
            values[col_name] = _bounded_optional_int(raw_val, maximum=cap)
    connection.execute(
        update(agent_sessions)
        .where(agent_sessions.c.session_id == session_id)
        .values(**values)
    )
