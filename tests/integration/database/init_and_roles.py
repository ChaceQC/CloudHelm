"""真实 PostgreSQL 数据库初始化、角色权限隔离与事务边界集成验证。"""

from __future__ import annotations

import json
from dataclasses import asdict
from datetime import datetime, timezone

from dbos import DBOSClient, DBOSPortableJSONSerializer
from sqlalchemy import inspect, select, update
from sqlalchemy.exc import DBAPIError

from database.connection import create_business_pools, create_engine_from_settings
from database.maintenance import (
    MaintenanceError,
    initialize_database,
    maintenance_lock,
    migration_history,
    upgrade_database,
)
from database.metadata import metadata
from database.models import load_business_metadata
from database.readiness import assert_runtime_ready, assert_schema_ready, require_maintenance_role
from database.tables import BUSINESS_REVISION, runtime_baseline
from database.uow import UnitOfWork
from modules.workflow.version import APPLICATION_NAME, DBOS_SCHEMA
from tests.fixtures.database import DatabaseFixture, database_fixture


class DatabaseCheckFailure(AssertionError):
    pass


def _expect_denied(engine, statement: str) -> None:
    with UnitOfWork(engine) as uow:
        try:
            with uow.connection.begin_nested():
                uow.connection.exec_driver_sql(statement)
        except DBAPIError as failure:
            if getattr(failure.orig, "sqlstate", None) != "42501":
                raise DatabaseCheckFailure("permission_probe_wrong_sqlstate") from None
        else:
            raise DatabaseCheckFailure("forbidden_statement_was_allowed")


