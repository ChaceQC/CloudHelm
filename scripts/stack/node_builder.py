"""在目标节点初始化构建盘、核对构建镜像并按原预留回收。"""

from __future__ import annotations

from collections.abc import Mapping
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import traceback
from uuid import uuid4

from modules.builds import toolchain as toolchain_mod
from modules.execution import engineering_registry as eng_reg_mod
from modules.execution.docker_endpoint import use_socket
from modules.platform_paths import observed_host_id
from packages.contracts.execution.protocol import (
    LIFECYCLE_PROTOCOL,
    PoolRegistration,
    ReserveResourcesRequest,
    STORAGE_BACKEND,
)
from packages.contracts.execution.resources import ResourceVector, vector_max, verified_host_capacity
from packages.contracts.execution.storage import DevelopmentStorageRef, MAX_STORAGE_BYTES, MIN_STORAGE_BYTES
from packages.contracts.nodes.runner_channel import RunnerBinding
from packages.contracts.releases.build_requests import BuildPlatform
from scripts.stack.node_tools import (
    parse_int_range,
    validate_https_url,
    validate_runner_name,
    validate_safe_linux_path,
    validate_service_id,
)
from scripts.stack.runtime_io import runner

MIB = 1024**2
DEFAULT_STORAGE_BYTES = 9 * 1024**3
MAX_BUILDER_STORAGE_BYTES = MAX_STORAGE_BYTES


def detect_build_platform(machine: str | None = None) -> BuildPlatform:
    """根据当前宿主机架构映射受支持的构建平台（linux/amd64 或 linux/arm64）。"""
    arch = (platform.machine() if machine is None else machine).strip().lower()
    if arch in {"x86_64", "amd64"}:
        return "linux/amd64"
    if arch in {"aarch64", "arm64"}:
        return "linux/arm64"
    raise ValueError(f"不支持的宿主机架构：{arch or 'unknown'}（仅支持 linux/amd64 与 linux/arm64）。")


def _host_module():
    return runner("resource_host")


def _maintenance_module():
    return runner("development_storage_maintenance")


def resolve_state_root(environ: Mapping[str, str] | None = None) -> Path:
    env = os.environ if environ is None else environ
    raw = env.get("CLOUDHELM_STATE_ROOT", "")
    if not raw:
        raise ValueError("请先设置环境变量 CLOUDHELM_STATE_ROOT。")
    return Path(validate_safe_linux_path(raw, label="状态根目录"))


def resolve_tools_dir(*, cwd: Path | None = None, environ: Mapping[str, str] | None = None) -> Path:
    env = os.environ if environ is None else environ
    base = Path.cwd() if cwd is None else cwd
    raw = env.get("CLOUDHELM_NODE_TOOLS_DIR") or str(base.parent)
    return Path(validate_safe_linux_path(raw, label="Runner 工具目录"))


def resolve_runtime_owner(environ: Mapping[str, str] | None = None) -> tuple[int, int]:
    env = os.environ if environ is None else environ
    raw_uid = env.get("CLOUDHELM_RUNTIME_UID", "")
    raw_gid = env.get("CLOUDHELM_RUNTIME_GID", "")
    if not raw_uid:
        raise ValueError("请先设置环境变量 CLOUDHELM_RUNTIME_UID。")
    if not raw_gid:
        raise ValueError("请先设置环境变量 CLOUDHELM_RUNTIME_GID。")
    return (
        validate_service_id(raw_uid, label="CLOUDHELM_RUNTIME_UID"),
        validate_service_id(raw_gid, label="CLOUDHELM_RUNTIME_GID"),
    )


def resolve_hub_url(environ: Mapping[str, str] | None = None) -> str:
    env = os.environ if environ is None else environ
    raw = env.get("CLOUDHELM_RUNNER_HUB_URL", "")
    if not raw:
        raise ValueError("请先设置环境变量 CLOUDHELM_RUNNER_HUB_URL（须为 https:// 开头的 Hub 地址）。")
    return validate_https_url(raw, label="CLOUDHELM_RUNNER_HUB_URL")


def parse_storage_bytes(raw: int | str | None = None) -> int:
    if raw is None:
        return DEFAULT_STORAGE_BYTES
    size = parse_int_range(raw, label="构建盘字节数", low=MIN_STORAGE_BYTES, high=MAX_BUILDER_STORAGE_BYTES)
    if size % MIB != 0:
        raise ValueError("构建盘字节数必须是 1 MiB 的整数倍。")
    return size


