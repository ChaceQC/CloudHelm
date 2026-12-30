"""真实 PostgreSQL 数据库增量升级集成测试：覆盖旧基线建库、留存业务数据、增量迁移、权限隔离、幂等与断点续跑。"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path

from alembic import command
from sqlalchemy import UniqueConstraint, inspect, insert, select, text, update
from sqlalchemy.exc import DBAPIError

from database.commands import commands
from database.connection import create_business_pools, create_engine_from_settings
from database.maintenance import (
    MaintenanceError,
    _alembic_config,
    _initialize_dbos,
    initialize_database,
    migration_history,
    upgrade_database,
)
from database.metadata import BUSINESS_SCHEMA
from database.models import load_business_metadata
from database.permissions import apply_runtime_permissions
from database.readiness import (
    DatabaseNotReady,
    RuntimeBaseline,
    assert_runtime_ready,
    assert_schema_ready,
    current_alembic_heads,
)
from database.tables import (
    BASELINE_REVISION,
    BUSINESS_REVISION,
    runtime_baseline,
    schema_migration_history,
)
from database.uow import UnitOfWork
from modules.agent_runtime.tables import agent_sessions
from modules.builds.tables import build_runs
from modules.tasks.tables import task_declarations, tasks, work_items
from modules.delivery.deployment_tables import environment_bindings
from modules.identity.tables import audit_records, project_policies, users
from modules.projects.tables import projects
from modules.releases.tables import release_validations, releases
from modules.repositories.tables import repositories, source_revisions
from modules.workflow.version import APPLICATION_NAME, APPLICATION_VERSION, DBOS_SCHEMA, DBOS_SDK_VERSION
from tests.fixtures.database import DatabaseFixture, database_fixture

ROOT = Path(__file__).resolve().parents[3]


class MigrationCheckFailure(AssertionError):
    pass


def _digest(ch: str) -> str:
    return "sha256:" + ch * 64


def _run_manage(fixture: DatabaseFixture, *args: str) -> tuple[int, dict[str, object]]:
    env = {**os.environ, **fixture.environment_for("migrator"), "PYTHONPATH": str(ROOT)}
    proc = subprocess.run(
        [sys.executable, "-B", "-m", "database.manage", *args],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
        check=False,
    )
    raw = (proc.stdout or proc.stderr or "").strip()
    if not raw:
        raise MigrationCheckFailure(f"database.manage {' '.join(args)} 无输出")
    return proc.returncode, json.loads(raw.splitlines()[-1])


def _expect_denied(engine, statement: str) -> None:
    with UnitOfWork(engine) as uow:
        try:
            with uow.connection.begin_nested():
                uow.connection.exec_driver_sql(statement)
        except DBAPIError as failure:
            if getattr(failure.orig, "sqlstate", None) != "42501":
                raise MigrationCheckFailure("权限拒绝 SQLSTATE 不符合预期") from None
        else:
            raise MigrationCheckFailure(f"越权语句未被拒绝：{statement}")


def _bootstrap_legacy_baseline(fixture: DatabaseFixture) -> dict[str, object]:
    settings = fixture.settings("migrator")
    engine = create_engine_from_settings(settings, purpose="maintenance")
    try:
        config = _alembic_config()
        now = datetime.now(timezone.utc)
        with engine.begin() as connection:
            actual_pg = int(connection.scalar(text("SHOW server_version_num")))
            connection.exec_driver_sql("CREATE SCHEMA cloudhelm AUTHORIZATION cloudhelm_migrator")
            config.attributes["connection"] = connection
            command.upgrade(config, BASELINE_REVISION)
            connection.execute(
                text(
                    "INSERT INTO cloudhelm.runtime_baseline ("
                    "installation_id, singleton_key, mode, initialization_operation_id, "
                    "business_revision, application_name, application_version, "
                    "dbos_sdk_version, dbos_schema, dbos_schema_version, dbos_initialized, "
                    "postgresql_version_num, initialized_at"
                    ") VALUES ("
                    ":installation_id, 1, 'ready', :init_op_id, :revision, :app_name, :app_version, "
                    ":sdk_version, :dbos_schema, NULL, TRUE, :pg_version, :initialized_at"
                    ")"
                ),
                {
                    "installation_id": "install-legacy-0001",
                    "init_op_id": "init-legacy-0001",
                    "revision": BASELINE_REVISION,
                    "app_name": APPLICATION_NAME,
                    "app_version": "0.20.0",
                    "sdk_version": DBOS_SDK_VERSION,
                    "dbos_schema": DBOS_SCHEMA,
                    "pg_version": actual_pg,
                    "initialized_at": now,
                },
            )
        _initialize_dbos(settings)
        with engine.begin() as connection:
            apply_runtime_permissions(connection)
            inspector = inspect(connection)
            if inspector.has_table("schema_migration_history", schema=BUSINESS_SCHEMA):
                raise MigrationCheckFailure("0001 初装库不应预先存在 schema_migration_history 表")
            columns = {col["name"] for col in inspector.get_columns("runtime_baseline", schema=BUSINESS_SCHEMA)}
            if "upgraded_at" in columns:
                raise MigrationCheckFailure("0001 初装库不应预先存在 upgraded_at 列")
        return {"installation_id": "install-legacy-0001", "legacy_revision": BASELINE_REVISION}
    finally:
        engine.dispose()


def _insert_command(connection, command_id: str, resource_kind: str, resource_id: str, idem_key: str) -> None:
    connection.execute(insert(commands).values(
        command_id=command_id,
        caller_kind="human",
        subject_id="user-legacy-1",
        delegator_id=None,
        project_id="proj-legacy-1",
        resource_kind=resource_kind,
        resource_id=resource_id,
        idempotency_key=idem_key,
        request_schema_revision="v1",
        release_id=None,
        request_digest=_digest("a"),
        envelope_json={"command_id": command_id},
        status_code=200,
        result_json={"ok": True},
        audit_session_id="audit-sess-legacy-1",
        authorization_decision_id="audit-legacy-1",
    ))


def _seed_business_data(fixture: DatabaseFixture) -> dict[str, dict[str, object]]:
    engine = create_engine_from_settings(fixture.settings("migrator"), purpose="maintenance")
    try:
        with engine.begin() as connection:
            connection.execute(insert(users).values(
                user_id="user-legacy-1",
                display_name="增量升级验证用户",
                status="active",
                revision=1,
            ))
            connection.execute(insert(projects).values(
                project_id="proj-legacy-1",
                name="增量升级保留项目",
                owner_user_id="user-legacy-1",
                revision=2,
            ))
            connection.execute(insert(project_policies).values(project_id="proj-legacy-1"))
            connection.execute(insert(audit_records).values(
                decision_id="audit-legacy-1",
                audit_session_id="audit-sess-legacy-1",
                authentication_source="maintenance",
                caller_kind="human",
                subject_id="user-legacy-1",
                project_id="proj-legacy-1",
                scope_json={"project_id": "proj-legacy-1"},
                target_json={"project_id": "proj-legacy-1"},
                action="project.write",
                outcome="allowed",
                reason_code="allowed",
            ))
            _insert_command(connection, "cmd-task-1", "task", "task-legacy-1", "idem-task-1")
            _insert_command(connection, "cmd-repo-1", "repository", "repo-legacy-1", "idem-repo-1")
            _insert_command(connection, "cmd-build-1", "build", "build-cmd-build-1", "idem-build-1")
            _insert_command(connection, "cmd-val-1", "release", "rel-legacy-1", "idem-val-1")

            connection.execute(insert(task_declarations).values(
                declaration_id="decl-legacy-1",
                project_id="proj-legacy-1",
                declaration_json={"goal": "升级后任务数据必须保持完好"},
                declaration_digest=_digest("b"),
                created_by_command_id="cmd-task-1",
            ))
            connection.execute(insert(tasks).values(
                task_id="task-legacy-1",
                project_id="proj-legacy-1",
                declaration_id="decl-legacy-1",
                state="active",
                version=3,
                control_revision=1,
                input_validity_revision=1,
                input_status="valid",
            ))
            commit_sha = "1" * 40
            tree_id = "2" * 40
            connection.execute(insert(repositories).values(
                repository_id="repo-legacy-1",
                project_id="proj-legacy-1",
                source_revision=1,
                kind="managed_bare",
                repository_url=None,
                credential_id=None,
                target_branch="main",
                subdirectory="",
                latest_source_revision_id=None,
                latest_commit=commit_sha,
                source_json={
                    "project_id": "proj-legacy-1",
                    "source_id": "repo-legacy-1",
                    "source_revision": "1",
                    "kind": "managed_bare",
                    "target_branch": "main",
                    "source_prefix": "",
                },
                source_digest=_digest("c"),
                registered_by_command_id="cmd-repo-1",
                authorization_decision_id="audit-legacy-1",
            ))
            connection.execute(insert(source_revisions).values(
                source_revision_id="sr-legacy-1",
                project_id="proj-legacy-1",
                repository_id="repo-legacy-1",
                branch="main",
                commit_sha=commit_sha,
                subdirectory="",
                tree_id=tree_id,
                file_manifest_digest=_digest("d"),
                git_ref="refs/cloudhelm/revisions/sr-legacy-1",
                origin_kind="empty_repo",
                origin_operation_id=None,
                value_json={
                    "source_revision_id": "sr-legacy-1",
                    "project_id": "proj-legacy-1",
                    "repository_id": "repo-legacy-1",
                    "branch": "main",
                    "commit_sha": commit_sha,
                    "subdirectory": "",
                    "tree_id": tree_id,
                    "file_manifest_digest": _digest("d"),
                    "git_ref": "refs/cloudhelm/revisions/sr-legacy-1",
                },
                digest=_digest("e"),
                command_id="cmd-repo-1",
                authorization_decision_id="audit-legacy-1",
            ))
            connection.execute(insert(build_runs).values(
                build_run_id="build-cmd-build-1",
                operation_id="build-operation-cmd-build-1",
                command_id="cmd-build-1",
                project_id="proj-legacy-1",
                source_kind="source_revision",
                repository_id="repo-legacy-1",
                source_revision_id="sr-legacy-1",
                source_commit=commit_sha,
                source_manifest_digest=_digest("d"),
                variant_digest=_digest("f"),
                request_json={
                    "source_kind": "source_revision",
                    "source_revision_id": "sr-legacy-1",
                    "definition": {"services": ["app"]},
                },
                command_request_digest=_digest("1"),
                request_digest=_digest("2"),
                fixed_inputs_json={
                    "source_kind": "source_revision",
                    "variant_digest": _digest("f"),
                    "definition": {"services": ["app"]},
                    "source": {
                        "source_kind": "source_revision",
                        "repository_id": "repo-legacy-1",
                        "source_revision_id": "sr-legacy-1",
                        "commit_sha": commit_sha,
                        "file_manifest_digest": _digest("d"),
                    },
                },
                build_input_digest=_digest("3"),
                authorization_decision_id="audit-legacy-1",
            ))
            connection.execute(insert(release_validations).values(
                operation_id="rv-legacy-1",
                command_id="cmd-val-1",
                project_id="proj-legacy-1",
                source_kind="source_revision",
                source_revision_id="sr-legacy-1",
                build_operation_id="build-operation-cmd-build-1",
                state="succeeded",
                stage="finished",
                value_json={"status": "succeeded"},
                digest=_digest("4"),
                authorization_decision_id="audit-legacy-1",
            ))
            connection.execute(insert(releases).values(
                release_id="rel-legacy-1",
                project_id="proj-legacy-1",
                source_kind="source_revision",
                source_revision_id="sr-legacy-1",
                build_operation_id="build-operation-cmd-build-1",
                validation_operation_id="rv-legacy-1",
                variant_digest=_digest("f"),
                release_input_digest=_digest("5"),
                digest=_digest("6"),
                value_json={"release_id": "rel-legacy-1", "note": "旧版基线已发布的版本"},
                command_id="cmd-val-1",
                authorization_decision_id="audit-legacy-1",
            ))
            connection.execute(insert(environment_bindings).values(
                binding_id="bind-legacy-1",
                project_id="proj-legacy-1",
                environment_id="production",
                target_id="target-legacy-1",
                installation_id="remote-inst-legacy-1",
                value_json={"environment_id": "production", "target_id": "target-legacy-1"},
                digest=_digest("7"),
                environment_revision=4,
                config_revision=2,
                confirmed_release_id="rel-legacy-1",
                confirmed_state_source="deployment",
            ))
        return _read_business_snapshot(engine)
    finally:
        engine.dispose()


def _read_business_snapshot(engine) -> dict[str, dict[str, object]]:
    with engine.connect() as connection:
        user_row = dict(connection.execute(
            select(users.c.user_id, users.c.display_name, users.c.status, users.c.revision)
            .where(users.c.user_id == "user-legacy-1")
        ).mappings().one())
        project_row = dict(connection.execute(
            select(projects.c.project_id, projects.c.name, projects.c.owner_user_id, projects.c.revision)
            .where(projects.c.project_id == "proj-legacy-1")
        ).mappings().one())
        task_row = dict(connection.execute(
            select(
                tasks.c.task_id, tasks.c.project_id, tasks.c.declaration_id,
                tasks.c.state, tasks.c.version, tasks.c.control_revision,
                tasks.c.input_validity_revision, tasks.c.input_status,
            ).where(tasks.c.task_id == "task-legacy-1")
        ).mappings().one())
        release_row = dict(connection.execute(
            select(
                releases.c.release_id, releases.c.project_id, releases.c.source_kind,
                releases.c.source_revision_id, releases.c.build_operation_id,
                releases.c.digest, releases.c.value_json,
            ).where(releases.c.release_id == "rel-legacy-1")
        ).mappings().one())
        binding_row = dict(connection.execute(
            select(
                environment_bindings.c.binding_id, environment_bindings.c.project_id,
                environment_bindings.c.environment_id, environment_bindings.c.target_id,
                environment_bindings.c.environment_revision, environment_bindings.c.config_revision,
                environment_bindings.c.confirmed_release_id, environment_bindings.c.confirmed_state_source,
                environment_bindings.c.value_json,
            ).where(environment_bindings.c.binding_id == "bind-legacy-1")
        ).mappings().one())
    return {
        "user": user_row,
        "project": project_row,
        "task": task_row,
        "release": release_row,
        "environment_binding": binding_row,
    }


def _verify_pre_upgrade_checks(fixture: DatabaseFixture) -> dict[str, object]:
    migrator_settings = fixture.settings("migrator")
    engine = create_engine_from_settings(migrator_settings, purpose="maintenance")
    try:
        with engine.connect() as connection:
            try:
                assert_schema_ready(connection)
            except DatabaseNotReady as exc:
                if str(exc) != "database_upgrade_required":
                    raise MigrationCheckFailure(f"预期 database_upgrade_required，实际为 {exc}") from None
            else:
                raise MigrationCheckFailure("旧版库上 assert_schema_ready 不应放行")

        # 验证真正未知的版本与落后版本区分开：未知版本应返回 database_baseline_incompatible
        with engine.connect() as connection:
            trans = connection.begin()
            try:
                connection.execute(text(
                    "UPDATE cloudhelm.runtime_baseline SET business_revision = '9999_unknown_revision'"
                ))
                connection.execute(text(
                    "UPDATE cloudhelm.alembic_version SET version_num = '9999_unknown_revision'"
                ))
                try:
                    assert_schema_ready(connection)
                except DatabaseNotReady as exc:
                    if str(exc) != "database_baseline_incompatible":
                        raise MigrationCheckFailure(f"未知版本应返回 database_baseline_incompatible，实际为 {exc}") from None
                else:
                    raise MigrationCheckFailure("未知版本不应通过就绪检查")
            finally:
                trans.rollback()

        for role in ("api", "worker"):
            pools = create_business_pools(fixture.settings(role))
            try:
                with UnitOfWork(pools.normal) as uow:
                    try:
                        assert_runtime_ready(uow.connection, role=role)
                    except DatabaseNotReady as exc:
                        if str(exc) != "database_upgrade_required":
                            raise MigrationCheckFailure(f"角色 {role} 预期 database_upgrade_required，实际为 {exc}") from None
                    else:
                        raise MigrationCheckFailure(f"旧版库上角色 {role} 不应通过启动检查")
            finally:
                pools.dispose()

        try:
            initialize_database(migrator_settings)
        except DatabaseNotReady as exc:
            if str(exc) != "database_upgrade_required":
                raise MigrationCheckFailure(f"旧版库调用 initialize_database 预期 database_upgrade_required，实际为 {exc}") from None
        else:
            raise MigrationCheckFailure("旧版库调用 initialize_database 不应直接放行")

        status_rc, status_out = _run_manage(fixture, "status")
        if (
            status_rc != 0
            or status_out.get("status") != "upgrade_required"
            or status_out.get("current_revision") != BASELINE_REVISION
            or status_out.get("target_revision") != BUSINESS_REVISION
        ):
            raise MigrationCheckFailure(f"manage status 返回不符合预期：rc={status_rc}, out={status_out}")

        hist_rc, hist_out = _run_manage(fixture, "history")
        if hist_rc != 0 or hist_out.get("history") != []:
            raise MigrationCheckFailure(f"旧版库 manage history 返回不符合预期：rc={hist_rc}, out={hist_out}")

        return {"status_output": status_out, "incompatible_distinguished": True}
    finally:
        engine.dispose()


def _verify_schema_matches_metadata(connection) -> dict[str, int]:
    metadata = load_business_metadata()
    inspector = inspect(connection)
    actual_tables = set(inspector.get_table_names(schema=BUSINESS_SCHEMA))
    expected_tables = {table.name for table in metadata.tables.values()}
    if actual_tables != expected_tables | {"alembic_version"}:
        raise MigrationCheckFailure(
            f"迁移后表集合不一致：多余={sorted(actual_tables - expected_tables - {'alembic_version'})}，"
            f"缺失={sorted(expected_tables - actual_tables)}"
        )

    checked_columns = 0
    checked_indexes = 0
    for table in metadata.tables.values():
        actual_cols = {col["name"] for col in inspector.get_columns(table.name, schema=BUSINESS_SCHEMA)}
        expected_cols = {col.name for col in table.columns}
        if actual_cols != expected_cols:
            raise MigrationCheckFailure(
                f"表 {table.name} 列集合不一致：多余={sorted(actual_cols - expected_cols)}，"
                f"缺失={sorted(expected_cols - actual_cols)}"
            )
        checked_columns += len(expected_cols)

        expected_unique_colsets = {
            tuple(col.name for col in constraint.columns)
            for constraint in table.constraints
            if isinstance(constraint, UniqueConstraint)
        }
        raw_indexes = inspector.get_indexes(table.name, schema=BUSINESS_SCHEMA)
        actual_indexes: set[str] = set()
        for idx in raw_indexes:
            if idx.get("duplicates_constraint") and tuple(idx["column_names"]) in expected_unique_colsets:
                continue
            actual_indexes.add(idx["name"])
        expected_indexes = {idx.name for idx in table.indexes}
        if actual_indexes != expected_indexes:
            raise MigrationCheckFailure(
                f"表 {table.name} 索引集合不一致：多余={sorted(actual_indexes - expected_indexes)}，"
                f"缺失={sorted(expected_indexes - actual_indexes)}"
            )
        checked_indexes += len(expected_indexes)

    return {"tables": len(expected_tables), "columns": checked_columns, "indexes": checked_indexes}


def _verify_runtime_roles_after_upgrade(fixture: DatabaseFixture, expected_snapshot: dict[str, dict[str, object]]) -> None:
    for role in ("api", "worker"):
        pools = create_business_pools(fixture.settings(role))
        try:
            with UnitOfWork(pools.normal) as uow:
                baseline = assert_runtime_ready(uow.connection, role=role)
                if baseline.business_revision != BUSINESS_REVISION:
                    raise MigrationCheckFailure(f"角色 {role} 读取到的基线版本不正确")
                history_rows = uow.connection.exec_driver_sql(
                    "SELECT operation_id, from_revision, to_revision, status "
                    "FROM cloudhelm.schema_migration_history"
                ).all()
                if not history_rows:
                    raise MigrationCheckFailure(f"角色 {role} 无法读取 schema_migration_history")
            if _read_business_snapshot(pools.normal) != expected_snapshot:
                raise MigrationCheckFailure(f"角色 {role} 读取到的业务数据与升级前不一致")

            for stmt in (
                "INSERT INTO cloudhelm.schema_migration_history "
                "(migration_id, operation_id, to_revision, application_version, status) "
                "VALUES ('denied', 'denied', '0002_schema_migration_history', '0.0.0', 'running')",
                "UPDATE cloudhelm.schema_migration_history SET status = status WHERE false",
                "DELETE FROM cloudhelm.schema_migration_history WHERE false",
                "TRUNCATE TABLE cloudhelm.schema_migration_history",
                "UPDATE cloudhelm.runtime_baseline SET mode = mode WHERE false",
            ):
                _expect_denied(pools.normal, stmt)
            if role == "api":
                for stmt in (
                    "INSERT INTO cloudhelm.user_credentials (user_id, username, password_hash) "
                    "VALUES ('denied', 'denied', 'scrypt$16384$8$1$aa$bb')",
                    "UPDATE cloudhelm.user_credentials SET username = username WHERE false",
                    "DELETE FROM cloudhelm.user_credentials WHERE false",
                    "DELETE FROM cloudhelm.login_pairing_codes WHERE false",
                    "DELETE FROM cloudhelm.device_sessions WHERE false",
                    "UPDATE cloudhelm.device_sessions SET user_id = user_id WHERE false",
                    "UPDATE cloudhelm.device_sessions SET expires_at = expires_at WHERE false",
                    "UPDATE cloudhelm.session_access_tokens SET token_digest = token_digest WHERE false",
                    "UPDATE cloudhelm.session_access_tokens SET session_id = session_id WHERE false",
                    "DELETE FROM cloudhelm.agent_session_inputs WHERE false",
                    "UPDATE cloudhelm.agent_session_inputs SET consumed_by_run_id = NULL WHERE false",
                    "INSERT INTO cloudhelm.agent_tool_io "
                    "(session_id, tool_call_id, run_id, tool_name, action, display_kind, arguments_json) "
                    "VALUES ('denied', 'denied', 'denied', 'denied', 'denied', 'json', '{}'::jsonb)",
                    "UPDATE cloudhelm.agent_tool_io SET ok = true WHERE false",
                    "DELETE FROM cloudhelm.agent_tool_io WHERE false",
                    "UPDATE cloudhelm.agent_session_turns SET kind = kind WHERE false",
                    "DELETE FROM cloudhelm.agent_session_turns WHERE false",
                ):
                    _expect_denied(pools.normal, stmt)
            else:
                for stmt in (
                    "UPDATE cloudhelm.user_credentials SET failed_attempts = 0 WHERE false",
                    "DELETE FROM cloudhelm.user_credentials WHERE false",
                    "UPDATE cloudhelm.login_pairing_codes SET consumed_at = now() WHERE false",
                    "DELETE FROM cloudhelm.login_pairing_codes WHERE false",
                    "UPDATE cloudhelm.device_sessions SET refresh_token_digest = refresh_token_digest WHERE false",
                    "UPDATE cloudhelm.device_sessions SET previous_refresh_token_digest = NULL WHERE false",
                    "UPDATE cloudhelm.device_sessions SET last_refreshed_at = now() WHERE false",
                    "DELETE FROM cloudhelm.device_sessions WHERE false",
                    "INSERT INTO cloudhelm.session_access_tokens "
                    "(access_token_id, session_id, token_digest, expires_at) "
                    "VALUES ('denied', 'denied', decode(repeat('00', 32), 'hex'), now() + interval '10 minutes')",
                    "UPDATE cloudhelm.session_access_tokens SET expires_at = expires_at WHERE false",
                    "DELETE FROM cloudhelm.session_access_tokens WHERE false",
                    "DELETE FROM cloudhelm.agent_session_inputs WHERE false",
                    "UPDATE cloudhelm.agent_session_inputs SET content = content WHERE false",
                    "UPDATE cloudhelm.agent_tool_io SET tool_name = tool_name WHERE false",
                    "UPDATE cloudhelm.agent_session_turns SET kind = kind WHERE false",
                    "DELETE FROM cloudhelm.agent_session_turns WHERE false",
                ):
                    _expect_denied(pools.normal, stmt)
        finally:
            pools.dispose()


def _verify_interrupted_upgrade_resume(
    fixture: DatabaseFixture, expected_snapshot: dict[str, dict[str, object]]
) -> dict[str, object]:
    migrator_settings = fixture.settings("migrator")
    engine = create_engine_from_settings(migrator_settings, purpose="maintenance")
    try:
        resume_op = "upgrade-resume-op-001"
        with engine.begin() as connection:
            connection.execute(update(runtime_baseline).values(
                mode="upgrading",
                business_revision=BASELINE_REVISION,
            ))
            connection.execute(insert(schema_migration_history).values(
                migration_id="mig-interrupted-001",
                operation_id=resume_op,
                from_revision=BASELINE_REVISION,
                to_revision=BUSINESS_REVISION,
                application_version=APPLICATION_VERSION,
                status="running",
                started_at=datetime.now(timezone.utc),
                finished_at=None,
            ))

        with engine.connect() as connection:
            try:
                assert_schema_ready(connection)
            except DatabaseNotReady as exc:
                if str(exc) != "database_recovery_gate_closed":
                    raise MigrationCheckFailure(f"upgrading 状态应阻断普通启动，实际异常：{exc}") from None
            else:
                raise MigrationCheckFailure("upgrading 状态不应通过普通就绪检查")

        status_rc, status_out = _run_manage(fixture, "status")
        if status_rc != 0 or status_out.get("status") != "upgrading" or status_out.get("upgrade_operation_id") != resume_op:
            raise MigrationCheckFailure(f"upgrading 状态查询不符合预期：rc={status_rc}, out={status_out}")

        try:
            upgrade_database(migrator_settings, operation_id="upgrade-wrong-op-999")
        except MaintenanceError as exc:
            if str(exc) != "upgrade_operation_id_mismatch":
                raise MigrationCheckFailure(f"不一致 operation_id 预期 upgrade_operation_id_mismatch，实际为 {exc}") from None
        else:
            raise MigrationCheckFailure("不一致的 operation_id 续跑应当被拒绝")

        resumed = upgrade_database(migrator_settings, operation_id=resume_op)
        if resumed.business_revision != BUSINESS_REVISION:
            raise MigrationCheckFailure("续跑升级后基线版本不正确")
        if _read_business_snapshot(engine) != expected_snapshot:
            raise MigrationCheckFailure("续跑升级后业务数据发生变化")

        history = migration_history(migrator_settings)
        resumed_rows = [item for item in history if item["operation_id"] == resume_op]
        if len(resumed_rows) != 1 or resumed_rows[0]["status"] != "succeeded" or resumed_rows[0]["finished_at"] is None:
            raise MigrationCheckFailure(f"续跑迁移记录状态异常：{resumed_rows}")

        return {"mismatch_rejected": True, "same_operation_resumed": True, "history_entries": len(history)}
    finally:
        engine.dispose()


def _run_upgrade_scenario(fixture: DatabaseFixture) -> dict[str, object]:
    legacy_info = _bootstrap_legacy_baseline(fixture)
    expected_snapshot = _seed_business_data(fixture)
    pre_checks = _verify_pre_upgrade_checks(fixture)

    migrator_settings = fixture.settings("migrator")
    upgraded: RuntimeBaseline = upgrade_database(migrator_settings, operation_id="upgrade-op-001")
    if (
        upgraded.installation_id != "install-legacy-0001"
        or upgraded.initialization_operation_id != "init-legacy-0001"
        or upgraded.business_revision != BUSINESS_REVISION
        or upgraded.application_version != APPLICATION_VERSION
    ):
        raise MigrationCheckFailure(f"升级后 RuntimeBaseline 不符合预期：{upgraded}")

    engine = create_engine_from_settings(migrator_settings, purpose="maintenance")
    try:
        if _read_business_snapshot(engine) != expected_snapshot:
            raise MigrationCheckFailure("增量升级后业务数据与升级前快照不一致")
        with engine.connect() as connection:
            if current_alembic_heads(connection) != (BUSINESS_REVISION,):
                raise MigrationCheckFailure("升级后 alembic_version 未指向最新 head")
            baseline_row = connection.execute(select(runtime_baseline)).mappings().one()
            if (
                baseline_row["mode"] != "ready"
                or baseline_row["business_revision"] != BUSINESS_REVISION
                or baseline_row["application_version"] != APPLICATION_VERSION
                or baseline_row["upgraded_at"] is None
            ):
                raise MigrationCheckFailure(f"升级后 runtime_baseline 记录异常：{dict(baseline_row)}")
            upgraded_at_first = baseline_row["upgraded_at"]
            schema_counts = _verify_schema_matches_metadata(connection)

        _verify_runtime_roles_after_upgrade(fixture, expected_snapshot)

        history = migration_history(migrator_settings)
        if (
            len(history) != 1
            or history[0]["operation_id"] != "upgrade-op-001"
            or history[0]["from_revision"] != BASELINE_REVISION
            or history[0]["to_revision"] != BUSINESS_REVISION
            or history[0]["application_version"] != APPLICATION_VERSION
            or history[0]["status"] != "succeeded"
            or history[0]["finished_at"] is None
        ):
            raise MigrationCheckFailure(f"升级后迁移历史不符合预期：{history}")

        hist_rc, hist_out = _run_manage(fixture, "history")
        if hist_rc != 0 or hist_out.get("history") != history:
            raise MigrationCheckFailure(f"manage history 与 API 返回不一致：rc={hist_rc}, out={hist_out}")

        status_rc, status_out = _run_manage(fixture, "status")
        if status_rc != 0 or status_out.get("status") != "ready" or status_out.get("business_revision") != BUSINESS_REVISION:
            raise MigrationCheckFailure(f"升级后 manage status 不符合预期：rc={status_rc}, out={status_out}")

        # 重复执行 upgrade_database 与 manage upgrade 必须保持幂等且不重复写入历史
        repeated = upgrade_database(migrator_settings, operation_id="upgrade-op-repeat")
        if repeated != upgraded:
            raise MigrationCheckFailure("重复执行 upgrade_database 改变了 RuntimeBaseline")
        cli_rc, cli_out = _run_manage(fixture, "upgrade")
        if cli_rc != 0 or cli_out.get("status") != "ready":
            raise MigrationCheckFailure(f"幂等执行 manage upgrade 失败：rc={cli_rc}, out={cli_out}")
        with engine.connect() as connection:
            upgraded_at_after = connection.scalar(select(runtime_baseline.c.upgraded_at))
        if upgraded_at_after != upgraded_at_first:
            raise MigrationCheckFailure("幂等重跑不应改写 upgraded_at")
        if len(migration_history(migrator_settings)) != 1:
            raise MigrationCheckFailure("幂等重跑不应新增迁移历史记录")

        resume_report = _verify_interrupted_upgrade_resume(fixture, expected_snapshot)
        return {
            "legacy": legacy_info,
            "pre_upgrade": pre_checks,
            "upgraded_baseline": asdict(upgraded),
            "schema": schema_counts,
            "data_preserved": True,
            "idempotent_replay": True,
            "resume": resume_report,
        }
    finally:
        engine.dispose()


def _verify_0002_to_0003_upgrade(fixture: DatabaseFixture) -> dict[str, object]:
    """验证从 0002_schema_migration_history 增量升级到 0003_user_login_and_pairing。"""
    settings = fixture.settings("migrator")
    engine = create_engine_from_settings(settings, purpose="maintenance")
    try:
        config = _alembic_config()
        now = datetime.now(timezone.utc)
        with engine.begin() as connection:
            actual_pg = int(connection.scalar(text("SHOW server_version_num")))
            connection.exec_driver_sql("CREATE SCHEMA cloudhelm AUTHORIZATION cloudhelm_migrator")
            config.attributes["connection"] = connection
            command.upgrade(config, "0002_schema_migration_history")
            connection.execute(
                text(
                    "INSERT INTO cloudhelm.runtime_baseline ("
                    "installation_id, singleton_key, mode, initialization_operation_id, "
                    "business_revision, application_name, application_version, "
                    "dbos_sdk_version, dbos_schema, dbos_schema_version, dbos_initialized, "
                    "postgresql_version_num, initialized_at"
                    ") VALUES ("
                    ":installation_id, 1, 'ready', :init_op_id, '0002_schema_migration_history', :app_name, :app_version, "
                    ":sdk_version, :dbos_schema, NULL, TRUE, :pg_version, :initialized_at"
                    ")"
                ),
                {
                    "installation_id": "install-legacy-0002",
                    "init_op_id": "init-legacy-0002",
                    "app_name": APPLICATION_NAME,
                    "app_version": "0.21.0",
                    "sdk_version": DBOS_SDK_VERSION,
                    "dbos_schema": DBOS_SCHEMA,
                    "pg_version": actual_pg,
                    "initialized_at": now,
                },
            )
            connection.execute(insert(users).values(
                user_id="user-from-0002",
                display_name="0002 升级保留用户",
                status="active",
                revision=1,
            ))
        _initialize_dbos(settings)
        with engine.begin() as connection:
            apply_runtime_permissions(connection)
            inspector = inspect(connection)
            if inspector.has_table("user_credentials", schema=BUSINESS_SCHEMA):
                raise MigrationCheckFailure("0002 数据库不应预先存在 user_credentials 表")
            if inspector.has_table("login_pairing_codes", schema=BUSINESS_SCHEMA):
                raise MigrationCheckFailure("0002 数据库不应预先存在 login_pairing_codes 表")

        upgraded = upgrade_database(settings, operation_id="upgrade-0002-to-0003")
        if upgraded.business_revision != BUSINESS_REVISION:
            raise MigrationCheckFailure(f"0002 升级后版本不匹配：{upgraded.business_revision}")
        with engine.connect() as connection:
            counts = _verify_schema_matches_metadata(connection)
            kept = connection.scalar(select(users.c.display_name).where(users.c.user_id == "user-from-0002"))
            if kept != "0002 升级保留用户":
                raise MigrationCheckFailure("0002 -> 0003 升级后已有用户数据丢失")
        history = migration_history(settings)
        if (
            len(history) != 1
            or history[0]["from_revision"] != "0002_schema_migration_history"
            or history[0]["to_revision"] != BUSINESS_REVISION
            or history[0]["status"] != "succeeded"
        ):
            raise MigrationCheckFailure(f"0002 -> 0003 迁移历史不符合预期：{history}")
        return {"from_revision": "0002_schema_migration_history", "to_revision": BUSINESS_REVISION, "schema": counts}
    finally:
        engine.dispose()


def _verify_0003_to_0004_upgrade(fixture: DatabaseFixture) -> dict[str, object]:
    """验证从 0003_user_login_and_pairing 增量升级到 0004_agent_harness_threads。"""
    settings = fixture.settings("migrator")
    engine = create_engine_from_settings(settings, purpose="maintenance")
    try:
        config = _alembic_config()
        now = datetime.now(timezone.utc)
        primary_created = datetime(2026, 12, 1, 8, 0, 0, tzinfo=timezone.utc)
        specialist_created = datetime(2026, 12, 2, 9, 30, 0, tzinfo=timezone.utc)
        with engine.begin() as connection:
            actual_pg = int(connection.scalar(text("SHOW server_version_num")))
            connection.exec_driver_sql("CREATE SCHEMA cloudhelm AUTHORIZATION cloudhelm_migrator")
            config.attributes["connection"] = connection
            command.upgrade(config, "0003_user_login_and_pairing")
            connection.execute(
                text(
                    "INSERT INTO cloudhelm.runtime_baseline ("
                    "installation_id, singleton_key, mode, initialization_operation_id, "
                    "business_revision, application_name, application_version, "
                    "dbos_sdk_version, dbos_schema, dbos_schema_version, dbos_initialized, "
                    "postgresql_version_num, initialized_at"
                    ") VALUES ("
                    ":installation_id, 1, 'ready', :init_op_id, '0003_user_login_and_pairing', :app_name, :app_version, "
                    ":sdk_version, :dbos_schema, NULL, TRUE, :pg_version, :initialized_at"
                    ")"
                ),
                {
                    "installation_id": "install-legacy-0003",
                    "init_op_id": "init-legacy-0003",
                    "app_name": APPLICATION_NAME,
                    "app_version": "0.35.0",
                    "sdk_version": DBOS_SDK_VERSION,
                    "dbos_schema": DBOS_SCHEMA,
                    "pg_version": actual_pg,
                    "initialized_at": now,
                },
            )
            connection.execute(insert(users).values(
                user_id="user-from-0003",
                display_name="0003 升级保留用户",
                status="active",
                revision=1,
            ))
            connection.execute(insert(projects).values(
                project_id="proj-from-0003",
                name="0003 升级保留项目",
                owner_user_id="user-from-0003",
                revision=1,
            ))
            connection.execute(insert(project_policies).values(project_id="proj-from-0003"))
            connection.execute(insert(audit_records).values(
                decision_id="audit-0003-1",
                audit_session_id="audit-sess-0003-1",
                authentication_source="maintenance",
                caller_kind="human",
                subject_id="user-from-0003",
                project_id="proj-from-0003",
                scope_json={"project_id": "proj-from-0003"},
                target_json={"project_id": "proj-from-0003"},
                action="project.write",
                outcome="allowed",
                reason_code="allowed",
            ))
            for cmd_id, kind, res_id, idem in (
                ("cmd-0003-task", "task", "task-from-0003", "idem-0003-task"),
                ("cmd-0003-sess-1", "agent_session", "sess-from-0003-primary", "idem-0003-sess-1"),
                ("cmd-0003-analysis", "deployment_analysis", "analysis-from-0003", "idem-0003-analysis"),
                ("cmd-0003-sess-2", "agent_session", "sess-from-0003-specialist", "idem-0003-sess-2"),
            ):
                connection.execute(insert(commands).values(
                    command_id=cmd_id,
                    caller_kind="human",
                    subject_id="user-from-0003",
                    delegator_id=None,
                    project_id="proj-from-0003",
                    resource_kind=kind,
                    resource_id=res_id,
                    idempotency_key=idem,
                    request_schema_revision="v1",
                    release_id=None,
                    request_digest=_digest("a"),
                    envelope_json={"command_id": cmd_id},
                    status_code=200,
                    result_json={"ok": True},
                    audit_session_id="audit-sess-0003-1",
                    authorization_decision_id="audit-0003-1",
                ))
            connection.execute(insert(task_declarations).values(
                declaration_id="decl-from-0003",
                project_id="proj-from-0003",
                declaration_json={"goal": "验证 0003 升级到 0004 历史会话回填"},
                declaration_digest=_digest("b"),
                created_by_command_id="cmd-0003-task",
            ))
            connection.execute(insert(tasks).values(
                task_id="task-from-0003",
                project_id="proj-from-0003",
                declaration_id="decl-from-0003",
                state="active",
                version=2,
                control_revision=1,
                input_validity_revision=1,
                input_status="valid",
            ))
            connection.execute(insert(work_items).values(
                work_item_id="wi-from-0003",
                task_id="task-from-0003",
                declaration_id="decl-from-0003",
                goal="开发主流程验证",
            ))
            connection.execute(
                text(
                    "INSERT INTO cloudhelm.deployment_analyses ("
                    "analysis_id, project_id, source_ref_json, app_directory, reason, "
                    "command_id, budget_amount, budget_currency, created_by"
                    ") VALUES ("
                    "'analysis-from-0003', 'proj-from-0003', '{}'::jsonb, '.', '升级回填验证', "
                    "'cmd-0003-analysis', '2', 'USD', 'user-from-0003'"
                    ")"
                )
            )
            connection.execute(
                text(
                    "INSERT INTO cloudhelm.agent_sessions ("
                    "session_id, task_id, work_item_id, analysis_id, incident_id, "
                    "source_command_id, version, auto_continue_rounds, state, epoch_id, created_at"
                    ") VALUES ("
                    "'sess-from-0003-primary', 'task-from-0003', 'wi-from-0003', NULL, NULL, "
                    "'cmd-0003-sess-1', 1, 0, 'idle', 'epoch-1', :created_at"
                    ")"
                ),
                {"created_at": primary_created},
            )
            connection.execute(
                text(
                    "INSERT INTO cloudhelm.agent_sessions ("
                    "session_id, task_id, work_item_id, analysis_id, incident_id, "
                    "source_command_id, version, auto_continue_rounds, state, epoch_id, created_at"
                    ") VALUES ("
                    "'sess-from-0003-specialist', NULL, NULL, 'analysis-from-0003', NULL, "
                    "'cmd-0003-sess-2', 1, 0, 'paused', 'epoch-2', :created_at"
                    ")"
                ),
                {"created_at": specialist_created},
            )
        _initialize_dbos(settings)
        with engine.begin() as connection:
            apply_runtime_permissions(connection)
            inspector = inspect(connection)
            for legacy_table in (
                "interface_change_proposals",
                "interface_change_notices",
                "agent_messages",
                "agent_inbox_deliveries",
            ):
                if not inspector.has_table(legacy_table, schema=BUSINESS_SCHEMA):
                    raise MigrationCheckFailure(f"0003 数据库缺少旧表 {legacy_table}")
            for new_table in ("agent_session_inputs", "agent_tool_io", "agent_session_turns"):
                if inspector.has_table(new_table, schema=BUSINESS_SCHEMA):
                    raise MigrationCheckFailure(f"0003 数据库不应预先存在新表 {new_table}")

        upgraded = upgrade_database(settings, operation_id="upgrade-0003-to-0004")
        if upgraded.business_revision != BUSINESS_REVISION:
            raise MigrationCheckFailure(f"0003 升级后版本不匹配：{upgraded.business_revision}")
        with engine.connect() as connection:
            inspector = inspect(connection)
            for legacy_table in (
                "interface_change_proposals",
                "interface_change_notices",
                "agent_messages",
                "agent_inbox_deliveries",
            ):
                if inspector.has_table(legacy_table, schema=BUSINESS_SCHEMA):
                    raise MigrationCheckFailure(f"升级到 0004 后旧表 {legacy_table} 未删除")
            for new_table in ("agent_session_inputs", "agent_tool_io", "agent_session_turns"):
                if not inspector.has_table(new_table, schema=BUSINESS_SCHEMA):
                    raise MigrationCheckFailure(f"升级到 0004 后缺少新表 {new_table}")
            task_cols = {col["name"] for col in inspector.get_columns("tasks", schema=BUSINESS_SCHEMA)}
            project_cols = {col["name"] for col in inspector.get_columns("projects", schema=BUSINESS_SCHEMA)}
            if "collaboration_mode" in task_cols:
                raise MigrationCheckFailure("升级到 0004 后 tasks.collaboration_mode 列未删除")
            if "default_collaboration_mode" in project_cols:
                raise MigrationCheckFailure("升级到 0004 后 projects.default_collaboration_mode 列未删除")

            kept_project = connection.scalar(select(projects.c.name).where(projects.c.project_id == "proj-from-0003"))
            kept_task = connection.scalar(select(tasks.c.state).where(tasks.c.task_id == "task-from-0003"))
            if kept_project != "0003 升级保留项目" or kept_task != "active":
                raise MigrationCheckFailure("0003 -> 0004 升级后已有项目或任务数据异常")

            sessions_by_id = {
                row["session_id"]: dict(row)
                for row in connection.execute(
                    select(
                        agent_sessions.c.session_id,
                        agent_sessions.c.parent_session_id,
                        agent_sessions.c.session_kind,
                        agent_sessions.c.state,
                        agent_sessions.c.created_at,
                        agent_sessions.c.last_activity_at,
                    )
                ).mappings()
            }
            primary_row = sessions_by_id.get("sess-from-0003-primary")
            specialist_row = sessions_by_id.get("sess-from-0003-specialist")
            if (
                primary_row is None
                or primary_row["session_kind"] != "primary"
                or primary_row["parent_session_id"] is not None
                or primary_row["last_activity_at"] != primary_created
            ):
                raise MigrationCheckFailure(f"主会话回填结果不符合预期：{primary_row}")
            if (
                specialist_row is None
                or specialist_row["session_kind"] != "specialist"
                or specialist_row["parent_session_id"] is not None
                or specialist_row["last_activity_at"] != specialist_created
            ):
                raise MigrationCheckFailure(f"专员会话回填结果不符合预期：{specialist_row}")

            counts = _verify_schema_matches_metadata(connection)

        history = migration_history(settings)
        if (
            len(history) != 1
            or history[0]["from_revision"] != "0003_user_login_and_pairing"
            or history[0]["to_revision"] != BUSINESS_REVISION
            or history[0]["status"] != "succeeded"
        ):
            raise MigrationCheckFailure(f"0003 -> 0004 迁移历史不符合预期：{history}")
        return {
            "from_revision": "0003_user_login_and_pairing",
            "to_revision": BUSINESS_REVISION,
            "sessions_backfilled": 2,
            "schema": counts,
        }
    finally:
        engine.dispose()


def _verify_0007_to_0008_upgrade(fixture: DatabaseFixture) -> dict[str, object]:
    """验证从 0007_source_verifications 增量升级到 0008_dual_token_sessions。"""
    settings = fixture.settings("migrator")
    engine = create_engine_from_settings(settings, purpose="maintenance")
    try:
        config = _alembic_config()
        now = datetime.now(timezone.utc)
        with engine.begin() as connection:
            actual_pg = int(connection.scalar(text("SHOW server_version_num")))
            connection.exec_driver_sql("CREATE SCHEMA cloudhelm AUTHORIZATION cloudhelm_migrator")
            config.attributes["connection"] = connection
            command.upgrade(config, "0007_source_verifications")
            connection.execute(
                text(
                    "INSERT INTO cloudhelm.runtime_baseline ("
                    "installation_id, singleton_key, mode, initialization_operation_id, "
                    "business_revision, application_name, application_version, "
                    "dbos_sdk_version, dbos_schema, dbos_schema_version, dbos_initialized, "
                    "postgresql_version_num, initialized_at"
                    ") VALUES ("
                    ":installation_id, 1, 'ready', :init_op_id, '0007_source_verifications', :app_name, :app_version, "
                    ":sdk_version, :dbos_schema, NULL, TRUE, :pg_version, :initialized_at"
                    ")"
                ),
                {
                    "installation_id": "install-legacy-0007",
                    "init_op_id": "init-legacy-0007",
                    "app_name": APPLICATION_NAME,
                    "app_version": APPLICATION_VERSION,
                    "sdk_version": DBOS_SDK_VERSION,
                    "dbos_schema": DBOS_SCHEMA,
                    "pg_version": actual_pg,
                    "initialized_at": now,
                },
            )
            connection.execute(insert(users).values(
                user_id="user-from-0007",
                display_name="0007 升级保留用户",
                status="active",
                revision=1,
            ))
            connection.execute(
                text(
                    "INSERT INTO cloudhelm.device_sessions ("
                    "session_id, user_id, token_digest, issued_at, expires_at, revoked_at, revision"
                    ") VALUES ("
                    "'sess-legacy-0007', 'user-from-0007', decode(repeat('ab', 32), 'hex'), "
                    "now() - interval '1 hour', now() + interval '1 day', NULL, 1"
                    ")"
                )
            )
        _initialize_dbos(settings)
        with engine.begin() as connection:
            apply_runtime_permissions(connection)
            inspector = inspect(connection)
            if inspector.has_table("session_access_tokens", schema=BUSINESS_SCHEMA):
                raise MigrationCheckFailure("0007 数据库不应预先存在 session_access_tokens 表")
            ds_cols_before = {col["name"] for col in inspector.get_columns("device_sessions", schema=BUSINESS_SCHEMA)}
            if "token_digest" not in ds_cols_before or "refresh_token_digest" in ds_cols_before:
                raise MigrationCheckFailure(f"0007 device_sessions 列不符合预期：{sorted(ds_cols_before)}")

        upgraded = upgrade_database(settings, operation_id="upgrade-0007-to-0008")
        if upgraded.business_revision != BUSINESS_REVISION:
            raise MigrationCheckFailure(f"0007 升级后版本不匹配：{upgraded.business_revision}")
        with engine.connect() as connection:
            inspector = inspect(connection)
            if not inspector.has_table("session_access_tokens", schema=BUSINESS_SCHEMA):
                raise MigrationCheckFailure("升级到 0008 后缺少 session_access_tokens 表")
            sat_indexes = {idx["name"] for idx in inspector.get_indexes("session_access_tokens", schema=BUSINESS_SCHEMA)}
            if "ix_session_access_tokens_session_expires" not in sat_indexes:
                raise MigrationCheckFailure(f"session_access_tokens 缺少预期索引：{sorted(sat_indexes)}")
            ds_cols_after = {col["name"] for col in inspector.get_columns("device_sessions", schema=BUSINESS_SCHEMA)}
            if "token_digest" in ds_cols_after:
                raise MigrationCheckFailure("升级到 0008 后 device_sessions.token_digest 未重命名")
            for required_col in ("refresh_token_digest", "previous_refresh_token_digest", "last_refreshed_at"):
                if required_col not in ds_cols_after:
                    raise MigrationCheckFailure(f"升级到 0008 后 device_sessions 缺少列：{required_col}")
            legacy_session = connection.execute(
                text(
                    "SELECT user_id, revoked_at, previous_refresh_token_digest, last_refreshed_at "
                    "FROM cloudhelm.device_sessions WHERE session_id = 'sess-legacy-0007'"
                )
            ).mappings().one()
            if legacy_session["user_id"] != "user-from-0007" or legacy_session["revoked_at"] is None:
                raise MigrationCheckFailure(f"升级到 0008 后旧未吊销会话未被自动作废：{dict(legacy_session)}")
            counts = _verify_schema_matches_metadata(connection)

        # 验证升级后 api/worker 角色在 session_access_tokens 与 device_sessions 上的分权隔离
        for role in ("api", "worker"):
            pools = create_business_pools(fixture.settings(role))
            try:
                if role == "api":
                    _expect_denied(pools.normal, "DELETE FROM cloudhelm.device_sessions WHERE false")
                    _expect_denied(pools.normal, "UPDATE cloudhelm.device_sessions SET user_id = user_id WHERE false")
                    _expect_denied(pools.normal, "UPDATE cloudhelm.session_access_tokens SET token_digest = token_digest WHERE false")
                else:
                    _expect_denied(pools.normal, "UPDATE cloudhelm.device_sessions SET refresh_token_digest = refresh_token_digest WHERE false")
                    _expect_denied(pools.normal, "DELETE FROM cloudhelm.session_access_tokens WHERE false")
            finally:
                pools.dispose()

        history = migration_history(settings)
        if (
            len(history) != 1
            or history[0]["from_revision"] != "0007_source_verifications"
            or history[0]["to_revision"] != BUSINESS_REVISION
            or history[0]["status"] != "succeeded"
        ):
            raise MigrationCheckFailure(f"0007 -> 0008 迁移历史不符合预期：{history}")
        return {
            "from_revision": "0007_source_verifications",
            "to_revision": BUSINESS_REVISION,
            "legacy_session_revoked": True,
            "schema": counts,
        }
    finally:
        engine.dispose()


def main() -> int:
    started_at = datetime.now(timezone.utc).isoformat()
    load_business_metadata()
    print(json.dumps({"status": "running", "method": "database-incremental-migration", "started_at": started_at}), flush=True)
    try:
        with database_fixture(port=55434, initialize=False) as fixture:
            report = _run_upgrade_scenario(fixture)
        with database_fixture(port=55435, initialize=False) as fixture_0002:
            step_0002 = _verify_0002_to_0003_upgrade(fixture_0002)
        with database_fixture(port=55436, initialize=False) as fixture_0003:
            step_0003 = _verify_0003_to_0004_upgrade(fixture_0003)
        with database_fixture(port=55437, initialize=False) as fixture_0007:
            step_0007 = _verify_0007_to_0008_upgrade(fixture_0007)
        print(json.dumps({
            "status": "passed",
            "method": "database-incremental-migration",
            "started_at": started_at,
            "finished_at": datetime.now(timezone.utc).isoformat(),
            "cleanup": "complete",
            **report,
            "upgrade_0002_to_0003": step_0002,
            "upgrade_0003_to_0004": step_0003,
            "upgrade_0007_to_0008": step_0007,
        }, ensure_ascii=False, sort_keys=True))
        return 0
    except Exception as failure:
        safe = str(failure) if type(failure).__module__.startswith(("database.", "tests.")) else f"{type(failure).__name__}: {failure}"
        print(json.dumps({
            "status": "failed",
            "method": "database-incremental-migration",
            "reason": safe,
            "diagnostic": getattr(failure, "public_diagnostic", None),
            "finished_at": datetime.now(timezone.utc).isoformat(),
        }, ensure_ascii=False))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
