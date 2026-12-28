"""工具调用完整脱敏入参与输出的持久化写入和过期清理入口。"""

from __future__ import annotations

from typing import Any

from sqlalchemy import func, or_
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.engine import Connection

from database.uow import require_transaction
from .retention import prune_agent_tool_io_in_uow
from .tables import agent_tool_io
from .tool_summaries import sanitize_tool_arguments, sanitize_tool_output

__all__ = (
    "record_tool_call_io_in_uow",
    "record_tool_result_io_in_uow",
    "prune_agent_tool_io_in_uow",
)

_VALID_DISPLAY_KINDS = frozenset({"diff", "terminal", "code", "search", "subagent", "json"})
_MAX_DURATION_MS = 86_400_000


def _normalize_id(value: object, *, limit: int = 160) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = value.replace("\x00", "").strip()
    return cleaned[:limit] if cleaned else None


def _normalize_label(value: object, fallback: str, *, limit: int = 128) -> str:
    cleaned = _normalize_id(value, limit=limit)
    return cleaned if cleaned is not None else fallback[:limit]


def _normalize_display_kind(value: object) -> str:
    if isinstance(value, str) and value in _VALID_DISPLAY_KINDS:
        return value
    return "json"


def _normalize_duration_ms(value: object) -> int | None:
    if type(value) is int and value >= 0:
        return min(_MAX_DURATION_MS, value)
    return None


def record_tool_call_io_in_uow(
    connection: Connection,
    *,
    session_id: str,
    run_id: str,
    task_id: str | None,
    tool_call_id: str,
    tool_name: str,
    action: str,
    display_kind: str,
    arguments: Any,
) -> tuple[bool, bool]:
    """在调用方事务内写入工具调用脱敏入参，按 (session_id, tool_call_id) 幂等落盘。"""
    require_transaction(connection)
    norm_session_id = _normalize_id(session_id)
    norm_run_id = _normalize_id(run_id)
    norm_call_id = _normalize_id(tool_call_id)
    if norm_session_id is None or norm_run_id is None or norm_call_id is None:
        return False, False

    norm_action = _normalize_label(action, _normalize_label(tool_name, "unknown"))
    norm_tool_name = _normalize_label(tool_name, norm_action)
    norm_task_id = _normalize_id(task_id)
    norm_display_kind = _normalize_display_kind(display_kind)
    sanitized_args, args_truncated = sanitize_tool_arguments(arguments)

    stmt = (
        pg_insert(agent_tool_io)
        .values(
            session_id=norm_session_id,
            tool_call_id=norm_call_id,
            run_id=norm_run_id,
            task_id=norm_task_id,
            tool_name=norm_tool_name,
            action=norm_action,
            display_kind=norm_display_kind,
            arguments_json=sanitized_args,
            truncated=args_truncated,
        )
        .on_conflict_do_nothing(index_elements=["session_id", "tool_call_id"])
    )
    connection.execute(stmt)
    return True, args_truncated


def record_tool_result_io_in_uow(
    connection: Connection,
    *,
    session_id: str,
    run_id: str,
    task_id: str | None,
    tool_call_id: str,
    tool_name: str,
    action: str,
    display_kind: str,
    arguments: Any = None,
    output: Any = None,
    ok: bool | None = None,
    duration_ms: int | None = None,
) -> tuple[bool, bool]:
    """在调用方事务内补写工具脱敏输出与耗时；冲突时只更新 worker 允许修改的结果列。"""
    require_transaction(connection)
    norm_session_id = _normalize_id(session_id)
    norm_run_id = _normalize_id(run_id)
    norm_call_id = _normalize_id(tool_call_id)
    if norm_session_id is None or norm_run_id is None or norm_call_id is None:
        return False, False

    norm_action = _normalize_label(action, _normalize_label(tool_name, "unknown"))
    norm_tool_name = _normalize_label(tool_name, norm_action)
    norm_task_id = _normalize_id(task_id)
    norm_display_kind = _normalize_display_kind(display_kind)
    sanitized_args, args_truncated = sanitize_tool_arguments(arguments)
    if output is None:
        sanitized_output, output_truncated = None, False
    else:
        sanitized_output, output_truncated = sanitize_tool_output(output)
    combined_truncated = args_truncated or output_truncated
    norm_ok = ok if isinstance(ok, bool) else None
    norm_duration_ms = _normalize_duration_ms(duration_ms)

    insert_stmt = pg_insert(agent_tool_io).values(
        session_id=norm_session_id,
        tool_call_id=norm_call_id,
        run_id=norm_run_id,
        task_id=norm_task_id,
        tool_name=norm_tool_name,
        action=norm_action,
        display_kind=norm_display_kind,
        arguments_json=sanitized_args,
        output_json=sanitized_output,
        ok=norm_ok,
        duration_ms=norm_duration_ms,
        truncated=combined_truncated,
        finished_at=func.clock_timestamp(),
    )
    upsert_stmt = insert_stmt.on_conflict_do_update(
        index_elements=["session_id", "tool_call_id"],
        set_={
            "output_json": insert_stmt.excluded.output_json,
            "ok": insert_stmt.excluded.ok,
            "duration_ms": insert_stmt.excluded.duration_ms,
            "truncated": or_(agent_tool_io.c.truncated, insert_stmt.excluded.truncated),
            "finished_at": func.clock_timestamp(),
        },
    ).returning(agent_tool_io.c.truncated)
    final_truncated = bool(connection.scalar(upsert_stmt))
    return True, final_truncated
