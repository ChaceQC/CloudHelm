"""归档演练的专用磁盘和 Docker。调用者已隔离挂载，Docker 另用自己的网络。"""

import os
import subprocess
import time
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

from scripts.p4_delivery_check import LIMITS, LocalResources, local, loopback


class DiskResources(LocalResources):
    def verify(self, requested):
        disk = os.statvfs(self.mount)
        assert requested == LIMITS and disk.f_blocks * disk.f_frsize <= requested.disk_bytes
        return {"available_bytes": disk.f_bavail * disk.f_frsize}


@contextmanager
def disk(root):
    mount, image = root / "target", root / "disk.img"
    mount.mkdir(mode=0o700)
    with image.open("xb") as stream:
        stream.truncate(LIMITS.disk_bytes)
    subprocess.run(["mkfs.ext4", "-q", image], check=True)
    subprocess.run(["mount", "-o", "loop", image, mount], check=True)
    try:
        yield mount
    finally:
        subprocess.run(["umount", mount], check=True)


@contextmanager
def network(pid):
    with open("/proc/thread-self/ns/net", "rb") as original:
        if pid is None:
            os.unshare(os.CLONE_NEWNET)
            subprocess.run(["ip", "link", "set", "lo", "up"], check=True)
        else:
            with open(f"/proc/{pid}/ns/net", "rb") as target:
                os.setns(target.fileno(), os.CLONE_NEWNET)
        try:
            yield
        finally:
            os.setns(original.fileno(), os.CLONE_NEWNET)


class TargetLoopback(loopback.FrontendLoopback):
    def __init__(self, pid):
        super().__init__()
        self.pid = pid

    def verify(self, *args, **kwargs):
        with network(self.pid):
            super().verify(*args, **kwargs)


class Target:
    def __init__(self, mount, binding):
        name = "p4archive" + uuid4().hex
        root = mount.parent
        group = SimpleNamespace(unit=name + ".slice", binding=binding.binding_id, socket=str(root / "engine.sock"))
        self.docker = local._RunnerDocker(mount / "client", group)
        self.resources = DiskResources(mount, self.docker, binding)
        self.config = {"docker_socket": group.socket, "resources": {
            "mount_root": mount, "cgroup_path": Path("/sys/fs/cgroup") / group.unit, "cgroup_parent": group.unit,
            "daemon_pid_file": root / "engine.pid", "closeout_docker_root": mount / "docker",
            "closeout_unrelated_docker_socket": "/run/docker.sock",
            "closeout_daemon_unit": name + ".service"}}
        self.command = ["/usr/bin/dockerd", "--host=unix://" + group.socket, "--data-root=" + str(mount / "docker"),
            "--exec-root=" + str(root / "run"), "--pidfile=" + str(root / "engine.pid"),
            "--bridge=none", "--iptables=false", "--ip6tables=false", "--ip-forward=false", "--ip-masq=false",
            "--exec-opt=native.cgroupdriver=cgroupfs", "--cgroup-parent=" + group.unit]

    @contextmanager
    def disabled_unit(self):
        # 仅供 systemctl show 核查相同的命令和磁盘。宿主不具备本次挂载，也不接受手动启动。
        unit = Path("/run/systemd/system") / self.config["resources"]["closeout_daemon_unit"]
        with unit.open("x", encoding="utf-8") as stream:
            stream.write(f"[Unit]\nRefuseManualStart=yes\nConditionPathIsMountPoint={self.resources.mount}\n"
                f"[Service]\nSlice={self.resources.parent}\nPrivateNetwork=yes\nExecStart={' '.join(self.command)}\n"
                "[Install]\nWantedBy=multi-user.target\n")
        try:
            yield
        finally:
            unit.unlink()
            print("已移除临时单元", unit.name)

    @contextmanager
    def running(self):
        # Docker 29 即使给了独立的 data-root，也会优先复用 /run/containerd/containerd.sock。
        assert os.readlink("/proc/self/ns/mnt") != os.readlink("/proc/1/ns/mnt")
        assert subprocess.check_output(["findmnt", "-n", "-o", "PROPAGATION", "/run"], encoding="utf-8").strip() == "private"
        subprocess.run(["mount", "-t", "tmpfs", "tmpfs", "/run/containerd"], check=True)
        try:
            with self._engine() as pid:
                yield pid
        finally:
            subprocess.run(["umount", "/run/containerd"], check=True)

    @contextmanager
    def _engine(self):
        with network(None):
            daemon = subprocess.Popen(self.command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            for _ in range(150):
                assert daemon.poll() is None, "专用 Docker 启动失败"
                if Path(self.docker.endpoint).is_socket():
                    info = self.docker.api("GET", "/info")
                    assert info["DockerRootDir"] == str(self.config["resources"]["closeout_docker_root"])
                    endpoint = Path(info["Containerd"]["Address"])
                    assert endpoint.is_socket() and endpoint.is_relative_to(self.resources.mount.parent)
                    print("专用 Docker", daemon.pid, info["ServerVersion"], info["Driver"], info["DockerRootDir"])
                    break
                time.sleep(0.1)
            else:
                raise RuntimeError("专用 Docker 未就绪")
            yield daemon.pid
        finally:
            daemon.terminate()
            assert daemon.wait(timeout=30) == 0
            group = self.config["resources"]["cgroup_path"]
            if group.exists():
                group.rmdir()
