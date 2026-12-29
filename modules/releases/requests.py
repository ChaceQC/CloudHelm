"""交付起点登记、推送后唤醒以及无 Task 的项目级直接交付入口。"""

from __future__ import annotations

from contextlib import closing
from typing import Literal
from uuid import uuid4

from sqlalchemy import insert, or_, select

from database.commands import CommandConflict, commands, lock_and_get, save_result
from database.readiness import assert_schema_ready
from database.uow import UnitOfWork, require_transaction
from modules.builds import definition as build_definition, toolchain as build_toolchain
from modules.builds.commands import accept_build
from modules.builds.queries import find_reusable_build, read_build_intent
from modules.builds.tables import build_runs
from modules.tasks.autopilot import enqueue_autopilot
from modules.common.errors import TaskBoundaryError
from modules.tasks.tables import task_completion_reports, tasks
from modules.execution import engineering_registry
from modules.identity.actors import AuthoritativeResource, validate_actor
from modules.identity.authorization import authorize_current
from modules.identity.autopilot import source_permission_revision
from modules.integration.merge_tables import merge_queue
from modules.projects.deliveries import insert_project_delivery_in_uow
from modules.projects.tables import project_deliveries, projects
from modules.releases.acceptance import latest_passed_source_acceptance
from modules.releases.source_verifications import accept_source_verification
from modules.releases.tables import releases
from modules.releases.validation import (
    accept_release_validation,
    latest_release_validation_for_build,
)
from modules.releases.validity import require_release_valid
from modules.repositories.push import PUSH_ACCEPTED_EVENT, PUSH_FINISHED_EVENT
from modules.repositories.revisions import read_source_revision
from modules.sync.events import append_event
from modules.sync.tables import event_log
from modules.workflow.autopilot import bind_autopilot_job
from modules.workflow.hooks import require_hook
from modules.common.git_objects import GitObjectStore
from modules.common.errors import WorkspaceFileError
from packages.contracts.common.primitives import Contract, Identifier
from packages.contracts.deployments.records import ReleaseManifest
from packages.contracts.identity.auth import CommandEnvelope, CommandIntent, request_digest
from packages.contracts.projects.settings import DeliveryPolicy
from packages.contracts.releases.build_records import (
    BuildFixedInputs,
    BuildSourceSpec,
    build_digest,
    compute_variant_digest,
)
from packages.contracts.releases.build_requests import BuildDefinition, RequestBuildRequest
from packages.contracts.releases.source_verifications import StartSourceVerificationRequest
from packages.contracts.releases.validations import (
    ProjectDeliveryCommandResult,
    StartProjectDeliveryRequest,
    StartReleaseValidationRequest,
)
from packages.contracts.workspaces.git import GitObjectId

PROJECT_DELIVERY_SCHEMA = "project-delivery-r1"

_AUTO_ACCEPTANCE_TRIGGER_CODES = frozenset({
    "source_acceptance_required",
    "source_acceptance_not_passed",
    "source_acceptance_revoked",
    "source_acceptance_required_checks_missing",
})
_WAIT_USER_VALIDATION_CODES = frozenset({
    "source_acceptance_required",
    "source_acceptance_not_passed",
    "source_acceptance_revoked",
    "release_human_test_pending",
    "release_human_test_revoked",
})


def read_delivery_start_options(
    connection,
    project_id: str,
    delivery_id: str,
) -> tuple[Literal["deploy", "release"], bool]:
    """从 delivery.started 事件读取交付启动选项（stop_after, auto_run_acceptance）。"""
    require_transaction(connection)
    payload = connection.scalar(
        select(event_log.c.payload)
        .where(
            event_log.c.project_id == project_id,
            event_log.c.aggregate_kind == "delivery",
            event_log.c.aggregate_id == delivery_id,
            event_log.c.event_type == "delivery.started",
        )
        .order_by(event_log.c.created_at.desc(), event_log.c.event_id.desc())
        .limit(1)
    )
    if not isinstance(payload, dict):
        return "deploy", True
    stop_after: Literal["deploy", "release"] = (
        "release" if payload.get("stop_after") == "release" else "deploy"
    )
    raw_auto = payload.get("auto_run_acceptance")
    auto_run_acceptance = True if raw_auto is None else bool(raw_auto)
    return stop_after, auto_run_acceptance


