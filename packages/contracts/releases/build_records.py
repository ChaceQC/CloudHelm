"""不可变的构建输入、来源说明、内容核验与执行观测契约。"""

from collections.abc import Mapping
from typing import Literal

import rfc8785
from pydantic import Field, StrictBool, field_validator, model_validator

from packages.contracts.common.primitives import Contract, Digest, Identifier, Revision
from packages.contracts.common.references import (
    EngineeringRef,
    InputSet,
    UtcTimestamp,
    expect_kind,
    input_set_digest,
)
from packages.contracts.releases.artifacts import ArtifactContent, ArtifactStorageId, artifact_content_ref
from packages.contracts.releases.build_requests import (
    BuildArtifactRole,
    BuildDefinition,
    BuildPlatform,
    BuildSourceKind,
    validate_build_args,
)
from packages.contracts.workspaces.git import CandidateSnapshot, GitObjectId, content_digest, workspace_path

BUILD_VARIANT_RECIPES: dict[BuildPlatform, str] = {
    "linux/amd64": "compose-archive-linux-amd64-r1",
    "linux/arm64": "compose-archive-linux-arm64-r1",
}


def build_digest(value: Contract) -> str:
    return content_digest(rfc8785.dumps(value.model_dump(mode="json")))


def compute_variant_digest(
    definition: BuildDefinition,
    build_args: Mapping[str, str] | None = None,
) -> str:
    """计算锁定构建定义、目标平台、依赖和编译参数的变体摘要。"""
    merged = dict(definition.build_args)
    if build_args:
        merged.update(build_args)
    recipe = BUILD_VARIANT_RECIPES[definition.platform]
    if not merged or merged == definition.build_args:
        return content_digest((recipe + ":" + build_digest(definition)).encode("utf-8"))
    return content_digest(rfc8785.dumps({
        "recipe": recipe,
        "definition_digest": build_digest(definition),
        "build_args": dict(sorted(merged.items())),
    }))


def build_input_references(source: InputSet, candidate: CandidateSnapshot, definition: BuildDefinition):
    definition_digest = build_digest(definition)
    return (
        *source.references,
        EngineeringRef(
            kind="candidate",
            object_id=candidate.candidate_id,
            revision=candidate.candidate_commit,
            authority="workspaces",
            digest=build_digest(candidate),
            digest_algorithm="sha256",
        ),
        EngineeringRef(
            kind="build",
            object_id="definition-" + definition_digest[7:],
            revision=definition.schema_revision,
            authority="builds",
            digest=definition_digest,
            digest_algorithm="sha256",
        ),
    )


class BuildSourceSpec(Contract):
    """构建绑定的确定源码来源（已登记只读源码版本或开发候选快照）。"""

    source_kind: BuildSourceKind
    repository_id: Identifier
    source_revision_id: Identifier
    commit_sha: GitObjectId
    subdirectory: str = ""
    tree_id: GitObjectId | None = None
    file_manifest_digest: Digest

    @field_validator("subdirectory")
    @classmethod
    def check_subdirectory(cls, value: str) -> str:
        return workspace_path(value, allow_root=True)

    @model_validator(mode="after")
    def check_source_spec(self):
        if self.source_kind == "source_revision" and self.tree_id is None:
            raise ValueError("build_source_tree_id_required")
        return self


class BuildTaskContext(Contract):
    """开发候选构建所绑定的任务版本、控制版本与输入集合上下文。"""

    task_id: Identifier
    candidate: CandidateSnapshot
    expected_task_version: Revision
    accepted_task_version: Revision
    control_revision: Revision
    input_validity_revision: Revision
    source_input_set_ref: EngineeringRef
    source_input_set: InputSet
    input_set: InputSet

    @model_validator(mode="after")
    def check_context(self):
        expect_kind(self.source_input_set_ref, "input_set")
        if self.source_input_set_ref.object_id != self.source_input_set.input_set_id:
            raise ValueError("build_source_input_set_mismatch")
        if self.candidate.binding.task_id != self.task_id:
            raise ValueError("build_task_context_binding_mismatch")
        if not 1 <= self.expected_task_version <= 9007199254740990:
            raise ValueError("build_task_version_mismatch")
        if self.accepted_task_version != self.expected_task_version + 1:
            raise ValueError("build_task_version_mismatch")
        if self.input_validity_revision < 1:
            raise ValueError("build_task_input_revision_invalid")
        return self


