"""构建请求与统一的构建定义模型。"""

from typing import Literal

from pydantic import Field, field_validator, model_validator

from packages.contracts.p0.decision_common import Contract, Digest, Identifier, Revision
from packages.contracts.p0.engineering_contracts import EngineeringRef, expect_kind
from packages.contracts.p1.migration_chain import MigrationRevision, is_revision_script, order_migration_chain
from packages.contracts.p1.project_descriptor import (
    ProjectAcceptanceConfig,
    ProjectBackupConfig,
    ProjectMigrationConfig,
    ProjectPreviewConfig,
    ProjectServiceSpec,
    ServiceKey,
)
from packages.contracts.p1.workspace_git import content_digest, workspace_path

BUILD_REQUEST_SCHEMA = "p1-build-request-r1"
BUILD_DEFINITION_SCHEMA = "p1-build-definition-r6"
BuildArtifactRole = ServiceKey
BuildPlatform = Literal["linux/amd64", "linux/arm64"]
BuildNetworkMode = Literal["online_cached", "strict_offline"]


class BuildFileInput(Contract):
    """候选提交或内置构建配方中的相对文件引用。"""

    origin: Literal["candidate", "controlled_recipe"] = "candidate"
    path: str
    digest: Digest

    @field_validator("path")
    @classmethod
    def check_path(cls, value: str) -> str:
        return workspace_path(value)


class BuildDefinition(Contract):
    schema_revision: Literal["p1-build-definition-r6"] = BUILD_DEFINITION_SCHEMA
    recipes: tuple[BuildFileInput, ...] = Field(default=(), max_length=16)
    locks: tuple[BuildFileInput, ...] = Field(default=(), max_length=32)
    toolchain_refs: tuple[EngineeringRef, ...] = Field(default=(), max_length=8)
    base_image_refs: tuple[EngineeringRef, ...] = Field(default=(), max_length=16)
    platform: BuildPlatform = "linux/amd64"
    network_mode: BuildNetworkMode = "online_cached"
    descriptor: BuildFileInput
    compose: BuildFileInput
    runtime_contract_ref: EngineeringRef
    config_schema: BuildFileInput | None = None
    migrations: tuple[BuildFileInput, ...] = Field(default=(), max_length=128)
    migration_config: ProjectMigrationConfig | None = Field(
        default=None, exclude_if=lambda value: value is None,
    )
    backup: ProjectBackupConfig | None = Field(
        default=None, exclude_if=lambda value: value is None,
    )
    context_files: tuple[BuildFileInput, ...] = Field(default=(), max_length=256)
    compose_source: str = Field(min_length=1, max_length=65536)
    entry_service: ServiceKey | None = None
    services: dict[ServiceKey, ProjectServiceSpec] = Field(default_factory=dict, max_length=16)
    preview: ProjectPreviewConfig = Field(default_factory=lambda: ProjectPreviewConfig(mode="none"))
    acceptance: ProjectAcceptanceConfig = Field(default_factory=lambda: ProjectAcceptanceConfig(mode="none"))
    migration_chain: tuple[MigrationRevision, ...] | None = Field(
        default=None, min_length=1, max_length=128, exclude_if=lambda value: value is None,
    )
    acceptance_assets_ref: EngineeringRef
    parameter_set_ref: EngineeringRef | None = None
    output_roles: tuple[BuildArtifactRole, ...] = Field(min_length=1, max_length=16)

    @property
    def has_migrations(self) -> bool:
        return self.migration_config is not None or self.migration_chain is not None

    def matches_services(self, artifacts) -> bool:
        if len(artifacts) != len(self.output_roles) or {item.role for item in artifacts} != set(self.output_roles):
            return False
        sources = {}
        for item in artifacts:
            original = sources.setdefault(item.storage_id, item)
            if original is not item and original.model_copy(update={"role": item.role}) != item:
                return False
        return True

    @field_validator("migration_chain")
    @classmethod
    def check_chain(cls, value: tuple[MigrationRevision, ...] | None) -> tuple[MigrationRevision, ...] | None:
        return order_migration_chain(value) if value is not None else None

    @model_validator(mode="after")
    def check_bindings(self):
        for reference in (*self.toolchain_refs, *self.base_image_refs):
            expect_kind(reference, "artifact")
        expect_kind(self.runtime_contract_ref, "runtime")
        expect_kind(self.acceptance_assets_ref, "acceptance_assets")
        if self.parameter_set_ref is not None:
            expect_kind(self.parameter_set_ref, "parameter_set")
        if len(set(self.output_roles)) != len(self.output_roles):
            raise ValueError("build_output_roles_duplicate")
        role_set = set(self.output_roles)
        if self.entry_service is not None and self.entry_service not in role_set:
            raise ValueError("build_entry_service_missing")
        self.preview.check_services(role_set)
        if self.migration_config is not None:
            if self.migration_config.service not in role_set:
                raise ValueError("build_migration_service_missing")
            if (
                self.migration_config.database_service is not None
                and self.migration_config.database_service not in role_set
            ):
                raise ValueError("build_migration_database_service_missing")
        if (
            content_digest(self.compose_source.encode("utf-8")) != self.compose.digest
            or self.runtime_contract_ref.digest != self.compose.digest
        ):
            raise ValueError("build_candidate_inputs_mismatch")
        if self.migration_chain is not None:
            files = tuple(item for item in self.migrations if is_revision_script(item.path))
            declared = {item.path: item.digest for item in self.migration_chain}
            if (
                len(files) != len(self.migration_chain)
                or len(files) != len(declared)
                or any(item.origin != "candidate" for item in files)
                or {item.path: item.digest for item in files} != declared
            ):
                raise ValueError("build_migration_chain_file_mismatch")
        files = (*self.recipes, *self.locks, self.descriptor, self.compose, *self.context_files, *self.migrations)
        if self.config_schema:
            files += (self.config_schema,)
        identities = {}
        for item in files:
            identity = item.origin, item.path.casefold()
            if identity in identities and identities[identity] != item:
                raise ValueError("build_file_identity_conflict")
            identities[identity] = item
        return self

    def deployment_migrations(self) -> tuple[MigrationRevision, ...]:
        if self.migration_chain is None:
            return ()
        return self.migration_chain


class RequestBuildRequest(Contract):
    expected_version: Revision
    expected_control_revision: Revision
    expected_input_validity_revision: Revision
    candidate_id: Identifier
    input_set_ref: EngineeringRef
    definition: BuildDefinition

    @model_validator(mode="after")
    def check_input(self):
        expect_kind(self.input_set_ref, "input_set")
        return self


class BuildCommandResult(Contract):
    command_id: Identifier
    project_id: Identifier
    task_id: Identifier
    version: Revision
    control_revision: Revision
    input_validity_revision: Revision
    outcome: Literal["accepted", "rejected"]
    code: Identifier
    build_run_id: Identifier | None = None
    operation_id: Identifier | None = None
    request_digest: Digest | None = None
    build_input_digest: Digest | None = None

    @model_validator(mode="after")
    def check_acceptance(self):
        fields = (self.build_run_id, self.operation_id, self.request_digest, self.build_input_digest)
        if (
            self.outcome == "accepted" and any(value is None for value in fields)
            or self.outcome == "rejected" and any(value is not None for value in fields)
        ):
            raise ValueError("build_acceptance_binding_invalid")
        return self


class BuildHttpResult(Contract):
    status_code: Literal[202, 409, 422]
    body: BuildCommandResult
