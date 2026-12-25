"""Task creation/start and their real, bounded initial work inside a shared UoW."""

from uuid import uuid4

from sqlalchemy import insert, select, update

from database.commands import CommandConflict, lock_and_get, save_result
from database.readiness import assert_schema_ready
from database.uow import require_transaction
from modules.collaboration.autopilot import enqueue_autopilot, has_active_handoff
from modules.collaboration.command_support import (
    assert_result_read_access, command_result, persist_result, prepare_task_command,
    record_event, rejected_result, update_task,
)
from modules.collaboration.errors import TaskBoundaryError
from modules.collaboration.facts import read_declaration
from modules.collaboration.guards import check_ordinary_progress, read_task
from modules.collaboration.records import contract_digest, validate_declaration_references
from modules.collaboration.tables import task_declarations, tasks, work_items
from modules.collaboration.task_source import bind_task_source
from modules.identity.actors import AuthoritativeResource, validate_actor
from modules.identity.authorization import authorize_current
from modules.identity.locking import lock_current_subject, lock_project_policy
from modules.operations.investigation_tables import incident_investigations
from modules.projects.tables import projects
from modules.sync.events import append_event
from modules.workflow.dispatch import bind_and_enqueue
from modules.workflow.version import INITIAL_WORKFLOW
from packages.contracts.p0.identity_contracts import CommandEnvelope, CommandIntent, request_digest
from packages.contracts.p1.commands import WorkflowDispatch
from packages.contracts.p1.task_internal import TaskChangedEvent
from packages.contracts.p1.task_requests import StartTaskRequest
from packages.contracts.p1.task_results import TaskBlocker, TaskCommandResult, TaskCreateRejection, TaskHttpResult


def _create_context(uow, actor, project_id, request, key):
    lock_current_subject(uow, actor)
    lock_project_policy(uow, project_id)
    project = uow.connection.execute(select(projects).where(
        projects.c.project_id == project_id,
    ).with_for_update()).mappings().one_or_none()
    if project is None:
        raise TaskBoundaryError("project_not_found", status_code=404)
    resource = AuthoritativeResource(project_id, "project", project_id, revision=project["revision"])
    authorization = authorize_current(uow, actor, resource, "task.command")
    authorize_current(uow, actor, resource, "resource.read")
    intent = CommandIntent(
        request_schema_revision="p1-task-create-r1", caller=actor.principal,
        scope=resource.scope, target=resource.target_scope, action="task.command",
        expected_resource_revision=request.expected_project_revision,
    )
    envelope = CommandEnvelope(**intent.model_dump(), command_id=uuid4().hex,
                               idempotency_key=key, request_digest=request_digest(intent, request))
    return project, authorization, envelope


def _insert_task(uow, envelope, project, request, *, is_internal: bool = False):
    if project["revision"] != request.expected_project_revision:
        raise TaskBoundaryError("resource_revision_conflict")
    validate_declaration_references(uow.connection, project["project_id"], request.declaration)
    declaration = bind_task_source(uow.connection, project, request.declaration)
    assert_schema_ready(uow.connection)
    # Target remains the fixed Project until dedupe is known to be new. These IDs
    # are allocated only now, so retries never hash a fresh random Task target.
    task_id, declaration_id = uuid4().hex, uuid4().hex
    uow.connection.execute(insert(task_declarations).values(
        declaration_id=declaration_id, project_id=project["project_id"],
        declaration_json=declaration.model_dump(mode="json"),
        declaration_digest=contract_digest(declaration), created_by_command_id=envelope.command_id,
    ))
    uow.connection.execute(insert(tasks).values(
        task_id=task_id, project_id=project["project_id"], declaration_id=declaration_id,
        state="draft", version=1, control_revision=0, input_validity_revision=0,
        input_status="valid", operation_set_revision=0, ordinary_progress_closed=False,
        is_internal=is_internal, collaboration_mode=request.collaboration_mode,
    ))
    result = TaskCommandResult(command_id=envelope.command_id, task_id=task_id, outcome="created",
                               code="task_created", state="draft", version=1, control_revision=0,
                               input_validity_revision=0)
    append_event(uow.connection, command_id=envelope.command_id, project_id=project["project_id"],
                 aggregate_kind="task", aggregate_id=task_id, aggregate_version=1,
                 event_type="task.created", schema_version="p1-task-event-r1",
                 payload=TaskChangedEvent(result=result))
    return result


