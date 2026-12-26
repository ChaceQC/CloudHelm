"""Disabled P0 emergency profile and explicit maintenance handback shapes."""

from typing import Annotated, Literal

from pydantic import Field, model_validator

from packages.contracts.common.primitives import Contract, Digest, Identifier, Revision, delivery_digest
from packages.contracts.common.references import EngineeringRef, UtcTimestamp, expect_kind
from packages.contracts.deployments.records import EnvironmentState
from packages.contracts.projects.descriptor import ServiceKey

MAINTENANCE_APPROVE_SCHEMA = "maintenance-approve-r1"


class EmergencyAccessProfile(Contract):
    profile_id: Identifier
    revision: Revision
    enabled: bool = False
    installation_id: Identifier
    executor_instance: Identifier
    owner_user_id: Identifier
    local_admin_identity: Identifier
    local_admin_uid: Annotated[int, Field(strict=True, ge=0, le=4294967294)]
    authentication: Literal["so-peercred-and-ed25519-challenge-r1"]
    authentication_material_ref: EngineeringRef
    resource_scope: tuple[Identifier, ...] = Field(min_length=1, max_length=32)
    allowed_actions: tuple[Literal["controlled_restart", "restore_compatible_artifact"], ...] = Field(
        min_length=1, max_length=2,
    )
    policy_ref: EngineeringRef
    valid_from: UtcTimestamp
    valid_until: UtcTimestamp
    max_execution_seconds: Annotated[int, Field(strict=True, ge=1, le=900)]

    @model_validator(mode="after")
    def check_profile(self):
        expect_kind(self.authentication_material_ref, "secret_version")
        expect_kind(self.policy_ref, "policy")
        ttl = (self.valid_until - self.valid_from).total_seconds()
        if not 0 < ttl <= 86400 or self.max_execution_seconds > ttl:
            raise ValueError("EMERGENCY_VALIDITY_OUT_OF_BOUNDS")
        if len(set(self.allowed_actions)) != len(self.allowed_actions):
            raise ValueError("DUPLICATE_EMERGENCY_ACTION")
        return self


class MaintenanceGate(Contract):
    maintenance_id: Identifier
    installation_id: Identifier
    executor_instance: Identifier
    profile_id: Identifier
    profile_revision: Revision
    local_admin_identity: Identifier
    resource_scope: tuple[Identifier, ...] = Field(min_length=1, max_length=32)
    original_operation_id: Identifier
    recovery_operation_id: Identifier | None = None
    normal_admission_closed: Literal[True] = True

    @model_validator(mode="after")
    def check_recovery_identity(self):
        if self.recovery_operation_id == self.original_operation_id:
            raise ValueError("RECOVERY_REQUIRES_NEW_OPERATION")
        return self


class MaintenanceHandback(Contract):
    maintenance_id: Identifier
    recovery_result_digest: Digest
    resource_scope: tuple[Identifier, ...] = Field(min_length=1, max_length=32)
    expected_generation: Revision
    current_hub_incarnation: Identifier
    local_admin_confirmation_ref: EngineeringRef
    hub_confirmation_ref: EngineeringRef
    reconciliation_ref: EngineeringRef
    unknown_conflicts: Annotated[int, Field(strict=True, ge=0, le=0)]

    @model_validator(mode="after")
    def check_confirmations(self):
        expect_kind(self.local_admin_confirmation_ref, "approval")
        expect_kind(self.hub_confirmation_ref, "approval")
        expect_kind(self.reconciliation_ref, "evidence")
        if self.local_admin_confirmation_ref == self.hub_confirmation_ref:
            raise ValueError("DISTINCT_HANDBACK_CONFIRMATIONS_REQUIRED")
        return self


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
