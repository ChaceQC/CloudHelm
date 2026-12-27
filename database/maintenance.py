"""在维护锁保护下执行 Hub 数据库初始化、线性增量升级与迁移历史查询。"""

from __future__ import annotations

import logging
import re
from contextlib import contextmanager
from datetime import datetime, timezone
from importlib.metadata import version
from pathlib import Path
from typing import Iterator
from uuid import uuid4

from alembic import command
from alembic.config import Config
from dbos import DBOS
from sqlalchemy import inspect, insert, select, text, update
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import SQLAlchemyError

from database.connection import create_engine_from_settings
from database.metadata import BUSINESS_SCHEMA
from database.permissions import DBOS_RUNTIME_ROLE, apply_runtime_permissions
from database.readiness import (
    BASELINE_CORE_COLUMNS,
    ROLE_NAMES,
    DatabaseNotReady,
    RuntimeBaseline,
    assert_baseline_for_revision,
    assert_schema_ready,
    current_alembic_heads,
    load_migration_chain,
    require_maintenance_role,
)
from database.settings import DatabaseSettings
from database.tables import (
    BUSINESS_REVISION,
    is_supported_postgresql_version,
    runtime_baseline,
    schema_migration_history,
)
from modules.workflow.version import APPLICATION_NAME, APPLICATION_VERSION, DBOS_SCHEMA, DBOS_SDK_VERSION

MAINTENANCE_LOCK_KEY = 18_940_388_314_329_393
_OPERATION_ID_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,159}")


class MaintenanceError(RuntimeError):
    """面向运维人员的固定错误分类，不暴露凭据与底层 SQL 详情。"""


def _alembic_config() -> Config:
    config = Config()
    config.set_main_option("script_location", str(Path(__file__).parent / "migrations"))
    return config


def _validate_operation_id(operation_id: str | None, *, error_code: str) -> str:
    resolved = uuid4().hex if operation_id is None else operation_id
    if not _OPERATION_ID_PATTERN.fullmatch(resolved):
        raise MaintenanceError(error_code)
    return resolved


@contextmanager
def maintenance_lock(engine: Engine) -> Iterator[Connection]:
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
        locked = connection.scalar(text("SELECT pg_try_advisory_lock(:key)"), {"key": MAINTENANCE_LOCK_KEY})
        if not locked:
            raise MaintenanceError("maintenance_lock_unavailable")
        try:
            yield connection
        finally:
            if not connection.invalidated:
                connection.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": MAINTENANCE_LOCK_KEY})


def _check_supported_database(connection: Connection) -> int:
    require_maintenance_role(connection)
    if version("dbos") != DBOS_SDK_VERSION:
        raise MaintenanceError("dbos_sdk_version_unsupported")
    actual = int(connection.scalar(text("SHOW server_version_num")))
    if not is_supported_postgresql_version(actual):
        raise MaintenanceError("postgresql_version_unsupported")
    return actual


def _existing_installation(connection: Connection) -> dict[str, object] | None:
    inspector = inspect(connection)
    if not inspector.has_schema(BUSINESS_SCHEMA):
        if inspector.has_schema(DBOS_SCHEMA):
            raise MaintenanceError("unowned_dbos_schema_present")
        return None
    if not inspector.has_table("runtime_baseline", schema=BUSINESS_SCHEMA):
        raise MaintenanceError("unowned_business_schema_present")
    row = connection.execute(select(*BASELINE_CORE_COLUMNS)).mappings().one_or_none()
    if row is None:
        raise MaintenanceError("installation_provenance_missing")
    return dict(row)


def _insert_history_row(
    connection: Connection,
    *,
    migration_id: str,
    operation_id: str,
    from_revision: str | None,
    to_revision: str,
    status: str,
    started_at: datetime,
    finished_at: datetime | None,
) -> None:
    connection.execute(insert(schema_migration_history).values(
        migration_id=migration_id,
        operation_id=operation_id,
        from_revision=from_revision,
        to_revision=to_revision,
        application_version=APPLICATION_VERSION,
        status=status,
        started_at=started_at,
        finished_at=finished_at,
    ))


