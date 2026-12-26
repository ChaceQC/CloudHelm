"""故障处置记录与自动处置状态视图契约。"""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from packages.contracts.common.primitives import Contract, Identifier, Revision
from packages.contracts.common.references import UtcTimestamp
from packages.contracts.projects.descriptor import ServiceKey

IncidentResponseKind = Literal["investigation", "restart", "rollback", "restore", "repair", "backmerge"]
IncidentResponseOrigin = Literal["manual", "automatic"]
IncidentResponseTargetKind = Literal[
    "agent_run", "restart_operation", "deployment_plan", "restore_operation", "task",
]
IncidentRemediationStatus = Literal[
    "active", "waiting_action", "waiting_observation", "waiting_human", "stopped", "recovered",
]


class IncidentResponseItem(Contract):
    """单条故障处置记录，实时状态由负责模块查询填充。"""

    response_id: Identifier
    incident_id: Identifier
    project_id: Identifier
    binding_id: Identifier
    kind: IncidentResponseKind
    origin: IncidentResponseOrigin = "manual"
    target_kind: IncidentResponseTargetKind
    target_id: Identifier
    observation_id: Identifier | None = None
    observed_at: UtcTimestamp | None = None
    environment_revision: Revision | None = None
    release_id: Identifier | None = None
    target_services: tuple[ServiceKey, ...] = Field(default=(), max_length=16)
    delivery_id: Identifier | None = None
    created_by: Identifier | None = None
    created_by_display_name: str | None = Field(default=None, max_length=160)
    command_id: Identifier | None = None
    created_at: UtcTimestamp
    live_status: str = Field(default="unknown", max_length=64)
    live_detail: str | None = Field(default=None, max_length=512)
    summary: str | None = Field(default=None, max_length=512)
    finished_at: UtcTimestamp | None = None


class IncidentResponseList(Contract):
    """故障关联的处置动作列表。"""

    incident_id: Identifier
    items: tuple[IncidentResponseItem, ...] = Field(default=(), max_length=256)


class IncidentRemediationStateView(Contract):
    """故障自动处置当前的推进计数、预算消耗与等待状态。"""

    incident_id: Identifier
    status: IncidentRemediationStatus
    investigate_count: int = Field(default=0, strict=True, ge=0)
    restart_count: int = Field(default=0, strict=True, ge=0)
    rollback_count: int = Field(default=0, strict=True, ge=0)
    repair_count: int = Field(default=0, strict=True, ge=0)
    rework_attempts_used: int = Field(default=0, strict=True, ge=0)
    rework_attempts_limit: int = Field(default=0, strict=True, ge=0)
    repair_budget_amount: str | None = Field(default=None, max_length=25)
    repair_budget_currency: Literal["USD", "CNY"] | None = None
    repair_budget_spent: str = Field(default="0", max_length=25)
    stop_reason: str | None = Field(default=None, max_length=160)
    pending_todo_kind: str | None = Field(default=None, max_length=64)
    pending_target_id: Identifier | None = None
    last_action_kind: IncidentResponseKind | None = None
    last_response_id: Identifier | None = None
    updated_at: UtcTimestamp
