"""Fixed local artifact-verification inputs and observations, without business approval."""

from __future__ import annotations

import hashlib
from typing import Annotated, Literal

import rfc8785
from pydantic import Field, field_validator, model_validator

from packages.contracts.common.primitives import Contract, Digest, Identifier, Revision
from packages.contracts.common.references import EngineeringRef, UtcTimestamp, expect_kind
from packages.contracts.execution.storage import DevelopmentStorageRef
from packages.contracts.projects.descriptor import ServiceKey
from packages.contracts.releases.build_requests import BuildDefinition
from packages.contracts.releases.migrations import is_revision_script, order_migration_chain
from packages.contracts.workspaces.git import WorkspaceBinding

EnvironmentState = Literal["preparing", "ready", "suspended", "failed", "disposed"]


def candidate_migration_revision(definition: BuildDefinition) -> str | None:
    """校验候选构建定义中的线性迁移链并返回最新迁移版本，无迁移链时返回 None。"""
    if definition.migration_chain is None:
        return None
    try:
        ordered = order_migration_chain(definition.migration_chain)
    except ValueError:
        return None
    files = {item.path: item.digest for item in definition.migrations if item.origin == "candidate"}
    if len(files) != len(definition.migrations):
        return None
    script_files = {path: digest for path, digest in files.items() if is_revision_script(path)}
    if script_files != {item.path: item.digest for item in ordered}:
        return None
    return ordered[-1].revision


# Mutable Workspace development environments: requests describe bounded intent;
# process, readiness, and stop facts enter through the authenticated Runner path.
WorkspaceDevelopmentState = Literal["preparing", "ready", "suspended", "failed", "disposed"]
WorkspaceDevelopmentAction = Literal["prepare", "suspend", "resume", "reset_data", "dispose"]
DevelopmentEnvironmentId = Annotated[str, Field(pattern=r"^dev-env-[0-9a-f]{32}$")]
DevelopmentCommandId = Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]
DevelopmentOperationId = Annotated[
    str, Field(pattern=r"^workspace-dev-env-(prepare|suspend|resume|reset_data|dispose)-[0-9a-f]{32}$")
]
DataRevision = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,95}$")]

WORKSPACE_DEVELOPMENT_PROFILES = Literal["compose-dev-r1", "container-dev-r1"]
WORKSPACE_DEVELOPMENT_PROFILE = "container-dev-r1"
WORKSPACE_DEVELOPMENT_PROBE_REVISION = "generic-dev-probes-r1"


WORKSPACE_DEVELOPMENT_ENVIRONMENT_SCHEMA = "workspace-development-environment-r1"
WORKSPACE_DEVELOPMENT_OBSERVATION_SCHEMA = "workspace-development-observation-r1"
WORKSPACE_DEVELOPMENT_OPERATION_SCHEMA = "workspace-development-operation-r1"


def workspace_development_request_schema(action: str) -> str:
    return f"workspace-development-{action}-r1"


def workspace_development_operation_id(action: str, command_id: str) -> str:
    return f"workspace-dev-env-{action}-{command_id}"


class WorkspaceDevelopmentToolchain(Contract):
    """Optional pinned toolchain identity for a workspace development profile."""

    artifact_ref: EngineeringRef
    artifact_digest: Digest

    @model_validator(mode="after")
    def check_artifact(self):
        expect_kind(self.artifact_ref, "artifact")
        return self


class WorkspaceDevelopmentEnvironmentSpec(Contract):
    """Resolved service profile and inputs for one mutable Workspace environment."""

    schema_revision: Literal["workspace-development-environment-r1"] = (
        WORKSPACE_DEVELOPMENT_ENVIRONMENT_SCHEMA
    )
    environment_id: DevelopmentEnvironmentId
    binding: WorkspaceBinding
    storage_ref: DevelopmentStorageRef
    profile_revision: WORKSPACE_DEVELOPMENT_PROFILES = "container-dev-r1"
    toolchain: WorkspaceDevelopmentToolchain | None = None
    source_manifest_digest: Digest
    original_lock_digest: Digest | None = None
    dependency_cache_key: Digest | None = None
    migration_revision: DataRevision | None = None
    data_revision: DataRevision | None = None
    data_generation: Revision = 0
    services: tuple[ServiceKey, ...] = Field(default=(), max_length=16)
    dev_image: str | None = Field(default=None, min_length=1, max_length=255)
    setup_commands: tuple[tuple[str, ...], ...] = Field(default=(), max_length=16)
    source_mount: Literal["workspace_read_only_dynamic"] = "workspace_read_only_dynamic"
    file_mutation_authority: Literal["controlled_workspace_service"] = "controlled_workspace_service"

    @field_validator("setup_commands")
    @classmethod
    def check_setup_commands(cls, commands: tuple[tuple[str, ...], ...]) -> tuple[tuple[str, ...], ...]:
        for command in commands:
            if not command or len(command) > 64:
                raise ValueError("workspace_development_setup_command_invalid")
            for item in command:
                if not item or len(item) > 1024 or any(ch in item for ch in "\x00\r\n"):
                    raise ValueError("workspace_development_setup_command_arg_invalid")
        return commands

    @model_validator(mode="after")
    def check_fixed_scope(self):
        if self.storage_ref.purpose != "workspace":
            raise ValueError("workspace_development_requires_workspace_storage")
        if len(set(self.services)) != len(self.services):
            raise ValueError("workspace_development_duplicate_service")
        return self


