"""项目级构建受理与执行前准入复核，同一短事务写入构建记录、事件并向 DBOS 入队。"""

from uuid import uuid4

from sqlalchemy import insert, select

from database.commands import CommandConflict, lock_and_get, save_result
from database.readiness import assert_schema_ready
from database.uow import UnitOfWork, require_transaction
from modules.common.text_safety import safe_context_text
from modules.common.errors import BuildBoundaryError
from modules.builds.queries import (
    build_operation_digest,
    build_view,
    list_project_builds,
    read_build_intent,
)
from modules.builds.tables import build_runs
from modules.tasks.command_support import TaskCommandContext, lock_task_access, update_task
from modules.common.errors import TaskBoundaryError
from modules.tasks.guards import read_task, require_ordinary_progress, task_resource
from modules.tasks.records import read_registered_reference, reference_key
from modules.tasks.tables import task_inputs
from modules.compose.compose import is_secret_env_name
from modules.execution.operation_index import register_operation
from modules.identity.actors import AuthoritativeResource, RecordedCommandActor, actor_for_command, validate_actor
from modules.identity.authorization import authorize_current
from modules.common.errors import IdentityError
from modules.projects.tables import projects
from modules.repositories.revisions import read_source_revision
from modules.sync.events import append_event
from modules.workflow.hooks import call_hook, require_hook
from modules.workspaces.queries import read_task_candidate_snapshot
from packages.contracts.common.references import InputSet, input_set_digest
from packages.contracts.identity.auth import CommandEnvelope, CommandIntent, request_digest
from packages.contracts.releases.build_records import (
    BuildFixedInputs,
    BuildListView,
    BuildSourceSpec,
    BuildTaskContext,
    BuildView,
    build_digest,
    build_input_references,
    compute_variant_digest,
)
from packages.contracts.releases.build_requests import (
    BUILD_REQUEST_SCHEMA,
    BuildCommandResult,
    BuildHttpResult,
    RequestBuildRequest,
)
from packages.contracts.tasks.facts import InputSetMetadata


def _effective_build_args(request: RequestBuildRequest) -> dict[str, str]:
    merged = {**request.definition.build_args, **request.build_args}
    for key, value in merged.items():
        if is_secret_env_name(key) or "secret://" in value or safe_context_text(f"{key}={value}") != f"{key}={value}":
            raise BuildBoundaryError("build_arg_sensitive_value", status_code=422)
    return merged


def _source_revision_inputs(connection, project_id: str, request: RequestBuildRequest) -> BuildFixedInputs:
    resolved = read_source_revision(connection, project_id, request.source_revision_id)
    rev = resolved.record
    effective_args = _effective_build_args(request)
    source_spec = BuildSourceSpec(
        source_kind="source_revision",
        repository_id=rev.repository_id,
        source_revision_id=rev.source_revision_id,
        commit_sha=rev.commit_sha,
        subdirectory=rev.subdirectory,
        tree_id=rev.tree_id,
        file_manifest_digest=rev.file_manifest_digest,
    )
    variant = compute_variant_digest(request.definition, effective_args)
    try:
        return BuildFixedInputs(
            source_kind="source_revision",
            source=source_spec,
            definition=request.definition,
            build_args=effective_args,
            variant_digest=variant,
            task_context=None,
        )
    except ValueError:
        raise BuildBoundaryError("build_fixed_inputs_invalid", status_code=422) from None


