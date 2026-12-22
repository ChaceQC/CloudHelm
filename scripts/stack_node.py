"""在已通过 SSH 接入的 L3 节点准备构建盘，把同一目录只读挂给 Remote Agent。"""

from base64 import b64encode
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from importlib import import_module
import json
import re
from secrets import token_urlsafe
from shlex import quote
import subprocess

from pydantic import SecretStr
from sqlalchemy import select

from database.connection import create_engine_from_settings
from database.readiness import assert_schema_ready
from database.settings import load_database_settings
from database.uow import UnitOfWork
from modules.collaboration.guards import read_task
from modules.collaboration.lifecycle_commands import create_task
from modules.collaboration.reference_inputs import _latest_registered_source, register_reference_inputs_in_uow
from modules.delivery.deployment_application import delivery_context
from modules.delivery.deployment_tables import delivery_targets
from modules.delivery.ssh_bootstrap import RemoteBootstrapApplication, _target_slug
from modules.delivery.ssh_transport import SshSession
from modules.delivery.ssh_tunnel import TunnelLogin, _directory, inspect_tunnel
from modules.delivery.target_facts import read_target, stopped_binding_operations
from modules.execution.commands import reserve_in_uow
from modules.execution.registry import register_pool_in_uow, register_runner_in_uow
from modules.execution.runner_auth import enroll_runner
from modules.identity.authentication import authenticate_current
from modules.projects.reference_assets import load_reference_assets
from modules.projects.tables import projects
from packages.contracts.p1.remote_bootstrap import RemoteReconcileExecutorRequest
from packages.contracts.p1.task_requests import CreateTaskRequest, TaskBudget
from scripts.p4_node_release import package
from scripts.p4_release_host import runner
from scripts.stack_runtime_io import ROOT, wait_http_health, write_private_file


def _reserve_warmup(api, actor, project, host, name):
    """预热用独立的内部草稿。工作盘持续计费，临时资源在节点确认停止后释放。"""
    assets = load_reference_assets(ROOT)
    resources = import_module("services.hub-worker.engineering_resources").EngineeringResources
    deadline = datetime.now(UTC) + timedelta(hours=2)
    jobs = []
    with UnitOfWork(api) as uow:
        source = _latest_registered_source(uow.connection, project)
        inputs = register_reference_inputs_in_uow(uow, actor, project, source, assets,
            title="目标机构建准备", goal="准备独立构建盘，核对基础镜像和公开依赖。",
            budget=TaskBudget(amount="0", currency="USD"))
        revision = uow.connection.scalar(select(projects.c.revision).where(projects.c.project_id == project))
        request = CreateTaskRequest(expected_project_revision=revision, declaration=inputs.declaration)
        created = create_task(uow, actor, project, request, name + "-setup", is_internal=True)
        if created.status_code != 201:
            raise RuntimeError(created.body.code)
        task = read_task(uow.connection, created.body.task_id)
        for entry in host.registrations:
            process = entry.runner
            backing = process.storage_owner_reservation_id is None
            key = name + ("-volume" if backing else "-warm")
            conflicts = () if backing else ("engineering-storage-" + process.storage.storage_id,)
            job = resources.reservation_request(process, key, task, key, process.maximum, deadline, conflicts)
            reserve_in_uow(uow, actor, created.body.task_id, job, idempotency_key=key)
            jobs.append(job.model_dump(mode="json"))
    return json.dumps(jobs)


def _run(session, stage, script, timeout=120):
    result = session.run_bash("set -euo pipefail\n" + script, timeout=timeout)
    if result.returncode:
        raise RuntimeError(f"目标机{stage}失败（退出码 {result.returncode}），请先核对原操作和节点日志。")
    return result.stdout.strip()


