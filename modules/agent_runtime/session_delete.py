"""Soft-delete one idle or finished Agent Session inside a single Task transaction."""

from uuid import uuid4

from sqlalchemy import func, select, update

from database.commands import lock_and_get, save_result
from database.notifications import AGENT_STREAM_CHANNEL, notify_in_uow
from database.readiness import assert_runtime_ready
from database.uow import UnitOfWork
from modules.collaboration.command_support import TaskCommandContext, lock_task_access, update_task
from modules.collaboration.errors import TaskBoundaryError
from modules.collaboration.guards import check_task_revisions, task_resource
from modules.collaboration.tables import task_wait_conditions
from modules.collaboration.work_item_mutations import release_session_work
from modules.identity.actors import validate_actor
from modules.sync.events import append_event
from packages.contracts.agent.sessions import (
    AGENT_SESSION_EVENT_SCHEMA,
    DeleteAgentSessionRequest,
    DeleteAgentSessionResult,
)
from packages.contracts.common.primitives import Contract, Identifier
from packages.contracts.identity.auth import CommandEnvelope, CommandIntent, request_digest
from .operation_tables import agent_operation_waits
from .tables import agent_runs, agent_sessions


class _SessionDeleteDigestBody(Contract):
    session_id: Identifier
    request: DeleteAgentSessionRequest


def delete_agent_session(
    engine,
    actor,
    task_id: str,
    session_id: str,
    request: DeleteAgentSessionRequest,
    *,
    idempotency_key: str,
) -> tuple[int, DeleteAgentSessionResult]:
    validate_actor(actor)
    with UnitOfWork(engine) as uow:
        assert_runtime_ready(uow.connection, role="api")
        task, authorization = lock_task_access(uow, actor, task_id, "task.command")
        resource = task_resource(task)
        intent = CommandIntent(
            request_schema_revision="agent-session-delete-r1",
            caller=actor.principal,
            scope=resource.scope,
            target=resource.target_scope,
            action="task.command",
            expected_resource_revision=request.expected_version,
        )
        envelope = CommandEnvelope(
            **intent.model_dump(),
            command_id=uuid4().hex,
            idempotency_key=idempotency_key,
            request_digest=request_digest(
                intent,
                _SessionDeleteDigestBody(session_id=session_id, request=request),
            ),
        )
        previous = lock_and_get(uow.connection, envelope)
        if previous is not None:
            return previous.status_code, DeleteAgentSessionResult.model_validate(previous.result)

        context = TaskCommandContext(uow, actor, task, authorization, envelope)
        try:
            with uow.connection.begin_nested():
                check_task_revisions(
                    task,
                    expected_version=request.expected_version,
                    expected_control_revision=request.expected_control_revision,
                    expected_input_validity_revision=request.expected_input_validity_revision,
                )
                session = uow.connection.execute(
                    select(agent_sessions).where(
                        agent_sessions.c.session_id == session_id,
                        agent_sessions.c.task_id == task_id,
                        agent_sessions.c.deleted_at.is_(None),
                    ).with_for_update()
                ).mappings().one_or_none()
                if session is None:
                    raise TaskBoundaryError("agent_session_not_found", status_code=404)
                if session["version"] != request.expected_session_version:
                    raise TaskBoundaryError("agent_session_version_conflict", status_code=409)

                active_run = uow.connection.scalar(
                    select(agent_runs.c.run_id).where(
                        agent_runs.c.session_id == session_id,
                        agent_runs.c.state.in_(("queued", "running")),
                    ).limit(1)
                )
                if active_run is not None:
                    raise TaskBoundaryError("agent_session_has_active_run", status_code=409)

                pending_wait = uow.connection.scalar(
                    select(agent_operation_waits.c.wait_condition_id)
                    .join(task_wait_conditions,
                          task_wait_conditions.c.wait_condition_id == agent_operation_waits.c.wait_condition_id)
                    .where(
                        agent_operation_waits.c.session_id == session_id,
                        agent_operation_waits.c.continuation_run_id.is_(None),
                        task_wait_conditions.c.state.in_(("waiting", "satisfied")),
                    ).limit(1)
                )
                if pending_wait is not None:
                    raise TaskBoundaryError("agent_session_has_pending_wait", status_code=409)

                now = uow.connection.scalar(select(func.clock_timestamp()))
                uow.connection.execute(
                    update(agent_sessions).where(agent_sessions.c.session_id == session_id).values(
                        version=session["version"] + 1,
                        deleted_at=now,
                    )
                )
                affected_runs = uow.connection.scalars(
                    select(agent_runs.c.run_id)
                    .where(agent_runs.c.session_id == session_id)
                    .order_by(agent_runs.c.created_at.desc(), agent_runs.c.run_id.desc())
                ).all()
                for affected_run_id in affected_runs:
                    notify_in_uow(uow.connection, AGENT_STREAM_CHANNEL, affected_run_id)
                release_session_work(uow.connection, task, session_id)
                update_task(context)
                result = DeleteAgentSessionResult(
                    command_id=envelope.command_id,
                    task_id=task_id,
                    session_id=session_id,
                    code="agent_session_deleted",
                    state="deleted",
                )
                save_result(uow.connection, envelope, result, status_code=200, authorization=authorization.envelope)
                append_event(
                    uow.connection,
                    command_id=envelope.command_id,
                    project_id=task["project_id"],
                    aggregate_kind="task",
                    aggregate_id=task_id,
                    aggregate_version=context.task["version"],
                    event_type="task.agent_session_deleted",
                    schema_version=AGENT_SESSION_EVENT_SCHEMA,
                    payload=result,
                )
                return 200, result
        except TaskBoundaryError as error:
            result = DeleteAgentSessionResult(
                command_id=envelope.command_id,
                task_id=task_id,
                session_id=session_id,
                code=error.code,
                state="rejected",
            )
            save_result(
                uow.connection, envelope, result, status_code=error.status_code, authorization=authorization.envelope,
            )
            return error.status_code, result