def _candidate_inputs(connection, task, request: RequestBuildRequest) -> tuple[BuildFixedInputs, str]:
    project_id = task["project_id"]
    key = reference_key(project_id, request.input_set_ref)
    current = connection.execute(select(task_inputs).where(
        task_inputs.c.task_id == task["task_id"],
        task_inputs.c.input_validity_revision == task["input_validity_revision"],
    )).mappings().one_or_none()
    if current is None or current["input_set_key"] != key:
        raise BuildBoundaryError("build_input_not_current")
    registered = read_registered_reference(connection, project_id, request.input_set_ref)
    if not isinstance(registered.metadata, InputSetMetadata):
        raise BuildBoundaryError("build_registered_input_set_required")
    source_input_set = registered.metadata.input_set
    try:
        candidate = read_task_candidate_snapshot(connection, task, request.candidate_id, allow_integration=True)
    except TaskBoundaryError as error:
        if error.code in {"build_candidate_not_found", "build_candidate_invalid"}:
            raise BuildBoundaryError(error.code, status_code=error.status_code) from None
        raise
    resolved_rev = read_source_revision(connection, project_id, candidate.source_revision_id)
    if resolved_rev.record.repository_id != candidate.binding.source_id:
        raise BuildBoundaryError("build_candidate_invalid")
    effective_args = _effective_build_args(request)
    references = build_input_references(source_input_set, candidate, request.definition)
    digest = input_set_digest(references)
    source_spec = BuildSourceSpec(
        source_kind="candidate",
        repository_id=candidate.binding.source_id,
        source_revision_id=candidate.source_revision_id,
        commit_sha=candidate.candidate_commit,
        subdirectory=resolved_rev.record.subdirectory,
        tree_id=None,
        file_manifest_digest=candidate.manifest_digest,
    )
    variant = compute_variant_digest(request.definition, effective_args)
    try:
        task_context = BuildTaskContext(
            task_id=task["task_id"],
            candidate=candidate,
            expected_task_version=request.expected_version,
            accepted_task_version=request.expected_version + 1,
            control_revision=task["control_revision"],
            input_validity_revision=task["input_validity_revision"],
            source_input_set_ref=registered.reference,
            source_input_set=source_input_set,
            input_set=InputSet(
                input_set_id="build-inputs-" + digest[7:],
                references=references,
                set_digest=digest,
            ),
        )
        fixed = BuildFixedInputs(
            source_kind="candidate",
            source=source_spec,
            definition=request.definition,
            build_args=effective_args,
            variant_digest=variant,
            task_context=task_context,
        )
    except ValueError:
        raise BuildBoundaryError("build_fixed_inputs_invalid", status_code=422) from None
    return fixed, key


def _insert_build_run(
    connection,
    *,
    project_id: str,
    envelope: CommandEnvelope,
    authorization_decision_id: str,
    request: RequestBuildRequest,
    fixed: BuildFixedInputs,
    input_set_key: str | None,
    build_run_id: str,
    operation_id: str,
    digest: str,
    physical_digest: str,
) -> None:
    ctx = fixed.task_context
    connection.execute(insert(build_runs).values(
        build_run_id=build_run_id,
        operation_id=operation_id,
        command_id=envelope.command_id,
        project_id=project_id,
        source_kind=fixed.source_kind,
        repository_id=fixed.source.repository_id,
        source_revision_id=fixed.source.source_revision_id,
        source_commit=fixed.source.commit_sha,
        source_manifest_digest=fixed.source.file_manifest_digest,
        variant_digest=fixed.variant_digest,
        task_id=ctx.task_id if ctx is not None else None,
        candidate_id=ctx.candidate.candidate_id if ctx is not None else None,
        expected_task_version=ctx.expected_task_version if ctx is not None else None,
        accepted_task_version=ctx.accepted_task_version if ctx is not None else None,
        control_revision=ctx.control_revision if ctx is not None else None,
        input_validity_revision=ctx.input_validity_revision if ctx is not None else None,
        input_set_key=input_set_key,
        request_json=request.model_dump(mode="json"),
        command_request_digest=envelope.request_digest,
        request_digest=physical_digest,
        fixed_inputs_json=fixed.model_dump(mode="json"),
        build_input_digest=digest,
        authorization_decision_id=authorization_decision_id,
    ))