def _measure_available_disk(target: Path | None = None) -> int:
    probe = target
    if probe is None:
        raw_state = os.environ.get("CLOUDHELM_STATE_ROOT", "")
        probe = Path(validate_safe_linux_path(raw_state, label="状态根目录")) if raw_state else Path.cwd()
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    return shutil.disk_usage(probe).free


def _ensure_parent_dirs(path: Path) -> None:
    missing: list[Path] = []
    current = path.parent
    while not current.exists() and current != current.parent:
        missing.append(current)
        current = current.parent
    for directory in reversed(missing):
        directory.mkdir(mode=0o755)
        os.chmod(directory, 0o755)


def failure(error):
    code = getattr(error, "code", None) or getattr(error, "category", None)
    if not code and (isinstance(error, (ValueError, AssertionError))
                     or type(error).__name__ == "DevelopmentStorageError"):
        code = str(error)
    print("失败", type(error).__name__, code if re.fullmatch(r"[a-z0-9_]{1,100}", str(code)) else "")
    for frame in traceback.extract_tb(error.__traceback__)[-12:]:
        print(Path(frame.filename).name, frame.lineno, frame.name)


def _measure_host_capacity(remaining: int) -> ResourceVector:
    mem = next(
        line for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines()
        if line.startswith("MemAvailable:")
    )
    threads = int(Path("/proc/sys/kernel/threads-max").read_text(encoding="utf-8"))
    threads -= int(Path("/proc/loadavg").read_text(encoding="utf-8").split()[3].split("/")[1])
    return ResourceVector(
        memory_mib=int(mem.split()[1]) // 1024 - 128,
        cpu_millicores=len(os.sched_getaffinity(0)) * 1000,
        pids=threads,
        disk_bytes=remaining - 1024**3,
        heavy_slots=1,
    )


def registration(
    install,
    ref,
    backing,
    *,
    prefix: str = "runner",
    capacity_before: int | None = None,
    archive_store_id: str | None = None,
    target_capacity=None,
    existing_pool: PoolRegistration | None = None,
):
    from packages.contracts.execution.protocol import DEVELOPMENT_BACKEND, RunnerRegistration
    from packages.contracts.execution.resources import HostResourcePool, vector_sum

    dev = runner("resource_development")
    build_budget = vector_sum((ResourceVector(disk_bytes=backing), dev.ENVELOPE))
    measured = _measure_host_capacity(_measure_available_disk() if capacity_before is None else capacity_before)
    if any(getattr(measured, key) < getattr(build_budget, key) for key in ResourceVector.model_fields):
        raise ValueError("resource_host_capacity_insufficient")
    budget = build_budget
    if target_capacity is not None:
        # 目标安装与构建共享宿主。配置额度包含两者，实际申请仍受实测容量和各自上限约束。
        budget = vector_sum((budget, target_capacity.model_copy(update={"heavy_slots": 0, "preview_slots": 0})))
    physical_host_id = runner("resource_ledger").observed_host_id()
    if existing_pool is not None:
        if existing_pool.hub_incarnation != install or existing_pool.pool.physical_host_id != physical_host_id:
            raise ValueError("existing_pool_host_or_incarnation_mismatch")
        existing_effective = verified_host_capacity(existing_pool.pool)
        budget = vector_max(existing_pool.pool.configured_budget, budget)
        unknown_bound = existing_pool.pool.unknown_occupancy_upper_bound or ResourceVector()
        pool_id = existing_pool.pool.host_resource_pool_id
        capacity_revision = existing_pool.pool.capacity_revision + 1
        resource_generation = existing_pool.resource_generation
    else:
        existing_effective = None
        unknown_bound = ResourceVector()
        pool_id = prefix + "-pool"
        capacity_revision = 1
        resource_generation = 1
    identity = dict(host_resource_pool_id=pool_id, physical_host_id=physical_host_id)
    binding = dict(hub_incarnation=install, resource_generation=resource_generation)
    evidence = prefix + "-measurement"
    store_id, runner_id, owner = prefix + "-storage", prefix + "-builder", prefix + "-volume"
    host_pool = HostResourcePool(
        **identity, capacity_revision=capacity_revision, executor_instance_ids=[store_id, runner_id],
        configured_budget=budget, measured_allocatable_capacity=measured,
        unknown_occupancy_upper_bound=unknown_bound,
        host_identity_evidence_ref=evidence, capacity_evidence_ref=evidence, group_limits_evidence_ref=evidence,
    )
    if existing_effective is not None:
        upgraded_effective = verified_host_capacity(host_pool)
        if any(getattr(upgraded_effective, key) < getattr(existing_effective, key)
               for key in ResourceVector.model_fields):
            raise ValueError("resource_pool_capacity_downgrade_rejected")
    pool = PoolRegistration(**binding, pool=host_pool)
    common = dict(
        **identity, **binding, protocol_revision=LIFECYCLE_PROTOCOL, cpu_period_us=100000,
        platform=detect_build_platform(), capability_evidence_ref=evidence, storage=ref,
    )
    storage = RunnerRegistration(
        **common, executor_instance_id=store_id, backend=STORAGE_BACKEND,
        maximum=ResourceVector(disk_bytes=backing), recipe_digest=runner("resource_storage").storage_recipe(ref),
    )
    builder = RunnerRegistration(
        **common, executor_instance_id=runner_id, backend=DEVELOPMENT_BACKEND,
        maximum=dev.ENVELOPE, recipe_digest=dev.development_recipe(ref, owner),
        storage_owner_reservation_id=owner, archive_store_id=archive_store_id,
    )
    host = _host_module().HostConfiguration(registrations=[dict(pool=pool, runner=storage), dict(pool=pool, runner=builder)])
    engineering = eng_reg_mod.EngineeringRegistration(
        schema_revision=eng_reg_mod.ENGINEERING_REGISTRATION_SCHEMA, storage=ref, resource_runner_id=runner_id,
        storage_runner_id=store_id, storage_owner_reservation_id=owner,
    )
    return host, engineering


