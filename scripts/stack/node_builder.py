"""在 L3 目标机初始化构建盘、核对构建镜像并按原预留回收。"""

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import traceback
from uuid import uuid4

from modules.execution.docker_endpoint import use_socket
from modules.platform_paths import observed_host_id
from packages.contracts.execution.protocol import LIFECYCLE_PROTOCOL, ReserveResourcesRequest, STORAGE_BACKEND
from packages.contracts.execution.resources import ResourceVector
from packages.contracts.execution.storage import DevelopmentStorageRef
from packages.contracts.nodes.runner_channel import RunnerBinding
from scripts.stack.runtime_io import runner

ROOT = Path.cwd()
TOOLS = ROOT.parent
HOST = runner("resource_host")
MAINTENANCE = runner("development_storage_maintenance")


def _state() -> Path:
    return Path(os.environ["CLOUDHELM_STATE_ROOT"])


def _uid() -> int:
    return int(os.environ["CLOUDHELM_RUNTIME_UID"])


def failure(error):
    code = getattr(error, "code", None) or getattr(error, "category", None)
    if not code and (isinstance(error, (ValueError, AssertionError))
                     or type(error).__name__ == "DevelopmentStorageError"):
        code = str(error)
    print("失败", type(error).__name__, code if re.fullmatch(r"[a-z0-9_]{1,100}", str(code)) else "")
    for frame in traceback.extract_tb(error.__traceback__)[-12:]:
        print(Path(frame.filename).name, frame.lineno, frame.name)


def registration(install, ref, backing, *, prefix="p4", capacity_before=None, archive_store_id=None,
                 target_capacity=None):
    from packages.contracts.execution.resources import HostResourcePool, vector_sum
    from packages.contracts.execution.protocol import DEVELOPMENT_BACKEND, PoolRegistration, RunnerRegistration
    dev = runner("resource_development")
    budget = vector_sum((ResourceVector(disk_bytes=backing), dev.ENVELOPE))
    mem = next(line for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines()
               if line.startswith("MemAvailable:"))
    remaining = (min(shutil.disk_usage("/mnt/c").free, shutil.disk_usage(Path.cwd()).free)
                 if capacity_before is None else capacity_before)
    threads = int(Path("/proc/sys/kernel/threads-max").read_text(encoding="utf-8"))
    threads -= int(Path("/proc/loadavg").read_text(encoding="utf-8").split()[3].split("/")[1])
    measured = ResourceVector(memory_mib=int(mem.split()[1]) // 1024 - 128,
        cpu_millicores=len(os.sched_getaffinity(0)) * 1000, pids=threads,
        disk_bytes=remaining - 1024**3, heavy_slots=1)
    assert all(getattr(measured, key) >= getattr(budget, key) for key in ResourceVector.model_fields)
    if target_capacity is not None:
        # 目标安装与构建共享宿主。配置额度包含两者，实际申请仍受实测容量和各自上限约束。
        budget = vector_sum((budget, target_capacity.model_copy(update={"heavy_slots": 0, "preview_slots": 0})))
    identity = dict(host_resource_pool_id=prefix + "-pool", physical_host_id=runner("resource_ledger").observed_host_id())
    binding = dict(hub_incarnation=install, resource_generation=1)
    evidence = prefix + "-measurement"
    store_id, runner_id, owner = prefix + "-storage", prefix + "-builder", prefix + "-volume"
    pool = PoolRegistration(**binding, pool=HostResourcePool(**identity, capacity_revision=1,
        executor_instance_ids=[store_id, runner_id], configured_budget=budget,
        measured_allocatable_capacity=measured, unknown_occupancy_upper_bound=ResourceVector(),
        host_identity_evidence_ref=evidence, capacity_evidence_ref=evidence, group_limits_evidence_ref=evidence))
    common = dict(**identity, **binding, protocol_revision=LIFECYCLE_PROTOCOL, cpu_period_us=100000,
                  capability_evidence_ref=evidence, storage=ref)
    storage = RunnerRegistration(**common, executor_instance_id=store_id, backend=STORAGE_BACKEND,
        maximum=ResourceVector(disk_bytes=backing), recipe_digest=runner("resource_storage").storage_recipe(ref))
    builder = RunnerRegistration(**common, executor_instance_id=runner_id, backend=DEVELOPMENT_BACKEND,
        maximum=dev.ENVELOPE, recipe_digest=dev.development_recipe(ref, owner),
        storage_owner_reservation_id=owner, archive_store_id=archive_store_id)
    host = runner("resource_host").HostConfiguration(registrations=[
        dict(pool=pool, runner=storage), dict(pool=pool, runner=builder)])
    reg_mod = runner("engineering_registry")
    engineering = reg_mod.EngineeringRegistration(
        schema_revision=reg_mod.ENGINEERING_REGISTRATION_SCHEMA, storage=ref, resource_runner_id=runner_id,
        storage_runner_id=store_id, storage_owner_reservation_id=owner)
    return host, engineering