def _accept_source_revision(uow, project_id: str, envelope: CommandEnvelope, authorization, request: RequestBuildRequest):
    connection = uow.connection
    assert_schema_ready(connection)
    fixed = _source_revision_inputs(connection, project_id, request)
    require_hook("delivery.required_build_runner")(project_id, connection=connection, platform=request.definition.platform)
    build_run_id = "build-" + envelope.command_id
    operation_id = "build-operation-" + envelope.command_id
    digest = build_digest(fixed)
    physical_digest = build_operation_digest(operation_id, build_run_id, digest)
    register_operation(
        connection,
        operation_id=operation_id,
        project_id=project_id,
        kind="build",
        owner_kind="project",
        owner_id=project_id,
        task_id=None,
        record_id=build_run_id,
        command_id=envelope.command_id,
        request_digest=physical_digest,
        authorization_action=envelope.action,
        input_version=fixed.source_revision_id,
        control_revision=None,
    )
    _insert_build_run(
        connection,
        project_id=project_id,
        envelope=envelope,
        authorization_decision_id=authorization.envelope.decision_id,
        request=request,
        fixed=fixed,
        input_set_key=None,
        build_run_id=build_run_id,
        operation_id=operation_id,
        digest=digest,
        physical_digest=physical_digest,
    )
    result = BuildCommandResult(
        command_id=envelope.command_id,
        project_id=project_id,
        source_kind="source_revision",
        source_revision_id=fixed.source_revision_id,
        repository_id=fixed.repository_id,
        outcome="accepted",
        code="build_awaiting_executor",
        build_run_id=build_run_id,
        operation_id=operation_id,
        request_digest=physical_digest,
        build_input_digest=digest,
        variant_digest=fixed.variant_digest,
    )
    append_event(
        connection,
        command_id=envelope.command_id,
        project_id=project_id,
        aggregate_kind="build",
        aggregate_id=build_run_id,
        aggregate_version=1,
        event_type="build.request_accepted",
        schema_version="build-request-event-r1",
        payload=result,
    )
    return result


def _candidate_result(context, outcome, code, **values):
    task = context.task
    return BuildCommandResult(
        command_id=context.envelope.command_id,
        project_id=task["project_id"],
        source_kind="candidate",
        task_id=task["task_id"],
        version=task["version"],
        control_revision=task["control_revision"],
        input_validity_revision=task["input_validity_revision"],
        outcome=outcome,
        code=code,
        **values,
    )


def _accept_candidate(context: TaskCommandContext, request: RequestBuildRequest):
    connection, task = context.uow.connection, context.task
    assert_schema_ready(connection)
    require_hook("delivery.required_build_runner")(task["project_id"], connection=connection, platform=request.definition.platform)
    require_ordinary_progress(
        connection,
        task["task_id"],
        expected_version=request.expected_version,
        expected_control_revision=request.expected_control_revision,
        expected_input_validity_revision=request.expected_input_validity_revision,
    )
    fixed, key = _candidate_inputs(connection, task, request)
    build_run_id = "build-" + context.envelope.command_id
    operation_id = "build-operation-" + context.envelope.command_id
    digest = build_digest(fixed)
    physical_digest = build_operation_digest(operation_id, build_run_id, digest)
    update_task(context)
    register_operation(
        connection,
        operation_id=operation_id,
        project_id=task["project_id"],
        kind="build",
        owner_kind="task",
        owner_id=task["task_id"],
        task_id=task["task_id"],
        record_id=build_run_id,
        command_id=context.envelope.command_id,
        request_digest=physical_digest,
        authorization_action=context.envelope.action,
        input_version=str(task["input_validity_revision"]),
        control_revision=task["control_revision"],
    )
    _insert_build_run(
        connection,
        project_id=task["project_id"],
        envelope=context.envelope,
        authorization_decision_id=context.authorization.envelope.decision_id,
        request=request,
        fixed=fixed,
        input_set_key=key,
        build_run_id=build_run_id,
        operation_id=operation_id,
        digest=digest,
        physical_digest=physical_digest,
    )
    result = _candidate_result(
        context,
        "accepted",
        "build_awaiting_executor",
        source_revision_id=fixed.source_revision_id,
        repository_id=fixed.repository_id,
        build_run_id=build_run_id,
        operation_id=operation_id,
        request_digest=physical_digest,
        build_input_digest=digest,
        variant_digest=fixed.variant_digest,
    )
    append_event(
        connection,
        command_id=context.envelope.command_id,
        project_id=task["project_id"],
        aggregate_kind="build",
        aggregate_id=build_run_id,
        aggregate_version=1,
        event_type="build.request_accepted",
        schema_version="build-request-event-r1",
        payload=result,
    )
    return result


