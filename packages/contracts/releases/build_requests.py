"""构建请求、构建来源类型与统一的构建定义模型。"""

import re
from typing import Literal

from pydantic import Field, field_validator, model_validator

from packages.contracts.common.primitives import Contract, Digest, Identifier, Revision
from packages.contracts.common.references import EngineeringRef, expect_kind
from packages.contracts.projects.descriptor import (
    ProjectAcceptanceConfig,
    ProjectBackupConfig,
    ProjectMigrationConfig,
    ProjectPreviewConfig,
    ProjectServiceSpec,
    ServiceKey,
)
from packages.contracts.releases.migrations import MigrationRevision, is_revision_script, order_migration_chain
from packages.contracts.workspaces.git import content_digest, workspace_path

BUILD_REQUEST_SCHEMA = "build-request-r2"
BUILD_DEFINITION_SCHEMA = "build-definition-r6"
BuildSourceKind = Literal["source_revision", "candidate"]
BuildArtifactRole = ServiceKey
BuildPlatform = Literal["linux/amd64", "linux/arm64"]
BuildNetworkMode = Literal["online_cached", "strict_offline"]

_BUILD_ARG_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")


def validate_build_args(value: dict[str, str]) -> dict[str, str]:
    """校验编译期构建参数键值，确保键名合法且不含空字节。"""
    if len(value) > 64:
        raise ValueError("build_args_too_many")
    for key, item in value.items():
        if not isinstance(key, str) or not _BUILD_ARG_KEY_RE.fullmatch(key):
            raise ValueError("build_arg_name_invalid")
        if not isinstance(item, str) or len(item) > 4096 or "\x00" in item:
            raise ValueError("build_arg_value_invalid")
    return value


class BuildFileInput(Contract):
    """源码版本、开发候选或内置构建配方中的相对文件引用。"""

    origin: Literal["candidate", "source_revision", "controlled_recipe"] = "candidate"
    path: str
    digest: Digest

    @field_validator("path")
    @classmethod
    def check_path(cls, value: str) -> str:
        return workspace_path(value)


class BuildDefinition(Contract):
    schema_revision: Literal["build-definition-r6"] = BUILD_DEFINITION_SCHEMA
    recipes: tuple[BuildFileInput, ...] = Field(default=(), max_length=16)
    locks: tuple[BuildFileInput, ...] = Field(default=(), max_length=32)
    toolchain_refs: tuple[EngineeringRef, ...] = Field(default=(), max_length=8)
    base_image_refs: tuple[EngineeringRef, ...] = Field(default=(), max_length=16)
    platform: BuildPlatform = "linux/amd64"
    network_mode: BuildNetworkMode = "online_cached"
    build_args: dict[str, str] = Field(
        default_factory=dict, max_length=64, exclude_if=lambda value: not value,
    )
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
    acceptance_assets_ref: EngineeringRef | None = Field(
        default=None, exclude_if=lambda value: value is None,
    )
    parameter_set_ref: EngineeringRef | None = None
    output_roles: tuple[BuildArtifactRole, ...] = Field(min_length=1, max_length=16)

    @property
    def roles(self) -> tuple[BuildArtifactRole, ...]:
        return self.output_roles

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

    @field_validator("build_args")
    @classmethod
    def check_build_args(cls, value: dict[str, str]) -> dict[str, str]:
        return validate_build_args(value)

    @field_validator("migration_chain")
    @classmethod
    def check_chain(cls, value: tuple[MigrationRevision, ...] | None) -> tuple[MigrationRevision, ...] | None:
        return order_migration_chain(value) if value is not None else None

    @model_validator(mode="after")
    def check_bindings(self):
        for reference in (*self.toolchain_refs, *self.base_image_refs):
            expect_kind(reference, "artifact")
        expect_kind(self.runtime_contract_ref, "runtime")
        if self.acceptance_assets_ref is not None:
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
                or any(item.origin not in {"candidate", "source_revision"} for item in files)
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
    """项目级构建请求，按来源明确区分只读源码版本与开发候选。"""

    source_kind: BuildSourceKind = "source_revision"
    source_revision_id: Identifier | None = None
    task_id: Identifier | None = None
    candidate_id: Identifier | None = None
    expected_version: Revision | None = None
    expected_control_revision: Revision | None = None
    expected_input_validity_revision: Revision | None = None
    input_set_ref: EngineeringRef | None = None
    definition: BuildDefinition
    build_args: dict[str, str] = Field(
        default_factory=dict, max_length=64, exclude_if=lambda value: not value,
    )

    @field_validator("build_args")
    @classmethod
    def check_build_args(cls, value: dict[str, str]) -> dict[str, str]:
        return validate_build_args(value)

    @model_validator(mode="after")
    def check_input(self):
        task_fields = (
            self.task_id,
            self.candidate_id,
            self.expected_version,
            self.expected_control_revision,
            self.expected_input_validity_revision,
            self.input_set_ref,
        )
        if self.source_kind == "source_revision":
            if self.source_revision_id is None:
                raise ValueError("build_source_revision_required")
            if any(value is not None for value in task_fields):
                raise ValueError("build_source_revision_forbids_task_fields")
        else:
            if self.source_revision_id is not None:
                raise ValueError("build_candidate_forbids_source_revision_id")
            if any(value is None for value in task_fields):
                raise ValueError("build_candidate_task_fields_required")
            expect_kind(self.input_set_ref, "input_set")
            if self.definition.acceptance_assets_ref is None:
                raise ValueError("build_acceptance_assets_required")
        return self


class BuildCommandResult(Contract):
    command_id: Identifier
    project_id: Identifier
    source_kind: BuildSourceKind = "source_revision"
    source_revision_id: Identifier | None = None
    repository_id: Identifier | None = None
    task_id: Identifier | None = None
    version: Revision | None = None
    control_revision: Revision | None = None
    input_validity_revision: Revision | None = None
    outcome: Literal["accepted", "rejected"]
    code: Identifier
    build_run_id: Identifier | None = None
    operation_id: Identifier | None = None
    request_digest: Digest | None = None
    build_input_digest: Digest | None = None
    variant_digest: Digest | None = None

    @model_validator(mode="after")
    def check_acceptance(self):
        fields = (
            self.build_run_id,
            self.operation_id,
            self.request_digest,
            self.build_input_digest,
            self.variant_digest,
        )
        if (
            self.outcome == "accepted" and any(value is None for value in fields)
            or self.outcome == "rejected" and any(value is not None for value in fields)
        ):
            raise ValueError("build_acceptance_binding_invalid")
        task_fields = (self.task_id, self.version, self.control_revision, self.input_validity_revision)
        if self.source_kind == "source_revision":
            if any(value is not None for value in task_fields):
                raise ValueError("build_command_result_task_fields_forbidden")
            if self.outcome == "accepted" and (self.source_revision_id is None or self.repository_id is None):
                raise ValueError("build_command_result_source_revision_required")
        else:
            if any(value is None for value in task_fields):
                raise ValueError("build_command_result_task_fields_required")
            if self.outcome == "accepted" and (self.source_revision_id is None or self.repository_id is None):
                raise ValueError("build_command_result_source_revision_required")
        return self


class BuildHttpResult(Contract):
    status_code: Literal[202, 409, 422]
    body: BuildCommandResult