def _verify_runtime_permissions(connection: Connection) -> None:
    has_history = inspect(connection).has_table("schema_migration_history", schema=BUSINESS_SCHEMA)
    readonly_tables = ("cloudhelm.runtime_baseline", "cloudhelm.schema_migration_history") if has_history else (
        "cloudhelm.runtime_baseline",
    )
    for role in ("api", "worker"):
        role_name = ROLE_NAMES[role]
        schema_ok = connection.scalar(
            text(
                "SELECT has_schema_privilege(:role, 'cloudhelm', 'USAGE') "
                "AND NOT has_schema_privilege(:role, 'cloudhelm', 'CREATE')"
            ),
            {"role": role_name},
        )
        if not schema_ok:
            raise MaintenanceError("runtime_permissions_invalid")
        for table_name in readonly_tables:
            table_ok = connection.scalar(
                text(
                    "SELECT has_table_privilege(:role, :table, 'SELECT') "
                    "AND NOT has_table_privilege(:role, :table, 'INSERT') "
                    "AND NOT has_table_privilege(:role, :table, 'UPDATE') "
                    "AND NOT has_table_privilege(:role, :table, 'DELETE') "
                    "AND NOT has_table_privilege(:role, :table, 'TRUNCATE')"
                ),
                {"role": role_name, "table": table_name},
            )
            if not table_ok:
                raise MaintenanceError("runtime_permissions_invalid")


def _mark_migration_failed(engine: Engine, locked: Connection, migration_id: str) -> None:
    if locked.invalidated:
        return
    try:
        with engine.begin() as connection:
            connection.execute(
                update(schema_migration_history).where(
                    schema_migration_history.c.migration_id == migration_id,
                    schema_migration_history.c.status == "running",
                ).values(status="failed", finished_at=datetime.now(timezone.utc))
            )
    except SQLAlchemyError:
        pass


def _record_failed_attempt(
    engine: Engine,
    locked: Connection,
    *,
    migration_id: str,
    operation_id: str,
    from_revision: str | None,
    to_revision: str,
    started_at: datetime,
) -> None:
    if locked.invalidated:
        return
    try:
        with engine.begin() as connection:
            _insert_history_row(
                connection,
                migration_id=migration_id,
                operation_id=operation_id,
                from_revision=from_revision,
                to_revision=to_revision,
                status="failed",
                started_at=started_at,
                finished_at=datetime.now(timezone.utc),
            )
    except SQLAlchemyError:
        pass


def _create_business_schema(
    engine: Engine, operation_id: str, pg_version_num: int, *, started_at: datetime
) -> str:
    config = _alembic_config()
    migration_id = uuid4().hex
    with engine.begin() as connection:
        connection.exec_driver_sql("CREATE SCHEMA cloudhelm AUTHORIZATION cloudhelm_migrator")
        config.attributes["connection"] = connection
        command.upgrade(config, BUSINESS_REVISION)
        connection.execute(insert(runtime_baseline).values(
            installation_id=uuid4().hex, mode="initializing",
            initialization_operation_id=operation_id, business_revision=BUSINESS_REVISION,
            application_name=APPLICATION_NAME, application_version=APPLICATION_VERSION,
            dbos_sdk_version=DBOS_SDK_VERSION, dbos_schema=DBOS_SCHEMA,
            dbos_schema_version=None, dbos_initialized=False,
            postgresql_version_num=pg_version_num,
        ))
        _insert_history_row(
            connection,
            migration_id=migration_id,
            operation_id=operation_id,
            from_revision=None,
            to_revision=BUSINESS_REVISION,
            status="running",
            started_at=started_at,
            finished_at=None,
        )
    return migration_id


def _resume_initialization_history(engine: Engine, locked: Connection, operation_id: str) -> str:
    if not inspect(locked).has_table("schema_migration_history", schema=BUSINESS_SCHEMA):
        raise MaintenanceError("initialization_resume_identity_or_baseline_mismatch")
    latest = locked.execute(
        select(schema_migration_history).where(
            schema_migration_history.c.operation_id == operation_id,
            schema_migration_history.c.from_revision.is_(None),
            schema_migration_history.c.to_revision == BUSINESS_REVISION,
        ).order_by(
            schema_migration_history.c.started_at.desc(),
            schema_migration_history.c.migration_id.desc(),
        ).limit(1)
    ).mappings().one_or_none()
    if latest is not None and latest["status"] == "running":
        return str(latest["migration_id"])
    migration_id = uuid4().hex
    with engine.begin() as connection:
        _insert_history_row(
            connection,
            migration_id=migration_id,
            operation_id=operation_id,
            from_revision=None,
            to_revision=BUSINESS_REVISION,
            status="running",
            started_at=datetime.now(timezone.utc),
            finished_at=None,
        )
    return migration_id


