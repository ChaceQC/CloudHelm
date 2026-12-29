"""Project-scoped inbox aggregation contracts for decision-first desktop views."""

from typing import Literal

from pydantic import Field, StrictBool

from packages.contracts.common.primitives import Contract, Digest, Identifier, Revision
from packages.contracts.common.references import UtcTimestamp
from packages.contracts.deployments.prepare import MissingConfigFileSlot, MissingParameterSlot, MissingSecretSlot
from packages.contracts.deployments.readiness import DeploymentReadiness
from packages.contracts.tasks.control import TaskState
from packages.contracts.tasks.requests import TaskWorkflowPolicy, TaskWorkflowStage
from packages.contracts.tasks.results import TaskAttention, TaskStage

INBOX_SCHEMA = "inbox-r1"


class InboxPipelineItem(Contract):
    task_id: Identifier
    delivery_id: Identifier | None = None
    title: str = Field(min_length=1, max_length=160)
    state: TaskState
    stage: TaskStage
    step_index: int = Field(strict=True, ge=1, le=6)
    step_total: int = Field(default=5, strict=True, ge=1, le=6)
    workflow: TaskWorkflowPolicy = Field(default_factory=TaskWorkflowPolicy)
    workflow_stages: tuple[TaskWorkflowStage, ...] = Field(default=(), max_length=8)
    progress_summary: str = Field(min_length=1, max_length=256)
    work_item_total: int = Field(strict=True, ge=0, le=128)
    work_item_done: int = Field(strict=True, ge=0, le=128)


class InboxPendingApproval(Contract):
    plan_id: Identifier
    plan_digest: Digest
    binding_id: Identifier
    environment_id: Identifier
    target_id: Identifier
    release_id: Identifier
    current_release_id: Identifier | None = None
    delivery_id: Identifier | None = None
    source_revision_id: Identifier | None = None
    task_id: Identifier | None = None
    task_title: str | None = Field(default=None, max_length=160)
    task_goal_summary: str | None = Field(default=None, max_length=256)
    change_summary: str = Field(min_length=1, max_length=512)
    change_highlights: tuple[str, ...] = Field(default=(), max_length=6)
    changed_paths: tuple[str, ...] = Field(default=(), max_length=32)
    source_commit: str = Field(pattern=r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
    services: tuple[Identifier, ...] = Field(default=(), max_length=16)
    has_database_migration: StrictBool
    from_database_revision: Identifier | None = None
    target_database_revision: Identifier | None = None
    start_before: UtcTimestamp
    created_at: UtcTimestamp
    readiness: DeploymentReadiness | None = None
    readiness_ready: StrictBool
    can_approve: StrictBool


class InboxConfigNeeded(Contract):
    todo_id: Identifier | None = None
    delivery_id: Identifier | None = None
    binding_id: Identifier
    environment_id: Identifier
    target_id: Identifier
    release_id: Identifier
    source_revision_id: Identifier | None = None
    task_id: Identifier | None = None
    task_title: str | None = Field(default=None, max_length=160)
    missing_resources: StrictBool = False
    missing_parameters: tuple[MissingParameterSlot, ...] = Field(default=(), max_length=64)
    missing_secret_slots: tuple[MissingSecretSlot, ...] = Field(default=(), max_length=64)
    missing_config_files: tuple[MissingConfigFileSlot, ...] = Field(default=(), max_length=64)
    summary: str = Field(min_length=1, max_length=512)
    can_manage: StrictBool


class InboxIncidentAction(Contract):
    incident_id: Identifier
    delivery_id: Identifier | None = None
    binding_id: Identifier
    environment_id: Identifier
    severity: Literal["critical", "warning"]
    status: Literal["investigating", "observing", "resolved"]
    impact: str = Field(min_length=1, max_length=512)
    opened_at: UtcTimestamp
    owner_id: Identifier | None = None
    release_id: Identifier | None = None
    services: tuple[Identifier, ...] = Field(default=(), max_length=16)
    affected_services: tuple[Identifier, ...] = Field(default=(), max_length=16)
    diagnosis_recommendation: Literal[
        "inspect_entry", "request_restart", "request_rollback", "request_repair", "inspect"
    ] | None = None
    diagnosis_summary: str = Field(min_length=1, max_length=512)
    investigation_state: Literal["queued", "running", "succeeded", "failed", "interrupted"] | None = None
    agent_summary: str | None = Field(default=None, max_length=1200)
    suggested_action: Literal["request_restart", "request_rollback", "request_repair", "close", "inspect"]
    can_quick_restart: StrictBool
    can_quick_repair: StrictBool


class InboxTaskAttention(Contract):
    task_id: Identifier
    delivery_id: Identifier | None = None
    title: str = Field(min_length=1, max_length=160)
    state: TaskState
    version: Revision = 0
    control_revision: Revision = 0
    input_validity_revision: Revision = 0
    input_status: Literal["valid", "needs_review", "superseded"] = "valid"
    attention: TaskAttention


class InboxHumanTest(Contract):
    task_id: Identifier
    delivery_id: Identifier | None = None
    title: str = Field(min_length=1, max_length=160)
    session_id: Identifier | None = None
    session_state: Literal["preparing", "awaiting_human", "testing"] | None = None
    summary: str = Field(min_length=1, max_length=512)
    next_action: str = Field(min_length=1, max_length=512)
    can_conclude: StrictBool


class InboxTruncation(Contract):
    tasks: StrictBool = False
    pending_approvals: StrictBool = False
    config_needed: StrictBool = False
    incident_actions: StrictBool = False
    human_tests: StrictBool = False


class ProjectInbox(Contract):
    schema_revision: Literal["inbox-r1"] = INBOX_SCHEMA
    project_id: Identifier
    captured_at: UtcTimestamp
    action_required_count: int = Field(strict=True, ge=0)
    truncated: StrictBool = False
    truncated_sections: InboxTruncation = Field(default_factory=InboxTruncation)
    running_pipelines: tuple[InboxPipelineItem, ...] = Field(default=(), max_length=100)
    pending_approvals: tuple[InboxPendingApproval, ...] = Field(default=(), max_length=64)
    config_needed: tuple[InboxConfigNeeded, ...] = Field(default=(), max_length=64)
    incident_actions: tuple[InboxIncidentAction, ...] = Field(default=(), max_length=64)
    task_attentions: tuple[InboxTaskAttention, ...] = Field(default=(), max_length=100)
    human_tests: tuple[InboxHumanTest, ...] = Field(default=(), max_length=64)
