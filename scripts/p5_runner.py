"""P5-15a 独立 Runner 断线与双节点工作区转移。仅由管理员在演练机上运行。"""

import argparse
import json
import os
import sqlite3
import sys
import time
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from importlib import import_module
from pathlib import Path
from tempfile import TemporaryDirectory

from modules.workspaces.safe_paths import read_regular
from packages.contracts.p1.resource_protocol import ExecutorReceipt, match_runner
from packages.contracts.p1.workspace_git import content_digest
from scripts import p4_runner_live as live
from scripts.p4_runner_live import CHECK
from scripts.p5_runner_workspace import exercise_writer, surrender, workspace


def register(root, node, image, files, status):
    host = import_module("services.dev-runner.resource_host")
    ledger = import_module("services.dev-runner.resource_ledger")
    limits = import_module("services.dev-runner.resource_limits")
    channel = import_module("services.dev-runner.runner_host_channel")
    budget = live.LIMITS.model_copy(update={"memory_mib": 96})
    pool = live.HostResourcePool(
        host_resource_pool_id=f"p5-{node}", physical_host_id=ledger.observed_host_id(),
        executor_instance_ids=(node,), capacity_revision=1, configured_budget=budget,
        measured_allocatable_capacity=budget, unknown_occupancy_upper_bound=live.ResourceVector(),
        host_identity_evidence_ref="machine", capacity_evidence_ref="trial", group_limits_evidence_ref="cgroup",
    )
    identity = dict(hub_incarnation="p5-trial", resource_generation=1)
    # 仅传这两个公开演练文件的内容，容器只能写自己的 tmpfs。
    with files.open_read("read") as (directory, _):
        inputs = [read_regular(directory, item.path, item.size_bytes).decode("utf-8") for item in status.files]
    argv = ("python", "-B", "-c",
            "import pathlib,sys,time; pathlib.Path('deps.lock').write_text(sys.argv[1],encoding='utf-8'); "
            "pathlib.Path('version.txt').write_text(sys.argv[2],encoding='utf-8'); "
            "pathlib.Path('ready').touch(); time.sleep(300)", *inputs)
    runner = live.RunnerRegistration(
        executor_instance_id=node, physical_host_id=pool.physical_host_id, host_resource_pool_id=pool.host_resource_pool_id,
        maximum=live.LIMITS, cpu_period_us=100000, capability_evidence_ref="p5", image_id=image,
        recipe_digest=limits.recipe_digest(image, argv), **identity,
    )
    entry = live.LocalRunnerConfiguration(pool=live.PoolRegistration(pool=pool, **identity), runner=runner, argv=argv)
    configuration = host.HostConfiguration(registrations=(entry,))
    (root / "host-1.json").write_text(configuration.model_dump_json(), encoding="utf-8")
    live.maintenance("initialize", 1)
    return channel.HostChannel(runner), limits, ledger.ROOT / pool.physical_host_id / "ledger.sqlite3"


def reject_oversize(channel, limits):
    job = live.request(channel)
    size = live.LIMITS.model_copy(update={"memory_mib": 65})
    job = job.model_copy(update={"request_vector": size, "accounted_vector": size, "hard_limits": size})
    job = job.model_copy(update={"request_digest": live.resource_request_digest(job)})
    with CHECK.assertRaisesRegex(ValueError, "resource_group_exceeds_runner_capability"):
        match_runner(channel.registration, job, live.BACKEND)
    with CHECK.assertRaisesRegex(OSError, "resource_channel_request_rejected"):
        channel.accept(job, backend=live.BACKEND)
    CHECK.assertIsNone(channel.query(job.identity.reservation_id))
    CHECK.assertFalse(live.containers(limits.process_binding(job)))
    print("能力不足，拒绝 65 MiB 申请", job.identity.operation_id, "无预留和容器")


@contextmanager
def reservation(channel, limits, db):
    before = db.stat().st_size
    job = live.request(channel)
    binding = limits.process_binding(job)
    group = Path("/sys/fs/cgroup") / ("cloudhelmresource" + binding[9:] + ".slice")
    print("操作", job.identity.operation_id, "预留", job.identity.reservation_id, "绑定", binding)
    try:
        yield job, group
        CHECK.assertFalse(live.containers(binding))
        CHECK.assertFalse(group.exists())
        with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as ledger:
            (operation, size), = ledger.execute(
                "SELECT operation_id, length(CAST(request_json || receipt_json AS blob)) FROM allocations"
            )
            CHECK.assertEqual(operation, job.identity.operation_id)
        print("SQLite 字节", before, "→", db.stat().st_size, "新增 1 条预留，请求及最终结果字节", size)
    finally:
        for container in live.containers(binding):
            limits.engine("DELETE", f"/containers/{container}?force=1")
        if group.exists():
            limits.command(["/usr/bin/systemctl", "stop", group.name])


