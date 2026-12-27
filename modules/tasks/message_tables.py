"""Session questions, answers and inbox delivery state."""

from sqlalchemy import (
    BigInteger, CheckConstraint, Column, DateTime, ForeignKey, ForeignKeyConstraint,
    Index, String, Table, UniqueConstraint, func, text,
)

from database.metadata import metadata


agent_messages = Table(
    "agent_messages", metadata,
    Column("message_id", String(160), primary_key=True),
    Column("task_id", String(160), ForeignKey("cloudhelm.tasks.task_id"), nullable=False),
    Column("sender_session_id", String(160), ForeignKey("cloudhelm.agent_sessions.session_id"), nullable=False),
    Column("recipient_session_id", String(160), ForeignKey("cloudhelm.agent_sessions.session_id"), nullable=False),
    Column("recipient_key", String(32), nullable=False),
    Column("from_run_id", String(160), ForeignKey("cloudhelm.agent_runs.run_id"), nullable=False),
    Column("kind", String(16), nullable=False),
    Column("conversation_id", String(160), nullable=False),
    Column("correlation_id", String(160), nullable=False),
    Column("body", String(4096), nullable=False),
    Column("path", String(1024)),
    Column("plan_revision", BigInteger, nullable=False),
    Column("contract_revision", BigInteger, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    CheckConstraint("sender_session_id <> recipient_session_id", name="distinct_sessions"),
    CheckConstraint("plan_revision BETWEEN 0 AND 9007199254740991", name="plan_revision"),
    CheckConstraint("contract_revision BETWEEN 0 AND 9007199254740991", name="contract_revision"),
    CheckConstraint(
        "conversation_id = correlation_id AND ((kind = 'question' AND correlation_id = message_id) "
        "OR (kind = 'answer' AND correlation_id <> message_id))", name="question_reference",
    ),
    # Only the question has message_id = conversation_id within this task.
    UniqueConstraint("task_id", "message_id", "conversation_id", name="uq_agent_messages_task_thread"),
    ForeignKeyConstraint(
        ["task_id", "correlation_id", "conversation_id"],
        ["cloudhelm.agent_messages.task_id", "cloudhelm.agent_messages.message_id", "cloudhelm.agent_messages.conversation_id"],
        name="fk_agent_messages_question",
    ),
    UniqueConstraint("message_id", "recipient_session_id", name="uq_agent_messages_recipient"),
)
Index(
    "uq_agent_messages_answer", agent_messages.c.correlation_id, unique=True,
    postgresql_where=text("kind = 'answer'"),
)

agent_inbox_deliveries = Table(
    "agent_inbox_deliveries", metadata,
    Column("message_id", String(160), primary_key=True),
    Column("recipient_session_id", String(160), primary_key=True),
    Column("state", String(16), nullable=False, server_default="queued"),
    Column("delivered_at", DateTime(timezone=True)),
    Column("processed_at", DateTime(timezone=True)),
    ForeignKeyConstraint(
        ["message_id", "recipient_session_id"],
        ["cloudhelm.agent_messages.message_id", "cloudhelm.agent_messages.recipient_session_id"],
        name="fk_agent_inbox_deliveries_recipient",
    ),
    CheckConstraint(
        "(state = 'queued' AND delivered_at IS NULL AND processed_at IS NULL) OR "
        "(state = 'delivered' AND delivered_at IS NOT NULL AND processed_at IS NULL) OR "
        "(state = 'processed' AND delivered_at IS NOT NULL AND processed_at IS NOT NULL)", name="state",
    ),
    Index("ix_agent_inbox_deliveries_recipient_state", "recipient_session_id", "state"),
)
