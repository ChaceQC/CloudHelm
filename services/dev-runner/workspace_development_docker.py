"""通用多服务/单容器开发环境 Docker 编排边界。"""

from __future__ import annotations

import hashlib
import http.client
import io
import json
import os
import re
import socket
import tarfile
from collections.abc import Sequence
from pathlib import Path
from urllib.parse import quote

from modules.platform_paths import runtime_gid, runtime_uid
from modules.workspaces.candidate_writers import process_start_ticks
from packages.contracts.projects.descriptor import (
    DESCRIPTOR_FILENAME,
    MAX_DESCRIPTOR_BYTES,
    parse_project_descriptor_bytes,
)
from packages.contracts.workspaces.git import workspace_path

from .artifact_environment_docker import engine
from .preview_network import (
    IPV6_DISABLED, TOPOLOGY_LABEL, addresses, enabled as preview_enabled, encode_topology, endpoint,
)
from modules.builds.toolchain import DockerClient, ProbeFailure, private_directory
from .workspace_development_bootstrap import service_command
from .workspace_development_inputs import ResolvedDevService
from .workspace_development_recipe import PROFILE_CONTAINER, SUPPORTED_PROFILES

SCOPE = "workspace-development"
METHOD = "workspace-development-r1"
DEFAULT_MEMORY_BYTES = 1024 * 1024**2
DEFAULT_TMPFS_BYTES = 256 * 1024**2
MAX_INCREMENTAL_COPY_BYTES = 64 * 1024**2
DEFAULT_CPU_QUOTA = 100_000
DEFAULT_CPU_PERIOD = 100_000
DEFAULT_PIDS_LIMIT = 256
_SERVICE_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,62}$")
_USER_SPEC_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}(?::[A-Za-z0-9_.-]{1,64})?$")
_DATA_MOUNT_BY_IMAGE_PREFIX: tuple[tuple[str, str], ...] = (
    ("postgres", "/var/lib/postgresql/data"),
    ("mysql", "/var/lib/mysql"),
    ("mariadb", "/var/lib/mysql"),
    ("redis", "/data"),
    ("valkey", "/data"),
    ("mongo", "/data/db"),
)


def _is_root_user(user: str | None) -> bool:
    if not user or not user.strip():
        return True
    uid_part = user.strip().split(":", 1)[0].strip().lower()
    return uid_part in {"", "0", "root"}


def _valid_user_spec(user: str) -> str:
    cleaned = user.strip()
    if not _USER_SPEC_RE.fullmatch(cleaned):
        raise ProbeFailure("workspace_development_user_invalid")
    return cleaned


def _default_non_root_user() -> str:
    """使用与宿主机 Runner 相同的非 root UID:GID，保证 /workspace 和 /cache/* 权限一致。"""
    return f"{runtime_uid()}:{runtime_gid()}"


def environment_name(environment_id: str) -> str:
    if not isinstance(environment_id, str) or not 1 <= len(environment_id) <= 160:
        raise ProbeFailure("workspace_development_identity_invalid")
    return "workspace-dev-" + hashlib.sha256(environment_id.encode("utf-8")).hexdigest()[:24]


def _service_data_target(service: ResolvedDevService) -> str | None:
    if service.mount_workspace or not service.image:
        return None
    image_base = service.image.rsplit("/", 1)[-1].split(":", 1)[0].split("@", 1)[0].lower()
    for prefix, target in _DATA_MOUNT_BY_IMAGE_PREFIX:
        if image_base == prefix or image_base.startswith(prefix + "-"):
            return target
    return None


