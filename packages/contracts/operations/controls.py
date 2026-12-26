"""故障修复的独立额度和审批记录。"""

from typing import Annotated, Literal

from pydantic import Field, StringConstraints, field_validator

from packages.contracts.common.primitives import Contract, Identifier
from packages.contracts.common.references import UtcTimestamp
from packages.contracts.tasks.requests import TaskBudget


class EmergencyBudgetRequest(TaskBudget):
    task_id: Identifier
    expires_at: UtcTimestamp
    reason: str = Field(min_length=1, max_length=512)

    @field_validator("amount")
    @classmethod
    def positive_amount(cls, value: str) -> str:
        if value == "0":
            raise ValueError("emergency_budget_amount_required")
        return value

    @field_validator("reason")
    @classmethod
    def require_reason(cls, value: str) -> str:
        if not value.strip() or "\x00" in value:
            raise ValueError("emergency_budget_reason_required")
        return value.strip()


class EmergencyBudgetDecision(Contract):
    decision: Literal["approved", "rejected"]


class EmergencyBudget(EmergencyBudgetRequest):
    budget_id: Identifier
    incident_id: Identifier
    command_id: Identifier
    requested_by: Identifier
    created_at: UtcTimestamp
    status: Literal["pending", "approved", "rejected", "expired"]
    decision_command_id: Identifier | None
    decided_by: Identifier | None
    decided_at: UtcTimestamp | None
    effective_budget_cost: str
    remaining_budget: str
    unknown_request_count: int
    unknown_reserved_cost: str
    known_calculated_cost: str | None
    known_billed_cost: str | None


class EmergencyBudgetList(Contract):
    items: tuple[EmergencyBudget, ...]
    can_request: bool
    can_approve: bool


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
