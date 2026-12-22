"""在同一个观星手册项目完成两次桌面审批，核对错误候选、持续探测和执行器重启。"""

from contextlib import contextmanager
from datetime import UTC, datetime
from importlib import import_module
import os
import socket
import subprocess
import sys
from time import sleep
from unittest.mock import patch

from database.uow import UnitOfWork
from modules.agent_runtime.application import AgentRuntimeApplication
from modules.collaboration.application import TaskApplication
from modules.delivery.deployment_application import DeliveryApplication
from modules.delivery.deployment_prepare import prepare_deployment
from modules.delivery.remote_application import RemoteApplication
from modules.delivery.remote_http import create_app
from modules.delivery.remote_store import step_results
from modules.delivery.ssh_tunnel import TunnelLogin
from modules.identity.actors import AuthoritativeResource
from modules.identity.authorization import authorize_current
from modules.operations.application import save_policy
from modules.operations.queries import environment_view
from modules.operations.repair_source import register_task_commit
from modules.workflow.engineering_enqueuers import engineering_enqueuer
from packages.contracts.p1.deployment_prepare import PrepareDeploymentRequest
from packages.contracts.p1.probes import ProbeSettings
from scripts.p4_integrated import serve_https
from scripts.p4_node_hub import installation, wait_deployment, wait_observation
from scripts.p4_node_ssh import ssh, tunnel
from scripts.stack_runtime_io import wait_http_health


@contextmanager
def application_access(node, binding, port):
    """临时 SSH 服务只接受本轮公钥，禁止交互登录，仅允许转发到站点。不改原登录配置。"""
    from ipaddress import IPv4Address

    host = str(IPv4Address(os.environ["P4_SFTP_TARGET"].split("@")[-1]))
    public = ssh("cut -d' ' -f1,2 /etc/ssh/ssh_host_ed25519_key.pub")
    login = TunnelLogin(host=host, port=58121, username="root", remote_port=node.port, local_port=port, ca_pem="")
    key = login.prepare(binding.project_id, binding.target_id, binding.installation_id,
                        binding.installation_id, f"[{host}]:58121 {public}")
    unit = node.unit + "-forward"
    # OpenSSH 要求公钥文件的所有上级目录都不可由其他用户写。由 systemd 随服务回收 /run 下的目录。
    ssh(f"install -d -m 700 /run/{unit} && install -m 600 /dev/stdin /run/{unit}/access.pub && "
        f"systemd-run --collect --unit={unit} -p RuntimeDirectory={unit} -p RuntimeDirectoryMode=0700 "
        f"-p RuntimeMaxSec=1800 /usr/sbin/sshd -D -f /dev/null "
        f"-h /etc/ssh/ssh_host_ed25519_key -p 58121 -o ListenAddress={host} -o PidFile=/run/{unit}/forward.pid "
        f"-o AuthorizedKeysFile=/run/{unit}/access.pub -o MaxSessions=0 -o AuthenticationMethods=publickey "
        f"-o PasswordAuthentication=no -o AllowUsers=root -o AllowTcpForwarding=local -o AllowStreamLocalForwarding=no "
        f"-o PermitOpen=127.0.0.1:{port}", data=(key + "\n").encode("utf-8"))
    try:
        yield
    finally:
        ssh(f"if systemctl is-active -q {unit}; then systemctl stop {unit}; fi")


