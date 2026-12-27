"""Compose 发布、编译与部署契约。"""

from __future__ import annotations

import re
from pathlib import PurePosixPath
from typing import Literal

from pydantic import Field, field_validator, model_validator

from packages.contracts.common.primitives import Contract, Digest, Identifier

PARSER_REVISION = "compose-parser-r3"
COMPOSE_CONTRACT = "cloudhelm.compose-r3"

ParameterKind = Literal["enum", "string", "integer", "boolean", "url"]
SecretSlotKind = Literal["env", "file"]
NetworkEgressMode = Literal["restricted", "allowed"]
WorkloadKind = Literal["http", "worker", "queue", "database", "init"]
WorkerHandoverMode = Literal["stop_before_start"]
ComposeContractVersion = Literal["cloudhelm.compose-r3"]
ComposeParserRevision = Literal["compose-parser-r3"]
ConfigRequirementScope = Literal[
    "build_arg",
    "runtime_parameter",
    "runtime_secret_env",
    "runtime_secret_file",
    "runtime_config_file",
]
ConfigUsageStage = Literal["build", "validation_or_runtime", "runtime"]
ConfigDefaultSource = Literal["declared", "compose_interpolation", "none"]
ConfigHintSource = Literal["env_file", "env_template"]

_ENV_TARGET_RE = re.compile(r"^environment\.[A-Z][A-Z0-9_]{0,63}$")
_CONTAINER_PATH_RE = re.compile(r"^/[A-Za-z0-9][A-Za-z0-9._/-]*$")
_USER_SPEC_RE = re.compile(r"^[A-Za-z0-9_.-]+(?::[A-Za-z0-9_.-]+)?$")
_ULIMIT_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
_EXTRA_HOST_RE = re.compile(r"^[A-Za-z0-9._-]+:(?:[A-Za-z0-9.:-]+)$")
_VAR_TOKEN_RE = re.compile(r"\$\{([A-Z][A-Z0-9_]{0,63})(?::-([^}$]*))?\}")
_EXACT_VAR_TOKEN_RE = re.compile(r"^\$\{([A-Z][A-Z0-9_]{0,63})(?::-([^}$]*))?\}$")


def _is_none(value: object) -> bool:
    return value is None


def _is_empty(value: object) -> bool:
    return not value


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
    default_source: ConfigDefaultSource = "none"
    purpose: str | None = Field(default=None, max_length=256, exclude_if=_is_none)
    declaration_location: str | None = Field(default=None, max_length=256, exclude_if=_is_none)

    @field_validator("services")
    @classmethod
    def check_services(cls, value: tuple[Identifier, ...]) -> tuple[Identifier, ...]:
        return _check_unique_services(value)

    @model_validator(mode="before")
    @classmethod
    def fill_default_source(cls, data: object) -> object:
        if not isinstance(data, dict):
            return data
        updated = dict(data)
        if updated.get("default") is not None and updated.get("default_source") in (None, "none"):
            updated["default_source"] = "declared"
        return updated

    @model_validator(mode="after")
    def validate_slot_shape(self) -> "ComposeParameterSlot":
        if self.default is None and self.default_source != "none":
            raise ValueError("compose_parameter_default_source_invalid")
        if self.default is not None and self.default_source == "none":
            raise ValueError("compose_parameter_default_source_invalid")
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
    source_name: str | None = Field(default=None, min_length=1, max_length=128, exclude_if=_is_none)
    purpose: str | None = Field(default=None, max_length=256, exclude_if=_is_none)
    declaration_location: str | None = Field(default=None, max_length=256, exclude_if=_is_none)
    service_locations: dict[Identifier, str] | None = Field(default=None, exclude_if=_is_none)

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
    source_name: str | None = Field(default=None, min_length=1, max_length=128, exclude_if=_is_none)
    purpose: str | None = Field(default=None, max_length=256, exclude_if=_is_none)
    declaration_location: str | None = Field(default=None, max_length=256, exclude_if=_is_none)
    service_locations: dict[Identifier, str] | None = Field(default=None, exclude_if=_is_none)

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


class ComposeBuildSpec(Contract):
    service: Identifier
    context: str
    dockerfile: str = "Dockerfile"
    target: str | None = Field(default=None, min_length=1, max_length=128, exclude_if=_is_none)
    args: dict[str, str] = Field(default_factory=dict)


