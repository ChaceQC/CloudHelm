"""一步式部署准备与配置兼容性报告契约。"""

from typing import Literal

from pydantic import Field, StrictBool

from packages.contracts.p0.decision_common import Contract, Digest, Identifier
from packages.contracts.p0.engineering_contracts import UtcTimestamp
from packages.contracts.p0.resource_contracts import ResourceVector
from packages.contracts.p1.compose_contracts import EnvironmentConfigFileRef, ParameterKind, SecretSlotKind
from packages.contracts.p1.delivery_records import SecretVersionReference
from packages.contracts.p1.deployment_readiness import DeploymentReadiness
from packages.contracts.p1.registry import RegistryImageSource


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
    parameters: dict[str, str] = Field(default_factory=dict, max_length=64)
    secret_refs: dict[str, SecretVersionReference] = Field(default_factory=dict, max_length=64)
    config_files: dict[str, EnvironmentConfigFileRef] = Field(default_factory=dict, max_length=64)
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
    outcome: Literal["planned", "config_needed", "rejected"]
    code: Identifier
    config_revision_id: Identifier | None = None
    plan_id: Identifier | None = None
    plan_digest: Digest | None = None
    readiness: DeploymentReadiness | None = None
    resources: ResourceVector | None = None
    available_capacity: ResourceVector | None = None
    missing_resources: StrictBool = False
    missing_parameters: tuple[MissingParameterSlot, ...] = Field(default=(), max_length=64)
    missing_secret_slots: tuple[MissingSecretSlot, ...] = Field(default=(), max_length=64)
    missing_config_files: tuple[MissingConfigFileSlot, ...] = Field(default=(), max_length=64)


class PrepareDeploymentHttpResult(Contract):
    status_code: Literal[200, 201, 409, 422]
    body: PrepareDeploymentResult
