"""通用项目描述符（cloudhelm.project.json）契约。"""

from __future__ import annotations

import fnmatch
import json
import re
from typing import Annotated, Literal

from pydantic import Field, field_validator, model_validator

from packages.contracts.common.primitives import Contract, Identifier
from packages.contracts.workspaces.git import workspace_path

DESCRIPTOR_SCHEMA_REVISION = "project-descriptor-r2"
DESCRIPTOR_FILENAME = "cloudhelm.project.json"
MAX_DESCRIPTOR_BYTES = 32 * 1024

ServiceKey = Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,62}$")]
PreviewMode = Literal["web_http", "api_http", "none"]
HttpMethod = Literal["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD"]

_HOST_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,252}$")
_IMAGE_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/:@-]{0,254}$")
_EXECUTABLE_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]{0,63}$")
_WINDOWS_DEVICES = {"con", "prn", "aux", "nul", *(f"{kind}{n}" for kind in ("com", "lpt") for n in range(1, 10))}


def _check_glob_patterns(values: tuple[str, ...]) -> tuple[str, ...]:
    for pattern in values:
        if (
            not pattern
            or len(pattern.encode("utf-8")) > 1024
            or pattern.startswith("/")
            or "\\" in pattern
            or any(ord(ch) < 32 or ord(ch) == 127 for ch in pattern)
            or any(ch in pattern for ch in '<>"|:')
        ):
            raise ValueError("project_descriptor_glob_invalid")
        parts = pattern.split("/")
        if len(parts) > 32:
            raise ValueError("project_descriptor_glob_invalid")
        for part in parts:
            if (
                part in {"", ".", ".."}
                or (part != "**" and "**" in part)
                or part.endswith((".", " "))
                or len(part.encode("utf-8")) > 255
            ):
                raise ValueError("project_descriptor_glob_invalid")
            if not any(ch in part for ch in "*?["):
                if part.split(".", 1)[0].casefold() in _WINDOWS_DEVICES:
                    raise ValueError("project_descriptor_glob_invalid")
    return values


def check_preview_path(value: str) -> str:
    if (
        not value.startswith("/")
        or value.startswith(("//", "/__cloudhelm"))
        or not value.isascii()
        or not value.isprintable()
        or any(ch in value for ch in " \\?#")
        or {".", ".."}.intersection(value.split("/"))
    ):
        raise ValueError("project_preview_path_invalid")
    return value


def _check_rel_dir(value: str) -> str:
    return "." if value == "." else workspace_path(value, allow_root=True)


def _check_command_tuple(values: tuple[str, ...]) -> tuple[str, ...]:
    if not values:
        raise ValueError("project_command_empty")
    for item in values:
        if not item or len(item) > 1024 or "\x00" in item or "\n" in item or "\r" in item:
            raise ValueError("project_command_arg_invalid")
    return values


class ProjectServiceBuild(Contract):
    context: str = Field(default=".", max_length=256)
    dockerfile: str = Field(default="Dockerfile", max_length=256)
    target: str | None = Field(default=None, min_length=1, max_length=128)
    args: dict[str, str] = Field(default_factory=dict, max_length=64)

    @field_validator("context")
    @classmethod
    def check_context(cls, value: str) -> str:
        return _check_rel_dir(value)

    @field_validator("dockerfile")
    @classmethod
    def check_dockerfile(cls, value: str) -> str:
        return workspace_path(value)


class ProjectServiceHealthcheck(Contract):
    kind: Literal["http", "tcp", "exec", "none"] = "none"
    path: str | None = Field(default=None, min_length=1, max_length=256)
    port: int | None = Field(default=None, strict=True, ge=1, le=65535)
    status_min: int = Field(default=200, strict=True, ge=100, le=599)
    status_max: int = Field(default=399, strict=True, ge=100, le=599)
    command: tuple[str, ...] = Field(default=(), max_length=32)
    interval_seconds: int = Field(default=10, strict=True, ge=1, le=300)
    timeout_seconds: int = Field(default=5, strict=True, ge=1, le=120)

    @field_validator("path")
    @classmethod
    def check_path(cls, value: str | None) -> str | None:
        if value is not None and not value.startswith("/"):
            raise ValueError("project_healthcheck_path_invalid")
        return value

    @model_validator(mode="after")
    def check_kind(self):
        if self.status_min > self.status_max:
            raise ValueError("project_healthcheck_status_range_invalid")
        if self.kind == "http" and self.path is None:
            raise ValueError("project_healthcheck_http_path_required")
        if self.kind == "tcp" and self.port is None:
            raise ValueError("project_healthcheck_tcp_port_required")
        if self.kind == "exec":
            _check_command_tuple(self.command)
        return self


