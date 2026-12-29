"""从 cloudhelm.project.json、compose.yaml 和工作区文件解析通用开发环境计划。"""

from __future__ import annotations

import hashlib
import os
import re
import shlex
from dataclasses import dataclass
from graphlib import CycleError, TopologicalSorter
from pathlib import PurePosixPath
from typing import Literal

import rfc8785
import yaml

from modules.common.safe_paths import PrivateRoot, directory_at, exists_at, read_regular
from modules.common.errors import WorkspaceFileError
from modules.workspaces.workspace_views import observe
from packages.contracts.projects.descriptor import (
    DESCRIPTOR_FILENAME,
    MAX_DESCRIPTOR_BYTES,
    ProjectDescriptor,
    ProjectServiceSpec,
    parse_project_descriptor_bytes,
)
from packages.contracts.workspaces.git import WorkspaceBinding, content_digest

from modules.builds.toolchain import ProbeFailure
from .workspace_development_recipe import (
    DEFAULT_DEV_IMAGE, DEFAULT_ECOSYSTEM, GENERIC_DEV_SERVICE, LANGUAGE_DETECTION_RULES,
    LOCKFILE_ECOSYSTEMS, PROFILE_COMPOSE, PROFILE_CONTAINER,
)

MAX_COMPOSE_BYTES = 128 * 1024
MAX_LOCKFILE_BYTES = 8 * 1024 * 1024
_SERVICE_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,62}$")
_IMAGE_REF_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/:@-]{0,254}$")


@dataclass(frozen=True)
class ResolvedDevService:
    name: str
    image: str | None
    dockerfile: str | None = None
    build_context: str = "."
    command: tuple[str, ...] = ()
    working_dir: str = "/workspace"
    environment: tuple[tuple[str, str], ...] = ()
    ports: tuple[int, ...] = ()
    mount_workspace: bool = True
    depends_on: tuple[str, ...] = ()
    healthcheck_kind: Literal["http", "tcp", "exec", "none"] = "none"
    healthcheck_path: str | None = None
    healthcheck_port: int | None = None
    healthcheck_status_min: int = 200
    healthcheck_status_max: int = 399
    healthcheck_command: tuple[str, ...] = ()


@dataclass(frozen=True)
class WorkspaceDevelopmentPlan:
    profile_revision: Literal["compose-dev-r1", "container-dev-r1"]
    services: tuple[ResolvedDevService, ...]
    primary_service: str
    dev_image: str | None
    setup_commands: tuple[tuple[str, ...], ...]
    original_lock_digest: str | None
    dependency_cache_key: str | None
    cache_ecosystems: tuple[str, ...]
    data_revision: str | None = None


def workspace_storage_id(binding: WorkspaceBinding) -> str:
    """与 WorkfileStore 保持一致的物理工作区目录命名。"""
    if type(binding) is not WorkspaceBinding:
        raise ProbeFailure("workspace_development_binding_invalid")
    canonical = rfc8785.dumps([binding.project_id, binding.workspace_id])
    return "workspace-" + hashlib.sha256(canonical).hexdigest()


def _read_optional_descriptor(files_fd: int) -> ProjectDescriptor | None:
    if not exists_at(files_fd, DESCRIPTOR_FILENAME):
        return None
    try:
        raw = read_regular(files_fd, DESCRIPTOR_FILENAME, MAX_DESCRIPTOR_BYTES)
        return parse_project_descriptor_bytes(raw)
    except (OSError, ValueError, WorkspaceFileError):
        raise ProbeFailure("workspace_development_descriptor_invalid") from None


def _file_exists(files_fd: int, rel_path: str) -> bool:
    parts = PurePosixPath(rel_path).parts
    if not parts:
        return False
    if len(parts) == 1:
        return exists_at(files_fd, parts[0])
    try:
        with directory_at(files_fd, "/".join(parts[:-1])) as parent_fd:
            return exists_at(parent_fd, parts[-1])
    except WorkspaceFileError:
        return False


def _read_optional_compose(files_fd: int, compose_path: str) -> dict | None:
    if not _file_exists(files_fd, compose_path):
        return None
    try:
        raw = read_regular(files_fd, compose_path, MAX_COMPOSE_BYTES)
        parsed = yaml.safe_load(raw.decode("utf-8"))
    except (OSError, UnicodeError, yaml.YAMLError, WorkspaceFileError):
        return None
    return parsed if isinstance(parsed, dict) else None


