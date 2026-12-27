"""通用多服务候选容器栈运行时，供预览、正式验收与发布前校验共用。"""

from __future__ import annotations

from dataclasses import dataclass
from graphlib import CycleError, TopologicalSorter
import hashlib
from http.client import HTTPConnection, HTTPException
import ipaddress
import json
import os
from pathlib import Path, PurePosixPath
import re
import secrets
import shutil
import socket
import stat
import time
from urllib.parse import quote

from .artifact_environment_docker import METHOD, docker, engine, stop as stop_container
from .candidate_preview_journal import read, write
from .preview_network import (
    IPV6_DISABLED, TOPOLOGY_LABEL, addresses, enabled as preview_enabled, encode_topology, endpoint,
)
from modules.builds.toolchain import DockerClient, ProbeFailure

DEFAULT_MEMORY_MIB = 1024
DEFAULT_CPU_MILLICORES = 1000
DEFAULT_PIDS_LIMIT = 256
MIN_MEMORY_BYTES = 64 * 1024**2
MIN_CPU_MILLICORES = 50
MIN_PIDS_LIMIT = 16
CPU_PERIOD = 100_000
ROOT_ENTRYPOINT_CAPS = ("CHOWN", "DAC_OVERRIDE", "FOWNER", "SETGID", "SETUID", "NET_BIND_SERVICE")
_SERVICE_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,62}$")
_URL_PORT_RE = re.compile(r"https?://[^/\s:]+:([0-9]{1,5})(?:[/?#\s\"']|$)")
_DURATION_FACTORS = {"ns": 1, "us": 1000, "ms": 10**6, "s": 10**9, "m": 60 * 10**9, "h": 3600 * 10**9}

_CONTAINER_HTTP_PROBE_SCRIPT = (
    'if command -v python3 >/dev/null 2>&1; then '
    'python3 -c "import os,urllib.error,urllib.request\n'
    'class R(urllib.request.HTTPRedirectHandler):\n'
    ' def redirect_request(self,req,fp,code,msg,headers,newurl): return None\n'
    'o=urllib.request.build_opener(R)\n'
    'req=urllib.request.Request(os.environ[\'PROBE_URL\'],method=os.environ.get(\'PROBE_METHOD\',\'GET\'))\n'
    'try:\n r=o.open(req,timeout=2); b=r.read(65536); print(\'CHPROBE\',r.status,len(b))\n'
    'except urllib.error.HTTPError as e:\n b=e.read(65536); print(\'CHPROBE\',e.code,len(b))"; '
    'elif command -v python >/dev/null 2>&1; then '
    'python -c "import os,urllib.error,urllib.request\n'
    'class R(urllib.request.HTTPRedirectHandler):\n'
    ' def redirect_request(self,req,fp,code,msg,headers,newurl): return None\n'
    'o=urllib.request.build_opener(R)\n'
    'req=urllib.request.Request(os.environ[\'PROBE_URL\'],method=os.environ.get(\'PROBE_METHOD\',\'GET\'))\n'
    'try:\n r=o.open(req,timeout=2); b=r.read(65536); print(\'CHPROBE\',r.status,len(b))\n'
    'except urllib.error.HTTPError as e:\n b=e.read(65536); print(\'CHPROBE\',e.code,len(b))"; '
    'elif command -v node >/dev/null 2>&1; then '
    'node -e "fetch(process.env.PROBE_URL,{method:process.env.PROBE_METHOD||\'GET\',redirect:\'manual\',signal:AbortSignal.timeout(2000)})'
    '.then(async r=>{const b=await r.arrayBuffer();console.log(\'CHPROBE\',r.status,b.byteLength)})'
    '.catch(()=>process.exit(1))"; '
    'elif command -v curl >/dev/null 2>&1; then '
    'curl -sS -m 2 -X "${PROBE_METHOD:-GET}" -o /dev/null -w "CHPROBE %{http_code} %{size_download}\\n" "$PROBE_URL"; '
    'elif [ -x /bin/busybox ]; then '
    '/bin/busybox wget -S -T 2 -O - "$PROBE_URL"; '
    'elif command -v wget >/dev/null 2>&1; then '
    'wget -S -T 2 -O - "$PROBE_URL"; '
    'else exit 127; fi'
)


@dataclass(frozen=True)
class _PreviewEntry:
    name: str
    service: str
    container_port: int
    mode: str
    health_path: str
    docs_path: str | None


@dataclass(frozen=True)
class _MigrationSpec:
    service: str
    command: tuple[str, ...]
    version_command: tuple[str, ...] | None
    database_service: str | None


@dataclass(frozen=True)
class _SeedSpec:
    command: tuple[str, ...]
    service: str
    working_dir: str
    timeout_seconds: int


@dataclass(frozen=True)
class _ServiceLimit:
    memory_bytes: int
    cpu_millicores: int
    pids_limit: int

    @property
    def cpu_quota(self) -> int:
        return self.cpu_millicores * CPU_PERIOD // 1000


@dataclass(frozen=True)
class _MountFile:
    kind: str
    filename: str
    target: str
    mode: str
    content: bytes | None


@dataclass(frozen=True)
class _TargetUser:
    raw: str
    is_root: bool
    is_numeric: bool
    uid: int | None
    gid: int | None


def _get(obj, key, default=None):
    return obj.get(key, default) if isinstance(obj, dict) else getattr(obj, key, default)


def _check_safe_mount_target(target: str) -> str:
    if not isinstance(target, str) or not target.startswith("/") or target == "/":
        raise ProbeFailure("candidate_preview_mount_target_invalid")
    parsed = PurePosixPath(target)
    lowered = target.lower()
    if ".." in parsed.parts or "docker.sock" in lowered or "/var/run/docker" in lowered:
        raise ProbeFailure("candidate_preview_mount_target_invalid")
    return target


def _parse_target_user(raw: str | None) -> _TargetUser:
    cleaned = (raw or "").strip()
    if not cleaned or cleaned in {"0", "0:0", "root", "root:root"}:
        return _TargetUser(raw=cleaned, is_root=True, is_numeric=True, uid=0, gid=0)
    parts = cleaned.split(":", 1)
    if parts[0].isdigit() and (len(parts) == 1 or parts[1].isdigit()):
        uid = int(parts[0])
        gid = int(parts[1]) if len(parts) == 2 else uid
        return _TargetUser(raw=cleaned, is_root=(uid == 0), is_numeric=True, uid=uid, gid=gid)
    return _TargetUser(raw=cleaned, is_root=False, is_numeric=False, uid=None, gid=None)


