"""Authenticated executor messages; no credentials, host paths, shell or log bodies."""

from typing import Literal

from pydantic import Field, StrictBool, field_validator, model_validator

from packages.contracts.common.primitives import Contract, Digest, Identifier, Revision, delivery_digest
from packages.contracts.common.references import UtcTimestamp
from packages.contracts.deployments.permits import ONLINE_TIME_DOMAIN, StepPermit, TimeDomain, TimeMapping
from packages.contracts.deployments.records import (
    DeploymentApproval,
    DeploymentPlan,
    EnvironmentBinding,
    EnvironmentState,
    ReleaseManifest,
    SecretVersionReference,
    TargetObservation,
)
from packages.contracts.maintenance.backups import RemoteBackupJob, RemoteRestoreJob
from packages.contracts.maintenance.restart import RestartJob
from packages.contracts.operations.evidence import EvidenceBatch, LOG_INTERVAL, ServiceSample, log_end
from packages.contracts.operations.probes import ProbeJob, ProbeReport
from packages.contracts.releases.compose import SecretSlotKind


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
    "remote_registry_access_denied", "remote_archive_store_mismatch",
    "remote_database_secret_scope_invalid", "remote_database_secret_rotation_requires_plan",
    "remote_database_secret_rotation_failed", "remote_migration_command_failed",
    "remote_database_readiness_unresolved", "remote_network_ownership_conflict", "remote_volume_ownership_conflict",
    "remote_docker_request_unresolved", "remote_docker_connection_unresolved", "remote_docker_command_unresolved",
    "remote_health_failed", "remote_maintenance_active", "remote_plan_expired", "remote_secret_reference_unavailable",
    "remote_service_update_failed", "remote_migration_rolled_back",
    "remote_actual_state_drift", "remote_artifact_store_unavailable", "remote_channel_unavailable",
    "remote_secret_file_permissions_invalid", "remote_secret_mount_ownership_unverified",
    "remote_bundle_scope_invalid", "database_prepare_failed", "database_credentials_unverified",
    "database_migration_version_mismatch", "remote_worker_drain_timeout",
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
    database_postchecks: tuple[str, ...] = Field(default=(), max_length=16)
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
    probes: tuple[ProbeReport, ...] = Field(default=(), max_length=64)
    evidence: tuple[ServiceSample, ...] = Field(default=(), max_length=16)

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
        seen_probes: set[tuple[str, str]] = set()
        for report in self.probes:
            key = (report.job.binding_id, report.job.probe_key)
            if key in seen_probes:
                raise ValueError("remote_probe_duplicate")
            seen_probes.add(key)
        return self


class RemoteProbeReportRequest(Contract):
    binding_id: Identifier
    executor_instance: Identifier
    generation: Revision = Field(ge=1)
    observed_at: UtcTimestamp
    probes: tuple[ProbeReport, ...] = Field(min_length=1, max_length=64)

    @model_validator(mode="after")
    def check_probes(self) -> "RemoteProbeReportRequest":
        seen: set[tuple[str, str]] = set()
        for report in self.probes:
            if report.job.binding_id != self.binding_id:
                raise ValueError("remote_probe_binding_invalid")
            key = (report.job.binding_id, report.job.probe_key)
            if key in seen:
                raise ValueError("remote_probe_duplicate")
            seen.add(key)
        return self


class RemoteProbeReportAck(Contract):
    binding_id: Identifier
    accepted: int = Field(strict=True, ge=0, le=64)
    status: Literal["recorded"] = "recorded"


class RemoteEvidenceReportRequest(Contract):
    binding_id: Identifier
    executor_instance: Identifier
    generation: Revision = Field(ge=1)
    observed_at: UtcTimestamp
    evidence: EvidenceBatch

    @model_validator(mode="after")
    def check_evidence_window(self) -> "RemoteEvidenceReportRequest":
        end = log_end(self.observed_at)
        for sample in self.evidence.samples:
            if any(not end - LOG_INTERVAL <= line.at < end for line in sample.logs):
                raise ValueError("remote_evidence_time_invalid")
        return self


class RemoteEvidenceReportAck(Contract):
    binding_id: Identifier
    accepted: int = Field(strict=True, ge=0, le=16)
    status: Literal["recorded"] = "recorded"


class RemotePoll(Contract):
    executor_instance: Identifier
    generation: Revision


RemotePollKind = Literal["idle", "waiting_authorization", "deployment", "restart", "backup", "restore"]