class _EnvironmentOperationRequest(Contract):
    command_id: DevelopmentCommandId
    operation_id: DevelopmentOperationId
    environment_id: DevelopmentEnvironmentId
    binding: WorkspaceBinding
    source_manifest_digest: Digest

    def check_identity(self):
        if self.operation_id != workspace_development_operation_id(self.action, self.command_id):
            raise ValueError("workspace_development_operation_identity_mismatch")
        return self


class PrepareWorkspaceDevelopmentEnvironment(_EnvironmentOperationRequest):
    action: Literal["prepare"] = "prepare"
    expected_environment_revision: Literal[0] = 0
    spec: WorkspaceDevelopmentEnvironmentSpec

    @model_validator(mode="after")
    def check_prepare_binding(self):
        self.check_identity()
        if (self.environment_id != "dev-env-" + self.command_id
                or self.spec.environment_id != self.environment_id
                or self.spec.binding != self.binding
                or self.spec.source_manifest_digest != self.source_manifest_digest):
            raise ValueError("workspace_development_prepare_binding_mismatch")
        return self


class SuspendWorkspaceDevelopmentEnvironment(_EnvironmentOperationRequest):
    action: Literal["suspend"] = "suspend"
    expected_environment_revision: Revision
    expected_data_revision: DataRevision | None = None
    expected_data_generation: Revision | None = None

    @model_validator(mode="after")
    def check_identity_fields(self):
        return self.check_identity()


class ResumeWorkspaceDevelopmentEnvironment(_EnvironmentOperationRequest):
    action: Literal["resume"] = "resume"
    expected_environment_revision: Revision
    expected_data_revision: DataRevision | None = None
    expected_data_generation: Revision | None = None
    spec: WorkspaceDevelopmentEnvironmentSpec

    @model_validator(mode="after")
    def check_resume_binding(self):
        self.check_identity()
        if (self.spec.environment_id != self.environment_id or self.spec.binding != self.binding
                or self.spec.source_manifest_digest != self.source_manifest_digest
                or (self.expected_data_revision is not None and self.spec.data_revision != self.expected_data_revision)
                or (self.expected_data_generation is not None and self.spec.data_generation != self.expected_data_generation)):
            raise ValueError("workspace_development_resume_spec_mismatch")
        return self


class ResetWorkspaceDevelopmentData(_EnvironmentOperationRequest):
    action: Literal["reset_data"] = "reset_data"
    expected_environment_revision: Revision
    expected_data_revision: DataRevision | None = None
    expected_data_generation: Revision | None = None
    target_data_revision: DataRevision

    @model_validator(mode="after")
    def check_identity_fields(self):
        return self.check_identity()


class DisposeWorkspaceDevelopmentEnvironment(_EnvironmentOperationRequest):
    action: Literal["dispose"] = "dispose"
    expected_environment_revision: Revision
    expected_data_revision: DataRevision | None = None
    expected_data_generation: Revision | None = None

    @model_validator(mode="after")
    def check_identity_fields(self):
        return self.check_identity()


WorkspaceDevelopmentEnvironmentRequest = Annotated[
    PrepareWorkspaceDevelopmentEnvironment
    | SuspendWorkspaceDevelopmentEnvironment
    | ResumeWorkspaceDevelopmentEnvironment
    | ResetWorkspaceDevelopmentData
    | DisposeWorkspaceDevelopmentEnvironment,
    Field(discriminator="action"),
]


def workspace_development_operation_digest(request: WorkspaceDevelopmentEnvironmentRequest) -> str:
    payload = request.model_dump(mode="json")
    return "sha256:" + hashlib.sha256(rfc8785.dumps(payload)).hexdigest()


class WorkspaceDevelopmentEnvironmentOperationIntent(Contract):
    """Durable, idempotent intent; it contains no claimed execution outcome."""

    request: WorkspaceDevelopmentEnvironmentRequest
    request_digest: Digest
    accepted_environment_revision: Revision

    @model_validator(mode="after")
    def check_intent(self):
        expected_revision = getattr(self.request, "expected_environment_revision") + 1
        if (self.request_digest != workspace_development_operation_digest(self.request)
                or self.accepted_environment_revision != expected_revision):
            raise ValueError("workspace_development_operation_intent_mismatch")
        return self


class WorkspaceDevelopmentRunnerIdentity(Contract):
    """Identity attached after the Runner channel authenticates its sender."""

    trust_source: Literal["authenticated_dev_runner"] = "authenticated_dev_runner"
    runner_id: Identifier
    runner_generation: Revision
    observation_id: Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]
    observation_digest: Digest
    observed_at: UtcTimestamp


