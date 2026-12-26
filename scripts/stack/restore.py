"""按原 demo-full 登记核对开发环境。只有显式启动时才挂盘或拉起进程。"""

from contextlib import closing
from dataclasses import replace
from importlib import import_module
import json
import sqlite3
import subprocess
import sys
import time
from uuid import uuid4

from sqlalchemy import select

from database.connection import create_engine_from_settings
from database.readiness import ROLE_NAMES, assert_schema_ready, require_maintenance_role
from database.settings import load_database_settings
from modules.agent_runtime.model_config_tables import model_config_defaults
from modules.artifacts.content_store import ArtifactStore
from modules.artifacts.errors import ArtifactContentError
from modules.delivery.queries import build_view, read_build_intent
from modules.delivery.runner_dispatch import node_executor
from modules.delivery.tables import build_runs
from modules.execution.cli import read_registration_file
from modules.execution.tables import resource_pools, resource_runners
from modules.identity.bootstrap import IdentityMaintenance
from modules.identity.tables import role_bindings, users
from modules.projects.tables import projects
from modules.sync.tables import event_log
from packages.contracts.identity.sessions import IssueSessionRequest
from packages.contracts.releases.build_records import build_artifact_record
from scripts.stack.runtime_io import ROOT, StackConfig, pid_alive, read_pid, socket_reachable, tcp_port_in_use

engineering = import_module("services.dev-runner.engineering_registry")
storage = import_module("services.dev-runner.development_storage")
ledger = import_module("services.dev-runner.resource_ledger")
HostConfiguration = import_module("services.dev-runner.resource_host").HostConfiguration
UNIT = "cloudhelm-demo-full-resource"


def _docker(*args):
    result = subprocess.run(
        ["docker", "--host", "unix:///var/run/docker.sock", *args],
        capture_output=True, encoding="utf-8", timeout=30,
    )
    if result.returncode:
        raise RuntimeError("无法核对原 PostgreSQL 容器和卷，请检查本机 Docker、原实例与访问权限。")
    return result.stdout.strip()


def _postgres(cfg: StackConfig, start: bool):
    name = f"{cfg.compose_project}-postgres-1"
    volume = f"{cfg.compose_project}_postgres-data"
    # 只请 Docker 返回身份、绑定和运行状态，容器环境和命令不进入输出。
    info = _docker("container", "inspect", "--format",
        '{{.Id}} {{index .Config.Labels "com.docker.compose.project"}} '
        '{{index .Config.Labels "com.docker.compose.service"}} {{.State.Status}} '
        '{{range .Mounts}}{{if eq .Destination "/var/lib/postgresql/data"}}{{.Name}}{{end}}{{end}} '
        '{{json .HostConfig.PortBindings}}', name)
    container_id, project, service, state, mounted, bindings = info.split(" ", 5)
    owner = _docker("volume", "inspect", "--format",
        '{{index .Labels "com.docker.compose.project"}} {{index .Labels "com.docker.compose.volume"}}', volume)
    expected = {"5432/tcp": [{"HostIp": cfg.pg_bind_host, "HostPort": str(cfg.pg_port)}]}
    if (project != cfg.compose_project or service != "postgres" or mounted != volume
            or owner != f"{project} postgres-data" or json.loads(bindings) != expected):
        raise RuntimeError("原 PostgreSQL 的项目、数据卷或端口与登记不一致。")
    if state == "exited":
        if tcp_port_in_use(cfg.pg_bind_host, cfg.pg_port):
            raise RuntimeError(f"原 PostgreSQL 已停止，但端口 {cfg.pg_port} 被占用。")
        if start:
            _docker("start", container_id)
            state = "running"
    if state == "running":
        deadline = time.monotonic() + 30
        while _docker("inspect", "--format", "{{.State.Health.Status}}", container_id) != "healthy":
            if time.monotonic() >= deadline:
                raise RuntimeError("原 PostgreSQL 容器未通过健康检查。")
            time.sleep(0.5)
    elif state != "exited":
        raise RuntimeError("原 PostgreSQL 容器状态需要人工核对。")
    return {"container": name, "volume": volume, "port": cfg.pg_port, "state": state}