class BuildFixedInputs(Contract):
    """构建受理时锁定的全部输入，区分直接源码版本构建与开发候选构建。"""

    source_kind: BuildSourceKind
    source: BuildSourceSpec
    definition: BuildDefinition
    build_args: dict[str, str] = Field(
        default_factory=dict, max_length=64, exclude_if=lambda value: not value,
    )
    variant_digest: Digest
    task_context: BuildTaskContext | None = None

    @field_validator("build_args")
    @classmethod
    def check_build_args(cls, value: dict[str, str]) -> dict[str, str]:
        return validate_build_args(value)

    @model_validator(mode="after")
    def check_input_set(self):
        if self.source.source_kind != self.source_kind:
            raise ValueError("build_source_kind_mismatch")
        if self.variant_digest != compute_variant_digest(self.definition, self.build_args):
            raise ValueError("build_variant_digest_mismatch")
        if self.source_kind == "source_revision":
            if self.task_context is not None:
                raise ValueError("build_source_revision_forbids_task_context")
        else:
            ctx = self.task_context
            if ctx is None:
                raise ValueError("build_candidate_task_context_required")
            if (
                ctx.candidate.binding.source_id != self.source.repository_id
                or ctx.candidate.source_revision_id != self.source.source_revision_id
                or ctx.candidate.candidate_commit != self.source.commit_sha
                or ctx.candidate.manifest_digest != self.source.file_manifest_digest
            ):
                raise ValueError("build_candidate_source_mismatch")
            refs = build_input_references(ctx.source_input_set, ctx.candidate, self.definition)
            if (
                ctx.input_set.set_digest != input_set_digest(refs)
                or set(ref.model_dump_json() for ref in ctx.input_set.references)
                != set(ref.model_dump_json() for ref in refs)
            ):
                raise ValueError("build_input_set_binding_mismatch")
            if (
                self.definition.acceptance_assets_ref is None
                or self.definition.acceptance_assets_ref not in ctx.source_input_set.references
            ):
                raise ValueError("build_acceptance_assets_mismatch")
        if len(rfc8785.dumps(self.model_dump(mode="json"))) > 60000:
            raise ValueError("build_inputs_too_large")
        return self

    @property
    def task_id(self) -> str | None:
        return self.task_context.task_id if self.task_context is not None else None

    @property
    def candidate(self) -> CandidateSnapshot | None:
        return self.task_context.candidate if self.task_context is not None else None

    @property
    def source_manifest_digest(self) -> str:
        return self.source.file_manifest_digest

    @property
    def source_commit(self) -> str:
        return self.source.commit_sha

    @property
    def source_revision_id(self) -> str:
        return self.source.source_revision_id

    @property
    def repository_id(self) -> str:
        return self.source.repository_id

    @property
    def control_revision(self) -> int | None:
        return self.task_context.control_revision if self.task_context is not None else None

    @property
    def input_validity_revision(self) -> int | None:
        return self.task_context.input_validity_revision if self.task_context is not None else None

    @property
    def source_input_set_ref(self) -> EngineeringRef | None:
        return self.task_context.source_input_set_ref if self.task_context is not None else None

    @property
    def source_input_set(self) -> InputSet | None:
        return self.task_context.source_input_set if self.task_context is not None else None

    @property
    def input_set(self) -> InputSet | None:
        return self.task_context.input_set if self.task_context is not None else None


