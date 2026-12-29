"""独立发布验证、直接提交验收、Release 有效性核对与项目交付启动契约。"""

from typing import Literal

from pydantic import Field, StrictBool, model_validator

from packages.contracts.common.primitives import Contract, Digest, Identifier, Revision
from packages.contracts.common.references import EngineeringRef, UtcTimestamp
from packages.contracts.releases.build_records import BuildArtifactRecord
from packages.contracts.releases.compose import ComposeEnvironmentConfig

ReleaseSourceKind = Literal["source_revision", "task_merge"]
ReleaseValidationState = Literal["queued", "running", "succeeded", "failed", "revoked"]
ReleaseValidationStage = Literal["queued", "running", "cleanup", "finished"]


class RecordSourceAcceptanceRequest(Contract):
    """直接源码提交运行独立验收脚本后的结果登记请求。"""

    source_revision_id: Identifier
    build_operation_id: Identifier
    status: Literal["passed", "failed"]
    required_checks: tuple[Identifier, ...] = Field(min_length=1, max_length=64)
    passed_checks: tuple[Identifier, ...] = Field(default=(), max_length=64)
    failed_checks: tuple[Identifier, ...] = Field(default=(), max_length=64)
    test_environment: dict[str, str] = Field(default_factory=dict, max_length=32)
    summary: str = Field(default="", max_length=1024)

    @model_validator(mode="after")
    def check_consistency(self):
        required = set(self.required_checks)
        passed = set(self.passed_checks)
        failed = set(self.failed_checks)
        if passed & failed:
            raise ValueError("source_acceptance_check_overlap")
        if self.status == "passed" and (failed or not required.issubset(passed)):
            raise ValueError("source_acceptance_required_checks_missing")
        if self.status == "failed" and not failed and required.issubset(passed):
            raise ValueError("source_acceptance_failure_unspecified")
        return self


class SourceAcceptanceRecord(Contract):
    acceptance_id: Identifier
    project_id: Identifier
    source_revision_id: Identifier
    build_operation_id: Identifier
    command_id: Identifier
    status: Literal["passed", "failed", "revoked"]
    required_checks: tuple[Identifier, ...] = Field(min_length=1, max_length=64)
    passed_checks: tuple[Identifier, ...] = Field(default=(), max_length=64)
    failed_checks: tuple[Identifier, ...] = Field(default=(), max_length=64)
    test_environment: dict[str, str] = Field(default_factory=dict, max_length=32)
    summary: str = Field(default="", max_length=1024)
    digest: Digest
    revoked_at: UtcTimestamp | None = None
    revoked_reason: Identifier | None = None
    created_at: UtcTimestamp


class SourceAcceptanceListView(Contract):
    items: tuple[SourceAcceptanceRecord, ...] = Field(default=(), max_length=128)


class StartReleaseValidationRequest(Contract):
    build_operation_id: Identifier
    source_kind: ReleaseSourceKind = "task_merge"
    report_id: Identifier | None = None
    source_acceptance_id: Identifier | None = None
    expected_project_revision: Revision
    delivery_id: Identifier | None = None

    @model_validator(mode="after")
    def check_source_refs(self):
        if self.source_kind == "source_revision" and self.report_id is not None:
            raise ValueError("source_revision_validation_forbids_task_report")
        if self.source_kind == "task_merge" and self.source_acceptance_id is not None:
            raise ValueError("task_merge_validation_forbids_source_acceptance")
        return self


class ReleaseValidationRecord(Contract):
    operation_id: Identifier
    command_id: Identifier
    project_id: Identifier
    source_kind: ReleaseSourceKind
    source_revision_id: Identifier
    build_operation_id: Identifier
    task_id: Identifier | None = None
    delivery_id: Identifier | None = None
    state: ReleaseValidationState = "queued"
    stage: ReleaseValidationStage = "queued"
    reservation_id: Identifier | None = None
    acceptance_ref: EngineeringRef | None = None
    human_test_ref: EngineeringRef | None = None
    variant_digest: Digest | None = None
    artifacts: tuple[BuildArtifactRecord, ...] = Field(default=(), max_length=16)
    artifacts_digest: Digest | None = None
    verification_config_digest: Digest | None = None
    verification_configuration: ComposeEnvironmentConfig | None = None
    verification_refs: tuple[EngineeringRef, ...] = Field(default=(), max_length=32)
    reason_code: Identifier | None = None
    revoked_at: UtcTimestamp | None = None
    revoked_reason: Identifier | None = None
    created_at: UtcTimestamp
    updated_at: UtcTimestamp
    finished_at: UtcTimestamp | None = None


class ReleaseValidationListView(Contract):
    items: tuple[ReleaseValidationRecord, ...] = Field(default=(), max_length=128)


class ReleaseValidityView(Contract):
    release_id: Identifier
    project_id: Identifier
    valid: StrictBool
    reasons: tuple[Identifier, ...] = Field(default=(), max_length=32)
    source_kind: ReleaseSourceKind
    source_revision_id: Identifier
    build_operation_id: Identifier
    validation_operation_id: Identifier
    manifest_digest: Digest
    revoked_at: UtcTimestamp | None = None
    revoked_reason: Identifier | None = None


class RevokeEvidenceRequest(Contract):
    reason: Identifier = "evidence_revoked"


class StartProjectDeliveryRequest(Contract):
    """从已有源码版本或已有 Release 直接发起自动交付，无需创建开发任务。"""

    source_revision_id: Identifier | None = None
    release_id: Identifier | None = None
    binding_ids: tuple[Identifier, ...] = Field(default=(), max_length=32)
    build_args: dict[str, str] = Field(default_factory=dict, max_length=32)
    source_acceptance_id: Identifier | None = None
    stop_after: Literal["deploy", "release"] = "deploy"
    auto_run_acceptance: StrictBool = True

    @model_validator(mode="after")
    def check_target_origin(self):
        if (self.source_revision_id is None) == (self.release_id is None):
            raise ValueError("delivery_origin_requires_single_target")
        if len(set(self.binding_ids)) != len(self.binding_ids):
            raise ValueError("delivery_binding_ids_duplicate")
        if self.release_id is not None and (self.build_args or self.source_acceptance_id is not None):
            raise ValueError("release_delivery_forbids_build_inputs")
        return self


class ProjectDeliveryCommandResult(Contract):
    command_id: Identifier
    project_id: Identifier
    delivery_id: Identifier
    origin: Literal["source_revision", "release"]
    source_revision_id: Identifier | None = None
    release_id: Identifier | None = None
    binding_ids: tuple[Identifier, ...] = Field(default=(), max_length=32)
    stop_after: Literal["deploy", "release"] = "deploy"
    auto_run_acceptance: StrictBool = True
    reused_build_operation_id: Identifier | None = None
    build_operation_id: Identifier | None = None
    source_verification_id: Identifier | None = None
    validation_operation_id: Identifier | None = None
    status: Literal["accepted", "completed", "waiting_user", "waiting_external"] = "accepted"
