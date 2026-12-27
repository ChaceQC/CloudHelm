"""Developer questions and inbox deliveries under the caller's Task lock."""

from hashlib import sha256

import rfc8785
from sqlalchemy import func, insert, select, update
from sqlalchemy.engine import Connection

from database.uow import UnitOfWork
from modules.common.errors import TaskBoundaryError
from modules.common.text_safety import safe_context_text, secret_context_path
from modules.tasks.message_tables import agent_inbox_deliveries, agent_messages
from modules.workflow.hooks import require_hook
from packages.contracts.agent.runtime import RuntimeStartRequest
from packages.contracts.tasks.messages import Message, MessageView, SendMessage

_message = agent_messages.c
_delivery = agent_inbox_deliveries.c
_views = select(
    agent_messages,
    _delivery.state,
    _delivery.delivered_at,
    _delivery.processed_at,
).join(agent_inbox_deliveries, _delivery.message_id == _message.message_id)


def _attach_sender_keys(connection: Connection, rows) -> list[dict]:
    items = [dict(row) for row in rows]
    if not items:
        return []
    run_ids = tuple(dict.fromkeys(item["from_run_id"] for item in items if item.get("from_run_id")))
    sender_keys = require_hook("agent_runtime.read_run_sender_keys")(connection, run_ids) if run_ids else {}
    for item in items:
        item["sender_key"] = sender_keys.get(item["from_run_id"])
    return items


def _participants(connection, request, recipient_key):
    incoming, spec = request.runtime_input, request.context.work_item_spec
    sender = spec.assignment if spec else None
    if (request.policy.role != "developer" or sender is None or sender.key == "integration"
            or recipient_key in {sender.key, "integration"}):
        raise TaskBoundaryError("agent_message_participants_invalid")
    recipient_session_id = require_hook("agent_runtime.validate_message_participants")(
        connection,
        task_id=incoming.task_id,
        sender_key=sender.key,
        sender_work_item_id=request.context.work_item_id,
        sender_session_id=incoming.session_id,
        recipient_key=recipient_key,
    )
    if recipient_session_id is None:
        raise TaskBoundaryError("agent_message_participants_invalid")
    return sender, recipient_session_id


def send_message_in_uow(uow: UnitOfWork, request: RuntimeStartRequest, query: SendMessage) -> MessageView:
    """The authorized Run holds the Task lock through send and any wake-up decision."""
    connection, incoming = uow.connection, request.runtime_input
    sender, recipient = _participants(connection, request, query.recipient_key)
    body = safe_context_text(query.body)
    if "\x00" in body or len(body) > 4096:
        raise TaskBoundaryError("agent_message_body_invalid", status_code=422)
    if query.path and (secret_context_path(query.path) or safe_context_text(query.path) != query.path):
        raise TaskBoundaryError("agent_message_path_invalid", status_code=422)

    message_id = "msg-" + sha256(rfc8785.dumps([incoming.session_id, query.message_id])).hexdigest()
    thread_id = query.reply_to or message_id
    values = dict(message_id=message_id, task_id=incoming.task_id, sender_session_id=incoming.session_id,
                  recipient_session_id=recipient, recipient_key=query.recipient_key,
                  kind="answer" if query.reply_to else "question",
                  conversation_id=thread_id, correlation_id=thread_id, body=body, path=query.path,
                  plan_revision=sender.plan_revision, contract_revision=sender.contract_revision)
    lookup = _views.where(_message.message_id == message_id)
    previous_raw = connection.execute(lookup).mappings().one_or_none()
    if previous_raw is not None:
        previous = _attach_sender_keys(connection, (previous_raw,))[0]
        if any(previous[name] != value for name, value in values.items()):
            raise TaskBoundaryError("agent_message_identity_conflict")
        return MessageView.model_validate(previous)

    if query.reply_to:
        question = connection.scalar(select(_message.message_id).where(
            _message.message_id == thread_id, _message.kind == "question", _message.task_id == incoming.task_id,
            _message.sender_session_id == recipient, _message.recipient_session_id == incoming.session_id))
        if question is None:
            raise TaskBoundaryError("agent_question_not_found", status_code=404)
        if connection.scalar(select(_message.message_id).where(
                _message.kind == "answer", _message.correlation_id == thread_id)):
            raise TaskBoundaryError("agent_question_already_answered")
        mark_processed(connection, incoming.task_id, incoming.session_id, thread_id)

    connection.execute(insert(agent_messages).values(**values, from_run_id=incoming.run_id))
    connection.execute(insert(agent_inbox_deliveries).values(
        message_id=message_id, recipient_session_id=recipient, state="queued"))
    saved = _attach_sender_keys(connection, (connection.execute(lookup).mappings().one(),))[0]
    return MessageView.model_validate(saved)


