"""把一次集成验收或发布验证和各自的授权、执行记录、后台任务一起登记。"""

from uuid import uuid4

from sqlalchemy import select

from database.commands import lock_and_get, save_result
from database.uow import UnitOfWork
from modules.collaboration.command_support import lock_task_access
from modules.collaboration.errors import TaskBoundaryError
from modules.collaboration.guards import check_ordinary_progress, task_resource
from modules.identity.actors import AuthoritativeResource
from modules.identity.authorization import authorize_current
from modules.identity.errors import IdentityError
from modules.integration.merge_builds import verify_integration_snapshot
from modules.integration.merge_records import queue_head, read_attempt, read_entry
from modules.integration.merge_validity import (
    require_merged_build, require_merged_report, task_acceptance_mode, verified_final_build,
)
from modules.integration.validity import require_verified_report
from modules.sync.events import append_event
from modules.sync.tables import event_log
from modules.workflow.engineering_enqueuers import engineering_enqueuer
from packages.contracts.p0.identity_contracts import CommandEnvelope, CommandIntent, request_digest
from packages.contracts.p2.product_checks import CheckStatus, FinalCheckRequest, ProductCheck

SCHEMA = "product-check-r1"


def record_check(uow, run):
    append_event(uow.connection, event_id=f"check-{run.command_id}-{run.sequence}",
        command_id=run.command_id, project_id=run.project_id, aggregate_kind="product_check",
        aggregate_id=run.command_id, aggregate_version=run.sequence,
        event_type="product_check." + run.state, schema_version=SCHEMA, payload=run)


def last_check(connection, *filters):
    value = connection.scalar(select(event_log.c.payload).where(
        event_log.c.aggregate_kind == "product_check", *filters,
    ).order_by(event_log.c.created_at.desc(), event_log.c.aggregate_version.desc()).limit(1))
    return ProductCheck.model_validate(value) if value else None


def _latest(connection, task, subject_id):
    return last_check(connection, event_log.c.project_id == task["project_id"],
        event_log.c.payload["task_id"].astext == task["task_id"],
        event_log.c.payload["subject_id"].astext == subject_id)


def query_checks(runtime, actor, task_id, subject_id):
    with UnitOfWork(runtime.pools.control) as uow:
        task, _ = lock_task_access(uow, actor, task_id, "operation.query")
        return CheckStatus(run=_latest(uow.connection, task, subject_id))


def final_inputs(connection, task, request):
    entry = read_entry(connection, request.entry_id)
    head = queue_head(
        connection, entry.project_id, entry.source.source_id, entry.source.target_branch,
    )
    if (head is None or head.task_id != task["task_id"] or head.entry_id != request.entry_id
            or head.attempt_id != request.attempt_id or head.state != "awaiting_evidence"):
        raise TaskBoundaryError("integration_attempt_not_current")
    attempt = read_attempt(connection, head.attempt_id)
    if not attempt or not attempt.snapshot:
        raise TaskBoundaryError("integration_final_candidate_required")
    verify_integration_snapshot(connection, task, attempt.snapshot)
    return head, attempt.snapshot


def _command(grant, request, command_id, key):
    intent = CommandIntent(request_schema_revision=SCHEMA, caller=grant.caller, scope=grant.scope,
        target=grant.target, action=grant.action, expected_resource_revision=request.expected_version)
    return CommandEnvelope(**intent.model_dump(), command_id=command_id, idempotency_key=key,
                           request_digest=request_digest(intent, request))


def _resource_draft(uow, actor, task, run, *, commit: str, build_operation_id: str, source_input_set_ref):
    from modules.collaboration.facts import read_declaration
    from modules.collaboration.input_commands import bind_initial_input_in_uow
    from modules.collaboration.lifecycle_commands import create_task
    from packages.contracts.p1.task_internal import BindInitialTaskInputRequest
    from packages.contracts.p1.task_requests import CreateTaskRequest, TaskBudget

    declaration = read_declaration(uow.connection, task)
    draft = declaration.model_copy(update={
        "title": "发布验证 · " + commit[:12],
        "goal": f"为构建 {build_operation_id} 预留隔离实例，核对制品、服务和健康状态。",
        "budget": TaskBudget(amount="0", currency=declaration.budget.currency),
    })
    created = create_task(uow, actor, run.project_id, CreateTaskRequest(
        expected_project_revision=run.request.expected_project_revision, declaration=draft,
    ), "release-draft-" + run.command_id, is_internal=True)
    if created.status_code != 201:
        raise TaskBoundaryError(created.body.code)
    bound = bind_initial_input_in_uow(uow, actor, created.body.task_id, BindInitialTaskInputRequest(
        expected_version=created.body.version, expected_control_revision=created.body.control_revision,
        expected_input_validity_revision=created.body.input_validity_revision, input_set_ref=source_input_set_ref,
    ), idempotency_key="release-input-" + run.command_id)
    if bound.status_code != 200:
        raise TaskBoundaryError(bound.body.code)
    return created.body.task_id