def _resume_matches(row: dict[str, object], operation_id: str, pg_version_num: int) -> None:
    expected = {
        "mode": "initializing", "initialization_operation_id": operation_id,
        "business_revision": BUSINESS_REVISION, "application_name": APPLICATION_NAME,
        "application_version": APPLICATION_VERSION, "dbos_sdk_version": DBOS_SDK_VERSION,
        "dbos_schema": DBOS_SCHEMA,
    }
    recorded_pg = int(row["postgresql_version_num"])
    if (any(row[key] != value for key, value in expected.items())
            or not is_supported_postgresql_version(recorded_pg)
            or pg_version_num < recorded_pg):
        raise MaintenanceError("initialization_resume_identity_or_baseline_mismatch")


def _initialize_dbos(settings: DatabaseSettings) -> None:
    # DBOS.migrate 会打印连接串，维护路径屏蔽依赖日志并统一转换为固定错误码。
    previous = logging.root.manager.disable
    logging.disable(logging.CRITICAL)
    try:
        DBOS.migrate(
            settings.url.get_secret_value(), schema=DBOS_SCHEMA,
            application_role=DBOS_RUNTIME_ROLE,
        )
    except Exception:
        raise MaintenanceError("dbos_initialization_failed") from None
    finally:
        logging.disable(previous)


def initialize_database(
    settings: DatabaseSettings, *, operation_id: str | None = None
) -> RuntimeBaseline:
    """初始化空库，或使用同一操作标识继续未完成的初始化。"""
    operation_id = _validate_operation_id(operation_id, error_code="initialization_operation_id_invalid")
    engine = create_engine_from_settings(settings, purpose="maintenance")
    try:
        with maintenance_lock(engine) as locked:
            actual_pg = _check_supported_database(locked)
            existing = _existing_installation(locked)
            if existing is not None and existing["mode"] == "ready":
                return assert_schema_ready(locked)
            if existing is None:
                migration_id = _create_business_schema(
                    engine, operation_id, actual_pg, started_at=datetime.now(timezone.utc)
                )
            else:
                _resume_matches(existing, operation_id, actual_pg)
                migration_id = _resume_initialization_history(engine, locked, operation_id)
            try:
                _initialize_dbos(settings)
            except MaintenanceError:
                _mark_migration_failed(engine, locked, migration_id)
                raise
            if locked.invalidated:
                raise MaintenanceError("maintenance_lock_connection_lost")
            finished_at = datetime.now(timezone.utc)
            with engine.begin() as connection:
                apply_runtime_permissions(connection)
                changed = connection.execute(update(runtime_baseline).where(
                    runtime_baseline.c.initialization_operation_id == operation_id,
                    runtime_baseline.c.mode == "initializing",
                ).values(mode="ready", dbos_initialized=True, initialized_at=finished_at))
                if changed.rowcount != 1:
                    raise MaintenanceError("initialization_record_changed")
                history_changed = connection.execute(update(schema_migration_history).where(
                    schema_migration_history.c.migration_id == migration_id,
                    schema_migration_history.c.status == "running",
                ).values(status="succeeded", finished_at=finished_at))
                if history_changed.rowcount != 1:
                    raise MaintenanceError("initialization_history_changed")
            return assert_schema_ready(locked)
    except SQLAlchemyError:
        raise MaintenanceError("database_initialization_failed") from None
    finally:
        engine.dispose()


def _check_upgrade_preconditions(
    locked: Connection,
    existing: dict[str, object] | None,
    actual_pg: int,
    chain: tuple[str, ...],
) -> tuple[str, str, int, int]:
    if existing is None:
        raise MaintenanceError("database_not_initialized")
    recorded_pg = int(existing["postgresql_version_num"])
    if (
        existing["application_name"] != APPLICATION_NAME
        or existing["dbos_sdk_version"] != DBOS_SDK_VERSION
        or existing["dbos_schema"] != DBOS_SCHEMA
        or not is_supported_postgresql_version(recorded_pg)
        or actual_pg < recorded_pg
    ):
        raise MaintenanceError("database_baseline_incompatible")
    if existing["mode"] == "initializing" or not existing["dbos_initialized"]:
        raise MaintenanceError("database_initialization_incomplete")
    if existing["mode"] == "recovery_required":
        raise MaintenanceError("database_recovery_required")
    if existing["mode"] not in {"ready", "upgrading"}:
        raise MaintenanceError("database_mode_unsupported")

    heads = current_alembic_heads(locked)
    recorded_rev = str(existing["business_revision"])
    if len(heads) != 1:
        raise MaintenanceError("business_migration_head_mismatch")
    alembic_rev = heads[0]
    if existing["mode"] == "ready" and alembic_rev != recorded_rev:
        raise MaintenanceError("business_migration_head_mismatch")
    if recorded_rev not in chain or alembic_rev not in chain:
        raise MaintenanceError("database_baseline_incompatible")
    return str(existing["installation_id"]), recorded_rev, chain.index(recorded_rev), chain.index(alembic_rev)


