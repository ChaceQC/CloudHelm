"""在私有挂载空间演练首装和升级归档中断，原操作只查询和清理。"""

import json
import logging
import os
import socket
import subprocess
import traceback
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from sqlalchemy import select

from modules.artifacts.content_store import ArtifactStore
from modules.delivery.deployment_tables import environment_bindings
from modules.delivery.permit_clock import ExecutorClock
from modules.delivery.release_recipe import delivery_digest
from packages.contracts.p1.delivery_requests import ApproveDeploymentPlanRequest, CloseDeploymentRequest
from packages.contracts.p1.migration_chain import REFERENCE_HEAD
from scripts.p4_archive_live_host import Target, TargetLoopback, disk, network
from scripts.p4_delivery_check import local, request
from scripts.p4_delivery_images import prepare
from scripts.p4_emergency_local_check import private
from scripts.p4_live_emergency import Agent, LocalBackend
from scripts.p4_live_emergency_hub import hub
from scripts.p4_permits import PROJECT, closeout, denied, ledger


def interrupt(instance, agent, version, store):
    plan = instance.plan(agent, version)
    approval = instance.command(ApproveDeploymentPlanRequest(plan_digest=plan.digest,
        expires_at=datetime.now(UTC) + timedelta(minutes=30)), plan.object_id)
    operation = approval.operation_id
    offsets = []

    def cut(response):
        if response.request.method == "GET" and "/artifacts/" in response.request.url.path:
            assert response.status_code == (206 if offsets else 200)
            offsets.append(response.request.headers.get("range"))
            stream = response.extensions["network_stream"]
            blocks = response.iter_raw()

            def interrupted():
                yield next(blocks)
                stream.get_extra_info("socket").shutdown(socket.SHUT_RDWR)
                yield from blocks

            response.iter_raw = interrupted

    with patch.dict(agent.channel.client.event_hooks, response=[cut]):
        denied("remote_archive_transfer_unknown", agent.run_once)
    assert len(offsets) == 3 and offsets[0] is None
    assert agent.reconcile(operation) == "needs_reconciliation"
    assert agent.ledger.step(operation, "artifact_prepare")["status"] == "unknown"
    assert agent.ledger.step(operation, "runtime_input_check") is None
    view = instance.delivery.deployment_by_operation(instance.actor, PROJECT, operation)
    assert view.status == "needs_reconciliation"
    item = agent.backend.current.manifest.artifacts[0]
    part = agent.backend.directory / operation / (item.storage_id + ".tar.part")
    size = part.stat().st_size
    assert 0 < size < item.archive_bytes
    with store.open_archive(item.storage_id) as source:
        assert source.read(size) == part.read_bytes()
    print("归档中断", operation, offsets, "保留字节", size, "归档字节", item.archive_bytes)
    return operation, part, size


def confirm(instance, agent, target, interrupted, *, first):
    operation, part, size = interrupted
    origin = agent.backend.current.plan.expected_state
    with closing(ledger.Ledger(agent.ledger.directory, instance.target.installation_id, maintenance=True)) as book:
        receipt = closeout.closeout(book, instance.target, operation, target.config)
        assert closeout.closeout(book, instance.target, operation, {}) == receipt
        facts = json.loads(book.db.execute("SELECT physical_evidence FROM closeouts WHERE operation=?",
            (operation,)).fetchone()[0])
    assert delivery_digest(facts) == receipt.physical_evidence_digest
    assert receipt.started_step_ids == ("artifact_prepare",) and len(receipt.closed_grant_ids) == 1
    assert receipt.retained_resources.disk_bytes == instance.target.capacity.disk_bytes
    assert receipt.processes_stopped == receipt.runtime_objects_absent == first
    if first:
        assert receipt.scope == "first_install_before_runtime" and receipt.retained_state_digest is None
        assert facts["containers_empty"] and facts["business_volumes_empty"]
        print("空环境", facts["daemon"]["unit"], facts["daemon"]["unit_file_state"],
            facts["daemon"]["active_state"], "扫描进程数", facts["processes_scanned"])
    else:
        assert receipt.scope == "upgrade_before_runtime" and receipt.retained_state_digest == delivery_digest(origin)
        assert facts["state"] == origin.model_dump(mode="json")
        print("保留原服务", facts["operation_id"], facts["database_container"][:12], facts["database_volume"])
    denied("remote_operation_sealed", agent.reconcile, operation)
    agent.channel.closeout(receipt)
    agent.channel.closeout(receipt)
    delivery, actor = instance.delivery, instance.actor
    pending = delivery.deployment_by_operation(actor, PROJECT, operation)
    assert pending.status == "closeout_pending" and pending.closeout_receipt == receipt
    assert delivery.query(actor, PROJECT, "environment", receipt.binding_id).active_operation_id == operation
    command = CloseDeploymentRequest(plan_digest=receipt.plan_digest, receipt_digest=delivery_digest(receipt))
    assert instance.command(command, pending.plan.object_id).outcome == "closed"
    closed = delivery.deployment_by_operation(actor, PROJECT, operation)
    assert closed.status == "closed_retained" and closed.step_progress == pending.step_progress
    assert closed.step_progress[0].status == "unknown" and part.stat().st_size == size
    assert receipt.environment_revision == origin.environment_revision + 1
    with delivery.engine.connect() as connection:
        columns = environment_bindings.c
        assert connection.execute(select(columns.active_operation_id, columns.environment_revision,
            columns.release_id, columns.config_revision_id)).one() == (
                None, receipt.environment_revision, origin.release_id, origin.config_revision_id)
    actual = agent.backend.observe_binding(instance.binding)
    assert actual == origin.model_copy(update={"environment_revision": receipt.environment_revision})
    print("已确认", receipt.scope, receipt.observed_at.isoformat(), "环境修订", actual.environment_revision,
        "文件系统字节", facts["filesystem_bytes"], "物理证据摘要", receipt.physical_evidence_digest)