def _registration(cfg: StackConfig):
    registry = engineering.load_registration(cfg.engineering_registry_file)
    host = read_registration_file(cfg.resource_host_config, HostConfiguration)
    pool = host.registrations[0].pool
    runners = {entry.runner.executor_instance_id: entry.runner for entry in host.registrations}
    ref = registry.storage
    if (pool.pool.physical_host_id != ledger.observed_host_id()
            or not {registry.resource_runner_id, registry.storage_runner_id} <= runners.keys()
            or runners[registry.resource_runner_id].storage_owner_reservation_id != registry.storage_owner_reservation_id
            or any(runners[key].storage != ref for key in (registry.resource_runner_id, registry.storage_runner_id))):
        raise RuntimeError("工程登记与宿主、构建服务或工作盘不匹配。")
    ledger_file = ledger.ROOT / pool.pool.physical_host_id / "ledger.sqlite3"
    with closing(sqlite3.connect(ledger_file.as_uri() + "?mode=ro", uri=True)) as db:
        recorded = dict(db.execute("SELECT key, value FROM configuration"))
    for key, entry in {"pool": pool, **{f"runner:{k}": v for k, v in runners.items()}}.items():
        if key not in recorded or type(entry).model_validate_json(recorded[key]) != entry:
            raise RuntimeError("原资源账本与 host.json 中的登记不一致。")
    with storage.instance_descriptors(ref.storage_id) as (_, instance):
        disk = storage.registration_at(instance, ref.storage_id)
    if disk.instance_revision != ref.instance_revision or disk.scope != "local_controlled_development":
        raise RuntimeError("工作盘的登记修订或用途与工程不一致。")
    return registry, pool, runners, disk


def _connections(cfg):
    paths = {"model_secret_key": cfg.secrets_dir / "model_secret_key"}
    if not paths["model_secret_key"].is_file():
        raise RuntimeError("缺少原模型加密文件，请找回原文件。")
    for role, name in ROLE_NAMES.items():
        path = cfg.secrets_dir / f"{role}_database_url"
        paths[f"{role}_url"] = path
        settings = load_database_settings(role, environ={f"CLOUDHELM_{role.upper()}_DATABASE_URL_FILE": str(path)})
        engine = create_engine_from_settings(settings, purpose="maintenance" if role == "migrator" else "normal")
        url = engine.url
        if (url.host, url.port, url.database, url.username) != ("127.0.0.1", cfg.pg_port, "cloudhelm", name) or url.query:
            raise RuntimeError(f"{role} 的数据库连接与原实例不一致。")
        if role == "migrator":
            maintenance = engine
    return paths, maintenance


def _database(engine, cfg, pool, runners, operation):
    with engine.connect() as conn:
        conn.exec_driver_sql("SET TRANSACTION READ ONLY")
        require_maintenance_role(conn)
        baseline = assert_schema_ready(conn)
        pool_id = pool.pool.host_resource_pool_id
        saved_pool = conn.scalar(select(resource_pools.c.registration_json).where(
            resource_pools.c.host_resource_pool_id == pool_id))
        saved_runners = dict(conn.execute(select(
            resource_runners.c.executor_instance_id, resource_runners.c.registration_json,
        ).where(resource_runners.c.host_resource_pool_id == pool_id)).tuples().all())
        if (baseline.installation_id != pool.hub_incarnation or saved_pool != pool.model_dump(mode="json")
                or saved_runners != {key: item.model_dump(mode="json") for key, item in runners.items()}):
            raise RuntimeError("数据库安装标识或资源登记与原实例不一致。")
        owner = conn.execute(select(projects.c.name, users.c.display_name).join(
            users, users.c.user_id == projects.c.owner_user_id,
        ).join(role_bindings, role_bindings.c.project_id == projects.c.project_id).where(
            projects.c.project_id == cfg.demo_project_id, users.c.user_id == cfg.demo_user_id,
            users.c.status == "active", role_bindings.c.user_id == users.c.user_id,
            role_bindings.c.role == "developer", role_bindings.c.revoked_at.is_(None),
        )).one_or_none()
        if owner != (cfg.demo_project_name, cfg.demo_user_name):
            raise RuntimeError("原演示项目、所有者或开发者授权不匹配，未修改账号和权限。")
        defaults = conn.scalars(select(model_config_defaults.c.scope_kind).where(
            model_config_defaults.c.scope_key.in_(("global", f"project:{cfg.demo_project_id}")),
        )).all()
        builds = select(build_runs.c.operation_id).join(
            event_log, event_log.c.event_id == "build-content-" + build_runs.c.command_id,
        ).where(build_runs.c.project_id == cfg.demo_project_id)
        if operation:
            builds = builds.where(build_runs.c.operation_id == operation)
        selected = conn.scalar(builds.order_by(build_runs.c.accepted_at.desc()).limit(1))
        if not selected:
            raise RuntimeError("原演示项目中未找到对应构建的归档登记。")
        _, record = read_build_intent(conn, selected)
        build = build_view(conn, record)
        executor = node_executor(conn, build)
        return baseline, build.content, defaults, executor


