"""项目负责人选择分析输入、审查差异并决定是否另建开发工作项。"""

from typing import Literal

from pydantic import Field, field_validator, model_validator

from packages.contracts.agent.deployment_agent import Path, VerifiedDeploymentHandoff
from packages.contracts.agent.model_usage import SafeIdentifier
from packages.contracts.agent.sessions import ReadonlyAgentRunDetail
from packages.contracts.common.primitives import Contract, Identifier
from packages.contracts.common.references import EngineeringRef, UtcTimestamp, expect_kind
from packages.contracts.tasks.requests import ProjectDevelopment, TaskBudget
from packages.contracts.workspaces.git import workspace_path

Decision = Literal["record_source", "create_work_item"]


class AnalyzeDeployment(Contract):
    source_ref: EngineeringRef
    max_output_tokens: int | None = Field(default=None, strict=True, ge=1, le=1_000_000)
    binding_id: Identifier | None = None
    result_id: Identifier | None = None
    app_directory: str = "."
    reason: str = Field(max_length=1024, pattern=r"\S")
    budget: TaskBudget
    model_config_id: SafeIdentifier | None = None
    model_name: SafeIdentifier | None = None

    @field_validator("source_ref")
    @classmethod
    def check_source(cls, ref):
        expect_kind(ref, "source")
        return ref

    @field_validator("app_directory")
    @classmethod
    def check_directory(cls, value):
        return value if value == "." else workspace_path(value)


class AdoptDeployment(Contract):
    expected_source_ref: EngineeringRef
    decision: Decision
    selected_paths: tuple[Path, ...] = Field(default=(), max_length=16)
    development: ProjectDevelopment | None = None

    @model_validator(mode="after")
    def check_selection(self):
        create = self.decision == "create_work_item"
        if (create != bool(self.selected_paths) or create != (self.development is not None)
                or len(set(self.selected_paths)) != len(self.selected_paths)):
            raise ValueError("deployment_selection_invalid")
        return self


class DeploymentAdoption(Contract):
    adoption_id: Identifier
    analysis_id: Identifier
    decision: Decision
    selected_paths: tuple[str, ...]
    task_id: Identifier | None
    work_item_id: Identifier | None


class AnalysisStarted(Contract):
    analysis_id: Identifier
    run_id: Identifier
    binding_id: Identifier | None = None
    result_id: Identifier | None = None


class AnalysisSummary(AnalysisStarted):
    source_ref: EngineeringRef
    app_directory: str
    reason: str
    created_at: UtcTimestamp
    state: str
    cancel_requested_at: UtcTimestamp | None


class AnalysisList(Contract):
    items: tuple[AnalysisSummary, ...]
    sources: tuple[EngineeringRef, ...]


class AnalysisDetail(AnalysisSummary):
    run: ReadonlyAgentRunDetail
    handoff: VerifiedDeploymentHandoff | None
    adoption: DeploymentAdoption | None
    budget: TaskBudget
