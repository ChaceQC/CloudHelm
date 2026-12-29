"""L2/L3 本地 ResourceHost 与开发盘自动配置、初始化、挂载与启停管理。"""

from __future__ import annotations

import argparse
from contextlib import closing
from dataclasses import dataclass
import json
import os
from pathlib import Path
import platform
import secrets
import shlex
import shutil
import signal
import sqlite3
import stat
import subprocess
import sys
import time
from typing import Any

from database.connection import create_engine_from_settings
from database.readiness import assert_schema_ready, require_maintenance_role
from database.settings import load_database_settings
from database.tables import BUSINESS_REVISION
from database.uow import UnitOfWork
from modules.execution import development_storage as dev_storage_mod
from modules.execution import engineering_registry as eng_registry_mod
from modules.execution.registry import register_pool_in_uow, register_runner_in_uow
from modules.execution.tables import resource_pools, resource_runners
from modules.platform_paths import observed_host_id
from modules.workflow.version import APPLICATION_VERSION
from packages.contracts.execution.protocol import (
    DEVELOPMENT_BACKEND,
    LIFECYCLE_PROTOCOL,
    PoolRegistration,
    RunnerRegistration,
    STORAGE_BACKEND,
)
from packages.contracts.execution.resources import HostResourcePool, ResourceVector, vector_sum
from packages.contracts.execution.storage import DevelopmentStorageRef, MAX_STORAGE_BYTES
from packages.contracts.releases.build_requests import BuildPlatform
from scripts.stack.runtime_io import (
    ROOT,
    StackConfig,
    ensure_private_dir,
    pid_alive,
    read_pid,
    runner,
    socket_reachable,
    write_private_file,
)
from sqlalchemy import select

_RESOURCE_CLI = runner("resource_cli")
LocalRunnerConfiguration = _RESOURCE_CLI.LocalRunnerConfiguration
read_registration_file = _RESOURCE_CLI.read_registration_file

HOST_SAFETY_BYTES = 1024**3
MAX_STORAGE_GIB = MAX_STORAGE_BYTES // (1024**3)
_MEMORY_HEADROOM_MIB = 128
_SUDO_PROMPT_HINTS = (
    "a password is required",
    "password is required",
    "no tty present",
    "terminal is required",
    "askpass",
    "not in the sudoers",
    "may not run sudo",
    "需要密码",
    "不在 sudoers",
)


class RootPrivilegeRequiredError(RuntimeError):
    """需要 root 权限但当前未配置免密 sudo 时抛出，附带可直接执行的一条命令。"""

    def __init__(self, message: str, *, command: str) -> None:
        super().__init__(message)
        self.command = command


@dataclass(frozen=True, slots=True)
class HostMeasurements:
    physical_host_id: str
    memory_available_mib: int
    cpu_millicores: int
    available_threads: int
    disk_free_bytes: int
    platform: BuildPlatform = "linux/amd64"


