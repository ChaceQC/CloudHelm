"""Agent 工具调用共用的幂等键生成与历史命令回查。"""

from __future__ import annotations

import hashlib
from typing import Any

import rfc8785
from sqlalchemy import select

from database.commands import commands, get_by_id
from modules.collaboration.errors import TaskBoundaryError


def agent_tool_identity(run_id: str, tool_call_id: str) -> str:
    """按 Run 与工具调用编号生成稳定的十六进制标识。"""
    if not isinstance(tool_call_id, str) or not 1 <= len(tool_call_id) <= 160:
        raise TaskBoundaryError("agent_tool_call_identity_invalid", status_code=422)
    return hashlib.sha256(rfc8785.dumps([run_id, tool_call_id])).hexdigest()


def agent_tool_idempotency_keys(
    run_id: str,
    tool_call_id: str,
    payload: Any | None = None,
) -> tuple[str, str]:
    """生成工具幂等前缀与完整幂等键；未提供 payload 时两者相同。"""
    prefix = "agent-tool-" + agent_tool_identity(run_id, tool_call_id)
    if payload is None:
        return prefix, prefix
    digest = hashlib.sha256(rfc8785.dumps(payload)).hexdigest()
    return prefix, f"{prefix}-{digest}"


def find_agent_tool_command_in_uow(
    uow,
    actor,
    task,
    prefix: str,
    *,
    key: str | None = None,
    extra_condition=None,
    order_by=None,
    expected_action: str | None = None,
    expected_schema: str | None = None,
):
    """在任务与调用主体范围内回查同一次工具调用的已登记命令并校验冲突。"""
    same_call = commands.c.idempotency_key.startswith(prefix)
    match_condition = same_call | extra_condition if extra_condition is not None else same_call
    statement = select(commands.c.command_id).where(
        match_condition,
        commands.c.project_id == task["project_id"],
        commands.c.resource_kind == "task",
        commands.c.resource_id == task["task_id"],
        commands.c.caller_kind == actor.principal.kind,
        commands.c.subject_id == actor.principal.subject_id,
        commands.c.delegator_id == actor.principal.delegator_id,
    )
    if order_by is not None:
        if isinstance(order_by, (tuple, list)):
            statement = statement.order_by(*order_by)
        else:
            statement = statement.order_by(order_by)
    elif extra_condition is not None:
        statement = statement.order_by(same_call.desc())

    previous_id = uow.connection.scalar(statement.limit(1))
    if previous_id is None:
        return None
    previous = get_by_id(uow.connection, previous_id)
    if previous is None:
        return None

    stored_key = previous.envelope.idempotency_key
    if key is not None:
        if extra_condition is None:
            if stored_key != key:
                raise TaskBoundaryError("agent_tool_call_identity_conflict")
        elif stored_key.startswith(prefix) and stored_key != key:
            raise TaskBoundaryError("agent_tool_call_identity_conflict")
    if expected_action is not None and previous.envelope.action != expected_action:
        raise TaskBoundaryError("agent_tool_call_identity_conflict")
    if expected_schema is not None and previous.envelope.request_schema_revision != expected_schema:
        raise TaskBoundaryError("agent_tool_call_identity_conflict")
    return previous
