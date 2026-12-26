"""首次安装检查空环境，升级中断时只读核对原服务和数据库。"""

import os
import re
import shlex
import stat
import subprocess
from pathlib import Path

from . import closeout_daemons, containers
from .ledger import RemoteError


def _processes(group, mount, docker_root, unrelated_socket):
    root = Path("/sys/fs/cgroup")
    if not (root / "cgroup.controllers").is_file() or not group.is_relative_to(root):
        raise RemoteError("remote_closeout_cgroup_unverified")
    expected = "0::/" + str(group.relative_to(root))
    mounts = [line.split(" - ", 1) for line in Path("/proc/self/mountinfo").read_text(encoding="utf-8").splitlines()]
    proc = [item for item in mounts if len(item) == 2 and item[0].split()[4] == "/proc" and item[1].split()[0] == "proc"]
    if len(proc) != 1 or any(option.startswith("hidepid=") and option != "hidepid=0"
            for option in (proc[0][0].split()[5] + "," + proc[0][1].split()[2]).split(",")):
        raise RemoteError("remote_closeout_process_visibility_unverified")
    if group.exists():
        def fail(error):
            raise error

        for current, _, _ in os.walk(group, onerror=fail, followlinks=False):
            if (Path(current) / "cgroup.procs").read_text(encoding="utf-8").strip():
                raise RemoteError("remote_closeout_processes_present")
    count, daemons = 0, {}
    for process in Path("/proc").iterdir():
        if not process.name.isdecimal():
            continue
        try:
            groups = (process / "cgroup").read_text(encoding="utf-8").splitlines()
            name = (process / "comm").read_text(encoding="utf-8").strip()
        except FileNotFoundError:
            continue
        count += 1
        if any(line == expected or line.startswith(expected + "/") for line in groups):
            raise RemoteError("remote_closeout_processes_present")
        if name == "dockerd" or name.startswith("containerd"):
            if unrelated_socket is None:
                raise RemoteError("remote_closeout_daemon_scope_unverified")
            daemons[int(process.name)] = name
    scope = closeout_daemons.verify(unrelated_socket, mount, docker_root, daemons) if daemons else None
    return count, scope


def _daemon(resources, unit, docker_root):
    if not isinstance(unit, str) or not re.fullmatch(r"[A-Za-z0-9_:.-]+\.service", unit) or unit.startswith("-"):
        raise RemoteError("remote_closeout_service_unverified")
    result = subprocess.run(["systemctl", "show", "--property=LoadState,ActiveState,UnitFileState,MainPID,Slice,ExecStart",
        "--", unit], capture_output=True, text=True, encoding="utf-8", timeout=10, check=False)
    fields = dict(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)
    if (result.returncode or fields.get("LoadState") not in {"loaded", "masked"}
            or fields.get("ActiveState") != "inactive" or fields.get("UnitFileState") not in {"disabled", "masked"}
            or fields.get("MainPID") != "0" or fields.get("Slice") != resources.parent):
        raise RemoteError("remote_closeout_service_unverified")
    start = fields.get("ExecStart", "")
    if start.count("argv[]=") != 1:
        raise RemoteError("remote_closeout_daemon_identity_unverified")
    arguments = shlex.split(start.split("argv[]=", 1)[1].split(" ; ", 1)[0])
    executable = Path(arguments[0]) if arguments else Path("")
    if (not arguments or not executable.is_absolute() or executable.resolve(strict=True).name != "dockerd"
            or not executable.is_file() or not os.access(executable, os.X_OK)):
        raise RemoteError("remote_closeout_daemon_identity_unverified")
    values = {key: [] for key in ("--data-root", "--pidfile")}
    for index, argument in enumerate(arguments):
        for key in values:
            if argument.startswith(key + "="):
                values[key].append(argument[len(key) + 1:])
            elif argument == key and index + 1 < len(arguments):
                values[key].append(arguments[index + 1])
    if (any(len(value) != 1 or not Path(value[0]).is_absolute() for value in values.values())
            or Path(values["--data-root"][0]).resolve(strict=True) != docker_root
            or Path(values["--pidfile"][0]).resolve(strict=False) != resources.daemon_pid_file.resolve(strict=False)):
        raise RemoteError("remote_closeout_daemon_identity_unverified")
    pid_file = resources.daemon_pid_file
    if pid_file.is_symlink():
        raise RemoteError("remote_closeout_daemon_pid_unverified")
    if pid_file.exists():
        value = pid_file.stat()
        if not stat.S_ISREG(value.st_mode) or value.st_size > 32:
            raise RemoteError("remote_closeout_daemon_pid_unverified")
        raw = pid_file.read_text(encoding="utf-8").strip()
        if not raw.isdecimal() or int(raw) <= 0 or Path("/proc", raw).exists():
            raise RemoteError("remote_closeout_daemon_pid_unverified")
    return {"unit": unit, "load_state": fields["LoadState"], "active_state": fields["ActiveState"],
        "unit_file_state": fields["UnitFileState"], "main_pid": 0, "pid_file_present": pid_file.exists()}