def _start_upgrade(
    engine: Engine,
    locked: Connection,
    *,
    installation_id: str,
    operation_id: str,
    from_revision: str,
    target_revision: str,
) -> str:
    started_at = datetime.now(timezone.utc)
    had_history_table = inspect(locked).has_table("schema_migration_history", schema=BUSINESS_SCHEMA)
    migration_id = uuid4().hex
    config = _alembic_config()
    try:
        with engine.begin() as connection:
            config.attributes["connection"] = connection
            command.upgrade(config, target_revision)
            changed = connection.execute(update(runtime_baseline).where(
                runtime_baseline.c.installation_id == installation_id,
                runtime_baseline.c.mode == "ready",
                runtime_baseline.c.business_revision == from_revision,
            ).values(mode="upgrading"))
            if changed.rowcount != 1:
                raise MaintenanceError("upgrade_state_changed")
            _insert_history_row(
                connection,
                migration_id=migration_id,
                operation_id=operation_id,
                from_revision=from_revision,
                to_revision=target_revision,
                status="running",
                started_at=started_at,
                finished_at=None,
            )
    except Exception as exc:
        if had_history_table:
            _record_failed_attempt(
                engine, locked, migration_id=migration_id, operation_id=operation_id,
                from_revision=from_revision, to_revision=target_revision, started_at=started_at,
            )
        if isinstance(exc, MaintenanceError):
            raise
        raise MaintenanceError("database_upgrade_failed") from None
    return migration_id


def _resume_upgrade(
    engine: Engine,
    locked: Connection,
    *,
    operation_id: str,
    from_revision: str,
    alembic_idx: int,
    recorded_idx: int,
    target_revision: str,
    target_idx: int,
) -> str:
    if not inspect(locked).has_table("schema_migration_history", schema=BUSINESS_SCHEMA):
        raise MaintenanceError("upgrade_history_missing")
    latest = locked.execute(
        select(schema_migration_history).order_by(
            schema_migration_history.c.started_at.desc(),
            schema_migration_history.c.migration_id.desc(),
        ).limit(1)
    ).mappings().one_or_none()
    if latest is None:
        raise MaintenanceError("upgrade_history_missing")
    if latest["operation_id"] != operation_id:
        raise MaintenanceError("upgrade_operation_id_mismatch")
    if (
        latest["status"] not in {"running", "failed"}
        or latest["from_revision"] != from_revision
        or latest["to_revision"] != target_revision
        or latest["application_version"] != APPLICATION_VERSION
    ):
        raise MaintenanceError("upgrade_resume_state_invalid")
    if not (recorded_idx <= alembic_idx <= target_idx):
        raise MaintenanceError("business_migration_head_mismatch")
    if alembic_idx == target_idx and latest["status"] == "running":
        return str(latest["migration_id"])

    started_at = datetime.now(timezone.utc)
    migration_id = str(latest["migration_id"]) if latest["status"] == "running" else uuid4().hex
    config = _alembic_config()
    try:
        with engine.begin() as connection:
            if alembic_idx < target_idx:
                config.attributes["connection"] = connection
                command.upgrade(config, target_revision)
            if latest["status"] == "failed":
                _insert_history_row(
                    connection,
                    migration_id=migration_id,
                    operation_id=operation_id,
                    from_revision=from_revision,
                    to_revision=target_revision,
                    status="running",
                    started_at=started_at,
                    finished_at=None,
                )
    except Exception:
        if latest["status"] == "failed":
            _record_failed_attempt(
                engine, locked, migration_id=migration_id, operation_id=operation_id,
                from_revision=from_revision, to_revision=target_revision, started_at=started_at,
            )
        else:
            _mark_migration_failed(engine, locked, migration_id)
        raise MaintenanceError("database_upgrade_failed") from None
    return migration_id


