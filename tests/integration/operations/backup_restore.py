"""用两台临时 PostgreSQL 和一份本地账本复核 P4 备份。不会连接当前实例。"""

from contextlib import closing, contextmanager
from datetime import UTC, datetime
from importlib import import_module
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import time

from dbos import DBOSClient, DBOSPortableJSONSerializer, WorkflowSerializationFormat
import psycopg
from pydantic import SecretStr

from database.connection import create_engine_from_settings
from database.maintenance import initialize_database
from database.settings import DatabaseSettings
from modules.workflow.version import APPLICATION_NAME, APPLICATION_VERSION, DBOS_SCHEMA

IMAGE = "postgres:16.13@sha256:5d143123fdf80462d1778cd4f24b9f7ca13c87174bca19141fb194c5a1ebca59"
DOCKER = ["docker", "--host", "unix:///var/run/docker.sock"]
RPO_SECONDS = 60
RTO_SECONDS = 120


@contextmanager
def _postgres(directory):
    directory.mkdir()
    # 父目录仅当前用户能访问。容器无网络、无端口映射，宿主机只挂载空的套接字目录。
    container = subprocess.check_output([
        *DOCKER, "run", "--rm", "--detach", "--network=none", "--pull=never",
        "--user", f"{os.getuid()}:{os.getgid()}", "--tmpfs", "/var/lib/postgresql/data:mode=0700,"
        f"uid={os.getuid()},gid={os.getgid()}", "--volume", f"{directory}:/var/run/postgresql",
        "--env", "POSTGRES_HOST_AUTH_METHOD=trust", IMAGE,
    ], encoding="utf-8").strip()
    try:
        os.environ.update(PGHOST=str(directory), PGPORT="5432", PGUSER="postgres")
        for _ in range(60):
            # 镜像初始化的临时进程只监听套接字。等最终进程就绪才开始演练。
            if subprocess.run([*DOCKER, "exec", container, "pg_isready", "-h", "127.0.0.1", "-U", "postgres"],
                              capture_output=True).returncode == 0:
                break
            time.sleep(0.5)
        else:
            raise RuntimeError("演练 PostgreSQL 启动失败。")
        with psycopg.connect(dbname="postgres", autocommit=True) as db:
            db.execute("CREATE ROLE cloudhelm_dbos_runtime NOLOGIN")
            db.execute("CREATE ROLE cloudhelm_migrator LOGIN CONNECTION LIMIT 4")
            db.execute("CREATE ROLE cloudhelm_api LOGIN CONNECTION LIMIT 6")
            db.execute("CREATE ROLE cloudhelm_worker LOGIN CONNECTION LIMIT 16")
            db.execute("GRANT cloudhelm_dbos_runtime TO cloudhelm_api, cloudhelm_worker")
        yield
    finally:
        subprocess.run([*DOCKER, "stop", "--timeout", "5", container], capture_output=True, check=True)


def _run(*args, refusal=None):
    result = subprocess.run([sys.executable, "-B", "-m", "scripts.ops.backup", *args],
                            capture_output=True, encoding="utf-8")
    if refusal:
        if result.returncode != 1 or refusal not in result.stderr:
            raise AssertionError("没有按预期拒绝操作。")
        return
    if result.returncode:
        raise RuntimeError(f"演练命令 {args[0]} 失败，{result.stderr.strip()}")
    return json.loads(result.stdout)