def create_task(uow, actor, project_id, request, key, *, is_internal: bool = False) -> TaskHttpResult:
    project, authorization, envelope = _create_context(uow, actor, project_id, request, key)
    existing = lock_and_get(uow.connection, envelope)
    if existing is not None:
        return TaskHttpResult(status_code=existing.status_code, body=existing.result)
    status = 201
    try:
        with uow.connection.begin_nested():
            result = _insert_task(uow, envelope, project, request, is_internal=is_internal)
    except TaskBoundaryError as error:
        status = error.status_code
        result = TaskCreateRejection(command_id=envelope.command_id, project_id=project_id,
                                     code=error.code, blockers=(TaskBlocker(
                                         code=error.code, object_kind="project", object_id=project_id,
                                     ),))
    save_result(uow.connection, envelope, result, status_code=status, authorization=authorization.envelope)
    return TaskHttpResult(status_code=status, body=result)


def _check_start(context, request, state):
    check_ordinary_progress(
        context.task, expected_version=request.expected_version,
        expected_control_revision=request.expected_control_revision,
        expected_input_validity_revision=request.expected_input_validity_revision, allowed_states=(state,),
    )
    if has_active_handoff(context.uow.connection, context.task["task_id"]):
        raise TaskBoundaryError("workspace_handoff_active")
    declaration = read_declaration(context.uow.connection, context.task)
    validate_declaration_references(context.uow.connection, context.task["project_id"], declaration)
    return declaration


def start_task(context, request, client):
    declaration = _check_start(context, request, "draft")
    update_task(context, state="active")
    context.uow.connection.execute(insert(work_items).values(
        work_item_id=uuid4().hex, task_id=context.task["task_id"], declaration_id=context.task["declaration_id"],
        revision=1, state="pending", required=True, goal=declaration.goal,
    ))
    workflow_id = "task-initial-" + context.envelope.command_id
    bind_and_enqueue(context.uow.connection, client, WorkflowDispatch(
        command_id=context.envelope.command_id, workflow_id=workflow_id, task_id=context.task["task_id"],
        advance_revision=context.task["version"], workflow_name=INITIAL_WORKFLOW,
        request_digest=context.envelope.request_digest,
    ))
    result = command_result(context, "started", "task_started", workflow_id=workflow_id)
    record_event(context, result, "task.started")
    return result, 202


def start_task_in_uow(
    uow, actor, task_id: str, request: StartTaskRequest, client, *, idempotency_key: str,
) -> TaskHttpResult:
    """手动启动和创建任务后自动启动都在调用方事务中处理去重、写入和入队。"""
    require_transaction(uow.connection)
    if type(request) is not StartTaskRequest:
        raise TaskBoundaryError("task_request_schema_invalid", status_code=422)
    validate_actor(actor)
    try:
        context, existing = prepare_task_command(uow, actor, task_id, request, idempotency_key)
        if existing is not None:
            result = TaskCommandResult.model_validate(existing.result)
            assert_result_read_access(context, result)
            return TaskHttpResult(status_code=existing.status_code, body=result)
        try:
            with uow.connection.begin_nested():
                result, status = start_task(context, request, client)
        except TaskBoundaryError as error:
            context.task = read_task(uow.connection, task_id, for_update=True)
            result, status = rejected_result(context, error)
        return persist_result(context, result, status)
    except CommandConflict as error:
        raise TaskBoundaryError(str(error)) from None


def ready_initial_work_item(connection, task):
    initial = connection.execute(update(work_items).where(
        work_items.c.task_id == task["task_id"], work_items.c.declaration_id == task["declaration_id"],
        work_items.c.state == "pending",
        work_items.c.run_requirements_json["assignment"].astext.is_(None),
    ).values(state="ready"))
    if initial.rowcount != 1:
        raise TaskBoundaryError("initial_work_item_missing")


def advance_initial(context, request, client=None):
    _check_start(context, request, "active")
    ready_initial_work_item(context.uow.connection, context.task)
    update_task(context)
    result = command_result(context, "ready", "work_item_ready")
    record_event(context, result, "task.initial_work_item_ready", source_command_id=request.source_command_id)
    if client is not None and not context.task["is_internal"]:
        is_investigation = context.uow.connection.scalar(select(incident_investigations.c.incident_id).where(
            incident_investigations.c.task_id == context.task["task_id"],
        ).limit(1)) is not None
        if not is_investigation:
            enqueue_autopilot(
                context.uow,
                client,
                "task.start_initial",
                context.task["task_id"],
                request.source_command_id,
                f"auto-start-initial-{context.task['task_id']}-{request.source_command_id}",
            )
    return result, 200