def _filesystem(ledger, resources, docker_root, disk_cap):
    mount = resources.mount
    root = Path(docker_root).resolve(strict=True)
    group = resources.group
    if (not mount.is_mount() or not ledger.directory.resolve().is_relative_to(mount)
            or not root.is_relative_to(mount) or not root.is_dir()
            or resources.parent != group.name or not group.name.endswith(".slice")):
        raise RemoteError("remote_closeout_boundary_unverified")
    device = mount.stat().st_dev
    if any(path.stat().st_dev != device for path in (ledger.directory, ledger.directory / "ledger.sqlite3", root)):
        raise RemoteError("remote_closeout_filesystem_unverified")
    for name in ("ledger.sqlite3-wal", "ledger.sqlite3-shm"):
        path = ledger.directory / name
        if path.exists() and (path.is_symlink() or path.stat().st_dev != device):
            raise RemoteError("remote_closeout_filesystem_unverified")
    filesystem = os.statvfs(mount)
    total = filesystem.f_blocks * filesystem.f_frsize
    if total <= 0 or total > disk_cap:
        raise RemoteError("remote_closeout_filesystem_unverified")
    return root, device, total


def _verify_no_archive_worker(operation_id: str | None, ledger_dir: Path | None = None) -> None:
    """确认本机没有仍在运行的 archive_worker 进程或占用该操作执行目录的文件句柄。"""
    if not operation_id:
        return
    proc_root = Path("/proc")
    if not proc_root.is_dir():
        return
    self_pid = str(os.getpid())
    markers = [f"execution/{operation_id}"]
    if ledger_dir is not None:
        markers.append(str((Path(ledger_dir) / "execution" / operation_id).resolve(strict=False)))
    for entry in proc_root.iterdir():
        if not entry.name.isdecimal() or entry.name == self_pid:
            continue
        try:
            raw_cmd = (entry / "cmdline").read_bytes()
        except OSError:
            continue
        args = [part.decode("utf-8", errors="ignore") for part in raw_cmd.split(b"\x00") if part]
        if any("archive_worker" in arg for arg in args):
            raise RemoteError("remote_closeout_processes_present")
        fd_dir = entry / "fd"
        try:
            fds = list(fd_dir.iterdir())
        except OSError:
            continue
        for fd_link in fds:
            try:
                target = os.readlink(fd_link)
            except OSError:
                continue
            if any(marker in target for marker in markers):
                raise RemoteError("remote_closeout_processes_present")


def _is_temp_artifact_file(name: str) -> bool:
    return (
        name.endswith(".part")
        or name.endswith(".docker.tar")
        or name.endswith(".tmp")
        or ".tmp-" in name
    )


