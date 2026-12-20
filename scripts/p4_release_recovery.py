"""在新实例补记最后一次完成，核对三份正式发布，再从还原文件部署。"""

from contextlib import ExitStack
from datetime import UTC, datetime
import json
import os
from select import select as wait_readable
import subprocess

from sqlalchemy import select

from database.connection import create_engine_from_settings
from modules.artifacts.content_store import ArtifactStore
from modules.delivery.deployment_application import DeliveryApplication
from modules.delivery.deployment_tables import releases
from modules.identity.bootstrap import IdentityMaintenance
from modules.identity.tables import audit_records
from modules.workflow.recovery_evidence import read_inventory
from packages.contracts.p1.delivery_records import ReleaseManifest
from scripts import p4_backup, p4_recovery
from scripts.p4_integrated import run
from scripts.p4_permits_fixture import new_session
from scripts.p4_release_backup import ReleaseDatabase
from scripts.p4_restore_compare_check import cli
from scripts.p4_restored_completion import completion_history
from scripts.p4_sessions_fixture import client_for, services
from scripts.p4_switch_check import WORKER


def repair(directory, evidence, task_id):
    initial = cli(p4_recovery, "inspect", *evidence, expected=1)
    blockers = initial["blockers"]
    print("补记前", initial["hub_incarnation"], "阻塞项", list(blockers), flush=True)
    assert set(blockers) == {"changed_tasks", "changed_operations"}
    diff, = blockers["changed_tasks"]
    assert (diff["task_id"], diff["backup_state"], diff["current_state"]) == (task_id, "active", "completed")
    original = ["--review-digest", initial["review_digest"], *evidence]
    assert cli(p4_recovery, "authorize", *original, expected=1)["reason"] == "recovery_unresolved"
    recovery = ["restore-completion", "--git", directory / "git", "--task-id", task_id, *original]
    restored = cli(p4_recovery, *recovery)
    assert restored["status"] == "recovery_required" and restored["report_id"] == diff["current_completion_report_id"]
    assert cli(p4_recovery, *recovery, expected=1)["reason"] == "recovery_review_changed"
    assert cli(p4_recovery, "authorize", *original, expected=1)["reason"] == "recovery_review_changed"
    checked = cli(p4_recovery, "inspect", *evidence)
    assert not checked["workflows"] and not checked["blockers"]
    print("原命令、原事件和已合入提交", restored["command_id"], restored["event_id"], restored["commit"], flush=True)
    return checked


def verify_completed(engine, records, directory, recovery_id):
    with engine.connect() as db:
        audit = db.execute(select(audit_records.c.scope_json).where(
            audit_records.c.audit_session_id == recovery_id,
            audit_records.c.action == "maintenance.hub.restore_completion")).scalar_one()
        assert records[audit["task_id"]].event_id == audit["event_id"]
    client = client_for(engine)
    env = {name: value for name, value in os.environ.items() if not name.startswith("CLOUDHELM_")}
    env.update(CLOUDHELM_STATE_ROOT=str(directory),
               CLOUDHELM_WORKER_DATABASE_URL="postgresql+psycopg://cloudhelm_worker@/restored")
    try:
        before = [completion_history(engine, client, item.report) for item in records.values()]
        with subprocess.Popen(WORKER, env=env, stdout=subprocess.PIPE, encoding="utf-8") as worker:
            try:
                assert wait_readable([worker.stdout], [], [], 60)[0]
                state = json.loads(worker.stdout.readline())
                assert state["status"] == "ready", state.get("reason")
                progress = cli(p4_recovery, "status", "--recovery-id", recovery_id)
                assert progress["status"] == "authorized" and progress["workflows"] == []
                worker.terminate()
                assert worker.wait(timeout=30) == 0
            finally:
                if worker.poll() is None:
                    worker.kill()
        after = [completion_history(engine, client, item.report) for item in records.values()]
        assert before == after
        print("还原库 Worker", worker.pid, "退出，三份完成报告、任务事件及工作流均未变化", flush=True)
    finally:
        client.destroy()


def recover(root, connection, backup, record, manifests, failure, *, offline_host=None, node=False):
    directory = root / "recovered"
    result = cli(p4_backup, "restore", root / "backup", "--digest", backup["manifest_sha256"],
                 "--database", "restored", "--to", directory)
    os.environ["CLOUDHELM_MIGRATOR_DATABASE_URL"] = "postgresql+psycopg://cloudhelm_migrator@/restored"
    source = ["--task-inventory", root / "stopped.json", record["inventory_sha256"]]
    db = ReleaseDatabase(root, "restored")
    if manifests is None:
        # 传输中断后重新启动演练，原进程中的三份 Release 已不存在。
        engine = create_engine_from_settings(db.settings("migrator"), purpose="maintenance")
        with engine.connect() as database:
            rows = database.scalars(select(releases.c.value_json).order_by(releases.c.created_at))
            manifests = [ReleaseManifest.model_validate(row) for row in rows]
        engine.dispose()
        assert len(manifests) == 3
    checked = repair(directory, source, manifests[-1].task_id)
    recovery_id = result["recovery_id"]
    assert recovery_id == checked["hub_incarnation"]
    origin = "重新解密" if offline_host else "故障"
    print(origin + "到隔离验数（秒）", (datetime.now(UTC) - failure).total_seconds(), flush=True)
    if offline_host:
        from scripts.p4_release_host import rebind
        host = rebind(offline_host, recovery_id)
    else:
        connection.send(recovery_id)
        host = connection.recv()
    registration = root / "host.json"
    registration.write_text(host.model_dump_json(), encoding="utf-8")
    granted = cli(p4_recovery, "authorize", *source, "--review-digest", checked["review_digest"],
                  "--registration-file", registration)
    assert granted["status"] == "ready"
    with ExitStack() as stack:
        engine = create_engine_from_settings(db.settings("migrator"), purpose="maintenance")
        stack.callback(engine.dispose)
        records = read_inventory(*source[1:]).completions
        verify_completed(engine, records, directory, recovery_id)
        actor = new_session(IdentityMaintenance(engine), root / "after-session")
        hub = stack.enter_context(services(db, actor.session_id))
        project = manifests[0].project_id
        delivery = DeliveryApplication(hub.api.normal, hub.api.control, enqueue_deployment=None)
        restored = [delivery.query(actor, project, "release", item.release_id).value for item in manifests]
        assert restored == manifests
        for item in restored:
            assert hub.tasks.report(actor, item.task_id) == records[item.task_id].report
            assert item.source_commit == records[item.task_id].report.basis.integrated_source_ref.revision
        print(f"新会话已读回全部发布和完成报告，距{origin}（秒）", (datetime.now(UTC) - failure).total_seconds(), flush=True)
        with ArtifactStore(directory / "artifacts") as store:
            if node:
                from scripts.p4_node_hub import run_node
                run_node(root, hub, engine, restored, store)
            elif not offline_host:
                run(pools=hub.api, worker=hub.worker, actor=actor, manifests=restored, store=store, client=hub.client,
                    project_id=project, task_id=restored[-1].task_id, maintenance_engine=engine, directory=root)
                print("故障到三版升级和撤权演练结束（秒）", (datetime.now(UTC) - failure).total_seconds(), flush=True)
            if (root / "desktop").is_dir():
                from scripts.p4_desktop import desktop
                desktop(root, hub, engine, restored, store)
