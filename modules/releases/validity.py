"""Release 有效性实时回查与撤销命令。"""

from __future__ import annotations

from datetime import UTC
from uuid import uuid4

from pydantic import ValidationError
from sqlalchemy import func, select, update

from database.commands import CommandConflict, lock_and_get, save_result
from database.readiness import assert_schema_ready
from database.uow import require_transaction
from modules.builds.errors import BuildBoundaryError
from modules.builds.queries import build_view, read_build_intent
from modules.collaboration.errors import TaskBoundaryError
from modules.collaboration.records import read_fact_source, read_registered_reference
from modules.identity.actors import AuthoritativeResource, validate_actor
from modules.identity.authorization import authorize_current
from modules.releases.tables import releases
from modules.releases.validation import (
    RELEASE_VALIDATION_SCHEMA,
    read_release_validation,
    verify_validation_basis,
)
from modules.releases.validation_recipe import (
    artifacts_digest,
    delivery_digest,
    runtime_verification_digest,
    variant_digest,
)
from modules.sync.events import append_event
from packages.contracts.deployments.records import ReleaseManifest
from packages.contracts.deployments.requests import (
    DeliveryCommandBody,
    DeliveryCommandResult,
    DeliveryHttpResult,
)
from packages.contracts.identity.auth import CommandEnvelope, CommandIntent, request_digest
from packages.contracts.releases.validations import ReleaseValidityView
from packages.contracts.tasks.facts import EvidenceMetadata

RELEASE_REVOKE_SCHEMA = "release-revoke-r1"


def _add_reason(reasons: list[str], code: str) -> None:
    if code and code not in reasons and len(reasons) < 32:
        reasons.append(code)


def _check_runtime_evidence(
    connection,
    project_id: str,
    manifest: ReleaseManifest,
    build_record,
    reasons: list[str],
) -> None:
    expected_digest = runtime_verification_digest(
        build_record,
        manifest.artifacts,
        manifest.verification_configuration,
        runtime=manifest.runtime,
    )
    if manifest.source_kind == "source_revision":
        expected_id = "release-validation-" + manifest.validation_operation_id
        matched = any(
            ref.kind == "evidence"
            and ref.authority == "releases"
            and ref.object_id == expected_id
            and ref.revision == RELEASE_VALIDATION_SCHEMA
            and ref.digest == expected_digest
            for ref in manifest.verification_refs
        )
        if not matched:
            _add_reason(reasons, "release_runtime_verification_mismatch")
        return

    runtime_matched = False
    for ref in manifest.verification_refs:
        if ref.kind != "evidence":
            continue
        try:
            registered = read_registered_reference(connection, project_id, ref)
            if read_fact_source(connection, project_id, registered.source_id).purpose != "product":
                continue
        except TaskBoundaryError:
            continue
        data = registered.metadata
        if (
            isinstance(data, EvidenceMetadata)
            and data.role == "verification"
            and data.evidence.result == "passed"
            and "artifact_runtime" in data.check_ids
            and data.fact_digest == expected_digest
        ):
            runtime_matched = True
            break
    if not runtime_matched:
        _add_reason(reasons, "release_runtime_verification_mismatch")


