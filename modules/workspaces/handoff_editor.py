"""Read the live manifest and one authorized text file for a workspace handoff."""

from contextlib import closing
from importlib import import_module

from sqlalchemy import select

from database.uow import UnitOfWork
from modules.agent_runtime.source_context import has_high_entropy_secret, secret_context_path
from modules.collaboration.facts import read_declaration
from modules.collaboration.guards import task_resource
from modules.collaboration.records import read_registered_reference
from modules.collaboration.tables import task_inputs, work_items
from modules.collaboration.writable_paths import read_writable_policy
from modules.identity.authorization import authorize_current
from modules.workspaces.file_operations import WorkspaceFileService
from modules.workspaces.handoff_gates import active_handoff
from modules.workspaces.operations import WorkspaceError, require_assigned_path
from modules.workspaces.queries import lock_workspace_read, workspace_record
from modules.workspaces.safe_paths import WorkspaceFileError, read_regular
from modules.workspaces.workspace_views import observe
from packages.contracts.workspaces.git import WorkspaceReadSpec, content_digest
from packages.contracts.workspaces.handoffs import WorkspaceEditorRequest, WorkspaceEditorView
from packages.contracts.workspaces.requests import MAX_UPLOAD_BYTES


def _editor_access(engine, actor, workspace_id, path):
    with UnitOfWork(engine) as uow:
        task, row = lock_workspace_read(uow, actor, workspace_id)
        authorize_current(uow, actor, task_resource(task), "workspace.write")
        workspace = workspace_record(row)
        if workspace.files is None:
            raise WorkspaceError("workspace_not_materialized")
        if path is not None:
            handoff = active_handoff(uow.connection, workspace_id)
            if (handoff is None or handoff.state != "human_owned"
                    or handoff.human_user_id != actor.principal.subject_id):
                raise WorkspaceError("workspace_write_ownership_conflict")
            item = uow.connection.execute(select(work_items.c.run_requirements_json, work_items.c.state).where(
                work_items.c.task_id == task["task_id"], work_items.c.work_item_id == workspace.binding.work_item_id,
            )).one()
            if item.state not in {"ready", "running", "submitted"}:
                raise WorkspaceError("workspace_work_item_closed")
            writable_globs, protected_globs = read_writable_policy(
                uow.connection, task["project_id"], read_declaration(uow.connection, task),
            )
            require_assigned_path(writable_globs, item.run_requirements_json, path, protected_globs=protected_globs)
        key = uow.connection.scalar(select(task_inputs.c.input_set_key).where(
            task_inputs.c.task_id == task["task_id"],
            task_inputs.c.input_validity_revision == task["input_validity_revision"],
        ))
        if key is None:
            raise WorkspaceError("workspace_input_not_current")
        inputs = read_registered_reference(uow.connection, task["project_id"], key)
        spec = WorkspaceReadSpec(binding=workspace.binding, materialization_operation_id=workspace.files.operation_id)
        return spec, inputs.reference, (task["version"], task["control_revision"], task["input_validity_revision"])


def read_workspace_editor(engine, actor, workspace_id, request: WorkspaceEditorRequest) -> WorkspaceEditorView:
    if actor.principal.kind != "human" or actor.authentication_source != "device_session":
        raise WorkspaceError("workspace_handoff_human_required", status_code=403)
    path = request.path
    if path is not None and secret_context_path(path):
        raise WorkspaceError("workspace_code_secret_path", status_code=403)
    access = _editor_access(engine, actor, workspace_id, path)
    spec, input_set_ref, _ = access
    registry_module = import_module("services.dev-runner.engineering_registry")
    entry = text = None
    try:
        registry = registry_module.EngineeringRegistry(registry_module.load_registration())
        with (
            registry.admit(0) as storage,
            closing(WorkspaceFileService(storage.workspace_root, None, lambda _: spec)) as service,
            service.open_read(spec.materialization_operation_id) as (files, _),
        ):
            current = observe(files)
            if path is not None:
                entry = next((item for item in current.manifest.files if item.path == path), None)
            if entry is not None:
                if entry.size_bytes > MAX_UPLOAD_BYTES:
                    raise WorkspaceError("workspace_code_file_too_large")
                raw = read_regular(files, entry.path, MAX_UPLOAD_BYTES)
    except WorkspaceFileError as error:
        raise WorkspaceError(error.code) from None
    except (OSError, registry_module.DevelopmentStorageError, registry_module.EngineeringRegistryError):
        raise WorkspaceError("workspace_reader_unavailable", status_code=503) from None
    if entry is not None:
        if content_digest(raw) != entry.content_digest:
            raise WorkspaceError("workspace_file_changed")
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            raise WorkspaceError("workspace_code_not_text") from None
        if "\x00" in text:
            raise WorkspaceError("workspace_code_not_text")
        if has_high_entropy_secret(text):
            raise WorkspaceError("workspace_edit_secret_content", status_code=403)
    if _editor_access(engine, actor, workspace_id, path) != access:
        raise WorkspaceError("workspace_revision_conflict")
    return WorkspaceEditorView(input_set_ref=input_set_ref, binding=spec.binding, manifest_digest=current.digest,
                               file=entry, content_utf8=text)
