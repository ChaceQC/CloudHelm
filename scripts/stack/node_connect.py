"""在已通过 SSH 接入的目标节点准备构建盘，并将制品目录只读挂给 Remote Agent。"""

from __future__ import annotations

from base64 import b64encode
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from importlib import import_module
from io import BytesIO
import json
from pathlib import Path
from secrets import token_urlsafe
from shlex import quote
import subprocess
import tarfile
from uuid import uuid4

from pydantic import SecretStr
from sqlalchemy import select, text

from database.commands import lock_and_get, save_result
from database.connection import create_engine_from_settings
from database.readiness import assert_schema_ready, require_maintenance_role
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
from modules.execution.registry import (
    register_pool_in_uow,
    register_runner_in_uow,
    update_pool_registration_in_uow,
)
from modules.runner_gateway.runner_auth import enroll_runner
from modules.execution.tables import (
    resource_pools,
    resource_reservations,
    resource_runner_credentials,
    resource_runners,
)
from modules.identity.authentication import authenticate_current
from modules.identity.bootstrap import IdentityMaintenance
from modules.identity.password_auth import exchange_pairing_code, logout_current_session
from modules.sync.events import append_event
from packages.contracts.execution.protocol import PoolRegistration, engineering_reservation_id
from packages.contracts.execution.resources import ResourceVector, verified_host_capacity
from packages.contracts.execution.storage import MAX_STORAGE_BYTES
from packages.contracts.identity.auth import CommandEnvelope, CommandIntent, request_digest
from packages.contracts.identity.sessions import (
    MaintenanceIssuePairingCodeRequest,
    PairingExchangeRequest,
    RevokeSessionRequest,
)
from packages.contracts.nodes.remote_bootstrap import RemoteReconcileExecutorRequest
from packages.contracts.nodes.runner_channel import RunnerBinding
from scripts.stack.node_tools import (
    MAX_SERVICE_ID,
    MIN_SERVICE_ID,
    parse_int_range,
    validate_https_url,
    validate_runner_name,
    validate_safe_linux_path,
    validate_service_id,
)
from scripts.stack.runtime_io import ROOT, runner, wait_http_health

DEFAULT_STORAGE_GIB = 9
MIN_STORAGE_GIB = 4
MAX_STORAGE_GIB = MAX_STORAGE_BYTES // (1024**3)
AUTO_UID_START = 58500
MAX_SOCKET_PATH_BYTES = 107

_PACKAGE_ROOTS: tuple[str, ...] = (
    "database",
    "modules",
    "packages/contracts",
    "services/dev-runner",
    "services/remote-agent",
    "scripts",
    "infra/reference-build",
    "infra/runtime/buildkit.apparmor",
    "examples/standalone-project",
    "docs/acceptance/reference",
    "pyproject.toml",
)
_PACKAGE_EXACT_ASSETS = frozenset({"pyproject.toml", "infra/runtime/buildkit.apparmor"})
_PACKAGE_ASSET_PREFIXES = (
    "examples/standalone-project/",
    "infra/reference-build/",
    "docs/acceptance/reference/",
    "packages/contracts/data/model_prices/",
)
_FORBIDDEN_DIR_SEGMENTS = frozenset({
    "__pycache__", ".git", ".venv", "venv", "node_modules",
    ".pytest_cache", ".mypy_cache", ".ruff_cache", ".thesis-work",
    "dist", "build", "target", ".idea", ".vscode",
})
_FORBIDDEN_FILENAMES = frozenset({
    ".env", "credential", "credentials", "ca.crt",
    "id_rsa", "id_ed25519", "id_ecdsa", "known_hosts",
})
_ALLOWED_ENV_EXAMPLES = frozenset({".env.example", ".env.sample"})
_FORBIDDEN_SUFFIXES = frozenset({
    ".pyc", ".pyo", ".pyd", ".so",
    ".key", ".pem", ".crt", ".cer", ".der", ".p12", ".pfx", ".jks", ".kdbx", ".age",
    ".token", ".secret", ".secrets", ".sqlite", ".sqlite3", ".db", ".bak", ".swp", ".tmp", ".log",
})


