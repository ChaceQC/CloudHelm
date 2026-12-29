"""项目级列表分页查询契约，覆盖任务、发布、部署计划、故障与交付记录。"""

from typing import Annotated, Literal

from pydantic import Field, StrictBool

from packages.contracts.common.primitives import Contract, Digest, Identifier, Revision
from packages.contracts.common.references import UtcTimestamp
from packages.contracts.deployments.records import DeploymentStatus
from packages.contracts.operations.incidents import Incident
from packages.contracts.queries.sync import CursorToken
from packages.contracts.releases.validations import ReleaseSourceKind
from packages.contracts.tasks.control import CancellationIntent, TaskState
from packages.contracts.tasks.requests import TaskWorkflowPolicy, TaskWorkflowStage
from packages.contracts.tasks.results import TaskAttention, TaskStage

TaskInputStatus = Literal["valid", "needs_review", "superseded"]


class TaskSummaryItem(Contract):
    task_id: Identifier
    project_id: Identifier
    title: Annotated[str, Field(max_length=160)]
    pinned: StrictBool = False
    pinned_at: UtcTimestamp | None = None
    state: TaskState
    version: Revision
    control_revision: Revision
    input_validity_revision: Revision
    input_status: TaskInputStatus
    ordinary_progress_closed: StrictBool = False
    delivery_id: Identifier | None = None
    source_id: Identifier | None = None
    source_branch: Annotated[str, Field(max_length=255)] | None = None
    target_branch: Annotated[str, Field(max_length=255)] | None = None
    stage: TaskStage | None = None
    attention: TaskAttention | None = None
    workflow: TaskWorkflowPolicy = Field(default_factory=TaskWorkflowPolicy)
    workflow_stages: tuple[TaskWorkflowStage, ...] = Field(default=(), max_length=8)
    cancellation: CancellationIntent | None = None
    work_item_count: int = Field(default=0, strict=True, ge=0)
    subagent_count: int = Field(default=0, strict=True, ge=0)
    active_subagent_count: int = Field(default=0, strict=True, ge=0)
    changed_files_count: int = Field(default=0, strict=True, ge=0)
    lines_added: int = Field(default=0, strict=True, ge=0)
    lines_removed: int = Field(default=0, strict=True, ge=0)
    created_at: UtcTimestamp
    updated_at: UtcTimestamp


class TaskPage(Contract):
    items: tuple[TaskSummaryItem, ...] = Field(default=(), max_length=100)
    next_cursor: CursorToken | None = None
    total_count: int = Field(default=0, strict=True, ge=0)


class ReleaseSummaryItem(Contract):
    release_id: Identifier
    object_id: Identifier
    digest: Digest
    created_at: UtcTimestamp
    sequence_number: Annotated[int, Field(strict=True, ge=1)]
    source_kind: ReleaseSourceKind = "task_merge"
    source_revision_id: Identifier | None = None
    task_id: Identifier | None = None
    task_title: Annotated[str, Field(max_length=160)] | None = None
    change_summary: Annotated[str, Field(max_length=512)] | None = None
    delivery_id: Identifier | None = None
    latest_delivery_id: Identifier | None = None
    commit_sha: Identifier | None = None
    target_branch: Annotated[str, Field(max_length=255)] | None = None
    service_names: tuple[Annotated[str, Field(min_length=1, max_length=160)], ...] = Field(default=(), max_length=32)
    validation_operation_id: Identifier | None = None
    build_operation_id: Identifier | None = None
    valid: StrictBool = True
    invalid_reasons: tuple[Identifier, ...] = Field(default=(), max_length=32)
    revoked_at: UtcTimestamp | None = None
    revoked_reason: Identifier | None = None


class ReleasePage(Contract):
    items: tuple[ReleaseSummaryItem, ...] = Field(default=(), max_length=100)
    next_cursor: CursorToken | None = None
    total_count: int = Field(default=0, strict=True, ge=0)


class DeploymentPlanSummary(Contract):
    plan_id: Identifier
    object_id: Identifier
    digest: Digest
    binding_id: Identifier
    environment_id: Identifier | None = None
    target_id: Identifier | None = None
    release_id: Identifier
    delivery_id: Identifier | None = None
    config_revision_id: Identifier
    operation_id: Identifier | None = None
    status: DeploymentStatus
    cancellation_status: Literal["cancel_requested", "stopped"] | None = None
    approved: StrictBool = False
    approval_source: Literal["manual", "preauthorization"] | None = None
    preauthorization_revision: Revision | None = None
    reason_code: Identifier | None = None
    task_title: Annotated[str, Field(max_length=160)] | None = None
    created_at: UtcTimestamp


class DeploymentPlanPage(Contract):
    items: tuple[DeploymentPlanSummary, ...] = Field(default=(), max_length=100)
    next_cursor: CursorToken | None = None
    total_count: int = Field(default=0, strict=True, ge=0)


class IncidentPage(Contract):
    items: tuple[Incident, ...] = Field(default=(), max_length=100)
    next_cursor: CursorToken | None = None
    total_count: int = Field(default=0, strict=True, ge=0)
    can_manage: StrictBool
    can_respond: StrictBool
    can_request: StrictBool
    can_approve: StrictBool
    channels_configured: StrictBool


class DeliverySummaryItem(Contract):
    delivery_id: Identifier
    project_id: Identifier
    origin: Literal["requirement", "adoption", "deployment_rework", "incident_repair", "source_revision", "release"]
    source_revision_id: Identifier | None = None
    source_commit: Identifier
    target_branch: Annotated[str, Field(max_length=255)]
    task_id: Identifier | None = None
    release_id: Identifier | None = None
    incident_id: Identifier | None = None
    parent_delivery_id: Identifier | None = None
    binding_ids: tuple[Identifier, ...] = Field(default=(), max_length=32)
    current_kind: Identifier | None = None
    current_state: Identifier | None = None
    reason_code: Identifier | None = None
    workflow: TaskWorkflowPolicy | None = None
    workflow_stages: tuple[TaskWorkflowStage, ...] = Field(default=(), max_length=8)
    created_at: UtcTimestamp


class DeliveryPage(Contract):
    items: tuple[DeliverySummaryItem, ...] = Field(default=(), max_length=100)
    next_cursor: CursorToken | None = None
    total_count: int = Field(default=0, strict=True, ge=0)