def _seed_hub():
    with psycopg.connect(dbname="postgres", autocommit=True) as admin:
        admin.execute("CREATE DATABASE hub OWNER cloudhelm_migrator")
    os.environ["PGUSER"] = "cloudhelm_migrator"
    settings = DatabaseSettings("migrator", SecretStr("postgresql+psycopg://cloudhelm_migrator@/hub"))
    initialize_database(settings)
    engine = create_engine_from_settings(settings, purpose="maintenance")
    client = DBOSClient(
        system_database_engine=engine, dbos_system_schema=DBOS_SCHEMA, application_name=APPLICATION_NAME,
        serializer=DBOSPortableJSONSerializer(), use_listen_notify=False, retry_connection_errors=False,
    )
    with engine.begin() as db:
        db.exec_driver_sql("INSERT INTO cloudhelm.users(user_id, display_name) VALUES ('drill', '演练')")
        client.enqueue_in_transaction(db, {
            "workflow_id": "drill", "workflow_name": "backup_drill", "queue_name": "drill",
            "application_name": APPLICATION_NAME, "app_version": APPLICATION_VERSION,
            "serialization_type": WorkflowSerializationFormat.PORTABLE,
        })
    client.destroy()
    engine.dispose()


def _backups(root):
    code = subprocess.check_output(["git", "rev-parse", "HEAD"], encoding="utf-8").strip()
    flags = ["--freeze-id", "drill-01", "--escrow-id", "drill-offline", "--code-ref", code]
    for name in ("git", "uploads", "records"):
        (root / name).mkdir()
    subprocess.run(["git", "init", "--quiet", "--bare", "--template=", root / "git" / "project.git"], check=True)
    _seed_hub()
    hub = _run("hub", root / "hub", "--database", "hub", "--git", root / "git", *flags)
    manifest = json.loads((root / "hub" / "manifest.json").read_text("utf-8"))
    if manifest["postgresql"]["hub"]["artifact_index"] != {} or (root / "hub" / "artifacts").exists():
        raise AssertionError("本次 Hub 没有构建记录，日常备份应只包含空制品索引。")
    os.environ["PGUSER"] = "postgres"
    with psycopg.connect(dbname="postgres", autocommit=True) as admin:
        admin.execute("CREATE DATABASE project")
    with psycopg.connect(dbname="project") as db:
        db.execute("CREATE TABLE orders (id integer PRIMARY KEY)")
        db.execute("INSERT INTO orders VALUES (1), (2)")
    (root / "uploads" / "one.txt").write_text("订单一", encoding="utf-8")
    project = _run("project", root / "project", "--project-id", "project", "--database", "project",
                   "--data", root / "uploads", *flags)
    with psycopg.connect(dbname="project") as db:
        project["failure"] = datetime.now(UTC)
        db.execute("DELETE FROM orders WHERE id = 1")
        if db.execute("SELECT id FROM orders").fetchall() != [(2,)]:
            raise AssertionError("项目误删场景准备失败。")
    ledger = import_module("services.remote-agent.ledger").Ledger(root / "original", "drill", initialize=True)
    ledger.db.execute("INSERT INTO environments VALUES ('environment', 'revision-2')")
    (root / "records" / "maintenance.txt").write_text("等待交还", encoding="utf-8")
    evidence = _run("ledger", root / "ledger", "--executor-id", "drill", "--ledger",
                    root / "original" / "ledger.sqlite3", "--records", root / "records", *flags)
    ledger.db.close()
    hub["failure"] = evidence["failure"] = datetime.now(UTC)
    for name in ("git", "uploads", "records", "original"):
        shutil.rmtree(root / name)
    return {"hub": hub, "project": project, "ledger": evidence}