@dataclass(frozen=True, slots=True)
class ConnectOptions:
    project_id: str
    target_id: str
    identity_file: Path
    tools_dir: str
    state_root: str
    runtime_uid: int | None
    runtime_gid: int | None
    storage_gib: int
    runner_name: str
    hub_url: str | None
    user_id: str | None
    with_browser: bool


def _require_non_empty(value: object, *, label: str) -> str:
    if not isinstance(value, str) or not value.strip() or any(ch.isspace() or ord(ch) < 32 for ch in value):
        raise ValueError(f"{label}不能为空，且不能包含空白或控制字符。")
    return value


def _parse_storage_gib(value: object) -> int:
    if value is None:
        return DEFAULT_STORAGE_GIB
    return parse_int_range(value, label="构建盘容量（GiB）", low=MIN_STORAGE_GIB, high=MAX_STORAGE_GIB)


def resolve_connect_options(args) -> ConnectOptions:
    """解析并校验 connect_runner 参数，未传入的项按默认规则补全。"""
    project_id = _require_non_empty(getattr(args, "project_id", None), label="项目 ID")
    target_id = _require_non_empty(getattr(args, "target_id", None), label="目标节点 ID")
    raw_identity = getattr(args, "identity_file", None)
    if raw_identity is None or not str(raw_identity).strip():
        raise ValueError("请指定目标机 SSH 私钥文件路径。")
    identity_file = Path(raw_identity)
    tools_dir = validate_safe_linux_path(getattr(args, "tools_dir", ""), label="Runner 工具目录")

    raw_name = getattr(args, "runner_name", None)
    runner_name = (
        f"runner-{uuid4().hex[:12]}"
        if raw_name is None or raw_name == ""
        else validate_runner_name(raw_name, label="Runner 实例名称")
    )
    raw_state = getattr(args, "state_root", None)
    state_root = (
        f"/var/lib/cloudhelm-runner/{runner_name}"
        if raw_state is None or raw_state == ""
        else validate_safe_linux_path(raw_state, label="状态根目录")
    )
    raw_uid = getattr(args, "runtime_uid", None)
    runtime_uid = None if raw_uid is None else validate_service_id(raw_uid, label="运行 UID")
    raw_gid = getattr(args, "runtime_gid", None)
    runtime_gid = None if raw_gid is None else validate_service_id(raw_gid, label="运行 GID")
    storage_gib = _parse_storage_gib(getattr(args, "storage_gib", DEFAULT_STORAGE_GIB))

    raw_hub_url = getattr(args, "hub_url", None)
    hub_url = None if raw_hub_url is None or raw_hub_url == "" else validate_https_url(raw_hub_url, label="Hub 地址")
    raw_user_id = getattr(args, "user_id", None)
    user_id = None if raw_user_id is None or raw_user_id == "" else _require_non_empty(raw_user_id, label="管理用户 ID")
    with_browser = bool(getattr(args, "with_browser", False))

    socket_path = f"{tools_dir}/{runner_name}/host.sock"
    if len(socket_path.encode("utf-8")) > MAX_SOCKET_PATH_BYTES:
        raise ValueError("Runner 控制套接字路径超过 107 字节，请缩短工具目录或 Runner 实例名称。")

    return ConnectOptions(
        project_id=project_id,
        target_id=target_id,
        identity_file=identity_file,
        tools_dir=tools_dir,
        state_root=state_root,
        runtime_uid=runtime_uid,
        runtime_gid=runtime_gid,
        storage_gib=storage_gib,
        runner_name=runner_name,
        hub_url=hub_url,
        user_id=user_id,
        with_browser=with_browser,
    )


def required_node_tools(with_browser: bool = False) -> tuple[str, ...]:
    base = ("setfacl", "apparmor_parser", "runtime/bin/python3.12", "bin/ctr", "bin/dockerd")
    return ("microsoft-edge", *base) if with_browser else base