@dataclass(frozen=True, slots=True)
class SetupContext:
    instance_name: str
    state_dir: Path
    instance_dir: Path
    secrets_dir: Path
    run_dir: Path
    log_dir: Path
    engineering_registry_file: Path
    resource_host_config: Path
    resource_control_socket: str
    dev_storage_gib: int
    enable_preview_slot: bool
    preview_proxy_cgroup: str | None
    runtime_uid: int
    runtime_gid: int
    engine_bin_dir: str | None = None
    docker_registry_mirrors: str | None = None
    buildkit_apparmor_profile: str | None = None
    hub_incarnation: str | None = None

    @property
    def instance_slug(self) -> str:
        return "".join(ch if ch.isalnum() else "-" for ch in self.instance_name.lower()).strip("-") or "default"

    @property
    def systemd_unit(self) -> str:
        return f"cloudhelm-{self.instance_slug}-resource-host.service"

    @property
    def pid_file(self) -> Path:
        return self.run_dir / "resource-host.pid"

    @property
    def log_file(self) -> Path:
        return self.log_dir / "resource-host.log"

    @property
    def revision_file(self) -> Path:
        return self.run_dir / "resource-host.revision"

    def to_dict(self) -> dict[str, Any]:
        return {
            "instance_name": self.instance_name,
            "state_dir": str(self.state_dir),
            "instance_dir": str(self.instance_dir),
            "secrets_dir": str(self.secrets_dir),
            "run_dir": str(self.run_dir),
            "log_dir": str(self.log_dir),
            "engineering_registry_file": str(self.engineering_registry_file),
            "resource_host_config": str(self.resource_host_config),
            "resource_control_socket": self.resource_control_socket,
            "dev_storage_gib": self.dev_storage_gib,
            "enable_preview_slot": self.enable_preview_slot,
            "preview_proxy_cgroup": self.preview_proxy_cgroup,
            "runtime_uid": self.runtime_uid,
            "runtime_gid": self.runtime_gid,
            "engine_bin_dir": self.engine_bin_dir,
            "docker_registry_mirrors": self.docker_registry_mirrors,
            "buildkit_apparmor_profile": self.buildkit_apparmor_profile,
            "hub_incarnation": self.hub_incarnation,
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> SetupContext:
        return cls(
            instance_name=str(payload["instance_name"]),
            state_dir=Path(payload["state_dir"]),
            instance_dir=Path(payload["instance_dir"]),
            secrets_dir=Path(payload["secrets_dir"]),
            run_dir=Path(payload["run_dir"]),
            log_dir=Path(payload["log_dir"]),
            engineering_registry_file=Path(payload["engineering_registry_file"]),
            resource_host_config=Path(payload["resource_host_config"]),
            resource_control_socket=str(payload["resource_control_socket"]),
            dev_storage_gib=int(payload["dev_storage_gib"]),
            enable_preview_slot=bool(payload.get("enable_preview_slot", False)),
            preview_proxy_cgroup=payload.get("preview_proxy_cgroup") or None,
            runtime_uid=int(payload["runtime_uid"]),
            runtime_gid=int(payload["runtime_gid"]),
            engine_bin_dir=payload.get("engine_bin_dir") or None,
            docker_registry_mirrors=payload.get("docker_registry_mirrors") or None,
            buildkit_apparmor_profile=payload.get("buildkit_apparmor_profile") or None,
            hub_incarnation=payload.get("hub_incarnation") or None,
        )


def context_from_stack(
    cfg: StackConfig,
    *,
    hub_incarnation: str | None = None,
    storage_gib_override: int | None = None,
    enable_preview_slot_override: bool | None = None,
    preview_proxy_cgroup_override: str | None = None,
) -> SetupContext:
    eng_path = Path(cfg.engineering_registry_file or (cfg.instance_dir / "engineering.json"))
    host_path = Path(cfg.resource_host_config or (cfg.instance_dir / "host.json"))
    storage_gib = cfg.dev_storage_gib if storage_gib_override is None else storage_gib_override
    if not 6 <= storage_gib <= MAX_STORAGE_GIB:
        raise RuntimeError(f"开发盘容量 --storage-gib 必须在 6..{MAX_STORAGE_GIB} GiB 之间。")
    enable_preview = (
        cfg.enable_preview_slot if enable_preview_slot_override is None else enable_preview_slot_override
    )
    proxy_cgroup = (
        cfg.preview_proxy_cgroup if preview_proxy_cgroup_override is None else preview_proxy_cgroup_override
    )
    return SetupContext(
        instance_name=cfg.instance_name,
        state_dir=cfg.state_dir,
        instance_dir=cfg.instance_dir,
        secrets_dir=cfg.secrets_dir,
        run_dir=cfg.run_dir,
        log_dir=cfg.log_dir,
        engineering_registry_file=eng_path,
        resource_host_config=host_path,
        resource_control_socket=cfg.resource_control_socket,
        dev_storage_gib=storage_gib,
        enable_preview_slot=enable_preview,
        preview_proxy_cgroup=proxy_cgroup,
        runtime_uid=cfg.runtime_uid,
        runtime_gid=cfg.runtime_gid,
        engine_bin_dir=cfg.operations_env.get("CLOUDHELM_ENGINE_BIN_DIR"),
        docker_registry_mirrors=cfg.operations_env.get("CLOUDHELM_DOCKER_REGISTRY_MIRRORS"),
        buildkit_apparmor_profile=cfg.operations_env.get("CLOUDHELM_BUILDKIT_APPARMOR_PROFILE"),
        hub_incarnation=hub_incarnation,
    )


def _optional_runtime_env(ctx: SetupContext) -> dict[str, str]:
    extras: dict[str, str] = {}
    if ctx.engine_bin_dir:
        extras["CLOUDHELM_ENGINE_BIN_DIR"] = ctx.engine_bin_dir
    if ctx.docker_registry_mirrors:
        extras["CLOUDHELM_DOCKER_REGISTRY_MIRRORS"] = ctx.docker_registry_mirrors
    if ctx.buildkit_apparmor_profile:
        extras["CLOUDHELM_BUILDKIT_APPARMOR_PROFILE"] = ctx.buildkit_apparmor_profile
    return extras


def _apply_runtime_env(ctx: SetupContext) -> None:
    os.environ["CLOUDHELM_STATE_ROOT"] = str(ctx.state_dir)
    os.environ["CLOUDHELM_RUNTIME_UID"] = str(ctx.runtime_uid)
    os.environ["CLOUDHELM_RUNTIME_GID"] = str(ctx.runtime_gid)
    os.environ["CLOUDHELM_RESOURCE_CONTROL_SOCKET"] = ctx.resource_control_socket
    os.environ.update(_optional_runtime_env(ctx))


def _detect_build_platform() -> BuildPlatform:
    machine = platform.machine().lower()
    if machine in {"aarch64", "arm64"}:
        return "linux/arm64"
    return "linux/amd64"


def _nearest_existing_dir(path: Path) -> Path:
    current = path
    while not current.exists() and current != current.parent:
        current = current.parent
    return current


def measure_host_capacity(
    disk_probe_path: Path,
    *,
    capacity_before_bytes: int | None = None,
) -> HostMeasurements:
    """实测当前 Linux 宿主机物理容量（严禁硬编码外部挂载路径）。"""
    mem_line = next(
        (line for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines()
         if line.startswith("MemAvailable:")),
        None,
    )
    if mem_line is None:
        raise RuntimeError("无法读取 /proc/meminfo 中的 MemAvailable。")
    memory_available_mib = int(mem_line.split()[1]) // 1024

    try:
        cpu_count = len(os.sched_getaffinity(0))
    except AttributeError:
        cpu_count = os.cpu_count() or 1
    cpu_millicores = cpu_count * 1000

    threads_max = int(Path("/proc/sys/kernel/threads-max").read_text(encoding="utf-8").strip())
    running_threads = int(Path("/proc/loadavg").read_text(encoding="utf-8").split()[3].split("/")[1])
    available_threads = max(0, threads_max - running_threads)

    if capacity_before_bytes is not None:
        disk_free_bytes = capacity_before_bytes
    else:
        disk_free_bytes = shutil.disk_usage(_nearest_existing_dir(disk_probe_path)).free

    return HostMeasurements(
        physical_host_id=observed_host_id(),
        memory_available_mib=memory_available_mib,
        cpu_millicores=cpu_millicores,
        available_threads=available_threads,
        disk_free_bytes=disk_free_bytes,
        platform=_detect_build_platform(),
    )


def build_host_and_engineering_config(
    *,
    instance_name: str,
    hub_incarnation: str,
    storage_ref: DevelopmentStorageRef,
    storage_bytes: int,
    measurements: HostMeasurements,
    enable_preview_slot: bool = False,
    preview_proxy_cgroup: str | None = None,
    resource_generation: int = 1,
    archive_store_id: str | None = None,
):
    """按现行契约版本生成经过强校验的 HostConfiguration 与 EngineeringRegistration。"""
    dev_mod = runner("resource_development")
    storage_mod = runner("resource_storage")
    host_mod = runner("resource_host")
    eng_mod = eng_registry_mod

    prefix = instance_name.lower().replace("_", "-")
    preview_active = bool(enable_preview_slot and preview_proxy_cgroup)
    dev_envelope = dev_mod.PREVIEW_ENVELOPE if preview_active else dev_mod.ENVELOPE

    budget = vector_sum((ResourceVector(disk_bytes=storage_bytes), dev_envelope))
    measured = ResourceVector(
        memory_mib=max(0, measurements.memory_available_mib - _MEMORY_HEADROOM_MIB),
        cpu_millicores=measurements.cpu_millicores,
        pids=max(0, measurements.available_threads),
        disk_bytes=max(0, measurements.disk_free_bytes - HOST_SAFETY_BYTES),
        heavy_slots=1,
        preview_slots=1 if preview_active else 0,
    )

    shortfalls: list[str] = []
    for field in ResourceVector.model_fields:
        have = getattr(measured, field)
        need = getattr(budget, field)
        if have < need:
            shortfalls.append(f"{field}: 实测可用 {have} < 所需 {need}")
    if shortfalls:
        raise ValueError("宿主机可用资源不足，无法初始化本地开发底座（" + "；".join(shortfalls) + "）。")

    pool_id = f"{prefix}-pool"
    storage_runner_id = f"{prefix}-storage"
    builder_runner_id = f"{prefix}-builder"
    storage_owner_id = f"{prefix}-volume"
    evidence_ref = f"{prefix}-measurement"

    pool = PoolRegistration(
        hub_incarnation=hub_incarnation,
        resource_generation=resource_generation,
        pool=HostResourcePool(
            host_resource_pool_id=pool_id,
            physical_host_id=measurements.physical_host_id,
            executor_instance_ids=(storage_runner_id, builder_runner_id),
            capacity_revision=1,
            configured_budget=budget,
            measured_allocatable_capacity=measured,
            unknown_occupancy_upper_bound=ResourceVector(),
            host_identity_evidence_ref=evidence_ref,
            capacity_evidence_ref=evidence_ref,
            group_limits_evidence_ref=evidence_ref,
        ),
    )

    common = {
        "protocol_revision": LIFECYCLE_PROTOCOL,
        "host_resource_pool_id": pool_id,
        "physical_host_id": measurements.physical_host_id,
        "hub_incarnation": hub_incarnation,
        "resource_generation": resource_generation,
        "platform": measurements.platform,
        "cpu_period_us": 100000,
        "capability_evidence_ref": evidence_ref,
        "storage": storage_ref,
    }
    storage_runner = RunnerRegistration(
        **common,
        executor_instance_id=storage_runner_id,
        backend=STORAGE_BACKEND,
        maximum=ResourceVector(disk_bytes=storage_bytes),
        recipe_digest=storage_mod.storage_recipe(storage_ref),
    )
    builder_runner = RunnerRegistration(
        **common,
        executor_instance_id=builder_runner_id,
        backend=DEVELOPMENT_BACKEND,
        maximum=dev_envelope,
        recipe_digest=dev_mod.development_recipe(storage_ref, storage_owner_id),
        storage_owner_reservation_id=storage_owner_id,
        archive_store_id=archive_store_id,
    )

    host_cfg = host_mod.HostConfiguration(
        registrations=(
            LocalRunnerConfiguration(pool=pool, runner=storage_runner),
            LocalRunnerConfiguration(pool=pool, runner=builder_runner),
        ),
        preview_proxy_cgroup=preview_proxy_cgroup,
    )
    eng_cfg = eng_mod.EngineeringRegistration(
        schema_revision=eng_mod.ENGINEERING_REGISTRATION_SCHEMA,
        storage=storage_ref,
        resource_runner_id=builder_runner_id,
        storage_runner_id=storage_runner_id,
        storage_owner_reservation_id=storage_owner_id,
    )
    return host_cfg, eng_cfg


def _ensure_owned_private_dir(path: Path, uid: int, gid: int) -> Path:
    missing: list[Path] = []
    cur = path
    while not cur.exists() and cur != cur.parent:
        missing.append(cur)
        cur = cur.parent
    for directory in reversed(missing):
        directory.mkdir(mode=0o700, exist_ok=True)
        os.chmod(directory, 0o700)
        if os.geteuid() == 0:
            os.chown(directory, uid, gid)
    os.chmod(path, 0o700)
    return path


def _write_owned_private_file(path: Path, content: str, uid: int, gid: int) -> None:
    _ensure_owned_private_dir(path.parent, uid, gid)
    tmp = path.with_name(f".{path.name}.tmp-{secrets.token_hex(6)}")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        if os.geteuid() == 0:
            os.fchown(fd, uid, gid)
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)


