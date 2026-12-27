"""Explicit review of the development input invalidated by one workspace return."""

from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.engine import Engine

from database.commands import lock_and_get, save_result
from database.uow import UnitOfWork
from modules.collaboration.command_support import TaskCommandContext
from modules.collaboration.facts import read_declaration
from modules.collaboration.guards import check_task_revisions, task_resource
from modules.collaboration.input_commands import advance_reviewed_handoff_input
from modules.collaboration.tables import work_items
from modules.collaboration.work_item_mutations import continue_handoff_submissions
from modules.collaboration.writable_paths import read_writable_policy
from modules.identity.actors import Actor
from modules.identity.authorization import authorize_current
from modules.sync.events import append_event
from modules.sync.tables import event_log
from modules.workspaces.handoff_gates import read_handoff
from modules.workspaces.operations import WorkspaceError, require_assigned_path
from modules.workspaces.queries import lock_workspace_read
from packages.contracts.common.primitives import Contract, Digest, Identifier, Revision
from packages.contracts.identity.auth import CommandEnvelope, CommandIntent, request_digest
from packages.contracts.workspaces.candidates import CandidateFreezeReceipt
from packages.contracts.workspaces.git import CandidateSnapshot, WorkspaceBinding
from packages.contracts.workspaces.handoffs import (
    WORKSPACE_HANDOFF_INPUT_SCHEMA,
    WorkspaceHandoffInputConfirmationRequest,
    WorkspaceHandoffInputConfirmationResult,
    WorkspaceHandoffRecord,
)
from packages.contracts.workspaces.records import workspace_metadata_digest

_SCHEMA = WORKSPACE_HANDOFF_INPUT_SCHEMA
_INVALIDATED = "task.handoff_input_invalidated"


class _ScopedConfirmation(Contract):
    workspace_id: Identifier
    handoff_id: Identifier
    request: WorkspaceHandoffInputConfirmationRequest


class _HandoffInputInvalidated(Contract):
    handoff_id: Identifier
    input_validity_revision: Revision
    returned_snapshot_digest: Digest


def record_handoff_input_invalidation(
    context: TaskCommandContext, handoff_id: str, returned: CandidateFreezeReceipt,
) -> None:
    """Record provenance only for a return that changed a valid input to needs_review."""
    task = context.task
    append_event(context.uow.connection, command_id=context.envelope.command_id, project_id=task["project_id"],
        aggregate_kind="task", aggregate_id=task["task_id"], aggregate_version=task["version"],
        event_type=_INVALIDATED, schema_version=_SCHEMA, correlation_id=returned.operation_id,
        payload=_HandoffInputInvalidated(handoff_id=handoff_id,
            input_validity_revision=task["input_validity_revision"],
            returned_snapshot_digest=workspace_metadata_digest(returned.snapshot)))