def _is_allowed_package_path(rel_path: str) -> bool:
    """只允许仓库内有效源码与构建资产进入同步归档，排除缓存、密钥与敏感文件。"""
    if (not rel_path or rel_path.startswith("/") or "\\" in rel_path
            or any(ord(ch) < 32 or ord(ch) == 127 for ch in rel_path)):
        return False
    parts = rel_path.split("/")
    if any(part in {"", ".", ".."} or part in _FORBIDDEN_DIR_SEGMENTS for part in parts):
        return False
    lowered = parts[-1].lower()
    if lowered in _FORBIDDEN_FILENAMES:
        return False
    if lowered.startswith(".env.") and lowered not in _ALLOWED_ENV_EXAMPLES:
        return False
    if Path(lowered).suffix in _FORBIDDEN_SUFFIXES:
        return False
    return (
        rel_path in _PACKAGE_EXACT_ASSETS
        or rel_path.endswith(".py")
        or rel_path.startswith(_PACKAGE_ASSET_PREFIXES)
    )


def collect_package_files(repo_root: Path = ROOT) -> list[str]:
    """收集仓库已跟踪与未忽略的新增源码文件，过滤删除项、符号链接与敏感路径。"""
    files = subprocess.check_output(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", *_PACKAGE_ROOTS],
        cwd=repo_root,
        encoding="utf-8",
    )
    deleted = set(
        subprocess.check_output(["git", "ls-files", "-z", "--deleted"], cwd=repo_root, encoding="utf-8").split("\0")
    )
    selected: list[str] = []
    seen: set[str] = set()
    for name in files.split("\0"):
        if not name or name in deleted or name in seen or not _is_allowed_package_path(name):
            continue
        candidate = repo_root / name
        if candidate.is_symlink() or not candidate.is_file():
            continue
        seen.add(name)
        selected.append(name)
    return sorted(selected)


def package(ca, token, *, repo_root: Path = ROOT) -> bytes:
    output = BytesIO()
    with tarfile.open(fileobj=output, mode="w:gz", compresslevel=1) as archive:
        for name in collect_package_files(repo_root):
            archive.add(repo_root / name, arcname=name, recursive=False)
        archive.add(ca, arcname="ca.crt")
        data = token.get_secret_value().encode("ascii")
        member = tarfile.TarInfo("credential")
        member.size, member.mode = len(data), 0o600
        archive.addfile(member, BytesIO(data))
    return output.getvalue()


def is_reusable_deployment_pool(
    connection,
    existing_row,
    *,
    physical_host_id: str,
    incarnation: str,
) -> PoolRegistration | None:
    """判断物理机上已有资源池是否属于同机 Remote Agent 引导登记、尚无 Runner 占用的默认部署池。"""
    if existing_row["physical_host_id"] != physical_host_id:
        return None
    existing = PoolRegistration.model_validate(existing_row["registration_json"])
    pool = existing.pool
    expected_pool_id = f"pool-{physical_host_id}"
    if (
        existing_row["host_resource_pool_id"] != expected_pool_id
        or existing.hub_incarnation != incarnation
        or pool.physical_host_id != physical_host_id
        or pool.host_resource_pool_id != expected_pool_id
        or not (pool.host_identity_evidence_ref or "").startswith("ssh-host-")
        or pool.configured_budget.heavy_slots != 0
    ):
        return None
    has_runner = connection.scalar(
        select(resource_runners.c.executor_instance_id)
        .where(resource_runners.c.host_resource_pool_id == expected_pool_id)
        .limit(1)
    )
    has_reservation = connection.scalar(
        select(resource_reservations.c.reservation_id)
        .where(resource_reservations.c.host_resource_pool_id == expected_pool_id)
        .limit(1)
    )
    has_credential = connection.scalar(
        select(resource_runner_credentials.c.credential_id)
        .where(resource_runner_credentials.c.host_resource_pool_id == expected_pool_id)
        .limit(1)
    )
    if has_runner is not None or has_reservation is not None or has_credential is not None:
        return None
    return existing