def _migrator_engine(ctx: SetupContext):
    url_file = ctx.secrets_dir / "migrator_database_url"
    if not url_file.is_file():
        raise RuntimeError(f"缺少数据库维护凭据文件 {url_file}，请先执行一次数据库初始化。")
    settings = load_database_settings(
        "migrator",
        environ={"CLOUDHELM_MIGRATOR_DATABASE_URL_FILE": str(url_file)},
    )
    return create_engine_from_settings(settings, purpose="maintenance")


def _read_db_incarnation(engine) -> str:
    with engine.connect() as conn:
        conn.exec_driver_sql("SET TRANSACTION READ ONLY")
        require_maintenance_role(conn)
        baseline = assert_schema_ready(conn)
        return baseline.installation_id


def _load_existing_pair(ctx: SetupContext):
    eng_exists = ctx.engineering_registry_file.is_file()
    host_exists = ctx.resource_host_config.is_file()
    if eng_exists != host_exists:
        raise RuntimeError(
            "工程登记文件与 ResourceHost 配置文件只存在其中一份，已拒绝覆盖："
            f"engineering={ctx.engineering_registry_file}（{'存在' if eng_exists else '缺失'}），"
            f"host={ctx.resource_host_config}（{'存在' if host_exists else '缺失'}）。"
        )
    if not eng_exists:
        return None
    eng_mod = eng_registry_mod
    host_mod = runner("resource_host")
    eng_cfg = read_registration_file(ctx.engineering_registry_file, eng_mod.EngineeringRegistration)
    host_cfg = read_registration_file(ctx.resource_host_config, host_mod.HostConfiguration)
    return host_cfg, eng_cfg


def _validate_existing_pair(host_cfg, eng_cfg, *, expected_incarnation: str):
    pool = host_cfg.registrations[0].pool
    runners = {entry.runner.executor_instance_id: entry.runner for entry in host_cfg.registrations}
    host_id = observed_host_id()
    if pool.pool.physical_host_id != host_id:
        raise RuntimeError("已有 ResourceHost 配置中的物理主机标识与当前主机不符，未覆盖原配置。")
    if pool.hub_incarnation != expected_incarnation:
        raise RuntimeError(
            "已有 ResourceHost 配置绑定的数据库安装标识与当前数据库不一致，请核对是否指向了旧实例。"
        )
    if (
        eng_cfg.resource_runner_id not in runners
        or eng_cfg.storage_runner_id not in runners
        or runners[eng_cfg.resource_runner_id].storage_owner_reservation_id != eng_cfg.storage_owner_reservation_id
        or any(
            runners[key].storage != eng_cfg.storage
            for key in (eng_cfg.resource_runner_id, eng_cfg.storage_runner_id)
        )
    ):
        raise RuntimeError("已有 engineering.json 与 host.json 的执行器或开发盘引用不一致。")
    storage_mod = dev_storage_mod
    with storage_mod.instance_descriptors(eng_cfg.storage.storage_id) as (_, instance):
        disk = storage_mod.registration_at(instance, eng_cfg.storage.storage_id)
    if disk.instance_revision != eng_cfg.storage.instance_revision or disk.scope != "local_controlled_development":
        raise RuntimeError("已有开发盘登记修订或用途与 engineering.json 不一致。")
    return pool, runners, disk


def _ledger_matches(pool, runners) -> bool | None:
    """检查本地资源账本：None 表示尚未创建，True 表示一致，False 表示冲突。"""
    ledger_mod = runner("resource_ledger")
    ledger_file = ledger_mod.ledger_root() / pool.pool.physical_host_id / "ledger.sqlite3"
    if not ledger_file.is_file():
        return None
    with closing(sqlite3.connect(ledger_file.as_uri() + "?mode=ro", uri=True)) as db:
        recorded = dict(db.execute("SELECT key, value FROM configuration"))
    expected = {"pool": pool, **{f"runner:{key}": item for key, item in runners.items()}}
    for key, entry in expected.items():
        if key not in recorded or type(entry).model_validate_json(recorded[key]) != entry:
            return False
    return True