@contextmanager
def desktop_api(db):
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    env = dict(os.environ, CLOUDHELM_API_DATABASE_URL=db.settings("api").url.get_secret_value())
    command = [sys.executable, "-X", "utf8", "-B", "-m", "services.hub-api", "--dev-loopback-port", str(port)]
    with subprocess.Popen(command, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as process:
        try:
            url = f"http://127.0.0.1:{port}"
            if not wait_http_health(url + "/health/live", timeout=60):
                raise RuntimeError("desktop_api_start_failed")
            print("桌面连接", url, "临时会话文件位置", db.runtime_dir / "session", flush=True)
            yield
        finally:
            process.terminate()
            process.wait(timeout=20)


def deploy(hub, delivery, binding, version):
    manifest, project = hub.current_release, binding.project_id
    wait_observation(delivery, hub.actor, binding)
    request = PrepareDeploymentRequest(release_id=manifest.release_id)
    result = prepare_deployment(hub.api.normal, hub.api.control, hub.actor, project, binding.binding_id, request,
                                idempotency_key="prepare-" + version).body
    print("准备", result.outcome, result.code, result.plan_id, flush=True)
    assert result.readiness and result.readiness.ready, result.code
    plan = delivery.deployment(hub.actor, project, result.plan_id).plan.value
    assert [step.step_id for step in plan.steps] == ["artifact_prepare", "runtime_input_check",
                                                    "service_update", "health_verify"]
    assert not plan.configuration.configuration.secret_refs and not plan.normalized_spec.volumes
    print("等待桌面审批", version, plan.configuration.configuration.config_revision_id, plan.expected_state.release_id)
    for _ in range(1200):
        view = delivery.deployment(hub.actor, project, plan.plan_id)
        if view.operation_id:
            break
        sleep(1)
    assert view.approval and view.approval.approver_user_id == "owner"
    done = wait_deployment(delivery, hub.actor, binding, view.operation_id)
    with hub.api.control.connect() as connection:
        health = step_results(connection, done.operation_id)["health_verify"]
    elapsed = (health.health_finished_at - health.health_started_at).total_seconds()
    state = health.state
    assert elapsed >= 30 and health.health_samples >= 2 and state.release_id == manifest.release_id
    assert set(state.services) == {"site"} and state.database_revision is None
    site = state.services["site"]
    assert site.state == "running" and site.loaded_image_id == manifest.artifacts[0].config_digest
    print("实机完成", version, done.operation_id, site.loaded_image_id, elapsed, health.health_samples)
    wait_observation(delivery, hub.actor, binding)
    return done


def restart(node, hub, target, binding):
    from modules.delivery.target_facts import (
        ExecutorReconcileSelection, ExecutorStartup, begin_target_executor_reconciliation,
        complete_target_executor_reconciliation,
    )
    fingerprint = ssh("ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub").split()[1]
    selection = ExecutorReconcileSelection(installation_id=target.installation_id, generation=target.generation,
        host_key_sha256=fingerprint, restart_service_if_stopped=True)
    with UnitOfWork(hub.maintenance_engine) as uow:
        intent, stopped = begin_target_executor_reconciliation(
            uow.connection, binding.project_id, target.target_id, selection)
        assert not stopped
    startup = ExecutorStartup(**node.restart(target.model_copy(update={"generation": intent.next_generation})))
    with UnitOfWork(hub.maintenance_engine) as uow:
        result = complete_target_executor_reconciliation(uow.connection, binding.project_id, target.target_id, intent, startup)
        assert result.generation == target.generation + 1


def check_site(hub, binding, operation):
    project, key = binding.project_id, binding.binding_id
    for _ in range(90):
        view = environment_view(hub.api.normal, hub.actor, project, key)
        entry, = view.entries
        if entry.latest and entry.latest.observed_at >= operation.step_progress[-1].observed_at:
            break
        sleep(1)
    assert entry.site and entry.latest and entry.latest.result.passed and entry.coverage == "current"
    assert entry.latest.observed_at >= operation.step_progress[-1].observed_at
    assert view.drift and view.drift.kind == "matched"
    print("生效计划持续探测", entry.latest.observed_at, entry.latest.sequence, entry.latest.result, view.drift.kind)


def exercise_site(hub, db, system, client, cases, tools, archives, verify, credential):
    from scripts.static_site.model import analyze, configure

    project = "handbook"
    if credential:
        configure(hub, project, credential)
    tasks = TaskApplication(hub.worker.normal, hub.worker.control, client, build_control=hub.eng)
    agents = AgentRuntimeApplication(hub.worker.normal, client, control_engine=hub.worker.control,
                                     deployment_loader=hub.eng.load_deployment_materials)
    import_module("services.hub-worker.runtime")._start_dbos(tasks, system, db.baseline.installation_id, hub.eng,
        agents, experimental_parallel_models=False, enable_autopilot=False)
    delivery = DeliveryApplication(hub.api.normal, hub.api.control,
        enqueue_deployment=engineering_enqueuer(hub.client, "deployment"))
    app = create_app(RemoteApplication(hub.worker.control, artifact_store=None))
    tid, queued, _ = cases["v1"]
    previous = verify(hub, tid, queued.entry, "v1", None)
    with (serve_https(hub.directory / "remote-tls", app) as address,
          patch.dict(os.environ, CLOUDHELM_REMOTE_PORT=address[0].rsplit(":", 1)[1],
                     CLOUDHELM_REMOTE_CA_FILE=address[1]),
          installation(hub.directory / "node", address, hub.actor, delivery, hub.maintenance_engine,
                       hub.current_release, tools=tools, artifacts=archives) as (node, binding, _, target),
          tunnel(address[0], node.port), application_access(node, binding, 58120), desktop_api(db)):
        print("环境", binding.binding_id, binding.namespace, target.installation_id)
        first = deploy(hub, delivery, binding, "v1")
        policy = ProbeSettings(source="internal_http", check="site", interval_seconds=60,
                               timeout_seconds=5, failure_threshold=3, recovery_seconds=60)
        save_policy(hub.api.normal, hub.actor, project, binding.binding_id, policy, "site-probe")
        check_site(hub, binding, first)
        restart(node, hub, target, binding)
        wait_observation(delivery, hub.actor, binding)
        check_site(hub, binding, first)
        tid, queued, _ = cases["v2"]
        second = verify(hub, tid, queued.entry, "v2", previous)
        upgrade = deploy(hub, delivery, binding, "v2")
        assert upgrade.plan.value.expected_state.release_id == first.plan.value.release_id
        assert upgrade.plan.value.release_id != first.plan.value.release_id
        tid, queued, _ = cases["broken"]
        verify(hub, tid, queued.entry, "broken", second)
        failed = hub.failed_report
        check_site(hub, binding, upgrade)
        releases = delivery.list_releases(hub.actor, project).items
        assert len(releases) == 2
        live = delivery.query(hub.actor, project, "environment", binding.binding_id).observation.state
        assert live.release_id == upgrade.plan.value.release_id and live.services["site"].operation_id == upgrade.operation_id
        print("错误候选未发布，线上仍为第二版", live.release_id)
        if credential:
            # 失败候选没有合入，不能当作主分支源码。用已合入的线上提交与独立失败报告对照。
            with UnitOfWork(hub.api.normal) as uow:
                auth = authorize_current(uow, hub.actor, AuthoritativeResource(project, "project", project), "fact.archive")
                ref = register_task_commit(uow.connection, project, hub.source_ref.object_id,
                                           hub.current_release.source_commit, datetime.now(UTC), auth.envelope)
            analyze(hub, project, ref, binding_id=binding.binding_id, report_id=failed.report_id)
        print("等待桌面复核，保留站点 120 秒。")
        sleep(120)