def developer_contacts(connection: Connection, request: RuntimeStartRequest) -> dict:
    """提示当前可以联系的开发项和未处理的来信，不在这里标记送达。"""
    incoming = request.runtime_input
    peers = require_hook("agent_runtime.list_peer_developer_keys")(
        connection, task_id=incoming.task_id, exclude_session_id=incoming.session_id,
    )
    count = connection.scalar(select(func.count()).select_from(agent_inbox_deliveries).where(
        _delivery.recipient_session_id == incoming.session_id, _delivery.state != "processed"))
    return {"developers": peers, "unprocessed_messages": count}


def task_messages(connection: Connection, task_id: str) -> tuple[tuple[MessageView, ...], bool]:
    """按最近有消息的 16 个问题展示，每条回复都带上原问题。"""
    threads = connection.scalars(select(_message.correlation_id).where(_message.task_id == task_id)
        .group_by(_message.correlation_id).order_by(func.max(_message.created_at).desc(), _message.correlation_id)
        .limit(17)).all()
    if not threads:
        return (), False
    rows = connection.execute(_views.where(_message.task_id == task_id, _message.correlation_id.in_(threads[:16]))
        .order_by(_message.created_at, _message.message_id)).mappings().all()
    attached = _attach_sender_keys(connection, rows)
    return tuple(MessageView.model_validate(row) for row in attached), len(threads) > 16


def read_inbox(connection: Connection, task_id: str, session_id: str, *, deliver=False) -> tuple[MessageView, ...]:
    scope = (_message.task_id == task_id, _delivery.recipient_session_id == session_id)
    if deliver:
        connection.execute(update(agent_inbox_deliveries).where(
            *scope, _message.message_id == _delivery.message_id, _delivery.state == "queued",
        ).values(state="delivered", delivered_at=func.statement_timestamp()))
    rows = connection.execute(_views.where(*scope).order_by(_message.created_at, _message.message_id)).mappings().all()
    attached = _attach_sender_keys(connection, rows)
    return tuple(MessageView.model_validate(row) for row in attached)


def mark_processed(connection: Connection, task_id: str, session_id: str, message_id: str) -> MessageView:
    scope = (_message.task_id == task_id, _delivery.recipient_session_id == session_id,
             _delivery.message_id == message_id)
    now = func.statement_timestamp()
    connection.execute(update(agent_inbox_deliveries).where(
        *scope, _message.message_id == _delivery.message_id, _delivery.state != "processed",
    ).values(state="processed", delivered_at=func.coalesce(_delivery.delivered_at, now), processed_at=now))
    row = connection.execute(_views.where(*scope)).mappings().one_or_none()
    if row is None:
        raise TaskBoundaryError("agent_message_not_found", status_code=404)
    attached = _attach_sender_keys(connection, (row,))[0]
    return MessageView.model_validate(attached)


def read_answer(connection: Connection, task_id: str, session_id: str, question_id: str, *,
                process=False) -> Message | None:
    recipient = connection.scalar(select(_message.recipient_session_id).where(
        _message.task_id == task_id, _message.sender_session_id == session_id,
        _message.message_id == question_id, _message.kind == "question"))
    if recipient is None:
        raise TaskBoundaryError("agent_question_not_found", status_code=404)
    row = connection.execute(select(agent_messages).where(
        _message.task_id == task_id, _message.recipient_session_id == session_id,
        _message.sender_session_id == recipient, _message.kind == "answer", _message.correlation_id == question_id,
    )).mappings().one_or_none()
    if row is None:
        return None
    attached = _attach_sender_keys(connection, (row,))[0]
    answer = Message.model_validate(attached)
    if process:
        mark_processed(connection, task_id, session_id, answer.message_id)
    return answer
