"""Bounded delivery commands contain references and parameters, never success claims."""

from typing import Literal

from pydantic import Field, StrictBool

from packages.contracts.common.primitives import Contract, Digest, Identifier, Revision
from packages.contracts.common.references import EngineeringRef, UtcTimestamp
from packages.contracts.execution.resources import ResourceVector
from packages.contracts.projects.settings import CollaborationMode
from packages.contracts.releases.compose import ComposeEnvironmentConfig
from packages.contracts.releases.registry import RegistryImageSource


class CreateReleaseRequest(Contract):
    validation_operation_id: Identifier
    delivery_id: Identifier | None = None


class CreateEnvironmentRequest(Contract):
    environment_id: Identifier
    target_id: Identifier
    installation_id: Identifier


class CreateEnvironmentConfigRequest(Contract):
    release_id: Identifier
    expected_config_revision: Revision
    configuration: ComposeEnvironmentConfig
    resources: ResourceVector
    delivery_id: Identifier | None = None
    clear_config_files: tuple[Identifier, ...] = Field(default=(), max_length=64)


class CreateDeploymentPlanRequest(Contract):
    release_id: Identifier
    delivery_id: Identifier | None = None
    registry_sources: tuple[RegistryImageSource, ...] = Field(default=(), max_length=16)
    allow_database_restart: StrictBool = False
    recovery_of: Identifier | None = Field(default=None, exclude_if=lambda value: value is None)
    rollback_skip_migrations: StrictBool = False
    rollback_source_deployment_id: Identifier | None = None
    rollback_risk_summary: str | None = Field(default=None, max_length=1024)
    config_revision_id: Identifier
    expected_environment_revision: Revision
    expected_state_digest: Digest
    start_before: UtcTimestamp


class ApproveDeploymentPlanRequest(Contract):
    plan_digest: Digest
    delivery_id: Identifier | None = None
    expires_at: UtcTimestamp | None = None


class CheckDeploymentPlanRequest(Contract):
    plan_digest: Digest


class CloseDeploymentRequest(Contract):
    plan_digest: Digest
    receipt_digest: Digest


class DeliveryCommandResult(Contract):
    command_id: Identifier
    project_id: Identifier
    outcome: Literal["created", "approved", "closed", "rejected"]
    code: Identifier
    object_id: Identifier | None = None
    digest: Digest | None = None
    operation_id: Identifier | None = None


class DeliveryHttpResult(Contract):
    status_code: Literal[200, 201, 409, 422]
    body: DeliveryCommandResult


class DeliveryCommandBody(Contract):
    target_id: Identifier | None
    request: dict


class CreateDeploymentReworkRequest(Contract):
    reason: str | None = Field(default=None, max_length=2000)
    collaboration_mode: CollaborationMode = "single"


DeploymentFailureCategory = Literal["environment_config", "node_or_capacity", "repository_code"]


class DeploymentReworkResult(Contract):
    command_id: Identifier
    plan_id: Identifier
    binding_id: Identifier
    release_id: Identifier
    category: DeploymentFailureCategory = "repository_code"
    task_id: Identifier | None = None
    todo_id: Identifier | None = None
    approval_operation_id: Identifier | None = None
    failed_step: Identifier | None = None
    recommended_action: str = Field(default="", max_length=256)
    already_exists: bool = False
    trigger: Literal["manual", "auto"]
    reason_codes: tuple[Identifier, ...] = ()
    summary: str = Field(min_length=1, max_length=1024)
