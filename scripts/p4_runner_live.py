"""P4-06 独立 Runner 演练。仅在空闲的 Linux 测试宿主上用 root 运行。"""

import json
import os
import subprocess
import sys
import time
from contextlib import contextmanager
from datetime import UTC, datetime
from importlib import import_module
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from uuid import uuid4

from modules.execution.cli import LocalRunnerConfiguration
from packages.contracts.p0.resource_contracts import AllocationIdentity, HostResourcePool, ResourceRequest, ResourceVector
from packages.contracts.p1.development_storage import DevelopmentStorageRef
from packages.contracts.p1.resource_protocol import (
    BACKEND, LIFECYCLE_PROTOCOL, STORAGE_BACKEND, PoolRegistration, RunnerRegistration, resource_request_digest,
)

CHECK = TestCase()
DISK = 64 * 1024**2
LIMITS = ResourceVector(memory_mib=64, cpu_millicores=100, pids=8, disk_bytes=DISK)
IMAGE = "python:3.12.13-slim-bookworm"
ARGV = ("sleep", "300")
HOST = (sys.executable, "-B", "-m", "services.dev-runner.resource_host")


def configuration(root, reference):
    host = import_module("services.dev-runner.resource_host")
    ledger = import_module("services.dev-runner.resource_ledger")
    limits = import_module("services.dev-runner.resource_limits")
    storage = import_module("services.dev-runner.resource_storage")
    image = subprocess.check_output(["docker", "image", "inspect", "--format", "{{.Id}}", IMAGE],
                                    encoding="utf-8").strip()
    print("本机镜像", image)
    pool = HostResourcePool(
        host_resource_pool_id="p4-shared", physical_host_id=ledger.observed_host_id(),
        executor_instance_ids=("first", "second", "storage"), capacity_revision=1, configured_budget=LIMITS,
        measured_allocatable_capacity=LIMITS, unknown_occupancy_upper_bound=ResourceVector(),
        host_identity_evidence_ref="machine", capacity_evidence_ref="trial", group_limits_evidence_ref="cgroup",
    )
    configurations = []
    for revision in (1, 2, 3):
        identity = dict(hub_incarnation=f"p4-hub-{revision}", resource_generation=revision)
        registration = PoolRegistration(pool=pool, **identity)
        shared = dict(physical_host_id=pool.physical_host_id, host_resource_pool_id=pool.host_resource_pool_id,
                      cpu_period_us=100000, capability_evidence_ref="p4", **identity)
        entries = [LocalRunnerConfiguration(pool=registration, argv=ARGV, runner=RunnerRegistration(
            executor_instance_id=key, maximum=LIMITS, image_id=image,
            recipe_digest=limits.recipe_digest(image, ARGV), **shared,
        )) for key in ("first", "second")]
        entries.append(LocalRunnerConfiguration(pool=registration, runner=RunnerRegistration(
            executor_instance_id="storage", maximum=ResourceVector(disk_bytes=DISK),
            backend=STORAGE_BACKEND, protocol_revision=LIFECYCLE_PROTOCOL, storage=reference,
            recipe_digest=storage.storage_recipe(reference), **shared,
        )))
        value = host.HostConfiguration(registrations=tuple(entries))
        (root / f"host-{revision}.json").write_text(value.model_dump_json(), encoding="utf-8")
        configurations.append(value)
    return configurations[:2]


def request(channel):
    runner = channel.registration
    key = uuid4().hex
    identity = AllocationIdentity(
        reservation_id=key, operation_id="op-" + key, resource_group_id="group-" + key,
        resource_group_digest=runner.recipe_digest, host_resource_pool_id=runner.host_resource_pool_id,
        executor_instance_id=runner.executor_instance_id, hub_incarnation=runner.hub_incarnation,
        resource_generation=runner.resource_generation, cpu_period_us=runner.cpu_period_us,
    )
    value = ResourceRequest(identity=identity, request_digest=runner.recipe_digest, request_vector=runner.maximum,
                            accounted_vector=runner.maximum, hard_limits=runner.maximum)
    return value.model_copy(update={"request_digest": resource_request_digest(value)})


