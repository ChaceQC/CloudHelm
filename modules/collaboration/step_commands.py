"""Idempotent domain commands invoked from the two bounded DBOS steps."""

import hashlib

from sqlalchemy import select

from database.commands import get_by_id, lock_and_get, save_result
from database.uow import UnitOfWork
from modules.tasks.command_support import (
    TASK_PAUSE_SCHEMA,
    TASK_RECONCILE_SCHEMA,
    TASK_START_SCHEMA,
    TaskCommandContext,
    assert_result_read_access,
    lock_task_access,
    normalized_request,
    rejected_result,
)
from modules.collaboration.control_commands import advance_control
from modules.common.errors import TaskBoundaryError
from modules.tasks.guards import read_task, task_resource
from modules.collaboration.lifecycle_commands import advance_initial
from modules.identity.actors import AuthoritativeResource, actor_for_command
from modules.identity.authorization import authorize_current
from modules.common.errors import IdentityError
from modules.sync.events import append_event
from modules.sync.tables import event_log
from modules.workflow.tables import workflow_bindings
from modules.workflow.version import APPLICATION_NAME, APPLICATION_VERSION, CONTROL_WORKFLOW, INITIAL_WORKFLOW, queue_for
from packages.contracts.identity.auth import CommandEnvelope, CommandIntent, request_digest
from packages.contracts.tasks.control import TASK_CONTROL_SCHEMA
from packages.contracts.tasks.requests import TASK_EVENT_SCHEMA
from packages.contracts.tasks.results import (
    TaskAdvanceRequest,
    TaskChangedEvent,
    TaskCommandResult,
    TaskWorkflowRecord,
)


def _source(uow, command_id, workflow_name):
    command = get_by_id(uow.connection, command_id)
    if command is None or command.status_code != 202:
        raise TaskBoundaryError("workflow_source_not_accepted")
    try:
        result = TaskCommandResult.model_validate(command.result)
    except ValueError:
        raise TaskBoundaryError("workflow_source_invalid") from None
    binding = uow.connection.execute(select(workflow_bindings).where(
        workflow_bindings.c.command_id == command_id,
        workflow_bindings.c.workflow_name == workflow_name,
    )).mappings().one_or_none()
    if (binding is None or binding["workflow_id"] != result.workflow_id
            or binding["business_kind"] != "task" or binding["business_id"] != result.task_id
            or binding["process_type"] != workflow_name or binding["advance_revision"] != result.version
            or binding["request_digest"] != command.envelope.request_digest
            or binding["application_name"] != APPLICATION_NAME or binding["application_version"] != APPLICATION_VERSION
            or binding["queue_name"] != queue_for(workflow_name)
            or result.command_id != command_id or command.envelope.target.resource_id != result.task_id
            or command.envelope.target.resource_kind != "task"):
        raise TaskBoundaryError("workflow_binding_invalid")
    if workflow_name == INITIAL_WORKFLOW:
        valid = (command.envelope.request_schema_revision == TASK_START_SCHEMA and result.outcome == "started"
                 and command.envelope.action == "task.command")
        purpose = "initial"
    elif command.envelope.request_schema_revision == TASK_PAUSE_SCHEMA:
        valid = (result.outcome == "paused" and result.state == "paused" and result.control_purpose == "pause"
                 and command.envelope.action == "task.command")
        purpose = "pause"
    else:
        pairs = {TASK_CONTROL_SCHEMA: "cancellation_requested", TASK_RECONCILE_SCHEMA: "reconciliation_requested"}
        valid = (pairs.get(command.envelope.request_schema_revision) == result.outcome
                 and result.control_purpose in {"completion", "cancellation"}
                 and command.envelope.action == ("task.cancel" if result.control_purpose == "cancellation" else "task.command")
                 and (command.envelope.request_schema_revision != TASK_CONTROL_SCHEMA or result.control_purpose == "cancellation"))
        purpose = result.control_purpose
    if not valid:
        raise TaskBoundaryError("workflow_source_kind_invalid")
    return binding, result, purpose


def _context(uow, actor, binding, task_id, purpose):
    action = "task.cancel" if purpose == "cancellation" else "task.command"
    task, _ = lock_task_access(uow, actor, task_id, action)
    resource = AuthoritativeResource(task["project_id"], "workflow_binding", binding["workflow_id"],
                                     revision=task["version"], task_id=task_id, target=task_resource(task).scope)
    authorization = authorize_current(uow, actor, resource, action)
    return task, resource, authorization