def _check_restored(root, hub):
    with psycopg.connect(dbname="hub") as db:
        row = db.execute("""
            SELECT mode, (SELECT display_name FROM cloudhelm.users WHERE user_id = 'drill'),
                   (SELECT status FROM dbos.workflow_status WHERE workflow_uuid = 'drill'),
                   has_database_privilege('cloudhelm_api', 'hub', 'CONNECT'),
                   has_database_privilege('cloudhelm_worker', 'hub', 'CONNECT')
            FROM cloudhelm.runtime_baseline
        """).fetchone()
        if row != ("recovery_required", "演练", "ENQUEUED", False, False):
            raise AssertionError("Hub 数据或隔离状态不符。")
        audit = db.execute("""
            SELECT scope_json ->> 'manifest_sha256' FROM cloudhelm.audit_records
            WHERE action = 'maintenance.hub.verified' AND audit_session_id = %s
        """, (hub["recovery_id"],)).fetchone()
        if audit != (hub["manifest_sha256"],):
            raise AssertionError("本次还原缺少与备份匹配的核对记录。")
    if not (root / "isolated-hub" / "git" / "project.git" / "HEAD").is_file():
        raise AssertionError("Git 仓库未找回。")
    with psycopg.connect(dbname="project") as db:
        if db.execute("SELECT id FROM orders ORDER BY id").fetchall() != [(1,), (2,)]:
            raise AssertionError("项目业务记录不符。")
    if (root / "isolated-project" / "data" / "one.txt").read_text("utf-8") != "订单一":
        raise AssertionError("项目上传文件不符。")
    with closing(sqlite3.connect(root / "isolated-ledger" / "ledger.review.sqlite3")) as db:
        if db.execute("SELECT * FROM environments").fetchall() != [("environment", "revision-2")]:
            raise AssertionError("执行器环境记录不符。")
    if (root / "isolated-ledger" / "records" / "maintenance.txt").read_text("utf-8") != "等待交还":
        raise AssertionError("维护记录不符。")


def _recover(root, backups):
    report, restored = {}, {}
    for name, backup in backups.items():
        database = [] if name == "ledger" else ["--database", name]
        target = root / f"isolated-{name}"
        restored[name] = _run("restore", root / name, "--digest", backup["manifest_sha256"], "--to", target, *database)
        report[name] = {"backup_seconds": backup["backup_seconds"], "status": restored[name]["status"],
                        "restore_seconds": restored[name]["elapsed_seconds"]}
    _check_restored(root, restored["hub"])
    checked = datetime.now(UTC)
    for name, backup in backups.items():
        age = (backup["failure"] - datetime.fromisoformat(backup["captured_at"])).total_seconds()
        duration = (checked - backup["failure"]).total_seconds()
        report[name].update(age_seconds=round(age, 3), recovery_seconds=round(duration, 3),
                            within_target=0 <= age <= RPO_SECONDS and 0 <= duration <= RTO_SECONDS)
    if {item["kind"] for item in _run("list", root)["unchecked"]} != set(backups):
        raise AssertionError("本地备份列表不完整。")
    _run("verify", root / "hub", "--digest", backups["hub"]["manifest_sha256"])
    _run("restore", root / "ledger", "--digest", backups["ledger"]["manifest_sha256"],
         "--to", root / "isolated-ledger", refusal="拒绝覆盖")
    project = ["restore", root / "project", "--digest", backups["project"]["manifest_sha256"], "--database"]
    _run(*project, "project", "--to", root / "second", refusal="拒绝覆盖")
    (root / "project" / "data" / "one.txt").unlink()
    _run(*project, "missing", "--to", root / "missing", refusal="备份材料缺失")
    if (root / "missing").exists():
        raise AssertionError("材料不完整时创建了还原目标。")
    return report


def main():
    os.umask(0o077)
    for key in list(os.environ):
        if key.startswith("PG"):
            del os.environ[key]
    started = time.monotonic()
    with TemporaryDirectory(prefix="backup-drill-", dir="/tmp") as directory:
        root = Path(directory)
        with _postgres(root / "source"):
            backups = _backups(root)
        with _postgres(root / "target"):
            report = _recover(root, backups)
    print(json.dumps({"finished_at": datetime.now(UTC).isoformat(), "report": report,
                      "elapsed_seconds": round(time.monotonic() - started, 3)}, ensure_ascii=False))
    if not all(row["within_target"] for row in report.values()):
        raise SystemExit("演练超过预设的 RPO 或 RTO，请查看各项计时。")


if __name__ == "__main__":
    main()
