"""在 P4 节点复用或下载公开依赖，启动独立 Runner，结束后按原预留回收。"""

import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

from modules.execution.docker_endpoint import use_socket
from packages.contracts.p1.development_environment import POSTGRES_REFERENCE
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
SEEDS = TOOLS / "seeds"


def initialize(installation, prefix="p4-node"):
    STATE.mkdir(mode=0o700)
    os.chown(STATE, UID, UID)
    size = 9 * 1024**3
    # 注册容量包含马上要划给本池的整块盘。建盘后再测会把这 9 GiB 扣两次。
    capacity_before = shutil.disk_usage(STATE).free
    disk = MAINTENANCE.create_instance(size, managed_docker=True)
    reference = DevelopmentStorageRef.model_validate(disk["references"]["workspace"])
    try:
        host, _ = registration(installation, reference, size, prefix=prefix, capacity_before=capacity_before)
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


def prepare_seeds(socket):
    """以 Runner 身份准备示例依赖。已有的 Node 和 Nginx 归档只做离线校验。"""
    frontend = runner("frontend_images")
    maintenance = runner("engineering_seed_maintenance")
    with use_socket(socket), TemporaryDirectory(dir=STATE) as work:
        client = runner("toolchain").DockerClient.create(Path(work))
        for name, image in frontend.BASES.items():
            if not frontend.frontend_layout_path(name).exists():
                print("节点下载前端基础镜像", name, flush=True)
                client.run("pull", "--platform=linux/amd64", image, timeout=240)
        maintenance.prepare()
        frontend.prepare_frontend_layouts()


def warm_images(socket):
    tool = runner("toolchain")
    source = runner("offline_images")
    refs = (source.SOURCE_REFERENCE, POSTGRES_REFERENCE, tool.TOOLCHAIN_TAG + "@" + tool.TOOLCHAIN_DIGEST)
    ctr = [TOOLS / "bin/ctr", "-a", socket.parent / "containerd.sock", "-n", "cloudhelm-development"]
    archive = TOOLS / "bases.tar"
    cached = archive.exists()
    if cached:
        subprocess.run([*ctr, "images", "import", "--no-unpack", "--digests", archive],
                       stdout=subprocess.DEVNULL, check=True)
    with use_socket(socket), TemporaryDirectory(dir=STATE) as work:
        client = tool.DockerClient.create(Path(work))
        for image in refs:
            if not cached:
                print("节点下载基础镜像", image.partition("@")[0], flush=True)
                client.run("pull", "--platform=linux/amd64", image, timeout=240)
            observed = client.run("image", "inspect", "--format", "{{.Id}}", image)
            assert observed.stdout.strip() == image.partition("@")[2], "seed_image_missing"
    if not cached:
        names = ["docker.io/library/python", "docker.io/library/postgres", "docker.io/moby/buildkit"]
        images = [name + "@" + ref.partition("@")[2] for name, ref in zip(names, refs, strict=True)]
        stage = archive.with_suffix(".part")
        subprocess.run([*ctr, "images", "export", "--platform", "linux/amd64", stage, *images], check=True)
        stage.rename(archive)

    # 保留 Registry 返回的原始索引。正式构建可直接核对摘要，无需再访问 Registry。
    index = SEEDS / "engineering-seeds/python-base-index" / (source.SOURCE_DIGEST[7:] + ".json")
    if not index.exists():
        raw = subprocess.check_output([*ctr, "content", "get", source.SOURCE_DIGEST])
        assert hashlib.sha256(raw).hexdigest() == index.stem, "python_base_index_mismatch"
        index.parent.mkdir(mode=0o700, exist_ok=True)
        os.chown(index.parent, UID, UID)
        index.write_bytes(raw)
        index.chmod(0o400)
        os.chown(index, UID, UID)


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
        print("站点构建环境已核对 BuildKit，已复制 Node 和 Nginx 离线镜像并释放预热资源")
        return
    SEEDS.mkdir(mode=0o700, exist_ok=True)
    if SEEDS.stat().st_uid != UID:
        # 首次复用旧工具目录时，把节点上的公开依赖交给专用账号维护。
        for item in [SEEDS, *SEEDS.rglob("*")]:
            os.chown(item, UID, UID)
    subprocess.run([sys.executable, "-X", "utf8", "-B", "-m", "scripts.p4_build_node", "seeds", str(socket)],
                   user=UID, group=UID, extra_groups=(), check=True, env=os.environ | {"CLOUDHELM_STATE_ROOT": str(SEEDS)})
    warm_images(socket)
    for folder in ("engineering-seeds", "python-dependency-seeds"):
        subprocess.run(["cp", "-R", SEEDS / folder, STATE], user=UID, group=UID, extra_groups=(), check=True)
    stopped = executor.stop(key)
    assert hub.receipt(ref, stopped).state == "released"
    print("目标机专用引擎已核对 Python、PostgreSQL、BuildKit，预热资源已释放")


def cleanup(runners, hub):
    owner = runners["p4-node-storage"]
    storage_id = owner.registration.storage.storage_id
    archive = STATE / "development-storage" / storage_id / "data/archive"
    for result in (archive / "build-operations").glob("*/*.json"):
        if result.stem not in {"result", "backend", "frontend", "site", "node-api", "node-web"}:
            continue
        report = json.loads(result.read_bytes())
        # 准备依赖或加载制品时失败，原因只保存在本次构建的 result.json 中。
        if result.stem == "result":
            codes = [report["failure"]] if report["failure"] else []
        else:
            codes = [error["category"] for error in report["failures"]]
        for code in codes:
            category = code if re.fullmatch(r"[a-zA-Z0-9_]{1,100}", code) else "unclassified"
            print("构建失败分类", "build-operation-" + result.parent.name, result.name, category)
    with owner.ledger.locked() as db:
        records = [receipt for _, receipt in owner.ledger.records(db)]
    for receipt in sorted(records, key=lambda item: item.identity.executor_instance_id):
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
        assert not any(item.process_binding and item.identity.executor_instance_id == "p4-node-storage"
                       for item in records)
        MAINTENANCE.change_fixture(storage_id, "remove")


def main():
    os.umask(0o077)
    action = sys.argv[1]
    if action == "init":
        return initialize(*sys.argv[2:])
    if action == "seeds":
        return prepare_seeds(sys.argv[2])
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
