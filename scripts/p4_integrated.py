"""在本机连续部署三份正式 Release，再用第二版单独演练迁移中撤权。"""

import multiprocessing
import os
import re
import signal
import socket
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from datetime import UTC, datetime, timedelta
from functools import partial
from http.client import HTTPConnection
from importlib import import_module
from pathlib import Path
from secrets import token_urlsafe
from tempfile import TemporaryDirectory
from threading import Thread
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import quote
from uuid import uuid4

import uvicorn
from pydantic import SecretStr

from database.uow import UnitOfWork
from modules.delivery.cancel_application import cancel_deployment
from modules.delivery.deployment_application import DeliveryApplication
from modules.delivery.permit_clock import ExecutorClock
from modules.delivery.remote_application import RemoteApplication
from modules.delivery.remote_auth import enroll_remote
from modules.delivery.remote_http import create_app
from modules.delivery.ssh_executor_switch import require_idle_ledger
from modules.delivery.target_facts import collect_target_registration, register_target
from modules.identity.bootstrap import IdentityMaintenance
from modules.platform_paths import observed_host_id
from modules.workflow.engineering_enqueuers import engineering_enqueuer
from packages.contracts.p1.cancel_contracts import CancelDeploymentRequest
from packages.contracts.p1.delivery_requests import (
    ApproveDeploymentPlanRequest, CreateDeploymentPlanRequest, CreateEnvironmentConfigRequest, CreateEnvironmentRequest,
)
from packages.contracts.p1.identity_requests import RevokeSessionRequest
from packages.contracts.p1.migration_chain import NOTES_TITLE_HEAD, REFERENCE_HEAD
from scripts.p4_delivery_check import LocalResources, database_facts, local, request
from scripts.p4_executor_restart import restart
from scripts.p4_permits_fixture import CONFIG, TARGET, new_session
from scripts.stack_runtime_io import ensure_remote_tls, write_private_file

_LOOPBACK = ("127.0.0.1", 58080)

channel = import_module("services.remote-agent.channel")
runtime = import_module("services.remote-agent.runtime")
ledger = import_module("services.remote-agent.ledger")
receipts = import_module("services.remote-agent.archive_receipts")


@contextmanager
def serve_https(root, app):
    root.mkdir(mode=0o700, exist_ok=True)
    files = ensure_remote_tls(SimpleNamespace(tls_dir=root, remote_tls_san_hosts=(), instance_name="p4"))
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(app, ssl_certfile=files["server_cert"], ssl_keyfile=files["server_key"],
            access_log=False, log_config=None, log_level="error"))
        thread = Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            while not server.started and thread.is_alive():
                time.sleep(0.05)
            assert server.started
            yield f"https://127.0.0.1:{port}", files["ca_cert"]
        finally:
            server.should_exit = True
            thread.join()


@contextmanager
def https(root, worker, store):
    app = create_app(RemoteApplication(worker.control, artifact_store=store))
    with serve_https(root, app) as address:
        with patch.dict(os.environ, CLOUDHELM_REMOTE_PORT=address[0].rsplit(":", 1)[1],
                        CLOUDHELM_REMOTE_CA_FILE=address[1],
                        CLOUDHELM_REMOTE_ARTIFACT_ROOT=os.readlink(f"/proc/self/fd/{store._root.fd}")):
            yield address


