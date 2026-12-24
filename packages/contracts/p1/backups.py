"""环境在线备份、还原与常规版本回滚契约。"""

from __future__ import annotations

from typing import Literal

from pydantic import Field, StrictBool, model_validator

from packages.contracts.p0.decision_common import Contract, Digest, Identifier, Revision
from packages.contracts.p0.engineering_contracts import UtcTimestamp
from packages.contracts.p1.delivery_records import DatabaseRevisionId, EnvironmentBinding
from packages.contracts.p1.project_descriptor import ServiceKey

BackupStatus = Literal["pending", "approved", "running", "succeeded", "failed", "unknown", "deleted"]
RestoreStatus = Literal["pending", "approved", "running", "succeeded", "failed", "unknown"]


class CreateBackupRequest(Contract):
    note: str | None = Field(default=None, max_length=256)
    include_volumes: StrictBool = True
    include_database: StrictBool = True


class ApproveBackupRequest(Contract):
    backup_id: Identifier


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


class BackupListView(Contract):
    items: tuple[BackupOperationView, ...] = Field(default=(), max_length=128)
    can_manage: StrictBool = False
    can_approve: StrictBool = False


class CreateRestoreRequest(Contract):
    expected_sha256: Digest
    expected_environment_revision: Revision
    acknowledge_downtime: StrictBool = True
    note: str | None = Field(default=None, max_length=256)


class ApproveRestoreRequest(Contract):
    expected_sha256: Digest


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
    reason_code: Identifier | None = None
    created_by: Identifier
    approved_by: Identifier | None = None
    created_at: UtcTimestamp
    finished_at: UtcTimestamp | None = None


class RestoreListView(Contract):
    items: tuple[RestoreOperationView, ...] = Field(default=(), max_length=128)


class RemoteBackupJob(Contract):
    backup_id: Identifier
    operation_id: str = Field(pattern=r"^backup-[0-9a-f]{32}$")
    binding: EnvironmentBinding
    release_id: Identifier | None = None
    database_revision: DatabaseRevisionId | None = None
    service: ServiceKey | None = None
    dump_command: tuple[str, ...] = Field(default=(), max_length=32)
    volumes: tuple[str, ...] = Field(default=(), max_length=32)
    include_database: StrictBool = True
    include_volumes: StrictBool = True
    executor_instance: Identifier
    generation: Revision
    expires_at: UtcTimestamp


class RemoteBackupResult(Contract):
    backup_id: Identifier
    operation_id: Identifier
    executor_instance: Identifier
    generation: Revision
    status: Literal["succeeded", "failed", "unknown"]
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
    expected_sha256: Digest
    expected_environment_revision: Revision
    service: ServiceKey | None = None
    restore_command: tuple[str, ...] = Field(default=(), max_length=32)
    volumes: tuple[str, ...] = Field(default=(), max_length=32)
    executor_instance: Identifier
    generation: Revision
    expires_at: UtcTimestamp


class RemoteRestoreResult(Contract):
    restore_id: Identifier
    backup_id: Identifier
    operation_id: Identifier
    executor_instance: Identifier
    generation: Revision
    status: Literal["succeeded", "failed", "unknown"]
    observed_at: UtcTimestamp
    verified_sha256: Digest | None = None
    reason_code: Identifier | None = None


class CreateRollbackPlanRequest(Contract):
    target_deployment_id: Identifier | None = None
    target_release_id: Identifier | None = None
    config_revision_id: Identifier | None = None
    backup_id: Identifier | None = None
    acknowledge_migration_risk: StrictBool = False
    start_before: UtcTimestamp | None = None

    @model_validator(mode="after")
    def check_target(self) -> "CreateRollbackPlanRequest":
        if self.target_deployment_id is None and self.target_release_id is None:
            raise ValueError("rollback_target_required")
        return self


class RollbackPlanResult(Contract):
    command_id: Identifier
    project_id: Identifier
    binding_id: Identifier
    outcome: Literal["planned", "migration_risk_confirmation_required", "rejected"]
    code: Identifier
    target_release_id: Identifier | None = None
    config_revision_id: Identifier | None = None
    plan_id: Identifier | None = None
    plan_digest: Digest | None = None
    current_database_revision: DatabaseRevisionId | None = None
    target_database_revision: DatabaseRevisionId | None = None
    risk_summary: str | None = None
