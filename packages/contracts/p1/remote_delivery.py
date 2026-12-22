"""Authenticated executor messages; no credentials, host paths, shell or log bodies."""

from typing import Literal

from pydantic import Field, model_validator

from packages.contracts.p0.decision_common import Contract, Digest, Identifier, Revision
from packages.contracts.p0.engineering_contracts import UtcTimestamp
from packages.contracts.p0.permit_contracts import ONLINE_TIME_DOMAIN, StepPermit, TimeDomain, TimeMapping
from packages.contracts.p1.delivery_records import (
    DeploymentApproval, DeploymentPlan, EnvironmentBinding, EnvironmentState, ReleaseManifest, TargetObservation,
)
from packages.contracts.p1.evidence import LOG_INTERVAL, ServiceSample, log_end
from packages.contracts.p1.probe_records import ProbeJob, ProbeReport
from packages.contracts.p1.restart import RestartJob


class RemoteHello(Contract):
    executor_instance: Identifier
    generation: Revision
    mapping_epoch: Identifier
    clock_continuity_id: Identifier
    sample_nonce: str = Field(pattern=r"^[0-9a-f]{32}$")


class RemoteTimeSample(Contract):
    hello: RemoteHello
    hub_incarnation: Identifier
    time_domain: TimeDomain = ONLINE_TIME_DOMAIN
    time_epoch: Identifier
    channel_binding_id: Identifier
    hub_sample_us: int = Field(strict=True, ge=0)


class RemotePlan(Contract):
    operation_id: Identifier
    plan_digest: Digest
    plan: DeploymentPlan
    manifest: ReleaseManifest
    approval: DeploymentApproval

    @model_validator(mode="after")
    def identities(self):
        from modules.delivery.release_recipe import delivery_digest

        if (self.plan_digest != delivery_digest(self.plan)
                or self.plan.manifest_digest != delivery_digest(self.manifest)
                or self.plan.project_id != self.manifest.project_id
                or self.plan.release_id != self.manifest.release_id
                or self.plan.binding.binding_id != self.approval.binding_id
                or self.plan_digest != self.approval.plan_digest
                or self.operation_id != self.approval.operation_id
                or self.plan.plan_id != self.approval.plan_id):
            raise ValueError("remote_plan_binding_invalid")
        return self


RemoteStepReason = Literal[
    "remote_step_execution_error", "remote_step_start_check_failed", "remote_step_result_unconfirmed",
    "remote_connection_unavailable", "remote_archive_transfer_unknown", "remote_archive_deadline_exceeded",
    "remote_archive_supervisor_unresolved", "remote_archive_content_mismatch", "remote_archive_incomplete",
    "remote_archive_bound_exceeded", "remote_archive_space_insufficient", "remote_loaded_image_identity_mismatch",
    "remote_ghcr_access_denied",
    "remote_database_secret_scope_invalid", "remote_database_secret_rotation_requires_plan",
    "remote_database_readiness_unresolved", "remote_network_ownership_conflict", "remote_volume_ownership_conflict",
    "remote_docker_request_unresolved", "remote_docker_connection_unresolved", "remote_docker_command_unresolved",
    "remote_health_failed", "remote_maintenance_active", "remote_plan_expired", "remote_secret_reference_unavailable",
    "remote_service_update_failed", "remote_migration_rolled_back",
    "remote_actual_state_drift", "remote_artifact_store_unavailable", "remote_channel_unavailable",
]


class RemoteStepResult(Contract):
    operation_id: Identifier
    plan_digest: Digest
    step_id: Identifier
    input_digest: Digest
    grant_id: Identifier
    executor_instance: Identifier
    generation: Revision
    status: Literal["running", "succeeded", "failed_known", "unknown"]
    # An absent diagnostic must leave the digest of an existing receipt unchanged.
    reason_code: RemoteStepReason | None = Field(default=None, exclude_if=lambda value: value is None)
    state: EnvironmentState
    evidence_digest: Digest
    observed_at: UtcTimestamp
    database_operation_id: Identifier | None = None
    database_input_digest: Digest | None = None
    database_postchecks: tuple[Literal["schema_integrity", "data_integrity", "application_probe"], ...] = ()
    health_started_at: UtcTimestamp | None = None
    health_finished_at: UtcTimestamp | None = None
    health_samples: int = Field(default=0, strict=True, ge=0, le=1000)


class RemotePermitRequest(Contract):
    operation_id: Identifier
    plan_digest: Digest
    step_id: Identifier
    mapping: TimeMapping
    actual_state_digest: Digest
    predecessor_results_digest: Digest
    closed_unstarted_grants: tuple[Identifier, ...] = Field(default=(), max_length=64)


class RemotePermit(Contract):
    grant: StepPermit
    environment_revision: Revision


class RemoteObservationRequest(Contract):
    observation: TargetObservation
    probe: ProbeReport | None = None
    evidence: tuple[ServiceSample, ...] = Field(default=(), max_length=3)

    @model_validator(mode="after")
    def service_samples(self):
        end = log_end(self.observation.observed_at)
        registered = {name for name, service in self.observation.state.services.items() if service.operation_id}
        for sample in self.evidence:
            if sample.service not in registered:
                raise ValueError("remote_evidence_service_invalid")
            registered.remove(sample.service)
            if any(not end - LOG_INTERVAL <= line.at < end for line in sample.logs):
                raise ValueError("remote_evidence_time_invalid")
        return self


class RemotePoll(Contract):
    executor_instance: Identifier
    generation: Revision


class RemotePollResult(Contract):
    deployment: RemotePlan | None = None
    restart: RestartJob | None = None
    status: Literal["idle", "ready", "waiting_authorization"]
    code: Identifier
    control_revision: Revision | None = None
    issued_grant_ids: tuple[Identifier, ...] = Field(default=(), max_length=16 * 65)


class RemoteBindings(Contract):
    hub_time: UtcTimestamp
    bindings: tuple[EnvironmentBinding, ...] = Field(default=(), max_length=16)
    probes: tuple[ProbeJob, ...] = Field(default=(), max_length=16)

    @model_validator(mode="after")
    def internal_probes(self):
        remaining = {binding.binding_id for binding in self.bindings}
        for job in self.probes:
            if job.settings.source != "internal_http" or job.binding_id not in remaining:
                raise ValueError("remote_probe_binding_invalid")
            remaining.remove(job.binding_id)
        return self
