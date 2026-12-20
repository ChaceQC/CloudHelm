"""应急演练的交还审批和维护记录查询。"""

from typing import Literal

from pydantic import Field

from packages.contracts.p0.decision_common import Contract, Digest, Identifier
from packages.contracts.p1.emergency_contracts import EmergencyDecision, EmergencyReceipt, EmergencyReport


class EmergencyDecisionQuery(Contract):
    maintenance_id: Identifier


class ApproveEmergencyHandback(Contract):
    recovery_result_digest: Digest
    resource_scope: tuple[Identifier, ...] = Field(min_length=1, max_length=32)
    recheck_id: Identifier | None = None


class EmergencyMaintenanceView(Contract):
    maintenance_id: Identifier
    recheck_id: Identifier | None = None
    status: Literal["needs_reconciliation", "awaiting_hub", "awaiting_local", "handed_back"]
    recovery_result_digest: Digest
    report: EmergencyReport
    decision: EmergencyDecision | None
    receipt: EmergencyReceipt | None


class EmergencyMaintenanceList(Contract):
    items: tuple[EmergencyMaintenanceView, ...] = Field(max_length=128)
