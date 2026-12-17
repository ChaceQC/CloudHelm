"""Questions and replies between the developers of a confirmed work plan."""

from typing import Literal

from pydantic import Field

from packages.contracts.p0.decision_common import Contract, Identifier, Revision
from packages.contracts.p0.engineering_contracts import UtcTimestamp
from packages.contracts.p2.work_plan import AssignmentKey, NonBlankText, WritablePath


class SendMessage(Contract):
    """Reuse the same short ID when retrying a send in this session."""

    message_id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
    recipient_key: AssignmentKey
    body: NonBlankText
    path: WritablePath | None = None
    reply_to: Identifier | None = Field(default=None, pattern=r"^msg-[0-9a-f]{64}$")


class AwaitAnswer(Contract):
    question_id: Identifier = Field(pattern=r"^msg-[0-9a-f]{64}$")


class ProcessMessage(Contract):
    message_id: Identifier = Field(pattern=r"^msg-[0-9a-f]{64}$")


class InboxQuery(Contract):
    """Read messages delivered to this developer."""


class Message(Contract):
    """The immutable part also used to resume a session waiting for an answer."""

    message_id: Identifier
    task_id: Identifier
    sender_session_id: Identifier
    sender_key: AssignmentKey
    recipient_key: AssignmentKey
    recipient_session_id: Identifier
    from_run_id: Identifier
    kind: Literal["question", "answer"]
    conversation_id: Identifier
    correlation_id: Identifier
    body: NonBlankText
    path: str | None
    plan_revision: Revision
    contract_revision: Revision
    created_at: UtcTimestamp


class MessageView(Message):
    state: Literal["queued", "delivered", "processed"]
    delivered_at: UtcTimestamp | None
    processed_at: UtcTimestamp | None
