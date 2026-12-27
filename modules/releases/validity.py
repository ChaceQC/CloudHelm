"""Release 有效性实时回查（单条与批量统一规则）与撤销命令。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC
from typing import Any
from uuid import uuid4

from pydantic import ValidationError
from sqlalchemy import func, select, update

from database.commands import CommandConflict, lock_and_get, save_result
from database.readiness import assert_schema_ready
from database.uow import require_transaction
from modules.common.errors import TaskBoundaryError
from modules.tasks.records import reference_key
from modules.identity.actors import AuthoritativeResource, validate_actor
from modules.identity.authorization import authorize_current
from modules.integration.merge_validity import (
    build_completion_projection,
    require_merged_build,
    require_merged_report,
    verified_final_build,
)
from modules.integration.validity import require_verified_report
from modules.releases.acceptance import source_acceptance_ref
from modules.releases.human import check_release_human
from modules.releases.tables import releases
from modules.compose.validation_recipe import (
    artifacts_digest,
    delivery_digest,
    runtime_verification_digest,
    variant_digest,
)
from modules.releases.validation_results import RELEASE_VALIDATION_SCHEMA, _accepted_scopes
from modules.releases.validity_batch import (
    ReleaseValidityBatchData,
    SourceRevisionBatchContext,
    TaskMergeBatchContext,
    _load_builds_batch,
    _load_fact_sources_batch,
    _load_registered_references_batch,
    load_release_validity_batch_data,
)
from modules.sync.events import append_event
from packages.contracts.common.references import EngineeringRef
from packages.contracts.deployments.records import ReleaseManifest
from packages.contracts.deployments.requests import (
    DeliveryCommandBody,
    DeliveryCommandResult,
    DeliveryHttpResult,
)
from packages.contracts.identity.auth import CommandEnvelope, CommandIntent, request_digest
from packages.contracts.projects.settings import DeliveryPolicy
from packages.contracts.releases.build_records import BuildRunRecord, BuildView
from packages.contracts.releases.validations import ReleaseValidationRecord, ReleaseValidityView
from packages.contracts.tasks.facts import (
    AcceptanceMetadata,
    EvidenceMetadata,
    RegisteredReference,
    TaskFactSource,
)

RELEASE_REVOKE_SCHEMA = "release-revoke-r1"


def _add_reason(reasons: list[str], code: str) -> None:
    if code and code not in reasons and len(reasons) < 32:
        reasons.append(code)


def _check_runtime_evidence_in_memory(
    project_id: str, manifest: ReleaseManifest, build_record: BuildRunRecord,
    refs_by_key: Mapping[str, RegisteredReference], sources_by_id: Mapping[str, TaskFactSource],
    reasons: list[str],
) -> None:
    expected_digest = runtime_verification_digest(
        build_record, manifest.artifacts, manifest.verification_configuration, runtime=manifest.runtime,
    )
    if manifest.source_kind == "source_revision":
        expected_id = "release-validation-" + manifest.validation_operation_id
        matched = any(
            ref.kind == "evidence" and ref.authority == "releases"
            and ref.object_id == expected_id and ref.revision == RELEASE_VALIDATION_SCHEMA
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
        registered = refs_by_key.get(reference_key(project_id, ref))
        if registered is None or registered.reference != ref:
            continue
        source = sources_by_id.get(registered.source_id)
        if source is None or source.purpose != "product":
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


def check_runtime_evidence(
    connection, project_id: str, manifest: ReleaseManifest, build_record: BuildRunRecord, reasons: list[str],
) -> None:
    """核验 Release 关联的运行期验收证据摘要。"""
    refs_by_key: dict[str, RegisteredReference] = {}
    sources_by_id: dict[str, TaskFactSource] = {}
    if manifest.source_kind != "source_revision":
        ref_keys = [reference_key(project_id, ref) for ref in manifest.verification_refs if ref.kind == "evidence"]
        refs_by_key, sources_by_id = _load_registered_references_batch(connection, project_id, ref_keys)
    _check_runtime_evidence_in_memory(project_id, manifest, build_record, refs_by_key, sources_by_id, reasons)


def _verify_source_acceptance_record(
    build_record: BuildRunRecord, expected_acceptance_ref: EngineeringRef | None,
    policy: DeliveryPolicy, source_ctx: SourceRevisionBatchContext,
) -> None:
    acceptance_cfg = build_record.fixed_inputs.definition.acceptance
    effective_acc_id = expected_acceptance_ref.object_id if expected_acceptance_ref is not None else None
    if effective_acc_id is None:
        if not (acceptance_cfg.mode == "none" and policy.acceptance != "required"):
            raise TaskBoundaryError("source_acceptance_required")
        return
    if effective_acc_id in source_ctx.acceptance_errors:
        raise TaskBoundaryError(source_ctx.acceptance_errors[effective_acc_id])
    record = source_ctx.acceptances_by_id.get(effective_acc_id)
    if record is None:
        raise TaskBoundaryError("source_acceptance_not_found", status_code=404)
    if record.source_revision_id != build_record.source_revision_id or record.build_operation_id != build_record.operation_id:
        raise TaskBoundaryError("source_acceptance_binding_mismatch")
    if record.revoked_at is not None or record.status == "revoked":
        raise TaskBoundaryError("source_acceptance_revoked")
    if record.status != "passed":
        raise TaskBoundaryError("source_acceptance_not_passed")
    passed = set(record.passed_checks)
    if record.failed_checks or not set(record.required_checks) <= passed:
        raise TaskBoundaryError("source_acceptance_required_checks_missing")
    declared = set(acceptance_cfg.check_ids())
    if declared and not declared <= passed:
        raise TaskBoundaryError("source_acceptance_required_checks_missing")
    if expected_acceptance_ref is not None and source_acceptance_ref(record) != expected_acceptance_ref:
        raise TaskBoundaryError("source_acceptance_binding_mismatch")


def _verify_source_revision_basis(
    build_record: BuildRunRecord, bview: BuildView,
    expected_acceptance_ref: EngineeringRef | None, source_ctx: SourceRevisionBatchContext,
) -> None:
    if (
        bview.state != "succeeded" or not bview.content_verified or bview.content is None
        or not bview.content.applicable or bview.execution is None or not bview.execution.applicable
    ):
        raise TaskBoundaryError("release_build_not_verified")
    if build_record.source_kind != "source_revision" or build_record.task_id is not None:
        raise TaskBoundaryError("release_source_kind_mismatch")

    rev_id = build_record.source_revision_id
    if not isinstance(rev_id, str) or not rev_id.startswith("srev-"):
        raise TaskBoundaryError("source_revision_not_found", status_code=404)
    if rev_id in source_ctx.revision_errors:
        raise TaskBoundaryError(source_ctx.revision_errors[rev_id])
    rev = source_ctx.revisions_by_id.get(rev_id)
    if rev is None:
        raise TaskBoundaryError("source_revision_not_found", status_code=404)
    if rev.repository_id in source_ctx.repo_errors:
        raise TaskBoundaryError(source_ctx.repo_errors[rev.repository_id])
    if rev.repository_id not in source_ctx.valid_repos:
        raise TaskBoundaryError("repository_not_found", status_code=404)
    if (
        rev.repository_id != build_record.source.repository_id
        or rev.commit_sha != build_record.source.commit_sha
        or rev.subdirectory != build_record.source.subdirectory
        or rev.tree_id != build_record.source.tree_id
        or rev.file_manifest_digest != build_record.source.file_manifest_digest
    ):
        raise TaskBoundaryError("release_source_revision_mismatch")

    project_row = source_ctx.project_row
    if project_row is None or project_row["delivery_policy"] is None:
        raise TaskBoundaryError("project_not_found", status_code=404)
    _verify_source_acceptance_record(
        build_record, expected_acceptance_ref, DeliveryPolicy.model_validate(project_row["delivery_policy"]), source_ctx,
    )
    if project_row["default_human_test"] == "required":
        raise TaskBoundaryError("release_human_test_pending")


def _verify_task_merge_acceptance(
    connection, task: Mapping[str, Any], build_record: BuildRunRecord,
    acceptance: RegisteredReference, expected_acceptance_ref: EngineeringRef | None,
) -> tuple[EngineeringRef, EngineeringRef]:
    build_evidence_id = "build-verified-" + build_record.operation_id
    effective_report_id = (
        expected_acceptance_ref.object_id
        if expected_acceptance_ref is not None and expected_acceptance_ref.object_id != build_evidence_id
        else None
    )
    if effective_report_id is not None:
        tview = require_verified_report(
            connection, task, effective_report_id,
            evidence_ref=expected_acceptance_ref, build_operation_id=build_record.operation_id,
        )
        require_merged_report(connection, task, tview)
        if (
            tview.report.acceptance_assets_ref != build_record.fixed_inputs.definition.acceptance_assets_ref
            or tview.report.source_input_set_ref != build_record.fixed_inputs.source_input_set_ref
            or not (set(tview.report.evidence.support_scope) & _accepted_scopes(build_record.fixed_inputs.definition))
        ):
            raise TaskBoundaryError("release_evidence_not_applicable")
        return tview.evidence_ref, tview.report.evidence.subject_ref

    if acceptance.metadata.acceptance_mode != "none":
        raise TaskBoundaryError("release_evidence_not_applicable")
    entry = require_merged_build(connection, task, build_record.operation_id)
    fbview = verified_final_build(connection, task, entry, build_record.operation_id)
    if acceptance.reference != build_record.fixed_inputs.definition.acceptance_assets_ref:
        raise TaskBoundaryError("release_evidence_not_applicable")
    tview = build_completion_projection(fbview, entry, acceptance)
    if expected_acceptance_ref is not None and tview.evidence_ref != expected_acceptance_ref:
        raise TaskBoundaryError("release_evidence_not_applicable")
    return tview.evidence_ref, tview.candidate_ref


def _verify_task_merge_basis(
    connection, project_id: str, build_row: Mapping[str, Any], build_record: BuildRunRecord, bview: BuildView,
    expected_acceptance_ref: EngineeringRef | None, task_ctx: TaskMergeBatchContext,
) -> None:
    if (
        bview.state != "succeeded" or not bview.content_verified or bview.content is None
        or not bview.content.applicable or bview.execution is None or not bview.execution.applicable
    ):
        raise TaskBoundaryError("release_build_not_verified")
    if build_record.source_kind != "candidate" or build_record.task_id is None:
        raise TaskBoundaryError("release_source_kind_mismatch")

    task = task_ctx.tasks_by_id.get(build_record.task_id)
    if task is None or task["project_id"] != project_id:
        raise TaskBoundaryError("task_not_found", status_code=404)
    if task["deleted_at"] is not None:
        raise TaskBoundaryError("release_task_deleted")

    current_input = task_ctx.task_inputs_by_key.get((task["task_id"], int(task["input_validity_revision"])))
    if (
        task["input_status"] != "valid" or task["cancel_requested_at"] is not None
        or current_input is None or current_input["input_set_key"] != build_row["input_set_key"]
        or task["input_validity_revision"] != build_record.input_validity_revision
    ):
        raise TaskBoundaryError("release_build_input_not_current")

    decl_id = task["declaration_id"]
    if decl_id in task_ctx.declaration_errors:
        raise TaskBoundaryError(task_ctx.declaration_errors[decl_id])
    declaration = task_ctx.declarations_by_id.get(decl_id)
    if declaration is None:
        raise TaskBoundaryError("task_declaration_missing")

    acc_key = reference_key(project_id, declaration.acceptance_assets_ref)
    acceptance = task_ctx.refs_by_key.get(acc_key)
    if acceptance is None or acceptance.reference != declaration.acceptance_assets_ref:
        raise TaskBoundaryError("reference_not_registered", object_ids=(acc_key,))
    acc_source = task_ctx.sources_by_id.get(acceptance.source_id)
    if not isinstance(acceptance.metadata, AcceptanceMetadata) or acc_source is None or acc_source.purpose != "product":
        raise TaskBoundaryError("release_acceptance_assets_invalid")

    acceptance_ref, subject_ref = _verify_task_merge_acceptance(
        connection, task, build_record, acceptance, expected_acceptance_ref,
    )
    check_release_human(
        connection, task, declaration, subject_ref,
        expected_evidence_ref=acceptance_ref, expected_build_operation_id=build_record.operation_id,
    )


def _check_manifest_and_validation_binding(
    row: Mapping[str, Any], manifest: ReleaseManifest, batch_data: ReleaseValidityBatchData, reasons: list[str],
) -> ReleaseValidationRecord | None:
    if (
        manifest.release_id != row["release_id"] or manifest.project_id != row["project_id"]
        or manifest.source_kind != row["source_kind"] or manifest.source_revision_id != row["source_revision_id"]
        or manifest.build_operation_id != row["build_operation_id"]
        or manifest.validation_operation_id != row["validation_operation_id"]
        or manifest.variant_digest != row["variant_digest"] or manifest.task_id != row["task_id"]
        or delivery_digest(manifest) != row["digest"]
    ):
        _add_reason(reasons, "release_manifest_invalid")
    if row["revoked_at"] is not None:
        _add_reason(reasons, "release_revoked")

    val_op_id = manifest.validation_operation_id
    if val_op_id in batch_data.val_errors:
        _add_reason(reasons, batch_data.val_errors[val_op_id])
    validation = batch_data.validations_by_id.get(val_op_id)
    if validation is None:
        _add_reason(reasons, "release_validation_missing")
        return None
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
    return validation


def _check_build_and_basis(
    connection, project_id: str, manifest: ReleaseManifest, validation: ReleaseValidationRecord | None,
    batch_data: ReleaseValidityBatchData, basis_error_cache: dict[tuple[str, str, str | None], str | None],
    reasons: list[str],
) -> None:
    build_op_id = manifest.build_operation_id
    if build_op_id in batch_data.build_intent_errors:
        _add_reason(reasons, batch_data.build_intent_errors[build_op_id])
    intent = batch_data.build_intents.get(build_op_id)
    if intent is None:
        return
    build_row, build_record = intent
    if build_record.project_id != project_id:
        _add_reason(reasons, "build_not_found")
        return

    bview = batch_data.build_views[build_op_id]
    if (
        bview.state != "succeeded" or not bview.content_verified or bview.content is None
        or not bview.content.applicable or bview.execution is None or not bview.execution.applicable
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

    expected_acc = validation.acceptance_ref if validation is not None else None
    acc_cache_key = reference_key(project_id, expected_acc) if expected_acc is not None else None
    basis_key = (manifest.source_kind, build_op_id, acc_cache_key)
    if basis_key not in basis_error_cache:
        try:
            if manifest.source_kind == "source_revision":
                _verify_source_revision_basis(build_record, bview, expected_acc, batch_data.source_ctx)
            else:
                _verify_task_merge_basis(
                    connection, project_id, build_row, build_record, bview, expected_acc, batch_data.task_ctx,
                )
            basis_error_cache[basis_key] = None
        except TaskBoundaryError as error:
            basis_error_cache[basis_key] = error.code
    if (basis_err := basis_error_cache[basis_key]) is not None:
        _add_reason(reasons, basis_err)

    _check_runtime_evidence_in_memory(
        project_id, manifest, build_record, batch_data.task_ctx.refs_by_key, batch_data.task_ctx.sources_by_id, reasons,
    )


def check_releases_validity_batch(
    connection, project_id: str, release_rows: Sequence[Mapping[str, Any]],
) -> dict[str, ReleaseValidityView]:
    """批量无 N+1 回查多条 Release 的完整有效性，与单条校验共用同一套规则。"""
    require_transaction(connection)
    if not release_rows:
        return {}

    parsed: list[tuple[Mapping[str, Any], ReleaseManifest]] = []
    for row in release_rows:
        try:
            parsed.append((row, ReleaseManifest.model_validate(row["value_json"])))
        except ValidationError:
            raise TaskBoundaryError("delivery_object_invalid") from None

    batch_data = load_release_validity_batch_data(connection, project_id, parsed)
    basis_error_cache: dict[tuple[str, str, str | None], str | None] = {}
    views: dict[str, ReleaseValidityView] = {}
    for row, manifest in parsed:
        release_id = row["release_id"]
        reasons: list[str] = []
        validation = _check_manifest_and_validation_binding(row, manifest, batch_data, reasons)
        _check_build_and_basis(connection, project_id, manifest, validation, batch_data, basis_error_cache, reasons)
        views[release_id] = ReleaseValidityView(
            release_id=release_id, project_id=project_id, valid=not reasons, reasons=tuple(reasons),
            source_kind=manifest.source_kind, source_revision_id=manifest.source_revision_id,
            build_operation_id=manifest.build_operation_id,
            validation_operation_id=manifest.validation_operation_id,
            manifest_digest=row["digest"], revoked_at=row["revoked_at"], revoked_reason=row["revoked_reason"],
        )
    return views


def check_release_validity(connection, project_id: str, release_id: str) -> ReleaseValidityView:
    """全面回查单条 Release 的撤销状态、发布验证、构建证据、来源验收与人工测试结论。"""
    require_transaction(connection)
    row = connection.execute(select(releases).where(
        releases.c.project_id == project_id, releases.c.release_id == release_id,
    )).mappings().one_or_none()
    if row is None:
        raise TaskBoundaryError("delivery_object_not_found", status_code=404)
    return check_releases_validity_batch(connection, project_id, (row,))[release_id]


def require_release_valid(connection, project_id: str, release_id: str) -> ReleaseValidityView:
    """要求 Release 当前全部依据均有效，否则以 409 阻止后续规划、审批与许可签发。"""
    view = check_release_validity(connection, project_id, release_id)
    if not view.valid:
        raise TaskBoundaryError(view.reasons[0] if view.reasons else "release_invalid", status_code=409)
    return view


def _build_revoke_release_envelope(
    actor, resource: AuthoritativeResource, release_id: str, reason: str, idempotency_key: str,
) -> CommandEnvelope:
    intent = CommandIntent(
        request_schema_revision=RELEASE_REVOKE_SCHEMA, caller=actor.principal,
        scope=resource.scope, target=resource.target_scope, action="project.manage", expected_resource_revision=0,
    )
    return CommandEnvelope(
        **intent.model_dump(), command_id=uuid4().hex, idempotency_key=idempotency_key,
        request_digest=request_digest(intent, DeliveryCommandBody(target_id=release_id, request={"reason": reason})),
    )


def revoke_release(
    uow, actor, project_id: str, release_id: str, *, reason: str, idempotency_key: str,
) -> DeliveryHttpResult:
    """撤销 Release，之后的新部署规划、审批与在线步骤许可都会立即被阻止。"""
    db = uow.connection
    require_transaction(db)
    validate_actor(actor)
    assert_schema_ready(db)

    resource = AuthoritativeResource(project_id, "project", project_id)
    manage = authorize_current(uow, actor, resource, "project.manage")
    authorize_current(uow, actor, resource, "resource.read")

    envelope = _build_revoke_release_envelope(actor, resource, release_id, reason, idempotency_key)
    try:
        existing = lock_and_get(db, envelope)
    except CommandConflict as error:
        raise TaskBoundaryError(str(error)) from None
    if existing is not None:
        return DeliveryHttpResult(
            status_code=existing.status_code, body=DeliveryCommandResult.model_validate(existing.result),
        )

    row = db.execute(select(releases).where(
        releases.c.project_id == project_id, releases.c.release_id == release_id,
    ).with_for_update()).mappings().one_or_none()
    if row is None:
        raise TaskBoundaryError("delivery_object_not_found", status_code=404)

    result = DeliveryCommandResult(
        command_id=envelope.command_id, project_id=project_id,
        outcome="closed", code="release_revoked", object_id=release_id, digest=row["digest"],
    )
    if row["revoked_at"] is None:
        now = db.scalar(select(func.clock_timestamp())).astimezone(UTC)
        db.execute(update(releases).where(
            releases.c.project_id == project_id, releases.c.release_id == release_id,
        ).values(revoked_at=now, revoked_reason=reason, revoked_by_command_id=envelope.command_id))
        append_event(
            db, command_id=envelope.command_id, project_id=project_id,
            aggregate_kind="release", aggregate_id=release_id, aggregate_version=2,
            event_type="release.revoked", schema_version=RELEASE_REVOKE_SCHEMA, payload=result,
        )
    save_result(db, envelope, result, status_code=200, authorization=manage.envelope)
    return DeliveryHttpResult(status_code=200, body=result)


__all__ = [
    "RELEASE_REVOKE_SCHEMA", "_load_builds_batch", "_load_fact_sources_batch",
    "_load_registered_references_batch", "check_release_validity",
    "check_releases_validity_batch", "check_runtime_evidence",
    "require_release_valid", "revoke_release",
]
