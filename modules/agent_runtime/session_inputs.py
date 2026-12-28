"""会话输入队列：待消费查询、步间引导/排队认领与统一出口。"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.engine import Connection

from database.notifications import AGENT_INPUTS_CHANNEL, AGENT_STREAM_CHANNEL, notify_in_uow
from database.uow import UnitOfWork, require_transaction
from packages.contracts.agent.runtime import RunPolicy
from packages.contracts.agent.sessions import AgentSessionInputView, SessionModelOverride
from .session_input_commands import (
    delete_session_message,
    send_session_message,
    update_session_message,
)
from .session_input_continuation import (
    enqueue_pending_input_continuation_in_uow,
    model_override_differs,
    parse_model_override,
    resolve_session_policy_with_override_in_uow,
)
from .session_store import append_session_turn_in_uow
from .tables import agent_session_inputs, agent_sessions

__all__ = (
    "ClaimedSessionInput",
    "row_to_input_view",
    "list_pending_inputs_in_uow",
    "has_pending_interrupt_steer",
    "model_override_differs",
    "read_consumed_input_content_in_uow",
    "claim_pending_steers_in_uow",
    "claim_next_queue_input_in_uow",
    "cancel_pending_inputs_in_uow",
    "resolve_session_policy_with_override_in_uow",
    "enqueue_pending_input_continuation_in_uow",
    "send_session_message",
    "update_session_message",
    "delete_session_message",
)

_MAX_PENDING_INPUTS = 64


@dataclass(frozen=True, slots=True)
class ClaimedSessionInput:
    """已认领的会话输入记录。"""

    input_id: str
    session_id: str
    task_id: str
    sender_kind: str
    sender_id: str
    mode: str
    interrupt_streaming: bool
    content: str
    model_override: SessionModelOverride | None


def _row_to_claimed(row: Mapping[str, Any]) -> ClaimedSessionInput:
    return ClaimedSessionInput(
        input_id=row["input_id"], session_id=row["session_id"], task_id=row["task_id"],
        sender_kind=row["sender_kind"], sender_id=row["sender_id"], mode=row["mode"],
        interrupt_streaming=bool(row["interrupt_streaming"]), content=row["content"],
        model_override=parse_model_override(row["model_override_json"]),
    )


def row_to_input_view(row: Mapping[str, Any]) -> AgentSessionInputView:
    """将数据库输入行转换为对外契约视图，并将 parent_agent 映射为 agent。"""
    sender_kind = "agent" if row["sender_kind"] == "parent_agent" else row["sender_kind"]
    return AgentSessionInputView(
        input_id=row["input_id"], session_id=row["session_id"], sender_kind=sender_kind,
        sender_id=row["sender_id"], mode=row["mode"],
        interrupt_streaming=bool(row["interrupt_streaming"]), content=row["content"],
        model_override=parse_model_override(row["model_override_json"]), state=row["state"],
        consumed_by_run_id=row["consumed_by_run_id"], created_at=row["created_at"],
        updated_at=row["updated_at"], consumed_at=row["consumed_at"],
    )


def list_pending_inputs_in_uow(connection: Connection, session_id: str) -> tuple[AgentSessionInputView, ...]:
    """按创建时间升序返回指定会话最多 64 条待消费输入。"""
    require_transaction(connection)
    rows = connection.execute(
        select(agent_session_inputs)
        .where(agent_session_inputs.c.session_id == session_id, agent_session_inputs.c.state == "pending")
        .order_by(agent_session_inputs.c.created_at.asc(), agent_session_inputs.c.input_id.asc())
        .limit(_MAX_PENDING_INPUTS)
    ).mappings().all()
    return tuple(row_to_input_view(row) for row in rows)


def has_pending_interrupt_steer(engine, session_id: str) -> bool:
    """短读检查会话是否存在需要打断流式输出的待消费引导消息。"""
    with UnitOfWork(engine) as uow:
        found = uow.connection.scalar(
            select(agent_session_inputs.c.input_id)
            .where(
                agent_session_inputs.c.session_id == session_id,
                agent_session_inputs.c.state == "pending",
                agent_session_inputs.c.mode == "steer",
                agent_session_inputs.c.interrupt_streaming.is_(True),
            )
            .limit(1)
        )
    return found is not None


def read_consumed_input_content_in_uow(connection: Connection, run_id: str) -> str | None:
    """读取绑定到指定 Run 且已消费的最早一条完整用户输入内容。"""
    require_transaction(connection)
    return connection.scalar(
        select(agent_session_inputs.c.content)
        .where(
            agent_session_inputs.c.consumed_by_run_id == run_id,
            agent_session_inputs.c.state == "consumed",
        )
        .order_by(agent_session_inputs.c.created_at.asc(), agent_session_inputs.c.input_id.asc())
        .limit(1)
    )


def _lock_session_row(connection: Connection, session_id: str) -> Mapping[str, Any] | None:
    return connection.execute(
        select(agent_sessions).where(agent_sessions.c.session_id == session_id).with_for_update()
    ).mappings().one_or_none()


def claim_pending_steers_in_uow(
    connection: Connection,
    *,
    session_id: str,
    run_id: str,
    current_policy: RunPolicy | None = None,
) -> tuple[tuple[ClaimedSessionInput, ...], tuple[AgentSessionInputView, ...], bool]:
    """认领当前 Run 可直接注入的待消费引导消息；遇到模型变更时在其之前截断。"""
    require_transaction(connection)
    _lock_session_row(connection, session_id)
    rows = connection.execute(
        select(agent_session_inputs)
        .where(
            agent_session_inputs.c.session_id == session_id,
            agent_session_inputs.c.state == "pending",
            agent_session_inputs.c.mode == "steer",
        )
        .order_by(agent_session_inputs.c.created_at.asc(), agent_session_inputs.c.input_id.asc())
        .with_for_update()
    ).mappings().all()

    selected: list[Mapping[str, Any]] = []
    requires_new_run = False
    for row in rows:
        if current_policy is not None and model_override_differs(
            current_policy, parse_model_override(row["model_override_json"]),
        ):
            requires_new_run = True
            break
        selected.append(row)

    claimed: list[ClaimedSessionInput] = []
    if selected:
        now = connection.scalar(select(func.clock_timestamp()))
        connection.execute(
            update(agent_session_inputs)
            .where(agent_session_inputs.c.input_id.in_([row["input_id"] for row in selected]))
            .values(state="injected", consumed_by_run_id=run_id, consumed_at=now, updated_at=now)
        )
        for row in selected:
            view = row_to_input_view(row)
            append_session_turn_in_uow(
                connection, session_id=session_id, kind="steer_message", run_id=run_id,
                input_id=row["input_id"],
                payload={"text": row["content"], "sender_kind": view.sender_kind,
                         "interrupt_streaming": bool(row["interrupt_streaming"])},
            )
            claimed.append(_row_to_claimed(row))
        notify_in_uow(connection, AGENT_STREAM_CHANNEL, run_id)
        notify_in_uow(connection, AGENT_STREAM_CHANNEL, session_id)
    return tuple(claimed), list_pending_inputs_in_uow(connection, session_id), requires_new_run


def claim_next_queue_input_in_uow(
    connection: Connection,
    *,
    session_id: str,
    run_id: str,
    current_policy: RunPolicy | None = None,
) -> tuple[ClaimedSessionInput | None, tuple[AgentSessionInputView, ...], bool]:
    """认领最早一条排队消息；若存在模型覆写差异则保留待新 Run 消费。"""
    require_transaction(connection)
    _lock_session_row(connection, session_id)
    row = connection.execute(
        select(agent_session_inputs)
        .where(
            agent_session_inputs.c.session_id == session_id,
            agent_session_inputs.c.state == "pending",
            agent_session_inputs.c.mode == "queue",
        )
        .order_by(agent_session_inputs.c.created_at.asc(), agent_session_inputs.c.input_id.asc())
        .limit(1)
        .with_for_update()
    ).mappings().one_or_none()
    if row is None:
        return None, list_pending_inputs_in_uow(connection, session_id), False
    if current_policy is not None and model_override_differs(
        current_policy, parse_model_override(row["model_override_json"]),
    ):
        return None, list_pending_inputs_in_uow(connection, session_id), True

    now = connection.scalar(select(func.clock_timestamp()))
    connection.execute(
        update(agent_session_inputs)
        .where(agent_session_inputs.c.input_id == row["input_id"])
        .values(state="consumed", consumed_by_run_id=run_id, consumed_at=now, updated_at=now)
    )
    view = row_to_input_view(row)
    append_session_turn_in_uow(
        connection, session_id=session_id, kind="user_message", run_id=run_id,
        input_id=row["input_id"],
        payload={"text": row["content"], "sender_kind": view.sender_kind, "mode": "queue"},
    )
    notify_in_uow(connection, AGENT_STREAM_CHANNEL, run_id)
    notify_in_uow(connection, AGENT_STREAM_CHANNEL, session_id)
    return _row_to_claimed(row), list_pending_inputs_in_uow(connection, session_id), False


def cancel_pending_inputs_in_uow(connection: Connection, *, session_id: str) -> int:
    """将指定会话全部待消费消息标记为已取消，并在有变更时推送通知。"""
    require_transaction(connection)
    _lock_session_row(connection, session_id)
    result = connection.execute(
        update(agent_session_inputs)
        .where(agent_session_inputs.c.session_id == session_id, agent_session_inputs.c.state == "pending")
        .values(state="cancelled", updated_at=func.clock_timestamp())
    )
    count = int(result.rowcount or 0)
    if count > 0:
        notify_in_uow(connection, AGENT_INPUTS_CHANNEL, session_id)
        notify_in_uow(connection, AGENT_STREAM_CHANNEL, session_id)
    return count