def _install(session, cfg, project, actor, api, maintenance, incarnation, name, tools, url):
    root, state = f"{tools}/{name}", f"/var/lib/{name}"
    python = f"{tools}/runtime/bin/python3.12 -X utf8 -B -u -m"
    env = (f"cd {root}\nexport PYTHONPATH={tools}/deps CLOUDHELM_STATE_ROOT={state} "
           f"CLOUDHELM_ENGINE_BIN_DIR={tools}/bin CLOUDHELM_RUNTIME_UID=58537 CLOUDHELM_RUNTIME_GID=58537 "
           f"CLOUDHELM_RESOURCE_CONTROL_SOCKET={root}/host.sock CLOUDHELM_RUNNER_HUB_URL={url}\n")
    token = SecretStr("chru1_" + token_urlsafe(32))
    bundle = package(cfg.tls_dir / "hub-ca.pem", token)
    raw = _run(session, "初始化构建盘", f"""cd {tools}
test ! -e {root} && test ! -e {state} || exit 10
if getent passwd 58537 || getent group 58537; then exit 11; fi
test "$(df --output=avail -B1 . | tail -1)" -gt {18 * 1024**3}
for tool in microsoft-edge setfacl apparmor_parser runtime/bin/python3.12 bin/ctr bin/dockerd; do command -v "$tool" >/dev/null; done
chgrp 58537 . && chmod 750 .
mkdir -m 755 {root}
{env}umask 022
base64 -d <<'BUNDLE' | tar --no-same-owner --no-same-permissions -xzf -
{b64encode(bundle).decode("ascii")}
BUNDLE
test -f scripts/stack_node_services.py
{python} scripts.p4_build_node init {quote(incarnation)} {name}
""")
    host = runner("resource_host").HostConfiguration.model_validate_json(raw)
    builder = host.registrations[1].runner
    with UnitOfWork(maintenance) as uow:
        register_pool_in_uow(uow, host.registrations[0].pool)
        for entry in host.registrations:
            register_runner_in_uow(uow, entry.runner)
        enroll_runner(uow, credential_id=name + "-channel", host_resource_pool_id=builder.host_resource_pool_id,
                      token=token, expires_at=datetime.now(UTC) + timedelta(days=90))
    jobs = _reserve_warmup(api, actor, project, host, name)
    _run(session, "预热", env + f"{python} scripts.p4_build_node warm <<'JOBS'\n{jobs}\nJOBS\n", timeout=2400)
    config = runner("runner_agent").AgentConfiguration(hub_url=url, poll_seconds=2,
        ca_file=root + "/ca.crt", token_file=state + "/credential", registration_file=state + "/host.json")
    artifacts = f"{state}/development-storage/{builder.storage.storage_id}/data/archive/artifacts"
    _run(session, "启动 Runner", env + f"""umask 077
printf '%s\\n' {quote(config.model_dump_json())} >agent.json
install -d -m 0700 -o 58537 -g 58537 {artifacts}
{python} scripts.stack_node_services
""")
    return builder.executor_instance_id, artifacts, len(bundle)


def _attach(session, target, name, artifacts):
    # 只读挂载只对 Remote Agent 的服务进程生效，现有应用和部署用 Docker 保持运行。
    agent = f"cloudhelm-remote-agent-{_target_slug(target.target_id)}.service"
    dropin = f"/etc/systemd/system/{agent}.d"
    _run(session, "核对轮询并配置只读目录", f"""unit=cloudhelm-{name}-runner.service
invocation=$(systemctl show -p InvocationID --value "$unit")
for i in {{1..30}}; do
    if journalctl "_SYSTEMD_INVOCATION_ID=$invocation" -o cat --no-pager | grep -q '"status": "polling"'; then break; fi
    sleep 1
done
journalctl "_SYSTEMD_INVOCATION_ID=$invocation" -o cat --no-pager | grep -q '"status": "polling"'
systemctl is-active --quiet "$unit"
mkdir -p {dropin}
cat >{dropin}/node-artifacts.conf <<'UNIT'
[Unit]
After=cloudhelm-{name}-host.service
[Service]
BindReadOnlyPaths={artifacts}
Environment=CLOUDHELM_NODE_ARTIFACT_ROOT={artifacts}
UNIT
systemctl daemon-reload
""")


