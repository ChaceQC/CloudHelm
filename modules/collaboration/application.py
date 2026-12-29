"""Synchronous Task application commands with one transaction owner per call."""

from typing import Any, Protocol

from dbos import DBOSClient
from sqlalchemy import select
from sqlalchemy.engine import Engine

from database.commands import CommandConflict
from database.uow import UnitOfWork
from modules.tasks.autopilot import enqueue_autopilot
from modules.tasks.command_support import (
    TaskAccessContext,
    assert_result_read_access,
    lock_task_access,
    persist_result,
    prepare_task_command,
    rejected_result,
)
from modules.collaboration.control_commands import cancel_task, complete_task, reconcile_task, set_task_paused
from modules.collaboration.delete_commands import delete_task
from modules.collaboration.metadata_commands import update_task_metadata
from modules.common.errors import TaskBoundaryError
from modules.tasks.guards import read_completion_report
from modules.tasks.guards import read_task
from modules.tasks.input_commands import bind_initial_input_in_uow, invalidate_input, register_write_intent
from modules.collaboration.lifecycle_commands import create_task, start_task_in_uow
from modules.collaboration.queries import task_view
from modules.collaboration.step_commands import (
    pending_cancellation_builds,
    pending_cancellation_development_environments,
    run_step,
)
from modules.collaboration.work_item_acceptance import accept_work_item
from modules.identity.actors import Actor, validate_actor
from modules.common.errors import IdentityError
from modules.projects.tables import project_deliveries
from modules.workflow.version import CONTROL_WORKFLOW, INITIAL_WORKFLOW
from packages.contracts.integration.composition import ComposeCandidatesRequest
from packages.contracts.tasks.control import TaskCompletionReport
from packages.contracts.tasks.requests import (
    AcceptWorkItemResultRequest,
    CancelTaskRequest,
    CompleteTaskRequest,
    CreateTaskRequest,
    DeleteTaskRequest,
    PauseTaskRequest,
    ReconcileTaskRequest,
    ResumeTaskRequest,
    StartTaskRequest,
    UpdateTaskMetadataRequest,
)
from packages.contracts.tasks.results import (
    BindInitialTaskInputRequest,
    InvalidateTaskInputRequest,
    RegisterTaskWriteIntentRequest,
    TaskCommandResult,
    TaskHttpResult,
    TaskView,
)


class DevelopmentCancellationControl(Protocol):
    """由顶层运行时注入的开发环境取消清理控制器协议。"""

    def cancel_development_environment(self, environment_id: str, *, control_command_id: str) -> Any: ...