class TargetBackend(local._LocalBackend):
    """本机用独立网桥和临时凭据，直接从本轮 Hub 下载。故障只注入本轮升级。"""

    fault = False
    check_current = local.Backend.check_current

    def _artifacts(self, deployment, step, *, grant_id=None):
        directory = ledger.private_directory(self.directory / deployment.operation_id)
        facts = local.archives.prepare(self.channel, self.docker, deployment, directory,
            check_resources=lambda: self.resources.verify(deployment.plan.configuration.resources),
            node_root=os.environ.get("CLOUDHELM_NODE_ARTIFACT_ROOT"),
            archive_store_id=os.environ.get("CLOUDHELM_ARCHIVE_STORE_ID"),
            previous_completion=self.previous_completion(deployment),
            work_deadline=time.monotonic() + step.max_runtime_seconds)
        receipts.record_completed(deployment, directory, facts)
        return {"status": "succeeded", "archives": facts}

    def _migrate(self, deployment, step):
        result = super()._migrate(deployment, step)
        if self.fault:
            assert result["status"] == "succeeded"
            raise ConnectionError("本次演练丢弃提交后的迁移响应")
        return result

    def _services(self, deployment, step):
        if not self.fault:
            return super()._services(deployment, step)
        role = deployment.plan.step_inputs["health_verify"]["entry_service"]
        tag = deployment.plan.step_inputs["service_update"]["local_tags"][role]
        self.docker.command("image", "tag", tag, tag + "-held")
        self.docker.command("image", "rm", tag)
        try:
            return super()._services(deployment, step)
        finally:
            self.docker.command("image", "tag", tag + "-held", tag)
            self.docker.command("image", "rm", tag + "-held")


def approve(agent, delivery, actor, binding, config, release, recovery_of=None):
    assert agent.run_once() == "no_pending_plan"
    return approve_observed(delivery, actor, binding, config, release, recovery_of)


def approve_observed(delivery, actor, binding, config, release, recovery_of=None):
    project, key = binding.project_id, binding.binding_id
    state = delivery.query(actor, project, "environment", key)
    plan_id = None
    plan_digest = None
    if recovery_of is None:
        for item in delivery.list_deployments(actor, project).items:
            val = item.plan.value
            if (item.status == "approval_pending" and val.binding.binding_id == key
                    and val.release_id == release and val.recovery_of is None
                    and val.expected_state.environment_revision == state.environment_revision):
                plan_id = item.plan.object_id
                plan_digest = item.plan.digest
                break
    if plan_id is None:
        plan = delivery.command(actor, project, CreateDeploymentPlanRequest(release_id=release, recovery_of=recovery_of,
            config_revision_id=config.config_revision_id, expected_environment_revision=state.environment_revision,
            expected_state_digest=state.observation_state_digest, start_before=datetime.now(UTC) + timedelta(hours=1)),
            target_id=key, idempotency_key=uuid4().hex).body
        assert plan.outcome == "created", plan.code
        plan_id, plan_digest = plan.object_id, plan.digest
    approved = delivery.command(actor, project, ApproveDeploymentPlanRequest(plan_digest=plan_digest),
        target_id=plan_id, idempotency_key=uuid4().hex).body
    assert approved.outcome == "approved", approved.code
    print("已审批", release, approved.operation_id, flush=True)
    return approved.operation_id


def interrupt_repair(directory, connection, target, resources, values, operation):
    """前端已补建，成功结果已写入 SQLite，在向 Hub 发送结果前中断本轮子进程。"""
    class InterruptedChannel(channel.Channel):
        def report(self, result):
            if result.operation_id == operation and result.step_id == "service_update" and result.status == "succeeded":
                os.kill(os.getpid(), signal.SIGKILL)
            return super().report(result)

    with (closing(ledger.Ledger(directory, target.installation_id)) as book,
          closing(InterruptedChannel(**connection)) as remote):
        backend = TargetBackend(book, resources.docker, resources, remote)
        backend._values = values
        runtime.Agent(book, remote, ExecutorClock(), backend, target).run_once()


