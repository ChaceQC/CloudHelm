"""故障修复契约：兼容有库与无库项目、任意服务名与崩溃停机现场。"""

from typing import Literal

from pydantic import Field

from packages.contracts.common.primitives import Contract, Identifier, Revision
from packages.contracts.common.references import UtcTimestamp
from packages.contracts.deployments.records import DatabaseRevisionId, ObservedService
from packages.contracts.integration.merge_queue import MergeQueueState
from packages.contracts.projects.descriptor import ServiceKey
from packages.contracts.projects.settings import CollaborationMode
from packages.contracts.tasks.control import TaskState
from packages.contracts.tasks.requests import TaskBudget
from packages.contracts.workspaces.git import GitObjectId


class RepairSource(Contract):
    binding_id: Identifier
    environment_id: Identifier
    observation_id: Identifier
    observed_at: UtcTimestamp
    environment_revision: Revision
    release_id: Identifier
    config_revision_id: Identifier
    database_revision: DatabaseRevisionId | None = None
    services: dict[str, ObservedService]
    target_services: tuple[ServiceKey, ...] = Field(default=(), max_length=16)
    source_revision_id: Identifier | None = None
    build_operation_id: Identifier
    repository_id: Identifier
    source_commit: GitObjectId


class RequestRepair(Contract):
    observation_id: Identifier
    acceptance_criteria: str = Field(min_length=1, max_length=2048, pattern=r"\S")
    target_services: tuple[ServiceKey, ...] = Field(default=(), max_length=16)


class QuickRepairRequest(Contract):
    observation_id: Identifier | None = None
    acceptance_criteria: str | None = Field(default=None, min_length=1, max_length=2048, pattern=r"\S")
    target_services: tuple[ServiceKey, ...] = Field(default=(), max_length=16)
    budget: TaskBudget | None = None
    collaboration_mode: CollaborationMode | None = None


class IncidentRepair(Contract):
    command_id: Identifier
    incident_id: Identifier
    project_id: Identifier
    task_id: Identifier
    source: RepairSource
    maintenance_branch: str
    acceptance_criteria: str
    created_at: UtcTimestamp
    response_id: Identifier | None = None
    origin: Literal["manual", "automatic"] = "manual"
    delivery_id: Identifier | None = None
    created_by: Identifier | None = None


class IncidentRepairList(Contract):
    """故障关联的修复任务列表。"""

    incident_id: Identifier
    items: tuple[IncidentRepair, ...] = Field(default=(), max_length=64)


class RepairProgressItem(Contract):
    """单条修复任务及其部署与回合并进展。"""

    response_id: Identifier
    origin: Literal["manual", "automatic"] = "manual"
    repair_task_id: Identifier
    repair_state: TaskState | None = None
    maintenance_branch: str | None = None
    delivery_id: Identifier | None = None
    integrated_commit: GitObjectId | None = None
    deployed_release_id: Identifier | None = None
    deployment_id: Identifier | None = None
    deployed_at: UtcTimestamp | None = None
    backmerge_task_id: Identifier | None = None
    backmerge_state: TaskState | None = None
    backmerge_queue_state: MergeQueueState | None = None
    created_at: UtcTimestamp | None = None


class IncidentRepairProgress(Contract):
    incident_id: Identifier
    status: Literal["investigating", "observing", "resolved", "closed"]
    resolved_at: UtcTimestamp | None
    repair_task_id: Identifier | None = None
    repair_state: TaskState | None = None
    maintenance_branch: str | None = None
    integrated_commit: GitObjectId | None = None
    deployed_release_id: Identifier | None = None
    deployment_id: Identifier | None = None
    deployed_at: UtcTimestamp | None = None
    backmerge_task_id: Identifier | None = None
    backmerge_state: TaskState | None = None
    backmerge_queue_state: MergeQueueState | None = None
    items: tuple[RepairProgressItem, ...] = Field(default=(), max_length=64)