def _db_registration_matches(engine, pool, runners) -> bool:
    pool_id = pool.pool.host_resource_pool_id
    with engine.connect() as conn:
        conn.exec_driver_sql("SET TRANSACTION READ ONLY")
        require_maintenance_role(conn)
        saved_pool = conn.scalar(
            select(resource_pools.c.registration_json).where(
                resource_pools.c.host_resource_pool_id == pool_id
            )
        )
        saved_runners = dict(
            conn.execute(
                select(
                    resource_runners.c.executor_instance_id,
                    resource_runners.c.registration_json,
                ).where(resource_runners.c.host_resource_pool_id == pool_id)
            ).tuples().all()
        )
    if saved_pool is None and not saved_runners:
        return False
    if saved_pool != pool.model_dump(mode="json"):
        raise RuntimeError("Hub 数据库中已存在与当前 host.json 不一致的资源池登记。")
    if saved_runners != {key: item.model_dump(mode="json") for key, item in runners.items()}:
        if set(saved_runners).issubset(runners) and all(
            saved_runners[key] == runners[key].model_dump(mode="json") for key in saved_runners
        ):
            return False
        raise RuntimeError("Hub 数据库中已存在与当前 host.json 不一致的 Runner 登记。")
    return True


def _register_in_db(engine, host_cfg) -> None:
    with UnitOfWork(engine) as uow:
        register_pool_in_uow(uow, host_cfg.registrations[0].pool)
        for entry in host_cfg.registrations:
            register_runner_in_uow(uow, entry.runner)


def _write_setup_json(ctx: SetupContext) -> Path:
    for directory in (ctx.state_dir, ctx.state_dir / "instances", ctx.instance_dir, ctx.run_dir):
        if os.geteuid() == 0:
            _ensure_owned_private_dir(directory, ctx.runtime_uid, ctx.runtime_gid)
        else:
            ensure_private_dir(directory)
    path = ctx.run_dir / "resource-host-setup.json"
    content = json.dumps(ctx.to_dict(), ensure_ascii=False, indent=2) + "\n"
    if os.geteuid() == 0:
        _write_owned_private_file(path, content, ctx.runtime_uid, ctx.runtime_gid)
    else:
        write_private_file(path, content, overwrite=True)
    return path


def _privileged_command(
    ctx: SetupContext,
    action: str,
    config_json: Path,
    *,
    non_interactive: bool,
    restart_if_running: bool = False,
) -> list[str]:
    prefix = ["sudo", "-n"] if non_interactive else ["sudo"]
    env_args = [
        "/usr/bin/env",
        f"PYTHONPATH={ROOT}",
        f"CLOUDHELM_STATE_ROOT={ctx.state_dir}",
        f"CLOUDHELM_RUNTIME_UID={ctx.runtime_uid}",
        f"CLOUDHELM_RUNTIME_GID={ctx.runtime_gid}",
        f"CLOUDHELM_RESOURCE_CONTROL_SOCKET={ctx.resource_control_socket}",
    ]
    env_args.extend(f"{key}={value}" for key, value in _optional_runtime_env(ctx).items())
    cmd = [
        *prefix,
        *env_args,
        sys.executable,
        "-B",
        "-m",
        "scripts.stack.resource_host_setup",
        action,
        "--config-json",
        str(config_json),
    ]
    if restart_if_running and action in {"start", "up"}:
        cmd.append("--restart-if-running")
    return cmd


def _run_privileged(ctx: SetupContext, action: str, *, restart_if_running: bool = False) -> dict[str, Any]:
    config_json = _write_setup_json(ctx)
    manual_cmd = shlex.join(
        _privileged_command(
            ctx, action, config_json, non_interactive=False, restart_if_running=restart_if_running,
        )
    )
    if not shutil.which("sudo"):
        raise RootPrivilegeRequiredError(
            f"执行 ResourceHost {action} 需要 root 权限，但当前环境未安装 sudo。请以 root 运行：{manual_cmd}",
            command=manual_cmd,
        )
    cmd = _privileged_command(
        ctx, action, config_json, non_interactive=True, restart_if_running=restart_if_running,
    )
    sudo_env = {**os.environ, "LC_ALL": "C", "LANG": "C"}
    res = subprocess.run(
        cmd, cwd=ROOT, env=sudo_env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
    )
    if res.returncode == 0:
        raw = (res.stdout or "").strip()
        if not raw:
            return {"status": "ok"}
        return json.loads(raw.splitlines()[-1])

    stderr_text = (res.stderr or "").strip()
    stdout_text = (res.stdout or "").strip()
    lowered = stderr_text.lower()
    if any(hint in lowered for hint in _SUDO_PROMPT_HINTS):
        raise RootPrivilegeRequiredError(
            f"执行 ResourceHost {action} 需要 root 权限，当前账号未启用免密 sudo。"
            f"请复制执行以下命令后再继续：{manual_cmd}",
            command=manual_cmd,
        )
    for text in (stderr_text, stdout_text):
        for line in reversed(text.splitlines()):
            line = line.strip()
            if line.startswith("{"):
                try:
                    parsed = json.loads(line)
                    if parsed.get("error"):
                        raise RuntimeError(str(parsed["error"]))
                except json.JSONDecodeError:
                    pass
    detail = stderr_text or stdout_text or f"退出码 {res.returncode}"
    raise RuntimeError(f"执行 ResourceHost {action} 失败：{detail}")


