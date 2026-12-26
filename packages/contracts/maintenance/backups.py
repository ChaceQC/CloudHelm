"""环境在线备份、数据恢复计划与在线许可契约（应用版本回滚见 deployments/rollback.py）。"""

from __future__ import annotations

from typing import Literal

from pydantic import Field, StrictBool, model_validator

from packages.contracts.common.primitives import Contract, Digest, Identifier, Revision, delivery_digest
from packages.contracts.common.references import UtcTimestamp
from packages.contracts.deployments.permits import PermitBinding, StepPermit, TimeMapping
from packages.contracts.deployments.records import DatabaseRevisionId, EnvironmentBinding, EnvironmentState
from packages.contracts.projects.descriptor import ServiceKey

BackupStatus = Literal[
    "pending", "approved", "issued", "running", "succeeded", "failed",
    "unknown", "not_started", "expired", "invalidated", "deleted",
]
RestoreStatus = Literal[
    "pending", "approved", "issued", "running", "succeeded", "failed",
    "unknown", "not_started", "expired", "invalidated",
]


class MaintenanceServiceSource(Contract):
    service: ServiceKey
    operation_id: Identifier
    release_id: Identifier | None = None
    config_revision_id: Identifier | None = None
    container_name: str | None = Field(default=None, min_length=1, max_length=256)
    loaded_image_id: str | None = Field(default=None, min_length=1, max_length=256)


class BackupPlan(Contract):
    operation_id: Identifier
    project_id: Identifier
    binding_id: Identifier
    target_id: Identifier
    installation_id: Identifier
    executor_instance: Identifier
    generation: Revision = Field(ge=1)
    environment_revision: Revision
    release_id: Identifier | None = None
    config_revision_id: Identifier | None = None
    database_service: ServiceKey | None = None
    database_command: tuple[str, ...] = Field(default=(), max_length=32)
    volumes: tuple[str, ...] = Field(default=(), max_length=32)
    service_sources: dict[ServiceKey, MaintenanceServiceSource] = Field(default_factory=dict, max_length=16)
    start_before: UtcTimestamp
    expected_state_digest: Digest
    policy_revision: Revision = 1
    authorization_revision: Revision = 1

    @model_validator(mode="after")
    def check_service_sources(self) -> "BackupPlan":
        if any(name != item.service for name, item in self.service_sources.items()):
            raise ValueError("backup_plan_service_sources_mismatch")
        return self

    def digest(self) -> Digest:
        return delivery_digest(self)


class RestorePlan(Contract):
    operation_id: Identifier
    project_id: Identifier
    binding_id: Identifier
    target_id: Identifier
    installation_id: Identifier
    executor_instance: Identifier
    generation: Revision = Field(ge=1)
    environment_revision: Revision
    backup_id: Identifier
    source_release_id: Identifier | None = None
    source_config_revision_id: Identifier | None = None
    expected_sha256: Digest
    expected_database_revision: DatabaseRevisionId | None = None
    overwrite_volumes: tuple[str, ...] = Field(default=(), max_length=32)
    overwrite_database_service: ServiceKey | None = None
    restore_command: tuple[str, ...] = Field(default=(), max_length=32)
    downtime_services: tuple[ServiceKey, ...] = Field(default=(), max_length=16)
    service_sources: dict[ServiceKey, MaintenanceServiceSource] = Field(default_factory=dict, max_length=16)
    start_before: UtcTimestamp
    expected_state_digest: Digest
    policy_revision: Revision = 1
    authorization_revision: Revision = 1

    @model_validator(mode="after")
    def check_service_sources(self) -> "RestorePlan":
        if any(name != item.service for name, item in self.service_sources.items()):
            raise ValueError("restore_plan_service_sources_mismatch")
        return self

    def digest(self) -> Digest:
        return delivery_digest(self)


class CreateBackupRequest(Contract):
    note: str | None = Field(default=None, max_length=256)
    include_volumes: StrictBool = True
    include_database: StrictBool = True


class ApproveBackupRequest(Contract):
    backup_id: Identifier | None = None
    plan_digest: Digest | None = None


class DeleteBackupRequest(Contract):
    reason: str | None = Field(default=None, max_length=256)