def containers(target, namespace):
    result = {}
    for role in ("postgres", "backend", "frontend"):
        details = target.docker.inspect(namespace + "-" + role)
        assert details["State"]["Running"]
        result[role] = details["Id"], details["State"]["StartedAt"], details["Image"]
        print(role, details["Id"][:12], details["State"]["StartedAt"], details["Image"][7:19])
    return result


def scenario(instance, store, agent, target):
    with target.disabled_unit():
        with target.running():
            first = interrupt(instance, agent, 0, store)
        confirm(instance, agent, target, first, first=True)

    with target.running() as pid:
        agent.backend.loopback = TargetLoopback(pid)
        deployment = None
        try:
            deployment = instance.deploy(agent, 0)
            before = agent.backend.observe_binding(instance.binding)
            assert before.database_revision == REFERENCE_HEAD and before.environment_revision == 2
            with network(pid):
                note = request("/api/notes", {"title": "保留原服务", "body": "升级前写入"}, 201)
            running = containers(target, instance.binding.namespace)
            pending = interrupt(instance, agent, 1, store)
            confirm(instance, agent, target, pending, first=False)
            assert containers(target, instance.binding.namespace) == running
            with network(pid):
                assert request("/api/notes") == [note]
                new = request("/api/notes", {"title": "继续写入", "body": "清理后写入"}, 201)
                assert request("/api/notes") == [note, new]
            later = instance.plan(agent, 1)
            assert later.object_id != agent.backend.current.plan.plan_id
            print("旧服务继续读写，便签两条，下一次升级计划", later.object_id)
        finally:
            agent.backend.loopback.close()
            if not deployment:
                current = agent.backend.current
                print("已上报步骤", [(row["step_id"], row["status"], row.get("reason_code"))
                    for row in agent.ledger.results(current.operation_id)])
                print("专用容器", [(item["Names"], item["State"]) for item in
                    target.docker.api("GET", "/containers/json?all=1")])
            local._cleanup(target.docker, deployment or agent.backend.current)
            assert not target.docker.api("GET", "/containers/json?all=1")
            assert not target.docker.api("GET", "/volumes")["Volumes"]


def run(root):
    os.environ["CLOUDHELM_STATE_ROOT"] = str(root / "hub")
    print("临时目录", root)
    with ArtifactStore(root) as store, disk(root) as mount:
        versions = prepare(local.Docker(root / "source"), store, root)[:2]
        with hub(root, store, versions, db_port=55541, channel_port=55542) as instance, \
                closing(ledger.Ledger(mount / "state", instance.target.installation_id, initialize=True)) as book:
            target = Target(mount, instance.binding)
            print("归档演练", instance.binding.namespace)
            backend = LocalBackend(book, target.docker, target.resources, instance.channel)
            target.config["secret_files"] = {ref: private(root / f"slot-{i}", value.encode("utf-8"))
                for i, (ref, value) in enumerate(backend._values.items())}
            agent = Agent(book, instance.channel, ExecutorClock(), backend, instance.target)
            scenario(instance, store, agent, target)


if __name__ == "__main__":
    if not __debug__ or os.geteuid() != 0 or os.readlink("/proc/self/ns/mnt") == os.readlink("/proc/1/ns/mnt"):
        raise RuntimeError("请用 root 在私有挂载命名空间内启用断言执行")
    assert subprocess.check_output(["findmnt", "-n", "-o", "PROPAGATION", "/"], encoding="utf-8").strip() == "private"
    logging.disable(logging.CRITICAL)
    try:
        with TemporaryDirectory(prefix="p4a-", dir="/tmp") as directory:
            run(Path(directory))
    except Exception as error:
        for frame in traceback.extract_tb(error.__traceback__)[-12:]:
            print(Path(frame.filename).name, frame.lineno, frame.name)
        print("演练失败", type(error).__name__, str(error) if isinstance(error, ledger.RemoteError) else "")
        raise SystemExit(1) from None
    print("首装和升级归档中断演练通过，已清理本次临时资源")
