"""Developer tools for freezing a workspace and building a fixed candidate."""

from typing import Literal

from pydantic import Field

from packages.contracts.common.primitives import Contract, Digest, Identifier, Revision
from packages.contracts.projects.descriptor import ServiceKey
from packages.contracts.sandboxes.development import DataRevision, DevelopmentEnvironmentId


class WorkspaceSubmitCandidate(Contract):
    """Freeze the current workspace content as a physical candidate."""

    workspace_id: Identifier
    expected_workspace_revision: Revision
    expected_write_generation: Revision
    expected_manifest_digest: Digest


class BuildRequest(Contract):
    """Request an immutable container build for a frozen candidate."""

    workspace_id: Identifier
    candidate_id: Identifier


class BuildResult(Contract):
    """Read the current build view and a bounded page of diagnostics."""

    operation_id: Identifier
    log_role: ServiceKey | None = None
    log_offset: int = Field(default=0, strict=True, ge=0)
    max_bytes: int = Field(default=8192, strict=True, ge=4, le=8192)


WORKSPACE_BUILD_SCHEMAS = {
    "workspace.submit_candidate": WorkspaceSubmitCandidate,
    "build.request": BuildRequest,
    "build.result": BuildResult,
}

WORKSPACE_BUILD_WRITES = {"workspace.submit_candidate", "build.request"}


class WorkspacePrepareEnvironment(Contract):
    """Prepare the declared development environment for this workspace."""

    workspace_id: Identifier
    expected_workspace_revision: Revision
    expected_write_generation: Revision


class WorkspaceControlEnvironment(WorkspacePrepareEnvironment):
    """Suspend, resume or dispose the existing development environment."""

    environment_id: DevelopmentEnvironmentId
    action: Literal["suspend", "resume", "dispose"]
    expected_environment_revision: Revision
    expected_data_revision: DataRevision | None = None
    expected_data_generation: Revision | None = None


class WorkspaceEnvironmentStatus(Contract):
    """Read the most recent development environment for this workspace."""

    workspace_id: Identifier


class WorkspaceEnvironmentLogs(WorkspaceEnvironmentStatus):
    """Read bounded, filtered logs from a declared development service."""

    environment_id: DevelopmentEnvironmentId
    service: ServiceKey
    max_lines: int = Field(default=80, strict=True, ge=1, le=160)


WORKSPACE_ENVIRONMENT_SCHEMAS = {
    "workspace.prepare_environment": WorkspacePrepareEnvironment,
    "workspace.control_environment": WorkspaceControlEnvironment,
    "workspace.environment_status": WorkspaceEnvironmentStatus,
    "workspace.environment_logs": WorkspaceEnvironmentLogs,
}

WORKSPACE_ENVIRONMENT_WRITES = {
    "workspace.prepare_environment", "workspace.control_environment",
}