def _docker_healthcheck(check) -> dict:
    def _ns(duration: str) -> int:
        unit = duration.lstrip("0123456789")
        return int(duration.removesuffix(unit)) * _DURATION_FACTORS[unit]

    return {
        "Test": ["NONE"] if check.disable else list(check.test),
        "Interval": _ns(check.interval or "5s"),
        "Timeout": _ns(check.timeout or "3s"),
        "Retries": check.retries if check.retries is not None else 3,
        "StartPeriod": _ns(check.start_period or "5s"),
    }


def _has_enabled_healthcheck(spec) -> bool:
    check = getattr(spec, "healthcheck", None)
    return bool(check is not None and not getattr(check, "disable", False) and getattr(check, "test", ()))


def _normalize_entries(preview_entries, services: dict) -> tuple[_PreviewEntry, ...]:
    items: list[_PreviewEntry] = []
    seen_names: set[str] = set()
    for raw in preview_entries or ():
        name = _get(raw, "name")
        service = _get(raw, "service")
        port = _get(raw, "container_port", _get(raw, "port"))
        mode = _get(raw, "mode", "web_http")
        health_path = _get(raw, "health_path", "/") or "/"
        docs_path = _get(raw, "docs_path")
        if (
            not isinstance(name, str)
            or not _SERVICE_NAME_RE.fullmatch(name)
            or name in seen_names
            or service not in services
            or type(port) is not int
            or not 1 <= port <= 65535
            or mode not in {"web_http", "api_http"}
        ):
            raise ProbeFailure("candidate_preview_entry_invalid")
        seen_names.add(name)
        items.append(_PreviewEntry(name=name, service=service, container_port=port,
                                   mode=mode, health_path=health_path, docs_path=docs_path))
    return tuple(items)


def _normalize_migration(migration_config, services: dict) -> _MigrationSpec | None:
    if migration_config is None:
        return None
    service = _get(migration_config, "service")
    command = tuple(_get(migration_config, "command") or ())
    raw_version = _get(migration_config, "version_command")
    version_command = tuple(raw_version) if raw_version else None
    database_service = _get(migration_config, "database_service")
    if (
        service not in services
        or not command
        or any(not isinstance(part, str) or not part for part in command)
        or (database_service is not None and database_service not in services)
    ):
        raise ProbeFailure("candidate_preview_migration_config_invalid")
    return _MigrationSpec(service=service, command=command,
                          version_command=version_command, database_service=database_service)


def _normalize_seed(seed_command, services: dict, default_service: str) -> _SeedSpec | None:
    if seed_command is None:
        return None
    command = tuple(_get(seed_command, "command") or ())
    service = _get(seed_command, "service") or default_service
    working_dir = _get(seed_command, "working_dir", ".") or "."
    timeout_seconds = int(_get(seed_command, "timeout_seconds", 60) or 60)
    if (
        service not in services
        or not command
        or any(not isinstance(part, str) or not part for part in command)
        or not 1 <= timeout_seconds <= 600
    ):
        raise ProbeFailure("candidate_preview_seed_config_invalid")
    return _SeedSpec(command=command, service=service, working_dir=working_dir, timeout_seconds=timeout_seconds)


def _service_order(services: dict, migration: _MigrationSpec | None) -> tuple[str, ...]:
    graph: dict[str, set[str]] = {name: set(spec.depends_on or ()) for name, spec in services.items()}
    if migration is not None and migration.database_service and migration.database_service != migration.service:
        graph[migration.service].add(migration.database_service)
    sorter = TopologicalSorter(graph)
    try:
        sorter.prepare()
    except CycleError:
        raise ProbeFailure("candidate_preview_dependency_cycle") from None
    order: list[str] = []
    while sorter.is_active():
        layer = sorted(sorter.get_ready())
        order.extend(layer)
        sorter.done(*layer)
    return tuple(order)


