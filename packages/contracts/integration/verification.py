"""通用正式验收阶段、单检查项结果与报告契约。"""

from typing import Annotated, Literal

from pydantic import Field, model_validator

from packages.contracts.common.primitives import Contract, Digest, Identifier, Revision
from packages.contracts.common.references import (
    EngineeringRef,
    EvidenceRecord,
    InputSet,
    UtcTimestamp,
    expect_kind,
)

VERIFICATION_SCHEMA = "p2-verification-r2"
Phase = Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9._-]{0,63}$")]
FailureDetail = Annotated[str, Field(min_length=1, max_length=1024)]
MAX_VERIFICATION_PHASES = 32


class VerificationCheckResult(Contract):
    check_id: Identifier
    kind: Literal["command", "http", "custom"] = "custom"
    status: Literal["passed", "failed", "skipped", "error"]
    summary: str = Field(min_length=1, max_length=1024)
    exit_code: int | None = None
    http_status: int | None = Field(default=None, strict=True, ge=100, le=599)
    duration_ms: int | None = Field(default=None, strict=True, ge=0)
    stdout_tail: str | None = Field(default=None, max_length=4096)
    stderr_tail: str | None = Field(default=None, max_length=4096)


class VerificationPhaseRequest(Contract):
    expected_version: Revision
    expected_control_revision: Revision
    expected_input_validity_revision: Revision
    candidate_id: Identifier
    round_id: Identifier
    source_id: Identifier
    phase: Phase
    setup_evidence_ref: EngineeringRef

    @model_validator(mode="after")
    def check_setup(self):
        expect_kind(self.setup_evidence_ref, "evidence")
        return self


class VerificationPhase(Contract):
    phase_id: Identifier
    project_id: Identifier
    task_id: Identifier
    candidate_id: Identifier
    round_id: Identifier
    phase: Phase
    setup_evidence_ref: EngineeringRef
    asset_bundle_digest: Digest
    passed_check_ids: tuple[Identifier, ...] = Field(max_length=64)
    failed_check_ids: tuple[Identifier, ...] = Field(max_length=64)
    checks: tuple[VerificationCheckResult, ...] = Field(default=(), max_length=64)
    failure_detail: FailureDetail | None = None
    integrity_errors: tuple[Identifier, ...] = Field(max_length=16)
    exit_code: int | None
    output_digest: Digest | None
    stdout_tail: str | None = Field(default=None, max_length=4096)
    stderr_tail: str | None = Field(default=None, max_length=4096)
    observed_at: UtcTimestamp


class FinalizeVerificationRequest(Contract):
    expected_version: Revision
    expected_control_revision: Revision
    expected_input_validity_revision: Revision
    candidate_id: Identifier
    round_id: Identifier
    source_id: Identifier
    phase_ids: tuple[Identifier, ...] = Field(default=(), max_length=MAX_VERIFICATION_PHASES)


class VerificationReport(Contract):
    schema_revision: Literal["p2-verification-r2"] = VERIFICATION_SCHEMA
    report_id: Identifier
    project_id: Identifier
    task_id: Identifier
    candidate_id: Identifier
    build_operation_id: Identifier
    round_id: Identifier
    source_input_set_ref: EngineeringRef
    source_ref: EngineeringRef
    input_set: InputSet
    control_revision: Revision
    input_validity_revision: Revision
    acceptance_assets_ref: EngineeringRef
    asset_bundle_digest: Digest
    expected_check_ids: tuple[Identifier, ...] = Field(min_length=1, max_length=64)
    passed_check_ids: tuple[Identifier, ...] = Field(max_length=64)
    failed_check_ids: tuple[Identifier, ...] = Field(max_length=64)
    missing_check_ids: tuple[Identifier, ...] = Field(max_length=64)
    integrity_errors: tuple[Identifier, ...] = Field(max_length=64)
    phases: tuple[VerificationPhase, ...] = Field(max_length=MAX_VERIFICATION_PHASES)
    evidence: EvidenceRecord


class VerificationView(Contract):
    report: VerificationReport
    evidence_ref: EngineeringRef
    applicability: Literal["valid", "needs_review"]
    usable: bool
    reason_code: Identifier


class AcceptVerificationRequest(Contract):
    expected_version: Revision
    expected_control_revision: Revision
    expected_input_validity_revision: Revision
    report_id: Identifier


class VerificationSelection(Contract):
    command_id: Identifier
    task_id: Identifier
    version: Revision
    report_id: Identifier


class DependencyImpactRequest(Contract):
    producer_ref: EngineeringRef
    change_ref: EngineeringRef
    reason: Identifier


class DependencyImpactResult(Contract):
    command_id: Identifier
    report_ids: tuple[Identifier, ...] = Field(max_length=128)
    task_ids: tuple[Identifier, ...] = Field(max_length=128)
    total_reports: int = Field(default=0, strict=True, ge=0)
    total_tasks: int = Field(default=0, strict=True, ge=0)
    truncated: bool = False
    producer_ref: EngineeringRef
    change_ref: EngineeringRef
    reason: Identifier


class VerificationSummaryItem(Contract):
    report_id: Identifier
    candidate_id: Identifier
    round_id: Identifier
    result: Literal["passed", "failed", "unknown", "not_run"]
    applicability: Literal["valid", "needs_review"]
    usable: bool
    reason_code: Identifier
    evidence_ref: EngineeringRef
    passed_count: int = Field(ge=0, strict=True)
    failed_count: int = Field(ge=0, strict=True)
    observed_at: UtcTimestamp


class VerificationListView(Contract):
    items: tuple[VerificationSummaryItem, ...] = Field(default=(), max_length=128)
