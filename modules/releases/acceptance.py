"""直接提交源码运行独立验收脚本的结果登记、核对与撤销。"""

from __future__ import annotations

from datetime import UTC
from uuid import uuid4

from pydantic import ValidationError
from sqlalchemy import func, insert, select, update

from database.commands import CommandConflict, lock_and_get, save_result
from database.readiness import assert_schema_ready
from database.uow import require_transaction
from modules.common.text_safety import safe_context_text
from modules.common.errors import BuildBoundaryError
from modules.builds.queries import build_view, read_build_intent
from modules.common.errors import TaskBoundaryError
from modules.identity.actors import AuthoritativeResource, validate_actor
from modules.identity.authorization import authorize_current
from modules.projects.tables import projects
from modules.releases.tables import source_acceptances
from modules.compose.validation_recipe import delivery_digest
from modules.repositories.revisions import read_source_revision
from modules.sync.events import append_event
from packages.contracts.common.primitives import Contract, Identifier
from packages.contracts.common.references import EngineeringRef
from packages.contracts.identity.auth import CommandEnvelope, CommandIntent, request_digest
from packages.contracts.projects.settings import DeliveryPolicy
from packages.contracts.releases.build_records import BuildRunRecord
from packages.contracts.releases.validations import (
    RecordSourceAcceptanceRequest,
    SourceAcceptanceListView,
    SourceAcceptanceRecord,
)

SOURCE_ACCEPTANCE_SCHEMA = "source-acceptance-r1"
SOURCE_ACCEPTANCE_REVOKE_SCHEMA = "source-acceptance-revoke-r1"


class _RevokeAcceptanceBody(Contract):
    acceptance_id: Identifier
    reason: Identifier


def acceptance_content_digest(project_id: str, request: RecordSourceAcceptanceRequest) -> str:
    return delivery_digest({
        "project_id": project_id,
        "source_revision_id": request.source_revision_id,
        "build_operation_id": request.build_operation_id,
        "status": request.status,
        "required_checks": list(request.required_checks),
        "passed_checks": list(request.passed_checks),
        "failed_checks": list(request.failed_checks),
        "test_environment": dict(sorted(request.test_environment.items())),
        "summary": request.summary,
    })


def source_acceptance_ref(record: SourceAcceptanceRecord) -> EngineeringRef:
    return EngineeringRef(
        kind="evidence",
        object_id=record.acceptance_id,
        revision=SOURCE_ACCEPTANCE_SCHEMA,
        authority="releases",
        digest=record.digest,
        digest_algorithm="sha256",
    )


def _row_to_record(row) -> SourceAcceptanceRecord:
    try:
        record = SourceAcceptanceRecord.model_validate(row["result_json"])
    except ValidationError:
        raise TaskBoundaryError("source_acceptance_record_invalid") from None
    if (
        record.acceptance_id != row["acceptance_id"]
        or record.project_id != row["project_id"]
        or record.source_revision_id != row["source_revision_id"]
        or record.build_operation_id != row["build_operation_id"]
        or record.command_id != row["command_id"]
        or record.status != row["status"]
        or record.digest != row["digest"]
        or record.revoked_reason != row["revoked_reason"]
    ):
        raise TaskBoundaryError("source_acceptance_record_invalid")
    return record


def _check_safe_acceptance_text(request: RecordSourceAcceptanceRequest) -> None:
    if request.summary and safe_context_text(request.summary) != request.summary:
        raise TaskBoundaryError("source_acceptance_sensitive_value", status_code=422)
    for key, value in request.test_environment.items():
        pair = f"{key}={value}"
        if safe_context_text(pair) != pair:
            raise TaskBoundaryError("source_acceptance_sensitive_value", status_code=422)


