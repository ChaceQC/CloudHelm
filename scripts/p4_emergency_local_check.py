"""WSL 本机演练。Unix 对端、OpenSSL 和 SQLite 使用真实实现，Docker 与 Hub 为替身。"""

import json
import os
import sqlite3
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import UTC, datetime, timedelta
from importlib import import_module
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

from modules.delivery.release_recipe import delivery_digest
from packages.contracts.p0.emergency_contracts import EmergencyAccessProfile
from packages.contracts.p0.engineering_contracts import EngineeringRef
from packages.contracts.p1.emergency_contracts import EmergencyDecision
from packages.contracts.p1.remote_delivery import RemoteStepResult
from scripts.p4_emergency_fixture import deployment, state_of, target

local = import_module("services.remote-agent.emergency")
auth = import_module("services.remote-agent.emergency_auth")
actions = import_module("services.remote-agent.recovery")
storage = local.emergency_ledger


def private(path, data):
    with os.fdopen(os.open(path, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600), "wb") as output:
        output.write(data)
    return path


def keys(root, name):
    key = subprocess.run(["/usr/bin/openssl", "genpkey", "-algorithm", "ED25519"], capture_output=True, check=True)
    public = subprocess.run(["/usr/bin/openssl", "pkey", "-pubout", "-outform", "DER"],
        input=key.stdout, capture_output=True, check=True)
    return private(root / name, key.stdout), private(root / (name + ".der"), public.stdout)


def denies(code, run):
    try:
        run()
    except (local.RemoteError, sqlite3.IntegrityError) as error:
        assert str(error) == code, str(error)
        return
    raise AssertionError(code)


def pair(root, ledger, registration, binding):
    owner, owner_public = keys(root, "owner")
    administrator, admin_public = keys(root, "admin")
    pairing = {"owner_public_key_file": owner_public, "owner_user_id": "owner",
        "administrator_public_key_file": admin_public, "approval_file": root / "approval"}
    now = datetime.now(UTC)
    profile = EmergencyAccessProfile(profile_id="profile", revision=1, owner_user_id="owner",
        installation_id=registration.installation_id, executor_instance=registration.executor_instance,
        local_admin_identity="drill-admin", local_admin_uid=os.getuid(),
        authentication="so-peercred-and-ed25519-challenge-r1", resource_scope=(binding, registration.installation_id),
        authentication_material_ref=EngineeringRef(kind="secret_version", object_id="administrator", revision="1"),
        policy_ref=EngineeringRef(kind="policy", object_id="drill", revision="1", digest_algorithm="sha256",
            digest=delivery_digest("drill")), allowed_actions=("controlled_restart",), max_execution_seconds=90,
        valid_from=now - timedelta(minutes=5), valid_until=now + timedelta(minutes=15))

    def issue(revision, *, ledger=ledger, **changes):
        current = profile.model_copy(update={"revision": revision, **changes})
        signed = auth.issue_drill(current, local.read_private(admin_public), local.read_private(owner))
        private(pairing["approval_file"], signed.model_dump_json().encode("utf-8"))
        return auth.Authority(ledger, registration, pairing)

    return administrator, owner, pairing, issue


def seed(ledger, original, state):
    ledger.receive(original)
    db = ledger.db
    for step in original.plan.steps:
        result = RemoteStepResult(operation_id=original.operation_id, plan_digest=original.plan_digest,
            step_id=step.step_id, input_digest=step.input_digest, grant_id="grant-" + step.step_id,
            executor_instance=original.plan.executor_instance, generation=original.plan.generation, status="succeeded",
            state=state, evidence_digest=delivery_digest("fixture"), observed_at=datetime.now(UTC))
        db.execute("INSERT INTO steps VALUES (?,?,?,?,'succeeded',?)", (original.operation_id, step.step_id,
            step.input_digest, result.grant_id, result.model_dump_json()))
    ledger.complete(original, state)
    db.execute("INSERT INTO grants VALUES ('not-started', ?, 'unused', '{}', 0)", (original.operation_id,))


