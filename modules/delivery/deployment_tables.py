"""Delivery-owned immutable objects, target facts and a single binding control head."""

from sqlalchemy import (
    BigInteger, CheckConstraint, Column, DateTime, ForeignKey, ForeignKeyConstraint, Index, String, Table,
    UniqueConstraint, func,
)
from sqlalchemy.dialects.postgresql import JSONB

from database.metadata import metadata


def _immutable(name, key, *extra_columns):
    return Table(name, metadata,
        Column(key, String(160), primary_key=True),
        Column("project_id", String(160), ForeignKey("cloudhelm.projects.project_id"), nullable=False),
        Column("digest", String(71), nullable=False),
        Column("value_json", JSONB, nullable=False),
        Column("command_id", String(160), ForeignKey("cloudhelm.commands.command_id",
            deferrable=True, initially="DEFERRED"), nullable=False),
        Column("authorization_decision_id", String(160), ForeignKey("cloudhelm.audit_records.decision_id"), nullable=False),
        Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
        *extra_columns,
        CheckConstraint("digest ~ '^sha256:[0-9a-f]{64}$'", name="digest"),
        CheckConstraint("jsonb_typeof(value_json) = 'object' AND octet_length(value_json::text) <= 524288",
                        name="bounded_payload"),
    )


environment_configs = _immutable("environment_configs", "config_revision_id")
deployment_plans = _immutable(
    "deployment_plans",
    "plan_id",
    Column("delivery_id", String(160), ForeignKey("cloudhelm.project_deliveries.delivery_id")),
    Column("binding_id", String(160), nullable=False),
    Column("release_id", String(160), nullable=False),
    Column("config_revision_id", String(160), nullable=False),
)
Index(
    "ix_deployment_plans_project_page",
    deployment_plans.c.project_id,
    deployment_plans.c.created_at,
    deployment_plans.c.plan_id,
)
Index(
    "ix_deployment_plans_binding_page",
    deployment_plans.c.project_id,
    deployment_plans.c.binding_id,
    deployment_plans.c.created_at,
    deployment_plans.c.plan_id,
)
Index(
    "ix_deployment_plans_project_config_revision",
    deployment_plans.c.project_id,
    deployment_plans.c.config_revision_id,
    deployment_plans.c.created_at.desc(),
)
Index(
    "ix_deployment_plans_project_release_binding",
    deployment_plans.c.project_id,
    deployment_plans.c.release_id,
    deployment_plans.c.binding_id,
    deployment_plans.c.created_at.desc(),
)
deployment_approvals = _immutable(
    "deployment_approvals",
    "plan_id",
    Column("operation_id", String(160), nullable=False),
    Column("delivery_id", String(160)),
)
Index("uq_deployment_approvals_operation_id", deployment_approvals.c.operation_id, unique=True)
Index(
    "ix_deployment_approvals_delivery",
    deployment_approvals.c.project_id,
    deployment_approvals.c.delivery_id,
    postgresql_where=deployment_approvals.c.delivery_id.is_not(None),
)
deployment_closeouts = _immutable("deployment_closeouts", "operation_id")

delivery_targets = Table("delivery_targets", metadata,
    Column("project_id", String(160), ForeignKey("cloudhelm.projects.project_id"), primary_key=True),
    Column("target_id", String(160), primary_key=True),
    Column("installation_id", String(160), nullable=False),
    Column("physical_host_id", String(160), nullable=False, index=True),
    Column("registration_json", JSONB, nullable=False),
    Column("digest", String(71), nullable=False),
    Column("executor_reconciliation", JSONB),
    CheckConstraint("octet_length(registration_json::text) <= 16384", name="bounded_registration"),
    CheckConstraint("jsonb_typeof(executor_reconciliation) = 'object' "
                    "AND octet_length(executor_reconciliation::text) <= 4096", name="bounded_executor_reconciliation"),
)

# 每个库只允许登记的 Runner 写入。项目绑定中的安装是该库的只读方。
delivery_archive_stores = Table("delivery_archive_stores", metadata,
    Column("archive_store_id", String(160), primary_key=True),
    Column("physical_host_id", String(160), ForeignKey("cloudhelm.resource_pools.physical_host_id"), nullable=False),
    Column("runner_id", String(160), ForeignKey("cloudhelm.resource_runners.executor_instance_id"), nullable=False,
           unique=True),
)

project_build_bindings = Table("project_build_bindings", metadata,
    Column("project_id", String(160), primary_key=True),
    Column("installation_id", String(160), primary_key=True),
    Column("platform", String(32), primary_key=True),
    Column("target_id", String(160), nullable=False),
    Column("runner_id", String(160), ForeignKey("cloudhelm.resource_runners.executor_instance_id"), nullable=False),
    Column("archive_store_id", String(160), ForeignKey("cloudhelm.delivery_archive_stores.archive_store_id")),
    ForeignKeyConstraint(["project_id", "target_id"],
                         ["cloudhelm.delivery_targets.project_id", "cloudhelm.delivery_targets.target_id"]),
)

