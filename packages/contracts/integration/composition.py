"""A selection names the exact developer candidates used to create one integration candidate."""

from typing import Annotated, Literal

from pydantic import Field

from packages.contracts.common.primitives import Contract, Identifier, Revision
from packages.contracts.common.references import EngineeringRef
from packages.contracts.tasks.requests import StartTaskRequest
from packages.contracts.workspaces.git import GitObjectId

AssignmentKey = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_-]{0,31}$")]


class ComposeCandidatesRequest(StartTaskRequest):
    candidate_ids: dict[AssignmentKey, Identifier] = Field(min_length=1, max_length=8)


class CompositionSource(Contract):
    key: AssignmentKey
    work_item_id: Identifier
    workspace_id: Identifier
    owner_session_id: Identifier | None
    plan_revision: Revision
    contract_revision: Revision
    candidate_id: Identifier
    candidate_commit: GitObjectId
    writable_globs: tuple[str, ...]


class CompositionView(Contract):
    operation_id: Identifier
    command_id: Identifier
    project_id: Identifier
    task_id: Identifier
    version: Revision
    control_revision: Revision
    input_validity_revision: Revision
    input_set_ref: EngineeringRef
    contract_revision: Revision
    base_commit: GitObjectId
    work_item_id: Identifier
    workspace_id: Identifier
    sources: tuple[CompositionSource, ...] = Field(min_length=1, max_length=8)
    state: Literal["queued", "ready", "blocked"]
    code: Identifier
    candidate_id: Identifier | None = None
    candidate_commit: GitObjectId | None = None
    file_owners: dict[str, AssignmentKey] = Field(
        default_factory=dict, description="组合候选相对共同起点实际改动的文件及对应的来源工作项 key，包含删除的文件。",
    )
    conflict_path: str | None = None
    conflict_owners: tuple[AssignmentKey, ...] = ()