def deploy(agent, delivery, actor, binding, config, release, *, recovery_of=None, fault=False, interrupt=False):
    operation = approve(agent, delivery, actor, binding, config, release, recovery_of)
    agent.backend.fault = fault
    if interrupt:
        process = multiprocessing.get_context("spawn").Process(target=interrupt_repair, args=(
            agent.ledger.directory, agent.channel.transfer_configuration(), agent.registration,
            agent.backend.resources, agent.backend._values, operation))
        process.start()
        process.join()
        assert process.exitcode == -signal.SIGKILL
        frontend = agent.backend.docker.inspect(binding.namespace + "-frontend")["Id"]
        pending = delivery.deployment_by_operation(actor, binding.project_id, operation)
        assert [s.status for s in pending.step_progress] == ["running", "not_started"]
        print("补建前端后中断", process.pid, frontend[:12], flush=True)
        restart(agent, delivery, actor, pending)
        checked = deploy(agent, delivery, actor, binding, config, release, recovery_of=operation)
        assert checked.plan.value.step_inputs["service_update"]["downtime_services"] == []
        assert agent.backend.docker.inspect(binding.namespace + "-frontend")["Id"] == frontend
        require_idle_ledger(agent.ledger.directory, binding.installation_id, ())
        return delivery.deployment_by_operation(actor, binding.project_id, operation)
    result = agent.run_once()
    steps = agent.ledger.results(operation)
    print("节点执行", result, [(s["step_id"], s["status"], s.get("reason_code"), s["health_samples"]) for s in steps],
          flush=True)
    assert result == ("needs_reconciliation" if fault else "succeeded")
    assert agent.run_once() == ("remote_original_execution_needs_reconciliation" if fault else "no_pending_plan")
    view = delivery.deployment_by_operation(actor, binding.project_id, operation)
    if fault:
        assert view.status == "partially_applied" and steps[2]["database_operation_id"] == operation
        assert set(view.observed_state.services) == {"postgres", "backend"}
        assert view.observed_state.release_id is None and view.observed_state.database_revision == NOTES_TITLE_HEAD
    else:
        assert view.status == "succeeded" and view.observed_state.release_id == release
        assert delivery.query(actor, binding.project_id, "environment", binding.binding_id).active_operation_id is None
        assert steps[-1]["health_samples"] >= 2
    return view


def check_frontend(title, heading):
    page = request("/").decode("utf-8")
    assert f"<title>{title}</title>" in page
    script = re.search(r'src="(/assets/[A-Za-z0-9_-]+\.js)"', page)
    assert script
    with closing(HTTPConnection(*_LOOPBACK, timeout=5)) as connection:
        connection.request("GET", script[1])
        response = connection.getresponse()
        assert response.status == 200
        bundle = response.read().decode("utf-8")
    assert f'"{heading}"' in bundle
    assert "还没有便签。填写标题，点击“新增便签”即可保存第一条。" in bundle
    assert "无法连接到便签服务，请检查网络连接后重试。" in bundle
    print("前端内容核对", title, heading, script[1], flush=True)


def upgrade(agent, delivery, actor, binding, config, initial, migration, frontend):
    apply = partial(deploy, agent, delivery, actor, binding, config)
    project, namespace = binding.project_id, binding.namespace
    docker = agent.backend.docker
    installed = apply(initial.release_id)
    assert installed.observed_state.database_revision == REFERENCE_HEAD
    check_frontend("便签参照", "便签")
    assert request("/api/notes") == []
    database = docker.inspect(namespace + "-postgres")["Id"]
    notes = [request("/api/notes", {"title": title, "body": str(i)}, 201)
             for i, title in enumerate(("同名", "同名", "升级"))]
    assert request("/api/notes") == notes

    view = apply(migration.release_id, fault=True)
    assert view.plan.value.expected_state.release_id == initial.release_id
    facts = database_facts(docker, namespace)
    backend = docker.inspect(namespace + "-backend")["Id"]
    started = time.monotonic()
    result = cancel_deployment(delivery.engine, actor, project, view.operation_id,
        CancelDeploymentRequest(plan_digest=view.plan.digest, expected_control_revision=view.control_revision),
        idempotency_key=uuid4().hex)
    assert result.status == "cancel_requested" and agent.run_once() == "stopped"
    print("收到停止确认（秒）", round(time.monotonic() - started, 3), flush=True)
    stopped = delivery.deployment(actor, project, view.plan.object_id)
    assert stopped.recovery_release_ids == (migration.release_id,)
    repaired = apply(migration.release_id, recovery_of=view.operation_id, interrupt=True)
    assert repaired.plan.value.step_inputs["service_update"]["downtime_services"] == ["frontend"]
    assert docker.inspect(namespace + "-backend")["Id"] == backend
    assert repaired.observed_state.services["frontend"].operation_id == repaired.operation_id
    assert repaired.observed_state.services["backend"].operation_id == view.operation_id
    assert database_facts(docker, namespace) == facts
    check_frontend("便签参照", "便签")
    assert request("/api/notes") == notes
    notes.append(request("/api/notes", {"title": "恢复后", "body": "第二版可写入"}, 201))

    final = apply(frontend.release_id)
    assert final.plan.value.expected_state.release_id == migration.release_id
    assert final.observed_state.database_revision == NOTES_TITLE_HEAD
    digest = next(item.manifest_digest for item in frontend.artifacts if item.role == "frontend")
    assert final.observed_state.services["frontend"].manifest_digest == digest
    assert repaired.observed_state.services["frontend"].manifest_digest != digest
    check_frontend("我的便签", "我的便签")
    assert request("/api/notes") == notes
    notes.append(request("/api/notes", {"title": "更新后", "body": "第三版可写入"}, 201))
    assert request("/api/notes") == notes and database_facts(docker, namespace) == facts
    assert docker.inspect(namespace + "-postgres")["Id"] == database
    print("连续升级核对", namespace, "便签", len(notes), "版本、xmin、OID", *facts, flush=True)