class DevelopmentResult(Contract):
    task_id: Identifier
    completion_report_id: Identifier
    attempt_id: Identifier
    integrated_commit: GitObjectId
    wait_for_push: bool


def _enqueue_release(uow, client, task_id, command_id):
    enqueue_autopilot(
        uow,
        client,
        "task.after_completed",
        task_id,
        command_id,
        f"auto-after-completed-{task_id}",
        trigger_kind="task_completed",
    )


def record_development_result(uow, client, task, command_id):
    db, task_id = uow.connection, task["task_id"]
    d, m, r = project_deliveries.c, merge_queue.c, task_completion_reports.c
    row = db.execute(select(
        d.delivery_id,
        d.policy_json["release"].astext.label("policy"),
        d.source_id,
        d.target_branch,
        m.record_json["attempt_id"].astext.label("attempt"),
        r.report_json["basis"]["integrated_source_ref"]["revision"].astext.label("commit"),
    ).select_from(
        project_deliveries.join(merge_queue, m.task_id == d.task_id)
        .join(task_completion_reports, r.task_id == d.task_id)
    ).where(
        d.task_id == task_id,
        m.state == "merged",
    ).order_by(m.position.desc()).limit(1)).one_or_none()
    if row is None:
        return
    result = DevelopmentResult(
        task_id=task_id,
        completion_report_id=task["completion_report_id"],
        attempt_id=row.attempt,
        integrated_commit=row.commit,
        wait_for_push=row.policy == "after_push",
    )
    append_event(
        db,
        command_id=command_id,
        project_id=task["project_id"],
        aggregate_kind="delivery",
        aggregate_id=row.delivery_id,
        aggregate_version=1,
        schema_version="development-result-r1",
        event_type="delivery.development_completed" if row.policy == "manual" else "delivery.release_requested",
        payload=result,
    )
    if row.policy == "manual":
        return
    if result.wait_for_push:
        # 推送可能在人工测试期间就已经成功。
        accepted, finished = event_log.alias("accepted"), event_log.alias("finished")
        intent = accepted.c.payload
        pushed = db.scalar(select(finished.c.event_id).join_from(
            accepted, finished, finished.c.aggregate_id == accepted.c.aggregate_id,
        ).where(
            accepted.c.project_id == task["project_id"],
            accepted.c.event_type == PUSH_ACCEPTED_EVENT,
            intent["project_destination"].as_boolean(),
            intent["source"]["source_id"].astext == row.source_id,
            intent["source_branch"].astext == row.target_branch,
            intent["source_commit"].astext == row.commit,
            or_(intent["attempt_id"].astext == row.attempt, intent["trigger"].astext == "manual"),
            finished.c.event_type == PUSH_FINISHED_EVENT,
            finished.c.payload["pushed_commit"].astext == row.commit,
        ).limit(1))
        if not pushed:
            return
    _enqueue_release(uow, client, task_id, command_id)


def resume_after_push_in_uow(uow, client, *, project_id, source_id, source_commit, target_branch, attempt_id):
    # 与完成命令按同一任务串行处理。无论哪个结果先到，后提交的一方都能看到前一个结果。
    m, d, t, e = merge_queue.c, project_deliveries.c, tasks.c, event_log.c
    attempt = m.record_json["attempt_id"].astext
    matches = select(t.task_id, t.state, d.delivery_id, attempt.label("attempt")).select_from(
        tasks.join(project_deliveries, d.task_id == t.task_id)
        .join(merge_queue, m.task_id == t.task_id)
        .join(event_log, e.event_id == attempt)
    ).where(
        d.project_id == project_id,
        d.source_id == source_id,
        d.target_branch == target_branch,
        d.policy_json["release"].astext == "after_push",
        m.state == "merged",
        t.deleted_at.is_(None),
        e.payload["snapshot"]["candidate_commit"].astext == source_commit,
    )
    if attempt_id is not None:
        matches = matches.where(attempt == attempt_id)
    for row in uow.connection.execute(matches.with_for_update(of=tasks)):
        if row.state != "completed":
            continue
        command_id = uow.connection.scalar(select(e.command_id).where(
            e.aggregate_id == row.delivery_id,
            e.event_type == "delivery.release_requested",
            e.payload["attempt_id"].astext == row.attempt,
            e.payload["integrated_commit"].astext == source_commit,
        ))
        if command_id:
            _enqueue_release(uow, client, row.task_id, command_id)


