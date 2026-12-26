"""Read bounded current diffs through the same registered workspace file service."""

from importlib import import_module

from sqlalchemy import select

from database.uow import UnitOfWork
from modules.collaboration.errors import TaskBoundaryError
from modules.collaboration.guards import task_resource
from modules.collaboration.task_source import task_source
from modules.identity.authorization import authorize_current
from modules.projects.source_tables import project_git_sources
from modules.workspaces.file_operations import WorkspaceFileService
from modules.workspaces.git_objects import GitObjectStore
from modules.workspaces.handoff_gates import read_handoff
from modules.workspaces.queries import lock_workspace_read
from modules.workspaces.safe_paths import WorkspaceFileError, read_regular
from modules.workspaces.workspace_views import file_parent
from packages.contracts.projects.descriptor import (
    DESCRIPTOR_FILENAME,
    MAX_DESCRIPTOR_BYTES,
    ProjectDescriptor,
    parse_project_descriptor_bytes,
)
from packages.contracts.workspaces.git import RegisteredGitSource
from packages.contracts.workspaces.records import workspace_metadata_digest
from .handoff_files import handoff_patches
from .source_context import safe_context_text, secret_context_path


def read_returned_diff(engine, actor, workspace_id, handoff_id):
    with UnitOfWork(engine) as uow:
        task, _ = lock_workspace_read(uow, actor, workspace_id)
        authorize_current(uow, actor, task_resource(task), "operation.query")
        record = read_handoff(uow.connection, handoff_id)
        if record.workspace_id != workspace_id or record.task_id != task["task_id"]:
            raise TaskBoundaryError("workspace_handoff_not_found", status_code=404)
        if record.returned is None:
            raise TaskBoundaryError("workspace_handoff_return_not_registered")
    result = read_task_workspace_diff(engine, record.return_spec, handoff=record)
    with UnitOfWork(engine) as uow:
        task, _ = lock_workspace_read(uow, actor, workspace_id)
        authorize_current(uow, actor, task_resource(task), "operation.query")
    return result


def read_task_workspace_diff(engine, spec, *, handoff=None):
    with UnitOfWork(engine) as uow:
        row = uow.connection.execute(select(project_git_sources).where(
            project_git_sources.c.project_id == spec.binding.project_id,
            project_git_sources.c.source_id == spec.binding.source_id,
            project_git_sources.c.source_revision == spec.binding.source_revision)).mappings().one()
        source = RegisteredGitSource.model_validate(row["source_json"])
        if workspace_metadata_digest(source) != row["source_digest"]:
            raise TaskBoundaryError("git_source_record_invalid")
        source = task_source(uow.connection, spec.binding.task_id, source)
    registry_module = import_module("services.dev-runner.engineering_registry")
    try:
        registry = registry_module.EngineeringRegistry(registry_module.load_registration())
        with registry.admit(0) as storage:
            git = GitObjectStore(storage.git_root)
            service = None
            try:
                git.register_source(source)
                if handoff is not None:
                    _, patches = handoff_patches(storage.workspace_root, git, handoff)
                    return {"workspace_id": spec.binding.workspace_id, "work_item_id": spec.binding.work_item_id,
                            "files": patches, "truncated": len(patches) < len(handoff.changes)
                            or any(item["truncated"] for item in patches)}
                service = WorkspaceFileService(storage.workspace_root, git, lambda _: spec)
                status = service.status(spec.materialization_operation_id)
                changes = [change for change in status.changes if not secret_context_path(change.path)]
                files, total = [], 0
                for change in changes[:16]:
                    diff = service.diff(spec.materialization_operation_id, change.path,
                                        expected_manifest_digest=status.current_manifest_digest)
                    filtered = safe_context_text(diff.patch)
                    patch = ("[REDACTED]" if filtered != diff.patch else diff.patch).encode("utf-8")
                    limit = min(8192, 32768 - total)
                    text = patch[:limit].decode("utf-8", errors="ignore")
                    total += len(text.encode("utf-8"))
                    files.append({"path": change.path, "patch": text, "binary": diff.binary,
                        "truncated": diff.truncated or len(patch) > limit,
                        "reason_code": "output_limit" if len(patch) > limit else diff.reason_code})
                return {"workspace_id": spec.binding.workspace_id, "work_item_id": spec.binding.work_item_id, "files": files,
                        "truncated": status.changes_truncated or len(changes) > 16
                        or any(item["truncated"] for item in files)}
            finally:
                if service is not None:
                    service.close()
                git.close()
    except WorkspaceFileError as error:
        raise TaskBoundaryError(error.code) from None
    except (OSError, registry_module.DevelopmentStorageError, registry_module.EngineeringRegistryError):
        raise TaskBoundaryError("agent_workspace_reader_unavailable") from None


def read_task_workspace_descriptor(spec) -> ProjectDescriptor | None:
    """Best-effort read of optional workspace cloudhelm.project.json outside DB transactions."""
    registry_module = import_module("services.dev-runner.engineering_registry")
    try:
        registration = registry_module.load_registration()
        if registration is None:
            return None
        registry = registry_module.EngineeringRegistry(registration)
        with registry.admit(0) as storage:
            service = WorkspaceFileService(storage.workspace_root, None, lambda _: spec)
            try:
                with service.open_read(spec.materialization_operation_id) as (files, _binding):
                    with file_parent(files, DESCRIPTOR_FILENAME) as (parent, leaf):
                        raw = read_regular(parent, leaf, MAX_DESCRIPTOR_BYTES)
                return parse_project_descriptor_bytes(raw)
            finally:
                service.close()
    except (OSError, ValueError, WorkspaceFileError, registry_module.EngineeringRegistryError):
        return None
