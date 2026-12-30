"""Portable Linux runtime state paths, service UID/GID, and local socket resolution.

All defaults remain 100% compatible with the controlled `/home/cloudhelm/.local/state/cloudhelm`,
UID 1000, and `/run/cloudhelm-resource-control.sock` conventions while allowing explicit overrides
via environment variables (`CLOUDHELM_STATE_ROOT`, `CLOUDHELM_RUNTIME_UID`,
`CLOUDHELM_RUNTIME_GID`, `CLOUDHELM_RESOURCE_CONTROL_SOCKET`) or the current Linux user account.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
import re
import stat
import sys

try:
    import pwd
except ImportError:  # pragma: no cover - Windows static analysis/imports
    pwd = None  # type: ignore[assignment]

DEFAULT_RESOURCE_CONTROL_SOCKET = "/run/cloudhelm-resource-control.sock"
_MIN_SERVICE_ID = 1000
_MAX_SERVICE_ID = 65534
_NATIVE_FILESYSTEMS = {"ext2", "ext3", "ext4", "xfs", "btrfs", "f2fs", "tmpfs", "overlay"}


class PrivatePathError(ValueError):
    """固定错误分类，不暴露路径内容或底层系统诊断。"""


def validate_destination(value: str) -> Path:
    """校验 Linux 本地绝对文件路径，禁止空字节、换行、相对段及超深层级。"""
    if sys.platform != "linux":
        raise PrivatePathError("private_path_linux_required")
    if (not isinstance(value, str) or not 1 <= len(value) <= 4096
            or any(character in value for character in "\x00\r\n") or value.startswith("//")):
        raise PrivatePathError("private_path_invalid")
    path = Path(value)
    if not path.is_absolute() or path.name in {"", ".", ".."} or ".." in path.parts or len(path.parts) > 64:
        raise PrivatePathError("private_path_invalid")
    return path


def _unescape_mount(value: str) -> str:
    return re.sub(r"\\([0-7]{3})", lambda match: chr(int(match.group(1), 8)), value)


def _require_native(directory_fd: int) -> None:
    actual = os.readlink(f"/proc/self/fd/{directory_fd}")
    if not actual.startswith("/") or actual.endswith(" (deleted)"):
        raise PrivatePathError("private_directory_invalid")
    matches = []
    for line in Path("/proc/self/mountinfo").read_text(encoding="utf-8").splitlines():
        left, right = line.split(" - ", 1)
        mount = _unescape_mount(left.split()[4])
        if mount == "/" or actual == mount or actual.startswith(mount.rstrip("/") + "/"):
            matches.append((len(mount), right.split()[0]))
    if not matches or max(matches)[1] not in _NATIVE_FILESYSTEMS:
        raise PrivatePathError("private_native_filesystem_required")


def _open_private_directory(path: Path) -> int:
    """逐级无符号链接跟随地打开或创建 0700 私有目录，并校验所在原生文件系统。"""
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    descriptor = os.open("/", flags)
    try:
        for component in path.parts[1:]:
            try:
                child = os.open(component, flags, dir_fd=descriptor)
            except FileNotFoundError:
                _require_native(descriptor)
                try:
                    os.mkdir(component, 0o700, dir_fd=descriptor)
                except FileExistsError:
                    pass
                child = os.open(component, flags, dir_fd=descriptor)
            os.close(descriptor)
            descriptor = child
        info = os.fstat(descriptor)
        if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
            raise PrivatePathError("private_directory_permissions_invalid")
        _require_native(descriptor)
        return descriptor
    except BaseException:
        os.close(descriptor)
        raise


def observed_host_id() -> str:
    """Runner 和 Remote Agent 共用 Linux 主机标识。虚拟机的物理预算另由维护人员核对。"""
    value = Path("/etc/machine-id").read_text(encoding="utf-8").strip()
    if len(value) != 32 or any(c not in "0123456789abcdef" for c in value):
        raise ValueError("resource_host_identity_unavailable")
    return "linux-host-" + hashlib.sha256(value.encode("ascii")).hexdigest()


def _parse_service_id(raw: str | None, *, label: str) -> int | None:
    if raw is None or not raw.strip():
        return None
    text = raw.strip()
    if not text.isascii() or not text.isdigit():
        raise ValueError(f"{label}_invalid")
    value = int(text)
    if not _MIN_SERVICE_ID <= value <= _MAX_SERVICE_ID:
        raise ValueError(f"{label}_out_of_range")
    return value


def runtime_uid() -> int:
    """Resolve the non-root Linux service UID for state ownership and peer checks."""
    explicit = _parse_service_id(os.environ.get("CLOUDHELM_RUNTIME_UID"), label="runtime_uid")
    if explicit is not None:
        return explicit
    if os.name == "posix" and hasattr(os, "getuid"):
        current = os.getuid()
        if current != 0:
            return current
        sudo_uid = _parse_service_id(os.environ.get("SUDO_UID"), label="sudo_uid")
        if sudo_uid is not None:
            return sudo_uid
    return 1000


def runtime_gid() -> int:
    """Resolve the non-root Linux service GID for state ownership and socket group."""
    explicit = _parse_service_id(os.environ.get("CLOUDHELM_RUNTIME_GID"), label="runtime_gid")
    if explicit is not None:
        return explicit
    if os.name == "posix" and hasattr(os, "getgid"):
        if hasattr(os, "getuid") and os.getuid() != 0:
            return os.getgid()
        sudo_gid = _parse_service_id(os.environ.get("SUDO_GID"), label="sudo_gid")
        if sudo_gid is not None:
            return sudo_gid
    if pwd is not None:
        try:
            return pwd.getpwuid(runtime_uid()).pw_gid
        except KeyError:
            pass
    return runtime_uid()


def _home_for_runtime_user() -> Path:
    if pwd is not None:
        try:
            return Path(pwd.getpwuid(runtime_uid()).pw_dir)
        except KeyError:
            pass
    return Path.home()


def state_root() -> Path:
    """Resolve the Linux-native private state root directory."""
    explicit = os.environ.get("CLOUDHELM_STATE_ROOT")
    if explicit is not None and explicit.strip():
        raw = explicit.strip()
        if "\x00" in raw or not raw.startswith("/") or ".." in Path(raw).parts:
            raise ValueError("cloudhelm_state_root_invalid")
        return Path(raw)
    xdg = os.environ.get("XDG_STATE_HOME")
    if xdg is not None and xdg.strip() and xdg.strip().startswith("/"):
        raw_xdg = xdg.strip()
        if "\x00" not in raw_xdg and ".." not in Path(raw_xdg).parts:
            return Path(raw_xdg) / "cloudhelm"
    return _home_for_runtime_user() / ".local" / "state" / "cloudhelm"


def state_path(*parts: str) -> Path:
    return state_root().joinpath(*parts)


def resource_control_socket() -> str:
    """Resolve the local ResourceHost Unix control socket path."""
    explicit = os.environ.get("CLOUDHELM_RESOURCE_CONTROL_SOCKET")
    if explicit is None or not explicit.strip():
        return DEFAULT_RESOURCE_CONTROL_SOCKET
    raw = explicit.strip()
    if ("\x00" in raw or not raw.startswith("/") or ".." in Path(raw).parts
            or len(raw.encode("utf-8")) > 107):
        raise ValueError("resource_control_socket_invalid")
    return raw
