"""紧急排序只适用于已从故障建立的修复任务。"""

from typing import Literal

from pydantic import Field, StringConstraints
from typing import Annotated

from packages.contracts.p0.decision_common import Contract, Identifier
from packages.contracts.p0.engineering_contracts import UtcTimestamp


class PriorityApproval(Contract):
    task_id: Identifier
    reason: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=320)]
    minutes: int = Field(strict=True, ge=1, le=30)


class EmergencyPriority(PriorityApproval):
    incident_id: Identifier
    command_id: Identifier
    approved_by: Identifier
    approved_at: UtcTimestamp
    expires_at: UtcTimestamp
    permission_revision: int


class HeavyOccupant(Contract):
    pool_id: Identifier
    task_id: Identifier | None
    operation_id: Identifier | None
    state: str
    expires_at: UtcTimestamp
    option: Literal["request_stop", "wait", "reconcile"]


class PriorityOverview(Contract):
    approval: EmergencyPriority | None
    active: bool
    queue_head_task_id: Identifier | None
    queue_head_state: str | None
    waiting_for_review: bool
    occupants: tuple[HeavyOccupant, ...]
    last_decision: Literal["emergency", "normal_after_limit"] | None
