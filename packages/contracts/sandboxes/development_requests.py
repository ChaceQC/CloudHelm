"""Public Workspace development requests contain intent, never Runner claims."""

from typing import Annotated, Literal

from pydantic import Field, StrictBool, model_validator

from packages.contracts.common.primitives import Contract, Digest, Identifier, Revision
from packages.contracts.common.references import UtcTimestamp
from packages.contracts.projects.descriptor import ServiceKey
from packages.contracts.sandboxes.development import (
    DataRevision,
    DevelopmentEnvironmentId,
    DevelopmentOperationId,
    WORKSPACE_DEVELOPMENT_PROFILES,
    WorkspaceDevelopmentEnvironmentObservation,
    WorkspaceDevelopmentState,
)
from packages.contracts.workspaces.git import WorkspaceBinding


class WorkspaceDevelopmentTaskGuard(Contract):
    expected_version: Revision
    expected_control_revision: Revision


class PrepareWorkspaceDevelopmentRequest(WorkspaceDevelopmentTaskGuard):
    action: Literal["prepare"] = "prepare"
    # 省略默认值，保持请求摘要稳定。
    preview: StrictBool = Field(default=False, exclude_if=lambda value: value is False)


class _WorkspaceDevelopmentControlRequest(WorkspaceDevelopmentTaskGuard):
    expected_environment_revision: Revision


class SuspendWorkspaceDevelopmentRequest(_WorkspaceDevelopmentControlRequest):
    action: Literal["suspend"] = "suspend"


class ResumeWorkspaceDevelopmentRequest(_WorkspaceDevelopmentControlRequest):
    action: Literal["resume"] = "resume"


class ResetWorkspaceDevelopmentDataRequest(_WorkspaceDevelopmentControlRequest):
    action: Literal["reset_data"] = "reset_data"
    target_data_revision: DataRevision


class DisposeWorkspaceDevelopmentRequest(_WorkspaceDevelopmentControlRequest):
    action: Literal["dispose"] = "dispose"


WorkspaceDevelopmentControlRequest = Annotated[
    SuspendWorkspaceDevelopmentRequest
    | ResumeWorkspaceDevelopmentRequest
    | ResetWorkspaceDevelopmentDataRequest
    | DisposeWorkspaceDevelopmentRequest,
    Field(discriminator="action"),
]
WorkspaceDevelopmentRequest = Annotated[
    PrepareWorkspaceDevelopmentRequest
    | SuspendWorkspaceDevelopmentRequest
    | ResumeWorkspaceDevelopmentRequest
    | ResetWorkspaceDevelopmentDataRequest
    | DisposeWorkspaceDevelopmentRequest,
    Field(discriminator="action"),
]


class WorkspaceDevelopmentCommandResult(Contract):
    command_id: Identifier
    task_id: Identifier
    workspace_id: Identifier
    action: Literal["prepare", "suspend", "resume", "reset_data", "dispose"]
    outcome: Literal["accepted", "rejected"]
    code: Identifier
    version: Revision
    control_revision: Revision
    input_validity_revision: Revision
    environment_id: DevelopmentEnvironmentId | None = None
    operation_id: DevelopmentOperationId | None = None
    request_digest: Digest | None = None
    environment_revision: Revision | None = None

    @model_validator(mode="after")
    def check_acceptance(self):
        fields = (self.operation_id, self.request_digest, self.environment_revision)
        if self.outcome == "accepted":
            if self.environment_id is None or any(value is None for value in fields):
                raise ValueError("workspace_development_acceptance_invalid")
        elif any(value is not None for value in fields):
            raise ValueError("workspace_development_rejection_has_operation")
        return self


class WorkspaceDevelopmentHttpResult(Contract):
    status_code: Literal[202, 404, 409, 422]
    body: WorkspaceDevelopmentCommandResult


class WorkspaceDevelopmentEnvironmentView(Contract):
    environment_id: Identifier
    workspace_id: Identifier
    binding: WorkspaceBinding
    profile_revision: WORKSPACE_DEVELOPMENT_PROFILES = "container-dev-r1"
    environment_revision: Revision
    state: WorkspaceDevelopmentState
    services: tuple[ServiceKey, ...] = Field(default=(), max_length=16)
    data_revision: DataRevision | None = None
    data_generation: Revision = 0
    pending_operation_ids: tuple[Identifier, ...] = Field(max_length=128)
    latest_observation: WorkspaceDevelopmentEnvironmentObservation | None = None
    created_at: UtcTimestamp | None = None
    updated_at: UtcTimestamp | None = None


class WorkspaceDevelopmentEnvironmentListView(Contract):
    items: tuple[WorkspaceDevelopmentEnvironmentView, ...] = Field(default=(), max_length=128)


class WorkspaceDevelopmentOperationView(Contract):
    result: WorkspaceDevelopmentCommandResult
    accepted_environment_revision: Revision
    operation_state: Literal["pending", "unknown", "succeeded", "failed"]
    accepted_at: UtcTimestamp
    closed_at: UtcTimestamp | None = None
    observation: WorkspaceDevelopmentEnvironmentObservation | None = None