def _accept_project_build(uow, actor, project_id: str, request: RequestBuildRequest, *, idempotency_key, enqueue_operation):
    resource = AuthoritativeResource(project_id, "project", project_id)
    authorization = authorize_current(uow, actor, resource, "project.manage")
    authorize_current(uow, actor, resource, "resource.read")
    intent = CommandIntent(
        request_schema_revision=BUILD_REQUEST_SCHEMA,
        caller=actor.principal,
        scope=resource.scope,
        target=resource.target_scope,
        action="project.manage",
        expected_resource_revision=0,
    )
    envelope = CommandEnvelope(
        **intent.model_dump(),
        command_id=uuid4().hex,
        idempotency_key=idempotency_key,
        request_digest=request_digest(intent, request),
    )
    existing = lock_and_get(uow.connection, envelope)
    if existing is not None:
        return BuildHttpResult(status_code=existing.status_code, body=BuildCommandResult.model_validate(existing.result))
    try:
        with uow.connection.begin_nested():
            result, status = _accept_source_revision(uow, project_id, envelope, authorization, request), 202
    except TaskBoundaryError as error:
        if error.status_code not in {409, 422}:
            raise
        result = BuildCommandResult(
            command_id=envelope.command_id,
            project_id=project_id,
            source_kind="source_revision",
            source_revision_id=request.source_revision_id,
            outcome="rejected",
            code=error.code,
        )
        status = error.status_code
    if result.outcome == "accepted" and enqueue_operation is not None:
        enqueue_operation(
            uow,
            operation_id=result.operation_id,
            command_id=envelope.command_id,
            build_id=result.build_run_id,
            advance_revision=1,
            request_digest=envelope.request_digest,
        )
    save_result(uow.connection, envelope, result, status_code=status, authorization=authorization.envelope)
    return BuildHttpResult(status_code=status, body=result)


def _accept_task_build(uow, actor, project_id: str, request: RequestBuildRequest, *, idempotency_key, enqueue_operation):
    task, authorization = lock_task_access(uow, actor, request.task_id, "operation.request")
    if task["project_id"] != project_id:
        raise BuildBoundaryError("task_not_found", status_code=404)
    resource = task_resource(task)
    intent = CommandIntent(
        request_schema_revision=BUILD_REQUEST_SCHEMA,
        caller=actor.principal,
        scope=resource.scope,
        target=resource.target_scope,
        action="operation.request",
        expected_resource_revision=request.expected_version,
    )
    envelope = CommandEnvelope(
        **intent.model_dump(),
        command_id=uuid4().hex,
        idempotency_key=idempotency_key,
        request_digest=request_digest(intent, request),
    )
    context = TaskCommandContext(uow, actor, task, authorization, envelope)
    existing = lock_and_get(uow.connection, envelope)
    if existing is not None:
        result = BuildCommandResult.model_validate(existing.result)
        if result.operation_id is not None:
            authorize_current(uow, actor, AuthoritativeResource(
                project_id, "operation", result.operation_id, task_id=task["task_id"],
            ), "operation.query")
        return BuildHttpResult(status_code=existing.status_code, body=result)
    try:
        with uow.connection.begin_nested():
            result, status = _accept_candidate(context, request), 202
    except TaskBoundaryError as error:
        if error.status_code not in {409, 422}:
            raise
        context.task = read_task(uow.connection, task["task_id"], for_update=True)
        result, status = _candidate_result(context, "rejected", error.code), error.status_code
    if result.outcome == "accepted" and enqueue_operation is not None:
        enqueue_operation(
            uow,
            operation_id=result.operation_id,
            command_id=envelope.command_id,
            build_id=result.build_run_id,
            advance_revision=result.version,
            request_digest=envelope.request_digest,
        )
    save_result(uow.connection, envelope, result, status_code=status, authorization=authorization.envelope)
    return BuildHttpResult(status_code=status, body=result)


