"""在已通过 SSH 接入的 L3 节点准备构建盘，把同一目录只读挂给 Remote Agent。"""

from base64 import b64encode
from datetime import UTC, datetime, timedelta
from importlib import import_module
from io import BytesIO
import json
import re
from secrets import token_urlsafe
from shlex import quote
import subprocess
import tarfile
from uuid import uuid4

from pydantic import SecretStr
from sqlalchemy import select

from database.commands import lock_and_get, save_result
from database.connection import create_engine_from_settings
from database.readiness import assert_schema_ready
from database.settings import load_database_settings
from database.uow import UnitOfWork
from modules.delivery.deployment_application import delivery_context
from modules.delivery.deployment_tables import delivery_targets
from modules.delivery.ssh_bootstrap import RemoteBootstrapApplication, _target_slug
from modules.delivery.ssh_transport import SshSession
from modules.delivery.ssh_tunnel import TunnelLogin, _directory, inspect_tunnel
from modules.delivery.target_build import register_build_binding
from modules.delivery.target_facts import read_target, stopped_binding_operations
from modules.execution.commands import reserve_in_uow
from modules.execution.operation_index import read_operation, register_operation
from modules.execution.registry import register_pool_in_uow, register_runner_in_uow
from modules.execution.runner_auth import enroll_runner
from modules.execution.tables import resource_pools
from modules.identity.authentication import authenticate_current
from modules.sync.events import append_event
from packages.contracts.p0.identity_contracts import CommandEnvelope, CommandIntent, request_digest
from packages.contracts.p1.remote_bootstrap import RemoteReconcileExecutorRequest
from packages.contracts.p1.resource_protocol import engineering_reservation_id
from packages.contracts.p1.runner_channel import RunnerBinding
from scripts.p4_release_host import runner
from scripts.stack_runtime_io import wait_http_health


def package(ca, token):
    files = subprocess.check_output(["git", "ls-files", "-z", "--cached",
        "--", "database", "modules", "packages/contracts", "services/dev-runner", "services/remote-agent",
        "scripts", "infra/p1/reference-build", "infra/p1/p4-buildkit.apparmor", "examples/standalone-project",
        "docs/acceptance/reference",
        "docs/acceptance/research", "docs/acceptance/p3", "docs/implementation/reference-requirements-r1.md",
        "pyproject.toml"], encoding="utf-8")
    output = BytesIO()
    with tarfile.open(fileobj=output, mode="w:gz", compresslevel=1) as archive:
        for name in files.split("\0"):
            if (name.endswith(".py") or name == "pyproject.toml"
                    or name.startswith(("examples/", "infra/", "docs/", "packages/contracts/p0/official-model-prices-"))):
                archive.add(name, recursive=False)
        archive.add(ca, arcname="ca.crt")
        data = token.get_secret_value().encode("ascii")
        member = tarfile.TarInfo("credential")
        member.size, member.mode = len(data), 0o600
        archive.addfile(member, BytesIO(data))
    return output.getvalue()


def register_warmup(uow, actor, project, builder, operation_id):
    db = uow.connection
    grant = delivery_context(uow, actor, project, "project.manage").authorization.envelope
    intent = CommandIntent(request_schema_revision="runner-warmup-r1", caller=grant.caller, scope=grant.scope,
                           target=grant.target, action=grant.action, expected_resource_revision=0)
    envelope = CommandEnvelope(**intent.model_dump(), command_id=uuid4().hex, idempotency_key=operation_id,
                               request_digest=request_digest(intent, builder))
    if lock_and_get(db, envelope):
        raise RuntimeError("该节点已申请预热，请先按原操作核对预留和运行状态。")
    result = RunnerBinding(executor_instance_id=builder.executor_instance_id,
                           resource_generation=builder.resource_generation)
    save_result(db, envelope, result, status_code=202, authorization=grant)
    register_operation(db, operation_id=operation_id, project_id=project, kind="runner_warmup",
        owner_kind="project", owner_id=project, command_id=envelope.command_id,
        request_digest=envelope.request_digest, record_id=builder.executor_instance_id,
        authorization_action=grant.action, input_version=builder.recipe_digest)
    append_event(db, command_id=envelope.command_id, project_id=project, aggregate_kind="runner_warmup",
        aggregate_id=operation_id, aggregate_version=1, event_type="runner.warmup_requested",
        schema_version=intent.request_schema_revision, payload=result)
    return read_operation(db, operation_id)


