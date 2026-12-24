"""故障修复契约：兼容有库与无库项目、任意服务名与崩溃停机现场。"""

from pydantic import Field

from packages.contracts.p0.decision_common import Contract, Identifier, Revision
from packages.contracts.p0.engineering_contracts import UtcTimestamp
from packages.contracts.p1.delivery_records import DatabaseRevisionId, ObservedService
from packages.contracts.p1.projects import CollaborationMode
from packages.contracts.p1.task_requests import TaskBudget
from packages.contracts.p1.workspace_git import GitObjectId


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
    original_task_id: Identifier
    build_operation_id: Identifier
    repository_id: Identifier
    source_commit: GitObjectId


class RequestRepair(Contract):
    observation_id: Identifier
    acceptance_criteria: str = Field(min_length=1, max_length=2048, pattern=r"\S")


class QuickRepairRequest(Contract):
    observation_id: Identifier | None = None
    acceptance_criteria: str | None = Field(default=None, min_length=1, max_length=2048, pattern=r"\S")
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
