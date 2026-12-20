"""用两个私有 PostgreSQL 实例演练备份、授权、恢复 API 和 Worker。"""

from contextlib import ExitStack, closing, contextmanager
from datetime import UTC, datetime
import json
import os
from pathlib import Path
from select import select as wait_readable
import shutil
import subprocess
from tempfile import TemporaryDirectory, mkdtemp
import time
from types import SimpleNamespace

import psycopg
from pydantic import SecretStr
from sqlalchemy import select

from database.connection import create_engine_from_settings
from database.maintenance import initialize_database
from database.settings import DatabaseSettings, load_database_settings
from modules.identity.bootstrap import IdentityMaintenance
from modules.sync.application import SyncApplication
from modules.sync.tables import event_log
from modules.workflow.recovery_evidence import read_inventory
from modules.workspaces.git_objects import GitObjectStore
from modules.workspaces.source_import import ReferenceImportReceipt
from packages.contracts.p1.identity_requests import CreateUserRequest
from scripts import p4_backup, p4_recovery
from scripts.p4_backup_drill import _postgres
from scripts.p4_permits_fixture import new_session
from scripts.p4_release_backup import upload
from scripts.p4_restore_compare_check import cli
from scripts.p4_restore_remote import RestoreRemote
from scripts.p4_restore_runner import RestoreRunner
from scripts.p4_restored_api import check_restored_api
from scripts.p4_sessions_fixture import PROJECT, client_for, services
from scripts.p4_switch_check import WORKER, start_task


def backup_task(root, runner, remote):
    with psycopg.connect(dbname="postgres", autocommit=True) as admin:
        admin.execute("CREATE DATABASE hub OWNER cloudhelm_migrator")

    def settings(role):
        return DatabaseSettings(role, SecretStr(f"postgresql+psycopg://cloudhelm_{role}@/hub"))

    initialize_database(settings("migrator"))
    engine = create_engine_from_settings(settings("migrator"), purpose="maintenance")
    maintenance = IdentityMaintenance(engine)
    maintenance.create_user(CreateUserRequest(user_id="owner", display_name="便签负责人"))
    actor = new_session(maintenance, root / "owner-session")
    runner.register(engine)
    (root / "git").mkdir()
    with services(SimpleNamespace(runtime_dir=root, settings=settings), actor.session_id) as hub:
        started = start_task(hub)
        snapshot = SyncApplication(hub.api.control, "before-restore").snapshot(hub.actor, PROJECT)
    remote.register(engine)
    engine.dispose()
    code = subprocess.check_output(["git", "rev-parse", "HEAD"], encoding="utf-8").strip()
    os.environ["PGUSER"] = "cloudhelm_migrator"
    backup = cli(p4_backup, "hub", root / "backup", "--database", "hub", "--git", root / "git",
                 "--freeze-id", "resume", "--code-ref", code,
                 "--escrow-id", "drill")
    os.environ["CLOUDHELM_MIGRATOR_DATABASE_URL"] = "postgresql+psycopg://cloudhelm_migrator@/hub"
    record = cli(p4_recovery, "export-inventory", "--to", root / "stopped.json", "--freeze-id", "final-stop",
                 "--manifest-sha256", backup["manifest_sha256"])
    assert record["tasks"] == 1 and record["completion_reports"] == 0
    print("已备份便签项目", started.task_id, started.workflow_id, code, backup["manifest_sha256"], flush=True)
    return started, backup, record["inventory_sha256"], snapshot


