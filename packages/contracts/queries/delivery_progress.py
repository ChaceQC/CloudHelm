"""单次交付的进度、可执行的下一步动作和相关故障修复记录。"""

from typing import Annotated, Literal

from pydantic import Field, StrictBool

from packages.contracts.common.primitives import Contract, Identifier, Revision
from packages.contracts.common.references import UtcTimestamp
from packages.contracts.deployments.records import DeploymentStatus
from packages.contracts.integration.merge_queue import MergeQueueState
from packages.contracts.integration.product_checks import CandidateConfiguration
from packages.contracts.projects.settings import DeliveryPolicy
from packages.contracts.tasks.control import TaskState
from packages.contracts.tasks.requests import TaskWorkflowPolicy, TaskWorkflowStage


class DeliveryStep(Contract):
    kind: Literal[
        "task", "agent_run", "autopilot", "merge", "git_push", "build",
        "final_check", "release_check", "release", "deployment_plan",
        "deployment", "monitoring",
    ]
    object_id: Identifier
    state: Identifier
    action: Identifier | None = None
    reason_code: Identifier | None = None
    resume_by: str | None = None


class DeliveryActionHint(Contract):
    action: Literal[
        "pause_task", "resume_task", "cancel_task", "cancel_deployment",
        "approve_plan", "fill_config", "submit_human_test",
        "open_handoff", "inspect_operation", "open_incident",
    ]
    label: Annotated[str, Field(min_length=1, max_length=80)]
    target_id: Identifier
    binding_id: Identifier | None = None
    release_id: Identifier | None = None
    allowed: StrictBool = True
    reason_code: Identifier | None = None


class DeliveryDeployment(Contract):
    binding_id: Identifier
    environment_id: Identifier | None = None
    todo_id: Identifier | None = None
    plan_id: Identifier | None = None
    operation_id: Identifier | None = None
    state: DeploymentStatus | Literal["cancel_requested", "stopped", "config_needed", "rejected"] | None = None
    last_completed_at: UtcTimestamp | None = None
    reason_code: Identifier | None = None
    resume_by: str | None = None
    monitoring_status: Literal["disabled", "pending_first_sample", "passed", "failed", "gap"] | None = None
    monitoring_reason: str | None = None
    required_probes: int = Field(default=0, strict=True, ge=0)
    passed_probes: int = Field(default=0, strict=True, ge=0)


class DeliveryRelation(Contract):
    binding_id: Identifier
    release_id: Identifier
    plan_id: Identifier | None
    incident_id: Identifier | None
    incident_state: Identifier | None = None
    remediation_status: Identifier | None = None
    restart_operation_id: Identifier | None = None
    rollback_plan_id: Identifier | None = None
    repair_task_id: Identifier | None
    repair_delivery_id: Identifier | None


class DeliveryProgress(Contract):
    project_id: Identifier
    delivery_id: Identifier
    origin: Literal["requirement", "adoption", "deployment_rework", "incident_repair", "source_revision", "release"]
    source_id: Identifier
    source_revision_id: Identifier | None = None
    source_commit: Identifier
    target_branch: str
    project_revision: Revision
    policy: DeliveryPolicy
    workflow: TaskWorkflowPolicy | None = None
    workflow_stages: tuple[TaskWorkflowStage, ...] = Field(default=(), max_length=8)
    binding_ids: tuple[Identifier, ...]
    parent_delivery_id: Identifier | None = None
    incident_id: Identifier | None = None
    source_deployment_id: Identifier | None = None
    human_test_session_id: Identifier | None = None
    source_push_operation_id: Identifier | None = None
    task_id: Identifier | None = None
    task_state: TaskState | None = None
    completion_report_id: Identifier | None
    merge_entry_id: Identifier | None
    merge_state: MergeQueueState | None
    build_operation_id: Identifier | None
    build_step: DeliveryStep | None = None
    configuration: CandidateConfiguration | None
    final_check: DeliveryStep | None
    release_check: DeliveryStep | None
    release_id: Identifier | None
    release_valid: StrictBool | None = None
    release_invalid_reasons: tuple[Identifier, ...] = Field(default=(), max_length=32)
    deployments: tuple[DeliveryDeployment, ...]
    related: tuple[DeliveryRelation, ...]
    actions: tuple[DeliveryActionHint, ...] = Field(default=(), max_length=32)
    last_completed: DeliveryStep | None
    current: DeliveryStep | None
    final_result: DeliveryStep | None
