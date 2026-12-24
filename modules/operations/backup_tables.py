"""环境在线备份与还原账本表。"""

from sqlalchemy import (
    BigInteger, CheckConstraint, Column, DateTime, ForeignKey, Index, String, Table, func,
)
from sqlalchemy.dialects.postgresql import JSONB

from database.metadata import metadata

environment_backups = Table("environment_backups", metadata,
    Column("backup_id", String(160), primary_key=True),
    Column("project_id", String(160), ForeignKey("cloudhelm.projects.project_id"), nullable=False),
    Column("binding_id", String(160), ForeignKey("cloudhelm.environment_bindings.binding_id"), nullable=False),
    Column("operation_id", String(160), nullable=False, unique=True),
    Column("release_id", String(160)),
    Column("database_revision", String(128)),
    Column("status", String(24), nullable=False),
    Column("size_bytes", BigInteger),
    Column("sha256_digest", String(71)),
    Column("manifest_json", JSONB, nullable=False),
    Column("command_id", String(160), ForeignKey("cloudhelm.commands.command_id",
           deferrable=True, initially="DEFERRED"), nullable=False),
    Column("created_by", String(160), ForeignKey("cloudhelm.users.user_id"), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Column("completed_at", DateTime(timezone=True)),
    CheckConstraint(
        "status IN ('pending', 'approved', 'running', 'succeeded', 'failed', 'unknown', 'deleted')",
        name="status",
    ),
    CheckConstraint("sha256_digest IS NULL OR sha256_digest ~ '^sha256:[0-9a-f]{64}$'", name="sha256_digest"),
)
Index("ix_environment_backups_binding_created", environment_backups.c.binding_id, environment_backups.c.created_at.desc())

environment_restores = Table("environment_restores", metadata,
    Column("restore_id", String(160), primary_key=True),
    Column("backup_id", String(160), ForeignKey("cloudhelm.environment_backups.backup_id"), nullable=False),
    Column("project_id", String(160), ForeignKey("cloudhelm.projects.project_id"), nullable=False),
    Column("binding_id", String(160), ForeignKey("cloudhelm.environment_bindings.binding_id"), nullable=False),
    Column("operation_id", String(160), nullable=False, unique=True),
    Column("status", String(24), nullable=False),
    Column("plan_json", JSONB, nullable=False),
    Column("result_json", JSONB),
    Column("command_id", String(160), ForeignKey("cloudhelm.commands.command_id",
           deferrable=True, initially="DEFERRED"), nullable=False),
    Column("approval_command_id", String(160)),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Column("finished_at", DateTime(timezone=True)),
    CheckConstraint(
        "status IN ('pending', 'approved', 'running', 'succeeded', 'failed', 'unknown')",
        name="status",
    ),
)
Index("ix_environment_restores_binding_created", environment_restores.c.binding_id, environment_restores.c.created_at.desc())
