"""Bounded Task query and durable command results for the P1 API."""

from typing import Literal

from pydantic import Field, model_validator

from packages.contracts.common.primitives import Contract, Identifier, Revision
from packages.contracts.common.references import EngineeringRef, expect_kind
from packages.contracts.integration.composition import CompositionView
from packages.contracts.projects.settings import CollaborationMode
from packages.contracts.tasks.control import CancellationIntent, TaskState
from packages.contracts.tasks.requests import TaskDeclaration
from packages.contracts.tasks.work_plan import (
    Assignment,
    ConsolidatePlanRequest,
    RequirementChange,
    TransferPathRequest,
)

WorkItemState = Literal[
    "pending", "ready", "running", "blocked", "submitted", "accepted", "failed", "cancelled",
]
TaskStage = Literal[
    "starting",
    "planning",
    "developing",
    "composing",
    "verifying",
    "merging",
    "completing",
    "preparing_release",
    "needs_attention",
    "done",
]
TaskAttentionKind = Literal[
    "paused",
    "cancelling",
    "failed",
    "human_decision",
    "human_handoff",
    "human_test",
    "budget_exhausted",
    "rework_limit",
    "merge_conflict",
    "input_review",
    "operation_unknown",
    "blocked",
]


class TaskAttention(Contract):
    """Readable explanation when automatic progress stops or waits for a user decision."""

    kind: TaskAttentionKind
    code: Identifier
    summary: str = Field(min_length=1, max_length=512)
    next_action: str = Field(min_length=1, max_length=512)


class TaskBlocker(Contract):
    code: Identifier
    object_kind: Identifier = "task"
    object_id: Identifier | None = None
    environment_id: Identifier | None = None


class WorkItemView(Contract):
    work_item_id: Identifier
    revision: Revision
    state: WorkItemState
    required: bool
    goal: str = Field(min_length=1, max_length=4096)
    blocked_reason: Identifier | None = None
    accepted_input_set_ref: EngineeringRef | None = None
    owner_session_id: Identifier | None
    assignment: Assignment | None
    waiting_for: tuple[Identifier, ...]
    submitted_candidate_id: Identifier | None
    dependency_candidates: dict[str, Identifier]


class TaskView(Contract):
    task_id: Identifier
    project_id: Identifier
    delivery_id: Identifier | None
    state: TaskState
    version: Revision
    control_revision: Revision
    input_validity_revision: Revision
    declaration: TaskDeclaration
    latest_requirement_change: RequirementChange | None = None
    latest_composition: CompositionView | None = None
    cancellation: CancellationIntent | None = None
    completion_report_id: Identifier | None = None
    input_status: Literal["valid", "needs_review", "superseded"]
    ordinary_progress_closed: bool
    collaboration_mode: CollaborationMode = "single"
    stage: TaskStage = "starting"
    attention: TaskAttention | None = None
    work_items: tuple[WorkItemView, ...] = Field(default=(), max_length=128)
    blockers: tuple[TaskBlocker, ...] = Field(default=(), max_length=128)


class TaskCommandResult(Contract):
    """Persist exactly this result; replays do not replace it with a newer Task view."""

    command_id: Identifier
    task_id: Identifier
    outcome: Literal[
        "created", "started", "paused", "resumed", "completed", "cancellation_requested", "cancelled", "deleted",
        "already_completed", "already_cancelled", "reconciled", "rejected", "blocked",
        "input_invalidated", "impact_archived", "write_intent_registered",
        "reconciliation_requested", "input_bound", "work_item_accepted", "planned", "ready",
        "proposal_resolved",
    ]
    code: Identifier
    state: TaskState
    version: Revision
    control_revision: Revision
    input_validity_revision: Revision
    completion_report_id: Identifier | None = None
    original_command_id: Identifier | None = None
    workflow_id: Identifier | None = None
    control_purpose: Literal["completion", "cancellation", "pause"] | None = None
    operation_id: Identifier | None = None
    blockers: tuple[TaskBlocker, ...] = Field(default=(), max_length=128)


class TaskCreateRejection(Contract):
    """A rejected declaration has no Task identity, state or business version."""

    command_id: Identifier
    project_id: Identifier
    outcome: Literal["rejected"] = "rejected"
    code: Identifier
    blockers: tuple[TaskBlocker, ...] = Field(default=(), max_length=128)


class TaskHttpResult(Contract):
    status_code: Literal[200, 201, 202, 403, 404, 409, 422]
    body: TaskCommandResult | TaskCreateRejection


class BindInitialTaskInputRequest(Contract):
    """Bind existing registered inputs; this grants no workspace or execution access."""

    expected_version: Revision
    expected_control_revision: Revision
    expected_input_validity_revision: Revision
    input_set_ref: EngineeringRef

    @model_validator(mode="after")
    def check_input_set(self):
        expect_kind(self.input_set_ref, "input_set")
        return self


class InvalidateTaskInputRequest(Contract):
    expected_version: Revision
    expected_control_revision: Revision
    expected_input_validity_revision: Revision
    change_ref: EngineeringRef
    reason: Identifier


class RegisterTaskWriteIntentRequest(Contract):
    expected_version: Revision
    expected_control_revision: Revision
    expected_input_validity_revision: Revision
    operation_ref: EngineeringRef

    @model_validator(mode="after")
    def check_operation(self):
        expect_kind(self.operation_ref, "operation")
        return self


class TaskAdvanceRequest(Contract):
    source_command_id: Identifier
    expected_version: Revision
    expected_control_revision: Revision
    expected_input_validity_revision: Revision
    purpose: Literal["initial", "completion", "cancellation", "pause"]


class TaskChangedEvent(Contract):
    result: TaskCommandResult
    path_transfer: TransferPathRequest | None = None
    consolidation: ConsolidatePlanRequest | None = None
    source_command_id: Identifier | None = None
    change_ref: EngineeringRef | None = None
    operation_ref: EngineeringRef | None = None
    reason: Identifier | None = None


class WorkItemAcceptedEvent(Contract):
    result: TaskCommandResult
    work_item_id: Identifier
    work_item_revision: Revision
    input_set_ref: EngineeringRef
    report_evidence_ref: EngineeringRef


class TaskWorkflowRecord(Contract):
    invocation: TaskAdvanceRequest
    result: TaskCommandResult
    status_code: Literal[200, 409, 422]