def _fsync_dir(directory: Path) -> None:
    try:
        fd = os.open(directory, os.O_RDONLY | getattr(os, "O_CLOEXEC", 0))
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def _cleanup_and_inspect_temp_files(ledger_dir: Path, operation_id: str | None) -> dict:
    """确认无活跃进程后清理 execution/<operation_id> 下的临时文件并统计残留情况。"""
    stats = {
        "cleaned_files": 0,
        "cleaned_bytes": 0,
        "remaining_files": 0,
        "remaining_bytes": 0,
    }
    if not operation_id:
        return stats
    op_dir = Path(ledger_dir) / "execution" / operation_id
    if not op_dir.exists():
        return stats
    if op_dir.is_symlink() or not op_dir.is_dir():
        raise RemoteError("remote_closeout_filesystem_unverified")

    touched_dirs: set[Path] = set()
    for current, _, files in os.walk(op_dir, followlinks=False):
        current_path = Path(current)
        if current_path.is_symlink():
            raise RemoteError("remote_closeout_filesystem_unverified")
        for filename in files:
            entry = current_path / filename
            try:
                info = entry.lstat()
            except FileNotFoundError:
                continue
            if not stat.S_ISREG(info.st_mode):
                continue
            if _is_temp_artifact_file(filename):
                try:
                    entry.unlink()
                    stats["cleaned_files"] += 1
                    stats["cleaned_bytes"] += info.st_size
                    touched_dirs.add(current_path)
                except FileNotFoundError:
                    continue
            else:
                stats["remaining_files"] += 1
                stats["remaining_bytes"] += info.st_size
    for directory in touched_dirs:
        _fsync_dir(directory)
    return stats


def collect_upgrade(backend, docker_root, disk_cap, plan, *, operation_id: str | None = None):
    resources, docker = backend.resources, backend.docker
    root, device, total = _filesystem(backend.ledger, resources, docker_root, disk_cap)
    _verify_no_archive_worker(operation_id, backend.ledger.directory)
    temp_stats = _cleanup_and_inspect_temp_files(backend.ledger.directory, operation_id)
    pid = closeout_daemons.verify_running(docker.endpoint, resources.daemon_pid_file, root)
    facts = {
        "docker_root": str(root),
        "device": device,
        "filesystem_bytes": total,
        "daemon_pid": pid,
        "temp_files": temp_stats,
    }
    if role := containers.database_service(plan):
        if role in plan.normalized_spec.services:
            database = docker.inspect(plan.binding.namespace + "-" + role)
            volume = containers.check_database_mount(docker, plan, database)
            facts.update(database_container=database["Id"], database_volume=volume)
    return facts


def collect(ledger, resources, docker_root, unit, disk_cap, unrelated_socket=None, *, operation_id: str | None = None):
    try:
        root, device, total = _filesystem(ledger, resources, docker_root, disk_cap)
        _verify_no_archive_worker(operation_id, ledger.directory)
        temp_stats = _cleanup_and_inspect_temp_files(ledger.directory, operation_id)
        mount, group = resources.mount, resources.group
        for name in ("containers", "volumes"):
            directory = root / name
            if directory.is_symlink() or not directory.is_dir() or directory.stat().st_dev != device:
                raise RemoteError("remote_closeout_runtime_objects_unverified")
            for entry in directory.iterdir():
                value = entry.lstat()
                if name == "volumes" and value.st_dev == device:
                    if entry.name == "metadata.db" and stat.S_ISREG(value.st_mode):
                        continue
                    if entry.name == "backingFsBlockDev" and stat.S_ISBLK(value.st_mode) and value.st_rdev == device:
                        continue
                raise RemoteError("remote_closeout_runtime_objects_present")
        daemon = _daemon(resources, unit, root)
        count, scope = _processes(group, mount, root, unrelated_socket)
        evidence = {"mount": str(mount), "device": device, "filesystem_bytes": total, "docker_root": str(root),
            "containers_empty": True, "business_volumes_empty": True, "cgroup": str(group),
            "cgroup_present": group.exists(), "processes_scanned": count, "daemon": daemon,
            "temp_files": temp_stats}
        if scope is not None:
            evidence["unrelated_docker_scope"] = scope
        return evidence
    except (OSError, ValueError, subprocess.SubprocessError):
        raise RemoteError("remote_closeout_physical_evidence_unavailable") from None
