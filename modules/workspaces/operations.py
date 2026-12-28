"""Immutable workspace operation intents and current execution gates."""

import hashlib
from typing import NamedTuple

import rfc8785
from pydantic import model_validator
from sqlalchemy import func, select

from database.commands import get_by_id
from database.uow import require_transaction
from modules.tasks.command_support import lock_task_access
from modules.common.errors import TaskBoundaryError
from modules.tasks.guards import check_ordinary_progress
from modules.tasks.initial_inputs import validate_initial_input_set
from modules.tasks.records import read_fact_source, read_registered_reference, reference_key
from modules.tasks.tables import task_inputs
from modules.repositories.task_source import matches_task_source, task_source
from modules.tasks.work_item_mutations import workspace_operation_item
from modules.tasks.writable_paths import DEFAULT_PROTECTED_GLOBS, is_path_allowed
from modules.execution.operation_index import engineering_operations
from modules.identity.actors import actor_for_command
from modules.repositories.receipts import latest_registered_import_row, read_source_registration
from modules.repositories.revisions import find_source_revision_by_commit
from modules.sync.tables import event_log
from modules.workspaces.tables import workspaces
from packages.contracts.common.primitives import Contract, Identifier, Revision
from packages.contracts.common.references import EngineeringRef
from packages.contracts.identity.auth import ResourceScope
from packages.contracts.tasks.control import OperationClosureFact
from packages.contracts.tasks.facts import ResourcePolicyMetadata
from packages.contracts.workspaces.git import (
    WORKSPACE_FILE_OPERATION_SCHEMA,
    WORKSPACE_OPERATION_SCHEMA,
    RegisteredGitSource,
    WorkspaceBinding,
    WorkspaceMutationSpec,
    content_digest,
)
from packages.contracts.workspaces.records import workspace_metadata_digest
from packages.contracts.workspaces.requests import WorkspaceCommandResult, WorkspaceRequest

OPERATION_SCHEMA = "workspace-operation-event-r2"
REQUEST_SCHEMAS = {kind: "workspace-" + kind + "-r1" for kind in ("create", "materialize", "mutate", "candidate")}


class WorkspaceError(TaskBoundaryError):
    """Fixed reason codes only, with no filesystem/database diagnostics."""


class WorkspaceOperationIntent(Contract):
    request: WorkspaceRequest
    result: WorkspaceCommandResult
    work_item_revision: Revision
    owner_session_id: Identifier | None
    materialization_operation_id: Identifier | None = None
    runtime_scope_id: Identifier | None = None
    composition_command_id: Identifier | None = None

    @model_validator(mode="after")
    def check_operation(self):
        result = self.result
        if (result.outcome != "accepted" or result.kind == "create" or result.kind != self.request.kind
                or result.input_set_ref != self.request.input_set_ref):
            raise ValueError("workspace_operation_intent_invalid")
        if (result.kind != "materialize") != (self.materialization_operation_id is not None):
            raise ValueError("workspace_materialization_binding_invalid")
        if (result.kind == "candidate") != (self.runtime_scope_id is not None):
            raise ValueError("workspace_runtime_scope_binding_invalid")
        return self


def operation_identity(kind, command_id):
    return "workspace-" + kind + "-" + command_id


def mutation_spec(intent, content):
    request, binding = intent.request, intent.result.binding
    if request.kind != "mutate":
        raise WorkspaceError("workspace_operation_kind_invalid")
    try:
        spec = WorkspaceMutationSpec(
            binding=binding, materialization_operation_id=intent.materialization_operation_id,
            action=request.action, path=request.path, expected_manifest_digest=request.expected_manifest_digest,
            expected_file=request.expected_file, content=content,
            mode=request.replacement.mode if request.replacement else None,
            create_parents=getattr(request, "create_parents", False),
        )
    except ValueError:
        raise WorkspaceError("workspace_mutation_content_mismatch") from None
    if spec.replacement != request.replacement:
        raise WorkspaceError("workspace_mutation_content_mismatch")
    return spec


