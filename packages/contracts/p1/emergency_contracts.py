"""P4 隔离演练的恢复计划与交还消息。P0 的生产应急开关仍为关闭。"""

from typing import Literal

from pydantic import Field, model_validator

from packages.contracts.p0.decision_common import Contract, Digest, Identifier, Revision
from packages.contracts.p0.emergency_contracts import MaintenanceGate, MaintenanceHandback
from packages.contracts.p0.engineering_contracts import EngineeringRef, UtcTimestamp, expect_kind
from packages.contracts.p1.delivery_records import EnvironmentState
from packages.contracts.p1.project_descriptor import ServiceKey


class RecoveryAction(Contract):
    action: Literal["controlled_restart", "restore_compatible_artifact"]
    service: ServiceKey
    source_operation_id: Identifier | None = None

    @model_validator(mode="after")
    def source(self):
        if (self.action == "restore_compatible_artifact") != (self.source_operation_id is not None):
            raise ValueError("emergency_source_operation_invalid")
        return self


class RecoveryPlan(RecoveryAction):
    maintenance_id: Identifier
    binding_id: Identifier
    original_operation_id: Identifier
    original_plan_digest: Digest
    recovery_operation_id: Identifier
    source_plan_digest: Digest | None = None
    before: EnvironmentState
    expires_at: UtcTimestamp

    @model_validator(mode="after")
    def identities(self):
        if (self.recovery_operation_id == self.original_operation_id
                or (self.source_plan_digest is None) != (self.source_operation_id is None)
                or self.before.unregistered_resources):
            raise ValueError("emergency_plan_invalid")
        return self


class EmergencyReport(Contract):
    gate: MaintenanceGate
    target_id: Identifier
    generation: Revision = Field(ge=1)
    original_plan_digest: Digest
    original_status: Literal["stopped", "succeeded"]
    closed_grant_ids: tuple[Identifier, ...] = Field(default=(), max_length=16 * 65)
    plan: RecoveryPlan
    plan_digest: Digest
    outcome: Literal["succeeded", "failed_known", "unknown"]
    state: EnvironmentState
    observed_at: UtcTimestamp

    @model_validator(mode="after")
    def binding(self):
        from modules.delivery.release_recipe import delivery_digest

        if (self.plan_digest != delivery_digest(self.plan)
                or self.plan.original_plan_digest != self.original_plan_digest
                or self.plan.maintenance_id != self.gate.maintenance_id
                or self.plan.original_operation_id != self.gate.original_operation_id
                or self.plan.recovery_operation_id != self.gate.recovery_operation_id
                or self.gate.resource_scope != (self.plan.binding_id, self.gate.installation_id)):
            raise ValueError("emergency_report_binding_invalid")
        return self


class EmergencyDecision(Contract):
    maintenance_id: Identifier
    recovery_result_digest: Digest
    resource_scope: tuple[Identifier, ...] = Field(min_length=1, max_length=32)
    expected_generation: Revision = Field(ge=1)
    current_hub_incarnation: Identifier
    hub_confirmation_ref: EngineeringRef
    reconciliation_ref: EngineeringRef
    unknown_conflicts: int = Field(strict=True, ge=0, le=0)
    environment_revision: Revision

    @model_validator(mode="after")
    def confirmations(self):
        expect_kind(self.hub_confirmation_ref, "approval")
        expect_kind(self.reconciliation_ref, "evidence")
        return self


class EmergencyReceipt(Contract):
    handback: MaintenanceHandback
    environment_revision: Revision
    unlocked_at: UtcTimestamp
