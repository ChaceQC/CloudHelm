"""故障关联的代码修复、上线和回合并进度。"""

from typing import Literal

from packages.contracts.p0.decision_common import Contract, Identifier
from packages.contracts.p0.engineering_contracts import UtcTimestamp
from packages.contracts.p0.task_control_contracts import TaskState
from packages.contracts.p1.workspace_git import GitObjectId
from packages.contracts.p2.merge_queue import MergeQueueState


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