def initialize(installation, prefix, expected_host, target_capacity):
    if observed_host_id() != expected_host:
        raise ValueError("target_build_host_mismatch")
    capacity = ResourceVector.model_validate_json(target_capacity)
    state, uid = _state(), _uid()
    state.mkdir(mode=0o700)
    os.chown(state, uid, uid)
    size = 9 * 1024**3
    # 注册容量包含马上要划给本池的整块盘。建盘后再测会把这 9 GiB 扣两次。
    capacity_before = shutil.disk_usage(state).free
    disk = MAINTENANCE.create_instance(size, managed_docker=True)
    reference = DevelopmentStorageRef.model_validate(disk["references"]["workspace"])
    try:
        host, _ = registration(installation, reference, size, prefix=prefix, capacity_before=capacity_before,
                               archive_store_id="archive-" + uuid4().hex, target_capacity=capacity)
        HOST.initialize(host)
        body = host.model_dump_json()
        (ROOT / "host.json").write_text(body, encoding="utf-8")
        (state / "host.json").write_text(body, encoding="utf-8")
        os.chown(state / "host.json", uid, uid)
        print(body)
    except BaseException:
        MAINTENANCE.change_fixture(reference.storage_id, "remove")
        raise


def binding(executor):
    return RunnerBinding(executor_instance_id=executor.registration.executor_instance_id,
                         resource_generation=executor.registration.resource_generation)


def warm_images(socket):
    tool = runner("toolchain")
    buildkit_ref = tool.TOOLCHAIN_TAG + "@" + tool.TOOLCHAIN_DIGEST
    ctr = [TOOLS / "bin/ctr", "-a", socket.parent / "containerd.sock", "-n", "cloudhelm-development"]
    archive = TOOLS / "bases.tar"
    cached = archive.exists()
    if cached:
        subprocess.run([*ctr, "images", "import", "--no-unpack", "--digests", archive],
                       stdout=subprocess.DEVNULL, check=True)
    with use_socket(socket), TemporaryDirectory(dir=_state()) as work:
        client = tool.DockerClient.create(Path(work))
        if not cached:
            print("节点下载构建工具镜像", buildkit_ref.partition("@")[0], flush=True)
            client.run("pull", "--platform=linux/amd64", buildkit_ref, timeout=240)
        observed = client.run("image", "inspect", "--format", "{{.Id}}", buildkit_ref)
        assert observed.stdout.strip() == tool.TOOLCHAIN_DIGEST, "seed_image_missing"
    if not cached:
        image = "docker.io/moby/buildkit@" + tool.TOOLCHAIN_DIGEST
        stage = archive.with_suffix(".part")
        subprocess.run([*ctr, "images", "export", "--platform", "linux/amd64", stage, image], check=True)
        stage.rename(archive)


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
    state = _state()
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
        # 准备依赖或加载制品时失败，原因只保存在本次构建的 result.json 中。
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
    # 进程全部停止后才能回收工作盘，顺序与 Runner 的名字无关。
    for receipt in sorted(records, key=lambda item: item.identity.executor_instance_id == owner_id):
        key = receipt.identity.reservation_id
        if receipt.state in {"closed_unstarted", "unknown"}:
            reasons = ("local_admission_rejected", "start_gate_closed", "start_unconfirmed",
                       "observation_unconfirmed", "stop_unconfirmed")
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
        MAINTENANCE.change_fixture(storage_id, "remove")


def main():
    os.umask(0o077)
    action = sys.argv[1]
    if action == "init":
        return initialize(*sys.argv[2:])
    if action == "seeds":
        print("通用在线缓存构建已停用离线种子预热，无需执行 seeds 准备。")
        return
    host = HOST.read_registration_file(ROOT / "host.json", HOST.HostConfiguration)
    runners = HOST.local_runners(host)
    url = os.environ.get("CLOUDHELM_RUNNER_HUB_URL", "https://127.0.0.1:58088")
    hub = runner("runner_hub_channel").HubChannel(url, ROOT / "credential",
                                                  verify=str(ROOT / "ca.crt"))
    try:
        with HOST._host_lock():
            {"warm": warm, "clean": cleanup}[action](runners, hub)
    finally:
        hub.close()


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        failure(error)
        sys.exit(1)
