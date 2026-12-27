"""只读的数据库基线、迁移链与运行角色权限检查，不执行任何结构变更。"""

from __future__ import annotations

from dataclasses import dataclass
from importlib.metadata import version
from pathlib import Path
from typing import Literal

from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from alembic.util.exc import CommandError
from sqlalchemy import inspect, select, text
from sqlalchemy.engine import Connection
from sqlalchemy.exc import SQLAlchemyError

from database.metadata import BUSINESS_SCHEMA
from database.tables import (
    BASELINE_REVISION,
    BUSINESS_REVISION,
    is_supported_postgresql_version,
    runtime_baseline,
)
from modules.workflow.version import APPLICATION_NAME, APPLICATION_VERSION, DBOS_SCHEMA, DBOS_SDK_VERSION

ROLE_NAMES = {"api": "cloudhelm_api", "worker": "cloudhelm_worker", "migrator": "cloudhelm_migrator"}
ROLE_CONNECTION_LIMITS = {"api": 16, "worker": 36, "migrator": 4}

# 仅包含自初装基线起一直存在的列，确保检查旧版数据库时不会触发缺列异常。
BASELINE_CORE_COLUMNS = (
    runtime_baseline.c.installation_id,
    runtime_baseline.c.mode,
    runtime_baseline.c.initialization_operation_id,
    runtime_baseline.c.business_revision,
    runtime_baseline.c.application_name,
    runtime_baseline.c.application_version,
    runtime_baseline.c.dbos_sdk_version,
    runtime_baseline.c.dbos_schema,
    runtime_baseline.c.dbos_schema_version,
    runtime_baseline.c.dbos_initialized,
    runtime_baseline.c.postgresql_version_num,
)


class DatabaseNotReady(RuntimeError):
    """对外返回固定就绪错误码，不暴露底层驱动明细或凭据。"""


@dataclass(frozen=True, slots=True)
class RuntimeBaseline:
    installation_id: str
    initialization_operation_id: str
    business_revision: str
    application_name: str
    application_version: str
    dbos_sdk_version: str
    dbos_schema_version: int | None


def load_migration_chain(
    migrations_dir: Path | None = None,
    *,
    expected_head: str | None = None,
) -> tuple[str, ...]:
    """读取 Alembic 迁移目录并校验其为唯一根到唯一头的线性迁移链。"""
    location = Path(__file__).parent / "migrations" if migrations_dir is None else migrations_dir
    config = Config()
    config.set_main_option("script_location", str(location))
    try:
        script_dir = ScriptDirectory.from_config(config)
        bases = tuple(script_dir.get_bases())
        heads = tuple(script_dir.get_heads())
        if bases != (BASELINE_REVISION,) or len(heads) != 1:
            raise DatabaseNotReady("migration_chain_invalid")
        head = heads[0]
        target_head = BUSINESS_REVISION if (migrations_dir is None and expected_head is None) else expected_head
        if target_head is not None and head != target_head:
            raise DatabaseNotReady("migration_chain_invalid")
        walked = list(script_dir.walk_revisions(base="base", head=head))
        all_scripts = list(script_dir.walk_revisions())
    except DatabaseNotReady:
        raise
    except (CommandError, ValueError, RuntimeError):
        raise DatabaseNotReady("migration_chain_invalid") from None

    if not walked or len(walked) != len(all_scripts):
        raise DatabaseNotReady("migration_chain_invalid")
    seen_downs: set[str | None] = set()
    ordered = list(reversed(walked))
    for index, script in enumerate(ordered):
        if isinstance(script.down_revision, tuple) or script.branch_labels or script.dependencies:
            raise DatabaseNotReady("migration_chain_invalid")
        expected_down = None if index == 0 else ordered[index - 1].revision
        if script.down_revision != expected_down or script.down_revision in seen_downs:
            raise DatabaseNotReady("migration_chain_invalid")
        seen_downs.add(script.down_revision)
    chain = tuple(script.revision for script in ordered)
    if chain[0] != BASELINE_REVISION or chain[-1] != head:
        raise DatabaseNotReady("migration_chain_invalid")
    return chain


def current_alembic_heads(connection: Connection) -> tuple[str, ...]:
    """读取当前数据库 cloudhelm.alembic_version 中的版本头。"""
    context = MigrationContext.configure(connection, opts={"version_table_schema": BUSINESS_SCHEMA})
    return tuple(context.get_current_heads())


def require_maintenance_role(connection: Connection) -> None:
    actual = connection.scalar(text("SELECT current_user"))
    if actual != ROLE_NAMES["migrator"]:
        raise DatabaseNotReady("maintenance_role_required")


