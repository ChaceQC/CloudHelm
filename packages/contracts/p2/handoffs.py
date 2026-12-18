"""Workspace ownership handoff requests and persisted results."""

from typing import Literal

from pydantic import Field, field_validator, model_validator

from packages.contracts.p0.decision_common import Contract, Digest, Identifier, Revision
from packages.contracts.p0.engineering_contracts import EngineeringRef, UtcTimestamp
from packages.contracts.p1.workspace_candidates import CandidateFreezeReceipt, CandidateFreezeSpec
from packages.contracts.p1.workspace_git import CandidateSnapshot, WorkspaceBinding, WorkspaceChange, WorkspaceFile
from packages.contracts.p1.workspace_requests import WorkspaceVersionGuard
from packages.contracts.p1.workspace_uploads import MAX_UPLOAD_BYTES
from packages.contracts.p2.work_plan import WritablePath


class WorkspaceEditorRequest(Contract):
    path: WritablePath | None = None


class WorkspaceEditorView(Contract):
    input_set_ref: EngineeringRef
    binding: WorkspaceBinding
    manifest_digest: Digest
    file: WorkspaceFile | None
    content_utf8: str | None = Field(max_length=MAX_UPLOAD_BYTES, repr=False)


class WorkspaceHandoffRequest(WorkspaceVersionGuard):
    action: Literal["takeover", "return"]
    expected_manifest_digest: Digest
    reason: str = Field(min_length=1, max_length=1024)
    handoff_id: Identifier | None = None

    @field_validator("reason")
    @classmethod
    def check_reason(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("workspace_handoff_reason_required")
        return value

    @model_validator(mode="after")
    def check_handoff_id(self):
        if (self.action == "return") != (self.handoff_id is not None):
            raise ValueError("workspace_handoff_id_invalid")
        return self


class WorkspaceHandoffRecord(Contract):
    handoff_id: Identifier
    workspace_id: Identifier
    task_id: Identifier
    human_user_id: Identifier
    reason: str
    state: Literal["handoff_pending", "human_owned", "return_pending", "agent_owned"]
    takeover_spec: CandidateFreezeSpec
    return_spec: CandidateFreezeSpec | None = None
    baseline: CandidateFreezeReceipt | None = None
    returned: CandidateFreezeReceipt | None = None
    changes: tuple[WorkspaceChange, ...] = ()
    created_at: UtcTimestamp


class WorkspaceHandoffResult(Contract):
    command_id: Identifier
    version: Revision
    control_revision: Revision
    input_validity_revision: Revision
    handoff: WorkspaceHandoffRecord


class WorkspaceHandoffInputConfirmationRequest(Contract):
    expected_version: Revision
    expected_control_revision: Revision
    expected_input_validity_revision: Revision
    returned_snapshot: CandidateSnapshot


class WorkspaceHandoffInputConfirmationResult(Contract):
    command_id: Identifier
    task_id: Identifier
    handoff_id: Identifier
    version: Revision
    control_revision: Revision
    input_validity_revision: Revision
    input_status: Literal["valid"] = "valid"
    returned_snapshot_digest: Digest