def confirm_handoff_input(
    engine: Engine, actor: Actor, workspace_id: str, handoff_id: str,
    request: WorkspaceHandoffInputConfirmationRequest, *, idempotency_key: str, client=None,
) -> WorkspaceHandoffInputConfirmationResult:
    if actor.principal.kind != "human" or actor.authentication_source != "device_session":
        raise WorkspaceError("workspace_handoff_human_required", status_code=403)
    with UnitOfWork(engine) as uow:
        connection = uow.connection
        task, workspace = lock_workspace_read(uow, actor, workspace_id)
        resource = task_resource(task)
        authorize_current(uow, actor, resource, "workspace.write")
        authorization = authorize_current(uow, actor, resource, "task.command")
        intent = CommandIntent(request_schema_revision=_SCHEMA, caller=actor.principal,
            scope=resource.scope, target=resource.target_scope, action="task.command",
            expected_resource_revision=request.expected_version)
        command = CommandEnvelope(**intent.model_dump(), command_id=uuid4().hex,
            idempotency_key=idempotency_key, request_digest=request_digest(intent,
                _ScopedConfirmation(workspace_id=workspace_id, handoff_id=handoff_id, request=request)))
        existing = lock_and_get(connection, command)
        if existing is not None:
            return WorkspaceHandoffInputConfirmationResult.model_validate(existing.result)
        check_task_revisions(task, expected_version=request.expected_version,
            expected_control_revision=request.expected_control_revision,
            expected_input_validity_revision=request.expected_input_validity_revision)
        if task["ordinary_progress_closed"]:
            raise WorkspaceError("task_progress_closed")
        if task["state"] not in {"draft", "active", "paused"}:
            raise WorkspaceError("task_source_not_allowed")
        record = read_handoff(connection, handoff_id)
        if (record.workspace_id, record.task_id) != (workspace_id, task["task_id"]):
            raise WorkspaceError("workspace_handoff_not_found", status_code=404)
        if record.human_user_id != actor.principal.subject_id:
            raise WorkspaceError("workspace_handoff_owner_required", status_code=403)
        snapshot_digest = _verify_current_return(connection, task, workspace, record, request.returned_snapshot)
        if record.changes:
            policy = read_writable_policy(connection, task["project_id"], read_declaration(connection, task))
            requirements = connection.execute(select(work_items.c.run_requirements_json).where(
                work_items.c.work_item_id == workspace["work_item_id"],
            )).scalar_one()
            for change in record.changes:
                require_assigned_path(policy, requirements, change.path)
        context = TaskCommandContext(uow, actor, task, authorization, command)
        advance_reviewed_handoff_input(context)
        continue_handoff_submissions(connection, context.task)
        result = WorkspaceHandoffInputConfirmationResult(command_id=command.command_id, task_id=task["task_id"],
            handoff_id=handoff_id, version=context.task["version"], control_revision=context.task["control_revision"],
            input_validity_revision=context.task["input_validity_revision"], returned_snapshot_digest=snapshot_digest)
        save_result(connection, command, result, status_code=200, authorization=authorization.envelope)
        append_event(connection, command_id=command.command_id, project_id=task["project_id"],
            aggregate_kind="task", aggregate_id=task["task_id"], aggregate_version=result.version,
            event_type="task.handoff_input_confirmed", schema_version=_SCHEMA, payload=result)
        if client is not None and context.task["state"] == "active":
            from modules.collaboration.autopilot import enqueue_autopilot

            enqueue_autopilot(
                uow, client, "task.resume_progress",
                context.task["task_id"], command.command_id,
                f"auto-handoff-confirmed-{handoff_id}-{command.command_id}",
                trigger_kind="handoff_confirmed",
                related_object_kind="handoff",
                related_object_id=handoff_id,
            )
        return result


def _verify_current_return(
    connection, task, workspace, record: WorkspaceHandoffRecord, requested_snapshot: CandidateSnapshot,
) -> str:
    returned = record.returned
    if record.state != "agent_owned" or returned is None:
        raise WorkspaceError("workspace_handoff_return_not_registered")
    if returned.snapshot != requested_snapshot:
        raise WorkspaceError("workspace_handoff_snapshot_mismatch")
    binding = returned.snapshot.binding
    if WorkspaceBinding.model_validate(workspace["binding_json"]) != binding.model_copy(update={
        "workspace_revision": binding.workspace_revision + 1, "write_generation": binding.write_generation + 1,
    }):
        raise WorkspaceError("workspace_handoff_binding_stale")
    digest = workspace_metadata_digest(returned.snapshot)
    proof = _HandoffInputInvalidated(handoff_id=record.handoff_id,
        input_validity_revision=task["input_validity_revision"], returned_snapshot_digest=digest)
    if task["input_status"] != "needs_review" or connection.scalar(select(event_log.c.event_id).where(
        event_log.c.correlation_id == returned.operation_id,
        event_log.c.project_id == task["project_id"], event_log.c.aggregate_kind == "task",
        event_log.c.aggregate_id == task["task_id"], event_log.c.event_type == _INVALIDATED,
        event_log.c.schema_version == _SCHEMA, event_log.c.payload == proof.model_dump(mode="json"),
    )) is None:
        raise WorkspaceError("workspace_handoff_input_not_current")
    return digest