_NODE_FALLBACK_SUFFIXES = (".mjs", ".cjs", ".test.js", ".test.mjs", ".test.cjs", ".spec.js", ".spec.mjs")


def detect_language_image(file_paths: tuple[str, ...]) -> tuple[str, str]:
    """按项目根目录或一级子目录的特征文件推断默认开发基础镜像。"""
    by_depth: list[tuple[int, str, str]] = []
    for rel in file_paths:
        parts = PurePosixPath(rel).parts
        if len(parts) <= 2:
            by_depth.append((len(parts), parts[-1], rel))
    by_depth.sort(key=lambda item: (item[0], item[2]))
    names_by_depth = [name for _, name, _ in by_depth]
    for markers, ecosystem, image in LANGUAGE_DETECTION_RULES:
        if any(marker in names_by_depth for marker in markers):
            return ecosystem, image
    if any(
        "node_modules" not in PurePosixPath(rel).parts
        and rel.lower().endswith(_NODE_FALLBACK_SUFFIXES)
        for rel in file_paths
    ):
        return "node", "node:22-alpine"
    return DEFAULT_ECOSYSTEM, DEFAULT_DEV_IMAGE


def _detect_lockfiles(
    files_fd: int,
    descriptor: ProjectDescriptor | None,
    file_paths: tuple[str, ...],
    fallback_ecosystem: str,
) -> tuple[str | None, str | None, tuple[str, ...]]:
    entries: list[tuple[str, str, str]] = []
    ecosystems: list[str] = []

    if descriptor is not None and descriptor.dependency_manifests:
        for manifest in descriptor.dependency_manifests:
            eco = manifest.ecosystem.lower()
            if eco not in ecosystems:
                ecosystems.append(eco)
            target = manifest.lock_path or manifest.manifest_path
            if _file_exists(files_fd, target):
                raw = read_regular(files_fd, target, MAX_LOCKFILE_BYTES)
                entries.append((eco, target, content_digest(raw)))
    else:
        for rel in sorted(file_paths):
            parts = PurePosixPath(rel).parts
            if len(parts) > 2:
                continue
            eco = LOCKFILE_ECOSYSTEMS.get(parts[-1])
            if eco is None:
                continue
            if eco not in ecosystems:
                ecosystems.append(eco)
            raw = read_regular(files_fd, rel, MAX_LOCKFILE_BYTES)
            entries.append((eco, rel, content_digest(raw)))

    if not ecosystems:
        ecosystems = [fallback_ecosystem]
    if not entries:
        return None, None, tuple(ecosystems)

    entries.sort()
    lock_digest = "sha256:" + hashlib.sha256(rfc8785.dumps(entries)).hexdigest()
    cache_key = "sha256:" + hashlib.sha256(
        rfc8785.dumps({"ecosystems": sorted(ecosystems), "locks": entries})
    ).hexdigest()
    return lock_digest, cache_key, tuple(ecosystems)


def _parse_compose_command(raw_command) -> tuple[str, ...]:
    if isinstance(raw_command, list) and all(isinstance(item, str) for item in raw_command):
        return tuple(raw_command)
    if isinstance(raw_command, str) and raw_command.strip():
        return tuple(shlex.split(raw_command))
    return ()


def _parse_compose_env(raw_env) -> tuple[tuple[str, str], ...]:
    items: list[tuple[str, str]] = []
    if isinstance(raw_env, dict):
        for key, value in sorted(raw_env.items()):
            if isinstance(key, str) and value is not None:
                items.append((key, str(value)))
    elif isinstance(raw_env, list):
        for entry in raw_env:
            if isinstance(entry, str) and "=" in entry:
                key, value = entry.split("=", 1)
                items.append((key, value))
    return tuple(items)


def _parse_compose_ports(raw_ports) -> tuple[int, ...]:
    result: list[int] = []
    if not isinstance(raw_ports, list):
        return ()
    for item in raw_ports:
        port_value = None
        if isinstance(item, int):
            port_value = item
        elif isinstance(item, str):
            target = item.split("/")[-2] if "/" in item else item
            target = target.rsplit(":", 1)[-1]
            if target.isdigit():
                port_value = int(target)
        elif isinstance(item, dict) and isinstance(item.get("target"), int):
            port_value = item["target"]
        if port_value is not None and 1 <= port_value <= 65535 and port_value not in result:
            result.append(port_value)
    return tuple(result)