def _finalize_upgrade(
    engine: Engine,
    *,
    installation_id: str,
    from_revision: str,
    target_revision: str,
    pg_version_num: int,
    migration_id: str,
) -> None:
    finished_at = datetime.now(timezone.utc)
    with engine.begin() as connection:
        apply_runtime_permissions(connection)
        changed = connection.execute(update(runtime_baseline).where(
            runtime_baseline.c.installation_id == installation_id,
            runtime_baseline.c.mode == "upgrading",
            runtime_baseline.c.business_revision == from_revision,
        ).values(
            mode="ready",
            business_revision=target_revision,
            application_version=APPLICATION_VERSION,
            dbos_sdk_version=DBOS_SDK_VERSION,
            postgresql_version_num=pg_version_num,
            upgraded_at=finished_at,
        ))
        if changed.rowcount != 1:
            raise MaintenanceError("upgrade_record_changed")
        history_changed = connection.execute(update(schema_migration_history).where(
            schema_migration_history.c.migration_id == migration_id,
            schema_migration_history.c.status == "running",
        ).values(status="succeeded", finished_at=finished_at))
        if history_changed.rowcount != 1:
            raise MaintenanceError("upgrade_history_changed")


def upgrade_database(
    settings: DatabaseSettings,
    *,
    operation_id: str | None = None,
    target_revision: str | None = None,
) -> RuntimeBaseline:
    """将已有数据库沿线性 Alembic 迁移链平滑升级到目标版本，并支持同操作 ID 续跑。"""
    operation_id = _validate_operation_id(operation_id, error_code="upgrade_operation_id_invalid")
    try:
        chain = load_migration_chain()
    except DatabaseNotReady:
        raise MaintenanceError("migration_chain_invalid") from None
    target = BUSINESS_REVISION if target_revision is None else target_revision
    if target not in chain:
        raise MaintenanceError("migration_target_invalid")
    target_idx = chain.index(target)

    engine = create_engine_from_settings(settings, purpose="maintenance")
    try:
        with maintenance_lock(engine) as locked:
            actual_pg = _check_supported_database(locked)
            existing = _existing_installation(locked)
            installation_id, recorded_rev, recorded_idx, alembic_idx = _check_upgrade_preconditions(
                locked, existing, actual_pg, chain
            )
            if existing is not None and existing["mode"] == "ready":
                if recorded_idx > target_idx:
                    raise MaintenanceError("database_downgrade_unsupported")
                if recorded_rev == target:
                    if existing["application_version"] != APPLICATION_VERSION:
                        raise MaintenanceError("database_baseline_incompatible")
                    _verify_runtime_permissions(locked)
                    return (
                        assert_schema_ready(locked)
                        if target == BUSINESS_REVISION
                        else assert_baseline_for_revision(locked, target)
                    )
                migration_id = _start_upgrade(
                    engine, locked,
                    installation_id=installation_id, operation_id=operation_id,
                    from_revision=recorded_rev, target_revision=target,
                )
            else:
                migration_id = _resume_upgrade(
                    engine, locked,
                    operation_id=operation_id, from_revision=recorded_rev,
                    alembic_idx=alembic_idx, recorded_idx=recorded_idx,
                    target_revision=target, target_idx=target_idx,
                )

            try:
                _initialize_dbos(settings)
            except MaintenanceError:
                _mark_migration_failed(engine, locked, migration_id)
                raise
            if locked.invalidated:
                raise MaintenanceError("maintenance_lock_connection_lost")
            _finalize_upgrade(
                engine,
                installation_id=installation_id,
                from_revision=recorded_rev,
                target_revision=target,
                pg_version_num=actual_pg,
                migration_id=migration_id,
            )
            return (
                assert_schema_ready(locked)
                if target == BUSINESS_REVISION
                else assert_baseline_for_revision(locked, target)
            )
    except SQLAlchemyError:
        raise MaintenanceError("database_upgrade_failed") from None
    finally:
        engine.dispose()


def migration_history(settings: DatabaseSettings) -> list[dict[str, object]]:
    """读取数据库迁移历史记录，按开始时间倒序返回。"""
    engine = create_engine_from_settings(settings, purpose="maintenance")
    try:
        with engine.connect() as connection:
            require_maintenance_role(connection)
            if not inspect(connection).has_table("schema_migration_history", schema=BUSINESS_SCHEMA):
                return []
            rows = connection.execute(
                select(schema_migration_history).order_by(
                    schema_migration_history.c.started_at.desc(),
                    schema_migration_history.c.migration_id.desc(),
                )
            ).mappings().all()
            return [
                {
                    "migration_id": row["migration_id"],
                    "operation_id": row["operation_id"],
                    "from_revision": row["from_revision"],
                    "to_revision": row["to_revision"],
                    "application_version": row["application_version"],
                    "status": row["status"],
                    "started_at": row["started_at"].isoformat() if row["started_at"] is not None else None,
                    "finished_at": row["finished_at"].isoformat() if row["finished_at"] is not None else None,
                }
                for row in rows
            ]
    except SQLAlchemyError:
        raise MaintenanceError("migration_history_unavailable") from None
    finally:
        engine.dispose()