class WorkspaceDevelopmentRuntimeFact(Contract):
    status: Literal["running", "stopped", "unknown"]
    process_id: Identifier | None
    runner: WorkspaceDevelopmentRunnerIdentity
    binding: WorkspaceBinding
    source_manifest_digest: Digest

    @model_validator(mode="after")
    def check_process_identity(self):
        if (self.status == "running") != (self.process_id is not None):
            raise ValueError("workspace_development_runtime_process_mismatch")
        return self


class WorkspaceDevelopmentProbeFact(Contract):
    probe_revision: Literal["generic-dev-probes-r1"] = WORKSPACE_DEVELOPMENT_PROBE_REVISION
    path: str = Field(default="", max_length=512)
    service: ServiceKey | None = None
    outcome: Literal["passed", "failed", "unknown"]
    response_digest: Digest
    process_id: Identifier
    runner: WorkspaceDevelopmentRunnerIdentity
    binding: WorkspaceBinding
    source_manifest_digest: Digest
    observed_migration_revision: DataRevision | None = None

    @field_validator("path")
    @classmethod
    def check_probe_path(cls, value: str) -> str:
        if value != "" and (not value.startswith("/") or any(ch in value for ch in "\r\n\x00")):
            raise ValueError("workspace_development_probe_path_invalid")
        return value


class WorkspaceDevelopmentStopFact(Contract):
    outcome: Literal["confirmed_stopped", "still_running", "unknown"]
    process_id: Identifier | None
    runner: WorkspaceDevelopmentRunnerIdentity
    binding: WorkspaceBinding


class WorkspaceDevelopmentEnvironmentObservation(Contract):
    """Authenticated Runner facts; never accepted as fields on a user request."""

    schema_revision: Literal["workspace-development-observation-r1"] = (
        WORKSPACE_DEVELOPMENT_OBSERVATION_SCHEMA
    )
    environment_id: DevelopmentEnvironmentId
    operation_id: DevelopmentOperationId
    request_digest: Digest
    profile_revision: WORKSPACE_DEVELOPMENT_PROFILES = "container-dev-r1"
    binding: WorkspaceBinding
    storage_ref: DevelopmentStorageRef
    source_manifest_digest: Digest
    services: tuple[ServiceKey, ...] = Field(default=(), max_length=16)
    dev_image: str | None = Field(default=None, min_length=1, max_length=255)
    setup_commands: tuple[tuple[str, ...], ...] = Field(default=(), max_length=16)
    migration_revision: DataRevision | None = None
    data_revision: DataRevision | None = None
    data_generation: Revision = 0
    state: WorkspaceDevelopmentState
    runtime_fact: WorkspaceDevelopmentRuntimeFact | None = None
    health_probe: WorkspaceDevelopmentProbeFact | None = None
    ready_probe: WorkspaceDevelopmentProbeFact | None = None
    stop_fact: WorkspaceDevelopmentStopFact | None = None
    failure_code: Identifier | None = None

    @model_validator(mode="after")
    def check_controlled_facts(self):
        if self.storage_ref.purpose != "workspace":
            raise ValueError("workspace_development_observation_storage_mismatch")
        if len(set(self.services)) != len(self.services):
            raise ValueError("workspace_development_observation_duplicate_service")
        for probe in (self.health_probe, self.ready_probe):
            if probe is not None and (
                probe.binding != self.binding
                or probe.source_manifest_digest != self.source_manifest_digest
            ):
                raise ValueError("workspace_development_probe_binding_mismatch")
        runtime = self.runtime_fact
        if runtime is not None and (
            runtime.binding != self.binding or runtime.source_manifest_digest != self.source_manifest_digest
        ):
            raise ValueError("workspace_development_runtime_binding_mismatch")
        if self.state == "ready":
            if runtime is None or runtime.status != "running":
                raise ValueError("workspace_development_ready_requires_verified_facts")
            for probe in (self.health_probe, self.ready_probe):
                if probe is not None and (
                    probe.outcome != "passed"
                    or probe.process_id != runtime.process_id
                    or probe.runner != runtime.runner
                ):
                    raise ValueError("workspace_development_ready_requires_verified_facts")
            if (
                self.ready_probe is not None
                and self.migration_revision is not None
                and self.ready_probe.observed_migration_revision is not None
                and self.ready_probe.observed_migration_revision != self.migration_revision
            ):
                raise ValueError("workspace_development_ready_requires_verified_facts")
        if self.state in {"suspended", "disposed"}:
            if (self.stop_fact is None or self.stop_fact.outcome != "confirmed_stopped"
                    or self.stop_fact.binding != self.binding
                    or (runtime is not None and runtime.status == "running")):
                raise ValueError("workspace_development_stopped_requires_confirmation")
        if (self.state == "failed") != (self.failure_code is not None):
            raise ValueError("workspace_development_failure_reason_mismatch")
        return self