def _parse_compose_depends(raw_depends) -> tuple[str, ...]:
    if isinstance(raw_depends, list):
        return tuple(str(item) for item in raw_depends if isinstance(item, str) and _SERVICE_NAME_RE.fullmatch(item))
    if isinstance(raw_depends, dict):
        return tuple(str(key) for key in raw_depends if isinstance(key, str) and _SERVICE_NAME_RE.fullmatch(key))
    return ()


def _service_from_descriptor(
    name: str, spec: ProjectServiceSpec, fallback_image: str,
    compose_service: dict | None = None,
) -> ResolvedDevService:
    is_build = spec.build is not None
    image = spec.image or (None if is_build else fallback_image)
    context = (spec.build.context.strip("/") or ".") if is_build else "."
    raw_df = spec.build.dockerfile.lstrip("/") if is_build else None
    dockerfile = (
        None
        if raw_df is None
        else (raw_df if (context == "." or raw_df.startswith(context + "/")) else f"{context}/{raw_df}")
    )
    working_dir = "/workspace" if context == "." else "/workspace/" + context.strip("/")
    hc = spec.healthcheck
    # 构建型业务服务在开发容器中以待机命令行方式运行，供沙箱执行测试/检查，不运行生产监听进程；
    # 仅对中间件/预构建镜像服务启用声明的健康探针。
    use_healthcheck = not is_build
    compose_env = _parse_compose_env(compose_service.get("environment")) if isinstance(compose_service, dict) else ()
    return ResolvedDevService(
        name=name,
        image=image,
        dockerfile=dockerfile,
        build_context=context,
        working_dir=working_dir if is_build else "/",
        environment=compose_env,
        ports=spec.ports,
        mount_workspace=is_build,
        depends_on=spec.depends_on,
        healthcheck_kind=hc.kind if use_healthcheck else "none",
        healthcheck_path=hc.path if use_healthcheck else None,
        healthcheck_port=(hc.port or (spec.ports[0] if spec.ports else None)) if use_healthcheck else None,
        healthcheck_status_min=hc.status_min,
        healthcheck_status_max=hc.status_max,
        healthcheck_command=hc.command if use_healthcheck else (),
    )


def _service_from_compose(name: str, raw: dict, fallback_image: str) -> ResolvedDevService:
    build = raw.get("build")
    is_build = build is not None
    dockerfile = None
    context = "."
    if isinstance(build, str):
        context = build.strip("/") or "."
        dockerfile = f"{context}/Dockerfile" if context != "." else "Dockerfile"
    elif isinstance(build, dict):
        raw_ctx = str(build.get("context", ".")).strip("/") or "."
        raw_df = str(build.get("dockerfile", "Dockerfile")).lstrip("/")
        context = raw_ctx
        dockerfile = raw_df if (raw_ctx == "." or raw_df.startswith(raw_ctx + "/")) else f"{raw_ctx}/{raw_df}"
    raw_image = raw.get("image")
    image = raw_image if isinstance(raw_image, str) and _IMAGE_REF_RE.fullmatch(raw_image) else None
    if image is None and not is_build:
        image = fallback_image
    working_dir = "/workspace" if context == "." else "/workspace/" + context.strip("/")
    return ResolvedDevService(
        name=name,
        image=image,
        dockerfile=dockerfile,
        build_context=context,
        command=_parse_compose_command(raw.get("command")),
        working_dir=working_dir if is_build else "/",
        environment=_parse_compose_env(raw.get("environment")),
        ports=_parse_compose_ports(raw.get("ports")),
        mount_workspace=is_build,
        depends_on=_parse_compose_depends(raw.get("depends_on")),
    )


def _order_services(services: dict[str, ResolvedDevService]) -> tuple[ResolvedDevService, ...]:
    graph = {name: tuple(dep for dep in svc.depends_on if dep in services) for name, svc in services.items()}
    try:
        ordered_names = tuple(TopologicalSorter(graph).static_order())
    except CycleError:
        raise ProbeFailure("workspace_development_service_dependency_cycle") from None
    return tuple(services[name] for name in ordered_names)