def command(action, revision):
    root = Path(os.environ["CLOUDHELM_STATE_ROOT"])
    args = [*HOST, action, "--registration-file", root / f"host-{revision}.json"]
    if action == "rebind":
        args.extend(["--updated-registration-file", root / f"host-{revision + 1}.json"])
    return args


def maintenance(action, revision, rejection=None):
    result = subprocess.run(command(action, revision), capture_output=True, encoding="utf-8", timeout=20)
    response = json.loads(result.stdout)
    CHECK.assertEqual(result.returncode, int(bool(rejection)), response)
    if rejection:
        CHECK.assertEqual(response, {"status": "rejected", "code": rejection})
    print(action, revision, response)


@contextmanager
def controller(revision, channel):
    process = subprocess.Popen(command("serve-independent", revision), stdout=subprocess.PIPE, encoding="utf-8")
    try:
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            if process.poll() is not None:
                CHECK.fail(process.stdout.read())
            try:
                channel.query("readiness")
                break
            except (FileNotFoundError, ConnectionRefusedError):
                time.sleep(0.1)
        else:
            CHECK.fail("Runner 控制器未就绪")
        print("控制器 PID", process.pid)
        yield
        CHECK.assertIsNone(process.poll())
    finally:
        process.kill()
        process.wait(timeout=5)
        process.stdout.close()


def containers(binding):
    docker = import_module("services.dev-runner.artifact_environment_docker")
    path = '/containers/json?all=1&filters={"label":["cloudhelm.resource-binding=' + binding + '"]}'
    return [item["Id"] for item in docker.engine("GET", path)]


def process_identity(binding):
    container, = containers(binding)
    docker = import_module("services.dev-runner.artifact_environment_docker")
    state = docker.engine("GET", f"/containers/{container}/json")["State"]
    CHECK.assertTrue(state["Running"])
    return container, state["Pid"], state["StartedAt"]


def damage_and_restore(path):
    backup = path.with_suffix(".backup")
    path.rename(backup)
    try:
        maintenance("serve-independent", 1, "resource_ledger_missing_reconcile_required")
        maintenance("initialize", 1, "resource_ledger_existing_state_reconcile_required")
        CHECK.assertFalse(path.exists())
        path.write_bytes(b"damaged SQLite database")
        maintenance("serve-independent", 1, "resource_ledger_corrupt_reconcile_required")
        path.write_bytes(path.with_suffix(".empty").read_bytes())
        maintenance("serve-independent", 1, "resource_unaccounted_group_reconcile_required")
    finally:
        backup.replace(path)


def restart(original, job, binding, group):
    first, second, _ = original
    key = job.identity.reservation_id
    maintenance("initialize", 1)
    path = Path(os.environ["CLOUDHELM_STATE_ROOT"]) / "resources" / first.registration.physical_host_id / "ledger.sqlite3"
    path.with_suffix(".empty").write_bytes(path.read_bytes())
    with controller(1, first):
        CHECK.assertEqual(first.accept(job, backend=BACKEND).state, "accepted")
        running = first.start(key, lambda: None)
        CHECK.assertEqual(running.state, "running")
        CHECK.assertEqual(running.process_binding, binding)
        identity = process_identity(binding)
        CHECK.assertEqual(running.evidence["pid"], identity[1])
        print("原操作", key, "容器、PID 和启动时间", identity, "上报序号", running.sequence)
    with CHECK.assertRaises(OSError):
        second.query("readiness")
    CHECK.assertEqual(process_identity(binding), identity)
    damage_and_restore(path)
    maintenance("rebind", 1, "resource_rebind_occupancy_unresolved")
    with controller(1, first):
        CHECK.assertEqual(first.query(key), running)
        CHECK.assertEqual(first.start(key, lambda: CHECK.fail("重复请求启动许可")), running)
        CHECK.assertEqual(process_identity(binding), identity)
        CHECK.assertEqual(second.accept(request(second), backend=BACKEND).state, "closed_unstarted")
        print("恢复后仍为同一容器和进程，第二个 Runner 的申请被拒绝")
    docker = import_module("services.dev-runner.artifact_environment_docker")
    docker.engine("POST", f"/containers/{identity[0]}/stop?t=2")
    with controller(1, first):
        stopped = first.query(key)
        CHECK.assertEqual((stopped.state, stopped.disk_reclaimed), ("stopped", False))
        CHECK.assertIn("populated 0", (group / "cgroup.events").read_text(encoding="utf-8").splitlines())
        CHECK.assertEqual(second.accept(request(second), backend=BACKEND).state, "closed_unstarted")
        released = first.stop(key)
        CHECK.assertEqual((released.state, released.disk_reclaimed), ("stopped", True))
        CHECK.assertEqual(containers(binding), [])
        CHECK.assertFalse(group.exists())
        print("容器和资源组清理前后的上报序号", stopped.sequence, released.sequence)
    maintenance("rebind", 1)
    maintenance("serve-independent", 1, "resource_local_registration_conflict")
    return released


