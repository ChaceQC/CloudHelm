"""WSL 临时便签环境，实际执行本机维护、单服务恢复和 Hub 交还。"""

import json
import os
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime
from importlib import import_module
from itertools import count
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import quote

from modules.artifacts.content_store import ArtifactStore
from modules.delivery.permit_clock import ExecutorClock
from modules.delivery.release_recipe import delivery_digest
from packages.contracts.p1.remote_delivery import RemotePermitRequest
from scripts import p4_emergency_local_check as admin
from scripts.p4_archive_live_host import Target, TargetLoopback, disk, network
from scripts.p4_delivery_check import database_facts, local, request
from scripts.p4_delivery_images import prepare
from scripts.p4_live_emergency_hub import hub
from scripts.p4_permits import denied

Agent = import_module("services.remote-agent.runtime").Agent
archive_receipts = import_module("services.remote-agent.archive_receipts")


class LocalBackend(local._LocalBackend):
    # 沿用开发 Runner 的临时数据库凭据及本机归档解包，走真实的远端通道和逐步许可。
    check_current = local.Backend.check_current

    def available_secret_refs(self):
        return tuple(self._values)

    def download(self, *args, **kwargs):
        self.channel.download(*args, **kwargs)

    def _artifacts(self, deployment, step):
        result = super()._artifacts(deployment, step)
        archive_receipts.record_completed(deployment, self.directory / deployment.operation_id, result["archives"])
        return result

    def _health(self, deployment, step):
        result = super()._health(deployment, step)
        start, end = (datetime.fromisoformat(result[key]) for key in ("health_started_at", "health_finished_at"))
        assert (end - start).total_seconds() >= 30 and result["health_samples"] >= 2
        print("健康观察", deployment.operation_id, start.isoformat(), end.isoformat(), result["health_samples"])
        return result


def maintenance(instance, agent, call, service, *, source=None, incompatible=None):
    current = agent.backend.current
    binding = current.plan.binding.binding_id
    action = {"action": "controlled_restart", "service": service}
    if source:
        action.update(action="restore_compatible_artifact", source_operation_id=source.operation_id)
    # 旧进程仍持有部署锁时只允许登记维护意图。
    with agent.ledger.locked(binding):
        gate = call(command="lock", operation_id=current.operation_id, renew=True)["gate"]
        maintenance_id = gate["maintenance_id"]
        plan = dict(command="plan", maintenance_id=maintenance_id, recovery=action)
        assert call(**plan)["error"] == "remote_binding_busy"
    denied("remote_maintenance_active", agent.backend.check_local_gate)
    if incompatible:
        other = {**action, "source_operation_id": incompatible.operation_id}
        assert call(**{**plan, "recovery": other})["error"] == "emergency_source_incompatible"
        print("已拒绝不同迁移链", incompatible.operation_id)
    proposal = call(**plan)
    assert "plan" in proposal, proposal.get("error")
    print(action["action"], service, maintenance_id, proposal["plan"]["recovery_operation_id"])
    execute = dict(command="execute", maintenance_id=maintenance_id, confirm_digest=proposal["plan_digest"])
    result = call(**execute)
    assert "report" in result, result.get("error")
    assert result["report"]["outcome"] == "succeeded", result["report"]["outcome"]
    # 观察窗口结束后模拟所有者重新校时并续签。新授权不能解锁或重做原动作。
    assert not call(command="status", maintenance_id=maintenance_id, renew=True)["unlocked"]
    assert call(**execute)["error"] == "emergency_action_already_bound"
    instance.listen()
    agent.backend.channel = agent.channel
    assert call(command="report", maintenance_id=maintenance_id) == result
    return result


def approve(instance, agent, call, result):
    target, current = agent.registration, agent.backend.current
    maintenance_id = result["report"]["gate"]["maintenance_id"]
    record = instance.maintenance(maintenance_id)
    assert record.status == "awaiting_hub" and record.recovery_result_digest == result["recovery_result_digest"]
    assert agent.channel.poll(target.executor_instance, target.generation).status == "waiting_authorization"
    permit = RemotePermitRequest(operation_id=current.operation_id, plan_digest=current.plan_digest,
        step_id="artifact_prepare", mapping=agent.clock.sample(agent.channel, target.executor_instance, target.generation),
        predecessor_results_digest=delivery_digest([]), actual_state_digest=delivery_digest(record.report.state))
    denied("remote_execution_gate_closed", agent.channel.permit, permit)
    approved = instance.approve(record)
    assert approved.current_hub_incarnation == permit.mapping.hub_incarnation
    assert approved.expected_generation == target.generation + 1
    assert instance.maintenance(maintenance_id).status == "awaiting_local"
    denied("remote_maintenance_active", agent.backend.check_local_gate)
    assert agent.channel.poll(target.executor_instance, approved.expected_generation).status == "waiting_authorization"
    decision = call(command="decision", maintenance_id=maintenance_id)
    assert decision["decision"] == approved.model_dump(mode="json")
    return decision["decision_digest"]