def _inspect_archives(cfg, content):
    if not cfg.artifact_dir.is_dir():
        return {item.role: "archive_directory_missing" for item in content.artifacts}
    results = {}
    with ArtifactStore(cfg.artifact_dir) as store:
        for item in content.artifacts:
            try:
                actual = build_artifact_record(item.role, store.query(item.storage_id))
                results[item.role] = "verified" if actual == item else "build_digest_mismatch"
            except ArtifactContentError as exc:
                results[item.role] = exc.code
    return results


def _check_storage(cfg, report, registry, content, start):
    mounted = report["storage"]["mounted"]
    if not mounted and not start:
        report["archives"] = "工作盘未挂载，尚未核对归档。"
        return
    env = ["/usr/bin/env", "LANG=C.UTF-8", f"PYTHONPATH={ROOT}", f"CLOUDHELM_STATE_ROOT={cfg.state_dir}",
           f"CLOUDHELM_RUNTIME_UID={cfg.runtime_uid}", f"CLOUDHELM_RUNTIME_GID={cfg.runtime_gid}",
           f"CLOUDHELM_RESOURCE_CONTROL_SOCKET={cfg.resource_control_socket}"]
    python = [sys.executable, "-B", "-m"]
    if not mounted:
        ns = ["sudo", "nsenter", "-t", "1", "-m", "--"]
        storage_id = registry.storage.storage_id
        data = storage.ROOT / storage_id / "data"
        if subprocess.run([*ns, "mountpoint", "-q", str(data)]).returncode != 32:
            raise RuntimeError("当前进程与系统看到的挂载不同，或无法确认挂载状态，未重新挂盘。")
        result = subprocess.run([*ns, *env, *python, "services.dev-runner.development_storage_maintenance",
                                 "remount", storage_id], capture_output=True, timeout=60)
        if result.returncode or not data.is_mount():
            raise RuntimeError("未能在当前 WSL 中确认原盘挂载，请核对存储维护记录和挂载视图。")
    with engineering.EngineeringRegistry(registry).pin():
        report["storage"]["mounted"] = True
        checks = {} if report["node_runner_id"] else _inspect_archives(cfg, content)
    report["archives"] = "归档保存在构建节点，由目标机加载前核验。" if report["node_runner_id"] else checks
    failed = [role for role, result in checks.items() if result != "verified"]
    if failed and start and cfg.profile == "L3":
        raise RuntimeError("以下归档缺失或内容与构建登记不一致：" + "、".join(failed))
    if start and not report["resource_host"]["reachable"]:
        result = subprocess.run([
            "sudo", "systemd-run", "--quiet", "--collect", f"--unit={UNIT}", "--service-type=exec",
            f"--working-directory={ROOT}", *env,
            f"CLOUDHELM_WORKER_DATABASE_URL_FILE={cfg.secrets_dir / 'worker_database_url'}",
            *python, "services.dev-runner.resource_host", "serve", "--registration-file", cfg.resource_host_config,
        ], capture_output=True, timeout=30)
        deadline = time.monotonic() + 10
        while not socket_reachable(cfg.resource_control_socket):
            if result.returncode or time.monotonic() >= deadline:
                raise RuntimeError(f"原资源服务尚未就绪，请核对 {UNIT}.service 的状态。")
            time.sleep(0.25)
        report["resource_host"]["reachable"] = True