def enqueue_delivery_advance_in_uow(
    uow,
    client=None,
    *,
    project_id: str,
    delivery_id: str,
    source_command_id: str,
    permission_revision: int,
    action: str,
    dedupe_key: str,
    subject_kind: str = "delivery",
    subject_id: str | None = None,
    control_revision: int | None = None,
    input_revision: int | None = None,
    trigger_kind: str | None = None,
    related_object_kind: str | None = None,
    related_object_id: str | None = None,
) -> str | None:
    """在调用方事务内入队交付或发布自动推进任务，按 dedupe_key 去重。"""
    require_transaction(uow.connection)
    dbos_client = client if client is not None else getattr(uow, "client", None)
    if dbos_client is None:
        return None
    target_subject_id = subject_id if subject_id is not None else delivery_id
    return bind_autopilot_job(
        uow,
        dbos_client,
        action,
        target_subject_id,
        source_command_id,
        dedupe_key,
        subject_kind=subject_kind,
        project_id=project_id,
        permission_revision=permission_revision,
        control_revision=control_revision,
        input_revision=input_revision,
        trigger_kind=trigger_kind,
        related_object_kind=related_object_kind,
        related_object_id=related_object_id,
    )


def _dispatch_autopilot(
    enqueue_autopilot_fn,
    uow,
    *,
    project_id: str,
    delivery_id: str,
    source_command_id: str,
    permission_revision: int,
    action: str,
    dedupe_key: str,
    subject_kind: str = "delivery",
    subject_id: str | None = None,
    trigger_kind: str | None = None,
    related_object_kind: str | None = None,
    related_object_id: str | None = None,
):
    if enqueue_autopilot_fn is None:
        return None
    if callable(enqueue_autopilot_fn):
        return enqueue_autopilot_fn(
            uow,
            project_id=project_id,
            delivery_id=delivery_id,
            source_command_id=source_command_id,
            permission_revision=permission_revision,
            action=action,
            dedupe_key=dedupe_key,
            subject_kind=subject_kind,
            subject_id=subject_id if subject_id is not None else delivery_id,
            trigger_kind=trigger_kind,
            related_object_kind=related_object_kind,
            related_object_id=related_object_id,
        )
    return enqueue_delivery_advance_in_uow(
        uow,
        enqueue_autopilot_fn,
        project_id=project_id,
        delivery_id=delivery_id,
        source_command_id=source_command_id,
        permission_revision=permission_revision,
        action=action,
        dedupe_key=dedupe_key,
        subject_kind=subject_kind,
        subject_id=subject_id if subject_id is not None else delivery_id,
        trigger_kind=trigger_kind,
        related_object_kind=related_object_kind,
        related_object_id=related_object_id,
    )


