"""还原审批前的 Hub 备份。先在隔离库重新交还，核对后授权启动并再次部署。"""

import json
import os
import subprocess
from contextlib import nullcontext
from hashlib import sha256
from importlib import import_module
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

import psycopg
from pydantic import SecretStr

from database.connection import create_engine_from_settings
from database.maintenance import initialize_database
from database.settings import DatabaseSettings
from modules.workflow.recovery_compare import TargetRequest
from scripts import p4_backup, p4_emergency_local_check as admin, p4_live_emergency_hub, p4_recovery, p4_restore_compare
from scripts.p4_backup_drill import _postgres
from scripts.p4_emergency_fixture import _release
from scripts.p4_emergency_restart import exercise
from scripts.p4_handback_channel import RecoveryChannel
from scripts.p4_live_emergency import approve
from scripts.p4_permits_fixture import CONFIG
from scripts.p4_restore_compare_check import cli


def pause(instance):
    instance.disconnect()
    instance.delivery.engine.dispose()
    instance.worker.dispose()
    instance.migrator.dispose()


def check_restored(root, agent, result, decision, backup, stopped):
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
    maintenance_id = result["report"]["gate"]["maintenance_id"]
    assert inventory.maintenance and inventory.pending_maintenance == {maintenance_id: result["recovery_result_digest"]}
    path = root / "target.json"
    path.write_text(inventory.model_dump_json(), encoding="utf-8")
    evidence.extend(["--target-inventory", path])
    review = cli(p4_recovery, "inspect", *evidence, expected=1)
    assert review["blockers"] == {
        "changed_operations": ["commands", "events", "targets"],
        "target_unresolved": {target.installation_id: {
            "maintenance": True, "operations": [], "unexpected_bindings": []}},
    }, review["blockers"]
    authorize = ["authorize", *evidence, "--verified-target", target.installation_id, "--review-digest"]
    denied = cli(p4_recovery, *authorize, review["review_digest"], expected=1)
    assert denied["reason"] == "recovery_unresolved"
    restore = ["restore-handback-approval", "--maintenance-id", maintenance_id, "--review-digest"]
    # 给错误副本重新计算文件摘要和核对摘要，确保拒绝原因是审批与报告不匹配。
    wrong = json.loads((root / "stopped.json").read_text(encoding="utf-8"))
    wrong["handback_approvals"][maintenance_id]["event_id"] = "other-report-decision"
    data = json.dumps(wrong, ensure_ascii=False).encode("utf-8")
    wrong_file = root / "wrong.json"
    wrong_file.write_bytes(data)
    invalid = ["--task-inventory", wrong_file, sha256(data).hexdigest(), "--target-inventory", path]
    mismatch = cli(p4_recovery, "inspect", *invalid, expected=1)
    rejected = cli(p4_recovery, *restore, mismatch["review_digest"], *invalid, expected=1)
    assert rejected["reason"] == "recovery_handback_basis_mismatch", rejected

    approval = cli(p4_recovery, *restore, review["review_digest"], *evidence)
    assert approval["status"] == "recovery_required" and approval["recovery_id"] == restored["recovery_id"]
    assert approval["command_id"] == decision.hub_confirmation_ref.object_id
    stale = cli(p4_recovery, *restore, review["review_digest"], *evidence, expected=1)
    assert stale["reason"] == "recovery_review_changed"
    again = cli(p4_recovery, "inspect", *evidence, expected=1)
    assert again["blockers"] == {"target_unresolved": review["blockers"]["target_unresolved"],
                                 "target_inventory_mismatch": [target.installation_id]}, again["blockers"]
    assert cli(p4_recovery, *authorize, again["review_digest"], expected=1)["reason"] == "recovery_unresolved"
    # 目标机自报空闲且版本和 Hub 一致，仍然不能代替双方确认过的解锁记录。
    idle = inventory.model_copy(update={"generation": decision.expected_generation,
                                        "maintenance": False, "pending_maintenance": {}})
    unconfirmed = root / "unconfirmed.json"
    unconfirmed.write_text(idle.model_dump_json(), encoding="utf-8")
    missing = cli(p4_recovery, "inspect", *evidence[:-1], unconfirmed, expected=1)
    assert missing["blockers"] == {"handback_unconfirmed": [target.installation_id]}
    check_isolation(result["report"], decision, approval)
    print("还原", restored["recovery_id"], "拒绝错误依据和旧摘要", rejected["reason"], stale["reason"])
    print("补记原交还审批", approval["command_id"], "保留维护锁，仍拒绝授权", again["blockers"])
    return approval, request, config, evidence


def check_isolation(report, decision, approval):
    with psycopg.connect(dbname="restored", user="cloudhelm_migrator") as db:
        events = db.execute("""SELECT event_type, payload FROM cloudhelm.event_log
            WHERE aggregate_id = %s ORDER BY aggregate_version""", (decision.maintenance_id,)).fetchall()
        assert [kind for kind, _ in events] == ["maintenance.reported", "maintenance.approved"]
        assert events[0][1]["report"] == report and events[1][1] == decision.model_dump(mode="json")
        audit = db.execute("""SELECT scope_json FROM cloudhelm.audit_records WHERE audit_session_id = %s
            AND action = 'maintenance.hub.restore_handback_approval'""", (approval["recovery_id"],)).fetchall()
        assert audit == [({k: v for k, v in approval.items() if k not in ("status", "recovery_id")},)]
        status = db.execute("""SELECT mode,
            has_database_privilege('cloudhelm_api',current_database(),'CONNECT'),
            has_database_privilege('cloudhelm_worker',current_database(),'CONNECT'),
            (SELECT revoked FROM cloudhelm.delivery_remote_credentials WHERE credential_id='p4-credential'),
            (SELECT revoked_at IS NOT NULL FROM cloudhelm.device_sessions WHERE user_id='owner')
            FROM cloudhelm.runtime_baseline""").fetchone()
        assert status == ("recovery_required", False, False, True, True)