def register_or_upgrade_pool_in_uow(
    uow,
    registration: PoolRegistration,
    *,
    expected_existing_pool: PoolRegistration | None = None,
) -> str:
    """新物理机直接登记资源池；同机已有默认部署池时在锁内升级补齐构建槽位与容量。"""
    if expected_existing_pool is None:
        register_pool_in_uow(uow, registration)
        return "registered"
    require_maintenance_role(uow.connection)
    uow.connection.execute(text("SELECT pg_advisory_xact_lock(73913001)"))
    pool = registration.pool
    rows = uow.connection.execute(
        select(resource_pools)
        .where(
            (resource_pools.c.host_resource_pool_id == pool.host_resource_pool_id)
            | (resource_pools.c.physical_host_id == pool.physical_host_id)
        )
        .with_for_update()
    ).mappings().all()
    if len(rows) != 1:
        raise ValueError("physical_host_pool_already_registered")
    row = rows[0]
    if row["physical_host_id"] != pool.physical_host_id or row["host_resource_pool_id"] != pool.host_resource_pool_id:
        raise ValueError("physical_host_pool_already_registered")
    payload = registration.model_dump(mode="json")
    if row["registration_json"] == payload:
        return "already_upgraded"
    reusable = is_reusable_deployment_pool(
        uow.connection,
        row,
        physical_host_id=pool.physical_host_id,
        incarnation=registration.hub_incarnation,
    )
    if reusable is None or reusable != expected_existing_pool:
        raise ValueError("physical_host_pool_already_registered")
    if (
        registration.hub_incarnation != reusable.hub_incarnation
        or registration.resource_generation != reusable.resource_generation
        or pool.capacity_revision != reusable.pool.capacity_revision + 1
        or pool.measured_allocatable_capacity is None
        or pool.unknown_occupancy_upper_bound is None
        or not all((pool.host_identity_evidence_ref, pool.capacity_evidence_ref, pool.group_limits_evidence_ref))
        or pool.configured_budget.heavy_slots < 1
    ):
        raise ValueError("resource_pool_upgrade_rejected")
    old_effective = verified_host_capacity(reusable.pool)
    new_effective = verified_host_capacity(pool)
    old_unknown = reusable.pool.unknown_occupancy_upper_bound or ResourceVector()
    for field in ResourceVector.model_fields:
        if (
            getattr(pool.configured_budget, field) < getattr(reusable.pool.configured_budget, field)
            or getattr(new_effective, field) < getattr(old_effective, field)
            or getattr(pool.unknown_occupancy_upper_bound, field) < getattr(old_unknown, field)
        ):
            raise ValueError("resource_pool_upgrade_rejected")
    update_pool_registration_in_uow(
        uow.connection,
        host_resource_pool_id=pool.host_resource_pool_id,
        registration_json=payload,
    )
    return "upgraded"


def register_warmup(uow, actor, project, builder, operation_id):
    db = uow.connection
    grant = delivery_context(uow, actor, project, "project.manage").authorization.envelope
    intent = CommandIntent(
        request_schema_revision="runner-warmup-r1", caller=grant.caller, scope=grant.scope,
        target=grant.target, action=grant.action, expected_resource_revision=0,
    )
    envelope = CommandEnvelope(
        **intent.model_dump(), command_id=uuid4().hex, idempotency_key=operation_id,
        request_digest=request_digest(intent, builder),
    )
    if lock_and_get(db, envelope):
        raise RuntimeError("该节点已申请预热，请先按原操作核对预留和运行状态。")
    result = RunnerBinding(
        executor_instance_id=builder.executor_instance_id,
        resource_generation=builder.resource_generation,
    )
    save_result(db, envelope, result, status_code=202, authorization=grant)
    register_operation(
        db, operation_id=operation_id, project_id=project, kind="runner_warmup",
        owner_kind="project", owner_id=project, command_id=envelope.command_id,
        request_digest=envelope.request_digest, record_id=builder.executor_instance_id,
        authorization_action=grant.action, input_version=builder.recipe_digest,
    )
    append_event(
        db, command_id=envelope.command_id, project_id=project, aggregate_kind="runner_warmup",
        aggregate_id=operation_id, aggregate_version=1, event_type="runner.warmup_requested",
        schema_version=intent.request_schema_revision, payload=result,
    )
    return read_operation(db, operation_id)


def _reserve_warmup(api, actor, project, host, name) -> str:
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
                process, key, operation, process.maximum, deadline, conflicts,
            )
            reserve_in_uow(uow, actor, job, idempotency_key=key)
            jobs.append(job.model_dump(mode="json"))
    return json.dumps(jobs)


def _run(session, action: str, script: str, timeout: int = 120) -> str:
    result = session.run_bash(
        'set -euo pipefail\nexport PATH="/usr/sbin:/sbin:$PATH"\n' + script,
        timeout=timeout,
    )
    if result.returncode:
        raise RuntimeError(f"目标机{action}失败（退出码 {result.returncode}），请先核对原操作和节点日志。")
    return result.stdout.strip()