def initialize(installation, prefix, expected_host, target_capacity, storage_bytes=None, existing_pool_json=None):
    if observed_host_id() != expected_host:
        raise ValueError("target_build_host_mismatch")
    runner_prefix = validate_runner_name(prefix, label="Runner 名称前缀")
    size = parse_storage_bytes(storage_bytes)
    capacity = ResourceVector.model_validate_json(target_capacity)
    existing_pool = None
    if existing_pool_json:
        existing_pool = PoolRegistration.model_validate_json(existing_pool_json)
        if existing_pool.pool.physical_host_id != expected_host or existing_pool.hub_incarnation != installation:
            raise ValueError("existing_pool_host_or_incarnation_mismatch")
    state = resolve_state_root()
    uid, gid = resolve_runtime_owner()
    _ensure_parent_dirs(state)
    state.mkdir(mode=0o700)
    os.chown(state, uid, gid)
    # 注册容量包含马上要划给本池的整块盘，建盘前先测剩余空间避免重复扣除。
    capacity_before = shutil.disk_usage(state).free
    maintenance = _maintenance_module()
    disk = maintenance.create_instance(size, managed_docker=True)
    reference = DevelopmentStorageRef.model_validate(disk["references"]["workspace"])
    root = Path.cwd()
    try:
        host, _ = registration(
            installation, reference, size, prefix=runner_prefix,
            capacity_before=capacity_before, archive_store_id="archive-" + uuid4().hex,
            target_capacity=capacity, existing_pool=existing_pool,
        )
        _host_module().initialize(host)
        body = host.model_dump_json()
        (root / "host.json").write_text(body, encoding="utf-8")
        (state / "host.json").write_text(body, encoding="utf-8")
        os.chown(state / "host.json", uid, gid)
        print(body)
    except BaseException:
        maintenance.change_fixture(reference.storage_id, "remove")
        raise


def binding(executor):
    return RunnerBinding(
        executor_instance_id=executor.registration.executor_instance_id,
        resource_generation=executor.registration.resource_generation,
    )


def warm_images(socket):
    tool = toolchain_mod
    tools_dir = resolve_tools_dir()
    build_platform = detect_build_platform()
    buildkit_ref = tool.TOOLCHAIN_TAG + "@" + tool.TOOLCHAIN_DIGEST
    ctr = [tools_dir / "bin/ctr", "-a", socket.parent / "containerd.sock", "-n", "cloudhelm-development"]
    archive = tools_dir / "bases.tar"
    cached = archive.exists()
    if cached:
        subprocess.run([*ctr, "images", "import", "--no-unpack", "--digests", archive], stdout=subprocess.DEVNULL, check=True)
    with use_socket(socket), TemporaryDirectory(dir=resolve_state_root()) as work:
        client = tool.DockerClient.create(Path(work))
        if not cached:
            print("节点下载构建工具镜像", buildkit_ref.partition("@")[0], flush=True)
            client.run("pull", f"--platform={build_platform}", buildkit_ref, timeout=240)
        observed = client.run("image", "inspect", "--format", "{{.Id}}", buildkit_ref)
        assert observed.stdout.strip() == tool.TOOLCHAIN_DIGEST, "seed_image_missing"
    if not cached:
        image = "docker.io/moby/buildkit@" + tool.TOOLCHAIN_DIGEST
        partial = archive.with_suffix(".part")
        subprocess.run([*ctr, "images", "export", "--platform", build_platform, partial, image], check=True)
        partial.rename(archive)