def _runtime_role(fixture: DatabaseFixture, role: str) -> dict[str, object]:
    pools = create_business_pools(fixture.settings(role))
    try:
        for engine in (pools.normal, pools.control):
            with UnitOfWork(engine) as uow:
                assert_runtime_ready(uow.connection, role=role)
        forbidden = [
            "CREATE SCHEMA role_forbidden",
            "CREATE TABLE cloudhelm.role_forbidden (value integer)",
            "CREATE ROLE role_forbidden",
            "ALTER TABLE cloudhelm.tasks ADD COLUMN role_forbidden boolean",
            "UPDATE cloudhelm.commands SET status_code = status_code WHERE false",
            "DELETE FROM cloudhelm.audit_records WHERE false",
            "TRUNCATE TABLE cloudhelm.task_completion_reports CASCADE",
            "UPDATE cloudhelm.runtime_baseline SET mode = mode WHERE false",
            "INSERT INTO cloudhelm.schema_migration_history "
            "(migration_id, operation_id, to_revision, application_version, status) "
            "VALUES ('denied', 'denied', '0002_schema_migration_history', '0.0.0', 'running')",
            "UPDATE cloudhelm.schema_migration_history SET status = status WHERE false",
            "DELETE FROM cloudhelm.schema_migration_history WHERE false",
            "TRUNCATE TABLE cloudhelm.schema_migration_history",
            "UPDATE cloudhelm.task_reference_records SET record_digest = record_digest WHERE false",
            "UPDATE cloudhelm.task_fact_sources SET source_digest = source_digest WHERE false",
            "UPDATE cloudhelm.source_revisions SET commit_sha = commit_sha WHERE false",
            "DELETE FROM cloudhelm.source_revisions WHERE false",
            "SET ROLE cloudhelm_migrator",
        ]
        if role == "api":
            forbidden.append("SELECT ciphertext FROM cloudhelm.environment_secret_payloads LIMIT 1")
            forbidden.append("SELECT ciphertext FROM cloudhelm.git_credential_payloads LIMIT 1")
            forbidden.append("SELECT ciphertext FROM cloudhelm.registry_credential_payloads LIMIT 1")
            forbidden.append("SELECT ciphertext FROM cloudhelm.notification_channel_secret_payloads LIMIT 1")
            forbidden.append(
                "INSERT INTO cloudhelm.user_credentials (user_id, username, password_hash) "
                "VALUES ('denied', 'denied', 'scrypt$16384$8$1$aa$bb')"
            )
            forbidden.append("UPDATE cloudhelm.user_credentials SET username = username WHERE false")
            forbidden.append("DELETE FROM cloudhelm.user_credentials WHERE false")
            forbidden.append("DELETE FROM cloudhelm.login_pairing_codes WHERE false")
            forbidden.append("DELETE FROM cloudhelm.device_sessions WHERE false")
            forbidden.append("UPDATE cloudhelm.device_sessions SET user_id = user_id WHERE false")
            forbidden.append("UPDATE cloudhelm.device_sessions SET expires_at = expires_at WHERE false")
            forbidden.append("UPDATE cloudhelm.session_access_tokens SET token_digest = token_digest WHERE false")
            forbidden.append("UPDATE cloudhelm.session_access_tokens SET session_id = session_id WHERE false")
            forbidden.append("DELETE FROM cloudhelm.agent_session_inputs WHERE false")
            forbidden.append("UPDATE cloudhelm.agent_session_inputs SET consumed_by_run_id = NULL WHERE false")
            forbidden.append(
                "INSERT INTO cloudhelm.agent_tool_io "
                "(session_id, tool_call_id, run_id, tool_name, action, display_kind, arguments_json) "
                "VALUES ('denied', 'denied', 'denied', 'denied', 'denied', 'json', '{}'::jsonb)"
            )
            forbidden.append("UPDATE cloudhelm.agent_tool_io SET ok = true WHERE false")
            forbidden.append("DELETE FROM cloudhelm.agent_tool_io WHERE false")
            forbidden.append("UPDATE cloudhelm.agent_session_turns SET kind = kind WHERE false")
            forbidden.append("DELETE FROM cloudhelm.agent_session_turns WHERE false")
        if role == "worker":
            forbidden.append("UPDATE cloudhelm.user_credentials SET failed_attempts = 0 WHERE false")
            forbidden.append("DELETE FROM cloudhelm.user_credentials WHERE false")
            forbidden.append("UPDATE cloudhelm.login_pairing_codes SET consumed_at = now() WHERE false")
            forbidden.append("DELETE FROM cloudhelm.login_pairing_codes WHERE false")
            forbidden.append("UPDATE cloudhelm.device_sessions SET refresh_token_digest = refresh_token_digest WHERE false")
            forbidden.append("UPDATE cloudhelm.device_sessions SET previous_refresh_token_digest = NULL WHERE false")
            forbidden.append("UPDATE cloudhelm.device_sessions SET last_refreshed_at = now() WHERE false")
            forbidden.append("DELETE FROM cloudhelm.device_sessions WHERE false")
            forbidden.append(
                "INSERT INTO cloudhelm.session_access_tokens "
                "(access_token_id, session_id, token_digest, expires_at) "
                "VALUES ('denied', 'denied', decode(repeat('00', 32), 'hex'), now() + interval '10 minutes')"
            )
            forbidden.append("UPDATE cloudhelm.session_access_tokens SET expires_at = expires_at WHERE false")
            forbidden.append("DELETE FROM cloudhelm.session_access_tokens WHERE false")
            forbidden.append("DELETE FROM cloudhelm.agent_session_inputs WHERE false")
            forbidden.append("UPDATE cloudhelm.agent_session_inputs SET content = content WHERE false")
            forbidden.append("UPDATE cloudhelm.agent_tool_io SET tool_name = tool_name WHERE false")
            forbidden.append("UPDATE cloudhelm.agent_session_turns SET kind = kind WHERE false")
            forbidden.append("DELETE FROM cloudhelm.agent_session_turns WHERE false")
        for statement in forbidden:
            _expect_denied(pools.normal, statement)
        with UnitOfWork(pools.normal) as uow:
            history_rows = uow.connection.exec_driver_sql(
                "SELECT migration_id, from_revision, to_revision, status "
                "FROM cloudhelm.schema_migration_history"
            ).all()
            if len(history_rows) != 1 or history_rows[0][1] is not None or history_rows[0][2] != BUSINESS_REVISION or history_rows[0][3] != "succeeded":
                raise DatabaseCheckFailure("migration_history_select_mismatch")
        if role == "worker":
            with UnitOfWork(pools.normal) as uow:
                uow.connection.exec_driver_sql("SELECT secret_version_id, ciphertext FROM cloudhelm.environment_secret_payloads LIMIT 1").all()
                uow.connection.exec_driver_sql("SELECT credential_id, ciphertext FROM cloudhelm.git_credential_payloads LIMIT 1").all()
                uow.connection.exec_driver_sql("SELECT credential_id, ciphertext FROM cloudhelm.registry_credential_payloads LIMIT 1").all()
                uow.connection.exec_driver_sql("SELECT channel_id, ciphertext FROM cloudhelm.notification_channel_secret_payloads LIMIT 1").all()
        client = DBOSClient(
            system_database_engine=pools.normal, dbos_system_schema=DBOS_SCHEMA,
            application_name=APPLICATION_NAME, serializer=DBOSPortableJSONSerializer(),
            use_listen_notify=False, retry_connection_errors=False,
        )
        try:
            if client.list_workflows(limit=1, load_input=False, load_output=False):
                raise DatabaseCheckFailure("fresh_database_contains_workflows")
        finally:
            client.destroy()
        return {"role": role, "normal_pool": pools.normal.pool.size(),
                "control_pool": pools.control.pool.size(), "denials": len(forbidden),
                "dbos_public_query": "empty"}
    finally:
        pools.dispose()