def candidate_spec(intent):
    from packages.contracts.workspaces.candidates import CandidateFreezeSpec

    return CandidateFreezeSpec(
        binding=intent.result.binding, materialization_operation_id=intent.materialization_operation_id,
        candidate_id="candidate-" + intent.result.command_id,
        expected_manifest_digest=intent.request.expected_manifest_digest, runtime_scope_id=intent.runtime_scope_id,
    )


def operation_request_digest(intent):
    result, request = intent.result, intent.request
    if result.kind == "materialize":
        return workspace_metadata_digest(result.binding)
    if result.kind == "candidate":
        from packages.contracts.workspaces.candidates import candidate_freeze_digest

        return candidate_freeze_digest(candidate_spec(intent))
    payload = {
        "schema_revision": WORKSPACE_FILE_OPERATION_SCHEMA, "binding": result.binding.model_dump(mode="json"),
        "materialization_operation_id": intent.materialization_operation_id, "action": request.action,
        "path": request.path, "expected_manifest_digest": request.expected_manifest_digest,
        "expected_file": request.expected_file.model_dump() if request.expected_file else None,
        "replacement": request.replacement.model_dump() if request.replacement else None,
    }
    if getattr(request, "create_parents", False):
        payload["create_parents"] = True
    return content_digest(rfc8785.dumps(payload))


def read_workspace_operation(connection, operation_id):
    """Internal lookup; callers must authorize before returning any result."""
    require_transaction(connection)
    op = engineering_operations.c
    event = connection.execute(select(event_log).join(
        engineering_operations, op.record_id == event_log.c.event_id,
    ).where(
        op.operation_id == operation_id, op.kind == "workspace",
    )).mappings().one_or_none()
    if event is None:
        raise WorkspaceError("workspace_operation_not_found", status_code=404)
    return _validate_workspace_operation(connection, event, operation_id), event["created_at"]


def _validate_workspace_operation(connection, event, expected_operation_id=None):
    try:
        value = WorkspaceOperationIntent.model_validate(event["payload"])
        result, request = value.result, value.request
        command_id = result.command_id
        command = get_by_id(connection, command_id)
        if command is None:
            raise ValueError
        envelope = command.envelope
        from modules.workspaces.commands import workspace_command_digest

        scope = ResourceScope(project_id=result.binding.project_id, resource_kind="task", resource_id=result.task_id)
        action = "candidate.submit" if request.kind == "candidate" else "workspace.write"
        if not all((
            event["command_id"] == command_id == result.command_id,
            event["event_id"] == "workspace-intent-" + command_id,
            event["project_id"] == result.binding.project_id, event["aggregate_kind"] == "workspace",
            event["aggregate_id"] == result.workspace_id, event["aggregate_version"] == result.binding.workspace_revision,
            event["schema_version"] == OPERATION_SCHEMA, event["event_type"] == "workspace.operation_accepted",
            command.status_code == 202, command.result == result.model_dump(mode="json"),
            envelope.scope == scope, envelope.target == scope, envelope.action == action,
            envelope.request_schema_revision == REQUEST_SCHEMAS[request.kind],
            envelope.expected_resource_revision == request.expected_version,
            envelope.request_digest == workspace_command_digest(envelope, request, result.workspace_id),
            result.version == request.expected_version + 1,
            result.control_revision == request.expected_control_revision,
            result.input_validity_revision == request.expected_input_validity_revision,
            result.binding.workspace_revision == request.expected_workspace_revision,
            result.binding.write_generation == request.expected_write_generation,
            result.operation_id == operation_identity(request.kind, command_id),
            expected_operation_id is None or result.operation_id == expected_operation_id,
            result.request_digest == operation_request_digest(value),
        )):
            raise ValueError
    except (ValueError, TypeError, KeyError):
        raise WorkspaceError("workspace_operation_intent_invalid") from None
    return value