def ensure_service_image(
    client: DockerClient,
    service: ResolvedDevService,
    *,
    environment_id: str,
    workspace_source: str,
) -> str:
    """优先使用显式声明的镜像，仅在未指定镜像时按项目 Dockerfile 构建本地开发镜像，返回不可变镜像 ID。"""
    if service.image:
        reference = service.image
        present = client.run("image", "inspect", reference, "--format", "{{.Id}}", required=False)
        if present.returncode != 0:
            client.run("pull", reference, timeout=240)
    elif service.dockerfile:
        from .buildkit_container import _daemon_bridge_disabled

        tag = f"cloudhelm-dev-{environment_name(environment_id)}-{service.name}:latest"
        dockerfile_path = str(Path(workspace_source) / service.dockerfile)
        context_path = (
            workspace_source
            if service.build_context in ("", ".")
            else str(Path(workspace_source) / service.build_context)
        )
        build_args = ["build"]
        if _daemon_bridge_disabled(client.endpoint):
            build_args.append("--network=host")
        build_args.extend(["-f", dockerfile_path, "-t", tag, context_path])
        client.run(*build_args, timeout=300)
        reference = tag
    else:
        raise ProbeFailure("workspace_development_service_image_missing")

    try:
        image_id = json.loads(client.run("image", "inspect", reference, "--format", "{{json .Id}}").stdout)
    except (ValueError, TypeError):
        raise ProbeFailure("workspace_development_image_observation_invalid") from None
    if not isinstance(image_id, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", image_id):
        raise ProbeFailure("workspace_development_image_identity_mismatch")
    return image_id


class WorkspaceDevelopmentDocker:
    """管理通用开发环境的隔离网络与多服务容器。"""

    def __init__(
        self,
        *,
        client: DockerClient,
        environment_id: str,
        scope_id: str,
        operation_id: str,
        cgroup_parent: str,
        cgroup_path: Path,
        runtime_directory: Path,
        workspace_source: str,
        services: tuple[ResolvedDevService, ...],
        profile_revision: str = PROFILE_CONTAINER,
        primary_service: str | None = None,
        cache_mounts: tuple[tuple[str, str], ...] = (),
        cache_env: tuple[tuple[str, str], ...] = (),
    ):
        if profile_revision not in SUPPORTED_PROFILES:
            raise ProbeFailure("workspace_development_profile_unsupported")
        self.client = client
        self.environment_id = environment_id
        self.scope_id = scope_id
        self.operation_id = operation_id
        self.profile_revision = profile_revision
        self.cgroup_parent = cgroup_parent
        from .resource_context import current_group

        self.resource_binding = current_group()
        if self.resource_binding is not None and self.resource_binding.unit != cgroup_parent:
            raise ProbeFailure("workspace_development_resource_binding_mismatch")
        self.cgroup_path = cgroup_path
        self.runtime_directory = runtime_directory
        self.workspace_source = workspace_source
        self.services = services
        self.service_map = {svc.name: svc for svc in services}
        self.primary_service = primary_service or (services[0].name if services else "dev")
        self.cache_mounts = cache_mounts
        self.cache_env = cache_env
        self.images: dict[str, str] = {}
        self.containers: dict[str, str] = {}
        self.service_users: dict[str, str] = {}
        self.network_id: str | None = None

    @property
    def name(self) -> str:
        return environment_name(self.environment_id)

    @property
    def roles(self) -> tuple[str, ...]:
        return tuple(svc.name for svc in self.services)

    def _labels(self, service_name: str | None = None) -> dict[str, str]:
        values = {
            "cloudhelm.scope": self.scope_id,
            "cloudhelm.method": METHOD,
            "cloudhelm.operation_id": self.operation_id,
            "cloudhelm.environment_id": self.environment_id,
            "cloudhelm.profile": self.profile_revision,
        }
        if self.resource_binding is not None:
            values["cloudhelm.resource-binding"] = self.resource_binding.binding
        if service_name is not None:
            values["cloudhelm.service"] = service_name
            values["cloudhelm.role"] = service_name
        return values

    def ensure_service_image_for(self, service: ResolvedDevService) -> str:
        image_id = ensure_service_image(
            self.client,
            service,
            environment_id=self.environment_id,
            workspace_source=self.workspace_source,
        )
        self.images[service.name] = image_id
        return image_id

    def ensure_images(self) -> dict[str, str]:
        self.images = {}
        for service in self.services:
            self.ensure_service_image_for(service)
        return dict(self.images)

    def _service_ports(self, service: ResolvedDevService) -> tuple[int, ...]:
        ports: list[int] = []

        def _add(port: int | None) -> None:
            if type(port) is int and 1 <= port <= 65535 and port not in ports:
                ports.append(port)

        for port in service.ports:
            _add(port)
        _add(service.healthcheck_port)
        for key, value in service.environment:
            if key == "PORT" and value.isdigit():
                _add(int(value))
        image_id = self.images.get(service.name)
        if image_id:
            try:
                info = engine("GET", "/images/" + image_id + "/json")
            except ProbeFailure:
                info = {}
            for raw_key in sorted((info.get("Config") or {}).get("ExposedPorts") or {}):
                head = str(raw_key).split("/", 1)[0]
                if head.isdigit():
                    _add(int(head))
        return tuple(ports)

    def preview_entries(self) -> tuple[dict, ...]:
        """按项目描述符和开发服务端口声明动态解析全部预览入口。"""
        entries: list[dict] = []
        seen_names: set[str] = set()
        seen_targets: set[tuple[str, int]] = set()
        descriptor_path = Path(self.workspace_source) / DESCRIPTOR_FILENAME
        if descriptor_path.is_file() and not descriptor_path.is_symlink():
            try:
                raw = descriptor_path.read_bytes()
                if len(raw) <= MAX_DESCRIPTOR_BYTES:
                    descriptor = parse_project_descriptor_bytes(raw)
                    for item in descriptor.preview.all_entries():
                        if item.service not in self.service_map:
                            continue
                        pair = (item.service, item.container_port)
                        if item.name in seen_names or pair in seen_targets:
                            continue
                        seen_names.add(item.name)
                        seen_targets.add(pair)
                        entries.append({
                            "name": item.name,
                            "service": item.service,
                            "port": item.container_port,
                            "mode": item.mode,
                            "health_path": item.health_path,
                            "docs_path": item.docs_path,
                        })
            except (OSError, ValueError):
                pass
        if entries:
            return tuple(entries[:8])

        ordered = sorted(
            self.services,
            key=lambda svc: (0 if svc.name == self.primary_service else 1, 0 if svc.mount_workspace else 1, svc.name),
        )
        for svc in ordered:
            svc_ports = self._service_ports(svc)
            if not svc_ports:
                continue
            pair = (svc.name, svc_ports[0])
            if svc.name in seen_names or pair in seen_targets:
                continue
            seen_names.add(svc.name)
            seen_targets.add(pair)
            entries.append({
                "name": svc.name,
                "service": svc.name,
                "port": svc_ports[0],
                "mode": "web_http",
                "health_path": svc.healthcheck_path or "/",
                "docs_path": None,
            })
            if len(entries) >= 8:
                break
        return tuple(entries)

    def _network_labels(self) -> dict[str, str]:
        labels = self._labels()
        if preview_enabled(self.resource_binding) and self.services:
            entries = self.preview_entries()
            entry_targets = tuple(dict.fromkeys((item["service"], item["port"]) for item in entries))[:8]
            if not entry_targets:
                primary = self.service_map.get(self.primary_service, self.services[0])
                primary_ports = self._service_ports(primary)
                entry_targets = ((primary.name, primary_ports[0] if primary_ports else 8080),)
            edges: list[tuple[str, str, int]] = []
            for svc in self.services:
                for dep in svc.depends_on:
                    target = self.service_map.get(dep)
                    if target is None:
                        continue
                    target_ports = self._service_ports(target)
                    if target_ports:
                        for port in target_ports:
                            edges.append((svc.name, dep, port))
                    else:
                        edges.append((svc.name, dep, 0))
            labels[TOPOLOGY_LABEL] = encode_topology(self.roles, entry_targets, edges)
        return labels

    def create_network(self) -> None:
        if self.network_id is not None:
            raise ProbeFailure("workspace_development_network_already_created")
        labels = self._network_labels()
        is_preview = preview_enabled(self.resource_binding)
        # 在 ResourceHost 隔离资源组内，所有桥接网络都必须声明 Internal=True，由 resource_network.authorize 授权网桥内转发。
        internal_network = is_preview or self.resource_binding is not None
        payload = {
            "Name": self.name,
            "Driver": "bridge",
            "Internal": internal_network,
            "CheckDuplicate": True,
            "Labels": labels,
            **({"EnableIPv6": False} if is_preview else {}),
        }
        value = engine("POST", "/networks/create", payload)
        self.network_id = value["Id"]
        observed = engine("GET", "/networks/" + self.network_id)
        if (
            observed.get("Id") != self.network_id
            or observed.get("Driver") != "bridge"
            or observed.get("Labels") != labels
        ):
            raise ProbeFailure("workspace_development_network_unconfirmed")

    def _service_mounts(self, service: ResolvedDevService) -> list[dict]:
        mounts: list[dict] = []
        if service.mount_workspace:
            if not self.workspace_source.startswith("/"):
                raise ProbeFailure("workspace_development_source_path_invalid")
            mounts.append({
                "Type": "bind",
                "Source": self.workspace_source,
                "Target": "/workspace",
                "ReadOnly": True,
            })
            for host_dir, container_dir in self.cache_mounts:
                mounts.append({
                    "Type": "bind",
                    "Source": host_dir,
                    "Target": container_dir,
                    "ReadOnly": False,
                })
        else:
            data_target = _service_data_target(service)
            if data_target is not None:
                data_dir = self.runtime_directory / "data" / service.name
                private_directory(data_dir)
                mounts.append({
                    "Type": "bind",
                    "Source": str(data_dir),
                    "Target": data_target,
                    "ReadOnly": False,
                })
        return mounts

    def _inspect_image_user(self, service_name: str) -> str | None:
        image_id = self.images.get(service_name)
        if not image_id:
            return None
        info = engine("GET", "/images/" + image_id + "/json")
        raw_user = (info.get("Config") or {}).get("User")
        if not isinstance(raw_user, str):
            return None
        cleaned = raw_user.strip()
        return cleaned or None

    def _resolve_container_user(self, service: ResolvedDevService) -> str:
        explicit = getattr(service, "user", None)
        if isinstance(explicit, str) and explicit.strip():
            return _valid_user_spec(explicit)
        image_user = self._inspect_image_user(service.name)
        if image_user is not None and not _is_root_user(image_user):
            return _valid_user_spec(image_user)
        return _default_non_root_user()

    def create_service(self, service: ResolvedDevService) -> str:
        if self.network_id is None or service.name not in self.images:
            raise ProbeFailure("workspace_development_service_create_order_invalid")
        is_preview = preview_enabled(self.resource_binding)
        container_user = self._resolve_container_user(service)
        host_config: dict = {
            "NetworkMode": self.network_id,
            "CgroupParent": self.cgroup_parent,
            "Memory": DEFAULT_MEMORY_BYTES,
            "MemorySwap": DEFAULT_MEMORY_BYTES,
            "CpuPeriod": DEFAULT_CPU_PERIOD,
            "CpuQuota": DEFAULT_CPU_QUOTA,
            "PidsLimit": DEFAULT_PIDS_LIMIT,
            "CapDrop": ["ALL"],
            "SecurityOpt": ["no-new-privileges:true"],
            "IpcMode": "private",
            "ShmSize": 64 * 1024**2,
            "LogConfig": {"Type": "local", "Config": {"max-size": "2m", "max-file": "1", "compress": "false"}},
            "RestartPolicy": {"Name": "no"},
            "Mounts": self._service_mounts(service),
            "Tmpfs": {
                "/tmp": (
                    f"rw,exec,nosuid,nodev,size={DEFAULT_TMPFS_BYTES},mode=1777"
                    if service.mount_workspace
                    else f"rw,nosuid,nodev,noexec,size={DEFAULT_TMPFS_BYTES},mode=1777"
                ),
            },
        }
        if is_preview:
            host_config["Sysctls"] = IPV6_DISABLED

        endpoint_cfg = (
            endpoint(self.network_id, service.name, self.roles)
            if is_preview
            else {"Aliases": [service.name]}
        )
        env_dict: dict[str, str] = {}
        if service.mount_workspace:
            env_dict["HOME"] = "/tmp"
            env_dict["TMPDIR"] = "/tmp"
            env_dict["XDG_CACHE_HOME"] = "/tmp/.cache"
            env_dict["PYTHONDONTWRITEBYTECODE"] = "1"
            for key, value in self.cache_env:
                env_dict[key] = value
        for key, value in service.environment:
            env_dict[key] = value
        if not service.mount_workspace and _service_data_target(service) == "/var/lib/postgresql/data":
            env_dict.setdefault("PGDATA", "/var/lib/postgresql/data")

        config: dict = {
            "Image": self.images[service.name],
            "User": container_user,
            "Tty": False,
            "Labels": self._labels(service.name),
            "Env": [f"{k}={v}" for k, v in sorted(env_dict.items())],
            "HostConfig": host_config,
            "NetworkingConfig": {"EndpointsConfig": {self.network_id: endpoint_cfg}},
        }
        if service.mount_workspace:
            config["WorkingDir"] = service.working_dir or "/workspace"
        if service.ports:
            config["ExposedPorts"] = {f"{port}/tcp": {} for port in service.ports}
        cmd = service_command(service)
        if cmd is not None:
            config["Cmd"] = cmd

        container_name = f"{self.name}-{service.name}"
        value = engine("POST", "/containers/create?name=" + container_name, config)
        container_id = value.get("Id")
        if not isinstance(container_id, str) or not re.fullmatch(r"[0-9a-f]{64}", container_id):
            raise ProbeFailure("workspace_development_container_identity_invalid")
        self.containers[service.name] = container_id
        self.service_users[service.name] = container_user
        return container_id

    def start(self, service_name: str) -> None:
        if service_name not in self.containers:
            raise ProbeFailure("workspace_development_container_start_scope_invalid")
        if preview_enabled(self.resource_binding):
            self.resource_binding.authorize_network(self.network_id)
        engine("POST", "/containers/" + self.containers[service_name] + "/start", expected=(204,))
        self.verify_container(service_name, require_running=True)

    def restart_service(self, service_name: str) -> dict:
        """重启已存在的非空闲服务容器，重新加载最新工作区代码并复验安全边界。"""
        if service_name not in self.containers:
            raise ProbeFailure("workspace_development_container_not_registered")
        self.inspect(service_name)
        if preview_enabled(self.resource_binding) and self.network_id:
            self.resource_binding.authorize_network(self.network_id)
        engine("POST", "/containers/" + self.containers[service_name] + "/restart?t=10", expected=(204,))
        return self.verify_container(service_name, require_running=True)

    def copy_changed_files_to_container(
        self,
        service_name: str,
        workspace_source: str,
        changed_paths: Sequence[str],
        dest_dir: str = "/workspace",
    ) -> int:
        """将工作区改动文件打包为 tar 流增量写入未挂载 /workspace 的目标容器。"""
        if service_name not in self.containers:
            raise ProbeFailure("workspace_development_container_not_registered")
        if not isinstance(dest_dir, str) or not dest_dir.startswith("/") or "\x00" in dest_dir or ".." in dest_dir.split("/"):
            raise ProbeFailure("workspace_development_copy_dest_invalid")
        self.inspect(service_name)
        source_root = Path(workspace_source).resolve()
        if not source_root.is_dir():
            raise ProbeFailure("workspace_development_source_path_invalid")

        archive_buf = io.BytesIO()
        copied = 0
        total_bytes = 0
        uid, gid = runtime_uid(), runtime_gid()
        with tarfile.open(fileobj=archive_buf, mode="w") as archive:
            for raw_rel in changed_paths:
                try:
                    rel = workspace_path(raw_rel)
                except ValueError:
                    raise ProbeFailure("workspace_development_copy_path_invalid") from None
                target = source_root / rel
                if target.is_symlink():
                    raise ProbeFailure("workspace_development_copy_symlink_forbidden")
                if not target.is_file():
                    continue
                resolved = target.resolve()
                if not resolved.is_relative_to(source_root):
                    raise ProbeFailure("workspace_development_copy_path_invalid")
                data = resolved.read_bytes()
                total_bytes += len(data)
                if total_bytes > MAX_INCREMENTAL_COPY_BYTES:
                    raise ProbeFailure("workspace_development_copy_size_exceeded")
                info = tarfile.TarInfo(name=rel)
                info.size = len(data)
                info.mode = resolved.stat().st_mode & 0o755
                info.uid = uid
                info.gid = gid
                archive.addfile(info, io.BytesIO(data))
                copied += 1

        if copied == 0:
            return 0

        container_id = self.containers[service_name]
        endpoint_sock = self.client.endpoint
        connection = http.client.HTTPConnection("localhost", timeout=30)
        try:
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            sock.settimeout(30)
            sock.connect(endpoint_sock)
            connection.sock = sock
            connection.request(
                "PUT",
                f"/containers/{container_id}/archive?path={quote(dest_dir, safe='/')}",
                body=archive_buf.getvalue(),
                headers={"Content-Type": "application/x-tar"},
            )
            response = connection.getresponse()
            response.read(65536)
            if response.status != 200:
                raise ProbeFailure("workspace_development_incremental_copy_failed", f"http_{response.status}")
        except ProbeFailure:
            raise
        except (OSError, http.client.HTTPException):
            raise ProbeFailure("workspace_development_incremental_copy_failed") from None
        finally:
            connection.close()
        return copied

    def inspect(self, service_name: str) -> dict:
        if service_name not in self.containers:
            raise ProbeFailure("workspace_development_container_not_registered")
        identity = self.containers[service_name]
        if not re.fullmatch(r"[0-9a-f]{64}", identity):
            raise ProbeFailure("workspace_development_container_identity_invalid")
        value = engine("GET", "/containers/" + identity + "/json")
        labels = value.get("Config", {}).get("Labels") or {}
        if (
            labels.get("cloudhelm.method") != METHOD
            or labels.get("cloudhelm.environment_id") != self.environment_id
            or labels.get("cloudhelm.scope") != self.scope_id
            or labels.get("cloudhelm.operation_id") != self.operation_id
            or (labels.get("cloudhelm.service") or labels.get("cloudhelm.role")) != service_name
        ):
            raise ProbeFailure("workspace_development_container_ownership_mismatch")
        return value

    def container_ip(self, service_name: str) -> str | None:
        value = self.inspect(service_name)
        networks = value.get("NetworkSettings", {}).get("Networks") or {}
        for info in networks.values():
            if self.network_id is None or info.get("NetworkID") == self.network_id:
                addr = info.get("IPAddress")
                if isinstance(addr, str) and addr:
                    return addr
        return None

    def verify_container(self, service_name: str, *, require_running: bool = True) -> dict:
        value = self.inspect(service_name)
        host = value["HostConfig"]
        running = value["State"].get("Running") is True
        if require_running and not running:
            raise ProbeFailure("workspace_development_container_not_running")
        checks = {
            "network": self.network_id is None or host.get("NetworkMode") == self.network_id,
            "parent": host.get("CgroupParent") == self.cgroup_parent,
            "capabilities": set(host.get("CapDrop") or []) == {"ALL"} and not host.get("CapAdd"),
            "security": host.get("SecurityOpt") == ["no-new-privileges:true"],
            "ipc": host.get("IpcMode") == "private",
            "no_host_ports": not host.get("PortBindings"),
            "no_privilege": host.get("Privileged") is not True and not host.get("Devices")
            and host.get("PidMode") != "host",
            "user": self.service_users.get(service_name) in (None, value.get("Config", {}).get("User")),
        }
        if not all(checks.values()):
            raise ProbeFailure(
                "workspace_development_container_boundary_mismatch",
                ",".join(key for key, passed in checks.items() if not passed),
            )
        if preview_enabled(self.resource_binding) and self.network_id and self.services:
            network = engine("GET", "/networks/" + self.network_id)
            endpoints = list(value["NetworkSettings"]["Networks"].values())
            if (
                host.get("Sysctls") != IPV6_DISABLED
                or len(endpoints) != 1
                or endpoints[0].get("NetworkID") != self.network_id
                or endpoints[0].get("IPAddress") != addresses(network, self.roles)[service_name]
                or endpoints[0].get("GlobalIPv6Address")
                or endpoints[0].get("IPv6Gateway")
            ):
                raise ProbeFailure("workspace_development_preview_endpoint_mismatch")
        if running:
            pid = value["State"].get("Pid")
            if type(pid) is not int or pid <= 1:
                raise ProbeFailure("workspace_development_container_process_unconfirmed")
            try:
                cgroup_file = Path(f"/proc/{pid}/cgroup")
                if cgroup_file.is_file():
                    lines = cgroup_file.read_text(encoding="utf-8").splitlines()
                    process_group = next(
                        (Path("/sys/fs/cgroup") / line[3:].lstrip("/") for line in lines if line.startswith("0::/")),
                        None,
                    )
                    if process_group is not None and not process_group.is_relative_to(self.cgroup_path):
                        raise ProbeFailure("workspace_development_process_outside_parent")
                if process_start_ticks(pid) <= 0:
                    raise ProbeFailure("workspace_development_container_process_unconfirmed")
            except ProbeFailure:
                raise
            except (OSError, ValueError, IndexError):
                raise ProbeFailure("workspace_development_container_cgroup_observation_failed") from None
        return {
            "container_id": self.containers[service_name],
            "service": service_name,
            "running": running,
            "image_id": value["Image"],
            "host_port_bindings": False,
        }

    def remove_exited(self, service_name: str) -> None:
        value = self.inspect(service_name)
        if value["State"].get("Running") is True or value["State"].get("Pid") not in (0, None):
            raise ProbeFailure("workspace_development_remove_live_container_forbidden")
        engine("DELETE", "/containers/" + self.containers[service_name] + "?v=false", expected=(204,))
        del self.containers[service_name]
        self.service_users.pop(service_name, None)

    def stop(self, service_name: str) -> dict:
        value = self.inspect(service_name)
        state = value["State"]
        pid = state.get("Pid")
        original_group = None
        if type(pid) is int and pid > 1:
            cgroup_file = Path(f"/proc/{pid}/cgroup")
            if cgroup_file.is_file():
                try:
                    lines = cgroup_file.read_text(encoding="utf-8").splitlines()
                    original_group = next(
                        (Path("/sys/fs/cgroup") / line[3:].lstrip("/") for line in lines if line.startswith("0::/")),
                        None,
                    )
                except OSError:
                    original_group = None
        if state.get("Running") is True:
            engine("POST", "/containers/" + self.containers[service_name] + "/stop?t=10", expected=(204, 304))
        after = self.inspect(service_name)["State"]
        if (
            after.get("Running") is True
            or after.get("Pid") != 0
            or after.get("Paused")
            or after.get("Restarting")
        ):
            raise ProbeFailure("workspace_development_physical_stop_unconfirmed")
        if original_group is not None:
            try:
                events = (original_group / "cgroup.events").read_text(encoding="utf-8")
            except FileNotFoundError:
                pass
            except OSError:
                raise ProbeFailure("workspace_development_stopped_group_unavailable") from None
            else:
                if "populated 0" not in events.splitlines():
                    raise ProbeFailure("workspace_development_stopped_group_populated")
        return {
            "container_id": self.containers[service_name],
            "service": service_name,
            "pid_zero": True,
            "running": False,
            "group_unpopulated_or_removed": True,
        }

    def remove_network(self) -> None:
        if self.containers:
            raise ProbeFailure("workspace_development_network_has_containers")
        if self.network_id is not None:
            engine("DELETE", "/networks/" + self.network_id, expected=(204,))
            self.network_id = None

    @staticmethod
    def discover_network(environment_id: str, scope_id: str, operation_id: str) -> dict | None:
        if (
            not re.fullmatch(r"dev-env-[0-9a-f]{32}", environment_id)
            or not isinstance(scope_id, str)
            or not isinstance(operation_id, str)
        ):
            raise ProbeFailure("workspace_development_network_discovery_identity_invalid")
        filters = [
            "cloudhelm.method=" + METHOD,
            "cloudhelm.environment_id=" + environment_id,
            "cloudhelm.scope=" + scope_id,
            "cloudhelm.operation_id=" + operation_id,
        ]
        path = "/networks?filters=" + quote(json.dumps({"label": filters}, separators=(",", ":")), safe="")
        values = engine("GET", path)
        if len(values) > 1:
            raise ProbeFailure("workspace_development_network_duplicate")
        if not values:
            return None
        identity = values[0].get("Id", "")
        actual = engine("GET", "/networks/" + identity)
        labels = actual.get("Labels") or {}
        if (
            not re.fullmatch(r"[0-9a-f]{64}", identity)
            or actual.get("Name") != environment_name(environment_id)
            or actual.get("Driver") != "bridge"
            or labels.get("cloudhelm.method") != METHOD
            or labels.get("cloudhelm.environment_id") != environment_id
            or labels.get("cloudhelm.scope") != scope_id
            or labels.get("cloudhelm.operation_id") != operation_id
            or labels.get("cloudhelm.profile") not in SUPPORTED_PROFILES
        ):
            raise ProbeFailure("workspace_development_network_identity_mismatch")
        return {
            "network_id": identity,
            "name": actual["Name"],
            "internal": bool(actual.get("Internal")),
            "driver": "bridge",
        }

    @staticmethod
    def discover_owned(environment_id: str, scope_id: str, *, operation_id: str | None = None) -> tuple[dict, ...]:
        """按开发环境标签发现全部所属服务容器（不限制固定服务名）。"""
        if not re.fullmatch(r"dev-env-[0-9a-f]{32}", environment_id) or not isinstance(scope_id, str):
            raise ProbeFailure("workspace_development_discovery_identity_invalid")
        filters = [
            "cloudhelm.method=" + METHOD,
            "cloudhelm.environment_id=" + environment_id,
            "cloudhelm.scope=" + scope_id,
        ]
        if operation_id is not None:
            filters.append("cloudhelm.operation_id=" + operation_id)
        path = "/containers/json?all=1&filters=" + quote(
            json.dumps({"label": filters}, separators=(",", ":")), safe=""
        )
        values = engine("GET", path)
        found, seen_services = [], set()
        for item in values:
            identity = item.get("Id", "")
            labels = item.get("Labels") or {}
            service = labels.get("cloudhelm.service") or labels.get("cloudhelm.role")
            if (
                not re.fullmatch(r"[0-9a-f]{64}", identity)
                or not isinstance(service, str)
                or not _SERVICE_NAME_RE.fullmatch(service)
                or service in seen_services
                or labels.get("cloudhelm.method") != METHOD
                or labels.get("cloudhelm.environment_id") != environment_id
                or labels.get("cloudhelm.scope") != scope_id
                or (operation_id is not None and labels.get("cloudhelm.operation_id") != operation_id)
            ):
                raise ProbeFailure("workspace_development_discovery_inventory_mismatch")
            actual = engine("GET", "/containers/" + identity + "/json")
            config_labels = actual.get("Config", {}).get("Labels") or {}
            if any(
                config_labels.get(key) != labels.get(key)
                for key in ("cloudhelm.method", "cloudhelm.environment_id", "cloudhelm.scope", "cloudhelm.operation_id")
            ):
                raise ProbeFailure("workspace_development_discovery_identity_changed")
            mounts = tuple(
                {
                    "type": mount.get("Type"),
                    "source": mount.get("Source"),
                    "destination": mount.get("Destination"),
                    "readonly": mount.get("RW") is False,
                }
                for mount in actual.get("Mounts", [])
            )
            networks = actual.get("NetworkSettings", {}).get("Networks") or {}
            ip_address = None
            network_id = None
            for net_info in networks.values():
                if net_info.get("IPAddress"):
                    ip_address = net_info["IPAddress"]
                    network_id = net_info.get("NetworkID")
                    break
            seen_services.add(service)
            found.append({
                "container_id": identity,
                "service": service,
                "role": service,
                "operation_id": labels["cloudhelm.operation_id"],
                "tty": actual.get("Config", {}).get("Tty"),
                "status": actual.get("State", {}).get("Status"),
                "process_id": actual.get("State", {}).get("Pid"),
                "paused": actual.get("State", {}).get("Paused") is True,
                "restarting": actual.get("State", {}).get("Restarting") is True,
                "running": actual.get("State", {}).get("Running") is True,
                "mounts": mounts,
                "ip_address": ip_address,
                "network_id": network_id,
            })
        return tuple(sorted(found, key=lambda entry: entry["service"]))