def load_source_revision_definition(
    registration,
    resolved,
    *,
    platform: str = "linux/amd64",
    build_args: dict[str, str] | None = None,
) -> BuildDefinition:
    """从托管裸仓库读取只读源码版本并解析构建定义。"""
    rev = resolved.record
    try:
        with (
            engineering_registry.EngineeringRegistry(registration).admit(0) as storage,
            closing(GitObjectStore(storage.git_root)) as git,
        ):
            git.register_source(resolved.source)
            with git.open_revision(resolved.source, rev.source_revision_id, rev.commit_sha) as (tree, read_file):
                if tree.tree_id != rev.tree_id or tree.manifest_digest != rev.file_manifest_digest:
                    raise TaskBoundaryError("build_source_content_mismatch")
                files = {entry.path: read_file(entry) for entry in tree.files}
        return build_definition.definition_for_source_revision(
            files,
            platform=platform,
            build_args=build_args,
        )
    except build_toolchain.ProbeFailure as failure:
        raise TaskBoundaryError(failure.category) from None
    except WorkspaceFileError as error:
        raise TaskBoundaryError(error.code) from None
    except (OSError, engineering_registry.DevelopmentStorageError, engineering_registry.EngineeringRegistryError):
        raise TaskBoundaryError("source_storage_unavailable", status_code=503) from None


def _resolve_binding_ids(db, project_id: str, project_row, requested: tuple[str, ...]) -> tuple[str, ...]:
    if not requested:
        return tuple(project_row["default_deployment_binding_ids"] or ())
    if not require_hook("delivery.check_deployment_bindings")(db, project_id, requested):
        raise TaskBoundaryError("environment_binding_not_found", status_code=404)
    return requested


def _find_matching_source_build_without_definition(db, project_id: str, source_revision_id: str, build_args: dict[str, str]):
    op_ids = db.scalars(
        select(build_runs.c.operation_id)
        .where(
            build_runs.c.project_id == project_id,
            build_runs.c.source_kind == "source_revision",
            build_runs.c.source_revision_id == source_revision_id,
        )
        .order_by(build_runs.c.accepted_at.desc(), build_runs.c.operation_id.desc())
        .limit(16)
    ).all()
    for op_id in op_ids:
        _, record = read_build_intent(db, op_id)
        if dict(record.fixed_inputs.build_args) != dict(build_args):
            continue
        reusable = find_reusable_build(
            db,
            project_id,
            source_revision_id=source_revision_id,
            build_input_digest=record.build_input_digest,
        )
        if reusable is not None:
            return reusable
    return None


