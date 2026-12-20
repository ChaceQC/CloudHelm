"""还原审批前的 Hub 备份。旧库保持隔离，在仍可用的原库重新交还并部署。"""

import os
import subprocess
from contextlib import nullcontext
from importlib import import_module
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

import psycopg
from pydantic import SecretStr

from database.maintenance import initialize_database
from database.settings import DatabaseSettings
from modules.workflow.recovery_compare import TargetRequest
from scripts import p4_backup, p4_live_emergency_hub, p4_recovery, p4_restore_compare
from scripts.p4_backup_drill import _postgres
from scripts.p4_emergency_fixture import _release
from scripts.p4_emergency_restart import exercise
from scripts.p4_live_emergency import approve
from scripts.p4_permits_fixture import CONFIG
from scripts.p4_restore_compare_check import cli


def pause(instance):
    instance.disconnect()
    instance.delivery.engine.dispose()
    instance.config.app.state.remote.engine.dispose()


def check_restored(root, agent, result, backup, stopped):
    restored = cli(p4_backup, "restore", root / "backup", "--digest", backup["manifest_sha256"],
                   "--database", "restored", "--to", root / "restored")
    assert restored["status"] == "recovery_required"
    os.environ["CLOUDHELM_MIGRATOR_DATABASE_URL"] = "postgresql+psycopg://cloudhelm_migrator@/restored"
    evidence = ["--task-inventory", root / "stopped.json", stopped["inventory_sha256"]]
    first = cli(p4_recovery, "inspect", *evidence, expected=1)
    target = agent.registration
    request = TargetRequest.model_validate(first["target_requests"][target.installation_id])
    assert request.hub_incarnation == restored["recovery_id"]
    config = dict(state_directory=agent.ledger.directory, registration=target.model_dump(mode="json"),
                  docker_socket=root / "unused.sock", secret_files={}, resources=dict(
                      mount_root=root, cgroup_path=root, cgroup_parent="drill", daemon_pid_file=root / "unused.pid"))
    # 与首装和恢复动作一样，只模拟业务容器现场。盘点程序从原 SQLite 账本读取维护锁和操作。
    backend = import_module("services.remote-agent.backend").Backend
    with patch.object(backend, "observe_binding", side_effect=agent.backend.observe_binding):
        inventory = p4_restore_compare.inventory(request, config)
    assert inventory.maintenance
    path = root / "target.json"
    path.write_text(inventory.model_dump_json(), encoding="utf-8")
    evidence.extend(["--target-inventory", path])
    review = cli(p4_recovery, "inspect", *evidence, expected=1)
    assert review["blockers"] == {
        "changed_operations": ["commands", "events", "targets"],
        "target_unresolved": {target.installation_id: {
            "maintenance": True, "operations": [], "unexpected_bindings": []}},
    }, review["blockers"]
    denied = cli(p4_recovery, "authorize", *evidence, "--review-digest", review["review_digest"],
                 "--verified-target", target.installation_id, expected=1)
    assert denied["reason"] == "recovery_unresolved"
    maintenance_id = result["report"]["gate"]["maintenance_id"]
    with psycopg.connect(dbname="restored", user="cloudhelm_migrator") as db:
        events = db.execute("""SELECT event_type, payload->'report' FROM cloudhelm.event_log
            WHERE aggregate_id = %s ORDER BY aggregate_version""", (maintenance_id,)).fetchall()
        assert events == [("maintenance.reported", result["report"])]
        status = db.execute("""SELECT mode,
            has_database_privilege('cloudhelm_api',current_database(),'CONNECT'),
            has_database_privilege('cloudhelm_worker',current_database(),'CONNECT'),
            (SELECT revoked FROM cloudhelm.delivery_remote_credentials WHERE credential_id='p4-credential'),
            (SELECT revoked_at IS NOT NULL FROM cloudhelm.device_sessions WHERE user_id='owner')
            FROM cloudhelm.runtime_baseline""").fetchone()
        assert status == ("recovery_required", False, False, True, True)
    print("还原", restored["recovery_id"], "保留原报告，撤销旧会话及通道凭据，拒绝授权", denied["reason"])
    print("差异", review["blockers"])


def approve_and_restore(instance, agent, call, result):
    root = agent.ledger.directory.parent
    (root / "git").mkdir()
    code = subprocess.check_output(["git", "rev-parse", "HEAD"], encoding="utf-8").strip()
    pause(instance)
    with patch.dict(os.environ, PGUSER="cloudhelm_migrator"):
        backup = cli(p4_backup, "hub", root / "backup", "--database", "hub", "--git", root / "git",
                     "--freeze-id", "reported", "--escrow-id", "drill", "--code-ref", code)
    print("审批前备份", code, backup["manifest_sha256"], backup["captured_at"])
    instance.listen()
    digest = approve(instance, agent, call, result)
    maintenance_id = result["report"]["gate"]["maintenance_id"]
    decision = instance.maintenance(maintenance_id).decision
    print("备份后原库审批", decision.hub_confirmation_ref.object_id)
    pause(instance)
    with patch.dict(os.environ, CLOUDHELM_MIGRATOR_DATABASE_URL="postgresql+psycopg://cloudhelm_migrator@/hub"):
        stopped = cli(p4_recovery, "export-inventory", "--to", root / "stopped.json",
                      "--freeze-id", "approved", "--manifest-sha256", backup["manifest_sha256"])
        with _postgres(root / "isolated"):
            check_restored(root, agent, result, backup, stopped)
    # 还原库未获准启动，销毁它后只在原库继续，停写记录从此不再有效。
    print("还原库已销毁，回到原库，重新核对同一维护记录")
    instance.listen()
    assert not call(command="status", maintenance_id=maintenance_id, renew=True)["unlocked"]
    return digest


def main():
    if not __debug__:
        raise RuntimeError("请启用 Python 断言")
    os.umask(0o077)
    for key in list(os.environ):
        if key.startswith(("PG", "CLOUDHELM_", "DBOS_")):
            del os.environ[key]
    with TemporaryDirectory(prefix="p4-handback-", dir="/tmp") as work:
        root = Path(work)
        os.environ["CLOUDHELM_STATE_ROOT"] = work
        with _postgres(root / "source"):
            with psycopg.connect(dbname="postgres", autocommit=True) as db:
                db.execute("CREATE DATABASE hub OWNER cloudhelm_migrator")

            def settings(role):
                return DatabaseSettings(role, SecretStr(f"postgresql+psycopg://cloudhelm_{role}@/hub"))

            initialize_database(settings("migrator"))
            # 复用通道和双方交还流程，数据库改用独立套接字，不映射 PostgreSQL 端口。
            source = SimpleNamespace(settings=settings, project_name=root.name, runtime_dir=root)
            versions = [_release(1, CONFIG).artifacts]
            with (patch.object(p4_live_emergency_hub, "database_fixture", return_value=nullcontext(source)),
                  p4_live_emergency_hub.hub(root, None, versions, channel_port=55658) as instance):
                exercise(root, instance, approve_maintenance=approve_and_restore)


if __name__ == "__main__":
    main()