def confirm(agent, call, result, original_digest, engine, approval):
    channel = RecoveryChannel(engine, approval, agent.registration)
    agent.backend.channel = channel
    maintenance_id = approval["maintenance_id"]
    with patch.object(admin.actions, "_live", return_value=(agent.backend.state, {})):
        assert call(command="report", maintenance_id=maintenance_id, renew=True) == result
        new = channel.approve_as_owner()
        decision = call(command="decision", maintenance_id=maintenance_id)
        assert new.model_dump(mode="json") == decision["decision"]
        assert new.current_hub_incarnation == approval["recovery_id"]
        assert new.hub_confirmation_ref.object_id != approval["command_id"]
        stale = call(command="handback", maintenance_id=maintenance_id, confirm_digest=original_digest)
        assert stale["error"] == "emergency_handback_mismatch"
        assert not call(command="status", maintenance_id=maintenance_id)["unlocked"]
        receipt = call(command="handback", maintenance_id=maintenance_id, confirm_digest=decision["decision_digest"])
        assert call(command="status", maintenance_id=maintenance_id)["unlocked"]
        assert call(command="report", maintenance_id=maintenance_id) == receipt
    agent.registration = agent.registration.model_copy(update={"generation": new.expected_generation})
    print("还原库重新核对", new.reconciliation_ref.object_id, "重新审批", new.hub_confirmation_ref.object_id)
    return channel


def resume(root, instance, agent, call, result, digest, evidence_set):
    approval, request, config, evidence = evidence_set
    db = SimpleNamespace(settings=lambda role: DatabaseSettings(role,
        SecretStr(f"postgresql+psycopg://cloudhelm_{role}@/restored")))
    engine = create_engine_from_settings(db.settings("migrator"), purpose="maintenance")
    try:
        channel = confirm(agent, call, result, digest, engine, approval)
        config["registration"] = agent.registration.model_dump(mode="json")
        backend = import_module("services.remote-agent.backend").Backend
        with patch.object(backend, "observe_binding", side_effect=agent.backend.observe_binding):
            inventory = p4_restore_compare.inventory(request, config)
        assert not inventory.maintenance and not inventory.pending_maintenance
        assert inventory.states[instance.binding.binding_id].environment_revision == 2
        channel.finish(agent, instance.binding, inventory)
    finally:
        engine.dispose()
    path = root / "unlocked.json"
    path.write_text(inventory.model_dump_json(), encoding="utf-8")
    evidence[-1] = path
    # 同一份目标机盘点不能与另一份停写记录混用，即使两者都能通过各自的文件校验。
    wrong = root / "wrong.json"
    other = cli(p4_recovery, "inspect", "--task-inventory", wrong, sha256(wrong.read_bytes()).hexdigest(),
                "--target-inventory", path, expected=1)
    assert other["blockers"] == {"changed_operations": ["commands", "events"]}
    with psycopg.connect(dbname="restored", user="cloudhelm_migrator") as connection:
        assert connection.execute("""SELECT mode,
            (SELECT count(*) FROM cloudhelm.device_sessions WHERE revoked_at IS NULL),
            (SELECT count(*) FROM cloudhelm.delivery_remote_credentials WHERE NOT revoked)
            FROM cloudhelm.runtime_baseline""").fetchone() == ("recovery_required", 0, 0)
    review = cli(p4_recovery, "inspect", *evidence)
    assert not review["blockers"] and review["confirmed_handback"]["maintenance_id"] == approval["maintenance_id"]
    ready = cli(p4_recovery, "authorize", *evidence, "--review-digest", review["review_digest"],
                "--verified-target", inventory.installation_id)
    assert ready["status"] == "ready" and ready["recovery_id"] == approval["recovery_id"]
    with instance.reconnect(root, db, channel.clock):
        agent.channel = agent.backend.channel = instance.channel
        assert instance.maintenance(approval["maintenance_id"]).status == "handed_back"
        assert instance.environment_revision() == 2
        deployed = instance.deploy(agent, 0)
        assert deployed.plan.generation == 2 and instance.environment_revision() == 3
        grants = agent.ledger.db.execute("SELECT json_extract(acceptance,'$.grant.binding.hub_incarnation') "
            "FROM grants WHERE operation=?", (deployed.operation_id,)).fetchall()
        identity = instance.config.app.state.remote.clock.incarnation
        assert identity == approval["recovery_id"]
        assert [row[0] for row in grants] == [identity] * len(deployed.plan.steps)
        print("还原库已授权，再部署", deployed.operation_id, "环境修订 3，新通道许可数", len(grants))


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
        assert stopped["handback_approvals"] == 1
        # 仅销毁本次演练刚创建的临时源库。后续不能再向原库查询或写入。
        with psycopg.connect(host=str(root / "source"), dbname="postgres",
                             user="cloudhelm_migrator", autocommit=True) as source:
            source.execute("DROP DATABASE hub")
        print("演练原库已销毁，使用审批前的备份和停写记录继续")
        with _postgres(root / "isolated"):
            evidence = check_restored(root, agent, result, decision, backup, stopped)
            resume(root, instance, agent, call, result, digest, evidence)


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
                exercise(root, instance, restore_hub=approve_and_restore)


if __name__ == "__main__":
    main()
