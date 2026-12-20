"""在 P4 临时节点安装独立 Runner、导入公开依赖，结束后按原预留回收。"""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

from packages.contracts.p1.development_storage import DevelopmentStorageRef
from packages.contracts.p1.resource_protocol import ReserveResourcesRequest
from packages.contracts.p1.runner_channel import RunnerBinding
from scripts.p4_release_host import failure, registration, runner

ROOT = Path.cwd()
TOOLS = ROOT.parent
STATE = Path(os.environ["CLOUDHELM_STATE_ROOT"])
UID = int(os.environ["CLOUDHELM_RUNTIME_UID"])
HOST = runner("resource_host")
MAINTENANCE = runner("development_storage_maintenance")


def initialize(installation):
    STATE.mkdir(mode=0o700)
    os.chown(STATE, UID, UID)
    for folder in ("engineering-seeds", "python-dependency-seeds"):
        target = STATE / folder
        shutil.copytree(TOOLS / "seeds" / folder, target)
        for item in [target, *target.rglob("*")]:
            os.chown(item, UID, UID)
    size = 9 * 1024**3
    # 注册容量包含马上要划给本池的整块盘。建盘后再测会把这 9 GiB 扣两次。
    capacity_before = shutil.disk_usage(STATE).free
    disk = MAINTENANCE.create_instance(size, managed_docker=True)
    reference = DevelopmentStorageRef.model_validate(disk["references"]["workspace"])
    try:
        host, _ = registration(installation, reference, size, prefix="p4-node", capacity_before=capacity_before)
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
    subprocess.run([TOOLS / "bin/ctr", "-a", socket.parent / "containerd.sock", "-n", "cloudhelm-development",
                    "images", "import", "--no-unpack", "--digests", TOOLS / "bases.tar"],
                   stdout=subprocess.DEVNULL, check=True)
    from packages.contracts.p1.development_environment import POSTGRES_REFERENCE
    tool = runner("toolchain")
    for image in (runner("offline_images").SOURCE_REFERENCE, POSTGRES_REFERENCE,
                  tool.TOOLCHAIN_TAG + "@" + tool.TOOLCHAIN_DIGEST):
        observed = subprocess.check_output([tool.DOCKER, "--host", "unix://" + str(socket),
            "image", "inspect", "--format", "{{.Id}}", image], encoding="utf-8")
        assert observed.strip() == image.partition("@")[2], "seed_image_missing"
    stopped = executor.stop(key)
    assert hub.receipt(ref, stopped).state == "released"
    print("目标机专用引擎已核对 Python、PostgreSQL、BuildKit，预热资源已释放")


def cleanup(runners, hub):
    owner = runners["p4-node-storage"]
    storage_id = owner.registration.storage.storage_id
    archive = STATE / "development-storage" / storage_id / "data/archive"
    for result in (archive / "build-operations").glob("*/*.json"):
        if result.stem in {"backend", "frontend"}:
            report = json.loads(result.read_bytes())
            for error in report["failures"]:
                print("构建失败分类", result.stem, error["category"])
    with owner.ledger.locked() as db:
        records = [receipt for _, receipt in owner.ledger.records(db)]
    for receipt in sorted(records, key=lambda item: item.identity.executor_instance_id):
        key = receipt.identity.reservation_id
        executor = runners[receipt.identity.executor_instance_id]
        stopped = executor.stop(key)
        allocation = hub.receipt(binding(executor), stopped)
        if executor is owner and allocation.state == "releasing":
            removed = runner("resource_storage").remove_stopped_storage(executor, key)
            allocation = hub.receipt(binding(executor), removed)
        assert allocation.state == "released", "resource_stop_unconfirmed"
        print("节点释放", key, allocation.state)
    if (STATE / "development-storage" / storage_id).exists():
        assert not any(item.process_binding and item.identity.executor_instance_id == "p4-node-storage"
                       for item in records)
        MAINTENANCE.change_fixture(storage_id, "remove")


def main():
    os.umask(0o077)
    action = sys.argv[1]
    if action == "init":
        return initialize(sys.argv[2])
    host = HOST.read_registration_file(ROOT / "host.json", HOST.HostConfiguration)
    runners = HOST.local_runners(host)
    hub = runner("runner_hub_channel").HubChannel("https://127.0.0.1:58088", ROOT / "credential",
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