def accept_build(
    uow,
    actor,
    project_id: str,
    request: RequestBuildRequest,
    *,
    idempotency_key,
    enqueue_operation=None,
) -> BuildHttpResult:
    """受理项目构建请求；入队失败时整体回滚调用方事务。"""
    require_transaction(uow.connection)
    validate_actor(actor)
    if type(request) is not RequestBuildRequest:
        raise BuildBoundaryError("build_request_invalid", status_code=422)
    try:
        if request.source_kind == "source_revision":
            return _accept_project_build(
                uow, actor, project_id, request, idempotency_key=idempotency_key, enqueue_operation=enqueue_operation,
            )
        return _accept_task_build(
            uow, actor, project_id, request, idempotency_key=idempotency_key, enqueue_operation=enqueue_operation,
        )
    except CommandConflict as error:
        raise BuildBoundaryError(str(error)) from None


def resolve_build_operation_in_uow(uow, operation_id: str):
    """在每个有副作用的步骤前重新校验原构建命令的当前权限、来源版本和状态。"""
    row, record = read_build_intent(uow.connection, operation_id)
    actor = actor_for_command(uow, row["command_id"])
    if record.source_kind == "source_revision":
        resource = AuthoritativeResource(row["project_id"], "project", row["project_id"])
        authorize_current(uow, actor, resource, "project.manage")
        authorize_current(uow, actor, resource, "resource.read")
        # 严格遵守全局锁序（users -> project_policies -> projects），在鉴权后再锁项目行，避免与并发读死锁。
        uow.connection.execute(
            select(projects.c.project_id).where(projects.c.project_id == row["project_id"]).with_for_update()
        ).scalar_one()
        resolved = read_source_revision(uow.connection, row["project_id"], record.source_revision_id)
        if (
            resolved.record.repository_id != record.source.repository_id
            or resolved.record.commit_sha != record.source.commit_sha
            or resolved.record.subdirectory != record.source.subdirectory
            or resolved.record.tree_id != record.source.tree_id
            or resolved.record.file_manifest_digest != record.source.file_manifest_digest
        ):
            raise BuildBoundaryError("build_source_revision_mismatch")
        view = build_view(uow.connection, record)
        if view.state in {"succeeded", "failed"}:
            raise BuildBoundaryError("build_already_settled")
        assert_schema_ready(uow.connection)
        return record

    task, _ = lock_task_access(uow, actor, row["task_id"], "operation.request")
    authorize_current(uow, actor, AuthoritativeResource(
        row["project_id"], "operation", operation_id, task_id=row["task_id"],
    ), "operation.query")
    require_ordinary_progress(
        uow.connection,
        task["task_id"],
        expected_version=task["version"],
        expected_control_revision=record.control_revision,
        expected_input_validity_revision=record.input_validity_revision,
    )
    current = uow.connection.execute(select(task_inputs.c.input_set_key).where(
        task_inputs.c.task_id == task["task_id"],
        task_inputs.c.input_validity_revision == task["input_validity_revision"],
    )).scalar_one_or_none()
    if current != row["input_set_key"]:
        raise BuildBoundaryError("build_input_not_current")
    if require_hook("integration.is_integration_build")(record):
        _, entry = require_hook("integration.verify_integration_snapshot")(uow.connection, task, record.fixed_inputs.candidate)
        if entry.source_input_set_ref != record.fixed_inputs.source_input_set_ref:
            raise BuildBoundaryError("build_input_not_current")
    assert_schema_ready(uow.connection)
    return record


