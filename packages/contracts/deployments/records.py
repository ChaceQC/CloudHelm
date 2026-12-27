"""Immutable archive delivery inputs; target facts are never public write bodies."""

from typing import Annotated, Literal

from pydantic import Field, StrictBool, model_validator

from packages.contracts.common.primitives import Contract, Digest, Identifier, Revision, delivery_digest
from packages.contracts.common.references import EngineeringRef, InputSet, UtcTimestamp
from packages.contracts.deployments.closeout import DeploymentCloseout, RemoteCloseoutReceipt
from packages.contracts.deployments.permits import PlanStep
from packages.contracts.deployments.preauthorization import PreauthorizationSummary
from packages.contracts.deployments.readiness import DeploymentReadiness
from packages.contracts.execution.resources import ResourceVector
from packages.contracts.releases.artifacts import ArtifactDeliveryRoute
from packages.contracts.releases.build_records import BuildArtifactRecord
from packages.contracts.releases.build_requests import BuildDefinition, BuildPlatform
from packages.contracts.releases.compose import (
    ComposeDeploymentPlan,
    ComposeEnvironmentConfig,
    ComposeReleaseSpec,
    ServiceConfigRequirement,
)
from packages.contracts.releases.registry import RegistryImageSource
from packages.contracts.releases.validations import ReleaseSourceKind

COMPOSE_ARCHIVE_VARIANT = "compose-archive-linux-amd64-r1"
COMPOSE_ARCHIVE_VARIANTS: dict[BuildPlatform, str] = {
    "linux/amd64": "compose-archive-linux-amd64-r1",
    "linux/arm64": "compose-archive-linux-arm64-r1",
}
ComposeArchiveVariant = Literal["compose-archive-linux-amd64-r1", "compose-archive-linux-arm64-r1"]
SecretVersionReference = Annotated[str, Field(pattern=r"^secret://[A-Za-z0-9._/-]+@v[0-9]+$")]
DatabaseRevisionId = Annotated[str, Field(pattern=r"^[A-Za-z0-9._:@/-]{1,128}$")]