def revoke(root, maintenance, agent, delivery, actor, binding, config, release):
    approver = new_session(maintenance, root / "approver")
    operation = approve(agent, delivery, approver, binding, config, release)
    docker = agent.backend.docker
    name = "/" + binding.namespace + "-migration"

    def revoke_while_running():
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            for item in docker.api("GET", "/containers/json"):
                if name in item["Names"]:
                    maintenance.revoke_session(RevokeSessionRequest(session_id=approver.session_id))
                    start = time.monotonic()
                    assert docker.inspect(item["Id"])["State"]["Running"]
                    print("撤销临时审批会话，迁移仍在执行", item["Id"][:12], flush=True)
                    return start
            time.sleep(0.1)
        raise AssertionError("migration_not_observed")

    with ThreadPoolExecutor(max_workers=1) as pool:
        revoked = pool.submit(revoke_while_running)
        try:
            agent.run_once()
        except channel.RemoteChannelError as error:
            assert error.code == "deployment_approval_credential_not_current", error.code
        else:
            raise AssertionError("permit_not_denied")
    start = revoked.result()
    assert not any(name in item["Names"] for item in docker.api("GET", "/containers/json?all=1"))
    stopped = time.monotonic() - start
    assert agent.run_once() == "stopped"
    print("撤权至确认进程已退出、Hub 收到停止记录（秒）", round(stopped, 3),
          round(time.monotonic() - start, 3), flush=True)
    original = delivery.deployment_by_operation(actor, binding.project_id, operation)
    assert [step.status for step in original.step_progress] == ["succeeded"] * 3 + ["not_started"] * 2
    assert original.cancellation_status == "stopped" and original.recovery_release_ids == (release,)
    assert set(original.observed_state.services) == {"postgres"}
    facts = database_facts(docker, binding.namespace)
    repaired = deploy(agent, delivery, actor, binding, config, release, recovery_of=operation)
    assert repaired.plan.value.step_inputs["service_update"]["downtime_services"] == ["backend", "frontend"]
    assert database_facts(docker, binding.namespace) == facts and request("/api/notes") == []
    print("用有效会话完成两项应用恢复，保留迁移", *facts, flush=True)


def trial_target(physical_host_id, identity):
    uid = uuid4().hex
    return TARGET.model_copy(update={"installation_id": uid, "target_id": "target-" + uid,
        "executor_instance": "remote-" + uid, "docker_identity_kind": identity, "physical_host_id": physical_host_id})


