"""按 (project_id, source_id, target_branch) 分队列集成与审查契约。"""

from typing import Literal

from pydantic import Field, model_validator

from packages.contracts.p0.decision_common import Contract, Identifier, Revision
from packages.contracts.p0.engineering_contracts import EngineeringRef, UtcTimestamp
from packages.contracts.p0.identity_contracts import Principal
from packages.contracts.p1.workspace_git import CandidateSnapshot, GitObjectId, RegisteredGitSource
from packages.contracts.p2.composition import CompositionView

MERGE_SCHEMA = "p2-project-merge-r2"
MergeQueueState = Literal["queued", "preparing", "awaiting_evidence", "applying", "merged", "conflict", "withdrawn"]
AcceptanceMode = Literal["none", "commands", "http_checks"]


class MergeTaskRevision(Contract):
    expected_version: Revision
    expected_control_revision: Revision
    expected_input_validity_revision: Revision


class EnqueueMergeRequest(MergeTaskRevision):
    candidate_id: Identifier
    target_branch: str | None = Field(default=None, min_length=1, max_length=200)


class AdvanceMergeRequest(MergeTaskRevision):
    attempt_id: Identifier
    action: Literal["merge", "retry", "withdraw", "reconcile"]
    verification_report_id: Identifier | None = None
    build_operation_id: Identifier | None = None


class ReviewMergeRequest(MergeTaskRevision):
    attempt_id: Identifier
    verification_report_id: Identifier | None = None
    build_operation_id: Identifier | None = None
    conclusion: Literal["approved", "changes_requested"]
    reason: str = Field(min_length=1, max_length=1024)

    @model_validator(mode="after")
    def check_evidence(self):
        if self.verification_report_id is None and self.build_operation_id is None:
            raise ValueError("merge_review_evidence_required")
        return self


class MergeQueueEntry(Contract):
    entry_id: Identifier
    command_id: Identifier
    project_id: Identifier
    task_id: Identifier
    version: Revision
    control_revision: Revision
    input_validity_revision: Revision
    source_input_set_ref: EngineeringRef
    source: RegisteredGitSource
    candidate: CandidateSnapshot
    state: MergeQueueState
    attempt_id: Identifier
    acceptance_mode: AcceptanceMode = "none"
    review_id: Identifier | None = None
    verification_report_id: Identifier | None = None
    build_operation_id: Identifier | None = None
    apply_command_id: Identifier | None = None
    created_at: UtcTimestamp


class IntegrationAttempt(Contract):
    attempt_id: Identifier
    entry_id: Identifier
    project_id: Identifier
    task_id: Identifier
    base_commit: GitObjectId
    candidate_commit: GitObjectId
    state: Literal["prepared", "conflict"]
    snapshot: CandidateSnapshot | None = None
    changed_paths: tuple[str, ...] = Field(
        default=(), description="通过路径检查的合并提交相对目标分支 base_commit 实际改动的文件，包含删除的文件。",
    )
    conflict_paths: tuple[str, ...] = Field(default=(), max_length=128)
    conflict_paths_truncated: bool = False
    reason_code: Identifier | None = None


class IntegrationReview(Contract):
    review_id: Identifier
    entry_id: Identifier
    attempt_id: Identifier
    integrated_commit: GitObjectId
    input_set_ref: EngineeringRef
    verification_report_id: Identifier | None = None
    build_operation_id: Identifier | None = None
    conclusion: Literal["approved", "changes_requested"]
    reason: str = Field(min_length=1, max_length=1024)
    reviewed_by: Principal
    authorization_decision_id: Identifier
    reviewed_at: UtcTimestamp

    @model_validator(mode="after")
    def check_evidence(self):
        if self.verification_report_id is None and self.build_operation_id is None:
            raise ValueError("merge_review_evidence_required")
        return self


class MergeQueueView(Contract):
    entry: MergeQueueEntry
    composition: CompositionView | None = None
    attempt: IntegrationAttempt | None = None
    review: IntegrationReview | None = None
    acceptance_mode: AcceptanceMode = "none"
    eligible_report_ids: tuple[Identifier, ...] = Field(default=(), max_length=128)
    eligible_build_operation_ids: tuple[Identifier, ...] = Field(default=(), max_length=128)
    queue_rank: int | None = Field(default=None, strict=True, ge=1)
    is_head: bool = False


class MergeQueuePage(Contract):
    items: tuple[MergeQueueEntry, ...] = Field(default=(), max_length=128)
    next_cursor: int | None = None
    has_more: bool = False
    total: int = Field(default=0, strict=True, ge=0)


class TaskMergeQueueView(Contract):
    entries: tuple[MergeQueueEntry, ...] = Field(max_length=128)
    candidates: tuple[CandidateSnapshot, ...] = Field(max_length=128)
    selected_report_id: Identifier | None = None
    selected_build_operation_id: Identifier | None = None
    has_more_entries: bool = False
    has_more_candidates: bool = False