def _inspect_services(cfg, disk, start):
    data = storage.ROOT / disk.storage_id / "data"
    mounted = data.is_mount()
    if not mounted:
        if any(data.iterdir()):
            raise RuntimeError("原挂载点下已有文件，不能覆盖。")
        import_module("services.dev-runner.development_storage_pin").assert_no_container_mounts(disk.storage_id)
    ca = cfg.tls_dir / "hub-ca.pem"
    if not (ca.is_file() and (cfg.tls_dir / "hub-ca.key").is_file()) and any(cfg.tls_dir.iterdir()):
        raise RuntimeError("原 CA 文件不完整，请先找回原 CA。")
    running = {name: pid_alive(read_pid(cfg.run_dir / f"{name}.pid"))
               for name in ("hub-worker", "hub-api", "remote-http")}
    occupied = [port for port in (cfg.api_port, cfg.remote_port) if tcp_port_in_use("127.0.0.1", port)]
    host_running = socket_reachable(cfg.resource_control_socket)
    active = subprocess.run(["systemctl", "is-active", "--quiet", UNIT]).returncode == 0
    if start:
        if any(running.values()) or cfg.api_port in occupied or (cfg.profile == "L3" and cfg.remote_port in occupied):
            raise RuntimeError("已有 Hub 进程或所需端口被占用，请先核对 status。只续签会话可单独使用 --renew-session。")
        if active != host_running or (active and not mounted):
            raise RuntimeError("资源服务与原 socket 或挂载状态不一致，请先核对原服务。")
    return {
        "status": "checked", "instance": cfg.instance_name, "profile": cfg.profile,
        "hub_url": cfg.api_base_url, "remote_port": cfg.remote_port,
        "before": {"occupied_ports": occupied, "running": running, "resource_unit_active": active},
        "engineering_registry": cfg.engineering_registry_file, "resource_registration": cfg.resource_host_config,
        "resource_host": {"unit": UNIT, "socket": cfg.resource_control_socket, "reachable": host_running},
        "storage": {"storage_id": disk.storage_id, "bytes": disk.backing_file_bytes, "mounted": mounted},
        "artifact_root": str(cfg.artifact_dir), "ca_file": str(ca), "ca_present": ca.is_file(),
    }


def restore_demo(cfg, args, start_hub):
    registry, pool, runners, disk = _registration(cfg)
    cfg = replace(cfg, artifact_dir=storage.ROOT / disk.storage_id / "data/archive/artifacts")
    report = _inspect_services(cfg, disk, args.start)
    paths, maintenance = _connections(cfg)
    postgres = _postgres(cfg, args.start)
    report["postgres"] = postgres
    if postgres["state"] == "exited":
        if args.renew_session:
            raise RuntimeError("原数据库已停止，请先恢复实例。")
        return report
    baseline, content, defaults, executor = _database(maintenance, cfg, pool, runners, args.build_operation)
    postgres.update(installation_id=baseline.installation_id, business_revision=baseline.business_revision)
    report["project"] = {"id": cfg.demo_project_id, "name": cfg.demo_project_name,
                         "owner": cfg.demo_user_id, "developer": True, "default_model_scopes": defaults}
    report["build_operation"] = content.operation_id
    report["node_runner_id"] = executor.executor_instance_id if executor else None
    _check_storage(cfg, report, registry, content, args.start)
    if args.start:
        report["services"] = start_hub(cfg, paths, "status", postgres)
        if not report["services"]["l2_engineering"]["resource_host_reachable"]:
            raise RuntimeError("Hub 启动后原资源服务不可达，请检查资源服务状态。")
        report["status"] = "ready"
        report["ca_present"] = (cfg.tls_dir / "hub-ca.pem").is_file()
    if args.renew_session:
        target = cfg.secrets_dir / f"session-{cfg.demo_user_id}-{uuid4().hex}.token"
        session = IdentityMaintenance(maintenance).issue_session(IssueSessionRequest(
            user_id=cfg.demo_user_id, credential_file=str(target), lifetime_seconds=cfg.demo_session_lifetime,
        ))
        report["session"] = {"credential_file": str(target), "expires_at": session.expires_at.isoformat()}
    maintenance.dispose()
    return report