def run(root):
    registration, original = target(), deployment()
    binding, state = original.plan.binding.binding_id, state_of(original)
    path = root / "control" / "admin.sock"
    path.parent.mkdir(mode=0o710)
    path.parent.chmod(0o710)
    directory = root / "state"
    with closing(local.Ledger(directory, registration.installation_id, initialize=True)) as ledger:
        storage.install(ledger)
        seed(ledger, original, state)
        backend = SimpleNamespace(ledger=ledger, observe=lambda _: state, channel=Mock())
        administrator, wrong, pairing, issue = pair(root, ledger, registration, binding)

        def call(request, *, key=administrator):
            def client():
                for _ in range(300):
                    if path.exists():
                        time.sleep(0.01)
                        return local.send_request(path, key, request, authority.digest)
                    time.sleep(0.01)
                raise AssertionError("socket unavailable")

            with ThreadPoolExecutor(max_workers=1) as pool:
                reply = pool.submit(client)
                local.serve_once(path, backend, registration, authority)
                return json.loads(reply.result())

        lock = local.LocalRequest(command="lock", operation_id=original.operation_id)
        authority = issue(1, local_admin_uid=os.getuid() + 1)
        denies("emergency_administrator_invalid", lambda: call(lock))
        authority = issue(2, valid_until=datetime.now(UTC) - timedelta(seconds=1))
        denies("emergency_profile_expired", lambda: call(lock))
        authority = issue(3)
        denies("emergency_signature_invalid", lambda: call(lock, key=wrong))
        with patch.object(auth, "_boot", return_value="different-boot"):
            denies("emergency_clock_untrusted", lambda: call(lock))
        authority.revoke()
        authority = auth.Authority(ledger, registration, pairing)
        denies("emergency_profile_revoked_or_stale", lambda: call(lock))
        authority = issue(4)
        with ledger.locked(binding):
            maintenance = call(lock)["gate"]["maintenance_id"]
            plan = local.LocalRequest(command="plan", maintenance_id=maintenance,
                recovery={"action": "controlled_restart", "service": "frontend"})
            assert call(plan)["error"] == "remote_binding_busy"
        assert ledger.db.execute("SELECT closed FROM grants WHERE id='not-started'").fetchone()[0] == 1
    with closing(local.Ledger(directory, registration.installation_id, maintenance=True)) as ledger:
        backend.ledger = ledger
        authority = auth.Authority(ledger, registration, pairing)
        denies("remote_maintenance_active", lambda: storage.check_normal(ledger, original))
        denies("remote_maintenance_active", lambda: ledger.db.execute(
            "INSERT INTO operations VALUES ('other','shared','digest','{}','active')"))
        ledger.db.execute("UPDATE steps SET status='unknown' WHERE step='database_migrate'")
        assert call(plan)["error"] == "emergency_execution_unresolved"
        ledger.db.execute("UPDATE steps SET status='succeeded' WHERE step='database_migrate'")
        with closing(local.Ledger(root / "interrupt", registration.installation_id, initialize=True)) as other:
            ledger.db.backup(other.db)
        check_handback(backend, original, state, plan, call)
    # 相同的维护起点另开临时账本，模拟外部动作开始后服务退出，重开时不得重放。
    with closing(local.Ledger(root / "interrupt", registration.installation_id, maintenance=True)) as ledger:
        backend.ledger = ledger
        authority = auth.Authority(ledger, registration, pairing)
        with patch.object(actions, "inspect", return_value=state), patch.object(actions, "execute", side_effect=SystemExit):
            execute = local.LocalRequest(command="execute", maintenance_id=maintenance, confirm_digest=call(plan)["plan_digest"])
            try:
                call(execute)
            except SystemExit:
                pass
            else:
                raise AssertionError("未触发动作中断")
    with closing(local.Ledger(root / "interrupt", registration.installation_id, maintenance=True)) as ledger:
        backend.ledger = ledger
        authority = auth.Authority(ledger, registration, pairing)
        newer = original.model_copy(update={"plan": original.plan.model_copy(update={"generation": 100})})
        denies("remote_maintenance_active", lambda: storage.check_normal(ledger, newer))
        assert call(execute)["error"] == "emergency_action_already_bound"
        assert call(local.LocalRequest(command="report", maintenance_id=maintenance))["report"]["outcome"] == "unknown"
        denies("remote_maintenance_active", lambda: storage.check_normal(ledger, newer))


def check_handback(backend, original, state, plan, call):
    maintenance = plan.maintenance_id

    def confirm(command, digest):
        return call(local.LocalRequest(command=command, maintenance_id=maintenance, confirm_digest=digest))

    def execute(_backend, _deployment, _plan, check_start):
        check_start()
        return state

    with patch.object(actions, "inspect", return_value=state), patch.object(actions, "execute", side_effect=execute) as action:
        digest = call(plan)["plan_digest"]
        assert confirm("execute", delivery_digest("wrong"))["error"] == "emergency_plan_digest_mismatch"
        result = confirm("execute", digest)
        assert confirm("execute", digest)["error"] == "emergency_action_already_bound"
        assert action.call_count == 1
    report = local.LocalRequest(command="report", maintenance_id=maintenance)
    hub = backend.channel
    drift = state.model_copy(update={"environment_revision": state.environment_revision + 1})
    with patch.object(actions, "_live", side_effect=[(drift, {}), (state, {})]):
        assert call(report)["error"] == "remote_actual_state_drift"
        hub.report.assert_not_called()
        hub.emergency_report.assert_not_called()
        assert call(report) == result
    proof = dict(revision="1", digest_algorithm="sha256", digest=result["recovery_result_digest"])
    decision = EmergencyDecision(maintenance_id=maintenance, recovery_result_digest=result["recovery_result_digest"],
        resource_scope=result["report"]["gate"]["resource_scope"], expected_generation=original.plan.generation + 1,
        current_hub_incarnation="current", unknown_conflicts=0, environment_revision=state.environment_revision + 1,
        hub_confirmation_ref=EngineeringRef(kind="approval", object_id="approved", **proof),
        reconciliation_ref=EngineeringRef(kind="evidence", object_id="checked", **proof))
    hub.emergency_decision.return_value = decision
    assert confirm("handback", digest)["error"] == "emergency_handback_mismatch"
    hub.emergency_receipt.side_effect = [local.RemoteError("remote_connection_unavailable"), None]
    with patch.object(actions, "_live", return_value=(state, {})):
        assert confirm("handback", delivery_digest(decision))["error"] == "remote_connection_unavailable"
    assert call(report)["receipt"] == hub.emergency_receipt.call_args_list[0].args[0].model_dump(mode="json")
    assert storage.observed_revision(backend.ledger, original, state).environment_revision == decision.environment_revision
    denies("remote_control_identity_stale", lambda: storage.check_normal(backend.ledger, original))
    stale = {"generation": decision.expected_generation, "hub_incarnation": "restored-backup"}
    denies("remote_control_identity_stale", lambda: backend.ledger.db.execute(
        "INSERT INTO grants VALUES ('old', ?, 'old', ?, 0)", (original.operation_id, json.dumps({"grant": {"binding": stale}}))))


if __name__ == "__main__":
    with TemporaryDirectory(prefix="p4-local-") as root:
        run(Path(root))
    print("本机演练通过。已检查管理员认证、过期撤销、维护锁、原操作核对、计划确认及交还重报。")