def _restore_record(uow, context, stored, source_command_id, purpose):
    try:
        record = TaskWorkflowRecord.model_validate(stored.result)
    except ValueError:
        raise TaskBoundaryError("workflow_command_record_invalid") from None
    invocation, envelope = record.invocation, stored.envelope
    schema, body = normalized_request(invocation)
    grant = context.authorization.envelope
    if (invocation.source_command_id != source_command_id or invocation.purpose != purpose
            or record.result.command_id != envelope.command_id or record.result.task_id != context.task["task_id"]
            or record.status_code != stored.status_code or envelope.request_schema_revision != schema
            or envelope.request_digest != request_digest(envelope, body)
            or any(getattr(envelope, key) != getattr(grant, key) for key in ("caller", "scope", "target", "action"))):
        raise TaskBoundaryError("workflow_command_record_invalid")
    lock_and_get(uow.connection, envelope)
    assert_result_read_access(context, record.result)
    return record.result


def _new_invocation(source_command_id, original, task, purpose):
    if purpose in {"initial", "pause"}:
        version, control, inputs = original.version, original.control_revision, original.input_validity_revision
    else:
        # A control request observes current state; old completion inputs cannot
        # indefinitely prevent cancellation. This first snapshot is persisted.
        version, control, inputs = task["version"], task["control_revision"], task["input_validity_revision"]
    return TaskAdvanceRequest(source_command_id=source_command_id, purpose=purpose,
                              expected_version=version, expected_control_revision=control,
                              expected_input_validity_revision=inputs)


def _apply_step(context, invocation, *, client=None):
    try:
        with context.uow.connection.begin_nested():
            if invocation.purpose == "initial":
                return advance_initial(context, invocation, client=client)
            return advance_control(context, invocation)
    except TaskBoundaryError as error:
        context.task = read_task(context.uow.connection, context.task["task_id"], for_update=True)
        return rejected_result(context, error)


def pending_cancellation_builds(engine, source_command_id: str) -> tuple[tuple[str, int], ...]:
    """Select the original reservations, then release the Task lock before contacting the Runner."""
    from modules.collaboration.resource_facts import merge_resource_operation_blockers
    from modules.builds.queries import pending_build_operations
    from modules.builds.tables import build_runs
    from modules.execution.operation_index import engineering_operations
    from modules.execution.tables import resource_reservations

    with UnitOfWork(engine) as uow:
        binding, source, purpose = _source(uow, source_command_id, CONTROL_WORKFLOW)
        if purpose != "cancellation":
            return ()
        actor = actor_for_command(uow, source_command_id)
        task, _, _ = _context(uow, actor, binding, source.task_id, purpose)
        if task["cancel_requested_at"] is None or task["state"] in {"completed", "cancelled"}:
            return ()
        builds = pending_build_operations(uow.connection, source.task_id)
        # A business result can arrive while the original executor still holds resources.
        pending = merge_resource_operation_blockers(uow.connection, source.task_id, builds)
        if not pending:
            return ()
        reservations = resource_reservations.c
        generation = reservations.request_json[("resources", "identity", "resource_generation")].as_integer()
        attempts = select(build_runs.c.operation_id, generation).join(
            resource_reservations, reservations.operation_id == build_runs.c.operation_id,
        ).join(
            engineering_operations, engineering_operations.c.operation_id == reservations.operation_id,
        ).where(
            engineering_operations.c.owner_kind == "task",
            engineering_operations.c.owner_id == source.task_id,
            build_runs.c.operation_id.in_([fact.operation_ref.object_id for fact in pending]),
        )
        return tuple((operation_id, generation) for operation_id, generation in uow.connection.execute(attempts))