def warm(runners, hub):
    requests = [ReserveResourcesRequest.model_validate(item) for item in json.load(sys.stdin)]
    for job in requests:
        identity = job.resources.identity
        executor = runners[identity.executor_instance_id]
        key = identity.reservation_id
        ref = binding(executor)
        accepted = executor.accept(job.resources, backend=job.backend)
        hub.receipt(ref, accepted)
        assert accepted.state == "accepted", accepted.state
        started = executor.start(key, lambda: hub.gate(ref, key))
        hub.receipt(ref, started)
        assert started.state == "running", started.state
    socket = executor.boundary.socket(job.resources)
    warm_images(socket)
    stopped = executor.stop(key)
    assert hub.receipt(ref, stopped).state == "released"
    print("目标机专用引擎已核对 BuildKit，预热资源已释放")


def cleanup(runners, hub):
    state = resolve_state_root()
    owner, = (entry for entry in runners.values() if entry.registration.backend == STORAGE_BACKEND)
    owner_id = owner.registration.executor_instance_id
    storage_id = owner.registration.storage.storage_id
    archive = state / "development-storage" / storage_id / "data/archive"
    for result in (archive / "build-operations").glob("*/*.json"):
        if result.stem in {"intent", "observation", "resource"}:
            continue
        report = json.loads(result.read_bytes())
        if not isinstance(report, dict):
            continue
        if result.stem == "result":
            codes = [report["failure"]] if report.get("failure") else []
        elif isinstance(report.get("failures"), list):
            codes = [error["category"] for error in report["failures"] if isinstance(error, dict) and "category" in error]
        else:
            continue
        for code in codes:
            category = code if re.fullmatch(r"[a-zA-Z0-9_]{1,100}", code) else "unclassified"
            print("构建失败分类", "build-operation-" + result.parent.name, result.name, category)
    with owner.ledger.locked() as db:
        records = [receipt for _, receipt in owner.ledger.records(db)]
    for receipt in sorted(records, key=lambda item: item.identity.executor_instance_id == owner_id):
        key = receipt.identity.reservation_id
        if receipt.state in {"closed_unstarted", "unknown"}:
            reasons = (
                "local_admission_rejected", "start_gate_closed", "start_unconfirmed",
                "observation_unconfirmed", "stop_unconfirmed",
            )
            print("节点资源异常", receipt.identity.operation_id, key, receipt.state,
                  *(reason for reason in reasons if receipt.evidence.get(reason) is True))
        executor = runners[receipt.identity.executor_instance_id]
        stopped = executor.stop(key)
        allocation = hub.receipt(binding(executor), stopped)
        if executor is owner and allocation.state == "releasing":
            removed = runner("resource_storage").remove_stopped_storage(executor, key)
            allocation = hub.receipt(binding(executor), removed)
        assert allocation.state == "released", "resource_stop_unconfirmed"
        print("节点释放", key, allocation.state)
    if (state / "development-storage" / storage_id).exists():
        assert not any(item.process_binding and item.identity.executor_instance_id == owner_id for item in records)
        _maintenance_module().change_fixture(storage_id, "remove")


def main():
    os.umask(0o077)
    if len(sys.argv) < 2:
        raise ValueError("请指定要执行的操作：init、warm、clean 或 seeds。")
    action = sys.argv[1]
    if action == "init":
        if len(sys.argv) not in {6, 7, 8}:
            raise ValueError(
                "init 需要 4 到 6 个参数：installation prefix expected_host target_capacity "
                "[storage_bytes] [existing_pool_json]。"
            )
        return initialize(*sys.argv[2:])
    if action == "seeds":
        print("通用在线缓存构建已停用离线种子预热，无需执行 seeds 准备。")
        return
    if action not in {"warm", "clean"}:
        raise ValueError(f"不支持的操作：{action}")
    root = Path.cwd()
    host_mod = _host_module()
    host = host_mod.read_registration_file(root / "host.json", host_mod.HostConfiguration)
    runners = host_mod.local_runners(host)
    url = resolve_hub_url()
    hub = runner("runner_hub_channel").HubChannel(url, root / "credential", verify=str(root / "ca.crt"))
    try:
        with host_mod._host_lock():
            {"warm": warm, "clean": cleanup}[action](runners, hub)
    finally:
        hub.close()


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        failure(error)
        sys.exit(1)