def _init_as_root(ctx: SetupContext) -> dict[str, Any]:
    _apply_runtime_env(ctx)
    engine = _migrator_engine(ctx)
    try:
        incarnation = _read_db_incarnation(engine)
        if ctx.hub_incarnation and ctx.hub_incarnation != incarnation:
            raise RuntimeError("传入的数据库安装标识与当前数据库状态不一致。")

        existing = _load_existing_pair(ctx)
        if existing is not None:
            host_cfg, eng_cfg = existing
            pool, runners, disk = _validate_existing_pair(host_cfg, eng_cfg, expected_incarnation=incarnation)
            ledger_state = _ledger_matches(pool, runners)
            if ledger_state is False:
                raise RuntimeError("本地资源账本已存在且与当前 host.json 不一致，请先核对已有账本。")
            if ledger_state is None:
                runner("resource_host").initialize(host_cfg)
            if not _db_registration_matches(engine, pool, runners):
                _register_in_db(engine, host_cfg)
            return {
                "status": "already_initialized",
                "engineering_registry_file": str(ctx.engineering_registry_file),
                "resource_host_config": str(ctx.resource_host_config),
                "storage_id": eng_cfg.storage.storage_id,
                "storage_bytes": disk.backing_file_bytes,
                "pool_id": pool.pool.host_resource_pool_id,
                "runner_ids": list(pool.pool.executor_instance_ids),
                "preview_slots": pool.pool.configured_budget.preview_slots,
                "hub_incarnation": incarnation,
            }

        storage_bytes = ctx.dev_storage_gib * 1024**3
        if storage_bytes > MAX_STORAGE_BYTES:
            raise RuntimeError(
                f"开发盘容量 {ctx.dev_storage_gib} GiB 超过当前单盘契约上限 {MAX_STORAGE_GIB} GiB，"
                f"请将 CLOUDHELM_DEV_STORAGE_GIB 或 --storage-gib 设为 6..{MAX_STORAGE_GIB}。"
            )

        for directory in (ctx.state_dir, ctx.state_dir / "instances", ctx.instance_dir, ctx.run_dir, ctx.log_dir):
            _ensure_owned_private_dir(directory, ctx.runtime_uid, ctx.runtime_gid)

        measurements = measure_host_capacity(ctx.state_dir)
        # 在创建大文件前先校验物理容量与 preview_proxy_cgroup 格式，避免无效建盘
        placeholder_ref = DevelopmentStorageRef(
            storage_id="dev-storage-" + "0" * 32,
            instance_revision="0" * 32,
            purpose="workspace",
        )
        build_host_and_engineering_config(
            instance_name=ctx.instance_name,
            hub_incarnation=incarnation,
            storage_ref=placeholder_ref,
            storage_bytes=storage_bytes,
            measurements=measurements,
            enable_preview_slot=ctx.enable_preview_slot,
            preview_proxy_cgroup=ctx.preview_proxy_cgroup,
        )

        maintenance = runner("development_storage_maintenance")
        created = maintenance.create_instance(storage_bytes, managed_docker=True)
        storage_ref = DevelopmentStorageRef.model_validate(created["references"]["workspace"])
        wrote_eng = False
        wrote_host = False
        try:
            host_cfg, eng_cfg = build_host_and_engineering_config(
                instance_name=ctx.instance_name,
                hub_incarnation=incarnation,
                storage_ref=storage_ref,
                storage_bytes=storage_bytes,
                measurements=measurements,
                enable_preview_slot=ctx.enable_preview_slot,
                preview_proxy_cgroup=ctx.preview_proxy_cgroup,
            )
            _write_owned_private_file(
                ctx.engineering_registry_file,
                eng_cfg.model_dump_json(indent=2) + "\n",
                ctx.runtime_uid,
                ctx.runtime_gid,
            )
            wrote_eng = True
            _write_owned_private_file(
                ctx.resource_host_config,
                host_cfg.model_dump_json(indent=2) + "\n",
                ctx.runtime_uid,
                ctx.runtime_gid,
            )
            wrote_host = True

            pool = host_cfg.registrations[0].pool
            runners = {entry.runner.executor_instance_id: entry.runner for entry in host_cfg.registrations}
            ledger_state = _ledger_matches(pool, runners)
            if ledger_state is False:
                raise RuntimeError("当前宿主机已有其他实例的资源账本，请核对后再初始化。")
            if ledger_state is None:
                runner("resource_host").initialize(host_cfg)
            _register_in_db(engine, host_cfg)
        except BaseException:
            if wrote_eng:
                ctx.engineering_registry_file.unlink(missing_ok=True)
            if wrote_host:
                ctx.resource_host_config.unlink(missing_ok=True)
            try:
                maintenance.change_fixture(storage_ref.storage_id, "remove")
            except Exception:
                pass
            raise

        pool = host_cfg.registrations[0].pool
        return {
            "status": "initialized",
            "engineering_registry_file": str(ctx.engineering_registry_file),
            "resource_host_config": str(ctx.resource_host_config),
            "storage_id": storage_ref.storage_id,
            "storage_bytes": storage_bytes,
            "pool_id": pool.pool.host_resource_pool_id,
            "runner_ids": list(pool.pool.executor_instance_ids),
            "preview_slots": pool.pool.configured_budget.preview_slots,
            "hub_incarnation": incarnation,
        }
    finally:
        engine.dispose()


def init_resource_host(
    cfg: StackConfig,
    *,
    hub_incarnation: str | None = None,
    storage_gib_override: int | None = None,
    enable_preview_slot_override: bool | None = None,
    preview_proxy_cgroup_override: str | None = None,
) -> dict[str, Any]:
    """幂等初始化 L2/L3 开发盘、登记文件、本地账本与 Hub 数据库资源注册。"""
    ctx = context_from_stack(
        cfg,
        hub_incarnation=hub_incarnation,
        storage_gib_override=storage_gib_override,
        enable_preview_slot_override=enable_preview_slot_override,
        preview_proxy_cgroup_override=preview_proxy_cgroup_override,
    )
    if os.geteuid() == 0:
        return _init_as_root(ctx)

    # 非 root 下先做只读快速核对：若登记、账本与数据库均已就绪则直接复用，无需提权
    _apply_runtime_env(ctx)
    existing = _load_existing_pair(ctx)
    if existing is not None:
        engine = _migrator_engine(ctx)
        try:
            incarnation = _read_db_incarnation(engine)
            host_cfg, eng_cfg = existing
            pool, runners, disk = _validate_existing_pair(host_cfg, eng_cfg, expected_incarnation=incarnation)
            ledger_state = _ledger_matches(pool, runners)
            if ledger_state is False:
                raise RuntimeError("本地资源账本已存在且与当前 host.json 不一致，请先核对已有账本。")
            if ledger_state is True and _db_registration_matches(engine, pool, runners):
                return {
                    "status": "already_initialized",
                    "engineering_registry_file": str(ctx.engineering_registry_file),
                    "resource_host_config": str(ctx.resource_host_config),
                    "storage_id": eng_cfg.storage.storage_id,
                    "storage_bytes": disk.backing_file_bytes,
                    "pool_id": pool.pool.host_resource_pool_id,
                    "runner_ids": list(pool.pool.executor_instance_ids),
                    "preview_slots": pool.pool.configured_budget.preview_slots,
                    "hub_incarnation": incarnation,
                }
        finally:
            engine.dispose()

    return _run_privileged(ctx, "init")