class BuildRunRecord(Contract):
    """一次已受理构建运行的不可变记录。"""

    build_run_id: Identifier
    operation_id: Identifier
    command_id: Identifier
    project_id: Identifier
    source_kind: BuildSourceKind
    source: BuildSourceSpec
    variant_digest: Digest
    task_context: BuildTaskContext | None = None
    request_digest: Digest
    fixed_inputs: BuildFixedInputs
    build_input_digest: Digest
    accepted_at: UtcTimestamp

    @model_validator(mode="after")
    def check_binding(self):
        if (
            self.build_run_id != "build-" + self.command_id
            or self.operation_id != "build-operation-" + self.command_id
            or build_digest(self.fixed_inputs) != self.build_input_digest
            or self.source_kind != self.fixed_inputs.source_kind
            or self.source != self.fixed_inputs.source
            or self.variant_digest != self.fixed_inputs.variant_digest
            or self.task_context != self.fixed_inputs.task_context
        ):
            raise ValueError("build_run_binding_mismatch")
        if self.source_kind == "candidate":
            if self.task_context is None or self.task_context.candidate.binding.project_id != self.project_id:
                raise ValueError("build_run_binding_mismatch")
        elif self.task_context is not None:
            raise ValueError("build_run_binding_mismatch")
        return self

    @property
    def definition(self) -> BuildDefinition:
        return self.fixed_inputs.definition

    @property
    def task_id(self) -> str | None:
        return self.task_context.task_id if self.task_context is not None else None

    @property
    def candidate(self) -> CandidateSnapshot | None:
        return self.task_context.candidate if self.task_context is not None else None

    @property
    def expected_task_version(self) -> int | None:
        return self.task_context.expected_task_version if self.task_context is not None else None

    @property
    def accepted_task_version(self) -> int | None:
        return self.task_context.accepted_task_version if self.task_context is not None else None

    @property
    def control_revision(self) -> int | None:
        return self.task_context.control_revision if self.task_context is not None else None

    @property
    def input_validity_revision(self) -> int | None:
        return self.task_context.input_validity_revision if self.task_context is not None else None

    @property
    def source_manifest_digest(self) -> str:
        return self.source.file_manifest_digest

    @property
    def source_commit(self) -> str:
        return self.source.commit_sha

    @property
    def source_revision_id(self) -> str:
        return self.source.source_revision_id

    @property
    def repository_id(self) -> str:
        return self.source.repository_id

    @property
    def source_input_set_ref(self) -> EngineeringRef | None:
        return self.task_context.source_input_set_ref if self.task_context is not None else None

    @property
    def input_set(self) -> InputSet | None:
        return self.task_context.input_set if self.task_context is not None else None


class BuildArtifactLocator(Contract):
    role: BuildArtifactRole
    storage_id: ArtifactStorageId


class BuildArtifactRecord(BuildArtifactLocator):
    content_ref: EngineeringRef
    archive_digest: Digest
    archive_bytes: int = Field(strict=True, ge=1024, le=2 * 1024**3)
    platform: BuildPlatform = "linux/amd64"
    manifest_digest: Digest
    config_digest: Digest
    image_id: Digest

    @model_validator(mode="after")
    def check_identity(self):
        expect_kind(self.content_ref, "artifact")
        if (
            self.content_ref.authority != "artifacts"
            or self.content_ref.object_id != self.storage_id
            or self.storage_id != "oci-" + self.archive_digest[7:]
            or self.config_digest != self.image_id
        ):
            raise ValueError("build_artifact_binding_invalid")
        return self


def build_artifact_record(role: str, content: ArtifactContent) -> BuildArtifactRecord:
    return BuildArtifactRecord(
        role=role,
        storage_id=content.storage_id,
        content_ref=artifact_content_ref(content),
        archive_digest=content.archive_digest,
        archive_bytes=content.archive_bytes,
        platform=content.platform,
        manifest_digest=content.manifest.digest,
        config_digest=content.config.digest,
        image_id=content.image_id,
    )


