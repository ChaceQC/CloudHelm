"""已登记源码的部署要求。只返回文件位置与检查结论。"""

from typing import Literal

from pydantic import Field, field_validator

from packages.contracts.common.primitives import Contract, Digest, Identifier
from packages.contracts.projects.descriptor import ProjectAcceptanceConfig, ProjectPreviewConfig
from packages.contracts.releases.compose import ConfigHint, ServiceConfigRequirement
from packages.contracts.workspaces.git import GitObjectId, workspace_path


class DeploymentRequirementsRequest(Contract):
    commit: GitObjectId | None = None
    compose_path: str | None = None
    compose_draft: str | None = Field(default=None, max_length=65536, repr=False)

    @field_validator("compose_path")
    @classmethod
    def check_compose_path(cls, value):
        return workspace_path(value) if value is not None else None


class DeploymentIssue(Contract):
    source: Literal["project", "compose", "runner", "remote"]
    path: str
    field: str
    code: str
    message: str


class DeploymentInventory(Contract):
    application_dirs: tuple[str, ...]
    deployment_files: tuple[str, ...]
    dependency_files: tuple[str, ...]
    descriptor_status: Literal["missing", "invalid", "restricted", "valid"]
    compose_path: str | None
    selection: Literal["descriptor", "candidate", "manual", "draft", "none"]
    preview: ProjectPreviewConfig | None = None
    acceptance: ProjectAcceptanceConfig | None = None
    suggested_descriptor: dict[str, object] | None = None
    issues: tuple[DeploymentIssue, ...]


class DeploymentService(Contract):
    name: str
    image_source: Literal["build", "image", "missing"]
    depends_on: tuple[str, ...]
    ports: tuple[str, ...]


class DeploymentRequirements(DeploymentInventory):
    project_id: Identifier
    operation_id: Identifier
    commit: GitObjectId
    registered_commits: tuple[GitObjectId, ...]
    manifest_digest: Digest
    source_revision_id: Identifier | None = None
    compose_digest: Digest | None = None
    services: tuple[DeploymentService, ...]
    config_manifest: tuple[ServiceConfigRequirement, ...] = ()
    build_args: tuple[ServiceConfigRequirement, ...] = ()
    config_hints: tuple[ConfigHint, ...] = ()