def _prepare_storage_ctx(ctx: SetupContext) -> dict[str, Any]:
    _apply_runtime_env(ctx)
    if not ctx.engineering_registry_file.is_file():
        raise RuntimeError(f"找不到工程登记文件：{ctx.engineering_registry_file}，请先初始化 ResourceHost。")
    eng_mod = eng_registry_mod
    storage_mod = dev_storage_mod
    reg = read_registration_file(ctx.engineering_registry_file, eng_mod.EngineeringRegistration)
    ref = reg.storage
    data_dir = storage_mod.storage_root() / ref.storage_id / "data"
    if data_dir.is_mount():
        return {
            "status": "mounted",
            "remounted": False,
            "storage_id": ref.storage_id,
            "data_dir": str(data_dir),
        }
    if os.geteuid() != 0:
        return _run_privileged(ctx, "prepare-storage")

    disk_reg = runner("resource_storage").observe_backing(ref, mounted=False)
    runner("development_storage_maintenance").change_fixture(ref.storage_id, "remount", expected=disk_reg)
    if not data_dir.is_mount():
        raise RuntimeError(f"开发盘重新挂载后未确认就绪：{data_dir}")
    return {
        "status": "mounted",
        "remounted": True,
        "storage_id": ref.storage_id,
        "data_dir": str(data_dir),
    }


def prepare_storage(cfg: StackConfig) -> dict[str, Any]:
    """核对开发盘挂载状态；若主机重启导致卸载则自动重新挂载。"""
    return _prepare_storage_ctx(context_from_stack(cfg))


def _systemd_available() -> bool:
    return Path("/run/systemd/system").is_dir() and shutil.which("systemd-run") is not None


def _systemd_unit_active(unit: str) -> bool:
    if not Path("/run/systemd/system").is_dir() or not shutil.which("systemctl"):
        return False
    return subprocess.run(
        ["systemctl", "is-active", "--quiet", unit],
        capture_output=True, timeout=10, check=False,
    ).returncode == 0


def _systemd_unit_pid(unit: str) -> int | None:
    if not Path("/run/systemd/system").is_dir() or not shutil.which("systemctl"):
        return None
    res = subprocess.run(
        ["systemctl", "show", "-p", "MainPID", "--value", unit],
        capture_output=True, text=True, timeout=10, check=False,
    )
    if res.returncode == 0:
        raw = res.stdout.strip()
        if raw.isdigit() and int(raw) > 0:
            return int(raw)
    return None


def _resource_host_running(ctx: SetupContext) -> bool:
    return (
        socket_reachable(ctx.resource_control_socket)
        or _systemd_unit_active(ctx.systemd_unit)
        or pid_alive(read_pid(ctx.pid_file))
    )