def settle_build_delivery_in_uow(
    uow,
    record,
    *,
    state: str | None = None,
    autopilot_client=None,
) -> int:
    """构建进入 succeeded 或 failed 终态时，在同一提交事务内唤醒等待该构建的源码交付。"""
    require_transaction(uow.connection)
    if autopilot_client is None or record.source_kind != "source_revision":
        return 0
    resolved_state = state if state is not None else build_view(uow.connection, record).state
    if resolved_state not in {"succeeded", "failed"}:
        return 0
    return call_hook(
        "releases.notify_delivery_after_build_in_uow",
        uow,
        project_id=record.project_id,
        build_operation_id=record.operation_id,
        source_revision_id=record.source_revision_id,
        client=autopilot_client,
        default=0,
    )


class BuildApplication:
    def __init__(self, engine, control_engine, *, enqueue_operation=None, autopilot_client=None):
        self.engine, self.control_engine, self.enqueue_operation = engine, control_engine, enqueue_operation
        self.autopilot_client = autopilot_client

    def request(self, actor, project_id: str, request: RequestBuildRequest, *, idempotency_key) -> BuildHttpResult:
        with UnitOfWork(self.engine) as uow:
            return accept_build(
                uow, actor, project_id, request,
                idempotency_key=idempotency_key,
                enqueue_operation=self.enqueue_operation,
            )

    def list(
        self,
        actor,
        project_id: str,
        *,
        source_revision_id: str | None = None,
        task_id: str | None = None,
        limit: int = 50,
    ) -> BuildListView:
        with UnitOfWork(self.control_engine) as uow:
            validate_actor(actor)
            authorize_current(uow, actor, AuthoritativeResource(project_id, "project", project_id), "resource.read")
            return list_project_builds(
                uow.connection,
                project_id,
                source_revision_id=source_revision_id,
                task_id=task_id,
                limit=limit,
            )

    def query(self, actor, project_id: str, operation_id: str) -> BuildView:
        with UnitOfWork(self.control_engine) as uow:
            validate_actor(actor)
            is_task_recorded = (
                isinstance(actor, RecordedCommandActor)
                and actor.source_scope.resource_kind == "task"
            )
            is_project_recorded = (
                isinstance(actor, RecordedCommandActor)
                and actor.source_scope.resource_kind == "project"
            )
            if not is_task_recorded:
                authorize_current(uow, actor, AuthoritativeResource(project_id, "project", project_id), "resource.read")
            try:
                row, record = read_build_intent(uow.connection, operation_id)
            except BuildBoundaryError:
                if is_task_recorded:
                    lock_task_access(uow, actor, actor.source_scope.resource_id, "resource.read")
                raise
            if row["project_id"] != project_id:
                if is_task_recorded:
                    lock_task_access(uow, actor, actor.source_scope.resource_id, "resource.read")
                raise BuildBoundaryError("build_not_found", status_code=404)
            if record.source_kind == "candidate":
                if is_project_recorded:
                    task = read_task(uow.connection, record.task_id)
                    if task["project_id"] != project_id:
                        raise BuildBoundaryError("build_not_found", status_code=404)
                else:
                    task, _ = lock_task_access(uow, actor, record.task_id, "resource.read")
                    if task["project_id"] != project_id:
                        raise BuildBoundaryError("build_not_found", status_code=404)
                    authorize_current(uow, actor, AuthoritativeResource(
                        project_id, "operation", operation_id, task_id=record.task_id,
                    ), "operation.query")
            elif is_task_recorded:
                raise IdentityError("authorization_binding_mismatch")
            return build_view(uow.connection, record)