def pending_cancellation_development_environments(engine, source_command_id: str) -> tuple[str, ...]:
    """查询任务取消待清理的开发环境并释放任务锁，避免持锁访问宿主或执行器。"""
    from modules.collaboration.resource_facts import merge_resource_operation_blockers
    from modules.sandboxes.development_queries import pending_development_cancellation_blockers
    from modules.sandboxes.development_tables import (
        workspace_development_environment_operations as dev_operations,
        workspace_development_environments as dev_environments,
    )

    with UnitOfWork(engine) as uow:
        binding, source, purpose = _source(uow, source_command_id, CONTROL_WORKFLOW)
        if purpose != "cancellation":
            return ()
        step_identity = "task-step-" + hashlib.sha256(
            (CONTROL_WORKFLOW + "\0" + source_command_id).encode("utf-8")
        ).hexdigest()
        if get_by_id(uow.connection, step_identity) is not None:
            return ()
        actor = actor_for_command(uow, source_command_id)
        task, _, _ = _context(uow, actor, binding, source.task_id, purpose)
        if task["cancel_requested_at"] is None or task["state"] in {"completed", "cancelled"}:
            return ()

        env_ids = set(uow.connection.scalars(select(dev_environments.c.environment_id).where(
            dev_environments.c.task_id == source.task_id,
            dev_environments.c.state != "disposed",
        ).limit(128)).all())
        env_ids.update(uow.connection.scalars(select(dev_operations.c.environment_id).where(
            dev_operations.c.task_id == source.task_id,
            dev_operations.c.operation_state.in_(("pending", "unknown")),
        ).limit(128)).all())
        for blocker in pending_development_cancellation_blockers(uow.connection, source.task_id):
            if blocker.environment_id is not None:
                env_ids.add(blocker.environment_id)
        unsettled_resource_ops = [
            fact.operation_ref.object_id
            for fact in merge_resource_operation_blockers(uow.connection, source.task_id, ())
        ]
        if unsettled_resource_ops:
            env_ids.update(uow.connection.scalars(select(dev_operations.c.environment_id).where(
                dev_operations.c.task_id == source.task_id,
                dev_operations.c.operation_id.in_(unsettled_resource_ops),
            ).limit(128)).all())
        return tuple(sorted(env_ids)[:128])


def _initial_denial(connection, identity):
    return connection.scalar(select(event_log.c.payload["reason"].astext).where(
        event_log.c.event_id == identity,
    ))


def _run_step(uow, source_command_id, workflow_name, client) -> TaskCommandResult | IdentityError:
    binding, original, purpose = _source(uow, source_command_id, workflow_name)
    actor = actor_for_command(uow, source_command_id)
    identity = "task-step-" + hashlib.sha256((workflow_name + "\0" + source_command_id).encode("utf-8")).hexdigest()
    try:
        task, resource, authorization = _context(uow, actor, binding, original.task_id, purpose)
    except IdentityError as error:
        if purpose != "initial" or error.code not in {"identity_not_current", "permission_denied"}:
            raise
        task = read_task(uow.connection, original.task_id, for_update=True)
        if task["version"] != original.version or get_by_id(uow.connection, identity) is not None:
            raise
        # 未获授权时只能在原启动命令下记录原因，不能创建已授权的步骤命令。
        if _initial_denial(uow.connection, identity) is None:
            append_event(
                uow.connection, event_id=identity, command_id=source_command_id, project_id=task["project_id"],
                aggregate_kind="task", aggregate_id=original.task_id, aggregate_version=original.version,
                event_type="task.initial_permission_denied", schema_version=TASK_EVENT_SCHEMA,
                payload=TaskChangedEvent(result=original, reason=error.code),
            )
        return error
    stored = get_by_id(uow.connection, identity)
    if stored is not None:
        context = TaskCommandContext(uow, actor, task, authorization, stored.envelope)
        return _restore_record(uow, context, stored, source_command_id, purpose)
    if purpose == "initial" and (reason := _initial_denial(uow.connection, identity)):
        raise IdentityError(reason)
    invocation = _new_invocation(source_command_id, original, task, purpose)
    schema, body = normalized_request(invocation)
    intent = CommandIntent(request_schema_revision=schema, caller=actor.principal,
                           scope=resource.scope, target=resource.target_scope, action=authorization.envelope.action,
                           expected_resource_revision=invocation.expected_version)
    envelope = CommandEnvelope(**intent.model_dump(), command_id=identity, idempotency_key="advance",
                               request_digest=request_digest(intent, body))
    context = TaskCommandContext(uow, actor, task, authorization, envelope)
    existing = lock_and_get(uow.connection, envelope)
    if existing is not None:
        return _restore_record(uow, context, existing, source_command_id, purpose)
    result, status = _apply_step(context, invocation, client=client)
    record = TaskWorkflowRecord(invocation=invocation, result=result, status_code=status)
    save_result(uow.connection, envelope, record, status_code=status, authorization=authorization.envelope)
    return result


def run_step(engine, source_command_id: str, workflow_name: str, *, client=None) -> TaskCommandResult:
    with UnitOfWork(engine) as uow:
        result = _run_step(uow, source_command_id, workflow_name, client)
    # 先提交事件，再让 DBOS 记录原来的权限错误。
    if isinstance(result, IdentityError):
        raise result
    return result
