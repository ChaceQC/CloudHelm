"""Public Task declarations and command inputs; trusted facts are never API inputs."""

from typing import Annotated, Literal

from pydantic import Field, field_validator, model_validator

from packages.contracts.common.primitives import Contract, Identifier, Revision
from packages.contracts.common.references import EngineeringRef, expect_kind
from packages.contracts.identity.auth import canonical_decimal
from packages.contracts.projects.settings import CollaborationMode
from packages.contracts.projects.sources import normalize_target_branch
from packages.contracts.tasks.facts import WritableGlob

TASK_CREATE_SCHEMA = "task-create-r1"
TASK_EVENT_SCHEMA = "task-event-r1"
PublicTitle = Annotated[str, Field(min_length=1, max_length=160)]
PublicGoal = Annotated[str, Field(min_length=1, max_length=4096)]
BudgetAmount = Annotated[
    str, Field(pattern=r"^(0|[1-9][0-9]{0,15})(\.[0-9]{1,8})?$", max_length=25),
]


class TaskBudget(Contract):
    """A declared spending ceiling, not a reservation or a known actual charge."""

    amount: BudgetAmount
    currency: Literal["USD", "CNY"]

    @field_validator("amount")
    @classmethod
    def normalize_amount(cls, value: str) -> str:
        return canonical_decimal(value)


class TaskDeclaration(Contract):
    title: PublicTitle
    goal: PublicGoal
    requirement_ref: EngineeringRef
    acceptance_assets_ref: EngineeringRef
    source_ref: EngineeringRef
    source_prefix: str | None = Field(default=None, max_length=1024)
    target_branch: str | None = Field(default=None, max_length=200)
    budget: TaskBudget
    resource_scope_ref: EngineeringRef
    human_test_policy_ref: EngineeringRef

    @field_validator("target_branch")
    @classmethod
    def check_branch(cls, value):
        return normalize_target_branch(value) if value is not None else None

    @model_validator(mode="after")
    def check_references(self):
        for field, kind in (
            ("requirement_ref", "requirement"),
            ("acceptance_assets_ref", "acceptance_assets"),
            ("source_ref", "source"),
            ("resource_scope_ref", "policy"),
            ("human_test_policy_ref", "policy"),
        ):
            expect_kind(getattr(self, field), kind)
        commit = self.source_ref.revision
        if len(commit) not in {40, 64} or any(char not in "0123456789abcdef" for char in commit):
            raise ValueError("full_source_commit_required")
        if not self.title.strip() or not self.goal.strip():
            raise ValueError("task_goal_required")
        return self


class CreateTaskRequest(Contract):
    expected_project_revision: Revision
    declaration: TaskDeclaration
    collaboration_mode: CollaborationMode = "single"


class StartTaskRequest(Contract):
    expected_version: Revision
    expected_control_revision: Revision
    expected_input_validity_revision: Revision


class PauseTaskRequest(Contract):
    expected_version: Revision
    expected_control_revision: Revision
    expected_input_validity_revision: Revision


class ResumeTaskRequest(Contract):
    expected_version: Revision
    expected_control_revision: Revision
    expected_input_validity_revision: Revision


class CompleteTaskRequest(Contract):
    expected_version: Revision
    expected_control_revision: Revision
    expected_input_validity_revision: Revision


class AcceptWorkItemResultRequest(Contract):
    expected_version: Revision
    expected_control_revision: Revision
    expected_input_validity_revision: Revision
    work_item_id: Identifier
    expected_work_item_revision: Revision
    expected_candidate_id: Identifier
    report_id: Identifier | None = None
    build_operation_id: Identifier | None = None
    input_set_ref: EngineeringRef

    @model_validator(mode="after")
    def check_input_set(self):
        expect_kind(self.input_set_ref, "input_set")
        if self.report_id is None and self.build_operation_id is None:
            raise ValueError("work_item_acceptance_evidence_required")
        return self


class CancelTaskRequest(Contract):
    expected_version: Revision
    expected_control_revision: Revision
    cancel_reason: Identifier


class ReconcileTaskRequest(Contract):
    """Reinspect existing facts; this does not authorize new physical operations."""

    expected_version: Revision
    expected_control_revision: Revision
    purpose: Literal["completion", "cancellation"]


class DeleteTaskRequest(Contract):
    """Soft-delete a Task once no active Run, environment, reservation, or Release dependency remains."""

    expected_version: Revision
    expected_control_revision: Revision
    expected_input_validity_revision: Revision


TaskCommandRequest = (
    CreateTaskRequest | StartTaskRequest | PauseTaskRequest | ResumeTaskRequest | CompleteTaskRequest
    | AcceptWorkItemResultRequest | CancelTaskRequest | ReconcileTaskRequest | DeleteTaskRequest
)


class ProjectDevelopment(Contract):
    title: PublicTitle
    goal: PublicGoal
    budget: TaskBudget
    resource_policy: Literal["project-development"]
    human_test: Literal["required", "disabled"]
    skip_allowed: bool = False
    collaboration_mode: CollaborationMode = "single"


class CreateProjectTask(ProjectDevelopment):
    expected_project_revision: Revision
    source_ref: EngineeringRef
    follow_latest: bool = Field(default=False, strict=True)
    writable_globs: tuple[WritableGlob, ...] = Field(default=("**/*",), min_length=1, max_length=128)
    target_branch: str | None = Field(default=None, min_length=1, max_length=200)