def provision(root, maintenance_engine, delivery, actor, manifest, *, target):
    root.mkdir(mode=0o700)
    project, uid = manifest.project_id, target.installation_id
    token = SecretStr("chra1_" + token_urlsafe(32))
    write_private_file(root / "credential", token.get_secret_value())
    with UnitOfWork(maintenance_engine) as uow:
        register_target(uow, project, collect_target_registration(SimpleNamespace(read_registration=lambda: target)))
        enroll_remote(uow, credential_id="token-" + uid, project_id=project, target_id=target.target_id,
            installation_id=uid, token=token, expires_at=datetime.now(UTC) + timedelta(hours=1))
    created = delivery.command(actor, project, CreateEnvironmentRequest(environment_id=uid, target_id=target.target_id,
        installation_id=uid), idempotency_key=uuid4().hex).body
    assert created.outcome == "created", created.code
    binding = delivery.query(actor, project, "environment", created.object_id).value
    if manifest.definition.database_mode == "none":
        return target, binding, None
    config = CONFIG.model_copy(update={"config_revision_id": "config-" + uid})
    configured = delivery.command(actor, project, CreateEnvironmentConfigRequest(release_id=manifest.release_id,
        expected_config_revision=0, configuration=config, resources=target.capacity),
        idempotency_key=uuid4().hex, target_id=binding.binding_id).body
    assert configured.outcome == "created", configured.code
    return target, binding, config


@contextmanager
def environment(root, address, maintenance_engine, delivery, actor, manifest):
    target, binding, config = provision(root, maintenance_engine, delivery, actor, manifest,
                                        target=trial_target(observed_host_id(), "oci_manifest"))
    uid = target.installation_id
    group = SimpleNamespace(unit="p4" + uid + ".slice", socket="/var/run/docker.sock", binding=uid)
    docker = local._RunnerDocker(root / "docker", group)
    with (closing(ledger.Ledger(root / "state", uid, initialize=True)) as book,
          closing(channel.Channel(address[0], root / "credential", verify=address[1])) as remote):
        backend = TargetBackend(book, docker, LocalResources(root, docker, binding), remote)
        agent = runtime.Agent(book, remote, ExecutorClock(), backend, target)
        try:
            yield agent, binding, config
        finally:
            backend.loopback.close()
            records = [runtime.RemotePlan.model_validate_json(r[0]) for r in book.db.execute(
                "SELECT payload FROM operations ORDER BY rowid")]
            if records:
                local._cleanup(docker, records[0])
                tags = {tag for item in records for tag in item.plan.step_inputs["service_update"]["local_tags"].values()}
                for tag in tags - set(records[0].plan.step_inputs["service_update"]["local_tags"].values()):
                    docker.api("DELETE", "/images/" + quote(tag, safe=""), expected=(200, 404))
            print("已清理", binding.namespace, flush=True)


def run(*, pools, worker, actor, manifests, store, client, project_id, task_id, maintenance_engine, directory):
    if not __debug__:
        raise RuntimeError("请启用 Python 断言")
    initial, migration, frontend = manifests
    assert all(item.project_id == project_id for item in manifests) and frontend.task_id == task_id
    assert len({item.task_id for item in manifests}) == 3
    delivery = DeliveryApplication(pools.normal, pools.control,
                                   enqueue_deployment=engineering_enqueuer(client, "deployment"))
    with socket.socket() as check:
        check.bind(_LOOPBACK)
    with TemporaryDirectory(prefix="p4-integrated-", dir=directory) as work:
        root = Path(work)
        with https(root, worker, store) as address:
            with environment(root / "upgrade", address, maintenance_engine, delivery, actor, initial) as (
                agent, binding, config
            ):
                upgrade(agent, delivery, actor, binding, config, initial, migration, frontend)
            with environment(root / "revoke", address, maintenance_engine, delivery, actor, migration) as (
                agent, binding, config
            ):
                revoke(root / "revoke", IdentityMaintenance(maintenance_engine), agent, delivery,
                       actor, binding, config, migration.release_id)