class BackupArtifactEntry(Contract):
    kind: Literal["database_dump", "volume_archive"]
    name: str = Field(min_length=1, max_length=128)
    size_bytes: int = Field(strict=True, ge=0)
    sha256: Digest


class BackupOperationView(Contract):
    backup_id: Identifier
    project_id: Identifier
    binding_id: Identifier
    environment_id: Identifier
    operation_id: Identifier
    release_id: Identifier | None = None
    config_revision_id: Identifier | None = None
    database_revision: DatabaseRevisionId | None = None
    status: BackupStatus
    plan_digest: Digest | None = None
    grant_id: Identifier | None = None
    preauthorization_revision: Revision | None = None
    database_service: ServiceKey | None = None
    volumes: tuple[str, ...] = Field(default=(), max_length=32)
    start_before: UtcTimestamp | None = None
    note: str | None = None
    size_bytes: int | None = Field(default=None, strict=True, ge=0)
    sha256_digest: Digest | None = None
    encrypted: StrictBool = True
    entries: tuple[BackupArtifactEntry, ...] = Field(default=(), max_length=32)
    reason_code: Identifier | None = None
    created_by: Identifier
    approved_by: Identifier | None = None
    created_at: UtcTimestamp
    completed_at: UtcTimestamp | None = None


EnvironmentBackupView = BackupOperationView


class BackupListView(Contract):
    items: tuple[BackupOperationView, ...] = Field(default=(), max_length=128)
    can_manage: StrictBool = False
    can_approve: StrictBool = False


class CreateRestoreRequest(Contract):
    expected_sha256: Digest
    expected_environment_revision: Revision
    acknowledge_downtime: StrictBool = True
    note: str | None = Field(default=None, max_length=256)
    incident_id: Identifier | None = None


class ApproveRestoreRequest(Contract):
    expected_sha256: Digest
    plan_digest: Digest | None = None


class RestoreOperationView(Contract):
    restore_id: Identifier
    backup_id: Identifier
    project_id: Identifier
    binding_id: Identifier
    environment_id: Identifier
    operation_id: Identifier
    expected_sha256: Digest
    expected_environment_revision: Revision
    target_release_id: Identifier | None = None
    target_database_revision: DatabaseRevisionId | None = None
    status: RestoreStatus
    plan_digest: Digest | None = None
    grant_id: Identifier | None = None
    overwrite_summary: str | None = Field(default=None, max_length=1024)
    overwrite_volumes: tuple[str, ...] = Field(default=(), max_length=32)
    overwrite_database_service: ServiceKey | None = None
    downtime_services: tuple[ServiceKey, ...] = Field(default=(), max_length=16)
    partial_overwrite: StrictBool = False
    touched_volumes: tuple[str, ...] = Field(default=(), max_length=32)
    database_touched: StrictBool = False
    post_database_revision: DatabaseRevisionId | None = None
    start_before: UtcTimestamp | None = None
    reason_code: Identifier | None = None
    created_by: Identifier
    approved_by: Identifier | None = None
    created_at: UtcTimestamp
    finished_at: UtcTimestamp | None = None


EnvironmentRestoreView = RestoreOperationView


class RestoreListView(Contract):
    items: tuple[RestoreOperationView, ...] = Field(default=(), max_length=128)


class BackupPermitRequest(Contract):
    backup_id: Identifier
    operation_id: Identifier
    plan_digest: Digest
    mapping: TimeMapping
    actual_state_digest: Digest

    def binding(self, plan: BackupPlan) -> PermitBinding:
        return PermitBinding(
            operation_id=self.operation_id,
            plan_digest=self.plan_digest,
            step_id="backup_environment",
            input_digest=delivery_digest(self),
            executor_instance=plan.executor_instance,
            hub_incarnation=self.mapping.hub_incarnation,
            generation=plan.generation,
            environment_execution_id=self.operation_id,
            environment_config_revision_id=plan.config_revision_id or f"env-config-{plan.environment_revision}",
            expected_environment_revision_id="environment-" + str(plan.environment_revision),
            control_revision=plan.environment_revision,
            authorization_revision=plan.authorization_revision,
            predecessor_results_digest=delivery_digest([]),
            actual_state_digest=plan.expected_state_digest,
        )