def _read_recorded_revision(ctx: SetupContext) -> dict[str, str] | None:
    if not ctx.revision_file.is_file():
        return None
    try:
        raw = json.loads(ctx.revision_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(raw, dict):
        return None
    business_rev = raw.get("business_revision")
    app_ver = raw.get("application_version")
    if not isinstance(business_rev, str):
        return None
    return {
        "business_revision": business_rev,
        "application_version": app_ver if isinstance(app_ver, str) else "",
    }


def _recorded_revision_stale(ctx: SetupContext) -> bool:
    recorded = _read_recorded_revision(ctx)
    if recorded is None:
        return False
    if recorded["business_revision"] != BUSINESS_REVISION:
        return True
    if recorded["application_version"] and recorded["application_version"] != APPLICATION_VERSION:
        return True
    return False


def _write_recorded_revision(ctx: SetupContext) -> None:
    payload = json.dumps(
        {
            "business_revision": BUSINESS_REVISION,
            "application_version": APPLICATION_VERSION,
        },
        ensure_ascii=False,
        sort_keys=True,
    ) + "\n"
    _write_owned_private_file(ctx.revision_file, payload, ctx.runtime_uid, ctx.runtime_gid)


def _wait_socket_closed(socket_path: str, *, timeout: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not socket_reachable(socket_path):
            return True
        time.sleep(0.15)
    return not socket_reachable(socket_path)


def _assert_stopped_for_restart(ctx: SetupContext, stop_res: dict[str, Any]) -> None:
    if stop_res.get("status") == "external_running" or not _wait_socket_closed(ctx.resource_control_socket):
        raise RuntimeError(
            "检测到需要重启 ResourceHost 以同步当前代码与数据库基线版本，"
            f"但套接字 {ctx.resource_control_socket} 仍由非当前实例托管的外部进程监听，"
            "请先手动停止该旧进程后再重新执行启动。"
        )


def _start_as_root(ctx: SetupContext, *, restart_if_running: bool = False) -> dict[str, Any]:
    _apply_runtime_env(ctx)
    should_restart = restart_if_running or _recorded_revision_stale(ctx)
    restarted = False
    previous_stop: dict[str, Any] | None = None
    if should_restart and _resource_host_running(ctx):
        previous_stop = _stop_as_root(ctx)
        _assert_stopped_for_restart(ctx, previous_stop)
        restarted = True
    elif socket_reachable(ctx.resource_control_socket):
        return {
            "status": "running",
            "already_running": True,
            "restarted": False,
            "socket": ctx.resource_control_socket,
            "unit": ctx.systemd_unit,
            "pid": read_pid(ctx.pid_file) or _systemd_unit_pid(ctx.systemd_unit),
            "log": str(ctx.log_file),
        }
    if not ctx.resource_host_config.is_file():
        raise RuntimeError(f"找不到 ResourceHost 配置文件：{ctx.resource_host_config}，请先执行初始化。")
    worker_url_file = ctx.secrets_dir / "worker_database_url"
    if not worker_url_file.is_file():
        raise RuntimeError(f"缺少 Worker 数据库凭据文件：{worker_url_file}")

    storage_state = _prepare_storage_ctx(ctx)
    for directory in (ctx.state_dir, ctx.state_dir / "instances", ctx.instance_dir, ctx.run_dir, ctx.log_dir):
        _ensure_owned_private_dir(directory, ctx.runtime_uid, ctx.runtime_gid)

    child_env = {
        "PATH": os.environ.get("PATH", "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"),
        "LANG": "C.UTF-8",
        "PYTHONPATH": str(ROOT),
        "CLOUDHELM_STATE_ROOT": str(ctx.state_dir),
        "CLOUDHELM_RUNTIME_UID": str(ctx.runtime_uid),
        "CLOUDHELM_RUNTIME_GID": str(ctx.runtime_gid),
        "CLOUDHELM_RESOURCE_CONTROL_SOCKET": ctx.resource_control_socket,
        "CLOUDHELM_WORKER_DATABASE_URL_FILE": str(worker_url_file),
    }
    child_env.update(_optional_runtime_env(ctx))

    serve_cmd = [
        sys.executable, "-B", "-m", "services.dev-runner.resource_host",
        "serve", "--registration-file", str(ctx.resource_host_config),
    ]

    if _systemd_available():
        subprocess.run(
            ["systemctl", "reset-failed", ctx.systemd_unit],
            capture_output=True, timeout=10, check=False,
        )
        env_prefix = ["/usr/bin/env", *(f"{k}={v}" for k, v in child_env.items())]
        run_cmd = [
            "systemd-run", "--quiet", "--collect",
            f"--unit={ctx.systemd_unit}",
            "--service-type=exec",
            f"--working-directory={ROOT}",
            f"--property=StandardOutput=append:{ctx.log_file}",
            f"--property=StandardError=append:{ctx.log_file}",
            *env_prefix,
            *serve_cmd,
        ]
        res = subprocess.run(run_cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30)
        if res.returncode != 0:
            raise RuntimeError(f"通过 systemd-run 启动 ResourceHost 失败：{(res.stderr or res.stdout).strip()}")
        mode = "systemd"
        pid: int | None = _systemd_unit_pid(ctx.systemd_unit)
    else:
        with ctx.log_file.open("ab") as log_handle:
            proc = subprocess.Popen(
                serve_cmd,
                cwd=ROOT,
                env=child_env,
                stdin=subprocess.DEVNULL,
                stdout=log_handle,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        mode = "daemon"
        pid = proc.pid

    deadline = time.monotonic() + 15.0
    while time.monotonic() < deadline:
        if socket_reachable(ctx.resource_control_socket):
            if mode == "systemd":
                pid = _systemd_unit_pid(ctx.systemd_unit) or pid
            if pid:
                _write_owned_private_file(ctx.pid_file, f"{pid}\n", ctx.runtime_uid, ctx.runtime_gid)
            _write_recorded_revision(ctx)
            out: dict[str, Any] = {
                "status": "running",
                "already_running": False,
                "restarted": restarted,
                "mode": mode,
                "socket": ctx.resource_control_socket,
                "unit": ctx.systemd_unit if mode == "systemd" else None,
                "pid": pid,
                "log": str(ctx.log_file),
                "storage": storage_state,
            }
            if previous_stop is not None:
                out["previous_stop"] = previous_stop
            return out
        if mode == "daemon" and not pid_alive(pid):
            break
        if mode == "systemd" and not _systemd_unit_active(ctx.systemd_unit):
            break
        time.sleep(0.25)

    tail = ""
    if ctx.log_file.is_file():
        lines = ctx.log_file.read_text(encoding="utf-8", errors="replace").splitlines()
        if lines:
            tail = f"（最近日志：{lines[-1][:160]}）"
    raise RuntimeError(f"ResourceHost 未能在超时内监听套接字 {ctx.resource_control_socket}{tail}")


def start_resource_host(cfg: StackConfig, *, restart_if_running: bool = False) -> dict[str, Any]:
    """确保开发盘已挂载并以受管后台进程启动 ResourceHost；按需先停旧进程再按当前代码重启。"""
    ctx = context_from_stack(cfg)
    should_restart = restart_if_running or _recorded_revision_stale(ctx)
    if not should_restart and socket_reachable(ctx.resource_control_socket):
        return {
            "status": "running",
            "already_running": True,
            "restarted": False,
            "socket": ctx.resource_control_socket,
            "unit": ctx.systemd_unit if _systemd_unit_active(ctx.systemd_unit) else None,
            "pid": read_pid(ctx.pid_file) or _systemd_unit_pid(ctx.systemd_unit),
            "log": str(ctx.log_file),
        }
    if os.geteuid() != 0:
        return _run_privileged(ctx, "start", restart_if_running=should_restart)
    if should_restart and _resource_host_running(ctx):
        stop_res = stop_resource_host(cfg)
        _assert_stopped_for_restart(ctx, stop_res)
        started = _start_as_root(ctx, restart_if_running=False)
        started["restarted"] = True
        started["previous_stop"] = stop_res
        return started
    return _start_as_root(ctx, restart_if_running=False)


def _stop_as_root(ctx: SetupContext) -> dict[str, Any]:
    stopped_via: str | None = None
    if _systemd_unit_active(ctx.systemd_unit):
        subprocess.run(["systemctl", "stop", ctx.systemd_unit], capture_output=True, timeout=20, check=False)
        deadline = time.monotonic() + 12.0
        while time.monotonic() < deadline and _systemd_unit_active(ctx.systemd_unit):
            time.sleep(0.2)
        stopped_via = "systemd"

    pid = read_pid(ctx.pid_file)
    if pid_alive(pid):
        try:
            os.kill(int(pid), signal.SIGTERM)
        except ProcessLookupError:
            pass
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline and pid_alive(pid):
            time.sleep(0.2)
        if pid_alive(pid):
            try:
                os.kill(int(pid), signal.SIGKILL)
            except ProcessLookupError:
                pass
        stopped_via = stopped_via or "pid"

    ctx.pid_file.unlink(missing_ok=True)
    ctx.revision_file.unlink(missing_ok=True)
    if stopped_via is None:
        if socket_reachable(ctx.resource_control_socket):
            return {
                "status": "external_running",
                "socket": ctx.resource_control_socket,
                "note": "套接字仍由外部进程监听，未强制中止非当前实例托管的进程。",
            }
        return {"status": "not_running", "socket": ctx.resource_control_socket}

    return {
        "status": "stopped",
        "stopped_via": stopped_via,
        "socket": ctx.resource_control_socket,
        "socket_still_reachable": socket_reachable(ctx.resource_control_socket),
    }


def stop_resource_host(cfg: StackConfig) -> dict[str, Any]:
    """按 PID 或托管 systemd 单元优雅停止 ResourceHost。"""
    ctx = context_from_stack(cfg)
    unit_active = _systemd_unit_active(ctx.systemd_unit)
    pid = read_pid(ctx.pid_file)
    running = unit_active or pid_alive(pid)
    if not running:
        for path in (ctx.pid_file, ctx.revision_file):
            if path.is_file():
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    pass
        if socket_reachable(ctx.resource_control_socket):
            return {
                "status": "external_running",
                "socket": ctx.resource_control_socket,
                "note": "套接字仍由外部进程监听，未强制中止非当前实例托管的进程。",
            }
        return {"status": "not_running", "socket": ctx.resource_control_socket}
    if os.geteuid() != 0:
        return _run_privileged(ctx, "stop")
    return _stop_as_root(ctx)


def _up_as_root(ctx: SetupContext, *, restart_if_running: bool = False) -> dict[str, Any]:
    init_res = _init_as_root(ctx)
    start_res = _start_as_root(ctx, restart_if_running=restart_if_running)
    return {
        "status": "running",
        "init": init_res,
        "service": start_res,
        "socket": ctx.resource_control_socket,
        "engineering_registry_file": str(ctx.engineering_registry_file),
        "resource_host_config": str(ctx.resource_host_config),
    }


def ensure_resource_host_ready(
    cfg: StackConfig,
    *,
    hub_incarnation: str | None = None,
    storage_gib_override: int | None = None,
    enable_preview_slot_override: bool | None = None,
    preview_proxy_cgroup_override: str | None = None,
    restart_if_running: bool = False,
) -> dict[str, Any]:
    """组合执行幂等初始化、挂载核对与启动；非 root 时合并为单次提权。"""
    ctx = context_from_stack(
        cfg,
        hub_incarnation=hub_incarnation,
        storage_gib_override=storage_gib_override,
        enable_preview_slot_override=enable_preview_slot_override,
        preview_proxy_cgroup_override=preview_proxy_cgroup_override,
    )
    should_restart = restart_if_running or _recorded_revision_stale(ctx)
    if os.geteuid() == 0:
        init_res = _init_as_root(ctx)
        start_res = start_resource_host(cfg, restart_if_running=should_restart)
        return {
            "status": "running",
            "init": init_res,
            "service": start_res,
            "socket": ctx.resource_control_socket,
            "engineering_registry_file": str(ctx.engineering_registry_file),
            "resource_host_config": str(ctx.resource_host_config),
        }

    # 非 root 下若已完成初始化、服务已在运行且无需重启，直接返回，零 sudo 调用
    _apply_runtime_env(ctx)
    existing = _load_existing_pair(ctx)
    if not should_restart and existing is not None and socket_reachable(ctx.resource_control_socket):
        engine = _migrator_engine(ctx)
        try:
            incarnation = _read_db_incarnation(engine)
            host_cfg, eng_cfg = existing
            pool, runners, disk = _validate_existing_pair(host_cfg, eng_cfg, expected_incarnation=incarnation)
            if _ledger_matches(pool, runners) is True and _db_registration_matches(engine, pool, runners):
                return {
                    "status": "running",
                    "init": {
                        "status": "already_initialized",
                        "engineering_registry_file": str(ctx.engineering_registry_file),
                        "resource_host_config": str(ctx.resource_host_config),
                        "storage_id": eng_cfg.storage.storage_id,
                        "storage_bytes": disk.backing_file_bytes,
                        "pool_id": pool.pool.host_resource_pool_id,
                        "runner_ids": list(pool.pool.executor_instance_ids),
                        "preview_slots": pool.pool.configured_budget.preview_slots,
                        "hub_incarnation": incarnation,
                    },
                    "service": {
                        "status": "running",
                        "already_running": True,
                        "restarted": False,
                        "socket": ctx.resource_control_socket,
                        "unit": ctx.systemd_unit if _systemd_unit_active(ctx.systemd_unit) else None,
                        "pid": read_pid(ctx.pid_file) or _systemd_unit_pid(ctx.systemd_unit),
                        "log": str(ctx.log_file),
                    },
                    "socket": ctx.resource_control_socket,
                    "engineering_registry_file": str(ctx.engineering_registry_file),
                    "resource_host_config": str(ctx.resource_host_config),
                }
        finally:
            engine.dispose()

    return _run_privileged(ctx, "up", restart_if_running=should_restart)


def resource_host_status(cfg: StackConfig) -> dict[str, Any]:
    """只读检查 ResourceHost 配置、开发盘挂载与服务状态。"""
    ctx = context_from_stack(cfg)
    _apply_runtime_env(ctx)
    eng_exists = ctx.engineering_registry_file.is_file()
    host_exists = ctx.resource_host_config.is_file()
    storage_id: str | None = None
    storage_mounted: bool | None = None
    if eng_exists:
        try:
            eng_mod = eng_registry_mod
            storage_mod = dev_storage_mod
            reg = read_registration_file(ctx.engineering_registry_file, eng_mod.EngineeringRegistration)
            storage_id = reg.storage.storage_id
            storage_mounted = (storage_mod.storage_root() / storage_id / "data").is_mount()
        except Exception:
            storage_id = None
            storage_mounted = None
    pid = read_pid(ctx.pid_file) or _systemd_unit_pid(ctx.systemd_unit)
    recorded_rev = _read_recorded_revision(ctx)
    return {
        "socket": ctx.resource_control_socket,
        "reachable": socket_reachable(ctx.resource_control_socket),
        "auto_manage": cfg.resource_host_auto_manage,
        "engineering_registry_file": str(ctx.engineering_registry_file),
        "engineering_registry_exists": eng_exists,
        "resource_host_config": str(ctx.resource_host_config),
        "resource_host_config_exists": host_exists,
        "storage_id": storage_id,
        "storage_mounted": storage_mounted,
        "unit": ctx.systemd_unit,
        "unit_active": _systemd_unit_active(ctx.systemd_unit),
        "pid": pid,
        "pid_alive": pid_alive(pid),
        "recorded_business_revision": recorded_rev["business_revision"] if recorded_rev else None,
        "revision_stale": _recorded_revision_stale(ctx),
    }


def _main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="CloudHelm ResourceHost 内部维护入口")
    parser.add_argument("action", choices=("init", "prepare-storage", "start", "stop", "up", "status"))
    parser.add_argument("--config-json", type=Path, required=True, help="运行栈生成的非机密配置描述 JSON")
    parser.add_argument(
        "--restart-if-running",
        action="store_true",
        default=False,
        help="若 ResourceHost 已在运行则先停止旧进程，再按当前代码重新启动",
    )
    args = parser.parse_args(argv)
    try:
        if not args.config_json.is_file():
            raise RuntimeError(f"找不到配置描述文件：{args.config_json}")
        info = args.config_json.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077:
            raise RuntimeError(f"配置描述文件权限必须为 0600：{args.config_json}")
        ctx = SetupContext.from_dict(json.loads(args.config_json.read_text(encoding="utf-8")))
        _apply_runtime_env(ctx)
        if args.action == "status":
            eng_exists = ctx.engineering_registry_file.is_file()
            host_exists = ctx.resource_host_config.is_file()
            out: dict[str, Any] = {
                "socket": ctx.resource_control_socket,
                "reachable": socket_reachable(ctx.resource_control_socket),
                "engineering_registry_file": str(ctx.engineering_registry_file),
                "engineering_registry_exists": eng_exists,
                "resource_host_config": str(ctx.resource_host_config),
                "resource_host_config_exists": host_exists,
                "unit": ctx.systemd_unit,
                "unit_active": _systemd_unit_active(ctx.systemd_unit),
                "pid": read_pid(ctx.pid_file) or _systemd_unit_pid(ctx.systemd_unit),
            }
        else:
            if os.geteuid() != 0:
                raise RuntimeError("当前维护子命令需要 root 权限执行。")
            if args.action == "init":
                out = _init_as_root(ctx)
            elif args.action == "prepare-storage":
                out = _prepare_storage_ctx(ctx)
            elif args.action == "start":
                out = _start_as_root(ctx, restart_if_running=args.restart_if_running)
            elif args.action == "stop":
                out = _stop_as_root(ctx)
            else:
                out = _up_as_root(ctx, restart_if_running=args.restart_if_running)
        print(json.dumps(out, ensure_ascii=False), flush=True)
        return 0
    except Exception as exc:
        print(json.dumps({"status": "failed", "error": str(exc)}, ensure_ascii=False), file=sys.stderr, flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(_main())