def handback(instance, agent, call, result, digest, *, restart_hub=False):
    target = agent.registration
    maintenance_id = result["report"]["gate"]["maintenance_id"]
    record = instance.maintenance(maintenance_id)
    approved = record.decision
    if restart_hub:
        previous, old_digest = approved, digest
        instance.disconnect()
        assert call(command="decision", maintenance_id=maintenance_id)["error"] == "remote_connection_unavailable"
        instance.listen(new_identity=True)
        assert call(command="decision", maintenance_id=maintenance_id)["error"] == "emergency_handback_mismatch"
        assert agent.channel.poll(target.executor_instance, previous.expected_generation).status == "waiting_authorization"
        assert call(command="report", maintenance_id=maintenance_id) == result
        renewed = instance.maintenance(maintenance_id)
        assert renewed.report == record.report and renewed.recheck_id
        assert renewed.status == "awaiting_hub" and renewed.decision is None
        denied("emergency_handback_mismatch", instance.approve, record)
        approved = instance.approve(renewed)
        assert approved.current_hub_incarnation != previous.current_hub_incarnation
        assert approved.reconciliation_ref.object_id == renewed.recheck_id
        assert approved.expected_generation == previous.expected_generation
        assert approved.environment_revision == previous.environment_revision
        # 桌面审批可能需要等待。由演练所有者重新校时签名，再用原维护编号查询新决定。
        decision = call(command="decision", maintenance_id=maintenance_id, renew=instance.desktop)
        digest = decision["decision_digest"]
        assert decision["decision"] == approved.model_dump(mode="json") and digest != old_digest
        stale = call(command="handback", maintenance_id=maintenance_id, confirm_digest=old_digest)
        assert stale["error"] == "emergency_handback_mismatch"
        assert not call(command="status", maintenance_id=maintenance_id)["unlocked"]
        assert instance.maintenance(maintenance_id).status == "awaiting_local"
        print("Hub 通道重启", previous.current_hub_incarnation, "→", approved.current_hub_incarnation,
            "核对编号", renewed.recheck_id)
    assert instance.environment_revision() == record.report.state.environment_revision
    receipt = call(command="handback", maintenance_id=maintenance_id, confirm_digest=digest)
    assert call(command="status", maintenance_id=maintenance_id)["unlocked"]
    assert call(command="report", maintenance_id=maintenance_id) == receipt
    assert instance.maintenance(maintenance_id).status == "handed_back"
    denied("remote_control_identity_stale", agent.backend.check_local_gate)
    agent.registration = target.model_copy(update={"generation": approved.expected_generation})
    actual = agent.backend.observe_binding(instance.binding)
    assert actual == record.report.state.model_copy(update={"environment_revision": approved.environment_revision})
    assert instance.environment_revision() == actual.environment_revision == record.report.state.environment_revision + 1
    assert agent.channel.poll(target.executor_instance, agent.registration.generation).status == "idle"
    print("交还", maintenance_id, "环境修订", actual.environment_revision, "执行器版本", agent.registration.generation)
    return actual, approved.current_hub_incarnation


def scenario(instance, agent, call, pid):
    docker, namespace = agent.backend.docker, instance.binding.namespace

    def containers():
        result = {}
        for role in ("postgres", "backend", "frontend"):
            actual = docker.inspect(namespace + "-" + role)
            result[role] = (actual["Id"], actual["State"]["StartedAt"], actual["Image"])
            print(role, actual["Id"][:12], actual["State"]["StartedAt"], actual["Image"][7:19])
        return result

    initial = instance.deploy(agent, 0)
    old = instance.deploy(agent, 1)
    facts = database_facts(docker, namespace)
    print("数据库版本、xmin 和索引 OID", *facts)
    with network(pid):
        assert b" 0003</title>" in request("/") and request("/api/notes") == []
        notes = [request("/api/notes", {"title": "演练", "body": "重启前"}, 201)]
    before = containers()
    result = maintenance(instance, agent, call, "backend")
    restarted = containers()
    assert restarted["backend"][::2] == before["backend"][::2] and restarted["backend"][1] != before["backend"][1]
    assert all(restarted[role] == before[role] for role in ("postgres", "frontend"))
    assert database_facts(docker, namespace) == facts
    with network(pid):
        assert request("/api/notes") == notes
        notes.append(request("/api/notes", {"title": "演练", "body": "重启后"}, 201))
    digest = approve(instance, agent, call, result)
    state, restarted_identity = handback(instance, agent, call, result, digest, restart_hub=True)
    assert state.release_id == old.plan.release_id and state.environment_revision == 3

    current = instance.deploy(agent, 2)
    with network(pid):
        assert b" 0003-r2</title>" in request("/") and request("/api/notes") == notes
    upgraded = containers()
    result = maintenance(instance, agent, call, "frontend", source=old, incompatible=initial)
    restored = containers()
    assert all(restored[role] == upgraded[role] for role in ("postgres", "backend"))
    assert restored["frontend"][0] != upgraded["frontend"][0] and restored["frontend"][2] == before["frontend"][2]
    assert database_facts(docker, namespace) == facts
    with network(pid):
        assert b" 0003</title>" in request("/") and request("/api/notes") == notes
        notes.append(request("/api/notes", {"title": "演练", "body": "切换后"}, 201))
    digest = approve(instance, agent, call, result)
    mixed, identity = handback(instance, agent, call, result, digest)
    assert identity == restarted_identity
    assert mixed.environment_revision == 5 and mixed.release_id is None and mixed.config_revision_id is None
    assert mixed.services["frontend"].operation_id == old.operation_id
    assert mixed.services["backend"].operation_id == current.operation_id
    with network(pid):
        assert request("/api/notes") == notes
    print("切回旧前端后读写成功，便签数", len(notes), "重编计划", instance.plan(agent, 2).object_id)