def read_workspace_row(connection, workspace_id, *, for_update=False):
    require_transaction(connection)
    if for_update:
        # API owns INSERT but no mutable Workspace columns. PostgreSQL row-lock
        # SELECTs require UPDATE privilege; an advisory lock preserves that role
        # boundary. The caller already holds the owning Task row lock.
        digest = hashlib.sha256(rfc8785.dumps(["cloudhelm.workspace.v1", workspace_id])).digest()
        connection.execute(select(func.pg_advisory_xact_lock(int.from_bytes(digest[:8], "big", signed=True))))
    statement = select(workspaces).where(workspaces.c.workspace_id == workspace_id)
    row = connection.execute(statement).mappings().one_or_none()
    if row is None:
        raise WorkspaceError("workspace_not_found", status_code=404)
    return row


class EngineeringSource(NamedTuple):
    source: RegisteredGitSource
    source_ref: EngineeringRef
    source_revision_id: str
    writable_globs: tuple[str, ...]
    protected_globs: tuple[str, ...] = DEFAULT_PROTECTED_GLOBS


def current_engineering_input(connection, task, input_set_ref):
    row = connection.execute(select(task_inputs).where(
        task_inputs.c.task_id == task["task_id"],
        task_inputs.c.input_validity_revision == task["input_validity_revision"],
    )).mappings().one_or_none()
    if row is None or row["input_set_key"] != reference_key(task["project_id"], input_set_ref):
        raise WorkspaceError("workspace_input_not_current")
    inputs, source = validate_initial_input_set(connection, task, input_set_ref)
    records = [inputs, source, *(read_registered_reference(connection, task["project_id"], reference)
                                for reference in inputs.metadata.input_set.references)]
    for record in records:
        if read_fact_source(connection, task["project_id"], record.source_id).purpose != "product":
            raise WorkspaceError("workspace_product_input_required")
    policy = next(record.metadata for record in records if isinstance(record.metadata, ResourcePolicyMetadata))
    if policy.task_mode == "read_only":
        raise WorkspaceError("deployment_analysis_read_only", status_code=403)
    if "workspace.write" not in policy.allowed_capabilities:
        raise WorkspaceError("workspace_write_not_authorized", status_code=403)
    if row["source_key"] != reference_key(task["project_id"], source.reference):
        raise WorkspaceError("workspace_source_input_mismatch")
    imported = latest_registered_import_row(
        connection, task["project_id"], repository_id=source.reference.object_id,
    )
    registration = read_source_registration(connection, imported) if imported is not None else None
    if registration is None or not matches_task_source(connection, task["task_id"], registration, source.reference):
        raise WorkspaceError("workspace_registered_source_required")
    resolved_source = task_source(connection, task["task_id"], registration.source_record.source)
    base_commit = task["rework_base_commit"] or source.reference.revision
    source_rev = find_source_revision_by_commit(
        connection,
        task["project_id"],
        resolved_source.source_id,
        base_commit,
        subdirectory=resolved_source.source_prefix,
    )
    if source_rev is None:
        raise WorkspaceError("workspace_source_revision_not_registered")
    return EngineeringSource(
        resolved_source,
        source.reference,
        source_rev.source_revision_id,
        policy.writable_globs,
        policy.protected_globs,
    )


def require_assigned_path(
    policy: ResourcePolicyMetadata | tuple[str, ...] | tuple[tuple[str, ...], tuple[str, ...]],
    requirements,
    path: str,
    *,
    protected_globs: tuple[str, ...] | None = None,
) -> None:
    if isinstance(policy, ResourcePolicyMetadata):
        project_globs = policy.writable_globs
        effective_protected = policy.protected_globs if protected_globs is None else protected_globs
    elif (isinstance(policy, tuple) and len(policy) == 2
          and isinstance(policy[0], tuple) and isinstance(policy[1], tuple)):
        project_globs, default_protected = policy
        effective_protected = default_protected if protected_globs is None else protected_globs
    else:
        project_globs = tuple(policy)
        effective_protected = DEFAULT_PROTECTED_GLOBS if protected_globs is None else protected_globs
    if not is_path_allowed(path, project_globs, effective_protected):
        raise WorkspaceError("workspace_path_not_assigned")
    assignment = requirements.get("assignment")
    if assignment is not None:
        assigned_globs = assignment.get("writable_globs") or ()
        if not is_path_allowed(path, assigned_globs, effective_protected):
            raise WorkspaceError("workspace_path_not_assigned")
    elif requirements.get("writable_globs"):
        if not is_path_allowed(path, tuple(requirements["writable_globs"]), effective_protected):
            raise WorkspaceError("workspace_path_not_assigned")