class ComposeWorkloadSpec(Contract):
    """单个服务的工作负载角色、非 HTTP 探针与排空交接策略。"""

    kind: WorkloadKind = "http"
    readiness_command: tuple[str, ...] | None = Field(
        default=None, min_length=1, max_length=32, exclude_if=_is_none,
    )
    heartbeat_file: str | None = Field(
        default=None, min_length=2, max_length=256, exclude_if=_is_none,
    )
    heartbeat_max_age_seconds: int = Field(default=30, strict=True, ge=5, le=600)
    drain_command: tuple[str, ...] | None = Field(
        default=None, min_length=1, max_length=32, exclude_if=_is_none,
    )
    drain_timeout_seconds: int = Field(default=30, strict=True, ge=5, le=300)
    handover_mode: WorkerHandoverMode = "stop_before_start"
    fail_on_drain_timeout: bool = Field(default=False, strict=True)

    @field_validator("readiness_command", "drain_command")
    @classmethod
    def check_command_args(cls, value: tuple[str, ...] | None) -> tuple[str, ...] | None:
        if value is None:
            return None
        for item in value:
            if not isinstance(item, str) or not item or "\x00" in item:
                raise ValueError("compose_workload_command_invalid")
            lowered = item.lower()
            if "docker.sock" in lowered or "/var/run/docker" in lowered:
                raise ValueError("compose_workload_command_forbidden")
        return value

    @field_validator("heartbeat_file")
    @classmethod
    def check_heartbeat_file(cls, value: str | None) -> str | None:
        if value is None:
            return None
        _check_safe_target_path(value)
        return value


class ComposeRuntimeInput(Contract):
    """服务运行时要读取的参数和文件。清单中不含配置值。"""
    name: str
    services: tuple[Identifier, ...]
    kind: Literal["parameter", "secret_env", "secret_file", "config_file"]
    target: str
    required: bool
    parameter_type: ParameterKind | None = None
    mode: str | None = None


class ServiceConfigRequirement(Contract):
    """按单个服务展开的配置需求项，不含敏感值。"""
    service: Identifier
    scope: ConfigRequirementScope
    usage_stage: ConfigUsageStage
    name: str = Field(min_length=1, max_length=256)
    source_name: str = Field(min_length=1, max_length=128)
    target: str | None = Field(default=None, exclude_if=_is_none)
    purpose: str = ""
    parameter_type: ParameterKind | None = Field(default=None, exclude_if=_is_none)
    constraints: dict[str, object] = Field(default_factory=dict)
    required: bool
    default_value: str | None = Field(default=None, exclude_if=_is_none)
    default_source: ConfigDefaultSource = "none"
    mode: str | None = Field(default=None, exclude_if=_is_none)
    declaration_location: str = ""


class ConfigHint(Contract):
    """从 Compose env_file 或示例环境文件提取的配置提示，不含真实配置值。"""
    source: ConfigHintSource
    path: str = Field(min_length=1, max_length=256)
    services: tuple[Identifier, ...] = ()
    keys: tuple[str, ...] = ()
    line_numbers: dict[str, int] = Field(default_factory=dict)
    message: str = ""


class ConfigManifestChange(Contract):
    """同一服务同一配置目标在前后两版清单间的变化记录。"""
    service: Identifier
    scope: ConfigRequirementScope
    name: str
    source_name: str
    changed_fields: tuple[str, ...] = Field(min_length=1)
    previous: ServiceConfigRequirement
    current: ServiceConfigRequirement


class ConfigManifestDiff(Contract):
    """两份逐服务配置清单的差异汇总。"""
    added: tuple[ServiceConfigRequirement, ...] = ()
    removed: tuple[ServiceConfigRequirement, ...] = ()
    changed: tuple[ConfigManifestChange, ...] = ()
    affected_services: tuple[Identifier, ...] = ()


_SCOPE_SORT_ORDER = {
    "build_arg": 0,
    "runtime_parameter": 1,
    "runtime_secret_env": 2,
    "runtime_secret_file": 3,
    "runtime_config_file": 4,
}


def _parameter_constraints(slot: ComposeParameterSlot) -> dict[str, object]:
    constraints: dict[str, object] = {}
    if slot.allowed_values is not None:
        constraints["allowed_values"] = list(slot.allowed_values)
    if slot.pattern is not None:
        constraints["pattern"] = slot.pattern
    if slot.min_length is not None:
        constraints["min_length"] = slot.min_length
    if slot.max_length is not None:
        constraints["max_length"] = slot.max_length
    if slot.min_value is not None:
        constraints["min_value"] = slot.min_value
    if slot.max_value is not None:
        constraints["max_value"] = slot.max_value
    if slot.allowed_schemes is not None:
        constraints["schemes"] = list(slot.allowed_schemes)
    return constraints