def local_call(instance, agent, path, key, authority, **fields):
    request = admin.local.LocalRequest(**fields)
    if request.command == "lock":
        # 先完成所有者签名，再中断通道。进入维护前核对目标机确实无法轮询。
        instance.disconnect()
        denied("remote_connection_unavailable", agent.channel.poll,
            agent.registration.executor_instance, agent.registration.generation)
        agent.backend.channel = None

    def send():
        while not path.exists():
            time.sleep(0.01)
        time.sleep(0.01)
        return admin.local.send_request(path, key, request, authority.digest)

    with ThreadPoolExecutor(max_workers=1) as pool:
        reply = pool.submit(send)
        admin.local.serve_once(path, agent.backend, agent.registration, authority)
        response = json.loads(reply.result())
        if "error" in response:
            print("本机命令", request.command, response["error"])
        return response


def exercise(root, mount, instance):
    binding = instance.binding
    print("本机应急演练", binding.namespace)
    target = Target(mount, binding)
    docker = target.docker
    path = root / "control" / "admin.sock"
    path.parent.mkdir(mode=0o710)
    path.parent.chmod(0o710)
    with (target.running() as pid,
          closing(admin.local.Ledger(mount / "state", binding.installation_id, initialize=True)) as ledger):
        admin.storage.install(ledger)
        key, _, _, issue = admin.pair(root, ledger, instance.target, binding.binding_id)
        revisions, authority = count(1), None
        backend = LocalBackend(ledger, docker, target.resources, instance.channel)
        agent = Agent(ledger, instance.channel, ExecutorClock(), backend, instance.target)
        backend.loopback = TargetLoopback(pid)

        def call(*, renew=False, **fields):
            nonlocal authority
            if renew:
                authority = issue(next(revisions), allowed_actions=("controlled_restart", "restore_compatible_artifact"),
                    max_execution_seconds=240)
            return local_call(instance, agent, path, key, authority, **fields)

        try:
            scenario(instance, agent, call, pid)
        finally:
            backend.loopback.close()
            operations = [admin.storage.original(ledger, row[0])[0] for row in ledger.db.execute(
                "SELECT id FROM operations ORDER BY rowid")]
            if operations:
                local._cleanup(docker, operations[0])
                tags = [set(op.plan.step_inputs["service_update"]["local_tags"].values()) for op in operations]
                for tag in set().union(*tags[1:]) - tags[0]:
                    docker.api("DELETE", "/images/" + quote(tag, safe=""), expected=(200, 404))
                assert not docker.api("GET", "/containers/json?all=1")
                assert not docker.api("GET", "/volumes")["Volumes"]
                print("已清理", binding.namespace)


if __name__ == "__main__":
    if not __debug__ or os.geteuid() != 0 or os.readlink("/proc/self/ns/mnt") == os.readlink("/proc/1/ns/mnt"):
        raise RuntimeError("请用 root 在私有挂载命名空间内启用断言执行")
    assert subprocess.check_output(["findmnt", "-n", "-o", "PROPAGATION", "/"], encoding="utf-8").strip() == "private"
    with TemporaryDirectory(prefix="p4e-", dir="/tmp") as work, ArtifactStore(Path(work)) as store:
        root = Path(work)
        os.environ["CLOUDHELM_STATE_ROOT"] = str(root / "hub")
        print("临时目录", root)
        versions = prepare(local.Docker(root / "docker"), store, root)
        with disk(root) as mount, hub(root, store, versions) as instance:
            exercise(root, mount, instance)
    print("本机演练通过，已清理临时 Hub、应用和账本")
