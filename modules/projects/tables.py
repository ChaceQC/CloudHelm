"""Project identity, ownership and default automation settings; role grants belong to identity."""

from sqlalchemy import (
    BigInteger, Boolean, CheckConstraint, Column, DateTime, ForeignKey, Index, Integer, String, Table, func, text,
)
from sqlalchemy.dialects.postgresql import JSONB

from database.metadata import metadata


projects = Table(
    "projects", metadata,
    Column("project_id", String(160), primary_key=True),
    Column("name", String(160), nullable=False),
    Column("owner_user_id", String(160), ForeignKey("cloudhelm.users.user_id"), nullable=False),
    Column("revision", BigInteger, nullable=False, server_default="1"),
    Column("default_budget_amount", String(25), nullable=False, server_default="10"),
    Column("default_budget_currency", String(3), nullable=False, server_default="USD"),
    Column("default_collaboration_mode", String(16), nullable=False, server_default="single"),
    Column("max_auto_continue_rounds", Integer, nullable=False, server_default="8"),
    Column("max_auto_rework_attempts", Integer, nullable=False, server_default="3"),
    Column("incident_investigation_budget_amount", String(25), nullable=False, server_default="2"),
    Column("default_deployment_binding_ids", JSONB, nullable=False, server_default=text("'[]'::jsonb")),
    Column("delivery_policy", JSONB, nullable=False, server_default=text("'{}'::jsonb")),
    Column("web_access_enabled", Boolean, nullable=False, server_default=text("false")),
    Column("web_allowed_domains", JSONB(none_as_null=True), nullable=True),
    Column("default_human_test", String(16), nullable=False, server_default="disabled"),
    Column("default_human_test_skip_allowed", Boolean, nullable=False, server_default=text("false")),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    CheckConstraint("length(name) BETWEEN 1 AND 160", name="project_name_length"),
    CheckConstraint("revision BETWEEN 1 AND 9007199254740991", name="project_revision_positive"),
    CheckConstraint(
        "default_budget_amount ~ '^(0|[1-9][0-9]{0,15})(\\.[0-9]{1,8})?$'",
        name="project_default_budget_amount",
    ),
    CheckConstraint("default_budget_currency IN ('USD', 'CNY')", name="project_default_budget_currency"),
    CheckConstraint("default_collaboration_mode IN ('single', 'multi')", name="project_default_collaboration_mode"),
    CheckConstraint("max_auto_continue_rounds BETWEEN 0 AND 32", name="project_max_auto_continue_rounds"),
    CheckConstraint("max_auto_rework_attempts BETWEEN 0 AND 16", name="project_max_auto_rework_attempts"),
    CheckConstraint(
        "incident_investigation_budget_amount ~ '^(0|[1-9][0-9]{0,15})(\\.[0-9]{1,8})?$'",
        name="project_incident_investigation_budget_amount",
    ),
    CheckConstraint(
        "jsonb_typeof(default_deployment_binding_ids) = 'array' "
        "AND octet_length(default_deployment_binding_ids::text) <= 8192",
        name="project_default_deployment_binding_ids",
    ),
    CheckConstraint(
        "web_allowed_domains IS NULL OR ("
        "jsonb_typeof(web_allowed_domains) = 'array' "
        "AND octet_length(web_allowed_domains::text) <= 8192)",
        name="project_web_allowed_domains",
    ),
    CheckConstraint(
        "default_human_test IN ('disabled', 'required')",
        name="project_default_human_test",
    ),
    CheckConstraint(
        "default_human_test = 'required' OR NOT default_human_test_skip_allowed",
        name="project_default_human_test_skip_allowed",
    ),
)

project_deliveries = Table(
    "project_deliveries", metadata,
    Column("delivery_id", String(160), primary_key=True),
    Column("project_id", String(160), ForeignKey("cloudhelm.projects.project_id"), nullable=False),
    Column("task_id", String(160), ForeignKey("cloudhelm.tasks.task_id"), nullable=True, unique=True),
    Column("command_id", String(160), ForeignKey(
        "cloudhelm.commands.command_id", deferrable=True, initially="DEFERRED",
    ), nullable=False, unique=True),
    Column("origin", String(32), nullable=False),
    Column("source_id", String(160), nullable=False),
    Column("source_revision_id", String(160)),
    Column("source_commit", String(64), nullable=False),
    Column("target_branch", String(200), nullable=False),
    Column("release_id", String(160)),
    Column("project_revision", BigInteger, nullable=False),
    Column("policy_json", JSONB, nullable=False),
    Column("binding_ids", JSONB, nullable=False),
    Column("incident_id", String(160), nullable=True),
    Column("parent_delivery_id", String(160), nullable=True),
    Column("source_deployment_id", String(160), nullable=True),
    Column("rework_limit", BigInteger, nullable=True),
    Column("budget_limit_amount", String(25), nullable=True),
    Column("budget_limit_currency", String(3), nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
)
Index("ix_project_deliveries_incident", project_deliveries.c.incident_id)
Index(
    "ix_project_deliveries_binding_ids",
    project_deliveries.c.binding_ids,
    postgresql_using="gin",
)
Index(
    "ix_project_deliveries_project_created",
    project_deliveries.c.project_id,
    project_deliveries.c.created_at.desc(),
    project_deliveries.c.delivery_id.desc(),
)