def retention(updated, released, volume):
    first, second, storage = updated
    job = request(storage)
    key = job.identity.reservation_id
    with controller(2, first):
        CHECK.assertEqual(first.query(released.identity.reservation_id), released)
        accepted = second.accept(request(second), backend=BACKEND)
        CHECK.assertEqual(accepted.state, "accepted")
        CHECK.assertEqual(second.stop(accepted.identity.reservation_id).state, "closed_unstarted")
        CHECK.assertEqual(storage.accept(job, backend=STORAGE_BACKEND).state, "accepted")
        CHECK.assertEqual(storage.start(key, lambda: None).state, "running")
        retained = storage.stop(key)
        CHECK.assertEqual((retained.state, retained.disk_reclaimed, retained.disk_remaining_bytes),
                          ("stopped", False, DISK))
    maintenance("rebind", 2, "resource_rebind_occupancy_unresolved")
    with controller(2, first):
        CHECK.assertEqual(storage.query(key), retained)
        CHECK.assertGreaterEqual(volume.stat().st_blocks * 512, DISK)
        CHECK.assertEqual(second.accept(request(second), backend=BACKEND).state, "closed_unstarted")
        print("重启后仍保留工作盘", key, retained.disk_remaining_bytes, "字节，第二个 Runner 无法超额申请")


def run(root):
    os.environ.update(CLOUDHELM_STATE_ROOT=str(root), CLOUDHELM_RESOURCE_CONTROL_SOCKET=str(root / "host.sock"))
    maintenance_storage = import_module("services.dev-runner.development_storage_maintenance")
    limits = import_module("services.dev-runner.resource_limits")
    channel = import_module("services.dev-runner.runner_host_channel")
    created = maintenance_storage.create_instance(DISK, purposes=("workspace",))
    storage_id = created["storage_id"]
    volume = root / "development-storage" / storage_id / "volume.ext4"
    try:
        reference = DevelopmentStorageRef.model_validate(created["references"]["workspace"])
        original, updated = [tuple(channel.HostChannel(item.runner) for item in config.registrations)
                             for config in configuration(root, reference)]
        job = request(original[0])
        binding = limits.process_binding(job)
        group = Path("/sys/fs/cgroup") / ("cloudhelmresource" + binding[9:] + ".slice")
        try:
            released = restart(original, job, binding, group)
            retention(updated, released, volume)
        finally:
            for container in containers(binding):
                limits.engine("DELETE", f"/containers/{container}?force=1")
            if group.exists():
                limits.command(["/usr/bin/systemctl", "stop", group.name])
    finally:
        cleanup = maintenance_storage.change_fixture(storage_id, "remove")
        CHECK.assertTrue(cleanup["loop_detached"] and not volume.exists())
        print("移除临时工作盘", storage_id, "回收字节数", cleanup["reclaimed_backing_file_bytes"])


if __name__ == "__main__":
    os.umask(0o077)
    with TemporaryDirectory(prefix="p4-runner-", dir="/root") as directory:
        run(Path(directory))
    print("P4-06 Runner 本机演练通过", datetime.now(UTC).isoformat())