def _scale_dimension(values: dict[str, int], cap: int, floor: int) -> dict[str, int]:
    if not values:
        return {}
    if len(values) * floor > cap:
        raise ProbeFailure("candidate_preview_resource_limit_exceeded")
    total = sum(values.values())
    if total <= cap:
        return dict(values)
    scaled = {role: max(floor, (val * cap) // total) for role, val in values.items()}
    excess = sum(scaled.values()) - cap
    if excess > 0:
        for role in sorted(scaled, key=lambda key: (-scaled[key], key)):
            reducible = scaled[role] - floor
            if reducible <= 0:
                continue
            delta = min(reducible, excess)
            scaled[role] -= delta
            excess -= delta
            if excess == 0:
                break
    return scaled


def _resolve_resource_limits(
    services: dict,
    resource_limits: dict | None,
    default_resource_limit,
    group,
) -> dict[str, _ServiceLimit]:
    def_mem = int(_get(default_resource_limit, "memory_mib", DEFAULT_MEMORY_MIB)) if default_resource_limit else DEFAULT_MEMORY_MIB
    def_cpu = int(_get(default_resource_limit, "cpu_millicores", DEFAULT_CPU_MILLICORES)) if default_resource_limit else DEFAULT_CPU_MILLICORES
    def_pids = int(_get(default_resource_limit, "pids_limit", DEFAULT_PIDS_LIMIT)) if default_resource_limit else DEFAULT_PIDS_LIMIT

    mems: dict[str, int] = {}
    cpus: dict[str, int] = {}
    pids: dict[str, int] = {}
    overrides = resource_limits or {}
    for role, spec in services.items():
        override = overrides.get(role)
        if override is not None:
            mem = int(_get(override, "memory_mib", def_mem)) * 1024**2
            cpu = int(_get(override, "cpu_millicores", def_cpu))
            pid = int(_get(override, "pids_limit", def_pids))
        else:
            mem = getattr(spec, "mem_limit_bytes", None) or (def_mem * 1024**2)
            cpu = getattr(spec, "cpus_millicores", None) or def_cpu
            pid = getattr(spec, "pids_limit", None) or def_pids
        mems[role] = max(MIN_MEMORY_BYTES, int(mem))
        cpus[role] = max(MIN_CPU_MILLICORES, int(cpu))
        pids[role] = max(MIN_PIDS_LIMIT, int(pid))

    hard = getattr(getattr(getattr(group, "request", None), "resources", None), "hard_limits", None)
    cap_mem_mib = getattr(hard, "memory_mib", None)
    cap_cpu = getattr(hard, "cpu_millicores", None)
    cap_pids = getattr(hard, "pids", None)
    if isinstance(cap_mem_mib, int) and cap_mem_mib > 0:
        mems = _scale_dimension(mems, cap_mem_mib * 1024**2, MIN_MEMORY_BYTES)
    if isinstance(cap_cpu, int) and cap_cpu > 0:
        cpus = _scale_dimension(cpus, cap_cpu, MIN_CPU_MILLICORES)
    if isinstance(cap_pids, int) and cap_pids > 0:
        pids = _scale_dimension(pids, cap_pids, MIN_PIDS_LIMIT)
    return {
        role: _ServiceLimit(memory_bytes=mems[role], cpu_millicores=cpus[role], pids_limit=pids[role])
        for role in services
    }


def _normalize_mount_files(
    services: dict,
    secret_files: dict[str, list[dict]] | None,
    config_files: dict[str, list[dict]] | None,
) -> dict[str, tuple[_MountFile, ...]]:
    grouped: dict[str, tuple[_MountFile, ...]] = {}
    for role, spec in services.items():
        seen_targets = {mount.target for mount in (getattr(spec, "volumes", ()) or ())}
        entries: list[tuple[str, str, str, bytes | None]] = []
        for kind, raw_list, default_mode, allowed_modes in (
            ("secret", (secret_files or {}).get(role) or (), "0400", {"0400", "0440"}),
            ("config", (config_files or {}).get(role) or (), "0444", {"0400", "0440", "0444"}),
        ):
            for item in raw_list:
                target = _check_safe_mount_target(item["target"])
                if target in seen_targets:
                    raise ProbeFailure("candidate_preview_mount_target_conflict")
                mode = str(item.get("mode") or default_mode)
                if mode not in allowed_modes:
                    raise ProbeFailure("candidate_preview_mount_mode_invalid")
                raw_content = item.get("content")
                if raw_content is None:
                    content = None
                elif isinstance(raw_content, bytes):
                    content = raw_content
                elif isinstance(raw_content, str):
                    content = raw_content.encode("utf-8")
                else:
                    raise ProbeFailure("candidate_preview_mount_content_invalid")
                seen_targets.add(target)
                entries.append((target, kind, mode, content))
        entries.sort(key=lambda row: row[0])
        files: list[_MountFile] = []
        for idx, (target, kind, mode, content) in enumerate(entries):
            ext = "sec" if kind == "secret" else "cfg"
            files.append(_MountFile(kind=kind, filename=f"{kind}-{idx}.{ext}", target=target, mode=mode, content=content))
        grouped[role] = tuple(files)
    return grouped


def _resolve_service_env(spec, overrides: dict[str, str] | None) -> dict[str, str]:
    merged = dict(getattr(spec, "environment", {}) or {})
    extra = dict(overrides or {})
    if extra:
        def _replace(match: re.Match[str]) -> str:
            key = match.group(1)
            return extra[key] if key in extra else match.group(0)

        for key, value in list(merged.items()):
            if isinstance(value, str) and "${" in value:
                merged[key] = re.sub(r"\$\{([A-Z][A-Z0-9_]{0,63})\}", _replace, value)
        merged.update(extra)
    return merged


def _atomic_write_file(path: Path, data: bytes, mode: int) -> None:
    if path.is_symlink():
        raise ProbeFailure("candidate_preview_mount_path_invalid")
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(6)}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
            os.fchmod(stream.fileno(), mode)
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)


def _adapt_readonly_mount_permissions(role_dir: Path, file_path: Path, mode_str: str, target_user: _TargetUser) -> None:
    base_mode = int(mode_str, 8)
    euid = os.geteuid()
    if target_user.is_numeric and target_user.uid == euid:
        os.chmod(role_dir, 0o700)
        os.chmod(file_path, base_mode)
        return
    if target_user.is_numeric and euid == 0 and target_user.uid is not None and target_user.gid is not None:
        os.chmod(role_dir, 0o750)
        os.chown(role_dir, 0, target_user.gid)
        os.chown(file_path, target_user.uid, target_user.gid)
        os.chmod(file_path, base_mode)
        return
    groups = {os.getegid()} | set(os.getgroups())
    if target_user.is_numeric and target_user.gid in groups:
        os.chmod(role_dir, 0o750)
        os.chown(role_dir, -1, target_user.gid)
        os.chown(file_path, -1, target_user.gid)
        os.chmod(file_path, base_mode | 0o040)
        return
    # 非 root Runner 面对不同 UID/具名用户时，父工作目录保持 0700 隔离，仅向挂载目标文件授予只读权限避免 EACCES。
    os.chmod(role_dir, 0o750)
    os.chmod(file_path, base_mode | 0o044)


def _proc_port_listening(pid: int, port: int) -> bool:
    port_hex = f"{port:04X}"
    for table in ("tcp", "tcp6"):
        path = Path(f"/proc/{pid}/net/{table}")
        if not path.is_file():
            continue
        try:
            lines = path.read_text(encoding="utf-8").splitlines()[1:]
        except OSError:
            continue
        for line in lines:
            fields = line.split()
            if len(fields) >= 4 and fields[3] == "0A" and fields[1].rsplit(":", 1)[-1].upper() == port_hex:
                return True
    return False


