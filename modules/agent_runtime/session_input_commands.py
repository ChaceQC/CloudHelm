"""会话消息的发送、修改与撤回命令处理器。"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any
from uuid import uuid4

from sqlalchemy import func, insert, select, update
from sqlalchemy.engine import Connection

from database.commands import lock_and_get, save_result
from database.notifications import AGENT_INPUTS_CHANNEL, AGENT_STREAM_CHANNEL, notify_in_uow
from database.readiness import assert_runtime_ready
from database.uow import UnitOfWork
from modules.common.errors import TaskBoundaryError
from modules.common.text_safety import safe_context_text
from modules.identity.actors import validate_actor
from modules.tasks.command_support import TaskCommandContext, lock_task_access, update_task
from modules.tasks.guards import check_ordinary_progress, check_task_revisions, task_resource
from packages.contracts.agent.runtime import RuntimeStartRequest
from packages.contracts.agent.sessions import (
    AgentSessionInputView,
    AgentSessionMessageResult,
    DeleteSessionMessageRequest,
    SendSessionMessageRequest,
    UpdateSessionMessageRequest,
)
from packages.contracts.common.primitives import Contract, Identifier
from packages.contracts.identity.auth import CommandEnvelope, CommandIntent, request_digest
from .session_input_continuation import (
    build_continuation_request_in_uow,
    dump_model_override,
    enqueue_and_emit_run_in_uow,
    open_session_wait_id,
    parse_model_override,
)
from .session_store import append_session_turn_in_uow, reset_session_continue_rounds_in_uow
from .tables import agent_runs, agent_session_inputs, agent_sessions

_MAX_PENDING_INPUTS = 64
_MAX_CONTENT_CHARS = 16384
_IDLE_SESSION_STATES = frozenset({"idle", "waiting_input", "paused", "failed"})
_ACTIVE_SESSION_STATES = frozenset({"queued", "running", "waiting_external"})


class _SendMessageDigestBody(Contract):
    session_id: Identifier
    request: SendSessionMessageRequest


class _UpdateMessageDigestBody(Contract):
    session_id: Identifier
    input_id: Identifier
    request: UpdateSessionMessageRequest


class _DeleteMessageDigestBody(Contract):
    session_id: Identifier
    input_id: Identifier
    request: DeleteSessionMessageRequest


def _sanitize_content(content: str) -> str:
    cleaned = safe_context_text(content).replace("\x00", "").strip()
    return (cleaned or "[REDACTED]")[:_MAX_CONTENT_CHARS]


def _row_to_view(row: Mapping[str, Any]) -> AgentSessionInputView:
    sender_kind = "agent" if row["sender_kind"] == "parent_agent" else row["sender_kind"]
    return AgentSessionInputView(
        input_id=row["input_id"], session_id=row["session_id"], sender_kind=sender_kind,
        sender_id=row["sender_id"], mode=row["mode"],
        interrupt_streaming=bool(row["interrupt_streaming"]), content=row["content"],
        model_override=parse_model_override(row["model_override_json"]), state=row["state"],
        consumed_by_run_id=row["consumed_by_run_id"], created_at=row["created_at"],
        updated_at=row["updated_at"], consumed_at=row["consumed_at"],
    )


def _notify_inputs(connection: Connection, session_id: str, active_run_id: str | None = None) -> None:
    notify_in_uow(connection, AGENT_INPUTS_CHANNEL, session_id)
    notify_in_uow(connection, AGENT_STREAM_CHANNEL, session_id)
    if active_run_id is not None:
        notify_in_uow(connection, AGENT_STREAM_CHANNEL, active_run_id)


def _active_run_id(connection: Connection, session_id: str, *, for_update: bool = False) -> str | None:
    query = select(agent_runs.c.run_id).where(
        agent_runs.c.session_id == session_id, agent_runs.c.state.in_(("queued", "running")),
    ).limit(1)
    return connection.scalar(query.with_for_update() if for_update else query)


def _lock_task_session(connection: Connection, task_id: str, session_id: str) -> Mapping[str, Any]:
    session = connection.execute(
        select(agent_sessions).where(
            agent_sessions.c.session_id == session_id,
            agent_sessions.c.task_id == task_id,
            agent_sessions.c.deleted_at.is_(None),
        ).with_for_update()
    ).mappings().one_or_none()
    if session is None:
        raise TaskBoundaryError("agent_session_not_found", status_code=404)
    return session


def _lock_pending_input(connection: Connection, task_id: str, session_id: str, input_id: str) -> Mapping[str, Any]:
    row = connection.execute(
        select(agent_session_inputs).where(
            agent_session_inputs.c.input_id == input_id,
            agent_session_inputs.c.session_id == session_id,
            agent_session_inputs.c.task_id == task_id,
        ).with_for_update()
    ).mappings().one_or_none()
    if row is None:
        raise TaskBoundaryError("agent_session_input_not_found", status_code=404)
    if row["state"] != "pending":
        raise TaskBoundaryError("agent_session_input_not_pending", status_code=409)
    return row


def _run_message_command(
    engine, actor, *, task_id: str, session_id: str, input_id: str | None,
    schema: str, expected_version: int, idempotency_key: str, runtime_role: str,
    digest_body: Contract, handler: Callable[[TaskCommandContext], tuple[int, AgentSessionMessageResult]],
) -> tuple[int, AgentSessionMessageResult]:
    validate_actor(actor)
    with UnitOfWork(engine) as uow:
        assert_runtime_ready(uow.connection, role=runtime_role)
        task, authorization = lock_task_access(uow, actor, task_id, "task.command")
        resource = task_resource(task)
        intent = CommandIntent(
            request_schema_revision=schema, caller=actor.principal, scope=resource.scope,
            target=resource.target_scope, action="task.command", expected_resource_revision=expected_version,
        )
        envelope = CommandEnvelope(
            **intent.model_dump(), command_id=uuid4().hex, idempotency_key=idempotency_key,
            request_digest=request_digest(intent, digest_body),
        )
        previous = lock_and_get(uow.connection, envelope)
        if previous is not None:
            return previous.status_code, AgentSessionMessageResult.model_validate(previous.result)

        context = TaskCommandContext(uow, actor, task, authorization, envelope)
        try:
            with uow.connection.begin_nested():
                status_code, result = handler(context)
                save_result(uow.connection, envelope, result, status_code=status_code,
                            authorization=authorization.envelope)
                return status_code, result
        except TaskBoundaryError as error:
            rejected = AgentSessionMessageResult(
                command_id=envelope.command_id, task_id=task_id, session_id=session_id,
                input_id=input_id, code=error.code, state="rejected",
            )
            save_result(uow.connection, envelope, rejected, status_code=error.status_code,
                        authorization=authorization.envelope)
            return error.status_code, rejected


def _insert_input_row(
    context: TaskCommandContext, *, session_id: str, request: SendSessionMessageRequest,
    content: str, state: str, run_id: str | None = None,
) -> Mapping[str, Any]:
    now = context.uow.connection.scalar(select(func.clock_timestamp()))
    sender_kind = "human" if context.actor.principal.kind == "human" else "parent_agent"
    return context.uow.connection.execute(
        insert(agent_session_inputs).values(
            input_id="input-" + uuid4().hex, session_id=session_id, task_id=context.task["task_id"],
            source_command_id=context.envelope.command_id, sender_kind=sender_kind,
            sender_id=context.actor.principal.subject_id, mode=request.mode,
            interrupt_streaming=request.interrupt_streaming, content=content,
            model_override_json=dump_model_override(request.model_override), state=state,
            consumed_by_run_id=run_id, created_at=now, updated_at=now,
            consumed_at=now if state == "consumed" else None,
        ).returning(*agent_session_inputs.c)
    ).mappings().one()


def _queue_pending_message_in_uow(
    context: TaskCommandContext, *, session_id: str, request: SendSessionMessageRequest, active_run_id: str | None,
) -> tuple[int, AgentSessionMessageResult]:
    connection = context.uow.connection
    pending_count = int(connection.scalar(
        select(func.count()).select_from(agent_session_inputs)
        .where(agent_session_inputs.c.session_id == session_id, agent_session_inputs.c.state == "pending")
    ) or 0)
    if pending_count >= _MAX_PENDING_INPUTS:
        raise TaskBoundaryError("agent_session_input_queue_full", status_code=409)
    row = _insert_input_row(
        context, session_id=session_id, request=request, content=_sanitize_content(request.content), state="pending",
    )
    connection.execute(
        update(agent_sessions).where(agent_sessions.c.session_id == session_id).values(last_activity_at=row["created_at"])
    )
    _notify_inputs(connection, session_id, active_run_id)
    update_task(context)
    return 202, AgentSessionMessageResult(
        command_id=context.envelope.command_id, task_id=context.task["task_id"], session_id=session_id,
        input_id=row["input_id"], code="agent_session_message_queued", state="queued",
        run_id=active_run_id, input=_row_to_view(row),
    )


def _start_idle_message_run_in_uow(
    context: TaskCommandContext, client, *, session: Mapping[str, Any], request: SendSessionMessageRequest,
    engineering_registration=None, preview_installation=None,
) -> tuple[int, AgentSessionMessageResult]:
    connection = context.uow.connection
    session_id = session["session_id"]
    previous_start = connection.scalar(
        select(agent_runs.c.start_json)
        .where(agent_runs.c.session_id == session_id)
        .order_by(agent_runs.c.created_at.desc(), agent_runs.c.run_id.desc())
        .limit(1)
    )
    if previous_start is None:
        raise TaskBoundaryError("agent_session_has_no_previous_run", status_code=409)
    old = RuntimeStartRequest.model_validate(previous_start)
    content = _sanitize_content(request.content)
    new_run_id = "agent-msg-" + context.envelope.command_id
    next_request = build_continuation_request_in_uow(
        context.uow, actor=context.actor, task=context.task, session=session,
        authorization=context.authorization, old=old, new_run_id=new_run_id, content=content,
        override=request.model_override, sender_is_human=context.actor.principal.kind == "human",
        force_start_developer_work=True,
        engineering_registration=engineering_registration, preview_installation=preview_installation,
    )
    reset_session_continue_rounds_in_uow(connection, session_id=session_id)
    update_task(context)
    enqueue_and_emit_run_in_uow(
        context.uow, client, command_id=context.envelope.command_id,
        task=context.task, session=session, next_request=next_request,
    )
    row = _insert_input_row(
        context, session_id=session_id, request=request, content=content, state="consumed", run_id=new_run_id,
    )
    view = _row_to_view(row)
    append_session_turn_in_uow(
        connection, session_id=session_id, kind="user_message", run_id=new_run_id,
        input_id=row["input_id"],
        payload={"text": content, "sender_kind": view.sender_kind, "mode": request.mode},
    )
    return 202, AgentSessionMessageResult(
        command_id=context.envelope.command_id, task_id=context.task["task_id"], session_id=session_id,
        input_id=row["input_id"], code="agent_session_message_started", state="started",
        run_id=new_run_id, input=view,
    )


def send_session_message(
    engine, client, actor, task_id: str, session_id: str, request: SendSessionMessageRequest, *,
    idempotency_key: str, runtime_role: str = "api",
    engineering_registration=None, preview_installation=None,
) -> tuple[int, AgentSessionMessageResult]:
    """向会话发送消息：活跃或等待时入队待消费，空闲时立即入队新 Run 续聊。"""
    def _handle(context: TaskCommandContext) -> tuple[int, AgentSessionMessageResult]:
        check_ordinary_progress(
            context.task, expected_version=request.expected_version,
            expected_control_revision=request.expected_control_revision,
            expected_input_validity_revision=request.expected_input_validity_revision,
        )
        session = _lock_task_session(context.uow.connection, task_id, session_id)
        active_run_id = _active_run_id(context.uow.connection, session_id, for_update=True)
        open_wait_id = open_session_wait_id(context.uow.connection, session_id)
        if active_run_id is not None or open_wait_id is not None or session["state"] in _ACTIVE_SESSION_STATES:
            return _queue_pending_message_in_uow(
                context, session_id=session_id, request=request, active_run_id=active_run_id,
            )
        if session["state"] not in _IDLE_SESSION_STATES:
            raise TaskBoundaryError("agent_session_not_accepting_input", status_code=409)
        return _start_idle_message_run_in_uow(
            context, client, session=session, request=request,
            engineering_registration=engineering_registration, preview_installation=preview_installation,
        )

    return _run_message_command(
        engine, actor, task_id=task_id, session_id=session_id, input_id=None,
        schema="agent-session-message-send-r1", expected_version=request.expected_version,
        idempotency_key=idempotency_key, runtime_role=runtime_role,
        digest_body=_SendMessageDigestBody(session_id=session_id, request=request), handler=_handle,
    )


def update_session_message(
    engine, actor, task_id: str, session_id: str, input_id: str, request: UpdateSessionMessageRequest, *,
    idempotency_key: str, runtime_role: str = "api",
) -> tuple[int, AgentSessionMessageResult]:
    """修改尚未消费的会话消息内容、投递模式、流式打断标记或模型覆写。"""
    def _handle(context: TaskCommandContext) -> tuple[int, AgentSessionMessageResult]:
        check_ordinary_progress(
            context.task, expected_version=request.expected_version,
            expected_control_revision=request.expected_control_revision,
            expected_input_validity_revision=request.expected_input_validity_revision,
            allowed_states=("active", "paused"),
        )
        _lock_task_session(context.uow.connection, task_id, session_id)
        active_run_id = _active_run_id(context.uow.connection, session_id)
        row = _lock_pending_input(context.uow.connection, task_id, session_id, input_id)
        new_mode = request.mode if request.mode is not None else row["mode"]
        if request.interrupt_streaming is not None:
            if request.interrupt_streaming and new_mode != "steer":
                raise TaskBoundaryError("session_message_interrupt_requires_steer", status_code=422)
            new_interrupt = request.interrupt_streaming
        else:
            new_interrupt = False if new_mode != "steer" else bool(row["interrupt_streaming"])
        new_content = _sanitize_content(request.content) if request.content is not None else row["content"]
        new_override = (
            dump_model_override(request.model_override)
            if "model_override" in request.model_fields_set else row["model_override_json"]
        )
        updated = context.uow.connection.execute(
            update(agent_session_inputs).where(agent_session_inputs.c.input_id == input_id)
            .values(content=new_content, mode=new_mode, interrupt_streaming=new_interrupt,
                    model_override_json=new_override, updated_at=func.clock_timestamp())
            .returning(*agent_session_inputs.c)
        ).mappings().one()
        _notify_inputs(context.uow.connection, session_id, active_run_id)
        update_task(context)
        return 200, AgentSessionMessageResult(
            command_id=context.envelope.command_id, task_id=task_id, session_id=session_id,
            input_id=input_id, code="agent_session_message_updated", state="updated",
            run_id=active_run_id, input=_row_to_view(updated),
        )

    return _run_message_command(
        engine, actor, task_id=task_id, session_id=session_id, input_id=input_id,
        schema="agent-session-message-update-r1", expected_version=request.expected_version,
        idempotency_key=idempotency_key, runtime_role=runtime_role,
        digest_body=_UpdateMessageDigestBody(session_id=session_id, input_id=input_id, request=request),
        handler=_handle,
    )


def delete_session_message(
    engine, actor, task_id: str, session_id: str, input_id: str, request: DeleteSessionMessageRequest, *,
    idempotency_key: str, runtime_role: str = "api",
) -> tuple[int, AgentSessionMessageResult]:
    """撤回尚未消费的待发会话消息并标记为 cancelled。"""
    def _handle(context: TaskCommandContext) -> tuple[int, AgentSessionMessageResult]:
        check_task_revisions(
            context.task, expected_version=request.expected_version,
            expected_control_revision=request.expected_control_revision,
            expected_input_validity_revision=request.expected_input_validity_revision,
        )
        _lock_task_session(context.uow.connection, task_id, session_id)
        active_run_id = _active_run_id(context.uow.connection, session_id)
        _lock_pending_input(context.uow.connection, task_id, session_id, input_id)
        cancelled = context.uow.connection.execute(
            update(agent_session_inputs).where(agent_session_inputs.c.input_id == input_id)
            .values(state="cancelled", updated_at=func.clock_timestamp())
            .returning(*agent_session_inputs.c)
        ).mappings().one()
        _notify_inputs(context.uow.connection, session_id, active_run_id)
        update_task(context)
        return 200, AgentSessionMessageResult(
            command_id=context.envelope.command_id, task_id=task_id, session_id=session_id,
            input_id=input_id, code="agent_session_message_cancelled", state="cancelled",
            run_id=active_run_id, input=_row_to_view(cancelled),
        )

    return _run_message_command(
        engine, actor, task_id=task_id, session_id=session_id, input_id=input_id,
        schema="agent-session-message-delete-r1", expected_version=request.expected_version,
        idempotency_key=idempotency_key, runtime_role=runtime_role,
        digest_body=_DeleteMessageDigestBody(session_id=session_id, input_id=input_id, request=request),
        handler=_handle,
    )