class BackupPermit(Contract):
    grant: StepPermit | None = None
    grant_id: Identifier | None = None
    plan_digest: Digest
    start_before: UtcTimestamp | None = None


class RestorePermitRequest(Contract):
    restore_id: Identifier
    backup_id: Identifier
    operation_id: Identifier
    plan_digest: Digest
    verified_backup_sha256: Digest
    mapping: TimeMapping
    actual_state_digest: Digest

    def binding(self, plan: RestorePlan) -> PermitBinding:
        return PermitBinding(
            operation_id=self.operation_id,
            plan_digest=self.plan_digest,
            step_id="restore_environment",
            input_digest=delivery_digest(self),
            executor_instance=plan.executor_instance,
            hub_incarnation=self.mapping.hub_incarnation,
            generation=plan.generation,
            environment_execution_id=self.operation_id,
            environment_config_revision_id=plan.source_config_revision_id or f"env-config-{plan.environment_revision}",
            expected_environment_revision_id="environment-" + str(plan.environment_revision),
            control_revision=plan.environment_revision,
            authorization_revision=plan.authorization_revision,
            predecessor_results_digest=delivery_digest([]),
            actual_state_digest=plan.expected_state_digest,
        )


class RestorePermit(Contract):
    grant: StepPermit | None = None
    grant_id: Identifier | None = None
    plan_digest: Digest
    start_before: UtcTimestamp | None = None


class RemoteBackupJob(Contract):
    backup_id: Identifier
    operation_id: str = Field(pattern=r"^backup-[0-9a-f]{32}$")
    binding: EnvironmentBinding
    plan: BackupPlan
    plan_digest: Digest
    grant_id: Identifier | None = None
    include_database: StrictBool = True
    include_volumes: StrictBool = True
    database_revision: DatabaseRevisionId | None = None

    @model_validator(mode="after")
    def check_plan(self) -> "RemoteBackupJob":
        if (
            self.plan.digest() != self.plan_digest
            or self.plan.operation_id != self.operation_id
            or self.plan.binding_id != self.binding.binding_id
        ):
            raise ValueError("backup_plan_digest_mismatch")
        return self


class RemoteBackupResult(Contract):
    backup_id: Identifier
    operation_id: Identifier
    plan_digest: Digest | None = None
    grant_id: Identifier | None = None
    executor_instance: Identifier
    generation: Revision
    status: Literal["succeeded", "failed", "unknown", "not_started"]
    observed_at: UtcTimestamp
    size_bytes: int | None = Field(default=None, strict=True, ge=0)
    sha256_digest: Digest | None = None
    encrypted: StrictBool = True
    entries: tuple[BackupArtifactEntry, ...] = Field(default=(), max_length=32)
    reason_code: Identifier | None = None


class RemoteRestoreJob(Contract):
    restore_id: Identifier
    backup_id: Identifier
    operation_id: str = Field(pattern=r"^restore-[0-9a-f]{32}$")
    binding: EnvironmentBinding
    plan: RestorePlan
    plan_digest: Digest
    grant_id: Identifier | None = None

    @model_validator(mode="after")
    def check_plan(self) -> "RemoteRestoreJob":
        if (
            self.plan.digest() != self.plan_digest
            or self.plan.operation_id != self.operation_id
            or self.plan.backup_id != self.backup_id
            or self.plan.binding_id != self.binding.binding_id
        ):
            raise ValueError("restore_plan_digest_mismatch")
        return self


class RemoteRestoreResult(Contract):
    restore_id: Identifier
    backup_id: Identifier
    operation_id: Identifier
    plan_digest: Digest | None = None
    grant_id: Identifier | None = None
    executor_instance: Identifier
    generation: Revision
    status: Literal["succeeded", "failed", "unknown", "not_started"]
    observed_at: UtcTimestamp
    verified_sha256: Digest | None = None
    partial_overwrite: StrictBool = False
    touched_volumes: tuple[str, ...] = Field(default=(), max_length=32)
    database_touched: StrictBool = False
    post_database_revision: DatabaseRevisionId | None = None
    post_state: EnvironmentState | None = None
    reason_code: Identifier | None = None
