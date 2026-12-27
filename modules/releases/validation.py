"""发布验证命令受理、撤销与对外统一入口。"""

from __future__ import annotations

from datetime import UTC
from uuid import uuid4

from sqlalchemy import func, insert, select

from database.commands import CommandConflict, lock_and_get, save_result
from database.readiness import assert_schema_ready
from database.uow import require_transaction
from modules.common.errors import TaskBoundaryError
from modules.execution.operation_index import register_operation
from modules.identity.actors import AuthoritativeResource, validate_actor
from modules.identity.authorization import authorize_current
from modules.projects.tables import project_deliveries
from modules.releases.tables import release_validations
from modules.compose.validation_recipe import artifacts_digest, delivery_digest, variant_digest
from modules.releases.validation_results import (
    ARTIFACT_RUNTIME_SCHEMA,
    GENERIC_ACCEPTANCE_SCOPE,
    RELEASE_VALIDATION_REVOKE_SCHEMA,
    RELEASE_VALIDATION_SCHEMA,
    RuntimeValidationObservation,
    ValidationBasis,
    _accepted_scopes,
    _archive_validation_evidence,
    _next_event_version,
    _persist_validation_update,
    _read_validation_by_id,
    _row_to_validation,
    _runtime_scope,
    _select_evidence_scope,
    latest_release_validation_for_build,
    latest_release_validation_for_delivery,
    list_release_validations,
    read_release_validation,
    require_release_validation_progress,
    verify_validation_basis,
)
from modules.releases.validation_runner import (
    _authorize_project_actor,
    _classify_error_code,
    _enqueue_after_validation_in_uow,
    _execute_local,
    _fail_param,
    _recover_interrupted_validation,
    _transition_validation,
    _validation_parameter_value,
    build_validation_configuration,
    execute_release_validation,
    maintain_release_validation_cleanup,
    stop_validation_group,
    validation_config_file_content,
)
from modules.sync.events import append_event
from packages.contracts.common.primitives import Contract, Identifier
from packages.contracts.identity.auth import CommandEnvelope, CommandIntent, request_digest
from packages.contracts.releases.validations import (
    ReleaseValidationRecord,
    StartReleaseValidationRequest,
)


class _RevokeValidationBody(Contract):
    operation_id: Identifier
    reason: Identifier


def _prepare_validation_command(
    uow, actor, project_id: str, request: StartReleaseValidationRequest, idempotency_key: str,
) -> tuple[object, CommandEnvelope, ReleaseValidationRecord | None]:
    db = uow.connection
    project = AuthoritativeResource(project_id, "project", project_id)
    manage = authorize_current(uow, actor, project, "project.manage")
    authorize_current(uow, actor, project, "resource.read")
    authorize_current(uow, actor, project, "fact.archive")

    intent = CommandIntent(
        request_schema_revision=RELEASE_VALIDATION_SCHEMA,
        caller=manage.envelope.caller, scope=manage.envelope.scope, target=manage.envelope.target,
        action=manage.envelope.action, expected_resource_revision=request.expected_project_revision,
    )
    command = CommandEnvelope(
        **intent.model_dump(), command_id=uuid4().hex,
        idempotency_key=idempotency_key, request_digest=request_digest(intent, request),
    )
    try:
        previous = lock_and_get(db, command)
    except CommandConflict as error:
        raise TaskBoundaryError(str(error)) from None
    if previous is not None:
        return manage, command, ReleaseValidationRecord.model_validate(previous.result)
    if manage.envelope.resource_revision != request.expected_project_revision:
        raise TaskBoundaryError("resource_revision_conflict")

    if request.delivery_id is not None:
        delivery_exists = db.scalar(select(project_deliveries.c.delivery_id).where(
            project_deliveries.c.project_id == project_id, project_deliveries.c.delivery_id == request.delivery_id,
        ))
        if delivery_exists is None:
            raise TaskBoundaryError("delivery_not_found", status_code=404)
    return manage, command, None


def _build_queued_validation_record(
    project_id: str, request: StartReleaseValidationRequest, command: CommandEnvelope, basis: ValidationBasis, now,
) -> tuple[ReleaseValidationRecord, str]:
    artifacts = tuple(sorted(basis.build_view.content.artifacts, key=lambda item: item.role))
    art_digest = artifacts_digest(artifacts)
    record = ReleaseValidationRecord(
        operation_id="release-validation-" + command.command_id,
        command_id=command.command_id,
        project_id=project_id,
        source_kind=basis.source_kind,
        source_revision_id=basis.source_revision_id,
        build_operation_id=basis.build_view.record.operation_id,
        task_id=basis.task_id,
        delivery_id=request.delivery_id,
        state="queued",
        stage="queued",
        acceptance_ref=basis.acceptance_ref,
        human_test_ref=basis.human_test_ref,
        variant_digest=variant_digest(basis.build_view.record),
        artifacts=artifacts,
        artifacts_digest=art_digest,
        created_at=now,
        updated_at=now,
    )
    return record, art_digest