def resolve_workspace_operation_in_uow(uow, operation_id, *, reconciliation=False):
    """Reconciliation permits original-result queries only, never a new side effect."""
    intent, _ = read_workspace_operation(uow.connection, operation_id)
    actor = actor_for_command(uow, intent.result.command_id)
    action = "candidate.submit" if intent.request.kind == "candidate" else "workspace.write"
    task, authorization = lock_task_access(uow, actor, intent.result.task_id, action)
    workspace = read_workspace_row(uow.connection, intent.result.workspace_id, for_update=True)
    if workspace["task_id"] != task["task_id"]:
        raise WorkspaceError("workspace_task_binding_mismatch")
    if not reconciliation:
        from modules.workspaces.handoff_gates import require_workspace_writer

        require_workspace_writer(uow.connection, workspace, actor, intent.request.kind, executing=True)
        check_ordinary_progress(
            task, expected_version=task["version"],
            expected_control_revision=intent.request.expected_control_revision,
            expected_input_validity_revision=intent.request.expected_input_validity_revision,
            allowed_states=("draft", "active"),
        )
        registration = current_engineering_input(uow.connection, task, intent.request.input_set_ref)
        if WorkspaceBinding.model_validate(workspace["binding_json"]) != intent.result.binding:
            raise WorkspaceError("workspace_operation_binding_stale")
        item = workspace_operation_item(uow.connection, task, workspace["work_item_id"],
                                        intent.work_item_revision, intent.owner_session_id)
        if item is None:
            raise WorkspaceError("work_item_revision_conflict")
        if intent.composition_command_id:
            from modules.workflow.hooks import require_hook

            require_hook("integration.require_composition_workspace")(
                uow.connection, task, intent.result.binding, intent.composition_command_id,
                path=intent.request.path if intent.request.kind == "mutate" else None,
            )
        elif intent.request.kind == "mutate":
            require_assigned_path(
                (registration.writable_globs, registration.protected_globs), item["run_requirements_json"],
                intent.request.path,
            )
        from modules.workspaces.receipts import read_workspace_registration

        if read_workspace_registration(uow.connection, intent) is not None:
            raise WorkspaceError("workspace_operation_already_registered")
    return intent, task, workspace, authorization


def pending_workspace_operations(connection, task_id):
    """Project only real accepted intents lacking a verified physical terminal fact."""
    require_transaction(connection)
    from modules.workspaces.receipts import read_workspace_registration

    # Stream history, but bound only unresolved operations. An exact receipt
    # must pass the original checks before it can remove an intent from the gate.
    op = engineering_operations.c
    statement = select(event_log, op.operation_id).join(
        engineering_operations, op.record_id == event_log.c.event_id,
    ).where(
        op.kind == "workspace", op.owner_kind == "task", op.owner_id == task_id,
    ).order_by(op.operation_id).execution_options(yield_per=128)
    pending = []
    with connection.execute(statement) as rows:
        for event in rows.mappings():
            intent = _validate_workspace_operation(connection, event, event["operation_id"])
            if read_workspace_registration(connection, intent) is not None:
                continue
            if len(pending) == 128:
                raise WorkspaceError("workspace_operation_scope_too_large")
            reference = EngineeringRef(
                kind="operation", object_id=intent.result.operation_id, revision=WORKSPACE_OPERATION_SCHEMA,
                authority="workspaces", digest=intent.result.request_digest, digest_algorithm="sha256",
            )
            pending.append(OperationClosureFact(operation_ref=reference, owner_kind="task", owner_id=task_id,
                                                affects_completion=True, closure="unknown"))
    return tuple(pending)