def resolve_runtime_ids(session, runtime_uid: int | None, runtime_gid: int | None) -> tuple[int, int]:
    """确定目标机运行 UID/GID；未指定 UID 时在目标机探测空闲 ID。"""
    if runtime_uid is not None:
        uid = validate_service_id(runtime_uid, label="运行 UID")
        gid = validate_service_id(runtime_gid, label="运行 GID") if runtime_gid is not None else uid
        return uid, gid
    sources = "getent passwd | cut -d: -f3"
    if runtime_gid is None:
        sources += "; getent group | cut -d: -f3"
    probe = f"""{{ {sources}; }} | awk '
    {{ used[$1] = 1 }}
    END {{
        for (id = {AUTO_UID_START}; id <= {MAX_SERVICE_ID}; id++) {{
            if (!(id in used)) {{ print id; exit 0 }}
        }}
        for (id = {AUTO_UID_START - 1}; id >= {MIN_SERVICE_ID}; id--) {{
            if (!(id in used)) {{ print id; exit 0 }}
        }}
        exit 1
    }}'"""
    raw = _run(session, "探测空闲运行账号 ID", probe, timeout=30)
    uid = validate_service_id(raw.splitlines()[-1], label="自动探测的运行 UID")
    gid = validate_service_id(runtime_gid, label="运行 GID") if runtime_gid is not None else uid
    return uid, gid


def _remote_env(options: ConnectOptions, root: str, uid: int, gid: int, hub_url: str) -> str:
    pairs = (
        ("PYTHONPATH", f"{options.tools_dir}/deps"),
        ("CLOUDHELM_NODE_TOOLS_DIR", options.tools_dir),
        ("CLOUDHELM_STATE_ROOT", options.state_root),
        ("CLOUDHELM_ENGINE_BIN_DIR", f"{options.tools_dir}/bin"),
        ("CLOUDHELM_RUNTIME_UID", str(uid)),
        ("CLOUDHELM_RUNTIME_GID", str(gid)),
        ("CLOUDHELM_RUNNER_NAME", options.runner_name),
        ("CLOUDHELM_RESOURCE_CONTROL_SOCKET", f"{root}/host.sock"),
        ("CLOUDHELM_RUNNER_HUB_URL", hub_url),
    )
    exports = " ".join(f"{key}={quote(value)}" for key, value in pairs)
    return f"cd {quote(root)}\nexport {exports}\n"


