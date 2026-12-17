"""A selection names the exact developer candidates used to create one integration candidate."""

from typing import Literal

from pydantic import Field

from packages.contracts.p0.decision_common import Contract, Identifier, Revision
from packages.contracts.p0.engineering_contracts import EngineeringRef
from packages.contracts.p1.task_requests import StartTaskRequest
from packages.contracts.p1.workspace_git import GitObjectId
from packages.contracts.p2.work_plan import AssignmentKey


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
    writable_paths: tuple[str, ...]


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
    conflict_path: str | None = None
    conflict_owners: tuple[AssignmentKey, ...] = ()