class ProjectServiceSpec(Contract):
    build: ProjectServiceBuild | None = None
    image: str | None = Field(default=None, min_length=1, max_length=255)
    ports: tuple[int, ...] = Field(default=(), max_length=16)
    healthcheck: ProjectServiceHealthcheck = Field(default_factory=ProjectServiceHealthcheck)
    depends_on: tuple[ServiceKey, ...] = Field(default=(), max_length=16)
    volumes: tuple[str, ...] = Field(default=(), max_length=32)

    @field_validator("image")
    @classmethod
    def check_image(cls, value: str | None) -> str | None:
        if value is not None and not _IMAGE_PATTERN.fullmatch(value):
            raise ValueError("project_service_image_invalid")
        return value

    @field_validator("ports")
    @classmethod
    def check_ports(cls, values: tuple[int, ...]) -> tuple[int, ...]:
        for port in values:
            if not (1 <= port <= 65535):
                raise ValueError("project_service_port_invalid")
        if len(set(values)) != len(values):
            raise ValueError("project_service_port_duplicate")
        return values

    @model_validator(mode="after")
    def check_source(self):
        if self.build is None and self.image is None:
            raise ValueError("project_service_build_or_image_required")
        return self


class ProjectCommandSpec(Contract):
    id: Identifier
    command: tuple[str, ...] = Field(min_length=1, max_length=64)
    working_dir: str = Field(default=".", max_length=256)
    service: ServiceKey | None = None
    paths: tuple[str, ...] = Field(default=(), max_length=32)
    timeout_seconds: int = Field(default=60, strict=True, ge=1, le=600)

    @field_validator("command")
    @classmethod
    def check_command(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        return _check_command_tuple(values)

    @field_validator("working_dir")
    @classmethod
    def check_dir(cls, value: str) -> str:
        return _check_rel_dir(value)

    @field_validator("paths")
    @classmethod
    def check_paths(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(workspace_path(item) for item in values)


class ProjectHttpService(Contract):
    service: Identifier
    host: str = Field(default="127.0.0.1", min_length=1, max_length=253)
    port: int = Field(strict=True, ge=1, le=65535)
    allowed_methods: tuple[HttpMethod, ...] = ("GET", "POST", "PUT", "PATCH", "DELETE", "HEAD")

    @field_validator("host")
    @classmethod
    def check_host(cls, value: str) -> str:
        if not _HOST_PATTERN.fullmatch(value):
            raise ValueError("project_http_service_host_invalid")
        return value


class ProjectDevEnvironment(Contract):
    image: str | None = Field(default=None, min_length=1, max_length=255)
    dockerfile: str | None = Field(default=None, max_length=256)
    setup_commands: tuple[tuple[str, ...], ...] = Field(default=(), max_length=16)
    start_services: tuple[str, ...] = Field(default=(), max_length=16)
    test_commands: tuple[ProjectCommandSpec, ...] = Field(default=(), max_length=16)
    lint_commands: tuple[ProjectCommandSpec, ...] = Field(default=(), max_length=16)
    build_commands: tuple[ProjectCommandSpec, ...] = Field(default=(), max_length=16)
    http_probe_services: tuple[ProjectHttpService, ...] = Field(default=(), max_length=16)
    sandbox_exec_enabled: bool = True
    allowed_executables: tuple[str, ...] = Field(default=(), max_length=32)

    @field_validator("allowed_executables")
    @classmethod
    def check_allowed_executables(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        for name in values:
            if not _EXECUTABLE_PATTERN.fullmatch(name) or ".." in name:
                raise ValueError("project_dev_executable_invalid")
        if len(set(values)) != len(values):
            raise ValueError("project_dev_executable_duplicate")
        return values

    @field_validator("image")
    @classmethod
    def check_image(cls, value: str | None) -> str | None:
        if value is not None and not _IMAGE_PATTERN.fullmatch(value):
            raise ValueError("project_dev_image_invalid")
        return value

    @field_validator("dockerfile")
    @classmethod
    def check_dockerfile(cls, value: str | None) -> str | None:
        return None if value is None else workspace_path(value)

    @field_validator("setup_commands")
    @classmethod
    def check_setup(cls, commands: tuple[tuple[str, ...], ...]) -> tuple[tuple[str, ...], ...]:
        return tuple(_check_command_tuple(cmd) for cmd in commands)

    @model_validator(mode="after")
    def check_unique_ids(self):
        for group in (self.test_commands, self.lint_commands, self.build_commands):
            if len({item.id for item in group}) != len(group):
                raise ValueError("project_dev_command_id_duplicate")
        if len({item.service for item in self.http_probe_services}) != len(self.http_probe_services):
            raise ValueError("project_http_service_duplicate")
        return self


class ProjectHttpCheck(Contract):
    id: Identifier
    service: ServiceKey | None = None
    url: str | None = Field(default=None, min_length=1, max_length=512)
    path: str = Field(default="/", min_length=1, max_length=256)
    method: HttpMethod = "GET"
    headers: dict[str, str] = Field(default_factory=dict, max_length=32)
    expected_statuses: tuple[int, ...] = Field(default=(200,), min_length=1, max_length=16)
    body_contains: str | None = Field(default=None, max_length=512)
    json_path: str | None = Field(
        default=None, min_length=1, max_length=256, exclude_if=lambda value: value is None,
    )
    json_equals: str | int | float | bool | None = Field(
        default=None, exclude_if=lambda value: value is None,
    )

    @field_validator("path")
    @classmethod
    def check_path(cls, value: str) -> str:
        if not value.startswith("/"):
            raise ValueError("project_acceptance_path_invalid")
        return value

    @field_validator("expected_statuses")
    @classmethod
    def check_statuses(cls, values: tuple[int, ...]) -> tuple[int, ...]:
        if any(not (100 <= code <= 599) for code in values):
            raise ValueError("project_acceptance_status_invalid")
        return values

    @model_validator(mode="after")
    def check_json_assertion(self):
        if self.json_equals is not None and self.json_path is None:
            raise ValueError("project_acceptance_json_path_required")
        return self


class ProjectAcceptanceConfig(Contract):
    mode: Literal["none", "commands", "http_checks"] = "none"
    commands: tuple[ProjectCommandSpec, ...] = Field(default=(), max_length=16)
    http_checks: tuple[ProjectHttpCheck, ...] = Field(default=(), max_length=32)
    protected_paths: tuple[str, ...] = Field(
        default=(), max_length=64, exclude_if=lambda value: not value,
    )

    @field_validator("protected_paths")
    @classmethod
    def check_protected_paths(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        return _check_glob_patterns(values)

    @model_validator(mode="after")
    def check_mode(self):
        command_ids = [item.id for item in self.commands]
        http_ids = [item.id for item in self.http_checks]
        if len(set(command_ids)) != len(command_ids):
            raise ValueError("project_acceptance_command_id_duplicate")
        if len(set(http_ids)) != len(http_ids):
            raise ValueError("project_acceptance_check_id_duplicate")
        if set(command_ids) & set(http_ids):
            raise ValueError("project_acceptance_check_id_duplicate")
        if self.mode == "commands" and not self.commands:
            raise ValueError("project_acceptance_commands_required")
        if self.mode == "http_checks" and not self.http_checks:
            raise ValueError("project_acceptance_http_checks_required")
        return self

    def check_ids(self) -> tuple[str, ...]:
        if self.mode == "none":
            return ()
        return tuple(item.id for item in self.commands) + tuple(item.id for item in self.http_checks)


class ProjectMigrationConfig(Contract):
    service: ServiceKey
    command: tuple[str, ...] = Field(min_length=1, max_length=64)
    version_command: tuple[str, ...] | None = Field(default=None, min_length=1, max_length=64)
    database_service: ServiceKey | None = None

    @field_validator("command")
    @classmethod
    def check_command(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        return _check_command_tuple(values)

    @field_validator("version_command")
    @classmethod
    def check_version_command(cls, values: tuple[str, ...] | None) -> tuple[str, ...] | None:
        return None if values is None else _check_command_tuple(values)


class ProjectDependencyManifest(Contract):
    ecosystem: Identifier
    manifest_path: str
    lock_path: str | None = None

    @field_validator("manifest_path")
    @classmethod
    def check_manifest(cls, value: str) -> str:
        return workspace_path(value)

    @field_validator("lock_path")
    @classmethod
    def check_lock(cls, value: str | None) -> str | None:
        return None if value is None else workspace_path(value)


class ProjectPreviewEntry(Contract):
    name: ServiceKey
    service: ServiceKey
    container_port: int = Field(strict=True, ge=1, le=65535)
    mode: Literal["web_http", "api_http"] = "web_http"
    health_path: str = Field(default="/", min_length=1, max_length=256)
    docs_path: str | None = Field(default=None, min_length=1, max_length=256)

    @field_validator("health_path", "docs_path")
    @classmethod
    def check_paths(cls, value: str | None) -> str | None:
        return None if value is None else check_preview_path(value)

    @model_validator(mode="after")
    def check_mode(self):
        if self.mode == "web_http" and self.docs_path is not None:
            raise ValueError("project_preview_docs_path_api_only")
        return self


class ProjectPreviewResourceLimit(Contract):
    memory_mib: int = Field(default=1024, strict=True, ge=64, le=8192)
    cpu_millicores: int = Field(default=1000, strict=True, ge=100, le=8000)
    pids_limit: int = Field(default=256, strict=True, ge=32, le=4096)


class ProjectPreviewConfig(Contract):
    mode: PreviewMode
    entry_service: ServiceKey | None = None
    container_port: int | None = Field(default=None, strict=True, ge=1, le=65535)
    health_path: str = Field(default="/", min_length=1, max_length=256)
    docs_path: str | None = Field(default=None, min_length=1, max_length=256)
    entries: tuple[ProjectPreviewEntry, ...] = Field(
        default=(), max_length=8, exclude_if=lambda value: not value,
    )
    resources: dict[ServiceKey, ProjectPreviewResourceLimit] = Field(
        default_factory=dict, max_length=16, exclude_if=lambda value: not value,
    )
    default_resources: ProjectPreviewResourceLimit | None = Field(
        default=None, exclude_if=lambda value: value is None,
    )
    env_binding_id: Identifier | None = Field(
        default=None, exclude_if=lambda value: value is None,
    )
    parameters: dict[str, str] = Field(
        default_factory=dict, max_length=64, exclude_if=lambda value: not value,
    )
    seed_command: ProjectCommandSpec | None = Field(
        default=None, exclude_if=lambda value: value is None,
    )

    @field_validator("health_path", "docs_path")
    @classmethod
    def check_paths(cls, value: str | None) -> str | None:
        return None if value is None else check_preview_path(value)

    @model_validator(mode="before")
    @classmethod
    def fill_primary_from_entries(cls, data):
        if isinstance(data, dict) and data.get("mode") in {"web_http", "api_http"}:
            entries = data.get("entries")
            if entries and data.get("entry_service") is None and data.get("container_port") is None:
                first = entries[0]
                if isinstance(first, dict):
                    return {
                        **data,
                        "entry_service": first.get("service"),
                        "container_port": first.get("container_port"),
                        "health_path": first.get("health_path", "/"),
                        "docs_path": first.get("docs_path"),
                    }
                if isinstance(first, ProjectPreviewEntry):
                    return {
                        **data,
                        "entry_service": first.service,
                        "container_port": first.container_port,
                        "health_path": first.health_path,
                        "docs_path": first.docs_path,
                    }
        return data

    @model_validator(mode="after")
    def check_mode(self):
        if self.mode == "none":
            if (
                self.entry_service is not None
                or self.container_port is not None
                or self.docs_path is not None
                or self.entries
            ):
                raise ValueError("project_preview_none_forbids_target")
        else:
            if self.entry_service is None or self.container_port is None:
                raise ValueError("project_preview_target_required")
            if self.mode == "web_http" and self.docs_path is not None:
                raise ValueError("project_preview_docs_path_api_only")
            if len({item.name for item in self.entries}) != len(self.entries):
                raise ValueError("project_preview_entry_duplicate")
        return self

    def all_entries(self) -> tuple[ProjectPreviewEntry, ...]:
        if self.mode == "none" or self.entry_service is None or self.container_port is None:
            return ()
        primary = ProjectPreviewEntry(
            name=self.entry_service,
            service=self.entry_service,
            container_port=self.container_port,
            mode=self.mode,
            health_path=self.health_path,
            docs_path=self.docs_path,
        )
        items: list[ProjectPreviewEntry] = []
        seen_names: set[str] = set()
        seen_targets: set[tuple[str, int]] = set()
        if self.entries:
            matched_primary = any(
                item.service == primary.service and item.container_port == primary.container_port
                for item in self.entries
            )
            if not matched_primary:
                items.append(primary)
                seen_names.add(primary.name)
                seen_targets.add((primary.service, primary.container_port))
            for item in self.entries:
                if item.name in seen_names or (item.service, item.container_port) in seen_targets:
                    continue
                items.append(item)
                seen_names.add(item.name)
                seen_targets.add((item.service, item.container_port))
            return tuple(items)
        return (primary,)

    def check_services(self, services: set[str]) -> None:
        if self.mode != "none":
            if self.entry_service not in services:
                raise ValueError("project_preview_service_missing")
            for entry in self.entries:
                if entry.service not in services:
                    raise ValueError("project_preview_service_missing")
        for service in self.resources:
            if service not in services:
                raise ValueError("project_preview_service_missing")
        if self.seed_command is not None and self.seed_command.service is not None:
            if self.seed_command.service not in services:
                raise ValueError("project_preview_service_missing")


class ProjectBackupConfig(Contract):
    service: ServiceKey | None = None
    dump_command: tuple[str, ...] = Field(default=(), max_length=32)
    restore_command: tuple[str, ...] = Field(default=(), max_length=32)
    volumes: tuple[str, ...] = Field(default=(), max_length=32)
    retention_count: int = Field(default=10, strict=True, ge=1, le=100)

    @field_validator("dump_command", "restore_command")
    @classmethod
    def check_commands(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        if values:
            return _check_command_tuple(values)
        return values


class ProjectDescriptor(Contract):
    """通用项目描述符，声明服务、开发环境、预览、验收、迁移、备份与可写范围。"""

    schema_revision: Literal["project-descriptor-r2"] = DESCRIPTOR_SCHEMA_REVISION
    project_kind: Identifier = "generic-web"
    compose_path: str = "compose.yaml"
    entry_service: ServiceKey | None = None
    services: dict[ServiceKey, ProjectServiceSpec] = Field(default_factory=dict, max_length=16)
    dev_environment: ProjectDevEnvironment | None = Field(
        default=None, exclude_if=lambda value: value is None,
    )
    preview: ProjectPreviewConfig = Field(default_factory=lambda: ProjectPreviewConfig(mode="none"))
    acceptance: ProjectAcceptanceConfig = Field(default_factory=lambda: ProjectAcceptanceConfig(mode="none"))
    migrations: ProjectMigrationConfig | None = Field(
        default=None, exclude_if=lambda value: value is None,
    )
    backup: ProjectBackupConfig | None = Field(
        default=None, exclude_if=lambda value: value is None,
    )
    mutable_path_globs: tuple[str, ...] = Field(default=(), max_length=64)
    protected_path_globs: tuple[str, ...] = Field(
        default=("**/.env", "**/.env.*", "*.pem", "*.key", ".gitmodules", ".lfsconfig"),
        max_length=64,
    )
    dependency_manifests: tuple[ProjectDependencyManifest, ...] = Field(default=(), max_length=16)
    sandbox_exec_enabled: bool = True

    @field_validator("compose_path")
    @classmethod
    def check_compose_path(cls, value: str) -> str:
        return workspace_path(value)

    @field_validator("mutable_path_globs", "protected_path_globs")
    @classmethod
    def check_globs(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        for pattern in values:
            if not pattern or pattern.startswith("/") or "\\" in pattern or ".." in pattern.split("/"):
                raise ValueError("project_descriptor_glob_invalid")
        return values

    @model_validator(mode="after")
    def check_cross_refs(self):
        if self.services:
            names = set(self.services)
            if self.entry_service is not None and self.entry_service not in names:
                raise ValueError("project_entry_service_missing")
            self.preview.check_services(names)
            if self.migrations is not None:
                if self.migrations.service not in names:
                    raise ValueError("project_migration_service_missing")
                if (
                    self.migrations.database_service is not None
                    and self.migrations.database_service not in names
                ):
                    raise ValueError("project_migration_database_service_missing")
            for spec in self.services.values():
                if not set(spec.depends_on) <= names:
                    raise ValueError("project_service_depends_on_missing")
        return self

    def effective_entry_service(self) -> str | None:
        return self.entry_service or self.preview.entry_service

    def effective_sandbox_enabled(self) -> bool:
        if self.dev_environment is not None:
            return self.sandbox_exec_enabled and self.dev_environment.sandbox_exec_enabled
        return self.sandbox_exec_enabled

    def test_commands(self) -> tuple[ProjectCommandSpec, ...]:
        return self.dev_environment.test_commands if self.dev_environment is not None else ()

    def lint_commands(self) -> tuple[ProjectCommandSpec, ...]:
        return self.dev_environment.lint_commands if self.dev_environment is not None else ()

    def build_commands(self) -> tuple[ProjectCommandSpec, ...]:
        return self.dev_environment.build_commands if self.dev_environment is not None else ()

    def http_probe_services(self) -> tuple[ProjectHttpService, ...]:
        return self.dev_environment.http_probe_services if self.dev_environment is not None else ()

    def allowed_executables(self) -> tuple[str, ...]:
        return self.dev_environment.allowed_executables if self.dev_environment is not None else ()

    def all_protected_path_globs(self) -> tuple[str, ...]:
        merged = list(self.protected_path_globs)
        seen = {item.casefold() for item in merged}
        for pattern in self.acceptance.protected_paths:
            key = pattern.casefold()
            if key not in seen:
                seen.add(key)
                merged.append(pattern)
        return tuple(merged)


def match_workspace_glob(path: str, pattern: str) -> bool:
    """按 POSIX glob（支持 **/）匹配相对路径。"""
    if pattern == path:
        return True
    if "**/" in pattern:
        prefix, suffix = pattern.split("**/", 1)
        if prefix and not path.startswith(prefix):
            return False
        rest = path[len(prefix):]
        parts = rest.split("/")
        return any(fnmatch.fnmatchcase("/".join(parts[i:]), suffix) for i in range(len(parts)))
    if pattern.endswith("/**"):
        base = pattern[:-3]
        return path == base or path.startswith(base + "/")
    return fnmatch.fnmatchcase(path, pattern)


def is_path_mutable(path: str, descriptor: ProjectDescriptor) -> bool:
    """受保护路径优先；mutable_path_globs 为空时默认全仓可写。"""
    if any(match_workspace_glob(path, pattern) for pattern in descriptor.all_protected_path_globs()):
        return False
    if not descriptor.mutable_path_globs:
        return True
    return any(match_workspace_glob(path, pattern) for pattern in descriptor.mutable_path_globs)


def parse_project_descriptor_bytes(raw: bytes) -> ProjectDescriptor:
    if len(raw) > MAX_DESCRIPTOR_BYTES:
        raise ValueError("project_descriptor_too_large")
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise ValueError("project_descriptor_invalid_json") from None
    return ProjectDescriptor.model_validate(parsed)


def diagnose_project_descriptor_bytes(raw: bytes) -> list[dict[str, str]]:
    """返回脱敏后的字段诊断列表（最多 8 条）。"""
    from pydantic import ValidationError

    if len(raw) > MAX_DESCRIPTOR_BYTES:
        return [{"loc": "$", "type": "too_large", "msg": "Descriptor exceeds 32 KiB limit"}]
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return [{"loc": "$", "type": "invalid_json", "msg": "Descriptor must be valid UTF-8 JSON"}]
    try:
        ProjectDescriptor.model_validate(parsed)
    except ValidationError as error:
        diagnostics: list[dict[str, str]] = []
        for item in error.errors(include_url=False, include_input=False)[:8]:
            loc = ".".join(str(part) for part in item.get("loc", ())) or "$"
            diagnostics.append({
                "loc": loc[:128],
                "type": str(item.get("type", "validation_error"))[:64],
                "msg": str(item.get("msg", "invalid value"))[:200],
            })
        return diagnostics
    return []


PROJECT_DESCRIPTOR_SCHEMA_HINT = (
    "cloudhelm.project.json（schema_revision='project-descriptor-r2'）关键字段与类型：\n"
    "- schema_revision: 固定字符串 'project-descriptor-r2'\n"
    "- project_kind: 字符串标识（常见值：'static-web'、'generic-web'、'api-service'、'fullstack-web'）\n"
    "- compose_path: 相对路径字符串，默认 'compose.yaml'\n"
    "- entry_service?: 入口服务名（须存在于 services 中）\n"
    "- services: {<服务名>: {build?{context,dockerfile,target?,args?}, image?, ports:[int]（容器整数端口列表如 [80]，不可写字符串）, "
    "healthcheck{kind('http'|'tcp'|'exec'|'none'),path?,port?:int,status_min?:int,status_max?:int,command?:[str]}, "
    "depends_on?:[str], volumes?:[str]}}（build 与 image 至少填一项）\n"
    "- dev_environment?: {image?,dockerfile?,setup_commands?:[[str]],start_services?:[str],"
    "test_commands?:[{id,command:[str],working_dir?,service?,timeout_seconds?:int}],lint_commands?:[],build_commands?:[],"
    "http_probe_services?:[{service,host,port:int,allowed_methods?}],sandbox_exec_enabled?:bool,allowed_executables?:[str]}\n"
    "- preview: {mode('web_http'|'api_http'|'none'), entry_service?, container_port?:int, health_path?, docs_path?(仅 api_http), "
    "entries?:[], resources?:{}, default_resources?, env_binding_id?, parameters?:{}, seed_command?}（mode 非 none 时须填 entry_service 与整数 container_port）\n"
    "- acceptance: {mode('none'|'commands'|'http_checks'), commands?:[], http_checks?:[{id,service?,url?,path,method,headers?,expected_statuses?:[int],body_contains?,json_path?,json_equals?}], protected_paths?:[str]}\n"
    "- migrations?: {service,command:[str],version_command?:[str],database_service?}; mutable_path_globs?:[str]; protected_path_globs?:[str]; "
    "dependency_manifests?:[{ecosystem,manifest_path,lock_path?}]; sandbox_exec_enabled?:bool\n"
    "- 运行时环境变量、密钥与配置文件槽位须声明在 compose.yaml 中，不能写在 ProjectServiceSpec 内。\n"
    "最小静态/Web 服务示例：\n"
    '{"schema_revision":"project-descriptor-r2","project_kind":"static-web","compose_path":"compose.yaml","entry_service":"web",'
    '"services":{"web":{"build":{"context":".","dockerfile":"Dockerfile"},"ports":[80],"healthcheck":{"kind":"http","path":"/","port":80}}},'
    '"preview":{"mode":"web_http","entry_service":"web","container_port":80,"health_path":"/"},"acceptance":{"mode":"none"}}'
)
