"""Business-to-workflow mappings and durable autopilot job records."""

from sqlalchemy import (
    BigInteger, CheckConstraint, Column, DateTime, ForeignKey, Index, Integer, String, Table,
    UniqueConstraint, func, text,
)

from database.metadata import BUSINESS_SCHEMA, metadata

workflow_bindings = Table(
    "workflow_bindings", metadata,
    Column("workflow_id", String(160), primary_key=True),
    Column("command_id", String(160), ForeignKey(
        f"{BUSINESS_SCHEMA}.commands.command_id", deferrable=True, initially="DEFERRED"
    ), nullable=False),
    Column("business_kind", String(32), nullable=False),
    Column("business_id", String(160), nullable=False),
    Column("process_type", String(160), nullable=False),
    Column("advance_revision", BigInteger, nullable=False),
    Column("workflow_name", String(160), nullable=False),
    Column("queue_name", String(160), nullable=False),
    Column("application_name", String(160), nullable=False),
    Column("application_version", String(160), nullable=False),
    Column("request_digest", String(71), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    UniqueConstraint(
        "business_kind", "business_id", "process_type", "advance_revision",
        name="uq_workflow_bindings_business_advance",
    ),
    CheckConstraint(
        "business_kind IN ('task', 'project', 'workspace', 'build', 'deployment', 'agent_run', 'autopilot')",
        name="business_kind",
    ),
    CheckConstraint(
        "advance_revision >= 0 AND advance_revision <= 9007199254740991",
        name="advance_revision",
    ),
)

autopilot_jobs = Table(
    "autopilot_jobs", metadata,
    Column("workflow_id", String(160), primary_key=True),
    Column("dedupe_key", String(160), nullable=False, unique=True),
    Column("action", String(64), nullable=False),
    Column("trigger_kind", String(64)),
    Column("related_object_kind", String(32)),
    Column("related_object_id", String(160)),
    Column("subject_kind", String(32), nullable=False),
    Column("subject_id", String(160), nullable=False),
    Column("project_id", String(160), ForeignKey(f"{BUSINESS_SCHEMA}.projects.project_id"), nullable=False),
    Column("source_command_id", String(160), ForeignKey(
        f"{BUSINESS_SCHEMA}.commands.command_id", deferrable=True, initially="DEFERRED",
    ), nullable=False),
    Column("expected_permission_revision", BigInteger, nullable=False),
    Column("expected_control_revision", BigInteger),
    Column("expected_input_validity_revision", BigInteger),
    Column("request_digest", String(71), nullable=False),
    Column("state", String(16), nullable=False, server_default="queued"),
    Column("reason_code", String(64)),
    Column("attempts", Integer, nullable=False, server_default="0"),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Column("finished_at", DateTime(timezone=True)),
    CheckConstraint("subject_kind IN ('task', 'release', 'incident', 'delivery')", name="autopilot_subject_kind"),
    CheckConstraint(
        "state IN ('queued', 'running', 'waiting_user', 'waiting_external', 'ready', 'failed', 'completed')",
        name="autopilot_state",
    ),
    CheckConstraint(
        "expected_permission_revision BETWEEN 1 AND 9007199254740991",
        name="autopilot_permission_revision",
    ),
    CheckConstraint(
        "expected_control_revision IS NULL OR expected_control_revision BETWEEN 0 AND 9007199254740991",
        name="autopilot_control_revision",
    ),
    CheckConstraint(
        "expected_input_validity_revision IS NULL OR expected_input_validity_revision BETWEEN 0 AND 9007199254740991",
        name="autopilot_input_revision",
    ),
    CheckConstraint("attempts >= 0", name="autopilot_attempts"),
    CheckConstraint("request_digest ~ '^sha256:[0-9a-f]{64}$'", name="autopilot_request_digest"),
    CheckConstraint("(related_object_kind IS NULL) = (related_object_id IS NULL)", name="related_pair"),
    CheckConstraint("trigger_kind IS NULL OR trigger_kind ~ '^[a-z][a-z0-9_]{0,63}$'", name="trigger_kind"),
)
Index("ix_autopilot_jobs_project_subject", autopilot_jobs.c.project_id, autopilot_jobs.c.subject_id)
Index(
    "ix_autopilot_jobs_waiting",
    autopilot_jobs.c.project_id,
    autopilot_jobs.c.action,
    autopilot_jobs.c.state,
    autopilot_jobs.c.subject_kind,
    autopilot_jobs.c.subject_id,
    postgresql_where=text("state IN ('waiting_external', 'waiting_user', 'queued', 'running')"),
)
