"""P4 离线 PostgreSQL 快照、文件核对和只允许维护账号连接的还原。"""

from contextlib import closing
from dataclasses import asdict
from datetime import UTC
from importlib.metadata import version
from pathlib import Path
import subprocess

import psycopg
from psycopg import sql
from sqlalchemy import create_engine, select
from sqlalchemy.pool import NullPool

from database.readiness import assert_schema_ready, require_maintenance_role
from modules.artifacts.content_store import ArtifactStore
from modules.artifacts.errors import ArtifactContentError
from modules.projects.source_tables import project_git_sources
from modules.sync.tables import event_log
from modules.workflow.recovery import confirm_restored_hub, isolate_restored_hub
from modules.workspaces.git_objects import GitObjectStore
from packages.contracts.releases.build_records import BuildContentRegistration, build_artifact_record
from packages.contracts.workspaces.git import RegisteredGitSource


class BackupError(RuntimeError):
    """只对外报告操作类别，驱动异常和命令输出可能带有连接信息。"""


def _hub_evidence(connection, files: Path, baseline) -> dict:
    with closing(GitObjectStore(files / "git")) as git:
        for source in connection.scalars(select(project_git_sources.c.source_json)):
            git.register_source(RegisteredGitSource.model_validate(source))

    evidence = {
        **asdict(baseline), "pydantic_ai_version": version("pydantic-ai-slim"),
        "dbos_migration": connection.exec_driver_sql("SELECT version FROM dbos.dbos_migrations").scalar_one(),
    }
    builds = select(event_log.c.event_id, event_log.c.project_id, event_log.c.payload).where(
        event_log.c.event_type == "build.content_verified"
    )
    if not (files / "artifacts").is_dir():
        evidence["artifact_index"] = {
            event_id: {
                "project_id": project_id,
                **BuildContentRegistration.model_validate(payload).model_dump(mode="json"),
            }
            for event_id, project_id, payload in connection.execute(builds)
        }
        return evidence

    # 迁移期间的整包沿用旧清单，逐份核对随包保存的归档。
    checked = {}
    with ArtifactStore(files / "artifacts") as store:
        for _, _, payload in connection.execute(builds):
            for item in BuildContentRegistration.model_validate(payload).artifacts:
                if item.storage_id not in checked:
                    try:
                        checked[item.storage_id] = store.query(item.storage_id)
                    except ArtifactContentError:
                        raise BackupError(f"制品不可用，需补齐并核对 {item.storage_id}") from None
                if build_artifact_record(item.role, checked[item.storage_id]) != item:
                    raise BackupError(f"制品与构建登记不符，需核对 {item.storage_id}")
    return {**evidence, "verified_artifacts": len(checked)}


def dump_database(database: str, hub: bool, destination: Path) -> dict:
    engine = create_engine(f"postgresql+psycopg:///{database}", poolclass=NullPool)
    with engine.begin() as connection:
        connection.exec_driver_sql("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        snapshot, captured_at = connection.exec_driver_sql(
            "SELECT pg_export_snapshot(), transaction_timestamp()"
        ).one()
        metadata = {
            "database": database, "snapshot": snapshot, "captured_at": captured_at.astimezone(UTC).isoformat(),
            "postgresql_version_num": int(connection.exec_driver_sql("SHOW server_version_num").scalar_one()),
        }
        if hub:
            require_maintenance_role(connection)
            metadata["hub"] = _hub_evidence(connection, destination, assert_schema_ready(connection))
        elif connection.exec_driver_sql("SELECT to_regnamespace('cloudhelm')").scalar_one() is not None:
            raise BackupError("项目备份不能包含 Hub，请改用 hub 命令。")
        subprocess.run([
            "pg_dump", "--no-password", "--format=custom", "--snapshot", snapshot,
            "--file", destination / "database.dump", "--dbname", database,
        ], check=True, capture_output=True)
    return metadata


def restore_database(database: str, manifest: dict, backup: Path, files: Path, digest: str) -> str | None:
    hub = manifest["kind"] == "hub"
    pg = manifest["postgresql"]
    target = sql.Identifier(database)
    with psycopg.connect(dbname="postgres", autocommit=True) as admin:
        if (admin.info.server_version // 10000 != pg["postgresql_version_num"] // 10000
                or admin.info.server_version < pg["postgresql_version_num"]):
            raise BackupError("隔离库需要与原库同一 PostgreSQL 主版本，补丁版本不能更低。")
        # 不存在可供运行账号接入的窗口。建库失败时不会对同名旧库执行 REVOKE 或还原。
        owner = sql.SQL("OWNER cloudhelm_migrator") if hub else sql.SQL("")
        admin.execute(sql.SQL("CREATE DATABASE {} TEMPLATE template0 ALLOW_CONNECTIONS false {}")
                      .format(target, owner))
        admin.execute(sql.SQL("REVOKE ALL ON DATABASE {} FROM PUBLIC").format(target))
        admin.execute(sql.SQL("ALTER DATABASE {} ALLOW_CONNECTIONS true").format(target))
    subprocess.run([
        "pg_restore", "--no-password", "--single-transaction", "--no-owner", "--dbname", database,
        *(["--role=cloudhelm_migrator"] if hub else ["--no-privileges"]), backup / "database.dump",
    ], check=True, capture_output=True)
    if hub:
        engine = create_engine(f"postgresql+psycopg:///{database}", poolclass=NullPool)
        with engine.begin() as connection:
            connection.exec_driver_sql("SET LOCAL ROLE cloudhelm_migrator")
            recovery_id = isolate_restored_hub(connection, installation_id=pg["hub"]["installation_id"])
        # 先单独提交隔离状态。版本或材料不符时，不会因回滚而重新变为 ready。
        with engine.begin() as connection:
            connection.exec_driver_sql("SET LOCAL ROLE cloudhelm_migrator")
            baseline = confirm_restored_hub(connection, recovery_id=recovery_id, manifest_sha256=digest)
            if _hub_evidence(connection, files, baseline) != pg["hub"]:
                raise BackupError("Hub 版本、安装信息或制品与清单不符，请保留隔离状态。")
        return recovery_id
    return None