class BuildContentRegistration(Contract):
    """按服务角色映射已核验的 OCI 制品内容，多个服务允许共用同一份归档。"""

    operation_id: Identifier
    build_input_digest: Digest
    # 过渡字段：具体副本位置由制品模块独立维护，此处仅保留兼容读取。
    archive_store_id: Identifier | None = None
    artifacts: tuple[BuildArtifactRecord, ...] = Field(min_length=1, max_length=16)
    observed_at: UtcTimestamp
    applicable: StrictBool

    @model_validator(mode="after")
    def check_names(self):
        if len({item.role for item in self.artifacts}) != len(self.artifacts):
            raise ValueError("duplicate_build_artifact_role")
        by_storage: dict[str, BuildArtifactRecord] = {}
        for item in self.artifacts:
            previous = by_storage.setdefault(item.storage_id, item)
            if previous is not item and previous.model_copy(update={"role": item.role}) != item:
                raise ValueError("build_artifact_content_conflict")
        return self

    def role_artifacts(self) -> dict[str, BuildArtifactRecord]:
        return {item.role: item for item in self.artifacts}


class BuildExecutionArtifact(BuildArtifactLocator):
    """由构建执行器核对导出的镜像摘要与平台信息，与留存归档分别比对。"""

    manifest_digest: Digest
    config_digest: Digest
    loaded_image_id: Digest
    docker_identity_kind: Literal["oci_config", "oci_manifest"] = "oci_config"
    platform: BuildPlatform = "linux/amd64"


class BuildExecutionObservation(Contract):
    """可信构建执行器上报的运行观测结果，不开放给普通 HTTP 写入。"""

    observation_id: Identifier
    operation_id: Identifier
    request_digest: Digest
    build_input_digest: Digest
    executor_instance_id: Identifier
    executor_generation: Revision
    previous_observation_id: Identifier | None = None
    closure: Literal["closed_unstarted", "ended_reconciled", "safely_stopped", "running", "unknown"]
    exit_code: int | None = Field(default=None, strict=True, ge=-255, le=255)
    artifacts: tuple[BuildExecutionArtifact, ...] = Field(default=(), max_length=16)
    method_ref: EngineeringRef
    observed_at: UtcTimestamp

    @model_validator(mode="after")
    def check_execution(self):
        expect_kind(self.method_ref, "method")
        if (self.closure == "ended_reconciled") != (self.exit_code is not None):
            raise ValueError("build_exit_code_binding_invalid")
        if self.previous_observation_id == self.observation_id:
            raise ValueError("build_observation_self_supersession")
        if len({item.role for item in self.artifacts}) != len(self.artifacts):
            raise ValueError("duplicate_build_artifact_role")
        if self.closure == "ended_reconciled" and self.exit_code == 0 and not self.artifacts:
            raise ValueError("build_execution_artifacts_incomplete")
        return self

    def matches_artifacts(self, artifacts: tuple[BuildArtifactRecord, ...]) -> bool:
        loaded = {item.role: item for item in self.artifacts}
        if not loaded or len(loaded) != len(artifacts) or set(loaded) != {item.role for item in artifacts}:
            return False
        for item in artifacts:
            actual = loaded[item.role]
            expected_id = item.manifest_digest if actual.docker_identity_kind == "oci_manifest" else item.config_digest
            if (
                actual.storage_id != item.storage_id
                or actual.manifest_digest != item.manifest_digest
                or actual.config_digest != item.config_digest
                or actual.platform != item.platform
                or actual.loaded_image_id != expected_id
            ):
                return False
        return True


class BuildObservationRegistration(Contract):
    observation: BuildExecutionObservation
    applicable: StrictBool


class BuildView(Contract):
    record: BuildRunRecord
    state: Literal["accepted", "running", "failed", "succeeded", "unknown"]
    content_verified: bool = False
    content: BuildContentRegistration | None = None
    execution: BuildObservationRegistration | None = None


class BuildListView(Contract):
    items: tuple[BuildView, ...] = Field(default=(), max_length=100)