def _authorize_execution(uow, actor, task, run, *, project_actor=None):
    proj_actor = project_actor or actor
    if proj_actor.principal != actor.principal:
        raise IdentityError("authorization_binding_mismatch")
    project = AuthoritativeResource(run.project_id, "project", run.project_id)
    manage = authorize_current(uow, proj_actor, project, "project.manage")
    authorize_current(uow, proj_actor, project, "fact.archive")
    grants = [("project", manage.envelope)]
    request = run.request
    if isinstance(request, FinalCheckRequest):
        authorize_current(uow, actor, task_resource(task), "candidate.submit")
        final_inputs(uow.connection, task, request)
    else:
        if request.report_id.startswith("build-operation-") and task_acceptance_mode(uow.connection, task) == "none":
            entry = require_merged_build(uow.connection, task, request.report_id)
            bview = verified_final_build(uow.connection, task, entry, request.report_id)
            build_operation_id = bview.record.operation_id
            commit = bview.record.fixed_inputs.candidate.candidate_commit
            source_input_set_ref = bview.record.fixed_inputs.source_input_set_ref
            resolved_report_id = None
        else:
            view = require_verified_report(uow.connection, task, request.report_id)
            require_merged_report(uow.connection, task, view)
            build_operation_id = view.report.build_operation_id
            commit = view.report.source_ref.revision
            source_input_set_ref = view.report.source_input_set_ref
            resolved_report_id = request.report_id
        if request.resource_task_id is None:
            resource_id = _resource_draft(
                uow, proj_actor, task, run,
                commit=commit, build_operation_id=build_operation_id,
                source_input_set_ref=source_input_set_ref,
            )
            resource_caller = proj_actor
        else:
            resource_id = request.resource_task_id
            resource_caller = actor
        resource, grant = lock_task_access(uow, resource_caller, resource_id, "operation.request")
        if resource["project_id"] != run.project_id:
            raise TaskBoundaryError("release_resource_project_mismatch")
        check_ordinary_progress(resource, expected_version=resource["version"],
            expected_control_revision=resource["control_revision"],
            expected_input_validity_revision=resource["input_validity_revision"], allowed_states=("draft", "active"))
        grants.append(("resources", grant.envelope))
        run = run.model_copy(update={"build_operation_id": build_operation_id,
                                     "report_id": resolved_report_id, "resource_task_id": resource_id})
    # 每个后台身份只可用于原来批准的项目或任务，不扩大任一任务的权限。
    for suffix, grant in grants:
        key = run.command_id + "-" + suffix
        command = _command(grant, request, key, key)
        save_result(uow.connection, command, run, status_code=202, authorization=grant)
    return run


def start_check(runtime, actor, task_id, request, key, *, project_actor=None):
    final = isinstance(request, FinalCheckRequest)
    subject = request.attempt_id if final else request.report_id
    with UnitOfWork(runtime.pools.normal) as uow:
        task, grant = lock_task_access(uow, actor, task_id, "operation.request" if final else "operation.query")
        authorize_current(uow, actor, task_resource(task), "operation.query" if final else "fact.archive")
        if final:
            authorize_current(uow, actor, task_resource(task), "fact.archive")
        command = _command(grant.envelope, request, uuid4().hex, key)
        previous = lock_and_get(uow.connection, command)
        if previous is not None:
            return ProductCheck.model_validate(previous.result)
        if task["version"] != request.expected_version:
            raise TaskBoundaryError("resource_revision_conflict")
        previous = _latest(uow.connection, task, subject)
        if previous is not None and previous.state in {"queued", "running", "unknown"}:
            raise TaskBoundaryError("validation_operation_pending", object_ids=(previous.command_id,))
        run = ProductCheck(command_id=command.command_id, project_id=task["project_id"], task_id=task_id,
                           subject_id=subject, request=request)
        run = _authorize_execution(uow, actor, task, run, project_actor=project_actor)
        save_result(uow.connection, command, run, status_code=202, authorization=grant.envelope)
        record_check(uow, run)
        enqueue = engineering_enqueuer(runtime.client, "final_check" if final else "release_check")
        enqueue(uow, run.command_id, run.command_id, run.command_id, 1, command.request_digest)
        return run
