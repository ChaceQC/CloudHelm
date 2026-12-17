"""The association between a Task wait and one deferred operation call."""

from sqlalchemy import (
    BigInteger, CheckConstraint, Column, DateTime, ForeignKey, Index, String, Table, UniqueConstraint, text,
)

from database.metadata import metadata


agent_operation_waits = Table(
    "agent_operation_waits", metadata,
    Column("wait_condition_id", String(160), ForeignKey("cloudhelm.task_wait_conditions.wait_condition_id"), primary_key=True),
    Column("session_id", String(160), ForeignKey("cloudhelm.agent_sessions.session_id"), nullable=False),
    Column("from_run_id", String(160), ForeignKey("cloudhelm.agent_runs.run_id"), nullable=False),
    Column("tool_call_id", String(160), nullable=False),
    Column("operation_id", String(160), nullable=False),
    Column("control_revision", BigInteger, nullable=False),
    Column("input_validity_revision", BigInteger, nullable=False),
    Column("continuation_run_id", String(160), ForeignKey("cloudhelm.agent_runs.run_id")),
    Column("reply_deadline", DateTime(timezone=True)),
    Column("timed_out_at", DateTime(timezone=True)),
    UniqueConstraint("from_run_id", "tool_call_id", name="uq_agent_operation_wait_call"),
    CheckConstraint("control_revision BETWEEN 0 AND 9007199254740991", name="control_revision"),
    CheckConstraint("input_validity_revision BETWEEN 0 AND 9007199254740991", name="input_revision"),
)
Index(
    "ix_agent_operation_waits_reply_deadline", agent_operation_waits.c.reply_deadline,
    agent_operation_waits.c.wait_condition_id,
    postgresql_where=text("reply_deadline IS NOT NULL AND timed_out_at IS NULL AND continuation_run_id IS NULL"),
)