class CandidatePreviewDocker:
    """在隔离桥接网络与资源组边界内编排任意多服务容器栈。"""

    def __init__(
        self,
        operation_id: str,
        binding_digest: str,
        group,
        directory: Path,
        artifacts: dict,
        *,
        services: dict,
        output_roles: tuple[str, ...],
        preview_entries: tuple = (),
        migration_config=None,
        runtime_env: dict[str, dict[str, str]] | None = None,
        secret_files: dict[str, list[dict]] | None = None,
        config_files: dict[str, list[dict]] | None = None,
        seed_command=None,
        resource_limits: dict | None = None,
        default_resource_limit=None,
        network_mode: str = "preview",
        http_probes: tuple = (),
    ):
        if not services:
            raise ProbeFailure("candidate_preview_services_required")
        if network_mode not in {"preview", "verification", "validation"}:
            raise ProbeFailure("candidate_preview_network_mode_invalid")
        self.operation_id = operation_id
        self.binding_digest = binding_digest
        self.group = group
        self.directory = Path(directory)
        self.artifacts = artifacts
        self.services = services
        self.output_roles = tuple(output_roles) if output_roles else tuple(services)
        self.network_mode = network_mode
        self.http_probes = tuple(http_probes or ())
        self.preview_entries = _normalize_entries(preview_entries, services)
        self.migration_config = _normalize_migration(migration_config, services)
        self.service_order = _service_order(services, self.migration_config)
        default_seed_service = (
            self.preview_entries[0].service
            if self.preview_entries
            else (self.migration_config.service if self.migration_config else self.service_order[0])
        )
        self.seed_command = _normalize_seed(seed_command, services, default_seed_service)
        self.runtime_env = {role: _resolve_service_env(spec, (runtime_env or {}).get(role)) for role, spec in services.items()}
        self.mount_files = _normalize_mount_files(services, secret_files, config_files)
        self.service_limits = _resolve_resource_limits(services, resource_limits, default_resource_limit, group)

        if self.migration_config is not None:
            self.migration_role: str | None = "cloudhelm-migration" if "migration" in services else "migration"
            roles: list[str] = []
            for role in self.service_order:
                if role == self.migration_config.service:
                    roles.append(self.migration_role)
                roles.append(role)
            self.roles = tuple(roles)
        else:
            self.migration_role = None
            self.roles = self.service_order
        self.network_roles = self.roles

        kind = re.sub(r"[^a-z0-9-]", "-", operation_id.rsplit("-", 1)[0].lower()).strip("-")[:32] or "stack"
        self.name = kind + "-" + hashlib.sha256(operation_id.encode("utf-8")).hexdigest()[:32]
        self.labels = {
            "cloudhelm.method": METHOD,
            "cloudhelm.operation_id": operation_id,
            "cloudhelm.scope": "candidate-" + kind,
            "cloudhelm.input_binding": binding_digest,
        }
        self.network_id: str | None = None
        self.containers: dict[str, str] = {}
        self._image_cache: dict[str, dict] = {}

    def _actual_role(self, role: str) -> str:
        if self.migration_role is not None and role == self.migration_role:
            return self.migration_config.service
        return role

    def _image_info(self, role: str) -> dict:
        actual_role = self._actual_role(role)
        cached = self._image_cache.get(actual_role)
        if cached is not None:
            return cached
        info = engine("GET", "/images/" + self.artifacts[actual_role].manifest_digest + "/json")
        self._image_cache[actual_role] = info
        return info

    def _target_user(self, role: str) -> _TargetUser:
        actual_role = self._actual_role(role)
        spec = self.services[actual_role]
        if getattr(spec, "user", None):
            return _parse_target_user(spec.user)
        image_user = (self._image_info(actual_role).get("Config") or {}).get("User")
        return _parse_target_user(image_user)

    def _ports_for_service(self, role: str) -> tuple[int, ...]:
        ports: list[int] = []

        def _add(port: int | None) -> None:
            if type(port) is int and 1 <= port <= 65535 and port not in ports:
                ports.append(port)

        for entry in self.preview_entries:
            if entry.service == role:
                _add(entry.container_port)
        spec = self.services[role]
        for item in getattr(spec, "ports", ()) or ():
            _add(item.target)
        for probe in self.http_probes:
            if probe.get("service") == role:
                _add(probe.get("port"))
        exposed = (self._image_info(role).get("Config") or {}).get("ExposedPorts") or {}
        for raw_key in sorted(exposed):
            head = str(raw_key).split("/", 1)[0]
            if head.isdigit():
                _add(int(head))
        env_port = self.runtime_env.get(role, {}).get("PORT")
        if isinstance(env_port, str) and env_port.isdigit():
            _add(int(env_port))
        check = getattr(spec, "healthcheck", None)
        if check and not check.disable:
            for part in check.test:
                for match in _URL_PORT_RE.finditer(part):
                    _add(int(match.group(1)))
        return tuple(ports)

    def _entry_target_pairs(self) -> tuple[tuple[str, int], ...]:
        pairs: list[tuple[str, int]] = []
        for entry in self.preview_entries:
            pair = (entry.service, entry.container_port)
            if pair not in pairs:
                pairs.append(pair)
        if pairs:
            return tuple(pairs)
        for probe in self.http_probes:
            svc, port = probe.get("service"), probe.get("port")
            if svc in self.services and type(port) is int and 1 <= port <= 65535:
                pair = (svc, port)
                if pair not in pairs:
                    pairs.append(pair)
        if pairs:
            return tuple(pairs)
        for role in self.service_order:
            role_ports = self._ports_for_service(role)
            if role_ports:
                pairs.append((role, role_ports[0]))
        if not pairs:
            raise ProbeFailure("candidate_preview_entry_required")
        return tuple(pairs[:8])

    def _internal_edges(self) -> tuple[tuple[str, str, int], ...]:
        edges: list[tuple[str, str, int]] = []

        def _connect(source: str, target: str) -> None:
            if source == target:
                return
            target_ports = self._ports_for_service(target)
            if target_ports:
                for port in target_ports:
                    edges.append((source, target, port))
            else:
                edges.append((source, target, 0))

        for source, spec in self.services.items():
            for dep in (spec.depends_on or {}):
                _connect(source, dep)
        if self.migration_role is not None and self.migration_config is not None:
            mig_deps = set(self.services[self.migration_config.service].depends_on or ())
            if self.migration_config.database_service:
                mig_deps.add(self.migration_config.database_service)
            for dep in sorted(mig_deps):
                _connect(self.migration_role, dep)
                _connect(self.migration_config.service, dep)
        return tuple(dict.fromkeys(edges))

    def _network_labels(self) -> dict[str, str]:
        labels = dict(self.labels)
        if preview_enabled(self.group):
            labels[TOPOLOGY_LABEL] = encode_topology(
                self.network_roles,
                self._entry_target_pairs(),
                self._internal_edges(),
            )
        return labels

    def _expected_mounts(self, role: str) -> list[dict]:
        actual_role = self._actual_role(role)
        spec = self.services[actual_role]
        mounts: list[dict] = []
        for volume in getattr(spec, "volumes", ()) or ():
            mounts.append({
                "Type": "bind",
                "Source": str(self.directory / "volumes" / volume.source),
                "Target": volume.target,
                "ReadOnly": bool(volume.read_only),
            })
        role_dir = self.directory / "mounted" / actual_role
        for item in self.mount_files.get(actual_role, ()):
            mounts.append({
                "Type": "bind",
                "Source": str(role_dir / item.filename),
                "Target": item.target,
                "ReadOnly": True,
            })
        return mounts

    def _prepare_mounts(self) -> None:
        volumes_root = self.directory / "volumes"
        mounted_root = self.directory / "mounted"
        for role in self.service_order:
            spec = self.services[role]
            target_user = self._target_user(role)
            for volume in getattr(spec, "volumes", ()) or ():
                volumes_root.mkdir(mode=0o700, exist_ok=True)
                vol_dir = volumes_root / volume.source
                vol_dir.mkdir(mode=0o700, exist_ok=True)
                if not volume.read_only:
                    if os.geteuid() == 0 and target_user.is_numeric and target_user.uid is not None and target_user.gid is not None:
                        os.chown(vol_dir, target_user.uid, target_user.gid)
                        os.chmod(vol_dir, 0o700)
                    elif not (target_user.is_numeric and target_user.uid == os.geteuid()):
                        os.chmod(vol_dir, 0o777)
            files = self.mount_files.get(role, ())
            if not files:
                continue
            mounted_root.mkdir(mode=0o700, exist_ok=True)
            role_dir = mounted_root / role
            role_dir.mkdir(mode=0o700, exist_ok=True)
            for item in files:
                if item.content is None:
                    raise ProbeFailure("candidate_preview_mount_content_missing")
                host_path = role_dir / item.filename
                _atomic_write_file(host_path, item.content, int(item.mode, 8))
                _adapt_readonly_mount_permissions(role_dir, host_path, item.mode, target_user)

    def _discover(self) -> None:
        filters = quote(
            json.dumps(
                {"label": ["cloudhelm.method=" + METHOD, "cloudhelm.operation_id=" + self.operation_id]},
                separators=(",", ":"),
            ),
            safe="",
        )
        networks = engine("GET", "/networks?filters=" + filters)
        if len(networks) > 1:
            raise ProbeFailure("candidate_preview_duplicate_network")
        self.network_id = None
        if networks:
            identity = networks[0].get("Id", "")
            if not re.fullmatch(r"[0-9a-f]{64}", identity):
                raise ProbeFailure("candidate_preview_network_identity_invalid")
            network = engine("GET", "/networks/" + identity)
            labels = network.get("Labels") or {}
            expected_labels = self._network_labels()
            if (
                network.get("Name") != self.name
                or network.get("Driver") != "bridge"
                or network.get("Internal") is not True
                or (preview_enabled(self.group) and network.get("EnableIPv6") is not False)
                or labels.get("cloudhelm.resource-binding") != self.group.binding
                or any(labels.get(key) != value for key, value in expected_labels.items())
            ):
                raise ProbeFailure("candidate_preview_network_identity_mismatch")
            self.network_id = identity

        self.containers = {}
        values = engine("GET", "/containers/json?all=1&filters=" + filters)
        for item in values:
            identity, labels = item.get("Id", ""), item.get("Labels") or {}
            role = labels.get("cloudhelm.role")
            if (
                not re.fullmatch(r"[0-9a-f]{64}", identity)
                or role not in self.roles
                or role in self.containers
                or any(labels.get(key) != value for key, value in self.labels.items())
            ):
                raise ProbeFailure("candidate_preview_container_identity_conflict")
            actual = engine("GET", "/containers/" + identity + "/json")
            if any(
                (actual["Config"].get("Labels") or {}).get(key) != value
                for key, value in (self.labels | {"cloudhelm.role": role}).items()
            ):
                raise ProbeFailure("candidate_preview_container_identity_changed")
            self.containers[role] = identity

    def _configuration(self, role: str) -> dict:
        is_migration = self.migration_role is not None and role == self.migration_role
        actual_role = self._actual_role(role)
        spec = self.services[actual_role]
        limit = self.service_limits[actual_role]
        target_user = self._target_user(actual_role)
        log_cfg = (
            {"Type": spec.logging.driver, "Config": {"max-size": spec.logging.max_size, "max-file": str(spec.logging.max_file)}}
            if getattr(spec, "logging", None) is not None
            else {"Type": "json-file", "Config": {"max-size": "5m", "max-file": "2"}}
        )
        tmpfs = {
            item.target: f"rw,nosuid,nodev,noexec,size={item.size_bytes}"
            for item in (getattr(spec, "tmpfs", None) or ())
        }
        if getattr(spec, "read_only", False) is True and "/tmp" not in tmpfs:
            tmpfs["/tmp"] = "rw,nosuid,nodev,noexec,size=67108864,mode=1777"

        host: dict = {
            "ReadonlyRootfs": bool(getattr(spec, "read_only", False)),
            "NetworkMode": self.network_id,
            "CgroupParent": self.group.unit,
            "Memory": limit.memory_bytes,
            "MemorySwap": limit.memory_bytes,
            "CpuPeriod": CPU_PERIOD,
            "CpuQuota": limit.cpu_quota,
            "PidsLimit": limit.pids_limit,
            "CapDrop": ["ALL"],
            "SecurityOpt": ["no-new-privileges:true"],
            "IpcMode": "private",
            "ShmSize": 64 * 1024**2,
            "LogConfig": log_cfg,
            "RestartPolicy": {"Name": "no"},
            "DnsOptions": list(spec.dns_opt) if getattr(spec, "dns_opt", None) else ["timeout:1", "attempts:1"],
            "Mounts": self._expected_mounts(role),
        }
        if target_user.is_root:
            host["CapAdd"] = list(ROOT_ENTRYPOINT_CAPS)
        if tmpfs:
            host["Tmpfs"] = tmpfs
        if preview_enabled(self.group):
            host["Sysctls"] = IPV6_DISABLED

        if preview_enabled(self.group):
            connection = endpoint(self.network_id, role, self.network_roles)
        else:
            connection = {"Aliases": [role]}
        env_map = self.runtime_env.get(actual_role, {})
        config: dict = {
            "Image": self.artifacts[actual_role].manifest_digest,
            "Labels": self.labels | {"cloudhelm.role": role},
            "Env": [f"{key}={value}" for key, value in sorted(env_map.items())],
            "HostConfig": host,
            "NetworkingConfig": {"EndpointsConfig": {self.network_id: connection}},
        }
        if getattr(spec, "user", None):
            config["User"] = spec.user
        if getattr(spec, "working_dir", None):
            config["WorkingDir"] = spec.working_dir
        if is_migration:
            config["Entrypoint"] = []
            config["Cmd"] = list(self.migration_config.command)
        else:
            if getattr(spec, "entrypoint", None) is not None:
                config["Entrypoint"] = list(spec.entrypoint)
            if getattr(spec, "command", None) is not None:
                config["Cmd"] = list(spec.command)
            if getattr(spec, "stop_signal", None) is not None:
                config["StopSignal"] = spec.stop_signal
            if getattr(spec, "healthcheck", None) is not None:
                config["Healthcheck"] = _docker_healthcheck(spec.healthcheck)
            role_ports = self._ports_for_service(role)
            if role_ports:
                config["ExposedPorts"] = {f"{port}/tcp": {} for port in role_ports}
        return config

    def _create_start(self, role: str, client: DockerClient, gate) -> None:
        gate()
        journal = read(self.directory / "execution.json")
        if journal.get("binding_digest") != self.binding_digest or role in journal["attempted_roles"]:
            raise ProbeFailure("candidate_preview_launch_identity_conflict")
        journal["attempted_roles"].append(role)
        write(self.directory / "execution.json", journal)
        value = engine("POST", "/containers/create?name=" + self.name + "-" + role, self._configuration(role))
        self.containers[role] = value["Id"]
        gate()
        client.run("start", value["Id"])

    def _wait_dependency(self, dep: str, gate, *, require_healthy: bool) -> None:
        spec = self.services[dep]
        use_health = require_healthy or _has_enabled_healthcheck(spec)
        dep_ports = self._ports_for_service(dep)
        for _ in range(120):
            gate()
            facts = self._inspect_running(dep)
            if use_health:
                if facts.get("healthy"):
                    return
            elif dep_ports:
                if self._probe_tcp(dep, facts["ipv4"], dep_ports[0], pid=facts["pid"]):
                    return
            else:
                return
            time.sleep(0.5)
        raise ProbeFailure("candidate_preview_dependency_not_ready")

    def _run_migration(self, client: DockerClient, gate) -> None:
        if self.migration_role is None or self.migration_config is None:
            return
        if self.migration_config.database_service:
            self._wait_dependency(self.migration_config.database_service, gate, require_healthy=False)
        self._create_start(self.migration_role, client, gate)
        for _ in range(240):
            state = engine("GET", "/containers/" + self.containers[self.migration_role] + "/json")["State"]
            if not state["Running"]:
                if state["ExitCode"] != 0 or state["Pid"] != 0:
                    raise ProbeFailure("candidate_preview_migration_failed")
                return
            gate()
            time.sleep(0.5)
        raise ProbeFailure("candidate_preview_migration_unconfirmed")

    def _capture_migration_version(self, gate) -> None:
        if self.migration_config is None or not self.migration_config.version_command:
            return
        gate()
        result = docker(
            "exec",
            self.containers[self.migration_config.service],
            *self.migration_config.version_command,
            timeout=30,
            required=False,
        )
        if result.returncode != 0:
            return
        text = result.stdout.decode("utf-8", errors="replace").strip()
        first_line = next((line.strip() for line in text.splitlines() if line.strip()), "")
        if first_line:
            journal = read(self.directory / "execution.json")
            journal["migration_revision"] = first_line[:128]
            write(self.directory / "execution.json", journal)

    def _run_seed(self, gate) -> None:
        if self.seed_command is None:
            return
        target = self.seed_command.service
        self._wait_dependency(target, gate, require_healthy=_has_enabled_healthcheck(self.services[target]))
        gate()
        args = ["exec"]
        if self.seed_command.working_dir != ".":
            base_wd = getattr(self.services[target], "working_dir", None) or (
                (self._image_info(target).get("Config") or {}).get("WorkingDir") or "/"
            )
            args.extend(["-w", str(PurePosixPath(base_wd) / self.seed_command.working_dir)])
        args.append(self.containers[target])
        args.extend(self.seed_command.command)
        result = docker(*args, timeout=self.seed_command.timeout_seconds, required=False)
        if result.returncode != 0:
            raise ProbeFailure("candidate_preview_seed_failed")
        journal = read(self.directory / "execution.json")
        journal["seed_completed"] = True
        write(self.directory / "execution.json", journal)

    def prepare(self, gate) -> None:
        client = DockerClient.create(self.directory)
        gate()
        payload: dict = {
            "Name": self.name,
            "Driver": "bridge",
            "Internal": True,
            "CheckDuplicate": True,
            "Labels": self._network_labels(),
        }
        if preview_enabled(self.group):
            payload["EnableIPv6"] = False
        self.network_id = engine("POST", "/networks/create", payload)["Id"]
        self._discover()
        if self.network_id is None:
            raise ProbeFailure("candidate_preview_network_start_unconfirmed")

        self._prepare_mounts()
        migration_done = False
        for role in self.service_order:
            for dep, rule in (self.services[role].depends_on or {}).items():
                self._wait_dependency(dep, gate, require_healthy=(rule.condition == "service_healthy"))
            if not migration_done and self.migration_config is not None and role == self.migration_config.service:
                self._run_migration(client, gate)
                migration_done = True
            self._create_start(role, client, gate)

        if self.migration_config is not None and self.migration_config.version_command:
            self._wait_dependency(
                self.migration_config.service, gate,
                require_healthy=_has_enabled_healthcheck(self.services[self.migration_config.service]),
            )
            self._capture_migration_version(gate)
        if self.seed_command is not None:
            self._run_seed(gate)

    def _verify_cgroup_limits(self, pid: int, limit: _ServiceLimit) -> None:
        lines = Path(f"/proc/{pid}/cgroup").read_text(encoding="utf-8").splitlines()
        cgroup_path = next((Path("/sys/fs/cgroup") / line[3:].lstrip("/") for line in lines if line.startswith("0::/")), None)
        if cgroup_path is None or not cgroup_path.is_relative_to(self.group.path):
            raise ProbeFailure("candidate_preview_process_outside_group")
        expected_limits = {
            "cpu.max": f"{limit.cpu_quota} {CPU_PERIOD}",
            "memory.max": str(limit.memory_bytes),
            "memory.swap.max": "0",
            "pids.max": str(limit.pids_limit),
        }
        if {name: (cgroup_path / name).read_text(encoding="utf-8").strip() for name in expected_limits} != expected_limits:
            raise ProbeFailure("candidate_preview_child_limits_mismatch")

    def _inspect_running(self, role: str) -> dict:
        identity = self.containers[role]
        value = engine("GET", "/containers/" + identity + "/json")
        state, host = value["State"], value["HostConfig"]
        limit = self.service_limits[role]
        configured = self._configuration(role)
        cfg_host = configured["HostConfig"]
        if not state["Running"] or state["Pid"] <= 0 or state.get("Paused") or state.get("Restarting"):
            raise ProbeFailure("candidate_preview_container_not_running")
        expected_user = configured.get("User") if "User" in configured else ((self._image_info(role).get("Config") or {}).get("User") or "")
        if (
            value["Image"] not in {self.artifacts[role].manifest_digest, self.artifacts[role].config_digest}
            or value["Config"]["Image"] != self.artifacts[role].manifest_digest
            or (value["Config"].get("User") or "") != expected_user
        ):
            raise ProbeFailure("candidate_preview_image_or_user_mismatch")
        if (
            host["CgroupParent"] != self.group.unit
            or host["Memory"] != limit.memory_bytes
            or host["MemorySwap"] != limit.memory_bytes
            or host["CpuPeriod"] != CPU_PERIOD
            or host["CpuQuota"] != limit.cpu_quota
            or host["PidsLimit"] != limit.pids_limit
            or host.get("Privileged")
            or bool(host.get("ReadonlyRootfs")) != bool(cfg_host.get("ReadonlyRootfs"))
            or set(host.get("CapDrop") or []) != {"ALL"}
            or {item.removeprefix("CAP_") for item in host.get("CapAdd") or []} != set(cfg_host.get("CapAdd") or ())
            or host.get("Devices")
            or host.get("PortBindings")
            or host.get("PublishAllPorts")
            or host["NetworkMode"] != self.network_id
            or host["LogConfig"]["Type"] != cfg_host["LogConfig"]["Type"]
            or (host["LogConfig"].get("Config") or {}) != cfg_host["LogConfig"]["Config"]
            or (preview_enabled(self.group) and host.get("Sysctls") != IPV6_DISABLED)
            or host["RestartPolicy"]["Name"] != "no"
        ):
            raise ProbeFailure("candidate_preview_container_boundary_mismatch")
        if (
            (host.get("Tmpfs") or {}) != (cfg_host.get("Tmpfs") or {})
            or host["ShmSize"] != cfg_host["ShmSize"]
            or host["IpcMode"] != "private"
            or host.get("SecurityOpt") != ["no-new-privileges:true"]
        ):
            raise ProbeFailure("candidate_preview_runtime_isolation_mismatch")

        expected_mounts = {item["Target"]: (item["Source"], item["ReadOnly"]) for item in cfg_host.get("Mounts", ())}
        binds = {item["Destination"]: (item["Source"], not item["RW"]) for item in value["Mounts"] if item["Type"] == "bind"}
        allowed_tmpfs = set(cfg_host.get("Tmpfs") or ()) | {"/dev/shm"}
        image_volumes = set((self._image_info(role).get("Config") or {}).get("Volumes") or ())
        if binds != expected_mounts or any(
            item["Type"] not in {"bind", "tmpfs", "volume"}
            or (item["Type"] == "tmpfs" and item["Destination"] not in allowed_tmpfs)
            or (item["Type"] == "volume" and item["Destination"] not in image_volumes)
            for item in value["Mounts"]
        ):
            raise ProbeFailure("candidate_preview_mount_boundary_mismatch")

        self._verify_cgroup_limits(state["Pid"], limit)
        endpoints = [item for item in value["NetworkSettings"]["Networks"].values() if item["NetworkID"] == self.network_id]
        if len(endpoints) != 1:
            raise ProbeFailure("candidate_preview_endpoint_unconfirmed")
        address = ipaddress.ip_address(endpoints[0]["IPAddress"])
        if preview_enabled(self.group):
            expected_ip = addresses(engine("GET", "/networks/" + self.network_id), self.network_roles)[role]
            if str(address) != expected_ip or endpoints[0].get("GlobalIPv6Address") or endpoints[0].get("IPv6Gateway"):
                raise ProbeFailure("candidate_preview_endpoint_invalid")
        facts = {"container_id": identity, "ipv4": str(address), "pid": state["Pid"], "image_id": value["Image"]}
        if _has_enabled_healthcheck(self.services[role]):
            facts["healthy"] = state.get("Health", {}).get("Status") == "healthy"
        return facts

    def _check_migration_completed(self) -> bool:
        if self.migration_role is None or self.migration_config is None:
            return True
        value = engine("GET", "/containers/" + self.containers[self.migration_role] + "/json")
        state, host, config = value["State"], value["HostConfig"], value["Config"]
        artifact = self.artifacts[self.migration_config.service]
        limit = self.service_limits[self.migration_config.service]
        return (
            not state["Running"]
            and state["Pid"] == 0
            and state["ExitCode"] == 0
            and value["Image"] in {artifact.manifest_digest, artifact.config_digest}
            and config["Image"] == artifact.manifest_digest
            and list(config.get("Cmd") or ()) == list(self.migration_config.command)
            and host["CgroupParent"] == self.group.unit
            and host["NetworkMode"] == self.network_id
            and host["Memory"] == limit.memory_bytes
            and host["CpuQuota"] == limit.cpu_quota
            and host["PidsLimit"] == limit.pids_limit
            and not host.get("Privileged")
            and not host.get("PortBindings")
            and not host.get("PublishAllPorts")
        )

    def _probe_tcp(self, role: str, ipv4: str, port: int, *, pid: int) -> bool:
        if preview_enabled(self.group):
            return _proc_port_listening(pid, port)
        try:
            with socket.create_connection((ipv4, port), timeout=2):
                return True
        except OSError:
            return False

    def _probe_http(
        self,
        role: str,
        ipv4: str,
        port: int,
        path: str,
        *,
        pid: int,
        method: str = "GET",
        headers: dict[str, str] | None = None,
    ) -> tuple[int | None, bytes]:
        if preview_enabled(self.group):
            result = docker(
                "exec",
                f"--env=PROBE_URL=http://127.0.0.1:{port}{path}",
                f"--env=PROBE_METHOD={method}",
                self.containers[role],
                "/bin/sh",
                "-c",
                _CONTAINER_HTTP_PROBE_SCRIPT,
                required=False,
            )
            match = re.search(rb"CHPROBE\s+([0-9]{3})\s+([0-9]+)", result.stdout)
            if match:
                return int(match[1]), b"x" if int(match[2]) > 0 else b""
            statuses = re.findall(rb"^\s*HTTP/\d(?:\.\d)?\s+([0-9]{3})", result.stderr, re.MULTILINE)
            if statuses:
                return int(statuses[-1]), result.stdout[:65536]
            if result.returncode in {126, 127} and _proc_port_listening(pid, port):
                return 200, b"x"
            return None, b""

        connection = HTTPConnection(ipv4, port, timeout=2)
        try:
            connection.request(method, path, headers=dict(headers or {}))
            with connection.getresponse() as response:
                return response.status, response.read(65536)
        except (HTTPException, OSError):
            return None, b""
        finally:
            connection.close()

    def observe(self) -> dict:
        self.group.observe()
        self._discover()
        if self.network_id is None or set(self.containers) != set(self.roles):
            return {"state": "preparing"}
        self.group.authorize_network(self.network_id)
        if not self._check_migration_completed():
            return {"state": "preparing"}

        facts = {role: self._inspect_running(role) for role in self.service_order}
        for role in self.service_order:
            if _has_enabled_healthcheck(self.services[role]) and not facts[role].get("healthy"):
                return {"state": "preparing"}

        targets: dict[str, dict] = {}
        for role in self.service_order:
            role_ports = self._ports_for_service(role)
            targets[role] = {
                "ipv4": facts[role]["ipv4"],
                "port": role_ports[0] if role_ports else None,
                "ports": list(role_ports),
            }
        entry_targets = {
            entry.name: {
                "service": entry.service,
                "ipv4": facts[entry.service]["ipv4"],
                "port": entry.container_port,
            }
            for entry in self.preview_entries
        }

        for entry in self.preview_entries:
            status, body = self._probe_http(
                entry.service,
                facts[entry.service]["ipv4"],
                entry.container_port,
                entry.health_path,
                pid=facts[entry.service]["pid"],
            )
            if status is None:
                return {"state": "preparing"}
            if entry.mode == "api_http":
                if not 200 <= status < 300:
                    return {"state": "preparing"}
            elif not (200 <= status < 400 and (status >= 300 or status == 204 or bool(body))):
                return {"state": "preparing"}

        for probe in self.http_probes:
            service = probe["service"]
            status, body = self._probe_http(
                service,
                facts[service]["ipv4"],
                probe["port"],
                probe["path"],
                pid=facts[service]["pid"],
                method=probe.get("method", "GET"),
                headers=probe.get("headers"),
            )
            expected = probe.get("expected_statuses")
            expected_set = set(expected) if expected is not None else {probe["expected_status"]}
            if status not in expected_set:
                return {"state": "preparing"}
            contains = probe.get("body_contains")
            if contains is not None:
                if contains.encode("utf-8") not in body:
                    return {"state": "preparing"}
            elif status not in {204} and not 300 <= status < 400 and not body:
                return {"state": "preparing"}

        result: dict = {
            "state": "ready",
            "containers": facts,
            "targets": targets,
            "entry_targets": entry_targets,
            "network_id": self.network_id,
            "host_ports_published": False,
        }
        journal = read(self.directory / "execution.json")
        if journal.get("migration_revision"):
            result["migration_revision"] = journal["migration_revision"]
        return result

    def wait_ready(self, gate) -> dict:
        for _ in range(120):
            gate()
            result = self.observe()
            if result["state"] == "ready":
                return result
            time.sleep(0.5)
        raise ProbeFailure("candidate_preview_readiness_unconfirmed")

    def _cleanup_foreign_volumes(self) -> None:
        volumes_dir = self.directory / "volumes"
        if not volumes_dir.exists() or volumes_dir.is_symlink():
            return
        try:
            shutil.rmtree(volumes_dir)
            return
        except PermissionError:
            pass
        # 非 root Runner 清理第三方容器创建的异属主卷目录时，通过同资源组零网络一次性容器清空内容。
        for role in self.service_order:
            helper_name = f"{self.name}-volclean-{secrets.token_hex(4)}"
            payload = {
                "Image": self.artifacts[role].manifest_digest,
                "User": "0:0",
                "Entrypoint": ["/bin/sh", "-c"],
                "Cmd": ["rm -rf /cleanup/* /cleanup/.[!.]* /cleanup/..?*"],
                "HostConfig": {
                    "NetworkMode": "none",
                    "CgroupParent": self.group.unit,
                    "Memory": MIN_MEMORY_BYTES,
                    "MemorySwap": MIN_MEMORY_BYTES,
                    "PidsLimit": 32,
                    "RestartPolicy": {"Name": "no"},
                    "Mounts": [{"Type": "bind", "Source": str(volumes_dir), "Target": "/cleanup", "ReadOnly": False}],
                },
            }
            cid = None
            try:
                cid = engine("POST", "/containers/create?name=" + helper_name, payload)["Id"]
                engine("POST", "/containers/" + cid + "/start", expected=(204,))
                for _ in range(30):
                    state = engine("GET", "/containers/" + cid + "/json")["State"]
                    if not state["Running"]:
                        break
                    time.sleep(0.2)
            except ProbeFailure:
                pass
            finally:
                if cid is not None:
                    try:
                        engine("DELETE", "/containers/" + cid + "?force=1&v=1", expected=(204, 404))
                    except ProbeFailure:
                        pass
            try:
                shutil.rmtree(volumes_dir)
                return
            except OSError:
                continue

    def stop(self) -> list[dict]:
        self._discover()
        journal = read(self.directory / "execution.json")
        if (
            journal.get("binding_digest") != self.binding_digest
            or not set(journal.get("attempted_roles", ())).issubset(self.roles)
            or not set(journal.get("stop_facts", {})).issubset(self.roles)
        ):
            raise ProbeFailure("candidate_preview_execution_journal_invalid")
        if set(journal["attempted_roles"]) - set(self.containers) - set(journal["stop_facts"]):
            raise ProbeFailure("candidate_preview_missing_container_requires_reconciliation")
        for role in reversed(self.roles):
            if role not in self.containers:
                continue
            identity = self.containers[role]
            fact = stop_container(identity, self.operation_id) | {"role": role}
            if role in journal["stop_facts"] and journal["stop_facts"][role]["container_id"] != identity:
                raise ProbeFailure("candidate_preview_stop_identity_conflict")
            journal["stop_facts"][role] = fact
            write(self.directory / "execution.json", journal)
            engine("DELETE", "/containers/" + identity + "?v=1", expected=(204,))
        self._discover()
        if self.containers:
            raise ProbeFailure("candidate_preview_containers_remain")
        if self.network_id is not None:
            engine("DELETE", "/networks/" + self.network_id, expected=(204,))
        self._discover()
        if self.network_id is not None or self.containers:
            raise ProbeFailure("candidate_preview_cleanup_unconfirmed")
        self._cleanup_foreign_volumes()
        return [journal["stop_facts"][role] for role in self.roles if role in journal["stop_facts"]]
