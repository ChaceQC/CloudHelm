"""在事务内核对项目与登记来源，在事务外读取指定提交。"""

from contextlib import closing
from importlib import import_module

from sqlalchemy import select

from database.uow import UnitOfWork
from modules.collaboration.errors import TaskBoundaryError
from modules.collaboration.fact_tables import task_reference_records
from modules.collaboration.records import read_registered_reference
from modules.delivery.deployment_requirements import inspect_compose
from modules.projects.deployment_inventory import inspect_inventory, restricted_path
from modules.projects.source_commands import current_project_access
from modules.projects.source_operations import SourceImportError, read_import_intent
from modules.projects.source_producer import source_import_producer_id
from modules.projects.source_receipts import read_source_registration_event
from modules.workspaces.git_objects import GitObjectStore
from modules.workspaces.safe_paths import WorkspaceFileError
from packages.contracts.projects.deployment_requirements import (
    DeploymentIssue,
    DeploymentRequirements,
    DeploymentRequirementsRequest,
)
from packages.contracts.projects.descriptor import DESCRIPTOR_FILENAME
from packages.contracts.tasks.facts import SourceMetadata


def _registered_source(uow, actor, project_id, operation_id, commit):
    current_project_access(uow, actor, project_id)
    db = uow.connection
    row, spec = read_import_intent(db, operation_id)
    if row["project_id"] != project_id:
        raise SourceImportError("source_import_not_found")
    event = read_source_registration_event(db, row)
    if event is None:
        raise SourceImportError("source_import_not_registered")
    if event.receipt.source != spec.source:
        raise SourceImportError("source_registration_fact_invalid")

    producer_id = source_import_producer_id(event.registration.source_record.registered_by_command_id)
    refs = task_reference_records.c
    records = dict(db.execute(select(refs.revision, refs.reference_key).where(
        refs.project_id == project_id, refs.source_id == producer_id,
        refs.reference_kind == "source", refs.object_id == spec.source.source_id, refs.authority == "projects",
    ).order_by(refs.registered_at.desc())).all())
    if commit and commit != event.receipt.import_commit:
        if commit not in records:
            raise TaskBoundaryError("source_commit_not_registered", status_code=404)
        record = read_registered_reference(db, project_id, records[commit])
        if not isinstance(record.metadata, SourceMetadata) or record.metadata.commit != commit:
            raise SourceImportError("source_registration_fact_invalid")
    return event.receipt, tuple(records)


def read_deployment_requirements(engine, registration, actor, project_id, operation_id,
                                 request: DeploymentRequirementsRequest) -> DeploymentRequirements:
    with UnitOfWork(engine) as uow:
        receipt, commits = _registered_source(uow, actor, project_id, operation_id, request.commit)
    commit = request.commit or receipt.import_commit
    registry = import_module("services.dev-runner.engineering_registry")
    try:
        with (registry.EngineeringRegistry(registration).admit(0) as storage,
              closing(GitObjectStore(storage.git_root)) as git):
            git.register_source(receipt.source)
            with git.open_commit(receipt.source, commit) as (tree, read_file):
                if commit == receipt.import_commit and tree.manifest_digest != receipt.manifest_digest:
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
                    issues.append(DeploymentIssue(source="compose", path=path, field="$", code="compose_too_large",
                                                  message="Compose 文件超过 64 KiB，请精简后再检查。"))
                elif path in files:
                    raw = read_file(files[path])
    except WorkspaceFileError:
        raise TaskBoundaryError("source_commit_unavailable", status_code=409) from None
    except (OSError, registry.DevelopmentStorageError, registry.EngineeringRegistryError):
        raise TaskBoundaryError("source_storage_unavailable", status_code=503) from None

    services = ()
    if raw is not None:
        services, diagnostics = inspect_compose(path, raw, set(files), descriptor=descriptor)
        issues.extend(diagnostics)
        if inventory.preview is not None and services:
            try:
                inventory.preview.check_services({service.name for service in services})
            except ValueError:
                issues.append(DeploymentIssue(
                    source="project", path=DESCRIPTOR_FILENAME, field="preview.entry_service",
                    code="preview_service_missing", message="预览入口服务未在 Compose 的 services 中声明。",
                ))
    return DeploymentRequirements(
        project_id=project_id, operation_id=operation_id, commit=commit, registered_commits=commits,
        manifest_digest=tree.manifest_digest, services=services, issues=tuple(issues),
        **inventory.model_dump(exclude={"issues"}),
    )