class RemotePollResult(Contract):
    kind: RemotePollKind
    deployment: RemotePlan | None = None
    restart: RestartJob | None = None
    backup: RemoteBackupJob | None = None
    restore: RemoteRestoreJob | None = None
    status: Literal["idle", "ready", "waiting_authorization"] | None = None
    code: Identifier
    control_revision: Revision | None = None
    issued_grant_ids: tuple[Identifier, ...] = Field(default=(), max_length=16 * 65)

    @model_validator(mode="before")
    @classmethod
    def default_status_from_kind(cls, data: object) -> object:
        if not isinstance(data, dict):
            return data
        updated = dict(data)
        if updated.get("status") is None and "kind" in updated:
            kind = updated["kind"]
            if kind in {"idle", "waiting_authorization"}:
                updated["status"] = kind
            elif kind in {"deployment", "restart", "backup", "restore"}:
                updated["status"] = "ready"
        return updated

    @model_validator(mode="after")
    def check_payload_kind(self) -> "RemotePollResult":
        payloads = {
            "deployment": self.deployment,
            "restart": self.restart,
            "backup": self.backup,
            "restore": self.restore,
        }
        present = [name for name, value in payloads.items() if value is not None]
        if self.kind in {"idle", "waiting_authorization"}:
            if present or self.status != self.kind:
                raise ValueError("remote_poll_payload_kind_mismatch")
        else:
            if present != [self.kind] or self.status != "ready":
                raise ValueError("remote_poll_payload_kind_mismatch")
        return self


class RemoteOperationStatusRequest(Contract):
    executor_instance: Identifier
    generation: Revision = Field(ge=1)
    plan_digest: Digest | None = None


class RemoteOperationStatus(Contract):
    operation_id: Identifier
    kind: Literal["deployment", "restart", "backup", "restore", "unknown"]
    status: Literal[
        "active", "cancel_requested", "stopped", "succeeded", "failed",
        "closed", "expired", "invalidated", "unknown",
    ]
    plan_digest: Digest | None = None
    control_revision: Revision | None = None
    issued_grant_ids: tuple[Identifier, ...] = Field(default=(), max_length=16 * 65)
    ever_issued_permit: StrictBool = False
    can_discard_unissued: StrictBool = False
    code: Identifier = "ok"


class RemoteBindings(Contract):
    hub_time: UtcTimestamp
    bindings: tuple[EnvironmentBinding, ...] = Field(default=(), max_length=16)
    probes: tuple[ProbeJob, ...] = Field(default=(), max_length=64)
    has_more_probes: StrictBool = False

    @model_validator(mode="after")
    def internal_probes(self):
        valid_bindings = {binding.binding_id for binding in self.bindings}
        seen: set[tuple[str, str]] = set()
        for job in self.probes:
            if (
                job.settings.source not in {"internal_http", "internal_tcp"}
                or job.binding_id not in valid_bindings
            ):
                raise ValueError("remote_probe_binding_invalid")
            key = (job.binding_id, job.probe_key)
            if key in seen:
                raise ValueError("remote_probe_binding_invalid")
            seen.add(key)
        return self


class RemoteBundleInputsRequest(Contract):
    permit_id: Identifier
    executor_instance: Identifier
    generation: Revision = Field(ge=1)
    services: tuple[Identifier, ...] | None = Field(default=None, max_length=16)

    @field_validator("services")
    @classmethod
    def check_unique_services(cls, values: tuple[Identifier, ...] | None) -> tuple[Identifier, ...] | None:
        if values is not None and len(set(values)) != len(values):
            raise ValueError("remote_bundle_services_duplicate")
        return values


class RemoteSecretBundleItem(Contract):
    slot: Identifier
    secret_ref: SecretVersionReference
    kind: SecretSlotKind
    content_sha256: Digest
    content_base64: str = Field(min_length=1, max_length=360_000)


class RemoteConfigFileBundleItem(Contract):
    slot: Identifier
    file_version_id: Identifier
    content_sha256: Digest
    content_utf8: str = Field(max_length=65536)


class RemoteRegistryCredentialItem(Contract):
    credential_id: Identifier
    registry_host: str = Field(min_length=1, max_length=255)
    auth_kind: Literal["basic", "bearer"]
    username: str | None = None
    secret_sha256: Digest
    secret_base64: str = Field(min_length=1, max_length=32_768)


class RemoteBundleInputs(Contract):
    operation_id: Identifier
    plan_digest: Digest
    secrets: tuple[RemoteSecretBundleItem, ...] = Field(default=(), max_length=64)
    config_files: tuple[RemoteConfigFileBundleItem, ...] = Field(default=(), max_length=64)
    registry_credentials: tuple[RemoteRegistryCredentialItem, ...] = Field(default=(), max_length=16)