environment_bindings = Table("environment_bindings", metadata,
    Column("binding_id", String(160), primary_key=True),
    Column("project_id", String(160), ForeignKey("cloudhelm.projects.project_id"), nullable=False),
    Column("environment_id", String(160), nullable=False),
    Column("target_id", String(160), nullable=False),
    Column("installation_id", String(160), nullable=False),
    Column("value_json", JSONB, nullable=False),
    Column("digest", String(71), nullable=False),
    Column("environment_revision", BigInteger, nullable=False, server_default="0"),
    Column("config_revision", BigInteger, nullable=False, server_default="0"),
    Column("adopted_config_revision_id", String(160), ForeignKey("cloudhelm.environment_configs.config_revision_id")),
    Column("confirmed_plan_id", String(160), ForeignKey("cloudhelm.deployment_plans.plan_id")),
    Column("confirmed_operation_id", String(160)),
    Column("confirmed_release_id", String(160), ForeignKey("cloudhelm.releases.release_id")),
    Column("confirmed_config_revision_id", String(160), ForeignKey("cloudhelm.environment_configs.config_revision_id")),
    Column("confirmed_at", DateTime(timezone=True)),
    Column("confirmed_state_source", String(32), nullable=False, server_default="none"),
    Column("target_plan_id", String(160), ForeignKey("cloudhelm.deployment_plans.plan_id")),
    Column("target_release_id", String(160), ForeignKey("cloudhelm.releases.release_id")),
    Column("target_config_revision_id", String(160), ForeignKey("cloudhelm.environment_configs.config_revision_id")),
    Column("active_operation_id", String(160)),
    UniqueConstraint("project_id", "environment_id", name="uq_environment_bindings_logical_environment"),
    CheckConstraint("environment_revision BETWEEN 0 AND 9007199254740991 "
                    "AND config_revision BETWEEN 0 AND 9007199254740991", name="revisions"),
    CheckConstraint(
        "confirmed_state_source IN ('none', 'deployment', 'emergency_handback')",
        name="confirmed_state_source",
    ),
)
Index(
    "ix_environment_bindings_installation",
    environment_bindings.c.installation_id,
    environment_bindings.c.project_id,
    environment_bindings.c.target_id,
)

environment_authorizations = Table("environment_authorizations", metadata,
    Column("binding_id", String(160), ForeignKey("cloudhelm.environment_bindings.binding_id"), primary_key=True),
    Column("revision", BigInteger, primary_key=True),
    Column("project_id", String(160), ForeignKey("cloudhelm.projects.project_id"), nullable=False),
    Column("command_id", String(160), ForeignKey("cloudhelm.commands.command_id", deferrable=True,
           initially="DEFERRED"), nullable=False, unique=True),
    Column("scope", JSONB(none_as_null=True)),
    Column("updated_by", String(160), ForeignKey("cloudhelm.users.user_id"), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
)

target_observations = Table("delivery_target_observations", metadata,
    Column("observation_id", String(160), primary_key=True),
    Column("binding_id", String(160), ForeignKey("cloudhelm.environment_bindings.binding_id"), nullable=False),
    Column("digest", String(71), nullable=False),
    Column("value_json", JSONB, nullable=False),
    Column("observed_at", DateTime(timezone=True), nullable=False),
    CheckConstraint("octet_length(value_json::text) <= 131072", name="bounded_observation"),
)
Index(
    "ix_environment_observations",
    target_observations.c.binding_id,
    target_observations.c.observed_at.desc(),
    target_observations.c.observation_id.desc(),
)
Index(
    "ix_delivery_target_observations_observed_at",
    target_observations.c.observed_at,
)

environment_revisions = Table("environment_revisions", metadata,
    Column("binding_id", String(160), ForeignKey("cloudhelm.environment_bindings.binding_id"), primary_key=True),
    Column("environment_revision", BigInteger, primary_key=True),
    Column("plan_id", String(160), ForeignKey("cloudhelm.deployment_plans.plan_id"), nullable=False),
    Column("operation_id", String(160), nullable=False, unique=True),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
)

delivery_config_todos = Table("delivery_config_todos", metadata,
    Column("todo_id", String(160), primary_key=True),
    Column("project_id", String(160), ForeignKey("cloudhelm.projects.project_id"), nullable=False),
    Column("delivery_id", String(160), ForeignKey("cloudhelm.project_deliveries.delivery_id")),
    Column("binding_id", String(160), ForeignKey("cloudhelm.environment_bindings.binding_id"), nullable=False),
    Column("release_id", String(160), ForeignKey("cloudhelm.releases.release_id"), nullable=False),
    Column("state", String(16), nullable=False, server_default="open"),
    Column("config_revision_id", String(160), ForeignKey("cloudhelm.environment_configs.config_revision_id")),
    Column("resolved_config_revision_id", String(160), ForeignKey("cloudhelm.environment_configs.config_revision_id")),
    Column("missing_json", JSONB, nullable=False),
    Column("source_command_id", String(160)),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Column("resolved_at", DateTime(timezone=True)),
    CheckConstraint("state IN ('open', 'resolved', 'cancelled', 'superseded')", name="delivery_config_todo_state"),
    CheckConstraint(
        "jsonb_typeof(missing_json) = 'object' AND octet_length(missing_json::text) <= 131072",
        name="delivery_config_todo_bounded",
    ),
)
Index(
    "ix_delivery_config_todos_open",
    delivery_config_todos.c.project_id,
    delivery_config_todos.c.state,
    delivery_config_todos.c.binding_id,
)