def _install(
    session,
    cfg,
    actor,
    api,
    maintenance,
    incarnation,
    options: ConnectOptions,
    hub_url: str,
    target,
    *,
    existing_pool: PoolRegistration | None = None,
):
    uid, gid = resolve_runtime_ids(session, options.runtime_uid, options.runtime_gid)
    root = f"{options.tools_dir}/{options.runner_name}"
    state = options.state_root
    storage_bytes = options.storage_gib * 1024**3
    required_free = (options.storage_gib + 2) * 1024**3
    python = f"{quote(options.tools_dir + '/runtime/bin/python3.12')} -X utf8 -B -u -m"
    env = _remote_env(options, root, uid, gid, hub_url)
    token = SecretStr("chru1_" + token_urlsafe(32))
    bundle = package(cfg.tls_dir / "hub-ca.pem", token)
    tools_check = " ".join(quote(item) for item in required_node_tools(options.with_browser))
    init_extra = f" {quote(existing_pool.model_dump_json())}" if existing_pool is not None else ""
    raw = _run(session, "初始化构建盘", f"""cd {quote(options.tools_dir)}
test ! -e {quote(root)} && test ! -e {quote(state)} || exit 10
test "$(df --output=avail -B1 . | tail -1)" -gt {required_free}
for tool in {tools_check}; do command -v "$tool" >/dev/null; done
chgrp {gid} . && chmod 750 .
mkdir -m 755 {quote(root)}
{env}umask 022
base64 -d <<'BUNDLE' | tar --no-same-owner --no-same-permissions -xzf -
{b64encode(bundle).decode("ascii")}
BUNDLE
test -f scripts/stack/node_services.py
{python} scripts.stack.node_builder init {quote(incarnation)} {quote(options.runner_name)} {quote(target.physical_host_id)} {quote(target.capacity.model_dump_json())} {storage_bytes}{init_extra}
""")
    host = runner("resource_host").HostConfiguration.model_validate_json(raw)
    pool_registration = host.registrations[0].pool
    builder = host.registrations[1].runner
    if (
        builder.physical_host_id != target.physical_host_id
        or builder.platform != target.platform
        or pool_registration.pool.physical_host_id != target.physical_host_id
        or pool_registration.hub_incarnation != incarnation
        or (existing_pool is not None and pool_registration.pool.host_resource_pool_id != existing_pool.pool.host_resource_pool_id)
    ):
        raise RuntimeError("Runner 上报的物理宿主、资源池或平台与这次安装不一致。")
    with UnitOfWork(maintenance) as uow:
        register_or_upgrade_pool_in_uow(uow, pool_registration, expected_existing_pool=existing_pool)
        for entry in host.registrations:
            register_runner_in_uow(uow, entry.runner)
        enroll_runner(
            uow, credential_id=options.runner_name + "-channel",
            host_resource_pool_id=builder.host_resource_pool_id,
            token=token, expires_at=datetime.now(UTC) + timedelta(days=90),
        )
    jobs = _reserve_warmup(api, actor, options.project_id, host, options.runner_name)
    _run(session, "预热", env + f"{python} scripts.stack.node_builder warm <<'JOBS'\n{jobs}\nJOBS\n", timeout=2400)
    config = runner("runner_agent").AgentConfiguration(
        hub_url=hub_url, poll_seconds=2,
        ca_file=root + "/ca.crt", token_file=state + "/credential", registration_file=state + "/host.json",
    )
    artifacts = f"{state}/development-storage/{builder.storage.storage_id}/data/archive/artifacts"
    _run(session, "启动 Runner", env + f"""umask 077
printf '%s\\n' {quote(config.model_dump_json())} >agent.json
install -d -m 0700 -o {uid} -g {gid} {quote(artifacts)}
{python} scripts.stack.node_services
""")
    return builder, artifacts, len(bundle), uid, gid