def connect_runner(cfg, args):
    if cfg.profile != "L3" or not cfg.engineering_registry_file:
        raise RuntimeError("需要已配置工程工作盘和 HTTPS 通道的 L3 实例。")
    if not re.fullmatch(r"/var/lib/chp4-[0-9a-f]{12}", args.tools_dir):
        raise RuntimeError("请指定目标机上已准备的 Runner 工具目录。")
    if not wait_http_health(f"https://127.0.0.1:{cfg.remote_port}/runner/v1/hello",
            ca_file=str(cfg.tls_dir / "hub-ca.pem"), expected_statuses={405}, timeout=3):
        raise RuntimeError("请先启动当前版本的 L3 Runner 通道。")
    api = create_engine_from_settings(load_database_settings("api", environ={
        "CLOUDHELM_API_DATABASE_URL_FILE": str(cfg.secrets_dir / "api_database_url")}))
    maintenance = create_engine_from_settings(load_database_settings("migrator", environ={
        "CLOUDHELM_MIGRATOR_DATABASE_URL_FILE": str(cfg.secrets_dir / "migrator_database_url")}), purpose="maintenance")
    try:
        return _connect(cfg, args, api, maintenance)
    finally:
        api.dispose()
        maintenance.dispose()


def _connect(cfg, args, api, maintenance):
    project, target_id = args.project_id, args.target_id
    session_file = args.session_file or cfg.secrets_dir / f"session-{cfg.demo_user_id}.token"
    with UnitOfWork(api) as uow:
        actor = authenticate_current(uow, SecretStr(session_file.read_text(encoding="utf-8").strip()))
        delivery_context(uow, actor, project, "project.manage")
        incarnation = assert_schema_ready(uow.connection).installation_id
        installation = uow.connection.scalar(select(delivery_targets.c.installation_id).where(
            delivery_targets.c.project_id == project, delivery_targets.c.target_id == target_id))
        target = read_target(uow.connection, project, target_id, installation)
        stopped_binding_operations(uow.connection, installation)
        _latest_registered_source(uow.connection, project)
    binding = cfg.instance_dir / "target-build.json"
    if binding.exists():
        raise RuntimeError("本实例已登记构建节点，请先核对 target-build.json 和原构建盘。")
    if inspect_tunnel(project, target_id, installation).status != "connected":
        raise RuntimeError("请先在桌面端连接这次安装的 SSH 反向隧道。")
    directory = _directory(project, target_id, installation)
    login = TunnelLogin.model_validate_json((directory / "login.json").read_text(encoding="utf-8"))
    if login.username != "root" or login.local_port != cfg.remote_port:
        raise RuntimeError("接入构建盘需要目标机 root 登录和当前实例的反向隧道。")
    hosts = directory / "known_hosts"
    fingerprint = subprocess.check_output(["ssh-keygen", "-lf", hosts], encoding="utf-8").split()[1]
    name = "l3-" + sha256(installation.encode()).hexdigest()[:12]
    access = dict(host=login.host, port=login.port, username=login.username, auth_mode="private_key",
                  private_key=SecretStr(args.identity_file.read_text(encoding="utf-8")))
    with SshSession(**access, known_hosts_line=hosts.read_text(encoding="utf-8").strip()) as session:
        runner_id, artifacts, size = _install(session, cfg, project, actor, api, maintenance,
            incarnation, name, args.tools_dir, f"https://127.0.0.1:{login.remote_port}")
        _attach(session, target, name, artifacts)
    result = RemoteBootstrapApplication(api, api).reconcile_executor(actor, project, target_id,
        RemoteReconcileExecutorRequest(**access, expected_installation_id=installation,
            expected_generation=target.generation, expected_host_key_sha256=fingerprint))
    identity = dict(project_id=project, target_id=target_id, installation_id=installation, runner_id=runner_id)
    write_private_file(binding, json.dumps(identity, ensure_ascii=False) + "\n")
    return dict(status="connected", **identity, generation=result.generation, runner_setup_bytes=size,
                next="重启 L3 的 Hub API 和 Worker 后再提交新任务。")