class ReleaseManifest(Contract):
    schema_revision: Literal["release-manifest-r2"] = "release-manifest-r2"
    release_id: Identifier
    project_id: Identifier
    source_kind: ReleaseSourceKind = "task_merge"
    repository_id: Identifier
    source_revision_id: Identifier
    task_id: Identifier | None = None
    delivery_id: Identifier | None = None
    build_run_id: Identifier
    build_operation_id: Identifier
    validation_operation_id: Identifier
    build_input_digest: Digest
    source_commit: str = Field(pattern=r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
    input_set: InputSet | None = None
    definition: BuildDefinition
    build_args: dict[str, str] = Field(default_factory=dict, max_length=32)
    variant: ComposeArchiveVariant = COMPOSE_ARCHIVE_VARIANT
    variant_digest: Digest
    artifacts: tuple[BuildArtifactRecord, ...] = Field(min_length=1, max_length=16)
    runtime: ComposeReleaseSpec
    config_manifest: tuple[ServiceConfigRequirement, ...] = Field(default=(), max_length=256)
    config_manifest_digest: Digest | None = None
    build_observation_id: Identifier
    build_method_ref: EngineeringRef
    verification_refs: tuple[EngineeringRef, ...] = Field(min_length=1, max_length=32)
    verification_configuration: ComposeEnvironmentConfig

    @model_validator(mode="after")
    def complete_artifacts(self):
        if self.source_kind == "source_revision" and self.task_id is not None:
            raise ValueError("source_revision_release_forbids_task_id")
        if self.source_kind == "task_merge" and self.task_id is None:
            raise ValueError("task_merge_release_requires_task_id")
        roles = [item.role for item in self.artifacts]
        if len(set(roles)) != len(roles):
            raise ValueError("release_artifact_roles_duplicate")
        if (
            self.variant != COMPOSE_ARCHIVE_VARIANTS[self.definition.platform]
            or any(item.platform != self.definition.platform for item in self.artifacts)
            or not self.definition.matches_services(self.artifacts)
            or set(roles) != set(self.runtime.services)
            or any(
                self.runtime.services[item.role].image != f"cloudhelm-{item.role}@{item.manifest_digest}"
                for item in self.artifacts
            )
        ):
            raise ValueError("release_artifact_roles_incomplete")
        return self


class EnvironmentBinding(Contract):
    binding_id: Identifier
    project_id: Identifier
    environment_id: Identifier
    target_id: Identifier
    installation_id: Identifier
    namespace: str = Field(pattern=r"^ch-[0-9a-f]{32}$")


class TargetRegistration(Contract):
    target_id: Identifier
    installation_id: Identifier
    physical_host_id: Identifier
    executor_instance: Identifier
    generation: Revision = Field(ge=1)
    platform: BuildPlatform = "linux/amd64"
    docker_identity_kind: Literal["oci_config", "oci_manifest"]
    supported_steps: tuple[str, ...] = Field(min_length=1, max_length=16)
    capacity: ResourceVector
    hard_limits: ResourceVector | None = Field(default=None, exclude_if=lambda value: value is None)
    emergency_enabled: StrictBool = False


class ObservedService(Contract):
    # 无法核实镜像来源时，只能确认 Docker 报告的实际镜像 ID。
    manifest_digest: Digest | None
    config_digest: Digest | None
    loaded_image_id: Digest
    docker_identity_kind: Literal["oci_config", "oci_manifest"]
    state: Literal["running", "stopped", "completed"]
    release_id: Identifier | None = Field(default=None, exclude_if=lambda value: value is None)
    config_revision_id: Identifier | None = Field(default=None, exclude_if=lambda value: value is None)
    operation_id: Identifier | None = Field(default=None, exclude_if=lambda value: value is None)
    service_config_digest: Digest | None = Field(default=None, exclude_if=lambda value: value is None)


class EnvironmentState(Contract):
    environment_revision: Revision
    release_id: Identifier | None = None
    config_revision_id: Identifier | None = None
    services: dict[str, ObservedService] = Field(default_factory=dict, max_length=16)
    database_revision: DatabaseRevisionId | None = None
    unregistered_resources: tuple[Identifier, ...] = Field(default=(), max_length=64)


class TargetObservation(Contract):
    observation_id: Identifier
    binding_id: Identifier
    target_id: Identifier
    installation_id: Identifier
    executor_instance: Identifier
    generation: Revision = Field(ge=1)
    reconciled: StrictBool
    state: EnvironmentState
    conflicting_loopback_ports: tuple[Annotated[int, Field(strict=True, ge=1, le=65535)], ...] = ()
    active_loopback_ports: tuple[Annotated[int, Field(strict=True, ge=1, le=65535)], ...] = ()
    observed_at: UtcTimestamp


class EnvironmentConfigRevision(Contract):
    schema_revision: Literal["environment-config-r1"] = "environment-config-r1"
    binding_id: Identifier
    revision: Revision = Field(ge=1)
    configuration: ComposeEnvironmentConfig
    secret_digests: dict[str, Digest] = Field(default_factory=dict, max_length=64)
    parameter_contract_digest: Digest
    resources: ResourceVector


class DeploymentPlan(Contract):
    schema_revision: Literal["deployment-plan-r1"] = "deployment-plan-r1"
    plan_id: Identifier
    project_id: Identifier
    release_id: Identifier
    manifest_digest: Digest
    variant_digest: Digest
    binding: EnvironmentBinding
    executor_instance: Identifier
    generation: Revision
    platform: BuildPlatform = "linux/amd64"
    docker_identity_kind: Literal["oci_config", "oci_manifest"]
    expected_state: EnvironmentState
    expected_state_digest: Digest
    configuration: EnvironmentConfigRevision
    normalized_spec: ComposeDeploymentPlan
    steps: tuple[PlanStep, ...] = Field(min_length=1, max_length=16)
    step_inputs: dict[str, dict] = Field(min_length=1, max_length=16)
    registry_sources: tuple[RegistryImageSource, ...] = Field(default=(), max_length=16)
    artifact_routes: tuple[ArtifactDeliveryRoute, ...] = Field(default=(), max_length=16)
    allow_database_restart: StrictBool = False
    start_before: UtcTimestamp
    max_runtime_seconds: int = Field(strict=True, ge=60, le=2040)
    health_window_seconds: Literal[30] = 30
    policy_revision: Revision
    authorization_revision: Revision
    required_approval_action: Literal["deployment.approve"] = "deployment.approve"
    new_steps_require_online_permit: Literal[True] = True
    on_disconnect: Literal["wait_and_reconcile"] = "wait_and_reconcile"
    compensation: Literal["stop_and_reconcile", "approved_compensation"] = "stop_and_reconcile"
    recovery_of: Identifier | None = Field(default=None, exclude_if=lambda value: value is None)
    rollback_skip_migrations: StrictBool = False
    rollback_source_deployment_id: Identifier | None = None
    rollback_risk_summary: str | None = Field(default=None, max_length=1024)

    @model_validator(mode="after")
    def fixed_step_inputs(self):
        if ((self.recovery_of is not None) != (self.compensation == "approved_compensation")
                or len({step.step_id for step in self.steps}) != len(self.steps)
                or set(self.step_inputs) != {step.step_id for step in self.steps}
                or self.project_id != self.binding.project_id
                or self.configuration.binding_id != self.binding.binding_id
                or self.normalized_spec.config_revision_id != self.configuration.configuration.config_revision_id):
            raise ValueError("deployment_plan_input_binding_invalid")
        prepare = self.step_inputs.get("artifact_prepare", {})
        if self.registry_sources:
            roles = [item.role for item in self.registry_sources]
            if (
                len(set(roles)) != len(roles)
                or not set(roles) <= set(self.normalized_spec.services)
                or any(item.platform != self.platform for item in self.registry_sources)
                or "artifact_prepare" not in self.step_inputs
            ):
                raise ValueError("deployment_registry_source_invalid")
            declared = prepare.get("registry_sources")
            expected = {
                item.role: {
                    "registry_host": item.registry_host,
                    "repository": item.repository,
                    "reference": item.reference,
                    "manifest_digest": item.manifest_digest,
                    "config_digest": item.config_digest,
                    "platform": item.platform,
                    "credential_id": item.credential_id,
                    "max_bytes": item.max_bytes,
                }
                for item in self.registry_sources
            }
            if declared != expected:
                raise ValueError("deployment_registry_source_invalid")
        elif prepare.get("registry_sources"):
            raise ValueError("deployment_registry_source_invalid")
        if self.artifact_routes:
            route_roles = [item.role for item in self.artifact_routes]
            if (
                len(set(route_roles)) != len(route_roles)
                or not set(route_roles) <= set(self.normalized_spec.services)
                or any(item.platform != self.platform for item in self.artifact_routes)
            ):
                raise ValueError("deployment_artifact_route_invalid")
        for step in self.steps:
            value = self.step_inputs[step.step_id]
            if (step.input_ref != step.step_id or step.input_digest != delivery_digest(value)
                    or step.preconditions_digest != delivery_digest(value.get("preconditions"))
                    or step.postconditions_digest != delivery_digest(value.get("postconditions"))):
                raise ValueError("deployment_step_digest_invalid")
        return self


class DeploymentApproval(Contract):
    approval_id: Identifier
    delivery_id: Identifier | None = None
    preauthorization_revision: Revision | None = None
    preauthorization_command_id: Identifier | None = None
    preauthorization_summary: PreauthorizationSummary | None = None
    plan_id: Identifier
    plan_digest: Digest
    binding_id: Identifier
    config_revision_id: Identifier
    approver_user_id: Identifier
    authorization_revision: Revision
    policy_revision: Revision
    approved_at: UtcTimestamp
    expires_at: UtcTimestamp
    operation_id: Identifier


class DeploymentApprovalView(DeploymentApproval):
    approver_display_name: Annotated[str, Field(max_length=160)] | None = None


class ReleaseView(Contract):
    object_id: Identifier
    digest: Digest
    value: ReleaseManifest
    created_at: UtcTimestamp
    sequence_number: Annotated[int, Field(strict=True, ge=1)]
    source_kind: ReleaseSourceKind = "task_merge"
    source_revision_id: Identifier | None = None
    delivery_id: Identifier | None = None
    latest_delivery_id: Identifier | None = None
    valid: StrictBool = True
    invalid_reasons: tuple[Identifier, ...] = Field(default=(), max_length=32)
    revoked_at: UtcTimestamp | None = None
    revoked_reason: Identifier | None = None
    task_title: Annotated[str, Field(max_length=160)] | None = None
    change_summary: Annotated[str, Field(max_length=512)] | None = None


class ReleaseListView(Contract):
    items: tuple[ReleaseView, ...] = Field(default=(), max_length=128)


class DeliveryObject(Contract):
    object_id: Identifier
    digest: Digest
    value: (
        ReleaseManifest | EnvironmentBinding | EnvironmentConfigRevision | DeploymentPlan | DeploymentApproval | DeploymentCloseout
    )


ObservationStatus = Literal["missing", "current", "stale", "unknown", "executor_takeover_pending"]


class ServiceRuntimeOrigin(Contract):
    service: str = Field(min_length=1, max_length=160)
    state: Literal["running", "stopped", "completed", "missing"]
    status: Literal["matched", "retained", "transitioning", "partial_interrupted", "drifted", "unverified"]
    loaded_image_id: str | None = None
    manifest_digest: Digest | None = None
    config_digest: Digest | None = None
    service_config_digest: Digest | None = None
    origin_operation_id: Identifier | None = None
    origin_plan_id: Identifier | None = None
    origin_release_id: Identifier | None = None
    origin_config_revision_id: Identifier | None = None
    secret_refs: dict[str, Identifier] = Field(default_factory=dict, max_length=64)
    config_files: dict[str, Identifier] = Field(default_factory=dict, max_length=64)
    issue_codes: tuple[Identifier, ...] = Field(default=(), max_length=32)


class PreviousExecutorObservation(Contract):
    observation_id: Identifier
    executor_instance: Identifier
    generation: Revision = Field(ge=1)
    observed_at: UtcTimestamp
    release_id: Identifier | None = None
    config_revision_id: Identifier | None = None


class EnvironmentRuntimeState(Contract):
    version_status: Literal["uninitialized", "confirmed", "mixed", "unknown"]
    effective_plan_id: Identifier | None = None
    effective_operation_id: Identifier | None = None
    effective_release_id: Identifier | None = None
    effective_config_revision_id: Identifier | None = None
    confirmed_plan_id: Identifier | None = None
    confirmed_operation_id: Identifier | None = None
    confirmed_release_id: Identifier | None = None
    confirmed_config_revision_id: Identifier | None = None
    confirmed_delivery_id: Identifier | None = None
    confirmed_at: UtcTimestamp | None = None
    confirmed_state_source: Literal["none", "deployment", "emergency_handback"] = "none"
    adopted_config_revision: Revision = Field(default=0, ge=0)
    adopted_config_revision_id: Identifier | None = None
    active_operation_id: Identifier | None = None
    active_delivery_id: Identifier | None = None
    target_plan_id: Identifier | None = None
    target_release_id: Identifier | None = None
    target_config_revision_id: Identifier | None = None
    observation_id: Identifier | None = None
    observed_at: UtcTimestamp | None = None
    executor_instance: Identifier | None = None
    generation: Revision | None = Field(default=None, ge=1)
    observation_status: ObservationStatus
    observation_issues: tuple[Identifier, ...] = Field(default=(), max_length=32)
    previous_executor_observation: PreviousExecutorObservation | None = None
    can_mutate_from_live_source: StrictBool = False
    database_revision: str | None = None
    services: dict[str, ServiceRuntimeOrigin] = Field(default_factory=dict, max_length=16)


class DeploymentMonitoringObservationView(Contract):
    operation_id: Identifier
    binding_id: Identifier
    delivery_id: Identifier | None = None
    plan_id: Identifier
    release_id: Identifier
    status: Literal["pending_first_sample", "passed", "failed", "gap"]
    reason_code: str | None = None
    required_probe_keys: tuple[str, ...] = Field(default=(), max_length=64)
    passed_probe_keys: tuple[str, ...] = Field(default=(), max_length=64)
    failed_probe_key: str | None = None
    confirmed_at: UtcTimestamp
    passed_at: UtcTimestamp | None = None


class ProbeCoverage(Contract):
    containers: ObservationStatus
    internal_http: Literal["missing", "current", "stale"] = "missing"
    external_http: Literal["missing", "current", "stale"] = "missing"


class EnvironmentView(Contract):
    object_id: Identifier
    digest: Digest
    value: EnvironmentBinding
    resources: ResourceVector | None
    available_capacity: ResourceVector | None
    environment_revision: Revision
    config_revision: Revision
    active_operation_id: Identifier | None
    active_delivery_id: Identifier | None = None
    confirmed_delivery_id: Identifier | None = None
    observation: TargetObservation | None
    observation_state_digest: Digest | None
    observation_status: ObservationStatus
    reported_recently: StrictBool
    probe_coverage: ProbeCoverage
    runtime: EnvironmentRuntimeState | None = None
    monitoring_observation: DeploymentMonitoringObservationView | None = None


class DeploymentPreflight(Contract):
    plan_id: Identifier
    operation_id: Identifier
    plan_digest: Digest
    checked_at: UtcTimestamp
    status: Literal["ready_for_remote_handoff"] = "ready_for_remote_handoff"
    grants_start_permission: Literal[False] = False


DeploymentStatus = Literal[
    "approval_pending", "awaiting_remote_agent", "execution_registered", "needs_reconciliation",
    "failed_known", "partially_applied", "succeeded", "closeout_pending", "closed_retained",
]


class DeploymentStepProgress(Contract):
    step_id: Identifier
    status: Literal["not_started", "permit_issued", "running", "succeeded", "failed_known", "unknown"]
    observed_at: UtcTimestamp | None
    reason_code: Identifier | None


class DeploymentView(Contract):
    plan: DeliveryObject
    delivery_id: Identifier | None = None
    node_runner_id: Identifier | None = None
    archive_store_id: Identifier | None = None
    observed_state: EnvironmentState | None = None
    observed_at: UtcTimestamp | None = None
    observed_state_digest: Digest | None = None
    recovery_release_ids: tuple[Identifier, ...] = ()
    approval: DeploymentApprovalView | None
    operation_id: Identifier | None
    status: DeploymentStatus
    control_revision: Revision | None
    cancellation_status: Literal["cancel_requested", "stopped"] | None
    environment_revision: Revision
    execution_revision: Revision | None
    observed_environment_revision: Revision | None
    observation_status: ObservationStatus
    step_progress: tuple[DeploymentStepProgress, ...] = Field(min_length=1, max_length=16)
    closeout_receipt: RemoteCloseoutReceipt | None
    closeout_receipt_digest: Digest | None
    latest_readiness: DeploymentReadiness | None = None


class DeploymentStagedEvent(Contract):
    operation_id: Identifier
    plan_id: Identifier
    status: Literal["awaiting_remote_agent"] = "awaiting_remote_agent"
    blocking_code: Identifier
    physical_execution_started: Literal[False] = False


class DeploymentRegisteredEvent(Contract):
    plan_id: Identifier
    plan_digest: Digest
    environment_revision: Revision


class DeliveryObjectListView(Contract):
    items: tuple[DeliveryObject, ...] = Field(default=(), max_length=128)


class EnvironmentListView(Contract):
    items: tuple[EnvironmentView, ...] = Field(default=(), max_length=128)


class DeploymentListView(Contract):
    items: tuple[DeploymentView, ...] = Field(default=(), max_length=128)
