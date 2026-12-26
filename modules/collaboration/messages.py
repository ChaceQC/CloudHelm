"""Developer questions and inbox deliveries under the caller's Task lock."""

from hashlib import sha256

import rfc8785
from sqlalchemy import func, insert, select, update
from sqlalchemy.engine import Connection

from database.uow import UnitOfWork
from modules.agent_runtime.source_context import safe_context_text, secret_context_path
from modules.agent_runtime.tables import agent_runs, agent_sessions
from modules.collaboration.errors import TaskBoundaryError
from modules.collaboration.message_tables import agent_inbox_deliveries, agent_messages
from modules.collaboration.tables import tasks, work_items
from packages.contracts.agent.runtime import RuntimeStartRequest
from packages.contracts.tasks.messages import Message, MessageView, SendMessage


_message = agent_messages.c
_delivery = agent_inbox_deliveries.c
_sender = agent_runs.c.start_json["context"]["work_item_spec"]["assignment"]["key"].astext
_messages = select(agent_messages, _sender.label("sender_key")).join(
    agent_runs, agent_runs.c.run_id == _message.from_run_id)
_views = _messages.add_columns(_delivery.state, _delivery.delivered_at, _delivery.processed_at).join(
    agent_inbox_deliveries, _delivery.message_id == _message.message_id)


def _participants(connection, request, recipient_key):
    incoming, spec = request.runtime_input, request.context.work_item_spec
    sender = spec.assignment if spec else None
    if (request.policy.role != "developer" or sender is None or sender.key == "integration"
            or recipient_key in {sender.key, "integration"}):
        raise TaskBoundaryError("agent_message_participants_invalid")

    item, session = work_items.c, agent_sessions.c
    assignment = item.run_requirements_json["assignment"]
    key = assignment["key"].astext
    developer = select(agent_runs.c.run_id).where(
        agent_runs.c.session_id == session.session_id,
        agent_runs.c.start_json["policy"]["role"].astext == "developer",
        agent_runs.c.start_json["context"]["work_item_id"].astext == item.work_item_id,
    ).exists()
    rows = connection.execute(select(key.label("key"), item.work_item_id, item.owner_session_id)
        .select_from(work_items.join(tasks, tasks.c.task_id == item.task_id)
                     .join(agent_sessions, session.session_id == item.owner_session_id))
        .where(item.task_id == incoming.task_id, item.declaration_id == tasks.c.declaration_id,
               session.task_id == incoming.task_id, session.deleted_at.is_(None), developer,
               item.state.not_in(("accepted", "failed", "cancelled")),
               key.in_((sender.key, recipient_key)), assignment["command_id"].astext == sender.command_id,
               assignment["plan_revision"].astext == str(sender.plan_revision),
               assignment["contract_revision"].astext == str(sender.contract_revision)))
    members = {row.key: row for row in rows}
    source, target = members.get(sender.key), members.get(recipient_key)
    if (source is None or source.work_item_id != request.context.work_item_id
            or source.owner_session_id != incoming.session_id or target is None
            or target.owner_session_id == incoming.session_id):
        raise TaskBoundaryError("agent_message_participants_invalid")
    return sender, target.owner_session_id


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
    previous = connection.execute(lookup).mappings().one_or_none()
    if previous is not None:
        if any(previous[name] != value for name, value in values.items()):
            raise TaskBoundaryError("agent_message_identity_conflict")
        return MessageView.model_validate(previous)

    if query.reply_to:
        question = connection.scalar(select(_message.message_id).where(
            _message.message_id == thread_id, _message.kind == "question", _message.task_id == incoming.task_id,
            _message.sender_session_id == recipient, _message.recipient_session_id == incoming.session_id,
            _message.plan_revision == sender.plan_revision, _message.contract_revision == sender.contract_revision))
        if question is None:
            raise TaskBoundaryError("agent_question_not_found", status_code=404)
        if connection.scalar(select(_message.message_id).where(
                _message.kind == "answer", _message.correlation_id == thread_id)):
            raise TaskBoundaryError("agent_question_already_answered")
        mark_processed(connection, incoming.task_id, incoming.session_id, thread_id)

    connection.execute(insert(agent_messages).values(**values, from_run_id=incoming.run_id))
    connection.execute(insert(agent_inbox_deliveries).values(
        message_id=message_id, recipient_session_id=recipient, state="queued"))
    return MessageView.model_validate(connection.execute(lookup).mappings().one())


def developer_contacts(connection: Connection, request: RuntimeStartRequest) -> dict:
    """提示当前可以联系的开发项和未处理的来信，不在这里标记送达。"""
    incoming, item = request.runtime_input, work_items.c
    key = item.run_requirements_json["assignment"]["key"].astext
    peers = connection.scalars(select(key).join(agent_sessions, agent_sessions.c.session_id == item.owner_session_id)
        .where(item.task_id == incoming.task_id, item.owner_session_id != incoming.session_id,
               agent_sessions.c.deleted_at.is_(None), item.state.not_in(("accepted", "failed", "cancelled")),
               key != "integration").order_by(key)).all()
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
        .order_by(_message.created_at, _message.message_id))
    return tuple(MessageView.model_validate(row) for row in rows.mappings()), len(threads) > 16


def read_inbox(connection: Connection, task_id: str, session_id: str, *, deliver=False) -> tuple[MessageView, ...]:
    scope = (_message.task_id == task_id, _delivery.recipient_session_id == session_id)
    if deliver:
        connection.execute(update(agent_inbox_deliveries).where(
            *scope, _message.message_id == _delivery.message_id, _delivery.state == "queued",
        ).values(state="delivered", delivered_at=func.statement_timestamp()))
    rows = connection.execute(_views.where(*scope).order_by(_message.created_at, _message.message_id))
    return tuple(MessageView.model_validate(row) for row in rows.mappings())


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
    return MessageView.model_validate(row)


def read_answer(connection: Connection, task_id: str, session_id: str, question_id: str, *,
                process=False) -> Message | None:
    recipient = connection.scalar(select(_message.recipient_session_id).where(
        _message.task_id == task_id, _message.sender_session_id == session_id,
        _message.message_id == question_id, _message.kind == "question"))
    if recipient is None:
        raise TaskBoundaryError("agent_question_not_found", status_code=404)
    row = connection.execute(_messages.where(
        _message.task_id == task_id, _message.recipient_session_id == session_id,
        _message.sender_session_id == recipient, _message.kind == "answer", _message.correlation_id == question_id,
    )).mappings().one_or_none()
    if row is None:
        return None
    answer = Message.model_validate(row)
    if process:
        mark_processed(connection, task_id, session_id, answer.message_id)
    return answer