def check_release_validity(connection, project_id: str, release_id: str) -> ReleaseValidityView:
    """全面回查 Release 撤销状态、发布验证、构建证据、来源验收与人工测试结论。"""
    require_transaction(connection)
    row = connection.execute(select(releases).where(
        releases.c.project_id == project_id,
        releases.c.release_id == release_id,
    )).mappings().one_or_none()
    if row is None:
        raise TaskBoundaryError("delivery_object_not_found", status_code=404)
    try:
        manifest = ReleaseManifest.model_validate(row["value_json"])
    except ValidationError:
        raise TaskBoundaryError("delivery_object_invalid") from None

    reasons: list[str] = []
    if (
        manifest.release_id != row["release_id"]
        or manifest.project_id != row["project_id"]
        or manifest.source_kind != row["source_kind"]
        or manifest.source_revision_id != row["source_revision_id"]
        or manifest.build_operation_id != row["build_operation_id"]
        or manifest.validation_operation_id != row["validation_operation_id"]
        or manifest.variant_digest != row["variant_digest"]
        or manifest.task_id != row["task_id"]
        or delivery_digest(manifest) != row["digest"]
    ):
        _add_reason(reasons, "release_manifest_invalid")

    if row["revoked_at"] is not None:
        _add_reason(reasons, "release_revoked")

    validation = None
    try:
        validation = read_release_validation(connection, project_id, manifest.validation_operation_id)
    except TaskBoundaryError as error:
        _add_reason(reasons, error.code)
    if validation is None:
        _add_reason(reasons, "release_validation_missing")
    else:
        if validation.revoked_at is not None or validation.state == "revoked":
            _add_reason(reasons, "release_validation_revoked")
        elif validation.state != "succeeded":
            _add_reason(reasons, "release_validation_not_succeeded")
        if (
            validation.source_kind != manifest.source_kind
            or validation.source_revision_id != manifest.source_revision_id
            or validation.build_operation_id != manifest.build_operation_id
            or validation.variant_digest != manifest.variant_digest
            or validation.task_id != manifest.task_id
            or validation.artifacts_digest != artifacts_digest(manifest.artifacts)
        ):
            _add_reason(reasons, "release_validation_binding_mismatch")

    build_record = None
    try:
        _, build_record = read_build_intent(connection, manifest.build_operation_id)
    except BuildBoundaryError as error:
        _add_reason(reasons, error.code)
    if build_record is not None:
        if build_record.project_id != project_id:
            _add_reason(reasons, "build_not_found")
        else:
            bview = build_view(connection, build_record)
            if (
                bview.state != "succeeded"
                or not bview.content_verified
                or bview.content is None
                or not bview.content.applicable
                or bview.execution is None
                or not bview.execution.applicable
            ):
                _add_reason(reasons, "release_build_not_verified")
            else:
                sorted_artifacts = tuple(sorted(bview.content.artifacts, key=lambda item: item.role))
                if (
                    build_record.build_input_digest != manifest.build_input_digest
                    or variant_digest(build_record) != manifest.variant_digest
                    or sorted_artifacts != manifest.artifacts
                ):
                    _add_reason(reasons, "release_build_binding_mismatch")
            try:
                verify_validation_basis(
                    connection,
                    project_id,
                    manifest.source_kind,
                    manifest.build_operation_id,
                    expected_acceptance_ref=validation.acceptance_ref if validation is not None else None,
                )
            except TaskBoundaryError as error:
                _add_reason(reasons, error.code)
            _check_runtime_evidence(connection, project_id, manifest, build_record, reasons)

    return ReleaseValidityView(
        release_id=release_id,
        project_id=project_id,
        valid=not reasons,
        reasons=tuple(reasons),
        source_kind=manifest.source_kind,
        source_revision_id=manifest.source_revision_id,
        build_operation_id=manifest.build_operation_id,
        validation_operation_id=manifest.validation_operation_id,
        manifest_digest=row["digest"],
        revoked_at=row["revoked_at"],
        revoked_reason=row["revoked_reason"],
    )


def require_release_valid(connection, project_id: str, release_id: str) -> ReleaseValidityView:
    """要求 Release 当前全部依据均有效，否则以 409 阻止后续规划、审批与许可签发。"""
    view = check_release_validity(connection, project_id, release_id)
    if not view.valid:
        raise TaskBoundaryError(view.reasons[0] if view.reasons else "release_invalid", status_code=409)
    return view


def revoke_release(
    uow,
    actor,
    project_id: str,
    release_id: str,
    *,
    reason: str,
    idempotency_key: str,
) -> DeliveryHttpResult:
    """撤销 Release，之后的新部署规划、审批与在线步骤许可都会立即被阻止。"""
    db = uow.connection
    require_transaction(db)
    validate_actor(actor)
    assert_schema_ready(db)

    resource = AuthoritativeResource(project_id, "project", project_id)
    manage = authorize_current(uow, actor, resource, "project.manage")
    authorize_current(uow, actor, resource, "resource.read")

    intent = CommandIntent(
        request_schema_revision=RELEASE_REVOKE_SCHEMA,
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
        request_digest=request_digest(
            intent,
            DeliveryCommandBody(target_id=release_id, request={"reason": reason}),
        ),
    )
    try:
        existing = lock_and_get(db, envelope)
    except CommandConflict as error:
        raise TaskBoundaryError(str(error)) from None
    if existing is not None:
        return DeliveryHttpResult(
            status_code=existing.status_code,
            body=DeliveryCommandResult.model_validate(existing.result),
        )

    row = db.execute(select(releases).where(
        releases.c.project_id == project_id,
        releases.c.release_id == release_id,
    ).with_for_update()).mappings().one_or_none()
    if row is None:
        raise TaskBoundaryError("delivery_object_not_found", status_code=404)

    result = DeliveryCommandResult(
        command_id=envelope.command_id,
        project_id=project_id,
        outcome="closed",
        code="release_revoked",
        object_id=release_id,
        digest=row["digest"],
    )
    if row["revoked_at"] is None:
        now = db.scalar(select(func.clock_timestamp())).astimezone(UTC)
        db.execute(update(releases).where(
            releases.c.project_id == project_id,
            releases.c.release_id == release_id,
        ).values(
            revoked_at=now,
            revoked_reason=reason,
            revoked_by_command_id=envelope.command_id,
        ))
        append_event(
            db,
            command_id=envelope.command_id,
            project_id=project_id,
            aggregate_kind="release",
            aggregate_id=release_id,
            aggregate_version=2,
            event_type="release.revoked",
            schema_version=RELEASE_REVOKE_SCHEMA,
            payload=result,
        )
    save_result(db, envelope, result, status_code=200, authorization=manage.envelope)
    return DeliveryHttpResult(status_code=200, body=result)
