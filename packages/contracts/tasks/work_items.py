"""Trusted WorkItem prerequisites and the bounded snapshot for one Agent Run."""

from typing import Literal

from pydantic import Field, StrictBool, model_validator

from packages.contracts.common.primitives import Contract, Digest, Identifier, Revision
from packages.contracts.common.references import EngineeringRef, expect_kind
from packages.contracts.tasks.facts import DEFAULT_PROTECTED_GLOBS, ProtectedGlob, WritableGlob
from packages.contracts.workspaces.git import GitObjectId, WorkspaceBinding


class WorkItemPrerequisite(Contract):
    kind: Literal["contract", "artifact", "integration", "environment"]
    subject_ref: EngineeringRef
    evidence_ref: EngineeringRef

    @model_validator(mode="after")
    def check_references(self):
        expect_kind(self.evidence_ref, "evidence")
        expect_kind(self.subject_ref, *{
            "contract": ("contract",),
            "artifact": ("candidate", "artifact"),
            "integration": ("input_set",),
            "environment": ("environment",),
        }[self.kind])
        return self


class SubagentWorkItemMetadata(Contract):
    """写代码子 Agent 工作项绑定的派生与隔离分支信息。"""

    parent_session_id: Identifier
    access_mode: Literal["write_isolated"] = "write_isolated"
    branch: str = Field(min_length=1, max_length=200)
    base_from: Literal["task_base", "parent_current"] = "parent_current"
    base_commit: GitObjectId
    integrated_commit: GitObjectId | None = None
    title: str | None = Field(default=None, max_length=160)


class WorkItemRequirements(Contract):
    """Internal declaration; references alone do not attest that dependencies are met."""

    schema_revision: Literal["work-item-requirements-r1"] = "work-item-requirements-r1"
    prerequisites: tuple[WorkItemPrerequisite, ...] = Field(default=(), max_length=32)
    formal_preview_required: StrictBool = False
    submitted_candidate_id: Identifier | None = None
    continued_from: Revision | None = None
    continued_through: Revision | None = None
    dependency_candidates: dict[str, Identifier] = Field(default_factory=dict)
    writable_globs: tuple[WritableGlob, ...] = Field(default=(), max_length=128)
    subagent: SubagentWorkItemMetadata | None = None


class WorkItemRunHandoff(Contract):
    """Exact snapshots for diff reads after an acknowledged workspace return."""

    handoff_id: Identifier
    baseline_commit: GitObjectId
    returned_commit: GitObjectId
    baseline_manifest_digest: Digest
    returned_manifest_digest: Digest


class WorkItemRunSpec(Contract):
    """Frozen WorkItem facts for one Run; the workspace snapshot grants no authority."""

    schema_revision: Literal["work-item-run-r1"] = "work-item-run-r1"
    goal: str = Field(min_length=1, max_length=4096)
    acceptance_method_ref: EngineeringRef
    required_check_ids: tuple[Identifier, ...] = Field(min_length=1, max_length=64)
    prerequisites: tuple[WorkItemPrerequisite, ...] = Field(default=(), max_length=32)
    workspace: WorkspaceBinding | None = None
    dependency_candidates: dict[str, Identifier] = Field(default_factory=dict)
    writable_globs: tuple[WritableGlob, ...] = ()
    protected_globs: tuple[ProtectedGlob, ...] = DEFAULT_PROTECTED_GLOBS
    handoff: WorkItemRunHandoff | None = None

    @model_validator(mode="after")
    def check_references(self):
        expect_kind(self.acceptance_method_ref, "method", "acceptance_assets")
        if self.workspace is None and (self.writable_globs or self.handoff is not None):
            raise ValueError("work_item_run_workspace_required")
        return self


class WorkItemCapability(Contract):
    available: StrictBool
    reason: Identifier
    gate_phase: Literal["none", "start", "completion"] = "none"
    evidence_refs: tuple[EngineeringRef, ...] = Field(default=(), max_length=6)
    runner_evidence_ref: Identifier | None = None
    policy_ref: EngineeringRef | None = None


class WorkItemCapabilities(Contract):
    """Registered support and policy hints; available entries don't grant authority."""

    task_id: Identifier
    work_item_id: Identifier
    work_item_revision: Revision
    authorization_revision: Revision
    prerequisites: tuple[WorkItemPrerequisite, ...] = Field(max_length=32)
    managed_source: WorkItemCapability
    build: WorkItemCapability
    build_candidate_mutable_paths: tuple[str, ...] = Field(
        default=(), description="当前工作项可新增、修改或删除的仓库相对文件。构建前另行检查候选内容。",
    )
    project_descriptor_kind: Identifier | None = None
    declared_test_suites: tuple[Identifier, ...] = Field(default=(), max_length=16)
    declared_lint_targets: tuple[Identifier, ...] = Field(default=(), max_length=16)
    formal_preview: WorkItemCapability
    human_test: WorkItemCapability
    human_test_skip_allowed: StrictBool | None = None
