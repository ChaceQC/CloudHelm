"""Compose 发布、编译与部署契约。"""

from __future__ import annotations

import re
from pathlib import PurePosixPath
from typing import Literal

from pydantic import Field, field_validator, model_validator

from packages.contracts.p0.decision_common import Contract, Digest, Identifier


PARSER_REVISION = "p1-compose-parser-r3"
COMPOSE_CONTRACT = "cloudhelm.p1.compose-r3"

ParameterKind = Literal["enum", "string", "integer", "boolean", "url"]
SecretSlotKind = Literal["env", "file"]
NetworkEgressMode = Literal["restricted", "allowed"]
ComposeContractVersion = Literal["cloudhelm.p1.compose-r3"]
ComposeParserRevision = Literal["p1-compose-parser-r3"]

_ENV_TARGET_RE = re.compile(r"^environment\.[A-Z][A-Z0-9_]{0,63}$")
_CONTAINER_PATH_RE = re.compile(r"^/[A-Za-z0-9][A-Za-z0-9._/-]*$")
_USER_SPEC_RE = re.compile(r"^[A-Za-z0-9_.-]+(?::[A-Za-z0-9_.-]+)?$")
_ULIMIT_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
_EXTRA_HOST_RE = re.compile(r"^[A-Za-z0-9._-]+:(?:[A-Za-z0-9.:-]+)$")


def _is_none(value: object) -> bool:
    return value is None


def _check_safe_target_path(target: str) -> None:
    parsed = PurePosixPath(target)
    if (
        not _CONTAINER_PATH_RE.fullmatch(target)
        or target in {"/", "/var/run/docker.sock"}
        or ".." in parsed.parts
    ):
        raise ValueError("compose_mount_target_invalid")
    lowered = target.lower()
    if "docker.sock" in lowered or "/var/run/docker" in lowered or "/run/cloudhelm-secrets" in lowered:
        raise ValueError("compose_mount_target_forbidden")


def _check_unique_services(services: tuple[Identifier, ...]) -> tuple[Identifier, ...]:
    if len(set(services)) != len(services):
        raise ValueError("compose_slot_services_duplicate")
    return services


class ComposeParameterSlot(Contract):
    services: tuple[Identifier, ...] = Field(min_length=1, max_length=16)
    target: str = Field(pattern=r"^environment\.[A-Z][A-Z0-9_]{0,63}$")
    kind: ParameterKind = "enum"
    allowed_values: tuple[str, ...] | None = Field(default=None, min_length=1, max_length=64, exclude_if=_is_none)
    pattern: str | None = Field(default=None, min_length=1, max_length=256, exclude_if=_is_none)
    min_length: int | None = Field(default=None, strict=True, ge=0, le=4096, exclude_if=_is_none)
    max_length: int | None = Field(default=None, strict=True, ge=1, le=4096, exclude_if=_is_none)
    min_value: int | None = Field(default=None, strict=True, exclude_if=_is_none)
    max_value: int | None = Field(default=None, strict=True, exclude_if=_is_none)
    allowed_schemes: tuple[Literal["http", "https"], ...] | None = Field(
        default=None, min_length=1, max_length=2, exclude_if=_is_none,
    )
    default: str | None = Field(default=None, max_length=4096, exclude_if=_is_none)

    @field_validator("services")
    @classmethod
    def check_services(cls, value: tuple[Identifier, ...]) -> tuple[Identifier, ...]:
        return _check_unique_services(value)

    @model_validator(mode="after")
    def validate_slot_shape(self) -> "ComposeParameterSlot":
        if self.kind == "enum":
            if not self.allowed_values:
                raise ValueError("compose_enum_allowed_values_required")
            if len(set(self.allowed_values)) != len(self.allowed_values):
                raise ValueError("compose_parameter_values_must_be_unique")
            if any(value is not None for value in (
                self.pattern, self.min_length, self.max_length, self.min_value, self.max_value, self.allowed_schemes,
            )):
                raise ValueError("compose_enum_extra_constraints_unsupported")
        elif self.kind == "string":
            if self.allowed_values is not None or self.min_value is not None or self.max_value is not None or self.allowed_schemes is not None:
                raise ValueError("compose_string_extra_constraints_unsupported")
            if self.min_length is not None and self.max_length is not None and self.min_length > self.max_length:
                raise ValueError("compose_string_length_bounds_invalid")
        elif self.kind == "integer":
            if any(value is not None for value in (
                self.allowed_values, self.pattern, self.min_length, self.max_length, self.allowed_schemes,
            )):
                raise ValueError("compose_integer_extra_constraints_unsupported")
            if self.min_value is not None and self.max_value is not None and self.min_value > self.max_value:
                raise ValueError("compose_integer_bounds_invalid")
        elif self.kind == "boolean":
            if any(value is not None for value in (
                self.allowed_values, self.pattern, self.min_length, self.max_length,
                self.min_value, self.max_value, self.allowed_schemes,
            )):
                raise ValueError("compose_boolean_extra_constraints_unsupported")
        elif self.kind == "url":
            if any(value is not None for value in (
                self.allowed_values, self.pattern, self.min_length, self.max_length,
                self.min_value, self.max_value,
            )):
                raise ValueError("compose_url_extra_constraints_unsupported")
            if self.allowed_schemes is not None and len(set(self.allowed_schemes)) != len(self.allowed_schemes):
                raise ValueError("compose_url_schemes_must_be_unique")
        return self


