"""把一次集成验收或发布验证和各自的授权、执行记录、后台任务一起登记。"""

from uuid import uuid4

from sqlalchemy import select

from database.commands import lock_and_get, save_result
from database.uow import UnitOfWork
from modules.collaboration.command_support import lock_task_access
from modules.collaboration.errors import TaskBoundaryError
from modules.collaboration.guards import read_task, task_resource
from modules.delivery.queries import read_build_intent
from modules.execution.operation_index import register_operation
from modules.identity.actors import AuthoritativeResource
from modules.identity.authorization import authorize_current
from modules.identity.errors import IdentityError
from modules.integration.merge_builds import verify_integration_snapshot
from modules.integration.merge_records import queue_head, read_attempt, read_entry
from modules.integration.merge_validity import (
    require_merged_build, require_merged_report, task_acceptance_mode,
)
from modules.integration.validity import require_verified_report
from modules.sync.events import append_event
from modules.sync.tables import event_log
from modules.workflow.engineering_enqueuers import engineering_enqueuer
from packages.contracts.identity.auth import CommandEnvelope, CommandIntent, request_digest
from packages.contracts.integration.product_checks import (
    CheckStatus,
    FinalCheckRequest,
    ProductCheck,
    ReleaseCheckRequest,
)

SCHEMA = "product-check-r2"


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
        run = _latest(uow.connection, task, subject_id)
        return CheckStatus(run=run if run and isinstance(run.request, FinalCheckRequest) else None)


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
    revision = request.expected_version if isinstance(request, FinalCheckRequest) else request.expected_project_revision
    intent = CommandIntent(request_schema_revision=SCHEMA, caller=grant.caller, scope=grant.scope,
        target=grant.target, action=grant.action, expected_resource_revision=revision)
    return CommandEnvelope(**intent.model_dump(), command_id=command_id, idempotency_key=key,
                           request_digest=request_digest(intent, request))


def _accept(uow, client, task, command, grant, run):
    final = isinstance(run.request, FinalCheckRequest)
    kind = "final_check" if final else "release_check"
    previous = _latest(uow.connection, task, run.subject_id)
    if previous and previous.state in {"queued", "running", "unknown"}:
        raise TaskBoundaryError("validation_operation_pending", object_ids=(previous.operation_id,))
    save_result(uow.connection, command, run, status_code=202, authorization=grant)
    register_operation(uow.connection, operation_id=run.operation_id, project_id=run.project_id,
        kind=kind, owner_kind="task" if final else "project", owner_id=run.task_id if final else run.project_id,
        command_id=run.command_id, request_digest=command.request_digest, record_id=run.command_id,
        authorization_action=command.action, task_id=run.task_id,
        input_version=str(task["input_validity_revision"]) if final else run.build_operation_id,
        control_revision=task["control_revision"] if final else None)
    record_check(uow, run)
    enqueue = engineering_enqueuer(client, kind)
    enqueue(uow, run.command_id, run.command_id, run.command_id, 1, command.request_digest)
    return run


def start_check(runtime, actor, task_id, request: FinalCheckRequest, key, *, project_actor=None):
    project_actor = project_actor or actor
    if project_actor.principal != actor.principal:
        raise IdentityError("authorization_binding_mismatch")
    with UnitOfWork(runtime.pools.normal) as uow:
        task, grant = lock_task_access(uow, actor, task_id, "operation.request")
        for action in ("operation.query", "fact.archive", "candidate.submit"):
            authorize_current(uow, actor, task_resource(task), action)
        project = AuthoritativeResource(task["project_id"], "project", task["project_id"])
        manage = authorize_current(uow, project_actor, project, "project.manage")
        authorize_current(uow, project_actor, project, "fact.archive")
        command = _command(grant.envelope, request, uuid4().hex, key)
        if previous := lock_and_get(uow.connection, command):
            return ProductCheck.model_validate(previous.result)
        if task["version"] != request.expected_version:
            raise TaskBoundaryError("resource_revision_conflict")
        final_inputs(uow.connection, task, request)
        run = ProductCheck(command_id=command.command_id, project_id=task["project_id"], task_id=task_id,
                           operation_id="candidate-verification-" + command.command_id,
                           subject_id=request.attempt_id, request=request)
        # 验收操作属于任务，登记证据另需项目权限。
        project_key = run.command_id + "-project"
        archive = _command(manage.envelope, request, project_key, project_key)
        save_result(uow.connection, archive, run, status_code=202, authorization=manage.envelope)
        return _accept(uow, runtime.client, task, command, grant.envelope, run)


def require_release_inputs(db, task, request):
    if request.report_id is not None:
        view = require_verified_report(db, task, request.report_id, build_operation_id=request.build_operation_id)
        require_merged_report(db, task, view)
    elif task_acceptance_mode(db, task) == "none":
        require_merged_build(db, task, request.build_operation_id)
    else:
        raise TaskBoundaryError("release_evidence_not_applicable")


def require_release_check(db, operation):
    run = last_check(db, event_log.c.command_id == operation["record_id"])
    if (run is None or run.project_id != operation["project_id"] or run.state != "running"
            or run.stage == "cleanup" or run.build_operation_id != operation["input_version"]
            or run.operation_id != operation["operation_id"]):
        raise TaskBoundaryError("release_check_not_current")
    require_release_inputs(db, read_task(db, run.task_id, include_deleted=True), run.request)


def start_release_check(runtime, actor, project_id, request: ReleaseCheckRequest, key):
    with UnitOfWork(runtime.pools.normal) as uow:
        db = uow.connection
        project = AuthoritativeResource(project_id, "project", project_id)
        grant = authorize_current(uow, actor, project, "project.manage").envelope
        authorize_current(uow, actor, project, "resource.read")
        authorize_current(uow, actor, project, "fact.archive")
        command = _command(grant, request, uuid4().hex, key)
        if previous := lock_and_get(db, command):
            return ProductCheck.model_validate(previous.result)
        if grant.resource_revision != request.expected_project_revision:
            raise TaskBoundaryError("resource_revision_conflict")
        _, build = read_build_intent(db, request.build_operation_id)
        if build.project_id != project_id:
            raise TaskBoundaryError("build_not_found", status_code=404)
        task = read_task(db, build.task_id, include_deleted=True)
        require_release_inputs(db, task, request)
        run = ProductCheck(command_id=command.command_id, project_id=project_id, task_id=build.task_id,
            operation_id="release-validation-" + command.command_id,
            subject_id=request.report_id or build.operation_id, request=request,
            build_operation_id=build.operation_id, report_id=request.report_id)
        return _accept(uow, runtime.client, task, command, grant, run)


def query_release_checks(runtime, actor, project_id, subject_id):
    with UnitOfWork(runtime.pools.control) as uow:
        project = AuthoritativeResource(project_id, "project", project_id)
        authorize_current(uow, actor, project, "resource.read")
        authorize_current(uow, actor, project, "operation.query")
        return CheckStatus(run=last_check(uow.connection, event_log.c.project_id == project_id,
            event_log.c.payload[("request", "build_operation_id")].astext.is_not(None),
            event_log.c.payload["subject_id"].astext == subject_id))
