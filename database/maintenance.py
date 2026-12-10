"""Controlled first-install and linear schema upgrade under a fail-closed platform lock."""

from __future__ import annotations

import logging
import re
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from importlib.metadata import version
from pathlib import Path
from typing import Iterator
from uuid import uuid4

from alembic import command
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from dbos import DBOS
from sqlalchemy import inspect, insert, select, text, update
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import SQLAlchemyError

from database.connection import create_engine_from_settings
from database.metadata import BUSINESS_SCHEMA
from database.permissions import DBOS_RUNTIME_ROLE, apply_runtime_permissions
from database.readiness import ROLE_NAMES, RuntimeBaseline, assert_schema_ready, require_maintenance_role
from database.settings import DatabaseSettings
from database.tables import BUSINESS_REVISION, is_supported_postgresql_version, runtime_baseline
from modules.workflow.version import APPLICATION_NAME, APPLICATION_VERSION, DBOS_SCHEMA, DBOS_SDK_VERSION

MAINTENANCE_LOCK_KEY = 18_940_388_314_329_393


class MaintenanceError(RuntimeError):
    """A fixed operator-facing reason; credentials and SQL diagnostics stay private."""


@dataclass(frozen=True, slots=True)
class UpgradeResult:
    upgraded: bool
    previous_business_revision: str
    previous_application_version: str
    baseline: RuntimeBaseline


def _alembic_config() -> Config:
    config = Config()
    config.set_main_option("script_location", str(Path(__file__).parent / "migrations"))
    return config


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
    row = connection.execute(select(runtime_baseline)).mappings().one_or_none()
    if row is None:
        raise MaintenanceError("installation_provenance_missing")
    return dict(row)


def _create_business_schema(engine: Engine, operation_id: str, pg_version_num: int) -> None:
    config = _alembic_config()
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
    # DBOS.migrate logs database locators; this dedicated maintenance path suppresses
    # dependency logs and reports a fixed category instead of forwarding exceptions.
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
    """Initialize a fresh database, or resume the same recorded initialization."""
    operation_id = uuid4().hex if operation_id is None else operation_id
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,159}", operation_id):
        raise MaintenanceError("initialization_operation_id_invalid")
    engine = create_engine_from_settings(settings, purpose="maintenance")
    try:
        with maintenance_lock(engine) as locked:
            actual_pg = _check_supported_database(locked)
            existing = _existing_installation(locked)
            if existing is not None and existing["mode"] == "ready":
                return assert_schema_ready(locked)
            if existing is None:
                _create_business_schema(engine, operation_id, actual_pg)
            else:
                _resume_matches(existing, operation_id, actual_pg)
            _initialize_dbos(settings)
            if locked.invalidated:
                raise MaintenanceError("maintenance_lock_connection_lost")
            with engine.begin() as connection:
                apply_runtime_permissions(connection)
                changed = connection.execute(update(runtime_baseline).where(
                    runtime_baseline.c.initialization_operation_id == operation_id,
                    runtime_baseline.c.mode == "initializing",
                ).values(mode="ready", dbos_initialized=True, initialized_at=datetime.now(timezone.utc)))
                if changed.rowcount != 1:
                    raise MaintenanceError("initialization_record_changed")
            return assert_schema_ready(locked)
    except SQLAlchemyError:
        raise MaintenanceError("database_initialization_failed") from None
    finally:
        engine.dispose()


def _assert_no_active_worker_connections(connection: Connection) -> None:
    count = int(connection.scalar(text(
        "SELECT COUNT(*) FROM pg_stat_activity "
        "WHERE datname = current_database() AND usename = :worker_role"
    ), {"worker_role": ROLE_NAMES["worker"]}) or 0)
    if count > 0:
        raise MaintenanceError("active_worker_connections_present")


def _verify_linear_upgrade_path(config: Config, current_head: str) -> None:
    script = ScriptDirectory.from_config(config)
    lineage = [rev.revision for rev in script.walk_revisions(base="base", head=BUSINESS_REVISION)]
    if current_head not in lineage:
        raise MaintenanceError("database_migration_downgrade_or_branch_unsupported")


def upgrade_database(
    settings: DatabaseSettings, *, operation_id: str | None = None
) -> UpgradeResult:
    """Upgrade a ready database along the linear Alembic chain and refresh runtime grants."""
    if operation_id is not None and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,159}", operation_id):
        raise MaintenanceError("upgrade_operation_id_invalid")
    engine = create_engine_from_settings(settings, purpose="maintenance")
    try:
        with maintenance_lock(engine) as locked:
            actual_pg = _check_supported_database(locked)
            existing = _existing_installation(locked)
            if existing is None:
                raise MaintenanceError("database_not_initialized")
            if existing["mode"] != "ready" or not existing["dbos_initialized"]:
                raise MaintenanceError("database_recovery_gate_closed")
            recorded_pg = int(existing["postgresql_version_num"])
            if (existing["application_name"] != APPLICATION_NAME
                    or existing["dbos_sdk_version"] != DBOS_SDK_VERSION
                    or existing["dbos_schema"] != DBOS_SCHEMA
                    or not is_supported_postgresql_version(recorded_pg)
                    or actual_pg < recorded_pg):
                raise MaintenanceError("database_baseline_incompatible")
            if not inspect(locked).has_schema(DBOS_SCHEMA):
                raise MaintenanceError("dbos_schema_missing")

            context = MigrationContext.configure(locked, opts={"version_table_schema": BUSINESS_SCHEMA})
            heads = context.get_current_heads()
            if len(heads) != 1 or heads[0] != existing["business_revision"]:
                raise MaintenanceError("business_migration_head_mismatch")
            current_head = heads[0]
            config = _alembic_config()
            _verify_linear_upgrade_path(config, current_head)

            previous_revision = str(existing["business_revision"])
            previous_app_version = str(existing["application_version"])
            needs_schema_upgrade = current_head != BUSINESS_REVISION
            needs_baseline_update = (
                needs_schema_upgrade
                or previous_app_version != APPLICATION_VERSION
                or recorded_pg != actual_pg
            )
            if needs_schema_upgrade or needs_baseline_update:
                _assert_no_active_worker_connections(locked)
            if locked.invalidated:
                raise MaintenanceError("maintenance_lock_connection_lost")

            with engine.begin() as connection:
                require_maintenance_role(connection)
                if needs_schema_upgrade:
                    config.attributes["connection"] = connection
                    command.upgrade(config, BUSINESS_REVISION)
                apply_runtime_permissions(connection)
                if needs_baseline_update:
                    changed = connection.execute(update(runtime_baseline).where(
                        runtime_baseline.c.installation_id == existing["installation_id"],
                        runtime_baseline.c.mode == "ready",
                    ).values(
                        business_revision=BUSINESS_REVISION,
                        application_version=APPLICATION_VERSION,
                        postgresql_version_num=actual_pg,
                    ))
                    if changed.rowcount != 1:
                        raise MaintenanceError("upgrade_baseline_record_changed")
            baseline = assert_schema_ready(locked)
            return UpgradeResult(
                upgraded=needs_schema_upgrade or needs_baseline_update,
                previous_business_revision=previous_revision,
                previous_application_version=previous_app_version,
                baseline=baseline,
            )
    except SQLAlchemyError:
        raise MaintenanceError("database_upgrade_failed") from None
    finally:
        engine.dispose()