def build_arg_requirements_from_targets(
    build_targets: tuple[ComposeBuildSpec, ...],
) -> tuple[ServiceConfigRequirement, ...]:
    """将构建目标的 build.args 展开为逐服务构建参数清单。"""
    items: list[ServiceConfigRequirement] = []
    for target in sorted(build_targets, key=lambda spec: spec.service):
        for arg_name in sorted(target.args):
            raw_val = target.args[arg_name]
            exact = _EXACT_VAR_TOKEN_RE.fullmatch(raw_val)
            if exact is not None:
                source_name = exact.group(1)
                inline_default = exact.group(2)
                if inline_default is None:
                    required, default_value, default_source = True, None, "none"
                else:
                    required, default_value, default_source = False, inline_default, "compose_interpolation"
            else:
                source_name = arg_name
                required, default_value, default_source = False, raw_val, "declared"
            items.append(
                ServiceConfigRequirement(
                    service=target.service,
                    scope="build_arg",
                    usage_stage="build",
                    name=arg_name,
                    source_name=source_name,
                    target=None,
                    purpose="",
                    parameter_type="string",
                    constraints={},
                    required=required,
                    default_value=default_value,
                    default_source=default_source,
                    mode=None,
                    declaration_location=f"services.{target.service}.build.args.{arg_name}",
                )
            )
    return tuple(items)


class ComposeReleaseSpec(Contract):
    schema_revision: Literal["compose-release-r1"] = "compose-release-r1"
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
    workloads: dict[str, ComposeWorkloadSpec] = Field(default_factory=dict, max_length=16, exclude_if=_is_empty)
    build_targets: tuple[ComposeBuildSpec, ...] = Field(default=(), exclude_if=_is_empty)

    def runtime_inputs(self) -> tuple[ComposeRuntimeInput, ...]:
        items = [
            ComposeRuntimeInput(name=name, services=slot.services, kind="parameter", target=slot.target,
                                parameter_type=slot.kind, required=slot.default is None)
            for name, slot in self.parameter_contract.items()
        ]
        for name, secret in self.secret_reference_contract.items():
            file = secret.kind == "file"
            items.append(ComposeRuntimeInput(name=name, services=secret.services, target=secret.target,
                kind="secret_file" if file else "secret_env", required=True, mode=secret.mode if file else None))
        for name, config in self.config_file_contract.items():
            items.append(ComposeRuntimeInput(name=name, services=config.services, kind="config_file",
                target=config.target, required=config.required, mode=config.mode))
        return tuple(items)

    def build_arg_requirements(self) -> tuple[ServiceConfigRequirement, ...]:
        """返回各服务构建阶段的编译参数需求。"""
        return build_arg_requirements_from_targets(self.build_targets)

    def _service_param_bindings(self, service_name: str, slot_name: str, slot: ComposeParameterSlot) -> list[tuple[str, str]]:
        service = self.services.get(service_name)
        if service is None:
            fallback = slot.target.removeprefix("environment.")
            return [(fallback, slot.declaration_location or f"services.{service_name}.environment.{fallback}")]
        exact_hits: list[tuple[str, str]] = []
        template_hits: list[tuple[str, str]] = []
        for env_key, raw_value in service.environment.items():
            exact = _EXACT_VAR_TOKEN_RE.fullmatch(raw_value)
            if exact is not None and exact.group(1) == slot_name:
                exact_hits.append((env_key, f"services.{service_name}.environment.{env_key}"))
            elif any(match.group(1) == slot_name for match in _VAR_TOKEN_RE.finditer(raw_value)):
                template_hits.append((slot_name, f"services.{service_name}.environment.{env_key}"))
        if exact_hits:
            return exact_hits
        if template_hits:
            return [template_hits[0]]
        fallback = slot.target.removeprefix("environment.")
        return [(fallback, slot.declaration_location or f"services.{service_name}.environment.{fallback}")]

    def _service_secret_env_bindings(self, service_name: str, slot_name: str, slot: ComposeSecretSlot) -> list[tuple[str, str]]:
        service = self.services.get(service_name)
        if service is not None:
            marker = f"${{{slot_name}}}"
            hits = [
                (env_key, f"services.{service_name}.environment.{env_key}")
                for env_key, raw_value in service.environment.items()
                if raw_value == marker
            ]
            if hits:
                return hits
        fallback = slot.target.removeprefix("environment.")
        return [(fallback, slot.declaration_location or f"services.{service_name}.environment.{fallback}")]

    def config_manifest(self) -> tuple[ServiceConfigRequirement, ...]:
        """按单个服务展开完整配置清单（含构建参数、运行参数、运行密钥和托管文件）。"""
        items: list[ServiceConfigRequirement] = list(self.build_arg_requirements())
        for slot_name, slot in sorted(self.parameter_contract.items()):
            constraints = _parameter_constraints(slot)
            default_source: ConfigDefaultSource = (
                "none" if slot.default is None
                else ("declared" if slot.default_source == "none" else slot.default_source)
            )
            for svc in slot.services:
                for req_name, location in self._service_param_bindings(svc, slot_name, slot):
                    items.append(
                        ServiceConfigRequirement(
                            service=svc,
                            scope="runtime_parameter",
                            usage_stage="validation_or_runtime",
                            name=req_name,
                            source_name=slot_name,
                            target=None,
                            purpose=slot.purpose or "",
                            parameter_type=slot.kind,
                            constraints=constraints,
                            required=slot.default is None,
                            default_value=slot.default,
                            default_source=default_source,
                            mode=None,
                            declaration_location=location,
                        )
                    )
        for slot_name, slot in sorted(self.secret_reference_contract.items()):
            source_name = slot.source_name or slot_name
            if slot.kind == "env":
                for svc in slot.services:
                    for req_name, location in self._service_secret_env_bindings(svc, slot_name, slot):
                        items.append(
                            ServiceConfigRequirement(
                                service=svc,
                                scope="runtime_secret_env",
                                usage_stage="runtime",
                                name=req_name,
                                source_name=source_name,
                                target=None,
                                purpose=slot.purpose or "",
                                parameter_type=None,
                                constraints={},
                                required=True,
                                default_value=None,
                                default_source="none",
                                mode=None,
                                declaration_location=location,
                            )
                        )
            else:
                for svc in slot.services:
                    location = (
                        slot.service_locations.get(svc)
                        if slot.service_locations and svc in slot.service_locations
                        else (slot.declaration_location or f"x-cloudhelm.secret_refs.{slot_name}")
                    )
                    items.append(
                        ServiceConfigRequirement(
                            service=svc,
                            scope="runtime_secret_file",
                            usage_stage="runtime",
                            name=slot.target,
                            source_name=source_name,
                            target=slot.target,
                            purpose=slot.purpose or "",
                            parameter_type=None,
                            constraints={},
                            required=True,
                            default_value=None,
                            default_source="none",
                            mode=slot.mode,
                            declaration_location=location,
                        )
                    )
        for slot_name, slot in sorted(self.config_file_contract.items()):
            source_name = slot.source_name or slot_name
            for svc in slot.services:
                location = (
                    slot.service_locations.get(svc)
                    if slot.service_locations and svc in slot.service_locations
                    else (slot.declaration_location or f"x-cloudhelm.config_files.{slot_name}")
                )
                items.append(
                    ServiceConfigRequirement(
                        service=svc,
                        scope="runtime_config_file",
                        usage_stage="runtime",
                        name=slot.target,
                        source_name=source_name,
                        target=slot.target,
                        purpose=slot.purpose or "",
                        parameter_type=None,
                        constraints={},
                        required=slot.required,
                        default_value=None,
                        default_source="none",
                        mode=slot.mode,
                        declaration_location=location,
                    )
                )
        items.sort(key=lambda item: (item.service, _SCOPE_SORT_ORDER[item.scope], item.name, item.source_name))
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
        for service_name in self.workloads:
            if service_name not in service_names:
                raise ValueError("compose_workload_service_not_found")
        return self


