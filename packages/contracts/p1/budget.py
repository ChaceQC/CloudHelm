"""故障修复的独立额度和审批记录。"""

from typing import Literal

from pydantic import Field, field_validator

from packages.contracts.p0.decision_common import Contract, Identifier
from packages.contracts.p0.engineering_contracts import UtcTimestamp
from packages.contracts.p1.task_requests import TaskBudget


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
