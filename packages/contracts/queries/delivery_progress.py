"""单次交付的进度和相关故障、修复记录。"""

from typing import Literal

from pydantic import Field

from packages.contracts.common.primitives import Contract, Identifier, Revision
from packages.contracts.common.references import UtcTimestamp
from packages.contracts.deployments.records import DeploymentMonitoringObservationView, DeploymentStatus
from packages.contracts.integration.merge_queue import MergeQueueState
from packages.contracts.integration.product_checks import CandidateConfiguration
from packages.contracts.projects.settings import DeliveryPolicy
from packages.contracts.tasks.control import TaskState


class DeliveryStep(Contract):
    kind: Literal["task", "agent_run", "autopilot", "merge", "git_push", "final_check", "release_check", "release", "deployment_plan",
                  "deployment", "monitoring"]
    object_id: Identifier
    state: Identifier
    action: Identifier | None = None
    reason_code: Identifier | None = None
    resume_by: str | None = None


class DeliveryDeployment(Contract):
    binding_id: Identifier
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
    binding_ids: tuple[Identifier, ...]
    task_id: Identifier | None = None
    task_state: TaskState | None = None
    completion_report_id: Identifier | None
    merge_entry_id: Identifier | None
    merge_state: MergeQueueState | None
    build_operation_id: Identifier | None
    configuration: CandidateConfiguration | None
    final_check: DeliveryStep | None
    release_check: DeliveryStep | None
    release_id: Identifier | None
    deployments: tuple[DeliveryDeployment, ...]
    related: tuple[DeliveryRelation, ...]
    last_completed: DeliveryStep | None
    current: DeliveryStep | None
    final_result: DeliveryStep | None
