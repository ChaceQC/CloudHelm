"""在 P4 节点复用或下载公开依赖，启动独立 Runner，结束后按原预留回收。"""

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from uuid import uuid4

from modules.execution.docker_endpoint import use_socket
from modules.platform_paths import observed_host_id
from packages.contracts.p0.resource_contracts import ResourceVector
from packages.contracts.p1.development_storage import DevelopmentStorageRef
from packages.contracts.p1.resource_protocol import STORAGE_BACKEND, ReserveResourcesRequest
from packages.contracts.p1.runner_channel import RunnerBinding
from scripts.p4_release_host import failure, registration, runner

ROOT = Path.cwd()
TOOLS = ROOT.parent
STATE = Path(os.environ["CLOUDHELM_STATE_ROOT"])
UID = int(os.environ["CLOUDHELM_RUNTIME_UID"])
HOST = runner("resource_host")
MAINTENANCE = runner("development_storage_maintenance")


def initialize(installation, prefix, expected_host, target_capacity):
    if observed_host_id() != expected_host:
        raise ValueError("target_build_host_mismatch")
    capacity = ResourceVector.model_validate_json(target_capacity)
    STATE.mkdir(mode=0o700)
    os.chown(STATE, UID, UID)
    size = 9 * 1024**3
    # 注册容量包含马上要划给本池的整块盘。建盘后再测会把这 9 GiB 扣两次。
    capacity_before = shutil.disk_usage(STATE).free
    disk = MAINTENANCE.create_instance(size, managed_docker=True)
    reference = DevelopmentStorageRef.model_validate(disk["references"]["workspace"])
    try:
        host, _ = registration(installation, reference, size, prefix=prefix, capacity_before=capacity_before,
                               archive_store_id="archive-" + uuid4().hex, target_capacity=capacity)
        HOST.initialize(host)
        body = host.model_dump_json()
        (ROOT / "host.json").write_text(body, encoding="utf-8")
        (STATE / "host.json").write_text(body, encoding="utf-8")
        os.chown(STATE / "host.json", UID, UID)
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
    with use_socket(socket), TemporaryDirectory(dir=STATE) as work:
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


def warm(runners, hub, *, site=False):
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
    if site:
        from scripts.static_site.node import warm_site

        warm_site(TOOLS, STATE, socket, UID)
        assert hub.receipt(ref, executor.stop(key)).state == "released"
        print("站点构建环境已核对 BuildKit 并释放预热资源")
        return
    warm_images(socket)
    stopped = executor.stop(key)
    assert hub.receipt(ref, stopped).state == "released"
    print("目标机专用引擎已核对 BuildKit，预热资源已释放")


def cleanup(runners, hub):
    owner, = (entry for entry in runners.values() if entry.registration.backend == STORAGE_BACKEND)
    owner_id = owner.registration.executor_instance_id
    storage_id = owner.registration.storage.storage_id
    archive = STATE / "development-storage" / storage_id / "data/archive"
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
    if (STATE / "development-storage" / storage_id).exists():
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
            if action == "warm-site":
                warm(runners, hub, site=True)
            else:
                {"warm": warm, "clean": cleanup}[action](runners, hub)
    finally:
        hub.close()


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        failure(error)
        sys.exit(1)
