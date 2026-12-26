"""应用版本回滚计划申请与返回契约，与部署准备共用配置缺项结构。"""

from __future__ import annotations

from typing import Literal

from pydantic import Field, JsonValue, StrictBool, model_validator

from packages.contracts.common.primitives import Contract, Digest, Identifier
from packages.contracts.common.references import UtcTimestamp
from packages.contracts.deployments.prepare import (
    MissingConfigFileSlot,
    MissingParameterSlot,
    MissingSecretSlot,
)
from packages.contracts.deployments.readiness import DeploymentReadiness
from packages.contracts.deployments.records import DatabaseRevisionId
from packages.contracts.execution.resources import ResourceVector
from packages.contracts.releases.compose import EnvironmentConfigFileRef


class CreateRollbackPlanRequest(Contract):
    target_deployment_id: Identifier | None = None
    target_release_id: Identifier | None = None
    config_revision_id: Identifier | None = None
    parameters: dict[str, JsonValue] | None = Field(default=None, max_length=64)
    secret_refs: dict[str, Identifier] | None = Field(default=None, max_length=64)
    config_files: dict[str, Identifier | EnvironmentConfigFileRef] | None = Field(default=None, max_length=64)
    clear_config_files: tuple[Identifier, ...] = Field(default=(), max_length=64)
    resources: ResourceVector | None = None
    acknowledge_migration_risk: StrictBool = False
    reason: str | None = Field(default=None, max_length=512)
    start_before: UtcTimestamp | None = None
    incident_id: Identifier | None = None

    @model_validator(mode="after")
    def check_target(self) -> "CreateRollbackPlanRequest":
        if self.target_deployment_id is None and self.target_release_id is None:
            raise ValueError("rollback_target_required")
        return self


class RollbackPlanResult(Contract):
    command_id: Identifier
    project_id: Identifier
    binding_id: Identifier
    outcome: Literal["planned", "migration_risk_confirmation_required", "config_needed", "rejected"]
    code: Identifier
    target_release_id: Identifier | None = None
    source_deployment_id: Identifier | None = None
    config_revision_id: Identifier | None = None
    suggested_config_revision_id: Identifier | None = None
    suggested_parameters: dict[str, str] = Field(default_factory=dict, max_length=64)
    plan_id: Identifier | None = None
    plan_digest: Digest | None = None
    readiness: DeploymentReadiness | None = None
    resources: ResourceVector | None = None
    available_capacity: ResourceVector | None = None
    missing_resources: StrictBool = False
    missing_parameters: tuple[MissingParameterSlot, ...] = Field(default=(), max_length=64)
    missing_secret_slots: tuple[MissingSecretSlot, ...] = Field(default=(), max_length=64)
    missing_config_files: tuple[MissingConfigFileSlot, ...] = Field(default=(), max_length=64)
    current_database_revision: DatabaseRevisionId | None = None
    target_database_revision: DatabaseRevisionId | None = None
    risk_summary: str | None = None
    todo_id: Identifier | None = None
