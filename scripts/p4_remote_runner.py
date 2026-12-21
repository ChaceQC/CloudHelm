"""P4-14 独立 Linux 节点演练，在私有挂载空间内使用现有镜像和新账本。"""

import argparse
import os
from datetime import UTC, datetime
from importlib import import_module
from pathlib import Path
from tempfile import TemporaryDirectory

from scripts import p4_runner_live as live


def reclaim_storage(root, configuration, volume):
    host = import_module("services.dev-runner.resource_host")
    storage = import_module("services.dev-runner.resource_storage")
    channel = import_module("services.dev-runner.runner_host_channel")
    runner = host.local_runners(configuration)["storage"]
    with runner.ledger.locked() as db:
        retained, = (receipt for _, receipt in runner.ledger.records(db)
                     if receipt.identity.executor_instance_id == "storage")
    key = retained.identity.reservation_id
    released = storage.remove_stopped_storage(runner, key)
    live.CHECK.assertEqual((released.state, released.disk_reclaimed, released.disk_remaining_bytes),
                           ("stopped", True, 0))
    live.CHECK.assertFalse(volume.exists())
    live.CHECK.assertEqual(storage.remove_stopped_storage(runner, key), released)
    print("工作盘已回收", key, "上报序号", retained.sequence, released.sequence,
          "回收字节数", released.evidence["reclaimed_backing_file_bytes"])

    live.maintenance("rebind", 2)
    current = host.read_registration_file(root / "host-3.json", host.HostConfiguration)
    _, second, disk = (channel.HostChannel(item.runner) for item in current.registrations)
    with live.controller(3, second):
        live.CHECK.assertEqual(disk.query(key), released)
        next_job = second.accept(live.request(second), backend=live.BACKEND)
        live.CHECK.assertEqual(next_job.state, "accepted")
        live.CHECK.assertEqual(second.stop(next_job.identity.reservation_id).state, "closed_unstarted")
        print("换绑后仍可查到回收记录，第二个 Runner 已能重新申请并取消预留")


def run(root):
    os.environ.update(CLOUDHELM_STATE_ROOT=str(root), CLOUDHELM_RESOURCE_CONTROL_SOCKET=str(root / "host.sock"))
    maintenance = import_module("services.dev-runner.development_storage_maintenance")
    limits = import_module("services.dev-runner.resource_limits")
    channel = import_module("services.dev-runner.runner_host_channel")
    created = maintenance.create_instance(live.DISK, purposes=("workspace",))
    storage_id = created["storage_id"]
    volume = root / "development-storage" / storage_id / "volume.ext4"
    print("工作盘", storage_id, created["mount"]["mount_source"])
    try:
        reference = live.DevelopmentStorageRef.model_validate(created["references"]["workspace"])
        configurations = live.configuration(root, reference)
        original, updated = (tuple(channel.HostChannel(item.runner) for item in config.registrations)
                             for config in configurations)
        job = live.request(original[0])
        binding = limits.process_binding(job)
        group = Path("/sys/fs/cgroup") / ("cloudhelmresource" + binding[9:] + ".slice")
        print("操作 ID", job.identity.operation_id, "容器绑定", binding)
        try:
            released = live.restart(original, job, binding, group)
            live.retention(updated, released, volume)
            reclaim_storage(root, configurations[1], volume)
        finally:
            for container in live.containers(binding):
                limits.engine("DELETE", f"/containers/{container}?force=1")
            if group.exists():
                limits.command(["/usr/bin/systemctl", "stop", group.name])
    finally:
        if volume.exists():
            maintenance.change_fixture(storage_id, "remove")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", required=True, help="已预装的本机镜像 ID")
    live.IMAGE = parser.parse_args().image
    os.umask(0o077)
    with TemporaryDirectory(prefix="trial-", dir=Path.cwd()) as directory:
        run(Path(directory))
    print("P4-14 独立 Runner 演练通过", datetime.now(UTC).isoformat())