class ComposeEnvironmentConfig(Contract):
    config_revision_id: Identifier
    parameters: dict[str, str] = Field(default_factory=dict, max_length=64)
    secret_refs: dict[str, str] = Field(default_factory=dict, max_length=64)
    config_files: dict[str, EnvironmentConfigFileRef] = Field(default_factory=dict, max_length=64)


class ComposeDeploymentPlan(Contract):
    schema_revision: Literal["compose-deployment-r1"] = "compose-deployment-r1"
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
    workloads: dict[str, ComposeWorkloadSpec] = Field(default_factory=dict, max_length=16, exclude_if=_is_empty)

    @model_validator(mode="after")
    def validate_workloads(self) -> "ComposeDeploymentPlan":
        service_names = set(self.services)
        for service_name in self.workloads:
            if service_name not in service_names:
                raise ValueError("compose_workload_service_not_found")
        return self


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
    runtime_inputs: tuple[ComposeRuntimeInput, ...] = ()
    config_manifest: tuple[ServiceConfigRequirement, ...] = ()
    build_args: tuple[ServiceConfigRequirement, ...] = ()
    config_hints: tuple[ConfigHint, ...] = ()
    spec: ComposeReleaseSpec | None = Field(default=None, exclude_if=_is_none)
    diagnostics: tuple[ComposeDiagnostic, ...] = ()


class ComposeCompileResult(Contract):
    release: ComposeReleaseSpec
    build_targets: tuple[ComposeBuildSpec, ...] = ()
    config_manifest: tuple[ServiceConfigRequirement, ...] = ()
    build_args: tuple[ServiceConfigRequirement, ...] = ()
    config_hints: tuple[ConfigHint, ...] = ()
    compiled_changes: tuple[str, ...] = ()
    diagnostics: tuple[ComposeDiagnostic, ...] = ()

    @property
    def spec(self) -> ComposeReleaseSpec:
        return self.release