def _reserve_warmup(api, actor, project, host, name):
    """以项目命令登记预热和工作盘。预热停止后工作盘仍由独立操作持有。"""
    resources = import_module("services.hub-worker.engineering_resources")
    backing, builder = (entry.runner for entry in host.registrations)
    operation_id = name + "-warmup"
    deadline = datetime.now(UTC) + timedelta(hours=2)
    jobs = []
    with UnitOfWork(api) as uow:
        db = uow.connection
        warmup = register_warmup(uow, actor, project, builder, operation_id)
        owner_id = builder.storage_owner_reservation_id
        storage = resources.register_storage_operation(db, backing, owner_id, warmup)
        reservation_id = engineering_reservation_id(operation_id, builder.storage)
        for process, key, operation, conflicts in (
            (backing, owner_id, storage, ()),
            (builder, reservation_id, warmup, ("engineering-storage-" + builder.storage.storage_id,)),
        ):
            job = resources.EngineeringResources.reservation_request(
                process, key, operation, process.maximum, deadline, conflicts)
            reserve_in_uow(uow, actor, job, idempotency_key=key)
            jobs.append(job.model_dump(mode="json"))
    return json.dumps(jobs)


def _run(session, stage, script, timeout=120):
    result = session.run_bash("set -euo pipefail\n" + script, timeout=timeout)
    if result.returncode:
        raise RuntimeError(f"目标机{stage}失败（退出码 {result.returncode}），请先核对原操作和节点日志。")
    return result.stdout.strip()


def _install(session, cfg, project, actor, api, maintenance, incarnation, name, tools, url, target):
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
{python} scripts.p4_build_node init {quote(incarnation)} {name} {quote(target.physical_host_id)} {quote(target.capacity.model_dump_json())}
""")
    host = runner("resource_host").HostConfiguration.model_validate_json(raw)
    builder = host.registrations[1].runner
    if builder.physical_host_id != target.physical_host_id or builder.platform != target.platform:
        raise RuntimeError("Runner 上报的物理宿主或平台与这次安装不一致。")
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
    return builder, artifacts, len(bundle)


def _attach(session, target, name, artifacts, archive_store_id):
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
Environment=CLOUDHELM_ARCHIVE_STORE_ID={archive_store_id}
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
        if uow.connection.scalar(select(resource_pools.c.host_resource_pool_id).where(
                resource_pools.c.physical_host_id == target.physical_host_id)):
            raise RuntimeError("这台宿主机已登记资源池，请先核对原操作和归档库，再通过 bind-build 绑定已有 Runner。")
    if inspect_tunnel(project, target_id, installation).status != "connected":
        raise RuntimeError("请先在桌面端连接这次安装的 SSH 反向隧道。")
    directory = _directory(project, target_id, installation)
    login = TunnelLogin.model_validate_json((directory / "login.json").read_text(encoding="utf-8"))
    if login.username != "root" or login.local_port != cfg.remote_port:
        raise RuntimeError("接入构建盘需要目标机 root 登录和当前实例的反向隧道。")
    hosts = directory / "known_hosts"
    fingerprint = subprocess.check_output(["ssh-keygen", "-lf", hosts], encoding="utf-8").split()[1]
    name = "l3-" + uuid4().hex[:12]
    access = dict(host=login.host, port=login.port, username=login.username, auth_mode="private_key",
                  private_key=SecretStr(args.identity_file.read_text(encoding="utf-8")))
    with SshSession(**access, known_hosts_line=hosts.read_text(encoding="utf-8").strip()) as session:
        builder, artifacts, size = _install(session, cfg, project, actor, api, maintenance,
            incarnation, name, args.tools_dir, f"https://127.0.0.1:{login.remote_port}", target)
        _attach(session, target, name, artifacts, builder.archive_store_id)
    result = RemoteBootstrapApplication(api, api).reconcile_executor(actor, project, target_id,
        RemoteReconcileExecutorRequest(**access, expected_installation_id=installation,
            expected_generation=target.generation, expected_host_key_sha256=fingerprint))
    identity = dict(project_id=project, target_id=target_id, installation_id=installation,
                    runner_id=builder.executor_instance_id, archive_store_id=builder.archive_store_id)
    with UnitOfWork(maintenance) as uow:
        register_build_binding(uow, **identity)
    return dict(status="connected", **identity, physical_host_id=target.physical_host_id,
                platform=target.platform, generation=result.generation, runner_setup_bytes=size)
