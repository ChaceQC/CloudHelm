"""Developer work plans and the confirmed assignment stored on each work item."""

from typing import Annotated, Literal

from pydantic import AfterValidator, Field, model_validator

from packages.contracts.common.primitives import Contract, Identifier, Revision
from packages.contracts.common.references import UtcTimestamp
from packages.contracts.tasks.facts import WritableGlob
from packages.contracts.tasks.requests import BudgetAmount, PublicGoal
from packages.contracts.workspaces.git import GitObjectId, workspace_path

AssignmentKey = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_-]{0,31}$")]
NonBlankText = Annotated[str, Field(min_length=1, max_length=4096, pattern=r"\S")]
ContractText = Annotated[str, Field(min_length=1, max_length=8192, pattern=r"\S")]
WritablePath = Annotated[str, AfterValidator(workspace_path)]


class DeveloperAssignment(Contract):
    key: AssignmentKey
    goal: PublicGoal = Field(pattern=r"\S")
    deliverable: NonBlankText
    writable_globs: tuple[WritableGlob, ...] = Field(min_length=1, max_length=128)
    depends_on: tuple[AssignmentKey, ...] = ()
    budget_limit: BudgetAmount | None = None


class CollaborationSettings(Contract):
    reply_timeout_minutes: int = Field(default=120, strict=True, ge=1, le=525600)
    rework_limit: int = Field(default=3, strict=True, ge=2, le=128)


class WorkPlan(CollaborationSettings):
    contract: ContractText
    developers: tuple[DeveloperAssignment, ...] = Field(min_length=2, max_length=8)


class SetWorkPlanRequest(Contract):
    expected_version: Revision
    expected_control_revision: Revision
    expected_input_validity_revision: Revision
    plan: WorkPlan


class ExpandPlanRequest(SetWorkPlanRequest):
    """The first developer continues in the existing workspace."""


class ConsolidatePlanRequest(Contract):
    expected_version: Revision
    expected_control_revision: Revision
    expected_input_validity_revision: Revision
    target_key: AssignmentKey
    reason: NonBlankText


class WorkItemChange(Contract):
    key: AssignmentKey
    action: Literal["modify", "recheck", "unchanged"]
    goal: NonBlankText


class RequirementRevision(Contract):
    goal: NonBlankText
    contract: ContractText
    summary: str | None = Field(default=None, min_length=1, max_length=2048)
    affected_paths: tuple[WritableGlob, ...] = Field(default=(), max_length=64)
    changes: tuple[WorkItemChange, ...] = Field(min_length=1, max_length=8)


class ReviseWorkPlanRequest(RequirementRevision):
    expected_version: Revision
    expected_control_revision: Revision
    expected_input_validity_revision: Revision


class RequirementChange(RequirementRevision):
    input_revision: Revision
    previous_goal: PublicGoal
    confirmed_at: UtcTimestamp
    confirmed_by: Identifier
    previous_declaration_id: Identifier
    declaration_id: Identifier


class TransferPathRequest(Contract):
    expected_version: Revision
    expected_control_revision: Revision
    expected_input_validity_revision: Revision
    from_key: AssignmentKey
    to_key: AssignmentKey
    path: WritableGlob


class Assignment(CollaborationSettings):
    key: AssignmentKey
    transferred_to: AssignmentKey | None = None
    deliverable: NonBlankText
    writable_globs: tuple[WritableGlob, ...]
    depends_on: tuple[AssignmentKey, ...]
    budget_limit: BudgetAmount | None = None
    base_commit: GitObjectId
    plan_revision: Revision
    contract: ContractText
    contract_revision: Revision
    confirmed_by: Identifier
    command_id: Identifier

    @model_validator(mode="after")
    def check_writable_globs(self):
        if (self.key == "integration" or self.transferred_to is not None) != (not self.writable_globs):
            raise ValueError("assignment_writable_globs_invalid")
        return self
