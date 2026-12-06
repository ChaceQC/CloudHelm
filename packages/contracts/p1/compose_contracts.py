"""Bounded Compose release, compilation and deployment contracts."""

from __future__ import annotations

from typing import Literal

from pydantic import Field, model_validator

from packages.contracts.p0.decision_common import Contract, Digest, Identifier


PARSER_REVISION = "p1-compose-parser-r1"
PARSER_REVISION_R2 = "p1-compose-parser-r2"
COMPOSE_CONTRACT = "cloudhelm.p1.compose-r1"
COMPOSE_CONTRACT_R2 = "cloudhelm.p1.compose-r2"

ParameterKind = Literal["enum", "string", "integer", "boolean", "url"]
ComposeContractVersion = Literal["cloudhelm.p1.compose-r1", "cloudhelm.p1.compose-r2"]
ComposeParserRevision = Literal["p1-compose-parser-r1", "p1-compose-parser-r2"]


def _is_none(value: object) -> bool:
    return value is None


class ComposeParameterSlot(Contract):
    service: Identifier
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
    service: Identifier
    target: str = Field(pattern=r"^environment\.[A-Z][A-Z0-9_]{0,63}$")


class ComposeVolumeMount(Contract):
    type: Literal["volume"] = "volume"
    source: Identifier
    target: str = Field(pattern=r"^/[A-Za-z0-9][A-Za-z0-9._/-]*$")
    read_only: bool = False


class ComposeTmpfsMount(Contract):
    target: str = Field(pattern=r"^/[A-Za-z0-9][A-Za-z0-9._/-]*$")
    size_bytes: int = Field(strict=True, ge=65536, le=1024**3)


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
    condition: Literal["service_started", "service_healthy"] = "service_started"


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
    internal: Literal[True] = True


class ComposeVolume(Contract):
    driver: Literal["local"] = "local"


class ComposeService(Contract):
    image: str = Field(pattern=r"^.+@sha256:[0-9a-f]{64}$")
    environment: dict[str, str] = Field(default_factory=dict)
    networks: tuple[str, ...] = ()
    volumes: tuple[ComposeVolumeMount, ...] = ()
    ports: tuple[ComposePort, ...] = ()
    command: tuple[str, ...] | None = None
    restart: Literal["no", "always", "on-failure", "unless-stopped"] = "no"
    healthcheck: ComposeHealthcheck | None = None
    depends_on: dict[str, ComposeDependsOn] | None = Field(default=None, exclude_if=_is_none)
    read_only: bool | None = Field(default=None, exclude_if=_is_none)
    tmpfs: tuple[ComposeTmpfsMount, ...] | None = Field(default=None, exclude_if=_is_none)
    mem_limit_bytes: int | None = Field(default=None, strict=True, ge=4 * 1024**2, le=64 * 1024**3, exclude_if=_is_none)
    cpus_millicores: int | None = Field(default=None, strict=True, ge=50, le=32000, exclude_if=_is_none)
    pids_limit: int | None = Field(default=None, strict=True, ge=1, le=65536, exclude_if=_is_none)
    user: str | None = Field(default=None, pattern=r"^[1-9][0-9]{0,9}(?::[1-9][0-9]{0,9})?$", exclude_if=_is_none)
    working_dir: str | None = Field(default=None, pattern=r"^/[A-Za-z0-9._/-]*$", exclude_if=_is_none)
    entrypoint: tuple[str, ...] | None = Field(default=None, min_length=1, max_length=64, exclude_if=_is_none)
    dns_opt: tuple[str, ...] | None = Field(default=None, min_length=1, max_length=16, exclude_if=_is_none)
    stop_grace_period: str | None = Field(default=None, exclude_if=_is_none)
    stop_signal: Literal["SIGTERM", "SIGINT", "SIGQUIT", "SIGHUP", "SIGUSR1", "SIGUSR2"] | None = Field(
        default=None, exclude_if=_is_none,
    )
    configs: tuple[ComposeConfigMount, ...] | None = Field(default=None, exclude_if=_is_none)
    logging: ComposeLogging | None = Field(default=None, exclude_if=_is_none)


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

    @model_validator(mode="after")
    def validate_slots(self) -> "ComposeReleaseSpec":
        if set(self.parameter_contract) & set(self.secret_reference_contract):
            raise ValueError("compose_parameter_secret_name_collision")
        service_names = set(self.services)
        for slot in (*self.parameter_contract.values(), *self.secret_reference_contract.values()):
            if slot.service not in service_names:
                raise ValueError("compose_slot_service_not_found")
        known_configs = set(self.configs or {})
        for service_name, service in self.services.items():
            for dep in (service.depends_on or {}):
                if dep == service_name or dep not in service_names:
                    raise ValueError("compose_depends_on_invalid")
            for mount in (service.configs or ()):
                if mount.source not in known_configs:
                    raise ValueError("compose_config_not_found")
        return self


class ComposeEnvironmentConfig(Contract):
    config_revision_id: Identifier
    parameters: dict[str, str] = Field(default_factory=dict, max_length=64)
    secret_refs: dict[str, str] = Field(default_factory=dict, max_length=64)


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


class ComposeBuildSpec(Contract):
    service: Identifier
    context: str
    dockerfile: str = "Dockerfile"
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
    diagnostics: tuple[ComposeDiagnostic, ...] = ()


class ComposeCompileResult(Contract):
    release: ComposeReleaseSpec
    build_targets: tuple[ComposeBuildSpec, ...] = ()
    compiled_changes: tuple[str, ...] = ()
    diagnostics: tuple[ComposeDiagnostic, ...] = ()