def restore_task(root, started, backup, worker, digest, runner, remote):
    result = cli(p4_backup, "restore", root / "backup", "--digest", backup["manifest_sha256"],
                 "--database", "restored", "--to", root / "restored")
    assert result["status"] == "recovery_required"
    os.environ["CLOUDHELM_MIGRATOR_DATABASE_URL"] = "postgresql+psycopg://cloudhelm_migrator@/restored"
    status = ["status", "--recovery-id", result["recovery_id"]]
    assert cli(p4_recovery, *status)["status"] == "recovery_required"
    assert cli(p4_recovery, "status", "--recovery-id", "another", expected=1)["reason"] == "recovery_identity_mismatch"
    for role in ("cloudhelm_worker", "cloudhelm_api"):
        try:
            with psycopg.connect(dbname="restored", user=role):
                raise AssertionError(f"授权前 {role} 已可连接")
        except psycopg.OperationalError as exc:
            assert "permission denied for database" in str(exc)
    rejected = subprocess.run(WORKER, env=worker, capture_output=True, encoding="utf-8", timeout=60)
    assert rejected.returncode == 1 and json.loads(rejected.stdout)["reason"] == "database_unavailable"
    with psycopg.connect(dbname="restored", user="cloudhelm_migrator") as connection:
        receipt, = connection.execute(
            "SELECT payload->'receipt' FROM cloudhelm.event_log WHERE event_type='project.source_registered'"
        ).fetchone()
    registration = ReferenceImportReceipt.model_validate(receipt)
    with closing(GitObjectStore(root / "restored" / "git")) as store:
        source = store.register_source(registration.source)
        tree = store.inspect_commit(source, registration.import_commit)
        assert tree.tree_id == registration.tree_id and tree.manifest_digest == registration.manifest_digest
        assert tree.files == registration.files
    print("已读回项目提交和文件", tree.commit, len(tree.files), flush=True)
    first = cli(p4_recovery, "inspect", expected=1)
    assert first["blockers"] == {"task_inventory_missing": True, "target_inventory_scope": [remote.installation_id]}
    invalid = cli(p4_recovery, "inspect", "--task-inventory", root / "stopped.json", "0" * 64, expected=1)
    assert invalid["reason"] == "recovery_inventory_digest_mismatch"
    current = ["--task-inventory", root / "stopped.json", digest]
    current.extend(["--target-inventory", remote.inventory(first, current)])
    report = cli(p4_recovery, "inspect", *current)
    assert not report["blockers"] and report["hub_incarnation"] == result["recovery_id"]
    workflow, = report["workflows"]
    assert workflow["state"] == "ENQUEUED" and workflow["workflow_id"] == started.workflow_id
    authorize = ["authorize", *current, "--review-digest", report["review_digest"]]
    assert cli(p4_recovery, *authorize, expected=1)["reason"] == "recovery_workflow_scope_mismatch"
    authorize.extend(["--allow-workflow", started.workflow_id])
    assert cli(p4_recovery, *authorize, expected=1)["reason"] == "recovery_remote_scope_mismatch"
    authorize.extend(["--verified-target", remote.installation_id])
    registration = runner.rebind(report, authorize)
    granted = cli(p4_recovery, *authorize, "--registration-file", registration)
    assert granted["status"] == "ready" and granted["recovery_id"] == result["recovery_id"]
    queued = cli(p4_recovery, *status)
    assert queued["status"] == "authorized" and queued["review_digest"] == report["review_digest"]
    assert queued["runner_pools"] == ["shared"] and queued["remote_installations"] == [remote.installation_id]
    assert queued["workflows"] == [{"workflow_id": started.workflow_id, "state": "ENQUEUED",
                                    "business_kind": "task", "business_id": started.task_id}]
    print("已核对隔离、拒绝遗漏工作流并授权", result["recovery_id"], flush=True)
    return report


def run_restored_worker(env, client, workflow_id, report):
    with subprocess.Popen(WORKER, env=env, stdout=subprocess.PIPE, encoding="utf-8") as worker:
        try:
            assert wait_readable([worker.stdout], [], [], 60)[0], "Worker 启动超时"
            status = json.loads(worker.stdout.readline())
            assert status["status"] == "ready" and status["installation_id"] == report["installation_id"], status
            deadline = time.monotonic() + 60
            while time.monotonic() < deadline:
                item, = client.list_workflows(workflow_ids=[workflow_id], load_input=False, load_output=False)
                if item.status == "SUCCESS":
                    break
                assert item.status in ("PENDING", "ENQUEUED"), item.status
                time.sleep(0.2)
            else:
                raise AssertionError("初始工作流未执行完")
            progress = cli(p4_recovery, "status", "--recovery-id", report["hub_incarnation"])
            current, = progress["workflows"]
            assert current["workflow_id"] == workflow_id and current["state"] == "SUCCESS"
            worker.terminate()
            assert worker.wait(timeout=30) == 0
            return status["pid"]
        finally:
            if worker.poll() is None:
                worker.kill()


