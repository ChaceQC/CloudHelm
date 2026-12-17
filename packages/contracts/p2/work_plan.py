"""Developer work plans and the confirmed assignment stored on each work item."""

from typing import Annotated

from pydantic import AfterValidator, Field, model_validator

from packages.contracts.p0.decision_common import Contract, Identifier, Revision
from packages.contracts.p1.task_requests import BudgetAmount, PublicGoal
from packages.contracts.p1.workspace_git import GitObjectId, workspace_path

AssignmentKey = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_-]{0,31}$")]
NonBlankText = Annotated[str, Field(min_length=1, max_length=4096, pattern=r"\S")]
WritablePath = Annotated[str, AfterValidator(workspace_path)]


class DeveloperAssignment(Contract):
    key: AssignmentKey
    goal: PublicGoal = Field(pattern=r"\S")
    deliverable: NonBlankText
    writable_paths: tuple[WritablePath, ...] = Field(min_length=1)
    depends_on: tuple[AssignmentKey, ...] = ()
    budget_limit: BudgetAmount | None = None


class CollaborationSettings(Contract):
    reply_timeout_minutes: int = Field(default=30, strict=True, ge=1, le=525600)
    rework_limit: int = Field(default=3, strict=True, ge=2, le=128)


class WorkPlan(CollaborationSettings):
    contract: NonBlankText
    developers: tuple[DeveloperAssignment, ...] = Field(min_length=2, max_length=8)


class SetWorkPlanRequest(Contract):
    expected_version: Revision
    expected_control_revision: Revision
    expected_input_validity_revision: Revision
    plan: WorkPlan


class TransferPathRequest(Contract):
    expected_version: Revision
    expected_control_revision: Revision
    expected_input_validity_revision: Revision
    from_key: AssignmentKey
    to_key: AssignmentKey
    path: WritablePath


class Assignment(CollaborationSettings):
    key: AssignmentKey
    deliverable: NonBlankText
    writable_paths: tuple[WritablePath, ...]
    depends_on: tuple[AssignmentKey, ...]
    budget_limit: BudgetAmount | None = None
    base_commit: GitObjectId
    plan_revision: Revision
    contract: NonBlankText
    contract_revision: Revision
    confirmed_by: Identifier
    command_id: Identifier

    @model_validator(mode="after")
    def check_writable_paths(self):
        if (self.key == "integration") != (not self.writable_paths):
            raise ValueError("assignment_writable_paths_invalid")
        return self
