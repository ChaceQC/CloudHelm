"""Require a pre-admitted kernel group and a dedicated bounded Docker filesystem."""

from __future__ import annotations

from collections.abc import Mapping
import os
import re
import shutil
import subprocess
from pathlib import Path

from .ledger import RemoteError


_CGROUP_ROOT = Path("/sys/fs/cgroup")
_NFT_TABLE = "cloudhelm_remote"
_NFT_CHAIN = "forward"


def _find_binary(name: str) -> str | None:
    search_path = os.pathsep.join(
        part for part in ("/usr/sbin", "/sbin", os.environ.get("PATH", "")) if part
    )
    return shutil.which(name, path=search_path)


def _authorize_nft(nft_bin: str, interface: str, comment: str) -> bool:
    listed = subprocess.run(
        [nft_bin, "list", "chain", "inet", _NFT_TABLE, _NFT_CHAIN],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if listed.returncode == 0:
        if f'comment "{comment}"' in listed.stdout:
            return True
    else:
        created_table = subprocess.run(
            [nft_bin, "add", "table", "inet", _NFT_TABLE],
            capture_output=True,
        )
        if created_table.returncode != 0:
            return False
        created_chain = subprocess.run(
            [
                nft_bin,
                "add",
                "chain",
                "inet",
                _NFT_TABLE,
                _NFT_CHAIN,
                "{ type filter hook forward priority 0; policy accept; }",
            ],
            capture_output=True,
        )
        if created_chain.returncode != 0:
            return False
    inserted = subprocess.run(
        [
            nft_bin,
            "insert",
            "rule",
            "inet",
            _NFT_TABLE,
            _NFT_CHAIN,
            "iifname",
            interface,
            "oifname",
            interface,
            "accept",
            "comment",
            f'"{comment}"',
        ],
        capture_output=True,
    )
    return inserted.returncode == 0


def _authorize_iptables(iptables_bin: str, interface: str, comment: str) -> bool:
    rule = ["-i", interface, "-o", interface, "-m", "comment", "--comment", comment, "-j", "ACCEPT"]
    result = subprocess.run([iptables_bin, "-w", "2", "-C", "FORWARD", *rule], capture_output=True)
    if result.returncode == 1:
        result = subprocess.run([iptables_bin, "-w", "2", "-I", "FORWARD", "1", *rule], capture_output=True)
    return result.returncode == 0


def _cgroup_parent_matches(parent: str, group: Path, driver: str, *, cgroup_root: Path = _CGROUP_ROOT) -> bool:
    if driver == "systemd":
        return parent == group.name and parent.endswith(".slice")
    if driver == "cgroupfs":
        if not isinstance(parent, str):
            return False
        normalized = parent.strip("/")
        if not normalized or ".." in Path(normalized).parts:
            return False
        rel = group.relative_to(cgroup_root).as_posix()
        return normalized == rel
    return False


class Resources:
    def __init__(self, docker, *, mount_root, cgroup_path, cgroup_parent, daemon_pid_file):
        # These paths are maintenance inputs, never accepted through plan messages.
        self.docker = docker
        self.mount = Path(mount_root).resolve(strict=True)
        self.group = Path(cgroup_path).resolve(strict=False)
        self.parent = cgroup_parent
        self.daemon_pid_file = Path(daemon_pid_file)

    @classmethod
    def from_config(cls, docker, config: Mapping[str, object]) -> "Resources":
        return cls(
            docker,
            mount_root=config["mount_root"],
            cgroup_path=config["cgroup_path"],
            cgroup_parent=config["cgroup_parent"],
            daemon_pid_file=config["daemon_pid_file"],
        )

    def authorize_network(self, network_id, namespace):
        if not re.fullmatch(r"[0-9a-f]{64}", network_id) or not re.fullmatch(r"ch-[0-9a-f]{32}", namespace):
            raise RemoteError("remote_network_identity_invalid")
        value = self.docker.api("GET", "/networks/" + network_id)
        if (
            not value.get("Internal")
            or value.get("Driver") != "bridge"
            or value.get("Labels", {}).get("cloudhelm.namespace") != namespace
        ):
            raise RemoteError("remote_network_ownership_invalid")
        interface = "br-" + network_id[:12]
        index = int((Path("/sys/class/net") / interface / "ifindex").read_text(encoding="utf-8"))
        comment = f"cloudhelm-remote:{namespace}:{index}"
        nft_bin = _find_binary("nft")
        iptables_bin = _find_binary("iptables")
        if nft_bin and _authorize_nft(nft_bin, interface, comment):
            return
        if iptables_bin and _authorize_iptables(iptables_bin, interface, comment):
            return
        raise RemoteError("remote_network_forwarding_unavailable")

    def _read_cgroup_limits(self, rel_group: Path) -> tuple[bool, int, int, int, int]:
        if (self.group / "cgroup.controllers").is_file():
            try:
                quota, period = map(int, (self.group / "cpu.max").read_text(encoding="utf-8").split())
                memory = int((self.group / "memory.max").read_text(encoding="utf-8"))
                pids = int((self.group / "pids.max").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                raise RemoteError("remote_kernel_limit_exceeds_reservation") from None
            return True, quota, period, memory, pids

        cpu_dir = _CGROUP_ROOT / "cpu" / rel_group
        mem_dir = _CGROUP_ROOT / "memory" / rel_group
        pids_dir = _CGROUP_ROOT / "pids" / rel_group
        if not (cpu_dir.is_dir() and mem_dir.is_dir() and pids_dir.is_dir()):
            raise RemoteError("remote_dedicated_resource_boundary_required")
        try:
            quota = int((cpu_dir / "cpu.cfs_quota_us").read_text(encoding="utf-8").strip())
            period = int((cpu_dir / "cpu.cfs_period_us").read_text(encoding="utf-8").strip())
            memory = int((mem_dir / "memory.limit_in_bytes").read_text(encoding="utf-8").strip())
            pids = int((pids_dir / "pids.max").read_text(encoding="utf-8").strip())
        except (OSError, ValueError):
            raise RemoteError("remote_kernel_limit_exceeds_reservation") from None
        return False, quota, period, memory, pids

    def _verify_process_cgroup(self, process: Path, outside: str, rel_posix: str, *, is_v2: bool) -> None:
        try:
            membership = (process / "cgroup").read_text(encoding="utf-8").splitlines()
        except OSError:
            raise RemoteError(outside) from None
        if is_v2:
            expected_group = "0::/" + rel_posix
            if not any(line == expected_group or line.startswith(expected_group + "/") for line in membership):
                raise RemoteError(outside)
            return
        expected_path = "/" + rel_posix
        matched: set[str] = set()
        for line in membership:
            parts = line.split(":", 2)
            if len(parts) != 3:
                continue
            controllers = set(parts[1].split(","))
            path = parts[2]
            if path == expected_path or path.startswith(expected_path + "/"):
                for ctrl in ("cpu", "memory", "pids"):
                    if ctrl in controllers:
                        matched.add(ctrl)
        if matched != {"cpu", "memory", "pids"}:
            raise RemoteError(outside)

    def verify(self, requested):
        if (
            not self.mount.is_mount()
            or self.group == _CGROUP_ROOT
            or not self.group.is_relative_to(_CGROUP_ROOT)
        ):
            raise RemoteError("remote_dedicated_resource_boundary_required")
        rel_group = self.group.relative_to(_CGROUP_ROOT)
        disk = os.statvfs(self.mount)
        if disk.f_blocks * disk.f_frsize > requested.disk_bytes:
            raise RemoteError("remote_disk_hard_limit_exceeds_reservation")
        is_v2, quota, period, memory, pids = self._read_cgroup_limits(rel_group)
        if (
            period <= 0
            or not 0 < quota * 1000 <= requested.cpu_millicores * period
            or not 0 <= memory <= requested.memory_mib * 1024**2
            or not 0 <= pids <= requested.pids
        ):
            raise RemoteError("remote_kernel_limit_exceeds_reservation")
        info = self.docker.api("GET", "/info")
        driver = info.get("CgroupDriver")
        if not _cgroup_parent_matches(self.parent, self.group, driver):
            raise RemoteError("remote_cgroup_parent_mismatch")
        if not Path(info["DockerRootDir"]).resolve().is_relative_to(self.mount):
            raise RemoteError("remote_docker_storage_outside_admitted_filesystem")

        try:
            pid = int(self.daemon_pid_file.read_text(encoding="utf-8"))
            daemon = Path("/proc") / str(pid)
            executable = (daemon / "exe").readlink().name
        except (OSError, ValueError):
            raise RemoteError("remote_daemon_outside_admitted_group") from None
        if executable != "dockerd":
            raise RemoteError("remote_daemon_outside_admitted_group")
        rel_posix = rel_group.as_posix()
        for process, outside in (
            (Path("/proc/self"), "remote_executor_outside_admitted_group"),
            (daemon, "remote_daemon_outside_admitted_group"),
        ):
            self._verify_process_cgroup(process, outside, rel_posix, is_v2=is_v2)
        return {
            "cpu_max": f"{quota} {period}",
            "memory_max": str(memory),
            "pids_max": str(pids),
            "filesystem_bytes": disk.f_blocks * disk.f_frsize,
            "available_bytes": disk.f_bavail * disk.f_frsize,
        }