def _maintenance(fixture: DatabaseFixture) -> dict[str, object]:
    settings = fixture.settings("migrator")
    first = fixture.baseline
    repeated = initialize_database(settings)
    if first != repeated:
        raise DatabaseCheckFailure("initialization_replay_changed_baseline")
    upgraded = upgrade_database(settings)
    if upgraded != first:
        raise DatabaseCheckFailure("idempotent_upgrade_changed_baseline")
    history = migration_history(settings)
    if (
        len(history) != 1
        or history[0]["from_revision"] is not None
        or history[0]["to_revision"] != BUSINESS_REVISION
        or history[0]["status"] != "succeeded"
    ):
        raise DatabaseCheckFailure("initial_migration_history_invalid")
    engine = create_engine_from_settings(settings, purpose="maintenance")
    try:
        with maintenance_lock(engine):
            try:
                initialize_database(settings)
            except MaintenanceError as failure:
                if str(failure) != "maintenance_lock_unavailable":
                    raise DatabaseCheckFailure("unexpected_maintenance_lock_result") from None
            else:
                raise DatabaseCheckFailure("concurrent_maintenance_was_allowed")
        try:
            with UnitOfWork(engine) as uow:
                require_maintenance_role(uow.connection)
                uow.connection.execute(update(runtime_baseline).values(mode="recovery_required"))
                raise DatabaseCheckFailure("deliberate_rollback")
        except DatabaseCheckFailure as failure:
            if str(failure) != "deliberate_rollback":
                raise
        with UnitOfWork(engine) as uow:
            if assert_schema_ready(uow.connection) != first:
                raise DatabaseCheckFailure("unit_of_work_did_not_rollback")
            tables = inspect(uow.connection).get_table_names(schema="cloudhelm")
            if set(tables) != {table.name for table in metadata.tables.values()} | {"alembic_version"}:
                raise DatabaseCheckFailure("static_migration_table_set_mismatch")
            if uow.connection.scalar(select(runtime_baseline.c.dbos_schema_version)) is not None:
                raise DatabaseCheckFailure("unsupported_exact_dbos_schema_version_claim")
        return {"same_initialization_replayed": True, "maintenance_lock_rejected": True,
                "unit_of_work_rollback": True, "business_tables": len(tables) - 1,
                "dbos_schema_version": None}
    finally:
        engine.dispose()


def main() -> int:
    started_at = datetime.now(timezone.utc).isoformat()
    load_business_metadata()
    print(json.dumps({"status": "running", "method": "database-r1", "started_at": started_at}), flush=True)
    try:
        with database_fixture() as fixture:
            report = {"fixture_id": fixture.project_name, "baseline": asdict(fixture.baseline),
                      "maintenance": _maintenance(fixture),
                      "runtime_roles": [_runtime_role(fixture, role) for role in ("api", "worker")]}
        print(json.dumps({"status": "passed", "method": "database-r1", "started_at": started_at,
                          "finished_at": datetime.now(timezone.utc).isoformat(), "cleanup": "complete",
                          "scope": "WSL initialization and role checks; no worker or Task acceptance",
                          **report}, ensure_ascii=False, sort_keys=True))
        return 0
    except Exception as failure:
        safe = str(failure) if type(failure).__module__.startswith(("database.", "tests.")) else type(failure).__name__
        print(json.dumps({"status": "failed", "method": "database-r1", "reason": safe,
                          "diagnostic": getattr(failure, "public_diagnostic", None),
                          "finished_at": datetime.now(timezone.utc).isoformat()}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
