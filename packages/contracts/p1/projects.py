"""Project default automation settings contracts."""

from typing import Annotated, Literal

from pydantic import Field, field_validator, model_validator

from packages.contracts.p0.decision_common import Contract, Identifier, Revision
from packages.contracts.p0.identity_contracts import canonical_decimal

CollaborationMode = Literal["single", "multi"]
ProjectBudgetAmount = Annotated[
    str, Field(pattern=r"^(0|[1-9][0-9]{0,15})(\.[0-9]{1,8})?$", max_length=25),
]
ProjectBudgetCurrency = Literal["USD", "CNY"]


class ProjectAutomationSettings(Contract):
    """Default automation parameters stored on a Project."""

    default_budget_amount: ProjectBudgetAmount = "10"
    default_budget_currency: ProjectBudgetCurrency = "USD"
    default_collaboration_mode: CollaborationMode = "single"
    max_auto_continue_rounds: int = Field(default=8, strict=True, ge=0, le=32)
    max_auto_rework_attempts: int = Field(default=3, strict=True, ge=0, le=16)
    incident_investigation_budget_amount: ProjectBudgetAmount = "2"
    default_deployment_binding_ids: tuple[Identifier, ...] = Field(default=(), max_length=32)

    @field_validator("default_budget_amount", "incident_investigation_budget_amount")
    @classmethod
    def normalize_amount(cls, value: str) -> str:
        return canonical_decimal(value)

    @model_validator(mode="after")
    def distinct_bindings(self) -> "ProjectAutomationSettings":
        if len(set(self.default_deployment_binding_ids)) != len(self.default_deployment_binding_ids):
            raise ValueError("duplicate_deployment_binding_ids")
        return self


class ProjectAutomationSettingsView(Contract):
    project_id: Identifier
    project_revision: Revision
    automation: ProjectAutomationSettings


class UpdateProjectAutomationRequest(Contract):
    expected_project_revision: Revision
    automation: ProjectAutomationSettings