def run(root, image, incoming):
    os.environ.update(CLOUDHELM_STATE_ROOT=str(root), CLOUDHELM_RESOURCE_CONTROL_SOCKET=str(root / "host.sock"))
    if incoming is not None:
        ledger = import_module("services.dev-runner.resource_ledger")
        CHECK.assertNotEqual(incoming["source_host"], ledger.observed_host_id())
    node = "source" if incoming is None else "destination"
    with workspace(root, incoming) as (files, registered, status, transfer):
        channel, limits, db = register(root, node, image, files, status)
        with reservation(channel, limits, db) as (job, group):
            key = job.identity.reservation_id
            with live.controller(1, channel):
                reject_oversize(channel, limits)
                CHECK.assertEqual(channel.accept(job, backend=live.BACKEND).state, "accepted")
                running = channel.start(key, lambda: files.status("read") == status)
                CHECK.assertEqual(running.state, "running")
                identity = live.process_identity(running.process_binding)
                CHECK.assertEqual(identity[1], running.evidence["pid"])
                print("容器、PID、启动时间", identity, "序号", running.sequence)
                work = Path(f"/proc/{identity[1]}/root/work")
                deadline = time.monotonic() + 10
                while not (work / "ready").exists():
                    if time.monotonic() >= deadline:
                        CHECK.fail("容器未写完锁定输入")
                    time.sleep(0.05)
                for item in status.files:
                    CHECK.assertEqual(content_digest((work / item.path).read_bytes()), item.content_digest)
                print("容器内两个文件的摘要均与工作区相同")
                exercise_writer(files, registered, status, destination=incoming is not None)
            disconnected = time.monotonic()
            with CHECK.assertRaises(OSError):
                channel.query(key)
            print("断线后首次查不到控制器，耗时毫秒", round((time.monotonic() - disconnected) * 1000, 3))
            CHECK.assertEqual(live.process_identity(running.process_binding), identity)
            with live.controller(1, channel):
                CHECK.assertEqual(channel.query(key), running)
                CHECK.assertEqual(live.process_identity(running.process_binding), identity)
                print("重查原进程耗时秒", round(time.monotonic() - disconnected, 3),
                      "任务组内存峰值字节", (group / "memory.peak").read_text(encoding="utf-8").strip(),
                      "CPU", (group / "cpu.stat").read_text(encoding="utf-8").splitlines()[0])
                limits.engine("POST", f"/containers/{identity[0]}/stop?t=2")
                stopped = channel.query(key)
                CHECK.assertEqual((stopped.state, stopped.disk_reclaimed), ("stopped", False))
                CHECK.assertIn("populated 0", (group / "cgroup.events").read_text(encoding="utf-8").splitlines())
                closed = channel.stop(key)
                CHECK.assertEqual(channel.query(key), closed)
                CHECK.assertEqual((closed.state, closed.disk_reclaimed), ("stopped", True))
                print("已停进程及已回收序号", stopped.sequence, closed.sequence)
            transfer["last_revision"] = surrender(files, registered)
            transfer["receipt"] = closed.model_dump(mode="json")
            transfer["source_host"] = channel.registration.physical_host_id
            return transfer


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("node", choices=("source", "destination"))
    parser.add_argument("--image", required=True, help="该节点已安装的 Python 镜像 ID")
    args = parser.parse_args()
    os.umask(0o077)
    start = time.monotonic()
    payload = None
    if args.node == "destination":
        # 仅从管理员经 SSH 传入的本轮标准输出读取，禁止把演练脚本用作公开的导入接口。
        payload = json.load(sys.stdin)
        receipt = ExecutorReceipt.model_validate(payload["receipt"])
        CHECK.assertEqual((receipt.identity.executor_instance_id, receipt.state, receipt.disk_reclaimed),
                          ("source", "stopped", True))
        print("已接收原操作", receipt.identity.operation_id)
    with TemporaryDirectory(prefix="p5-runner-", dir="/root") as directory:
        result = run(Path(directory), args.image, payload)
    print(args.node, "运行秒数", round(time.monotonic() - start, 3), "已清理", datetime.now(UTC).isoformat())
    if args.node == "source":
        print("TRANSFER", json.dumps(result, separators=(",", ":")))