class ComposeSecretSlot(Contract):
    services: tuple[Identifier, ...] = Field(min_length=1, max_length=16)
    kind: SecretSlotKind
    target: str = Field(min_length=2, max_length=256)
    mode: Literal["0400", "0440"] = "0400"

    @field_validator("services")
    @classmethod
    def check_services(cls, value: tuple[Identifier, ...]) -> tuple[Identifier, ...]:
        return _check_unique_services(value)

    @model_validator(mode="after")
    def validate_secret_slot(self) -> "ComposeSecretSlot":
        if self.kind == "env":
            if not _ENV_TARGET_RE.fullmatch(self.target):
                raise ValueError("compose_secret_env_target_invalid")
        else:
            _check_safe_target_path(self.target)
        return self


class ComposeEnvConfigFileSlot(Contract):
    services: tuple[Identifier, ...] = Field(min_length=1, max_length=16)
    target: str = Field(min_length=2, max_length=256)
    mode: Literal["0400", "0440", "0444"] = "0444"
    required: bool = True

    @field_validator("services")
    @classmethod
    def check_services(cls, value: tuple[Identifier, ...]) -> tuple[Identifier, ...]:
        return _check_unique_services(value)

    @model_validator(mode="after")
    def validate_target(self) -> "ComposeEnvConfigFileSlot":
        _check_safe_target_path(self.target)
        return self


class EnvironmentConfigFileRef(Contract):
    file_version_id: Identifier
    content_sha256: Digest


class ComposeSecretFileMount(Contract):
    slot: Identifier
    secret_ref: str = Field(pattern=r"^secret://[A-Za-z0-9._/-]+@v[0-9]+$")
    target: str = Field(min_length=2, max_length=256)
    mode: Literal["0400", "0440"] = "0400"

    @model_validator(mode="after")
    def validate_target(self) -> "ComposeSecretFileMount":
        _check_safe_target_path(self.target)
        return self


class ComposeEnvConfigFileMount(Contract):
    slot: Identifier
    file_version_id: Identifier
    content_sha256: Digest
    target: str = Field(min_length=2, max_length=256)
    mode: Literal["0400", "0440", "0444"] = "0444"

    @model_validator(mode="after")
    def validate_target(self) -> "ComposeEnvConfigFileMount":
        _check_safe_target_path(self.target)
        return self


class ComposeVolumeMount(Contract):
    type: Literal["volume"] = "volume"
    source: Identifier
    target: str = Field(pattern=r"^/[A-Za-z0-9][A-Za-z0-9._/-]*$")
    read_only: bool = False


class ComposeTmpfsMount(Contract):
    target: str = Field(pattern=r"^/[A-Za-z0-9][A-Za-z0-9._/-]*$")
    size_bytes: int = Field(strict=True, ge=65536, le=1024**3)
    mode: str | None = Field(default=None, pattern=r"^0?[0-7]{3,4}$", exclude_if=_is_none)


class ComposeConfigObject(Contract):
    content_digest: Digest
    size_bytes: int = Field(strict=True, ge=0, le=65536)
    content_utf8: str = Field(strict=True, max_length=65536)


class ComposeConfigMount(Contract):
    source: Identifier
    target: str = Field(pattern=r"^/[A-Za-z0-9][A-Za-z0-9._/-]*$")
    mode: Literal["0400", "0440", "0444"] = "0444"
    read_only: Literal[True] = True