class TaskApplication:
    def __init__(
        self,
        engine: Engine,
        control_engine: Engine,
        dbos_client: DBOSClient,
        *,
        build_control=None,
        development_control: DevelopmentCancellationControl | None = None,
    ) -> None:
        self.engine = engine
        self.control_engine = control_engine
        self.dbos_client = dbos_client
        self.build_control = build_control
        self.development_control = (
            development_control
            if development_control is not None
            else (build_control if hasattr(build_control, "cancel_development_environment") else None)
        )

    def create(self, actor: Actor, project_id: str, request: CreateTaskRequest, *, idempotency_key: str) -> TaskHttpResult:
        if type(request) is not CreateTaskRequest:
            raise TaskBoundaryError("task_request_schema_invalid", status_code=422)
        validate_actor(actor)
        try:
            with UnitOfWork(self.engine) as uow:
                return create_task(uow, actor, project_id, request, idempotency_key)
        except CommandConflict as error:
            raise TaskBoundaryError(str(error)) from None

    def start(self, actor: Actor, task_id: str, request: StartTaskRequest, *, idempotency_key: str) -> TaskHttpResult:
        with UnitOfWork(self.engine) as uow:
            return start_task_in_uow(
                uow, actor, task_id, request, self.dbos_client, idempotency_key=idempotency_key,
            )

    def pause(self, actor: Actor, task_id: str, request: PauseTaskRequest, *, idempotency_key: str) -> TaskHttpResult:
        return self._execute(actor, task_id, request, PauseTaskRequest, idempotency_key, self.control_engine)

    def resume(self, actor: Actor, task_id: str, request: ResumeTaskRequest, *, idempotency_key: str) -> TaskHttpResult:
        return self._execute(actor, task_id, request, ResumeTaskRequest, idempotency_key, self.control_engine)

    def compose_candidates(self, actor, task_id, request: ComposeCandidatesRequest, *, idempotency_key: str) -> TaskHttpResult:
        return self._execute(actor, task_id, request, ComposeCandidatesRequest, idempotency_key, self.engine)

    def complete(self, actor: Actor, task_id: str, request: CompleteTaskRequest, *, idempotency_key: str) -> TaskHttpResult:
        return self._execute(actor, task_id, request, CompleteTaskRequest, idempotency_key, self.control_engine)

    def accept_work_item(
        self, actor: Actor, task_id: str, request: AcceptWorkItemResultRequest, *, idempotency_key: str,
    ) -> TaskHttpResult:
        return self._execute(
            actor, task_id, request, AcceptWorkItemResultRequest, idempotency_key, self.control_engine,
        )

    def cancel(self, actor: Actor, task_id: str, request: CancelTaskRequest, *, idempotency_key: str) -> TaskHttpResult:
        return self._execute(actor, task_id, request, CancelTaskRequest, idempotency_key, self.control_engine)

    def reconcile(self, actor: Actor, task_id: str, request: ReconcileTaskRequest, *, idempotency_key: str) -> TaskHttpResult:
        return self._execute(actor, task_id, request, ReconcileTaskRequest, idempotency_key, self.control_engine)

    def delete(self, actor: Actor, task_id: str, request: DeleteTaskRequest, *, idempotency_key: str) -> TaskHttpResult:
        return self._execute(actor, task_id, request, DeleteTaskRequest, idempotency_key, self.control_engine)

    def update_metadata(
        self, actor: Actor, task_id: str, request: UpdateTaskMetadataRequest, *, idempotency_key: str,
    ) -> TaskHttpResult:
        return self._execute(
            actor, task_id, request, UpdateTaskMetadataRequest, idempotency_key, self.control_engine,
        )

    def invalidate_input(self, actor: Actor, task_id: str, request: InvalidateTaskInputRequest, *, idempotency_key: str) -> TaskHttpResult:
        return self._execute(actor, task_id, request, InvalidateTaskInputRequest, idempotency_key, self.control_engine)

    def bind_initial_input(
        self, actor: Actor, task_id: str, request: BindInitialTaskInputRequest, *, idempotency_key: str,
    ) -> TaskHttpResult:
        with UnitOfWork(self.engine) as uow:
            return bind_initial_input_in_uow(uow, actor, task_id, request, idempotency_key=idempotency_key)

    def register_write_intent(self, actor: Actor, task_id: str, request: RegisterTaskWriteIntentRequest, *, idempotency_key: str) -> TaskHttpResult:
        return self._execute(actor, task_id, request, RegisterTaskWriteIntentRequest, idempotency_key, self.engine)

    def _apply(self, context, request):
        if isinstance(request, ComposeCandidatesRequest):
            from modules.integration.composition import select_composition

            return select_composition(context, request, self.dbos_client)
        if isinstance(request, (PauseTaskRequest, ResumeTaskRequest)):
            return set_task_paused(context, request, self.dbos_client)
        if isinstance(request, CompleteTaskRequest):
            return complete_task(context, request)
        if isinstance(request, AcceptWorkItemResultRequest):
            return accept_work_item(context, request)
        if isinstance(request, CancelTaskRequest):
            return cancel_task(context, request, self.dbos_client)
        if isinstance(request, ReconcileTaskRequest):
            return reconcile_task(context, request, self.dbos_client)
        if isinstance(request, DeleteTaskRequest):
            return delete_task(context, request)
        if isinstance(request, UpdateTaskMetadataRequest):
            return update_task_metadata(context, request)
        if isinstance(request, InvalidateTaskInputRequest):
            return invalidate_input(context, request)
        return register_write_intent(context, request)

    def _execute(self, actor, task_id, request, schema, key, engine):
        if type(request) is not schema:
            raise TaskBoundaryError("task_request_schema_invalid", status_code=422)
        validate_actor(actor)
        try:
            post_commit_cancel_workflows: tuple[str, ...] = ()
            with UnitOfWork(engine) as uow:
                context, existing = prepare_task_command(uow, actor, task_id, request, key)
                if existing is not None:
                    result = TaskCommandResult.model_validate(existing.result)
                    assert_result_read_access(context, result)
                    return TaskHttpResult(status_code=existing.status_code, body=result)
                try:
                    with uow.connection.begin_nested():
                        result, status = self._apply(context, request)
                except TaskBoundaryError as error:
                    context.task = read_task(
                        uow.connection, task_id, for_update=True,
                        include_deleted=isinstance(request, DeleteTaskRequest),
                    )
                    result, status = rejected_result(context, error)
                http_result = persist_result(context, result, status)
                post_commit_cancel_workflows = tuple(getattr(context, "post_commit_cancel_workflows", ()) or ())
                if (isinstance(request, CompleteTaskRequest) and status == 200
                        and result.outcome == "completed" and self.dbos_client is not None):
                    from modules.workflow.hooks import call_hook

                    call_hook(
                        "releases.record_development_result",
                        uow, self.dbos_client, context.task, context.envelope.command_id,
                    )
                elif (isinstance(request, ResumeTaskRequest) and status == 200
                        and result.outcome == "resumed" and self.dbos_client is not None):
                    enqueue_autopilot(
                        uow, self.dbos_client, "task.resume_progress",
                        context.task["task_id"], context.envelope.command_id,
                        f"auto-resume-{context.task['task_id']}-{context.envelope.command_id}",
                    )
            if post_commit_cancel_workflows and self.dbos_client is not None:
                from modules.agent_runtime.subagent_ops import best_effort_cancel_workflows

                best_effort_cancel_workflows(self.dbos_client, post_commit_cancel_workflows)
            return http_result
        except CommandConflict as error:
            raise TaskBoundaryError(str(error)) from None

    def query(self, actor: Actor, task_id: str) -> TaskView:
        validate_actor(actor)
        try:
            with UnitOfWork(self.control_engine) as uow:
                task, authorization = lock_task_access(uow, actor, task_id, "resource.read")
                delivery_id = uow.connection.scalar(select(project_deliveries.c.delivery_id).where(
                    project_deliveries.c.task_id == task_id,
                ))
                return task_view(TaskAccessContext(uow, actor, task, authorization), delivery_id)
        except TaskBoundaryError as error:
            raise TaskBoundaryError(error.code, status_code=error.status_code) from None

    def report(self, actor: Actor, task_id: str) -> TaskCompletionReport:
        validate_actor(actor)
        with UnitOfWork(self.control_engine) as uow:
            task, _ = lock_task_access(uow, actor, task_id, "resource.read")
            report = read_completion_report(uow.connection, task)
            if report is None:
                raise TaskBoundaryError("completion_report_not_available")
            return report

    def run_initial(self, command_id: str) -> TaskCommandResult:
        return run_step(self.engine, command_id, INITIAL_WORKFLOW, client=self.dbos_client)

    def run_control(self, command_id: str) -> TaskCommandResult:
        if self.build_control is not None:
            for operation_id, generation in pending_cancellation_builds(self.control_engine, command_id):
                try:
                    self.build_control.request_build_stop(operation_id, executor_generation=generation,
                                                          control_command_id=command_id)
                except (IdentityError, OSError):
                    # Without authority or a reachable Runner the original build remains a blocker.
                    continue
        if self.development_control is not None:
            for environment_id in pending_cancellation_development_environments(self.control_engine, command_id):
                try:
                    self.development_control.cancel_development_environment(
                        environment_id,
                        control_command_id=command_id,
                    )
                except (IdentityError, TaskBoundaryError, OSError, TimeoutError, ValueError):
                    # 宿主失联、权限失效或停止结果不明时保留阻塞项，绝不提前收敛取消状态。
                    continue
        return run_step(self.control_engine, command_id, CONTROL_WORKFLOW)