def start_project_delivery(
    uow,
    actor,
    project_id: str,
    request: StartProjectDeliveryRequest,
    *,
    idempotency_key: str,
    enqueue_build=None,
    enqueue_validation=None,
    enqueue_source_verification=None,
    enqueue_autopilot=None,
    definition: BuildDefinition | None = None,
    engineering_registration=None,
) -> ProjectDeliveryCommandResult:
    """从已有源码版本或已有 Release 发起无开发任务的直接交付。"""
    db = uow.connection
    require_transaction(db)
    validate_actor(actor)
    assert_schema_ready(db)
    if type(request) is not StartProjectDeliveryRequest:
        raise TaskBoundaryError("project_delivery_request_invalid", status_code=422)

    resource = AuthoritativeResource(project_id, "project", project_id)
    authorization = authorize_current(uow, actor, resource, "project.manage")
    authorize_current(uow, actor, resource, "resource.read")

    intent = CommandIntent(
        request_schema_revision=PROJECT_DELIVERY_SCHEMA,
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
    try:
        existing = lock_and_get(db, envelope)
    except CommandConflict as error:
        raise TaskBoundaryError(str(error)) from None
    if existing is not None:
        return ProjectDeliveryCommandResult.model_validate(existing.result)

    project_row = db.execute(select(
        projects.c.revision,
        projects.c.delivery_policy,
        projects.c.default_deployment_binding_ids,
    ).where(projects.c.project_id == project_id)).mappings().one_or_none()
    if project_row is None:
        raise TaskBoundaryError("project_not_found", status_code=404)
    policy = DeliveryPolicy.model_validate(project_row["delivery_policy"] or {})
    binding_ids = (
        ()
        if request.stop_after == "release"
        else _resolve_binding_ids(db, project_id, project_row, request.binding_ids)
    )
    delivery_id = "delivery-" + envelope.command_id

    if request.release_id is not None:
        require_release_valid(db, project_id, request.release_id)
        rel_row = db.execute(select(releases.c.value_json).where(
            releases.c.project_id == project_id,
            releases.c.release_id == request.release_id,
        )).mappings().one()
        manifest = ReleaseManifest.model_validate(rel_row["value_json"])
        resolved_rev = read_source_revision(db, project_id, manifest.source_revision_id)

        insert_project_delivery_in_uow(
            db,
            delivery_id=delivery_id,
            project_id=project_id,
            task_id=None,
            command_id=envelope.command_id,
            origin="release",
            source_id=manifest.repository_id,
            source_revision_id=manifest.source_revision_id,
            source_commit=manifest.source_commit,
            target_branch=resolved_rev.record.branch,
            release_id=manifest.release_id,
            project_revision=int(project_row["revision"]),
            policy_json=policy.model_dump(mode="json"),
            binding_ids=binding_ids,
        )
        result = ProjectDeliveryCommandResult(
            command_id=envelope.command_id,
            project_id=project_id,
            delivery_id=delivery_id,
            origin="release",
            source_revision_id=manifest.source_revision_id,
            release_id=manifest.release_id,
            binding_ids=binding_ids,
            stop_after=request.stop_after,
            auto_run_acceptance=request.auto_run_acceptance,
            status="accepted" if binding_ids else "completed",
        )
        append_event(
            db,
            command_id=envelope.command_id,
            project_id=project_id,
            aggregate_kind="delivery",
            aggregate_id=delivery_id,
            aggregate_version=1,
            event_type="delivery.started",
            schema_version=PROJECT_DELIVERY_SCHEMA,
            payload=result,
        )
        save_result(db, envelope, result, status_code=202, authorization=authorization.envelope)
        if binding_ids:
            _dispatch_autopilot(
                enqueue_autopilot,
                uow,
                project_id=project_id,
                delivery_id=delivery_id,
                source_command_id=envelope.command_id,
                permission_revision=authorization.envelope.permission_revision,
                action="release.prepare_deployments",
                dedupe_key=f"auto-prepare-deployments-{delivery_id}",
                subject_kind="delivery",
                subject_id=delivery_id,
                trigger_kind="delivery_started",
                related_object_kind="release",
                related_object_id=manifest.release_id,
            )
        return result

    assert request.source_revision_id is not None
    resolved = read_source_revision(db, project_id, request.source_revision_id)
    rev = resolved.record
    target = require_hook("delivery.resolve_build_runner")(project_id, connection=db)
    platform = target.platform if target is not None else "linux/amd64"

    resolved_definition = definition
    if resolved_definition is None and engineering_registration is not None:
        resolved_definition = load_source_revision_definition(
            engineering_registration,
            resolved,
            platform=platform,
            build_args=dict(request.build_args),
        )

    reusable = None
    if resolved_definition is not None:
        effective_args = {**resolved_definition.build_args, **request.build_args}
        source_spec = BuildSourceSpec(
            source_kind="source_revision",
            repository_id=rev.repository_id,
            source_revision_id=rev.source_revision_id,
            commit_sha=rev.commit_sha,
            subdirectory=rev.subdirectory,
            tree_id=rev.tree_id,
            file_manifest_digest=rev.file_manifest_digest,
        )
        fixed = BuildFixedInputs(
            source_kind="source_revision",
            source=source_spec,
            definition=resolved_definition,
            build_args=effective_args,
            variant_digest=compute_variant_digest(resolved_definition, effective_args),
            task_context=None,
        )
        reusable = find_reusable_build(
            db,
            project_id,
            source_revision_id=rev.source_revision_id,
            build_input_digest=build_digest(fixed),
        )
    else:
        reusable = _find_matching_source_build_without_definition(
            db, project_id, rev.source_revision_id, dict(request.build_args),
        )

    insert_project_delivery_in_uow(
        db,
        delivery_id=delivery_id,
        project_id=project_id,
        task_id=None,
        command_id=envelope.command_id,
        origin="source_revision",
        source_id=rev.repository_id,
        source_revision_id=rev.source_revision_id,
        source_commit=rev.commit_sha,
        target_branch=rev.branch,
        release_id=None,
        project_revision=int(project_row["revision"]),
        policy_json=policy.model_dump(mode="json"),
        binding_ids=binding_ids,
    )

    reused_build_op_id: str | None = None
    build_op_id: str | None = None
    source_verification_id: str | None = None
    validation_op_id: str | None = None
    status = "accepted"

    if reusable is not None:
        reused_build_op_id = reusable.record.operation_id
        build_op_id = reusable.record.operation_id
        effective_acceptance_id = request.source_acceptance_id
        if effective_acceptance_id is None and request.auto_run_acceptance:
            passed_acc = latest_passed_source_acceptance(
                db,
                project_id,
                build_operation_id=build_op_id,
                source_revision_id=rev.source_revision_id,
            )
            if passed_acc is not None:
                effective_acceptance_id = passed_acc.acceptance_id
        try:
            with db.begin_nested():
                validation = accept_release_validation(
                    uow,
                    actor,
                    project_id,
                    StartReleaseValidationRequest(
                        build_operation_id=build_op_id,
                        source_kind="source_revision",
                        source_acceptance_id=effective_acceptance_id,
                        expected_project_revision=int(project_row["revision"]),
                        delivery_id=delivery_id,
                    ),
                    idempotency_key=f"delivery-validate-{delivery_id}",
                    enqueue_operation=enqueue_validation,
                )
                validation_op_id = validation.operation_id
        except TaskBoundaryError as error:
            if (
                request.auto_run_acceptance
                and request.source_acceptance_id is None
                and error.code in _AUTO_ACCEPTANCE_TRIGGER_CODES
            ):
                ver = accept_source_verification(
                    uow,
                    actor,
                    project_id,
                    StartSourceVerificationRequest(
                        source_revision_id=rev.source_revision_id,
                        mode="acceptance",
                        build_args=dict(request.build_args),
                    ),
                    idempotency_key=f"delivery-srcver-{delivery_id}",
                    enqueue_operation=enqueue_source_verification,
                    delivery_id=delivery_id,
                    build_operation_id=build_op_id,
                )
                source_verification_id = ver.verification_id
                status = "accepted"
            elif error.code in _WAIT_USER_VALIDATION_CODES:
                status = "waiting_user"
            elif error.code == "validation_operation_pending":
                pending = latest_release_validation_for_build(db, project_id, build_op_id)
                validation_op_id = pending.operation_id if pending is not None else None
                status = "waiting_external"
            else:
                raise
    else:
        if resolved_definition is None:
            raise TaskBoundaryError("source_storage_unavailable", status_code=503)
        build_req = RequestBuildRequest(
            source_kind="source_revision",
            source_revision_id=rev.source_revision_id,
            definition=resolved_definition,
            build_args=dict(request.build_args),
        )
        build_res = accept_build(
            uow,
            actor,
            project_id,
            build_req,
            idempotency_key=f"delivery-build-{delivery_id}",
            enqueue_operation=enqueue_build,
        )
        if build_res.status_code != 202 or build_res.body.operation_id is None:
            raise TaskBoundaryError(
                build_res.body.code,
                status_code=build_res.status_code if build_res.status_code in {409, 422} else 409,
            )
        build_op_id = build_res.body.operation_id

    result = ProjectDeliveryCommandResult(
        command_id=envelope.command_id,
        project_id=project_id,
        delivery_id=delivery_id,
        origin="source_revision",
        source_revision_id=rev.source_revision_id,
        release_id=None,
        binding_ids=binding_ids,
        stop_after=request.stop_after,
        auto_run_acceptance=request.auto_run_acceptance,
        reused_build_operation_id=reused_build_op_id,
        build_operation_id=build_op_id,
        source_verification_id=source_verification_id,
        validation_operation_id=validation_op_id,
        status=status,
    )
    append_event(
        db,
        command_id=envelope.command_id,
        project_id=project_id,
        aggregate_kind="delivery",
        aggregate_id=delivery_id,
        aggregate_version=1,
        event_type="delivery.started",
        schema_version=PROJECT_DELIVERY_SCHEMA,
        payload=result,
    )
    save_result(db, envelope, result, status_code=202, authorization=authorization.envelope)
    return result


def notify_delivery_after_build_in_uow(
    uow,
    *,
    project_id: str,
    build_operation_id: str,
    source_revision_id: str | None = None,
    client=None,
) -> int:
    """在构建结果落库的同一事务内，唤醒关联的项目级源码交付继续推进。"""
    if client is None:
        return 0
    db = uow.connection
    require_transaction(db)
    resolved_revision = source_revision_id
    if resolved_revision is None:
        resolved_revision = db.scalar(
            select(build_runs.c.source_revision_id).where(
                build_runs.c.project_id == project_id,
                build_runs.c.operation_id == build_operation_id,
            )
        )

    d, e = project_deliveries.c, event_log.c
    matched: list[tuple[str, str]] = []
    seen_ids: set[str] = set()

    started_rows = db.execute(
        select(d.delivery_id, d.command_id)
        .select_from(project_deliveries.join(event_log, e.aggregate_id == d.delivery_id))
        .where(
            d.project_id == project_id,
            d.origin == "source_revision",
            d.release_id.is_(None),
            e.project_id == project_id,
            e.aggregate_kind == "delivery",
            e.event_type == "delivery.started",
            e.payload["build_operation_id"].astext == build_operation_id,
        )
    ).all()
    for delivery_id, source_command_id in started_rows:
        if delivery_id not in seen_ids:
            seen_ids.add(delivery_id)
            matched.append((delivery_id, source_command_id))

    if resolved_revision is not None:
        rev_rows = db.execute(
            select(d.delivery_id, d.command_id)
            .where(
                d.project_id == project_id,
                d.origin == "source_revision",
                d.release_id.is_(None),
                d.source_revision_id == resolved_revision,
            )
            .order_by(d.created_at.desc(), d.delivery_id.desc())
            .limit(64)
        ).all()
        for delivery_id, source_command_id in rev_rows:
            if delivery_id not in seen_ids:
                seen_ids.add(delivery_id)
                matched.append((delivery_id, source_command_id))

    enqueued = 0
    from modules.common.outcomes import make_bounded_dedupe_key

    for delivery_id, source_command_id in matched:
        cmd_ok = db.scalar(
            select(commands.c.command_id).where(
                commands.c.command_id == source_command_id,
                commands.c.project_id == project_id,
                commands.c.status_code >= 200,
                commands.c.status_code < 300,
            )
        )
        if cmd_ok is None:
            continue
        permission = source_permission_revision(uow, project_id, source_command_id)
        enqueue_delivery_advance_in_uow(
            uow,
            client,
            project_id=project_id,
            delivery_id=delivery_id,
            source_command_id=source_command_id,
            permission_revision=permission,
            action="delivery.after_build",
            dedupe_key=make_bounded_dedupe_key("auto-after-build", delivery_id, build_operation_id),
            subject_kind="delivery",
            subject_id=delivery_id,
            trigger_kind="build_finished",
            related_object_kind="build_operation",
            related_object_id=build_operation_id,
        )
        enqueued += 1
    return enqueued


def notify_delivery_after_build(engine, client, build_operation_id: str) -> int:
    """按构建操作 ID 开启短事务并唤醒关联的源码交付，供非事务上下文兼容调用。"""
    if client is None:
        return 0
    with UnitOfWork(engine) as uow:
        row = uow.connection.execute(
            select(build_runs.c.project_id, build_runs.c.source_revision_id).where(
                build_runs.c.operation_id == build_operation_id,
            )
        ).one_or_none()
        if row is None:
            return 0
        return notify_delivery_after_build_in_uow(
            uow,
            project_id=row.project_id,
            build_operation_id=build_operation_id,
            source_revision_id=row.source_revision_id,
            client=client,
        )