def record_source_acceptance(
    uow,
    actor,
    project_id: str,
    request: RecordSourceAcceptanceRequest,
    *,
    idempotency_key: str,
) -> SourceAcceptanceRecord:
    """登记直接提交源码及对应构建的独立验收脚本结果。"""
    db = uow.connection
    require_transaction(db)
    validate_actor(actor)
    assert_schema_ready(db)
    if type(request) is not RecordSourceAcceptanceRequest:
        raise TaskBoundaryError("source_acceptance_request_invalid", status_code=422)
    _check_safe_acceptance_text(request)

    resource = AuthoritativeResource(project_id, "project", project_id)
    manage = authorize_current(uow, actor, resource, "project.manage")
    authorize_current(uow, actor, resource, "resource.read")
    authorize_current(uow, actor, resource, "fact.archive")

    intent = CommandIntent(
        request_schema_revision=SOURCE_ACCEPTANCE_SCHEMA,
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
        return SourceAcceptanceRecord.model_validate(existing.result)

    read_source_revision(db, project_id, request.source_revision_id)
    try:
        _, build_record = read_build_intent(db, request.build_operation_id)
    except BuildBoundaryError as error:
        raise TaskBoundaryError(error.code, status_code=error.status_code) from None
    if build_record.project_id != project_id:
        raise TaskBoundaryError("build_not_found", status_code=404)
    if build_record.source_kind != "source_revision" or build_record.task_id is not None:
        raise TaskBoundaryError("source_acceptance_build_source_mismatch")
    if build_record.source_revision_id != request.source_revision_id:
        raise TaskBoundaryError("source_acceptance_revision_mismatch")
    bview = build_view(db, build_record)
    if (
        bview.state != "succeeded"
        or not bview.content_verified
        or bview.content is None
        or not bview.content.applicable
        or bview.execution is None
        or not bview.execution.applicable
    ):
        raise TaskBoundaryError("release_build_not_verified")

    declared = set(build_record.fixed_inputs.definition.acceptance.check_ids())
    if declared and not declared <= set(request.required_checks):
        raise TaskBoundaryError("source_acceptance_required_checks_missing", status_code=422)

    now = db.scalar(select(func.clock_timestamp())).astimezone(UTC)
    digest = acceptance_content_digest(project_id, request)
    acceptance_id = "src-acc-" + envelope.command_id
    record = SourceAcceptanceRecord(
        acceptance_id=acceptance_id,
        project_id=project_id,
        source_revision_id=request.source_revision_id,
        build_operation_id=request.build_operation_id,
        command_id=envelope.command_id,
        status=request.status,
        required_checks=request.required_checks,
        passed_checks=request.passed_checks,
        failed_checks=request.failed_checks,
        test_environment=dict(request.test_environment),
        summary=request.summary,
        digest=digest,
        created_at=now,
    )
    db.execute(insert(source_acceptances).values(
        acceptance_id=acceptance_id,
        project_id=project_id,
        source_revision_id=request.source_revision_id,
        build_operation_id=request.build_operation_id,
        command_id=envelope.command_id,
        status=record.status,
        required_checks_json=list(request.required_checks),
        test_environment_json=dict(request.test_environment),
        result_json=record.model_dump(mode="json"),
        digest=digest,
        authorization_decision_id=manage.envelope.decision_id,
        created_at=now,
    ))
    append_event(
        db,
        command_id=envelope.command_id,
        project_id=project_id,
        aggregate_kind="source_acceptance",
        aggregate_id=acceptance_id,
        aggregate_version=1,
        event_type="release.source_acceptance_recorded",
        schema_version=SOURCE_ACCEPTANCE_SCHEMA,
        payload=record,
    )
    save_result(db, envelope, record, status_code=201, authorization=manage.envelope)
    return record


def read_source_acceptance(
    connection,
    project_id: str,
    acceptance_id: str,
    *,
    for_update: bool = False,
) -> SourceAcceptanceRecord | None:
    require_transaction(connection)
    stmt = select(source_acceptances).where(
        source_acceptances.c.project_id == project_id,
        source_acceptances.c.acceptance_id == acceptance_id,
    )
    if for_update:
        stmt = stmt.with_for_update()
    row = connection.execute(stmt).mappings().one_or_none()
    if row is None:
        return None
    return _row_to_record(row)


def latest_source_acceptance(
    connection,
    project_id: str,
    *,
    build_operation_id: str,
    source_revision_id: str,
) -> SourceAcceptanceRecord | None:
    require_transaction(connection)
    row = connection.execute(
        select(source_acceptances)
        .where(
            source_acceptances.c.project_id == project_id,
            source_acceptances.c.build_operation_id == build_operation_id,
            source_acceptances.c.source_revision_id == source_revision_id,
        )
        .order_by(source_acceptances.c.created_at.desc(), source_acceptances.c.acceptance_id.desc())
        .limit(1)
    ).mappings().one_or_none()
    return _row_to_record(row) if row is not None else None


def latest_passed_source_acceptance(
    connection,
    project_id: str,
    *,
    build_operation_id: str,
    source_revision_id: str,
) -> SourceAcceptanceRecord | None:
    """查询指定构建与源码版本最近一条有效且未撤销的通过验收记录。"""
    require_transaction(connection)
    row = connection.execute(
        select(source_acceptances)
        .where(
            source_acceptances.c.project_id == project_id,
            source_acceptances.c.build_operation_id == build_operation_id,
            source_acceptances.c.source_revision_id == source_revision_id,
            source_acceptances.c.status == "passed",
            source_acceptances.c.revoked_at.is_(None),
        )
        .order_by(source_acceptances.c.created_at.desc(), source_acceptances.c.acceptance_id.desc())
        .limit(1)
    ).mappings().one_or_none()
    return _row_to_record(row) if row is not None else None


def list_source_acceptances(
    connection,
    project_id: str,
    *,
    source_revision_id: str | None = None,
    build_operation_id: str | None = None,
    limit: int = 50,
) -> SourceAcceptanceListView:
    """按项目及可选源码版本/构建操作列出独立源码验收记录。"""
    require_transaction(connection)
    stmt = select(source_acceptances).where(source_acceptances.c.project_id == project_id)
    if source_revision_id is not None:
        stmt = stmt.where(source_acceptances.c.source_revision_id == source_revision_id)
    if build_operation_id is not None:
        stmt = stmt.where(source_acceptances.c.build_operation_id == build_operation_id)
    rows = connection.execute(
        stmt.order_by(source_acceptances.c.created_at.desc(), source_acceptances.c.acceptance_id.desc())
        .limit(min(max(1, limit), 128))
    ).mappings().all()
    return SourceAcceptanceListView(items=tuple(_row_to_record(row) for row in rows))


def require_source_acceptance_valid(
    connection,
    project_id: str,
    build_record: BuildRunRecord,
    *,
    acceptance_id: str | None = None,
) -> tuple[SourceAcceptanceRecord | None, EngineeringRef | None]:
    """核对直接提交构建的验收依据。仅验收策略为 none 且项目未强制要求验收时可跳过。"""
    require_transaction(connection)
    policy_raw = connection.scalar(select(projects.c.delivery_policy).where(
        projects.c.project_id == project_id,
    ))
    if policy_raw is None:
        raise TaskBoundaryError("project_not_found", status_code=404)
    policy = DeliveryPolicy.model_validate(policy_raw)
    acceptance_cfg = build_record.fixed_inputs.definition.acceptance

    if acceptance_id is not None:
        record = read_source_acceptance(connection, project_id, acceptance_id)
        if record is None:
            raise TaskBoundaryError("source_acceptance_not_found", status_code=404)
        if (
            record.source_revision_id != build_record.source_revision_id
            or record.build_operation_id != build_record.operation_id
        ):
            raise TaskBoundaryError("source_acceptance_binding_mismatch")
        if record.revoked_at is not None or record.status == "revoked":
            raise TaskBoundaryError("source_acceptance_revoked")
        if record.status != "passed":
            raise TaskBoundaryError("source_acceptance_not_passed")
        required = set(record.required_checks)
        passed = set(record.passed_checks)
        failed = set(record.failed_checks)
        if failed or not required <= passed:
            raise TaskBoundaryError("source_acceptance_required_checks_missing")
        declared = set(acceptance_cfg.check_ids())
        if declared and not declared <= passed:
            raise TaskBoundaryError("source_acceptance_required_checks_missing")
        return record, source_acceptance_ref(record)

    if acceptance_cfg.mode == "none" and policy.acceptance != "required":
        return None, None
    raise TaskBoundaryError("source_acceptance_required")


def revoke_source_acceptance(
    uow,
    actor,
    project_id: str,
    acceptance_id: str,
    *,
    reason: str,
    idempotency_key: str,
) -> SourceAcceptanceRecord:
    """撤销直接提交验收记录，已关联的发布验证与 Release 会在核对时自动失效。"""
    db = uow.connection
    require_transaction(db)
    validate_actor(actor)
    assert_schema_ready(db)

    resource = AuthoritativeResource(project_id, "project", project_id)
    manage = authorize_current(uow, actor, resource, "project.manage")
    authorize_current(uow, actor, resource, "resource.read")

    intent = CommandIntent(
        request_schema_revision=SOURCE_ACCEPTANCE_REVOKE_SCHEMA,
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
        request_digest=request_digest(intent, _RevokeAcceptanceBody(acceptance_id=acceptance_id, reason=reason)),
    )
    try:
        existing = lock_and_get(db, envelope)
    except CommandConflict as error:
        raise TaskBoundaryError(str(error)) from None
    if existing is not None:
        return SourceAcceptanceRecord.model_validate(existing.result)

    record = read_source_acceptance(db, project_id, acceptance_id, for_update=True)
    if record is None:
        raise TaskBoundaryError("source_acceptance_not_found", status_code=404)
    if record.revoked_at is None:
        now = db.scalar(select(func.clock_timestamp())).astimezone(UTC)
        record = record.model_copy(update={
            "status": "revoked",
            "revoked_at": now,
            "revoked_reason": reason,
        })
        db.execute(update(source_acceptances).where(
            source_acceptances.c.project_id == project_id,
            source_acceptances.c.acceptance_id == acceptance_id,
        ).values(
            status="revoked",
            revoked_at=now,
            revoked_reason=reason,
            result_json=record.model_dump(mode="json"),
        ))
        append_event(
            db,
            command_id=envelope.command_id,
            project_id=project_id,
            aggregate_kind="source_acceptance",
            aggregate_id=acceptance_id,
            aggregate_version=2,
            event_type="release.source_acceptance_revoked",
            schema_version=SOURCE_ACCEPTANCE_REVOKE_SCHEMA,
            payload=record,
        )
    save_result(db, envelope, record, status_code=200, authorization=manage.envelope)
    return record
