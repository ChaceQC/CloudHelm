"""一步式部署准备与配置兼容性报告契约。"""

from typing import Literal

from pydantic import Field, StrictBool

from packages.contracts.common.primitives import Contract, Digest, Identifier
from packages.contracts.common.references import UtcTimestamp
from packages.contracts.deployments.readiness import DeploymentReadiness
from packages.contracts.deployments.records import SecretVersionReference
from packages.contracts.execution.resources import ResourceVector
from packages.contracts.releases.compose import EnvironmentConfigFileRef, ParameterKind, SecretSlotKind
from packages.contracts.releases.registry import RegistryImageSource


class MissingParameterSlot(Contract):
    name: Identifier
    services: tuple[Identifier, ...] = Field(min_length=1, max_length=16)
    kind: ParameterKind
    allowed_values: tuple[str, ...] | None = None
    pattern: str | None = None
    min_length: int | None = None
    max_length: int | None = None
    min_value: int | None = None
    max_value: int | None = None
    allowed_schemes: tuple[Literal["http", "https"], ...] | None = None
    reason: Identifier


class MissingSecretSlot(Contract):
    name: Identifier
    services: tuple[Identifier, ...] = Field(min_length=1, max_length=16)
    kind: SecretSlotKind
    target: str
    available_secret_refs: tuple[SecretVersionReference, ...] = Field(default=(), max_length=64)
    reason: Identifier


class MissingConfigFileSlot(Contract):
    name: Identifier
    services: tuple[Identifier, ...] = Field(min_length=1, max_length=16)
    target: str
    mode: Literal["0400", "0440", "0444"] = "0444"
    available_file_version_ids: tuple[Identifier, ...] = Field(default=(), max_length=64)
    reason: Identifier


class PrepareDeploymentRequest(Contract):
    release_id: Identifier
    config_revision_id: Identifier | None = None
    delivery_id: Identifier | None = None
    parameters: dict[str, str] = Field(default_factory=dict, max_length=64)
    secret_refs: dict[str, SecretVersionReference] = Field(default_factory=dict, max_length=64)
    config_files: dict[str, EnvironmentConfigFileRef] = Field(default_factory=dict, max_length=64)
    clear_config_files: tuple[Identifier, ...] = Field(default=(), max_length=64)
    resources: ResourceVector | None = None
    start_before: UtcTimestamp | None = None
    registry_sources: tuple[RegistryImageSource, ...] = Field(default=(), max_length=16)
    allow_database_restart: StrictBool = False
    recovery_of: Identifier | None = Field(default=None, exclude_if=lambda value: value is None)


class PrepareDeploymentResult(Contract):
    command_id: Identifier
    project_id: Identifier
    binding_id: Identifier
    release_id: Identifier
    delivery_id: Identifier | None = None
    todo_id: Identifier | None = None
    outcome: Literal["planned", "config_needed", "rejected"]
    code: Identifier
    config_revision_id: Identifier | None = None
    plan_id: Identifier | None = None
    plan_digest: Digest | None = None
    readiness: DeploymentReadiness | None = None
    resources: ResourceVector | None = None
    available_capacity: ResourceVector | None = None
    recommended_resources: ResourceVector | None = None
    minimum_resources: ResourceVector | None = None
    missing_resources: StrictBool = False
    missing_parameters: tuple[MissingParameterSlot, ...] = Field(default=(), max_length=64)
    missing_secret_slots: tuple[MissingSecretSlot, ...] = Field(default=(), max_length=64)
    missing_config_files: tuple[MissingConfigFileSlot, ...] = Field(default=(), max_length=64)


class ServiceConfigPreviewItem(Contract):
    service: Identifier
    scope: Literal["runtime_parameter", "runtime_secret_env", "runtime_secret_file", "runtime_config_file"]
    name: str = Field(min_length=1, max_length=256)
    source_name: Identifier
    target: str | None = None
    purpose: str = Field(default="", max_length=256)
    required: StrictBool
    status: Literal["reused", "defaulted", "missing", "invalid", "confirmation_required", "unmounted"]
    value_source: Literal["live_binding", "adopted_config", "declared_default", "compose_interpolation", "none"]
    current_value: str | None = None
    next_value: str | None = None
    reason: Identifier | None = None
    available_refs: tuple[str, ...] = Field(default=(), max_length=64)


class EnvironmentConfigPreview(Contract):
    project_id: Identifier
    binding_id: Identifier
    environment_id: Identifier
    release_id: Identifier
    delivery_id: Identifier | None = None
    live_release_id: Identifier | None = None
    live_config_revision_id: Identifier | None = None
    adopted_config_revision_id: Identifier | None = None
    expected_config_revision: int = Field(strict=True, ge=0)
    compatible: StrictBool
    missing_resources: StrictBool = False
    items: tuple[ServiceConfigPreviewItem, ...] = Field(default=(), max_length=256)
    missing_parameters: tuple[MissingParameterSlot, ...] = Field(default=(), max_length=64)
    missing_secret_slots: tuple[MissingSecretSlot, ...] = Field(default=(), max_length=64)
    missing_config_files: tuple[MissingConfigFileSlot, ...] = Field(default=(), max_length=64)
    resources: ResourceVector | None = None
    available_capacity: ResourceVector | None = None
    recommended_resources: ResourceVector | None = None
    minimum_resources: ResourceVector | None = None
    todo_id: Identifier | None = None


class PrepareDeploymentHttpResult(Contract):
    status_code: Literal[200, 201, 409, 422]
    body: PrepareDeploymentResult
