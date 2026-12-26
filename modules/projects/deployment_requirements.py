"""按确定的只读源码版本（SourceRevision）核对项目归属，并在事务外检查部署要求与逐服务配置清单。"""

from contextlib import closing
from importlib import import_module

from sqlalchemy import select

from database.uow import UnitOfWork
from modules.collaboration.errors import TaskBoundaryError
from modules.delivery.deployment_requirements import inspect_compose_requirements
from modules.projects.deployment_inventory import inspect_inventory, restricted_path
from modules.repositories.commands import current_project_access
from modules.repositories.operations import SourceImportError
from modules.repositories.revisions import read_source_revision
from modules.repositories.tables import source_revisions
from modules.workspaces.git_objects import GitObjectStore
from modules.workspaces.safe_paths import WorkspaceFileError
from packages.contracts.projects.deployment_requirements import (
    DeploymentIssue,
    DeploymentRequirements,
    DeploymentRequirementsRequest,
)
from packages.contracts.projects.descriptor import DESCRIPTOR_FILENAME


def _resolve_revision_in_uow(uow, actor, project_id: str, source_revision_id: str):
    current_project_access(uow, actor, project_id)
    resolved = read_source_revision(uow.connection, project_id, source_revision_id)
    commits = tuple(dict.fromkeys(uow.connection.scalars(
        select(source_revisions.c.commit_sha)
        .where(
            source_revisions.c.project_id == project_id,
            source_revisions.c.repository_id == resolved.record.repository_id,
        )
        .order_by(source_revisions.c.created_at.desc(), source_revisions.c.source_revision_id.desc())
        .limit(64)
    ).all()))
    if resolved.record.commit_sha not in commits:
        commits = (resolved.record.commit_sha, *commits)
    return resolved, commits


def read_deployment_requirements(
    engine,
    registration,
    actor,
    project_id: str,
    source_revision_id: str,
    request: DeploymentRequirementsRequest,
) -> DeploymentRequirements:
    """按已登记的只读 SourceRevision 读取源码并检查 Compose 部署要求。"""
    with UnitOfWork(engine) as uow:
        resolved, commits = _resolve_revision_in_uow(uow, actor, project_id, source_revision_id)
    record = resolved.record
    registry = import_module("services.dev-runner.engineering_registry")
    services = ()
    config_manifest = ()
    build_args = ()
    config_hints = ()
    compose_digest = None
    try:
        with (
            registry.EngineeringRegistry(registration).admit(0) as storage,
            closing(GitObjectStore(storage.git_root)) as git,
        ):
            git.register_source(resolved.source)
            with git.open_revision(
                resolved.source, record.source_revision_id, record.commit_sha,
            ) as (tree, read_file):
                if (
                    tree.tree_id != record.tree_id
                    or tree.manifest_digest != record.file_manifest_digest
                ):
                    raise SourceImportError("source_registration_fact_invalid")
                files = {entry.path: entry for entry in tree.files if not restricted_path(entry.path)}
                inventory, descriptor = inspect_inventory(
                    files, read_file, request.compose_path, draft=request.compose_draft is not None,
                )
                path = inventory.compose_path
                issues = list(inventory.issues)
                raw = None
                if path and request.compose_draft is not None:
                    raw = request.compose_draft.encode("utf-8")
                elif path in files and files[path].size_bytes > 65536:
                    issues.append(DeploymentIssue(
                        source="compose",
                        path=path,
                        field="$",
                        code="compose_too_large",
                        message="Compose 文件超过 64 KiB，请精简后再检查。",
                    ))
                elif path in files:
                    raw = read_file(files[path])
                if raw is not None and path:
                    compiled = inspect_compose_requirements(
                        raw,
                        path=path,
                        descriptor=descriptor,
                        files=files,
                        read_file=read_file,
                    )
                    services = compiled.services
                    issues.extend(compiled.issues)
                    config_manifest = compiled.config_manifest
                    build_args = compiled.build_args
                    config_hints = compiled.config_hints
                    compose_digest = compiled.compose_digest
    except WorkspaceFileError:
        raise TaskBoundaryError("source_commit_unavailable", status_code=409) from None
    except (OSError, registry.DevelopmentStorageError, registry.EngineeringRegistryError):
        raise TaskBoundaryError("source_storage_unavailable", status_code=503) from None

    if inventory.preview is not None and services:
        try:
            inventory.preview.check_services({service.name for service in services})
        except ValueError:
            issues.append(DeploymentIssue(
                source="project",
                path=DESCRIPTOR_FILENAME,
                field="preview.entry_service",
                code="preview_service_missing",
                message="预览入口服务未在 Compose 的 services 中声明。",
            ))

    return DeploymentRequirements(
        project_id=project_id,
        operation_id=record.origin_operation_id or record.source_revision_id,
        source_revision_id=record.source_revision_id,
        commit=record.commit_sha,
        registered_commits=commits,
        manifest_digest=tree.manifest_digest,
        compose_digest=compose_digest,
        services=services,
        config_manifest=config_manifest,
        build_args=build_args,
        config_hints=config_hints,
        issues=tuple(issues),
        **inventory.model_dump(exclude={"issues"}),
    )