def assert_schema_ready(connection: Connection) -> RuntimeBaseline:
    """检查当前安装是否达到业务基线版本并可正常启动。"""
    return _check_baseline(connection, "ready")


def assert_baseline_for_revision(connection: Connection, expected_revision: str) -> RuntimeBaseline:
    """校验当前安装是否已就绪并位于指定的线性迁移版本。"""
    return _check_baseline(connection, "ready", expected_revision=expected_revision)


def assert_recovery_baseline(connection: Connection) -> RuntimeBaseline:
    """离线恢复核对前仅允许维护角色读取恢复基线。"""
    require_maintenance_role(connection)
    return _check_baseline(connection, "recovery_required")


def _check_baseline(
    connection: Connection,
    mode: str,
    *,
    expected_revision: str = BUSINESS_REVISION,
) -> RuntimeBaseline:
    try:
        if not inspect(connection).has_table("runtime_baseline", schema=BUSINESS_SCHEMA):
            raise DatabaseNotReady("database_not_initialized")
        row = connection.execute(select(*BASELINE_CORE_COLUMNS)).mappings().one_or_none()
        if row is None or row["mode"] != mode or not row["dbos_initialized"]:
            raise DatabaseNotReady("database_recovery_gate_closed")
        baseline_pg = int(row["postgresql_version_num"])
        if (
            row["application_name"] != APPLICATION_NAME
            or row["dbos_sdk_version"] != DBOS_SDK_VERSION
            or row["dbos_schema"] != DBOS_SCHEMA
            or version("dbos") != DBOS_SDK_VERSION
            or not is_supported_postgresql_version(baseline_pg)
        ):
            raise DatabaseNotReady("database_baseline_incompatible")
        chain = load_migration_chain()
        if expected_revision not in chain:
            raise DatabaseNotReady("database_baseline_incompatible")
        heads = current_alembic_heads(connection)
        recorded_rev = str(row["business_revision"])
        if len(heads) != 1 or heads[0] != recorded_rev:
            raise DatabaseNotReady("business_migration_head_mismatch")
        if recorded_rev not in chain:
            raise DatabaseNotReady("database_baseline_incompatible")
        current_idx = chain.index(recorded_rev)
        target_idx = chain.index(expected_revision)
        if current_idx < target_idx:
            raise DatabaseNotReady("database_upgrade_required")
        if current_idx > target_idx or row["application_version"] != APPLICATION_VERSION:
            raise DatabaseNotReady("database_baseline_incompatible")
        if not inspect(connection).has_schema(DBOS_SCHEMA):
            raise DatabaseNotReady("dbos_schema_missing")
        actual = int(connection.scalar(text("SHOW server_version_num")))
        if not is_supported_postgresql_version(actual) or actual < baseline_pg:
            raise DatabaseNotReady("postgresql_version_mismatch")
        return RuntimeBaseline(**{key: row[key] for key in RuntimeBaseline.__dataclass_fields__})
    except SQLAlchemyError:
        raise DatabaseNotReady("database_readiness_unavailable") from None


def assert_runtime_ready(
    connection: Connection, *, role: Literal["api", "worker"]
) -> RuntimeBaseline:
    if role not in {"api", "worker"}:
        raise DatabaseNotReady("runtime_role_invalid")
    baseline = assert_schema_ready(connection)
    row = connection.execute(text(
        "SELECT rolname, rolsuper, rolcreatedb, rolcreaterole, rolreplication, "
        "rolbypassrls, rolconnlimit FROM pg_roles WHERE rolname = current_user"
    )).mappings().one()
    limit = int(row["rolconnlimit"])
    if row["rolname"] != ROLE_NAMES[role] or any(row[key] for key in (
        "rolsuper", "rolcreatedb", "rolcreaterole", "rolreplication", "rolbypassrls"
    )) or not 1 <= limit <= ROLE_CONNECTION_LIMITS[role]:
        raise DatabaseNotReady("runtime_role_unrestricted")
    can_create = connection.scalar(text(
        "SELECT has_database_privilege(current_user, current_database(), 'CREATE') "
        "OR has_schema_privilege(current_user, 'public', 'CREATE') "
        "OR has_schema_privilege(current_user, 'cloudhelm', 'CREATE') "
        "OR has_schema_privilege(current_user, 'dbos', 'CREATE')"
    ))
    if can_create:
        raise DatabaseNotReady("runtime_ddl_privilege_present")
    return baseline