def _attach(session, target, name: str, artifacts: str, archive_store_id: str) -> None:
    # 只读挂载只对 Remote Agent 的服务进程生效，现有应用和部署用 Docker 保持运行。
    agent = f"cloudhelm-remote-agent-{_target_slug(target.target_id)}.service"
    dropin = f"/etc/systemd/system/{agent}.d"
    _run(session, "核对轮询并配置只读目录", f"""unit={quote(f"cloudhelm-{name}-runner.service")}
invocation=$(systemctl show -p InvocationID --value "$unit")
for i in {{1..30}}; do
    if journalctl "_SYSTEMD_INVOCATION_ID=$invocation" -o cat --no-pager | grep -q '"status": "polling"'; then break; fi
    sleep 1
done
journalctl "_SYSTEMD_INVOCATION_ID=$invocation" -o cat --no-pager | grep -q '"status": "polling"'
systemctl is-active --quiet "$unit"
mkdir -p {quote(dropin)}
cat >{quote(dropin + "/node-artifacts.conf")} <<'UNIT'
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
    try:
        options = resolve_connect_options(args)
    except ValueError as exc:
        raise RuntimeError(str(exc)) from exc
    if not wait_http_health(
        f"https://127.0.0.1:{cfg.remote_port}/runner/v1/hello",
        ca_file=str(cfg.tls_dir / "hub-ca.pem"), expected_statuses={405}, timeout=3,
    ):
        raise RuntimeError("请先启动当前版本的 Runner HTTPS 通道。")
    api = create_engine_from_settings(load_database_settings("api", environ={
        "CLOUDHELM_API_DATABASE_URL_FILE": str(cfg.secrets_dir / "api_database_url")}))
    maintenance = create_engine_from_settings(load_database_settings("migrator", environ={
        "CLOUDHELM_MIGRATOR_DATABASE_URL_FILE": str(cfg.secrets_dir / "migrator_database_url")}), purpose="maintenance")
    try:
        return _connect(cfg, options, api, maintenance)
    finally:
        api.dispose()
        maintenance.dispose()


def _connect(cfg, options: ConnectOptions, api, maintenance):
    project, target_id = options.project_id, options.target_id
    target_user_id = options.user_id or cfg.demo_user_id
    maint = IdentityMaintenance(maintenance)
    pairing = maint.issue_pairing_code(MaintenanceIssuePairingCodeRequest(
        user_id=target_user_id, lifetime_seconds=7200, code_ttl_seconds=300,
    ))
    assert pairing.pairing_code is not None
    temp_login = exchange_pairing_code(api, PairingExchangeRequest(pairing_code=pairing.pairing_code))
    actor = None
    try:
        with UnitOfWork(api) as uow:
            actor = authenticate_current(uow, SecretStr(temp_login.access_token))
            delivery_context(uow, actor, project, "project.manage")
            incarnation = assert_schema_ready(uow.connection).installation_id
            installation = uow.connection.scalar(select(delivery_targets.c.installation_id).where(
                delivery_targets.c.project_id == project, delivery_targets.c.target_id == target_id))
            target = read_target(uow.connection, project, target_id, installation)
            stopped_binding_operations(uow.connection, installation)
            existing_pool_row = uow.connection.execute(
                select(resource_pools).where(resource_pools.c.physical_host_id == target.physical_host_id)
            ).mappings().first()
            existing_pool = None
            if existing_pool_row is not None:
                existing_pool = is_reusable_deployment_pool(
                    uow.connection,
                    existing_pool_row,
                    physical_host_id=target.physical_host_id,
                    incarnation=incarnation,
                )
                if existing_pool is None:
                    raise RuntimeError("这台宿主机已登记资源池，请先核对原操作和归档库，再绑定已有 Runner。")
        directory = _directory(project, target_id, installation)
        if options.hub_url is None and inspect_tunnel(project, target_id, installation).status != "connected":
            raise RuntimeError("请先在桌面端连接这次安装的 SSH 反向隧道，或通过 --hub-url 指定可达的 HTTPS 地址。")
        login = TunnelLogin.model_validate_json((directory / "login.json").read_text(encoding="utf-8"))
        if login.username != "root":
            raise RuntimeError("接入构建盘需要目标机 root 登录。")
        if options.hub_url is None and login.local_port != cfg.remote_port:
            raise RuntimeError("当前 SSH 反向隧道本地端口与实例的 Runner 通道端口不一致。")
        hub_url = options.hub_url or f"https://127.0.0.1:{login.remote_port}"
        hosts = directory / "known_hosts"
        fingerprint = subprocess.check_output(["ssh-keygen", "-lf", hosts], encoding="utf-8").split()[1]
        access = dict(
            host=login.host, port=login.port, username=login.username, auth_mode="private_key",
            private_key=SecretStr(options.identity_file.read_text(encoding="utf-8")),
        )
        with SshSession(**access, known_hosts_line=hosts.read_text(encoding="utf-8").strip()) as session:
            builder, artifacts, size, uid, gid = _install(
                session, cfg, actor, api, maintenance, incarnation, options, hub_url, target,
                existing_pool=existing_pool,
            )
            _attach(session, target, options.runner_name, artifacts, builder.archive_store_id)
        result = RemoteBootstrapApplication(api, api).reconcile_executor(
            actor, project, target_id,
            RemoteReconcileExecutorRequest(
                **access, expected_installation_id=installation,
                expected_generation=target.generation, expected_host_key_sha256=fingerprint,
            ),
        )
        identity = dict(
            project_id=project, target_id=target_id, installation_id=installation,
            runner_id=builder.executor_instance_id, archive_store_id=builder.archive_store_id,
        )
        with UnitOfWork(maintenance) as uow:
            register_build_binding(uow, **identity)
        return dict(
            status="connected", **identity, runner_name=options.runner_name,
            state_root=options.state_root, runtime_uid=uid, runtime_gid=gid,
            storage_gib=options.storage_gib, hub_url=hub_url,
            physical_host_id=target.physical_host_id, platform=target.platform,
            generation=result.generation, runner_setup_bytes=size,
        )
    finally:
        if actor is not None:
            logout_current_session(api, actor)
        else:
            maint.revoke_session(RevokeSessionRequest(session_id=temp_login.identity.session_id))