def resume(root, runner, remote, failure, started, backup, digest, snapshot):
    env = {key: value for key, value in os.environ.items() if not key.startswith("CLOUDHELM_")}
    env["CLOUDHELM_STATE_ROOT"] = str(root / "restored")
    api = env | {"CLOUDHELM_API_DATABASE_URL": "postgresql+psycopg://cloudhelm_api@/restored"}
    worker = env | {"CLOUDHELM_WORKER_DATABASE_URL": "postgresql+psycopg://cloudhelm_worker@/restored"}
    report = restore_task(root, started, backup, worker, digest, runner, remote)
    with ExitStack() as cleanup:
        engine = create_engine_from_settings(load_database_settings("migrator"), purpose="maintenance")
        cleanup.callback(engine.dispose)
        runner.check(engine)
        remote.check(engine)
        client = client_for(engine)
        cleanup.callback(client.destroy)
        before = check_restored_api(api, started.task_id, started.state, engine, root / "owner-session", snapshot)
        item, = before.work_items
        assert before.version == started.version and item.state == "pending"
        print("故障至新会话查询 API（秒）", round(time.monotonic() - failure, 3), flush=True)
        for _ in range(2):
            pid = run_restored_worker(worker, client, started.workflow_id, report)
            step, = client.list_workflow_steps(started.workflow_id, load_output=False)
            assert step["function_name"] == "collaboration.task_initial.apply.v1"
            with engine.connect() as db:
                event = db.execute(select(event_log.c.aggregate_id, event_log.c.aggregate_version).where(
                    event_log.c.event_type == "task.initial_work_item_ready")).one()
                assert event == (started.task_id, started.version + 1)
            print("Worker", pid, "退出，核对到一次初始步骤和一条就绪事件", flush=True)
        after = check_restored_api(api, started.task_id, started.state, engine, root / "owner-session", snapshot)
        ready, = after.work_items
        assert after.version == before.version + 1 and ready.state == "ready"
        assert ready.work_item_id == item.work_item_id
        print("旧会话被拒，新会话查询成功", item.work_item_id, before.version, after.version)


@contextmanager
def transfer_directory(manifest_digest, inventory_digest):
    """取回失败时，保留解密身份、密文断点和两份摘要，仍清理原库和明文。"""
    directory = Path(mkdtemp(prefix="p4-resume-transfer-", dir=Path.home()))
    try:
        digests = {"manifest_sha256": manifest_digest, "inventory_sha256": inventory_digest}
        (directory / "digests.json").write_text(json.dumps(digests), encoding="utf-8")
        yield directory
    except BaseException:
        print(f"异机取回未完成，已保留本地私有目录 {directory}。远端路径见上方的“本轮 SFTP 目录”。", flush=True)
        raise
    shutil.rmtree(directory)


def main():
    if not __debug__:
        raise RuntimeError("请启用 Python 断言")
    os.umask(0o077)
    for key in list(os.environ):
        if key.startswith(("PG", "CLOUDHELM_", "DBOS_")):
            del os.environ[key]
    with (TemporaryDirectory(prefix="p4-resume-", dir="/tmp") as directory,
          TemporaryDirectory(prefix="p4-runner-", dir=Path.home()) as runner_dir):
        root = Path(directory)
        runner, remote = RestoreRunner(Path(runner_dir)), RestoreRemote(root)
        with ExitStack() as offsite:
            with _postgres(root / "source"):
                saved = backup_task(root, runner, remote)
                _, backup, inventory_digest, _ = saved
                retrieve = None
                if os.environ.get("P4_SFTP_TARGET"):
                    private = offsite.enter_context(transfer_directory(backup["manifest_sha256"], inventory_digest))
                    retrieve = upload(root, offsite, backup, transfer_dir=private)
                failure = time.monotonic()
                age = datetime.now(UTC) - datetime.fromisoformat(backup["captured_at"])
                print("Hub 恢复点距故障（秒）", age.total_seconds(), flush=True)
            print("原库已销毁，使用另存的停写记录", flush=True)
            if retrieve:
                retrieve()
                stopped = read_inventory(root / "stopped.json", inventory_digest)
                assert stopped.manifest_sha256 == backup["manifest_sha256"]
                assert stopped.inventory.installation_id == backup["object_id"]
                print("故障至取回并核对日常备份（秒）", round(time.monotonic() - failure, 3), flush=True)
        with _postgres(root / "target"):
            resume(root, runner, remote, failure, *saved)
            print("故障至两次 Worker 运行和 API 复核（秒）", round(time.monotonic() - failure, 3))
    print("临时实例和目录已清理", datetime.now(UTC).isoformat())


if __name__ == "__main__":
    main()