def resolve_workspace_development_plan(storage, binding: WorkspaceBinding) -> WorkspaceDevelopmentPlan:
    """在工作区只读视图下解析开发容器计划，不执行任何安装或构建。"""
    root = None
    try:
        storage.observe()
        root = PrivateRoot(storage.workspace_root)
        workspace_id = workspace_storage_id(binding)
        with root.exclusive() as root_fd, directory_at(root_fd, workspace_id) as ws_fd:
            with directory_at(ws_fd, "files") as files_fd:
                current = observe(files_fd)
                file_paths = tuple(item.path for item in current.manifest.files)
                descriptor = _read_optional_descriptor(files_fd)
                compose_path = descriptor.compose_path if descriptor is not None else "compose.yaml"
                compose = _read_optional_compose(files_fd, compose_path)
                ecosystem, detected_image = detect_language_image(file_paths)
                lock_digest, cache_key, cache_ecosystems = _detect_lockfiles(
                    files_fd, descriptor, file_paths, ecosystem,
                )
    except ProbeFailure:
        raise
    except (OSError, ValueError, WorkspaceFileError):
        raise ProbeFailure("workspace_development_plan_resolution_failed") from None
    finally:
        if root is not None:
            root.close()

    dev_env = descriptor.dev_environment if descriptor is not None else None
    setup_commands = dev_env.setup_commands if dev_env is not None else ()
    dev_image = (dev_env.image if dev_env and dev_env.image else None) or detected_image
    dev_dockerfile = dev_env.dockerfile if dev_env else None
    declared_services: dict[str, ResolvedDevService] = {}

    compose_services = compose.get("services") if isinstance(compose, dict) and isinstance(compose.get("services"), dict) else {}
    if descriptor is not None and descriptor.services:
        for name, svc in descriptor.services.items():
            raw_compose_svc = compose_services.get(name) if isinstance(compose_services.get(name), dict) else None
            declared_services[name] = _service_from_descriptor(name, svc, dev_image, raw_compose_svc)
    elif compose_services:
        for name, raw in compose_services.items():
            if isinstance(name, str) and _SERVICE_NAME_RE.fullmatch(name) and isinstance(raw, dict):
                declared_services[name] = _service_from_compose(name, raw, dev_image)

    selected: dict[str, ResolvedDevService] = {}
    if dev_env is not None and dev_env.start_services:
        for svc_name in dev_env.start_services:
            if svc_name in declared_services:
                selected[svc_name] = declared_services[svc_name]
        # 补齐被选服务的 depends_on 依赖
        queue = list(selected.values())
        while queue:
            current_svc = queue.pop()
            for dep in current_svc.depends_on:
                if dep in declared_services and dep not in selected:
                    selected[dep] = declared_services[dep]
                    queue.append(declared_services[dep])
    elif len(declared_services) > 1:
        selected = dict(declared_services)
    elif len(declared_services) == 1 and dev_env is None:
        selected = dict(declared_services)

    has_workspace_service = any(svc.mount_workspace for svc in selected.values())
    if not selected or (dev_env is not None and (dev_env.image or dev_env.dockerfile) and not has_workspace_service):
        primary_name = (
            descriptor.effective_entry_service()
            if descriptor is not None and descriptor.effective_entry_service()
            and descriptor.effective_entry_service() not in selected
            else GENERIC_DEV_SERVICE
        )
        if primary_name in selected:
            primary_name = GENERIC_DEV_SERVICE
        selected[primary_name] = ResolvedDevService(
            name=primary_name,
            image=None if dev_dockerfile else dev_image,
            dockerfile=dev_dockerfile,
            build_context=".",
            working_dir="/workspace",
            mount_workspace=True,
            depends_on=tuple(sorted(selected)),
        )

    ordered = _order_services(selected)
    profile_revision: Literal["compose-dev-r1", "container-dev-r1"] = (
        PROFILE_COMPOSE if len(ordered) > 1 else PROFILE_CONTAINER
    )
    entry = descriptor.effective_entry_service() if descriptor is not None else None
    if entry and any(svc.name == entry and svc.mount_workspace for svc in ordered):
        primary_service = entry
    else:
        workspace_svcs = [svc.name for svc in ordered if svc.mount_workspace]
        primary_service = workspace_svcs[0] if workspace_svcs else ordered[0].name

    return WorkspaceDevelopmentPlan(
        profile_revision=profile_revision,
        services=ordered,
        primary_service=primary_service,
        dev_image=dev_image,
        setup_commands=setup_commands,
        original_lock_digest=lock_digest,
        dependency_cache_key=cache_key,
        cache_ecosystems=cache_ecosystems,
        data_revision=None,
    )