def _insert_queued_validation(
    db, project_id: str, request: StartReleaseValidationRequest, manage, command: CommandEnvelope, basis: ValidationBasis,
) -> ReleaseValidationRecord:
    pending_id = db.scalar(select(release_validations.c.operation_id).where(
        release_validations.c.project_id == project_id,
        release_validations.c.build_operation_id == basis.build_view.record.operation_id,
        release_validations.c.state.in_(("queued", "running")),
    ).with_for_update().limit(1))
    if pending_id is not None:
        raise TaskBoundaryError("validation_operation_pending", object_ids=(pending_id,))

    now = db.scalar(select(func.clock_timestamp())).astimezone(UTC)
    record, art_digest = _build_queued_validation_record(project_id, request, command, basis, now)
    save_result(db, command, record, status_code=202, authorization=manage.envelope)
    register_operation(
        db, operation_id=record.operation_id, project_id=project_id, kind="release_check",
        owner_kind="project", owner_id=project_id, command_id=command.command_id,
        request_digest=command.request_digest, record_id=record.operation_id,
        authorization_action=command.action, input_version=basis.build_view.record.operation_id,
        task_id=basis.task_id, control_revision=None,
    )
    db.execute(insert(release_validations).values(
        operation_id=record.operation_id, command_id=command.command_id, project_id=project_id,
        source_kind=record.source_kind, source_revision_id=record.source_revision_id,
        build_operation_id=record.build_operation_id, task_id=record.task_id, delivery_id=record.delivery_id,
        acceptance_ref_json=record.acceptance_ref.model_dump(mode="json") if record.acceptance_ref else None,
        human_test_ref_json=record.human_test_ref.model_dump(mode="json") if record.human_test_ref else None,
        state=record.state, stage=record.stage, reservation_id=None, artifacts_digest=art_digest,
        verification_config_digest=None, value_json=record.model_dump(mode="json"),
        digest=delivery_digest(record), authorization_decision_id=manage.envelope.decision_id,
        created_at=now, updated_at=now, finished_at=None,
    ))
    append_event(
        db, command_id=command.command_id, project_id=project_id,
        aggregate_kind="release_validation", aggregate_id=record.operation_id, aggregate_version=1,
        event_type="release.validation_queued", schema_version=RELEASE_VALIDATION_SCHEMA, payload=record,
    )
    return record


def accept_release_validation(
    uow, actor, project_id: str, request: StartReleaseValidationRequest,
    *, idempotency_key: str, enqueue_operation=None,
) -> ReleaseValidationRecord:
    """受理项目级发布验证请求，在同一短事务内落库、登记工程操作并入队工作流。"""
    db = uow.connection
    require_transaction(db)
    validate_actor(actor)
    assert_schema_ready(db)
    if type(request) is not StartReleaseValidationRequest:
        raise TaskBoundaryError("release_validation_request_invalid", status_code=422)

    manage, command, previous = _prepare_validation_command(uow, actor, project_id, request, idempotency_key)
    if previous is not None:
        return previous

    basis = verify_validation_basis(
        db, project_id, request.source_kind, request.build_operation_id,
        report_id=request.report_id, source_acceptance_id=request.source_acceptance_id,
    )
    record = _insert_queued_validation(db, project_id, request, manage, command, basis)
    if enqueue_operation is not None:
        enqueue_operation(uow, record.operation_id, command.command_id, record.operation_id, 1, command.request_digest)
    return record


def revoke_release_validation(
    uow, actor, project_id: str, operation_id: str, *, reason: str, idempotency_key: str,
) -> ReleaseValidationRecord:
    """撤销已结束的发布验证记录；运行中的验证需先完成或清理结束。"""
    db = uow.connection
    require_transaction(db)
    validate_actor(actor)
    assert_schema_ready(db)

    resource = AuthoritativeResource(project_id, "project", project_id)
    manage = authorize_current(uow, actor, resource, "project.manage")
    authorize_current(uow, actor, resource, "resource.read")

    intent = CommandIntent(
        request_schema_revision=RELEASE_VALIDATION_REVOKE_SCHEMA, caller=actor.principal,
        scope=resource.scope, target=resource.target_scope, action="project.manage", expected_resource_revision=0,
    )
    envelope = CommandEnvelope(
        **intent.model_dump(), command_id=uuid4().hex, idempotency_key=idempotency_key,
        request_digest=request_digest(intent, _RevokeValidationBody(operation_id=operation_id, reason=reason)),
    )
    try:
        existing = lock_and_get(db, envelope)
    except CommandConflict as error:
        raise TaskBoundaryError(str(error)) from None
    if existing is not None:
        return ReleaseValidationRecord.model_validate(existing.result)

    record = read_release_validation(db, project_id, operation_id, for_update=True)
    if record is None:
        raise TaskBoundaryError("release_validation_not_found", status_code=404)
    if record.state in {"queued", "running"}:
        raise TaskBoundaryError("release_validation_in_progress")
    if record.revoked_at is None:
        now = db.scalar(select(func.clock_timestamp())).astimezone(UTC)
        record = record.model_copy(update={
            "state": "revoked", "revoked_at": now, "revoked_reason": reason, "updated_at": now,
        })
        _persist_validation_update(
            db, record, event_type="release.validation_revoked", event_command_id=envelope.command_id,
        )
    save_result(db, envelope, record, status_code=200, authorization=manage.envelope)
    return record


__all__ = [
    "ARTIFACT_RUNTIME_SCHEMA", "GENERIC_ACCEPTANCE_SCOPE", "RELEASE_VALIDATION_REVOKE_SCHEMA",
    "RELEASE_VALIDATION_SCHEMA", "RuntimeValidationObservation", "ValidationBasis",
    "_accepted_scopes", "_archive_validation_evidence", "_authorize_project_actor",
    "_classify_error_code", "_enqueue_after_validation_in_uow", "_execute_local", "_fail_param",
    "_next_event_version", "_persist_validation_update", "_read_validation_by_id",
    "_recover_interrupted_validation", "_row_to_validation", "_runtime_scope",
    "_select_evidence_scope", "_transition_validation", "_validation_parameter_value",
    "accept_release_validation", "build_validation_configuration", "execute_release_validation",
    "latest_release_validation_for_build", "latest_release_validation_for_delivery",
    "list_release_validations", "maintain_release_validation_cleanup", "read_release_validation",
    "require_release_validation_progress", "revoke_release_validation", "stop_validation_group",
    "validation_config_file_content", "verify_validation_basis",
]