class ComposeDependsOn(Contract):
    condition: Literal[
        "service_started", "service_healthy", "service_completed_successfully",
    ] = "service_started"


class ComposeLogging(Contract):
    driver: Literal["json-file"] = "json-file"
    max_size: str = Field(pattern=r"^[1-9][0-9]{0,5}[kKmM]$")
    max_file: int = Field(strict=True, ge=1, le=10)


class ComposePort(Contract):
    host_ip: Literal["127.0.0.1"]
    published: int = Field(strict=True, ge=1, le=65535)
    target: int = Field(strict=True, ge=1, le=65535)
    protocol: Literal["tcp"] = "tcp"


class ComposeHealthcheck(Contract):
    test: tuple[str, ...] = Field(min_length=1, max_length=32)
    interval: str | None = None
    timeout: str | None = None
    retries: int | None = Field(default=None, strict=True, ge=0, le=100)
    start_period: str | None = None
    disable: bool = False


class ComposeNetwork(Contract):
    driver: Literal["bridge"] = "bridge"
    egress: NetworkEgressMode = "restricted"
    internal: bool = True

    @model_validator(mode="before")
    @classmethod
    def sync_egress_and_internal(cls, data: object) -> object:
        if not isinstance(data, dict):
            return data
        updated = dict(data)
        has_egress = "egress" in updated and updated["egress"] is not None
        has_internal = "internal" in updated and updated["internal"] is not None
        if has_egress and not has_internal:
            updated["internal"] = updated["egress"] == "restricted"
        elif has_internal and not has_egress:
            updated["egress"] = "restricted" if updated["internal"] else "allowed"
        return updated

    @model_validator(mode="after")
    def validate_egress(self) -> "ComposeNetwork":
        if self.internal != (self.egress == "restricted"):
            raise ValueError("compose_network_egress_conflict")
        return self


class ComposeVolume(Contract):
    driver: Literal["local"] = "local"


class ComposeUlimit(Contract):
    soft: int = Field(strict=True, ge=0)
    hard: int = Field(strict=True, ge=0)

    @model_validator(mode="after")
    def validate_bounds(self) -> "ComposeUlimit":
        if self.soft > self.hard:
            raise ValueError("compose_ulimit_bounds_invalid")
        return self


