"""Developer tools for freezing a workspace and building a fixed candidate."""

from typing import Literal

from pydantic import ConfigDict, Field

from packages.contracts.p0.decision_common import Contract, Digest, Identifier, Revision
from packages.contracts.p1.reference_build_scope import REFERENCE_BUILD_MUTABLE_PATHS


class WorkspaceSubmitCandidate(Contract):
    """Freeze the current workspace content as a physical candidate."""

    workspace_id: Identifier
    expected_workspace_revision: Revision
    expected_write_generation: Revision
    expected_manifest_digest: Digest


class BuildRequest(Contract):
    """构建已提交的候选。便签项目只能修改清单内的文件，可新增 0003_notes_title.py。构建前按候选内容检查。"""

    model_config = ConfigDict(json_schema_extra={"x-mutable-source-paths": list(REFERENCE_BUILD_MUTABLE_PATHS)})

    workspace_id: Identifier
    candidate_id: Identifier


class BuildResult(Contract):
    """Read the current build view and a bounded page of diagnostics."""

    operation_id: Identifier
    log_role: Literal["backend", "frontend"] = "backend"
    log_offset: int = Field(default=0, strict=True, ge=0)
    max_bytes: int = Field(default=8192, strict=True, ge=4, le=8192)


WORKSPACE_BUILD_SCHEMAS = {
    "workspace.submit_candidate": WorkspaceSubmitCandidate,
    "build.request": BuildRequest,
    "build.result": BuildResult,
}

WORKSPACE_BUILD_WRITES = {"workspace.submit_candidate", "build.request"}
