"""维护角色归属的安装基线、迁移历史与运行就绪检查表定义。"""

from sqlalchemy import (
    Boolean, CheckConstraint, Column, DateTime, Index, Integer, SmallInteger, String, Table, func,
)

from database.metadata import metadata

BASELINE_REVISION = "0001_hub_baseline"
BUSINESS_REVISION = "0006_stream_context_and_tokens"
POSTGRESQL_MAJOR_VERSION = 16
POSTGRESQL_MIN_VERSION_NUM = 160013
POSTGRESQL_MAX_VERSION_NUM_EXCLUSIVE = 170000
POSTGRESQL_VERSION_NUM = POSTGRESQL_MIN_VERSION_NUM


def is_supported_postgresql_version(version_num: int) -> bool:
    """允许 PostgreSQL 16 主版本内的 16.13 及以上补丁版本。"""
    return POSTGRESQL_MIN_VERSION_NUM <= version_num < POSTGRESQL_MAX_VERSION_NUM_EXCLUSIVE


runtime_baseline = Table(
    "runtime_baseline", metadata,
    Column("installation_id", String(160), primary_key=True),
    Column("singleton_key", SmallInteger, nullable=False, unique=True, server_default="1"),
    Column("mode", String(32), nullable=False),
    Column("initialization_operation_id", String(160), nullable=False, unique=True),
    Column("business_revision", String(32), nullable=False),
    Column("application_name", String(160), nullable=False),
    Column("application_version", String(160), nullable=False),
    Column("dbos_sdk_version", String(32), nullable=False),
    Column("dbos_schema", String(63), nullable=False),
    Column("dbos_schema_version", Integer),
    Column("dbos_initialized", Boolean, nullable=False, server_default="false"),
    Column("postgresql_version_num", Integer, nullable=False),
    Column("initialized_at", DateTime(timezone=True)),
    Column("upgraded_at", DateTime(timezone=True)),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    CheckConstraint("singleton_key = 1", name="single_installation"),
    CheckConstraint(
        "mode IN ('initializing', 'ready', 'upgrading', 'recovery_required')",
        name="runtime_mode",
    ),
    CheckConstraint(
        "mode <> 'ready' OR (dbos_initialized AND initialized_at IS NOT NULL)",
        name="ready_requires_initialization",
    ),
)

schema_migration_history = Table(
    "schema_migration_history", metadata,
    Column("migration_id", String(160), primary_key=True),
    Column("operation_id", String(160), nullable=False),
    Column("from_revision", String(64)),
    Column("to_revision", String(64), nullable=False),
    Column("application_version", String(160), nullable=False),
    Column("status", String(16), nullable=False),
    Column("started_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Column("finished_at", DateTime(timezone=True)),
    CheckConstraint("status IN ('running', 'succeeded', 'failed')", name="migration_status"),
    CheckConstraint(
        "(status = 'running' AND finished_at IS NULL) "
        "OR (status IN ('succeeded', 'failed') AND finished_at IS NOT NULL)",
        name="migration_finished_at",
    ),
)
Index(
    "ix_schema_migration_history_started_at",
    schema_migration_history.c.started_at.desc(),
    schema_migration_history.c.migration_id.desc(),
)
