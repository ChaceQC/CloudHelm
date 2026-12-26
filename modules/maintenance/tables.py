"""环境维护模块数据表：独立重启、在线备份与数据恢复账本。"""

from sqlalchemy import (
    BigInteger, CheckConstraint, Column, DateTime, ForeignKey, Index, String, Table, func,
)
from sqlalchemy.dialects.postgresql import JSONB

from database.metadata import metadata

environment_restarts = Table(
    "environment_restarts",
    metadata,
    Column("operation_id", String(160), primary_key=True),
    Column("project_id", String(160), ForeignKey("cloudhelm.projects.project_id"), nullable=False),
    Column("binding_id", String(160), ForeignKey("cloudhelm.environment_bindings.binding_id"), nullable=False),
    Column("incident_id", String(160), ForeignKey("cloudhelm.incidents.incident_id")),
    Column(
        "command_id",
        String(160),
        ForeignKey("cloudhelm.commands.command_id", deferrable=True, initially="DEFERRED"),
        nullable=False,
    ),
    Column("status", String(24), nullable=False),
    Column("plan_digest", String(71), nullable=False),
    Column("approval_revision", BigInteger),
    Column("preauthorization_revision", BigInteger),
    Column("grant_id", String(160)),
    Column("value_json", JSONB, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Column("finished_at", DateTime(timezone=True)),
    CheckConstraint(
        "status IN ('pending', 'approved', 'expired', 'invalidated', 'issued', 'unknown', 'succeeded', 'not_started')",
        name="status",
    ),
    CheckConstraint("plan_digest ~ '^sha256:[0-9a-f]{64}$'", name="plan_digest"),
    CheckConstraint(
        "jsonb_typeof(value_json) = 'object' AND octet_length(value_json::text) <= 131072",
        name="bounded_payload",
    ),
)
Index(
    "ix_environment_restarts_binding_created",
    environment_restarts.c.binding_id,
    environment_restarts.c.created_at.desc(),
)
Index("ix_environment_restarts_incident", environment_restarts.c.incident_id)

environment_backups = Table(
    "environment_backups",
    metadata,
    Column("backup_id", String(160), primary_key=True),
    Column("project_id", String(160), ForeignKey("cloudhelm.projects.project_id"), nullable=False),
    Column("binding_id", String(160), ForeignKey("cloudhelm.environment_bindings.binding_id"), nullable=False),
    Column("operation_id", String(160), nullable=False, unique=True),
    Column("release_id", String(160)),
    Column("database_revision", String(128)),
    Column("status", String(24), nullable=False),
    Column("plan_digest", String(71)),
    Column("grant_id", String(160)),
    Column("preauthorization_revision", BigInteger),
    Column("size_bytes", BigInteger),
    Column("sha256_digest", String(71)),
    Column("manifest_json", JSONB, nullable=False),
    Column(
        "command_id",
        String(160),
        ForeignKey("cloudhelm.commands.command_id", deferrable=True, initially="DEFERRED"),
        nullable=False,
    ),
    Column("created_by", String(160), ForeignKey("cloudhelm.users.user_id"), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Column("completed_at", DateTime(timezone=True)),
    CheckConstraint(
        "status IN ('pending', 'approved', 'issued', 'running', 'succeeded', 'failed', "
        "'unknown', 'not_started', 'expired', 'invalidated', 'deleted')",
        name="status",
    ),
    CheckConstraint("plan_digest IS NULL OR plan_digest ~ '^sha256:[0-9a-f]{64}$'", name="plan_digest"),
    CheckConstraint("sha256_digest IS NULL OR sha256_digest ~ '^sha256:[0-9a-f]{64}$'", name="sha256_digest"),
)
Index(
    "ix_environment_backups_binding_created",
    environment_backups.c.binding_id,
    environment_backups.c.created_at.desc(),
)

# 数据恢复覆盖业务数据，必须单独人工审批，表结构不包含预授权列。
environment_restores = Table(
    "environment_restores",
    metadata,
    Column("restore_id", String(160), primary_key=True),
    Column("backup_id", String(160), ForeignKey("cloudhelm.environment_backups.backup_id"), nullable=False),
    Column("project_id", String(160), ForeignKey("cloudhelm.projects.project_id"), nullable=False),
    Column("binding_id", String(160), ForeignKey("cloudhelm.environment_bindings.binding_id"), nullable=False),
    Column("operation_id", String(160), nullable=False, unique=True),
    Column("status", String(24), nullable=False),
    Column("plan_digest", String(71)),
    Column("grant_id", String(160)),
    Column("plan_json", JSONB, nullable=False),
    Column("result_json", JSONB),
    Column(
        "command_id",
        String(160),
        ForeignKey("cloudhelm.commands.command_id", deferrable=True, initially="DEFERRED"),
        nullable=False,
    ),
    Column("approval_command_id", String(160)),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Column("finished_at", DateTime(timezone=True)),
    CheckConstraint(
        "status IN ('pending', 'approved', 'issued', 'running', 'succeeded', 'failed', "
        "'unknown', 'not_started', 'expired', 'invalidated')",
        name="status",
    ),
    CheckConstraint("plan_digest IS NULL OR plan_digest ~ '^sha256:[0-9a-f]{64}$'", name="plan_digest"),
)
Index(
    "ix_environment_restores_binding_created",
    environment_restores.c.binding_id,
    environment_restores.c.created_at.desc(),
)
