"""Project default automation settings contracts."""

from typing import Annotated, Literal

from pydantic import Field, StrictBool, field_validator, model_validator

from packages.contracts.p0.decision_common import Contract, Identifier, Revision
from packages.contracts.p0.identity_contracts import canonical_decimal
from packages.contracts.p0.resource_contracts import ResourceVector
from packages.contracts.p2.web_tools import validate_public_domain

CollaborationMode = Literal["single", "multi"]
ProjectBudgetAmount = Annotated[
    str, Field(pattern=r"^(0|[1-9][0-9]{0,15})(\.[0-9]{1,8})?$", max_length=25),
]
ProjectBudgetCurrency = Literal["USD", "CNY"]


class DeliveryPolicy(Contract):
    target_branch: str | None = Field(default=None, max_length=200)
    default_resources: ResourceVector | None = None
    acceptance: Literal["project", "required"] = "project"
    release: Literal["manual", "after_acceptance", "after_push"] = "after_acceptance"
    auto_deploy: StrictBool = False
    monitoring: Literal["disabled", "environment"] = "disabled"
    incident_actions: tuple[Literal["investigate", "restart", "rollback", "repair"], ...] = Field(
        default=("investigate",), max_length=4,
    )

    @field_validator("default_resources")
    @classmethod
    def deployment_limits(cls, limits: ResourceVector | None) -> ResourceVector | None:
        if limits and min(limits.memory_mib, limits.cpu_millicores, limits.disk_bytes, limits.pids) <= 0:
            raise ValueError("deployment_resource_limit_required")
        return limits

    @field_validator("target_branch")
    @classmethod
    def branch(cls, value: str | None) -> str | None:
        from packages.contracts.p1.source_requests import normalize_target_branch

        return normalize_target_branch(value) if value is not None else None


class ProjectAutomationSettings(Contract):
    """Default automation parameters stored on a Project."""

    default_budget_amount: ProjectBudgetAmount = "10"
    default_budget_currency: ProjectBudgetCurrency = "USD"
    default_collaboration_mode: CollaborationMode = "single"
    max_auto_continue_rounds: int = Field(default=8, strict=True, ge=0, le=32)
    max_auto_rework_attempts: int = Field(default=3, strict=True, ge=0, le=16)
    incident_investigation_budget_amount: ProjectBudgetAmount = "2"
    default_deployment_binding_ids: tuple[Identifier, ...] = Field(default=(), max_length=32)
    delivery_policy: DeliveryPolicy = DeliveryPolicy()
    web_access_enabled: StrictBool = False
    web_allowed_domains: tuple[str, ...] = Field(default=(), max_length=32)
    default_human_test: Literal["disabled", "required"] = "disabled"
    default_human_test_skip_allowed: StrictBool = False

    @field_validator("default_budget_amount", "incident_investigation_budget_amount")
    @classmethod
    def normalize_amount(cls, value: str) -> str:
        return canonical_decimal(value)

    @field_validator("web_allowed_domains")
    @classmethod
    def normalize_web_domains(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        normalized: list[str] = []
        for item in value:
            domain = validate_public_domain(item)
            if domain not in normalized:
                normalized.append(domain)
        return tuple(normalized)

    @model_validator(mode="after")
    def distinct_bindings(self) -> "ProjectAutomationSettings":
        if len(set(self.default_deployment_binding_ids)) != len(self.default_deployment_binding_ids):
            raise ValueError("duplicate_deployment_binding_ids")
        return self

    @model_validator(mode="after")
    def check_human_test_policy(self) -> "ProjectAutomationSettings":
        if self.default_human_test == "disabled" and self.default_human_test_skip_allowed:
            raise ValueError("human_test_skip_requires_required")
        return self


class ProjectAutomationSettingsView(Contract):
    project_id: Identifier
    project_revision: Revision
    automation: ProjectAutomationSettings


class UpdateProjectAutomationRequest(Contract):
    expected_project_revision: Revision
    automation: ProjectAutomationSettings
