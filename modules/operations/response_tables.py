"""记录故障处置关联记录与自动恢复编排状态。"""

from sqlalchemy import (
    BigInteger, CheckConstraint, Column, DateTime, ForeignKey, Index,
    String, Table, UniqueConstraint, func, text,
)
from sqlalchemy.dialects.postgresql import JSONB

from database.metadata import metadata

incident_responses = Table("incident_responses", metadata,
    Column("response_id", String(160), primary_key=True),
    Column("incident_id", String(160), ForeignKey("cloudhelm.incidents.incident_id"), nullable=False),
    Column("project_id", String(160), ForeignKey("cloudhelm.projects.project_id"), nullable=False),
    Column("binding_id", String(160), ForeignKey("cloudhelm.environment_bindings.binding_id"), nullable=False),
    Column("kind", String(32), nullable=False),
    Column("origin", String(16), nullable=False, server_default="manual"),
    Column("target_kind", String(32), nullable=False),
    Column("target_id", String(160), nullable=False),
    Column("observation_id", String(160), nullable=True),
    Column("observed_at", DateTime(timezone=True), nullable=True),
    Column("environment_revision", BigInteger, nullable=True),
    Column("release_id", String(160), ForeignKey("cloudhelm.releases.release_id"), nullable=True),
    Column("created_by", String(160), nullable=True),
    Column(
        "command_id",
        String(160),
        ForeignKey("cloudhelm.commands.command_id", deferrable=True, initially="DEFERRED"),
        nullable=True,
    ),
    Column("metadata_json", JSONB, nullable=False, server_default=text("'{}'::jsonb")),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    CheckConstraint(
        "kind IN ('investigation', 'restart', 'rollback', 'restore', 'repair', 'backmerge')",
        name="kind",
    ),
    CheckConstraint("origin IN ('manual', 'automatic')", name="origin"),
    UniqueConstraint("incident_id", "kind", "target_kind", "target_id", name="uq_incident_responses_target"),
)
Index("ix_incident_responses_incident", incident_responses.c.incident_id, incident_responses.c.created_at)
Index("ix_incident_responses_target", incident_responses.c.target_kind, incident_responses.c.target_id)

incident_remediation_states = Table("incident_remediation_states", metadata,
    Column("incident_id", String(160), ForeignKey("cloudhelm.incidents.incident_id"), primary_key=True),
    Column("project_id", String(160), ForeignKey("cloudhelm.projects.project_id"), nullable=False),
    Column("binding_id", String(160), ForeignKey("cloudhelm.environment_bindings.binding_id"), nullable=False),
    Column("status", String(32), nullable=False, server_default="active"),
    Column("investigate_count", BigInteger, nullable=False, server_default="0"),
    Column("restart_count", BigInteger, nullable=False, server_default="0"),
    Column("rollback_count", BigInteger, nullable=False, server_default="0"),
    Column("repair_count", BigInteger, nullable=False, server_default="0"),
    Column("rework_attempts_used", BigInteger, nullable=False, server_default="0"),
    Column("rework_attempts_limit", BigInteger, nullable=False, server_default="0"),
    Column("repair_budget_amount", String(25), nullable=True),
    Column("repair_budget_currency", String(3), nullable=True),
    Column("repair_budget_spent", String(25), nullable=False, server_default="0"),
    Column("stop_reason", String(160), nullable=True),
    Column("pending_todo_kind", String(64), nullable=True),
    Column("pending_target_id", String(160), nullable=True),
    Column("last_action_kind", String(32), nullable=True),
    Column("last_response_id", String(160), nullable=True),
    Column("summary_json", JSONB, nullable=False, server_default=text("'{}'::jsonb")),
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    CheckConstraint(
        "status IN ('active', 'waiting_action', 'waiting_observation', 'waiting_human', 'stopped', 'recovered')",
        name="status",
    ),
)