class ComposeService(Contract):
    image: str = Field(pattern=r"^.+@sha256:[0-9a-f]{64}$")
    environment: dict[str, str] = Field(default_factory=dict)
    networks: tuple[str, ...] = ()
    volumes: tuple[ComposeVolumeMount, ...] = ()
    ports: tuple[ComposePort, ...] = ()
    expose: tuple[int, ...] | None = Field(default=None, min_length=1, max_length=32, exclude_if=_is_none)
    command: tuple[str, ...] | None = None
    restart: Literal["no", "always", "on-failure", "unless-stopped"] = "no"
    healthcheck: ComposeHealthcheck | None = None
    depends_on: dict[str, ComposeDependsOn] | None = Field(default=None, exclude_if=_is_none)
    read_only: bool | None = Field(default=None, exclude_if=_is_none)
    tmpfs: tuple[ComposeTmpfsMount, ...] | None = Field(default=None, exclude_if=_is_none)
    mem_limit_bytes: int | None = Field(default=None, strict=True, ge=4 * 1024**2, le=64 * 1024**3, exclude_if=_is_none)
    cpus_millicores: int | None = Field(default=None, strict=True, ge=50, le=32000, exclude_if=_is_none)
    pids_limit: int | None = Field(default=None, strict=True, ge=1, le=65536, exclude_if=_is_none)
    shm_size_bytes: int | None = Field(default=None, strict=True, ge=65536, le=16 * 1024**3, exclude_if=_is_none)
    user: str | None = Field(default=None, max_length=128, exclude_if=_is_none)
    working_dir: str | None = Field(default=None, pattern=r"^/[A-Za-z0-9._/-]*$", exclude_if=_is_none)
    entrypoint: tuple[str, ...] | None = Field(default=None, min_length=1, max_length=64, exclude_if=_is_none)
    dns_opt: tuple[str, ...] | None = Field(default=None, min_length=1, max_length=16, exclude_if=_is_none)
    extra_hosts: tuple[str, ...] | None = Field(default=None, min_length=1, max_length=32, exclude_if=_is_none)
    labels: dict[str, str] | None = Field(default=None, max_length=64, exclude_if=_is_none)
    init: bool | None = Field(default=None, exclude_if=_is_none)
    ulimits: dict[str, ComposeUlimit] | None = Field(default=None, max_length=16, exclude_if=_is_none)
    stop_grace_period: str | None = Field(default=None, exclude_if=_is_none)
    stop_signal: Literal["SIGTERM", "SIGINT", "SIGQUIT", "SIGHUP", "SIGUSR1", "SIGUSR2"] | None = Field(
        default=None, exclude_if=_is_none,
    )
    configs: tuple[ComposeConfigMount, ...] | None = Field(default=None, exclude_if=_is_none)
    logging: ComposeLogging | None = Field(default=None, exclude_if=_is_none)

    @field_validator("user")
    @classmethod
    def check_user(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if not _USER_SPEC_RE.fullmatch(value):
            raise ValueError("compose_user_invalid")
        parts = value.split(":")
        for part in parts:
            if part in {"0", "root"}:
                raise ValueError("compose_root_user_forbidden")
        return value

    @field_validator("expose")
    @classmethod
    def check_expose(cls, value: tuple[int, ...] | None) -> tuple[int, ...] | None:
        if value is None:
            return None
        for port in value:
            if not (1 <= port <= 65535):
                raise ValueError("compose_expose_port_invalid")
        if len(set(value)) != len(value):
            raise ValueError("compose_expose_port_duplicate")
        return value

    @field_validator("extra_hosts")
    @classmethod
    def check_extra_hosts(cls, value: tuple[str, ...] | None) -> tuple[str, ...] | None:
        if value is None:
            return None
        for entry in value:
            if not _EXTRA_HOST_RE.fullmatch(entry) or len(entry) > 256:
                raise ValueError("compose_extra_host_invalid")
        return value

    @field_validator("labels")
    @classmethod
    def check_labels(cls, value: dict[str, str] | None) -> dict[str, str] | None:
        if value is None:
            return None
        for key, item in value.items():
            if not key or len(key) > 128 or key.startswith("cloudhelm.") or len(item) > 1024:
                raise ValueError("compose_label_invalid")
        return value

    @field_validator("ulimits")
    @classmethod
    def check_ulimits(cls, value: dict[str, ComposeUlimit] | None) -> dict[str, ComposeUlimit] | None:
        if value is None:
            return None
        for name in value:
            if not _ULIMIT_NAME_RE.fullmatch(name):
                raise ValueError("compose_ulimit_name_invalid")
        return value


class RuntimeInput(Contract):
    """服务运行时要读取的参数和文件。清单中不含配置值。"""
    name: str
    services: tuple[Identifier, ...]
    kind: Literal["parameter", "secret_env", "secret_file", "config_file"]
    target: str
    required: bool
    parameter_type: ParameterKind | None = None
    mode: str | None = None


class ComposeReleaseSpec(Contract):
    schema_revision: Literal["p1-compose-release-r1"] = "p1-compose-release-r1"
    contract: ComposeContractVersion = COMPOSE_CONTRACT
    parser_revision: ComposeParserRevision = PARSER_REVISION
    release_id: Identifier
    release_digest: Digest
    project_name: Identifier
    source_digest: Digest
    services: dict[str, ComposeService] = Field(min_length=1, max_length=16)
    networks: dict[str, ComposeNetwork] = Field(max_length=32)
    volumes: dict[str, ComposeVolume] = Field(max_length=32)
    configs: dict[str, ComposeConfigObject] | None = Field(default=None, max_length=32, exclude_if=_is_none)
    parameter_contract: dict[str, ComposeParameterSlot] = Field(max_length=64)
    secret_reference_contract: dict[str, ComposeSecretSlot] = Field(max_length=64)
    config_file_contract: dict[str, ComposeEnvConfigFileSlot] = Field(default_factory=dict, max_length=64)

    def runtime_inputs(self) -> tuple[RuntimeInput, ...]:
        items = [
            RuntimeInput(name=name, services=slot.services, kind="parameter", target=slot.target,
                         parameter_type=slot.kind, required=slot.default is None)
            for name, slot in self.parameter_contract.items()
        ]
        for name, secret in self.secret_reference_contract.items():
            file = secret.kind == "file"
            items.append(RuntimeInput(name=name, services=secret.services, target=secret.target,
                kind="secret_file" if file else "secret_env", required=True, mode=secret.mode if file else None))
        for name, config in self.config_file_contract.items():
            items.append(RuntimeInput(name=name, services=config.services, kind="config_file",
                target=config.target, required=config.required, mode=config.mode))
        return tuple(items)

    @model_validator(mode="after")
    def validate_slots(self) -> "ComposeReleaseSpec":
        if set(self.parameter_contract) & set(self.secret_reference_contract):
            raise ValueError("compose_parameter_secret_name_collision")
        service_names = set(self.services)
        for slot in (
            *self.parameter_contract.values(),
            *self.secret_reference_contract.values(),
            *self.config_file_contract.values(),
        ):
            for service_name in slot.services:
                if service_name not in service_names:
                    raise ValueError("compose_slot_service_not_found")
        known_configs = set(self.configs or {})
        mount_targets: dict[str, set[str]] = {name: set() for name in service_names}
        for service_name, service in self.services.items():
            for dep in (service.depends_on or {}):
                if dep == service_name or dep not in service_names:
                    raise ValueError("compose_depends_on_invalid")
            for mount in service.volumes:
                if mount.target in mount_targets[service_name]:
                    raise ValueError("compose_mount_target_conflict")
                mount_targets[service_name].add(mount.target)
            for mount in (service.configs or ()):
                if mount.source not in known_configs:
                    raise ValueError("compose_config_not_found")
                if mount.target in mount_targets[service_name]:
                    raise ValueError("compose_mount_target_conflict")
                mount_targets[service_name].add(mount.target)
        for slot in self.secret_reference_contract.values():
            if slot.kind == "file":
                for service_name in slot.services:
                    if slot.target in mount_targets[service_name]:
                        raise ValueError("compose_mount_target_conflict")
                    mount_targets[service_name].add(slot.target)
        for slot in self.config_file_contract.values():
            for service_name in slot.services:
                if slot.target in mount_targets[service_name]:
                    raise ValueError("compose_mount_target_conflict")
                mount_targets[service_name].add(slot.target)
        return self


class ComposeEnvironmentConfig(Contract):
    config_revision_id: Identifier
    parameters: dict[str, str] = Field(default_factory=dict, max_length=64)
    secret_refs: dict[str, str] = Field(default_factory=dict, max_length=64)
    config_files: dict[str, EnvironmentConfigFileRef] = Field(default_factory=dict, max_length=64)


class ComposeDeploymentPlan(Contract):
    schema_revision: Literal["p1-compose-deployment-r1"] = "p1-compose-deployment-r1"
    contract: ComposeContractVersion = COMPOSE_CONTRACT
    parser_revision: ComposeParserRevision = PARSER_REVISION
    plan_id: Identifier
    plan_digest: Digest
    release_id: Identifier
    release_digest: Digest
    config_revision_id: Identifier
    config_digest: Digest
    services: dict[str, ComposeService] = Field(min_length=1, max_length=16)
    networks: dict[str, ComposeNetwork] = Field(max_length=32)
    volumes: dict[str, ComposeVolume] = Field(max_length=32)
    configs: dict[str, ComposeConfigObject] | None = Field(default=None, max_length=32, exclude_if=_is_none)
    secret_file_mounts: dict[str, tuple[ComposeSecretFileMount, ...]] = Field(default_factory=dict, max_length=16)
    config_file_mounts: dict[str, tuple[ComposeEnvConfigFileMount, ...]] = Field(default_factory=dict, max_length=16)


class ComposeBuildSpec(Contract):
    service: Identifier
    context: str
    dockerfile: str = "Dockerfile"
    target: str | None = Field(default=None, min_length=1, max_length=128, exclude_if=_is_none)
    args: dict[str, str] = Field(default_factory=dict)


class ComposeDiagnostic(Contract):
    path: str
    code: str
    severity: Literal["error", "warning"] = "error"
    message: str
    suggestion: str | None = None


class ComposeValidationReport(Contract):
    valid: bool
    contract: ComposeContractVersion
    parser_revision: ComposeParserRevision
    source_digest: Digest
    build_targets: tuple[ComposeBuildSpec, ...] = ()
    runtime_inputs: tuple[RuntimeInput, ...] = ()
    diagnostics: tuple[ComposeDiagnostic, ...] = ()


class ComposeCompileResult(Contract):
    release: ComposeReleaseSpec
    build_targets: tuple[ComposeBuildSpec, ...] = ()
    compiled_changes: tuple[str, ...] = ()
    diagnostics: tuple[ComposeDiagnostic, ...] = ()
