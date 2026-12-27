"""发布验证受理、隔离执行、中断清理、查询与撤销。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
import hashlib
from importlib import import_module
import logging
import re
from typing import Any
from uuid import uuid4

logger = logging.getLogger(__name__)

from dbos import DBOS
from pydantic import ValidationError
from sqlalchemy import func, insert, select, update

from database.commands import CommandConflict, lock_and_get, save_result
from database.readiness import assert_schema_ready
from database.uow import DatabaseFailure, UnitOfWork, require_transaction
from modules.builds.errors import BuildBoundaryError
from modules.builds.queries import build_view, read_build_intent
from modules.collaboration.errors import TaskBoundaryError
from modules.collaboration.facts import read_declaration
from modules.collaboration.guards import read_task
from modules.collaboration.records import (
    ensure_build_evidence_registered,
    read_fact_source,
    read_registered_reference,
    register_fact_source,
)
from modules.collaboration.tables import task_inputs, tasks as tasks_table
from modules.delivery.compose import ComposeParseError
from modules.delivery.compose_fields import validate_parameter_value
from modules.execution.errors import ResourceError
from modules.execution.node_checks import NodeChecks, node_runner, recover_node_check
from modules.execution.operation_index import register_operation
from modules.identity.actors import AuthoritativeResource, RecordedCommandActor, actor_for_command, validate_actor
from modules.identity.authorization import authorize_current
from modules.identity.autopilot import source_permission_revision
from modules.integration.candidates import _ref, archive_reference
from modules.integration.merge_validity import (
    BuildEvidenceProjection,
    build_completion_projection,
    require_merged_build,
    require_merged_report,
    verified_final_build,
)
from modules.integration.validity import require_verified_report
from modules.projects.tables import project_deliveries
from modules.releases.acceptance import require_source_acceptance_valid
from modules.releases.human import check_release_human, check_source_revision_human
from modules.releases.tables import release_validations
from modules.releases.validation_recipe import (
    artifacts_digest,
    build_runtime,
    delivery_digest,
    runtime_verification_digest,
    validation_secret_digest,
    variant_digest,
)
from modules.repositories.revisions import find_source_revision_by_commit, read_source_revision
from modules.sync.events import append_event
from modules.sync.tables import event_log
from packages.contracts.common.primitives import Contract, Digest, Identifier, Revision
from packages.contracts.common.references import EngineeringRef, EvidenceRecord
from packages.contracts.identity.auth import CommandEnvelope, CommandIntent, request_digest
from packages.contracts.nodes.runner_checks import NodeRuntime
from packages.contracts.releases.build_records import BuildView, build_digest
from packages.contracts.releases.compose import (
    ComposeEnvironmentConfig,
    ComposeParameterSlot,
    ComposeReleaseSpec,
    EnvironmentConfigFileRef,
)
from packages.contracts.releases.validations import (
    ReleaseSourceKind,
    ReleaseValidationListView,
    ReleaseValidationRecord,
    StartReleaseValidationRequest,
)
from packages.contracts.tasks.facts import (
    AcceptanceMetadata,
    BUILD_VERIFIED_CHECK_ID,
    EvidenceMetadata,
    MethodMetadata,
    TaskFactSource,
)

RELEASE_VALIDATION_SCHEMA = "release-validation-r1"
RELEASE_VALIDATION_REVOKE_SCHEMA = "release-validation-revoke-r1"
ARTIFACT_RUNTIME_SCHEMA = "artifact-runtime-r1"
GENERIC_ACCEPTANCE_SCOPE = "generic_acceptance"

_CLEANUP_UNCERTAIN_CODES = frozenset({
    "release_validation_cleanup_unconfirmed",
    "release_validation_reconciliation_required",
    "runner_check_stop_unconfirmed",
    "runner_check_unconfirmed",
})


class _RevokeValidationBody(Contract):
    operation_id: Identifier
    reason: Identifier


class RuntimeValidationObservation(NodeRuntime):
    operation_id: Identifier
    source_kind: ReleaseSourceKind
    build_operation_id: Identifier
    reservation_id: Identifier
    reservation_digest: Digest
    stop_sequence: Revision
    runtime_verification_digest: Digest
    verification_refs: tuple[EngineeringRef, ...]
    verification_configuration: ComposeEnvironmentConfig


@dataclass(frozen=True, slots=True)
class ValidationBasis:
    build_row: Any
    build_view: BuildView
    source_kind: ReleaseSourceKind
    source_revision_id: str
    task_id: str | None
    task: Any | None
    declaration: Any | None
    acceptance_ref: EngineeringRef | None
    human_test_ref: EngineeringRef | None
    task_view: Any | None
    task_acceptance_record: Any | None


def validation_config_file_content(slot_name: str, target: str) -> str:
    """为发布前校验生成确定性的只读配置文件占位文本。"""
    if target.endswith(".json"):
        return "{}\n"
    return f"# validation config for {slot_name}\n"


def _fail_param(path: str, code: str) -> None:
    raise ComposeParseError(path, code)


def _validation_parameter_value(name: str, slot: ComposeParameterSlot) -> str:
    if slot.default is not None:
        validate_parameter_value(slot, slot.default, f"$.parameters.{name}", _fail_param)
        return slot.default
    if slot.kind == "enum" and slot.allowed_values:
        return slot.allowed_values[0]
    if slot.kind == "boolean":
        return "false"
    if slot.kind == "integer":
        low = slot.min_value if slot.min_value is not None else 1
        if slot.max_value is not None and low > slot.max_value:
            low = slot.max_value
        return str(low)
    if slot.kind == "url":
        scheme = slot.allowed_schemes[0] if slot.allowed_schemes else "http"
        return f"{scheme}://validation.internal"
    if slot.kind == "string":
        min_len = slot.min_length or 0
        max_len = slot.max_length
        candidates = ("validation", "default", "test", "a", "1", "true", "0", "")
        for base in candidates:
            candidate = base
            if len(candidate) < min_len:
                candidate = (candidate or "a").ljust(min_len, "a")
            if max_len is not None:
                candidate = candidate[:max_len]
            try:
                validate_parameter_value(slot, candidate, f"$.parameters.{name}", _fail_param)
                return candidate
            except ComposeParseError:
                continue
    raise TaskBoundaryError("release_validation_parameter_unresolvable", status_code=422)


def build_validation_configuration(
    operation_id: str,
    release_runtime: ComposeReleaseSpec,
) -> tuple[ComposeEnvironmentConfig, dict[str, str]]:
    """按编译后的 Release 规格动态生成隔离测试样本参数、密钥引用和配置文件引用。"""
    parameters: dict[str, str] = {}
    for name, slot in sorted(release_runtime.parameter_contract.items()):
        parameters[name] = _validation_parameter_value(name, slot)

    secret_refs: dict[str, str] = {}
    secret_digests: dict[str, str] = {}
    for name in sorted(release_runtime.secret_reference_contract):
        ref = f"secret://validation/{name}@v1"
        secret_refs[name] = ref
        secret_digests[name] = validation_secret_digest(ref)

    config_files: dict[str, EnvironmentConfigFileRef] = {}
    for name, slot in sorted(release_runtime.config_file_contract.items()):
        if not slot.required:
            continue
        content = validation_config_file_content(name, slot.target)
        digest = "sha256:" + hashlib.sha256(content.encode("utf-8")).hexdigest()
        config_files[name] = EnvironmentConfigFileRef(
            file_version_id=f"validation-{name}-v1",
            content_sha256=digest,
        )

    configuration = ComposeEnvironmentConfig(
        config_revision_id="validation-" + operation_id,
        parameters=parameters,
        secret_refs=secret_refs,
        config_files=config_files,
    )
    return configuration, secret_digests


def _runtime_scope(definition) -> str:
    if definition.has_migrations:
        return "reference_http"
    return "node_pair_http" if len(definition.output_roles) > 1 else "site_edge"


def _accepted_scopes(definition) -> set[str]:
    return {_runtime_scope(definition), GENERIC_ACCEPTANCE_SCOPE}


def _select_evidence_scope(definition, env_support_scope: tuple[str, ...]) -> str:
    preferred = _runtime_scope(definition)
    for candidate in (preferred, GENERIC_ACCEPTANCE_SCOPE, BUILD_VERIFIED_CHECK_ID):
        if candidate in env_support_scope:
            return candidate
    return preferred


def _row_to_validation(row) -> ReleaseValidationRecord:
    try:
        record = ReleaseValidationRecord.model_validate(row["value_json"])
    except ValidationError:
        raise TaskBoundaryError("release_validation_record_invalid") from None
    if (
        record.operation_id != row["operation_id"]
        or record.command_id != row["command_id"]
        or record.project_id != row["project_id"]
        or record.source_kind != row["source_kind"]
        or record.source_revision_id != row["source_revision_id"]
        or record.build_operation_id != row["build_operation_id"]
        or record.task_id != row["task_id"]
        or record.delivery_id != row["delivery_id"]
        or record.state != row["state"]
        or record.stage != row["stage"]
        or record.revoked_reason != row["revoked_reason"]
        or delivery_digest(record) != row["digest"]
    ):
        raise TaskBoundaryError("release_validation_record_invalid")
    return record


def _next_event_version(connection, operation_id: str) -> int:
    current = connection.scalar(select(func.coalesce(func.max(event_log.c.aggregate_version), 0)).where(
        event_log.c.aggregate_kind == "release_validation",
        event_log.c.aggregate_id == operation_id,
    ))
    return int(current or 0) + 1


def _persist_validation_update(
    connection,
    record: ReleaseValidationRecord,
    *,
    event_type: str | None = None,
    event_command_id: str | None = None,
) -> ReleaseValidationRecord:
    digest = delivery_digest(record)
    connection.execute(update(release_validations).where(
        release_validations.c.operation_id == record.operation_id,
    ).values(
        acceptance_ref_json=record.acceptance_ref.model_dump(mode="json") if record.acceptance_ref else None,
        human_test_ref_json=record.human_test_ref.model_dump(mode="json") if record.human_test_ref else None,
        state=record.state,
        stage=record.stage,
        reservation_id=record.reservation_id,
        artifacts_digest=record.artifacts_digest,
        verification_config_digest=record.verification_config_digest,
        value_json=record.model_dump(mode="json"),
        digest=digest,
        revoked_at=record.revoked_at,
        revoked_reason=record.revoked_reason,
        updated_at=record.updated_at,
        finished_at=record.finished_at,
    ))
    if event_type is not None:
        append_event(
            connection,
            command_id=event_command_id or record.command_id,
            project_id=record.project_id,
            aggregate_kind="release_validation",
            aggregate_id=record.operation_id,
            aggregate_version=_next_event_version(connection, record.operation_id),
            event_type=event_type,
            schema_version=RELEASE_VALIDATION_SCHEMA,
            payload=record,
        )
    return record


def verify_validation_basis(
    connection,
    project_id: str,
    source_kind: ReleaseSourceKind,
    build_operation_id: str,
    *,
    report_id: str | None = None,
    source_acceptance_id: str | None = None,
    expected_acceptance_ref: EngineeringRef | None = None,
    for_update_task: bool = False,
) -> ValidationBasis:
    """按来源类型核对构建证据、验收记录与人工测试结论是否仍然有效。"""
    require_transaction(connection)
    try:
        build_row, build_record = read_build_intent(connection, build_operation_id)
    except BuildBoundaryError as error:
        raise TaskBoundaryError(error.code, status_code=error.status_code) from None
    if build_record.project_id != project_id:
        raise TaskBoundaryError("build_not_found", status_code=404)
    bview = build_view(connection, build_record)
    if (
        bview.state != "succeeded"
        or not bview.content_verified
        or bview.content is None
        or not bview.content.applicable
        or bview.execution is None
        or not bview.execution.applicable
    ):
        raise TaskBoundaryError("release_build_not_verified")

    if source_kind == "source_revision":
        if build_record.source_kind != "source_revision" or build_record.task_id is not None:
            raise TaskBoundaryError("release_source_kind_mismatch")
        resolved = read_source_revision(connection, project_id, build_record.source_revision_id)
        rev = resolved.record
        if (
            rev.repository_id != build_record.source.repository_id
            or rev.commit_sha != build_record.source.commit_sha
            or rev.subdirectory != build_record.source.subdirectory
            or rev.tree_id != build_record.source.tree_id
            or rev.file_manifest_digest != build_record.source.file_manifest_digest
        ):
            raise TaskBoundaryError("release_source_revision_mismatch")
        effective_acceptance_id = (
            source_acceptance_id
            if source_acceptance_id is not None
            else (expected_acceptance_ref.object_id if expected_acceptance_ref is not None else None)
        )
        _, acceptance_ref = require_source_acceptance_valid(
            connection,
            project_id,
            build_record,
            acceptance_id=effective_acceptance_id,
        )
        if expected_acceptance_ref is not None and acceptance_ref != expected_acceptance_ref:
            raise TaskBoundaryError("source_acceptance_binding_mismatch")
        human_ref = check_source_revision_human(
            connection,
            project_id,
            source_revision_id=build_record.source_revision_id,
            build_operation_id=build_record.operation_id,
        )
        return ValidationBasis(
            build_row=build_row,
            build_view=bview,
            source_kind="source_revision",
            source_revision_id=build_record.source_revision_id,
            task_id=None,
            task=None,
            declaration=None,
            acceptance_ref=acceptance_ref,
            human_test_ref=human_ref,
            task_view=None,
            task_acceptance_record=None,
        )

    if build_record.source_kind != "candidate" or build_record.task_id is None:
        raise TaskBoundaryError("release_source_kind_mismatch")
    task = read_task(connection, build_record.task_id, for_update=for_update_task, include_deleted=True)
    if task["project_id"] != project_id:
        raise TaskBoundaryError("task_not_found", status_code=404)
    if task["deleted_at"] is not None:
        raise TaskBoundaryError("release_task_deleted")
    current_input = connection.execute(select(task_inputs).where(
        task_inputs.c.task_id == task["task_id"],
        task_inputs.c.input_validity_revision == task["input_validity_revision"],
    )).mappings().one_or_none()
    if (
        task["input_status"] != "valid"
        or task["cancel_requested_at"] is not None
        or current_input is None
        or current_input["input_set_key"] != build_row["input_set_key"]
        or task["input_validity_revision"] != build_record.input_validity_revision
    ):
        raise TaskBoundaryError("release_build_input_not_current")

    declaration = read_declaration(connection, task)
    acceptance = read_registered_reference(connection, project_id, declaration.acceptance_assets_ref)
    if (
        not isinstance(acceptance.metadata, AcceptanceMetadata)
        or read_fact_source(connection, project_id, acceptance.source_id).purpose != "product"
    ):
        raise TaskBoundaryError("release_acceptance_assets_invalid")

    build_evidence_id = "build-verified-" + build_record.operation_id
    effective_report_id = report_id
    if (
        effective_report_id is None
        and expected_acceptance_ref is not None
        and expected_acceptance_ref.object_id != build_evidence_id
    ):
        effective_report_id = expected_acceptance_ref.object_id

    if effective_report_id is not None:
        tview = require_verified_report(
            connection,
            task,
            effective_report_id,
            evidence_ref=expected_acceptance_ref,
            build_operation_id=build_record.operation_id,
        )
        require_merged_report(connection, task, tview)
        if (
            tview.report.acceptance_assets_ref != build_record.fixed_inputs.definition.acceptance_assets_ref
            or tview.report.source_input_set_ref != build_record.fixed_inputs.source_input_set_ref
            or not (set(tview.report.evidence.support_scope) & _accepted_scopes(build_record.fixed_inputs.definition))
        ):
            raise TaskBoundaryError("release_evidence_not_applicable")
        acceptance_ref = tview.evidence_ref
        subject_ref = tview.report.evidence.subject_ref
    else:
        if acceptance.metadata.acceptance_mode != "none":
            raise TaskBoundaryError("release_evidence_not_applicable")
        entry = require_merged_build(connection, task, build_record.operation_id)
        fbview = verified_final_build(connection, task, entry, build_record.operation_id)
        if acceptance.reference != build_record.fixed_inputs.definition.acceptance_assets_ref:
            raise TaskBoundaryError("release_evidence_not_applicable")
        tview = build_completion_projection(fbview, entry, acceptance)
        if expected_acceptance_ref is not None and tview.evidence_ref != expected_acceptance_ref:
            raise TaskBoundaryError("release_evidence_not_applicable")
        acceptance_ref = tview.evidence_ref
        subject_ref = tview.candidate_ref

    human_ref = check_release_human(
        connection,
        task,
        declaration,
        subject_ref,
        expected_evidence_ref=acceptance_ref,
        expected_build_operation_id=build_record.operation_id,
    )
    merged_rev = find_source_revision_by_commit(
        connection,
        project_id,
        build_record.repository_id,
        build_record.source_commit,
        build_record.source.subdirectory,
    )
    source_revision_id = merged_rev.source_revision_id if merged_rev is not None else build_record.source_revision_id
    return ValidationBasis(
        build_row=build_row,
        build_view=bview,
        source_kind="task_merge",
        source_revision_id=source_revision_id,
        task_id=task["task_id"],
        task=task,
        declaration=declaration,
        acceptance_ref=acceptance_ref,
        human_test_ref=human_ref,
        task_view=tview,
        task_acceptance_record=acceptance,
    )


def accept_release_validation(
    uow,
    actor,
    project_id: str,
    request: StartReleaseValidationRequest,
    *,
    idempotency_key: str,
    enqueue_operation=None,
) -> ReleaseValidationRecord:
    """受理项目级发布验证请求，在同一短事务内落库、登记工程操作并入队工作流。"""
    db = uow.connection
    require_transaction(db)
    validate_actor(actor)
    assert_schema_ready(db)
    if type(request) is not StartReleaseValidationRequest:
        raise TaskBoundaryError("release_validation_request_invalid", status_code=422)

    project = AuthoritativeResource(project_id, "project", project_id)
    manage = authorize_current(uow, actor, project, "project.manage")
    authorize_current(uow, actor, project, "resource.read")
    authorize_current(uow, actor, project, "fact.archive")

    intent = CommandIntent(
        request_schema_revision=RELEASE_VALIDATION_SCHEMA,
        caller=manage.envelope.caller,
        scope=manage.envelope.scope,
        target=manage.envelope.target,
        action=manage.envelope.action,
        expected_resource_revision=request.expected_project_revision,
    )
    command = CommandEnvelope(
        **intent.model_dump(),
        command_id=uuid4().hex,
        idempotency_key=idempotency_key,
        request_digest=request_digest(intent, request),
    )
    try:
        previous = lock_and_get(db, command)
    except CommandConflict as error:
        raise TaskBoundaryError(str(error)) from None
    if previous is not None:
        return ReleaseValidationRecord.model_validate(previous.result)
    if manage.envelope.resource_revision != request.expected_project_revision:
        raise TaskBoundaryError("resource_revision_conflict")

    if request.delivery_id is not None:
        delivery_exists = db.scalar(select(project_deliveries.c.delivery_id).where(
            project_deliveries.c.project_id == project_id,
            project_deliveries.c.delivery_id == request.delivery_id,
        ))
        if delivery_exists is None:
            raise TaskBoundaryError("delivery_not_found", status_code=404)

    basis = verify_validation_basis(
        db,
        project_id,
        request.source_kind,
        request.build_operation_id,
        report_id=request.report_id,
        source_acceptance_id=request.source_acceptance_id,
    )

    pending_id = db.scalar(select(release_validations.c.operation_id).where(
        release_validations.c.project_id == project_id,
        release_validations.c.build_operation_id == basis.build_view.record.operation_id,
        release_validations.c.state.in_(("queued", "running")),
    ).with_for_update().limit(1))
    if pending_id is not None:
        raise TaskBoundaryError("validation_operation_pending", object_ids=(pending_id,))

    now = db.scalar(select(func.clock_timestamp())).astimezone(UTC)
    operation_id = "release-validation-" + command.command_id
    artifacts = tuple(sorted(basis.build_view.content.artifacts, key=lambda item: item.role))
    art_digest = artifacts_digest(artifacts)
    v_digest = variant_digest(basis.build_view.record)
    record = ReleaseValidationRecord(
        operation_id=operation_id,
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
        variant_digest=v_digest,
        artifacts=artifacts,
        artifacts_digest=art_digest,
        created_at=now,
        updated_at=now,
    )
    record_digest = delivery_digest(record)

    save_result(db, command, record, status_code=202, authorization=manage.envelope)
    register_operation(
        db,
        operation_id=operation_id,
        project_id=project_id,
        kind="release_check",
        owner_kind="project",
        owner_id=project_id,
        command_id=command.command_id,
        request_digest=command.request_digest,
        record_id=operation_id,
        authorization_action=command.action,
        input_version=basis.build_view.record.operation_id,
        task_id=basis.task_id,
        control_revision=None,
    )
    db.execute(insert(release_validations).values(
        operation_id=operation_id,
        command_id=command.command_id,
        project_id=project_id,
        source_kind=record.source_kind,
        source_revision_id=record.source_revision_id,
        build_operation_id=record.build_operation_id,
        task_id=record.task_id,
        delivery_id=record.delivery_id,
        acceptance_ref_json=record.acceptance_ref.model_dump(mode="json") if record.acceptance_ref else None,
        human_test_ref_json=record.human_test_ref.model_dump(mode="json") if record.human_test_ref else None,
        state=record.state,
        stage=record.stage,
        reservation_id=None,
        artifacts_digest=art_digest,
        verification_config_digest=None,
        value_json=record.model_dump(mode="json"),
        digest=record_digest,
        authorization_decision_id=manage.envelope.decision_id,
        created_at=now,
        updated_at=now,
        finished_at=None,
    ))
    append_event(
        db,
        command_id=command.command_id,
        project_id=project_id,
        aggregate_kind="release_validation",
        aggregate_id=operation_id,
        aggregate_version=1,
        event_type="release.validation_queued",
        schema_version=RELEASE_VALIDATION_SCHEMA,
        payload=record,
    )
    if enqueue_operation is not None:
        enqueue_operation(
            uow,
            operation_id,
            command.command_id,
            operation_id,
            1,
            command.request_digest,
        )
    return record


def read_release_validation(
    connection,
    project_id: str,
    operation_id: str,
    *,
    for_update: bool = False,
) -> ReleaseValidationRecord | None:
    require_transaction(connection)
    stmt = select(release_validations).where(
        release_validations.c.project_id == project_id,
        release_validations.c.operation_id == operation_id,
    )
    if for_update:
        stmt = stmt.with_for_update()
    row = connection.execute(stmt).mappings().one_or_none()
    if row is None:
        return None
    return _row_to_validation(row)


def _read_validation_by_id(connection, operation_id: str, *, for_update: bool = False) -> ReleaseValidationRecord | None:
    require_transaction(connection)
    stmt = select(release_validations).where(release_validations.c.operation_id == operation_id)
    if for_update:
        stmt = stmt.with_for_update()
    row = connection.execute(stmt).mappings().one_or_none()
    if row is None:
        return None
    return _row_to_validation(row)


def list_release_validations(
    connection,
    project_id: str,
    *,
    build_operation_id: str | None = None,
    source_revision_id: str | None = None,
    limit: int = 50,
) -> ReleaseValidationListView:
    require_transaction(connection)
    stmt = select(release_validations).where(release_validations.c.project_id == project_id)
    if build_operation_id is not None:
        stmt = stmt.where(release_validations.c.build_operation_id == build_operation_id)
    if source_revision_id is not None:
        stmt = stmt.where(release_validations.c.source_revision_id == source_revision_id)
    rows = connection.execute(
        stmt.order_by(release_validations.c.created_at.desc(), release_validations.c.operation_id.desc())
        .limit(min(max(1, limit), 128))
    ).mappings().all()
    return ReleaseValidationListView(items=tuple(_row_to_validation(row) for row in rows))


def latest_release_validation_for_build(
    connection,
    project_id: str,
    build_operation_id: str,
) -> ReleaseValidationRecord | None:
    require_transaction(connection)
    row = connection.execute(
        select(release_validations)
        .where(
            release_validations.c.project_id == project_id,
            release_validations.c.build_operation_id == build_operation_id,
        )
        .order_by(release_validations.c.created_at.desc(), release_validations.c.operation_id.desc())
        .limit(1)
    ).mappings().one_or_none()
    return _row_to_validation(row) if row is not None else None


def latest_release_validation_for_delivery(
    connection,
    project_id: str,
    delivery_id: str,
) -> ReleaseValidationRecord | None:
    require_transaction(connection)
    row = connection.execute(
        select(release_validations)
        .where(
            release_validations.c.project_id == project_id,
            release_validations.c.delivery_id == delivery_id,
        )
        .order_by(release_validations.c.created_at.desc(), release_validations.c.operation_id.desc())
        .limit(1)
    ).mappings().one_or_none()
    return _row_to_validation(row) if row is not None else None


def require_release_validation_progress(
    connection,
    project_id: str,
    operation_id: str,
) -> ReleaseValidationRecord:
    """在隔离资源启动前核对发布验证仍处于运行期且底层证据仍然有效。"""
    record = read_release_validation(connection, project_id, operation_id)
    if (
        record is None
        or record.state != "running"
        or record.stage == "cleanup"
        or record.revoked_at is not None
    ):
        raise TaskBoundaryError("release_check_not_current")
    verify_validation_basis(
        connection,
        project_id,
        record.source_kind,
        record.build_operation_id,
        expected_acceptance_ref=record.acceptance_ref,
    )
    return record


def revoke_release_validation(
    uow,
    actor,
    project_id: str,
    operation_id: str,
    *,
    reason: str,
    idempotency_key: str,
) -> ReleaseValidationRecord:
    """撤销已结束的发布验证记录；运行中的验证需先完成或清理收口。"""
    db = uow.connection
    require_transaction(db)
    validate_actor(actor)
    assert_schema_ready(db)

    resource = AuthoritativeResource(project_id, "project", project_id)
    manage = authorize_current(uow, actor, resource, "project.manage")
    authorize_current(uow, actor, resource, "resource.read")

    intent = CommandIntent(
        request_schema_revision=RELEASE_VALIDATION_REVOKE_SCHEMA,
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
            "state": "revoked",
            "revoked_at": now,
            "revoked_reason": reason,
            "updated_at": now,
        })
        _persist_validation_update(
            db,
            record,
            event_type="release.validation_revoked",
            event_command_id=envelope.command_id,
        )
    save_result(db, envelope, record, status_code=200, authorization=manage.envelope)
    return record


def stop_validation_group(group):
    resource = group.request.resources
    try:
        group.stop()
        receipt = group.dispatcher.runner.query(resource.identity.reservation_id)
    except (OSError, ValueError, ResourceError, DatabaseFailure):
        raise TaskBoundaryError("release_validation_cleanup_unconfirmed") from None
    if receipt is None or receipt.identity != resource.identity or receipt.request_digest != resource.request_digest:
        raise TaskBoundaryError("release_validation_cleanup_unconfirmed")
    if receipt.state == "closed_unstarted":
        raise TaskBoundaryError("release_validation_start_rejected")
    if (
        receipt.state != "stopped"
        or receipt.process_binding != group.binding
        or not receipt.disk_reclaimed
        or receipt.disk_remaining_bytes != 0
        or not all(
            receipt.evidence.get(key) is True
            for key in ("process_group_removed", "runtime_tmpfs_reclaimed", "backing_owner_retained")
        )
    ):
        raise TaskBoundaryError("release_validation_cleanup_unconfirmed")
    return receipt


def _execute_local(runtime, run_id, operation_id, build, configuration, progress, *, on_reserved=None):
    executor = import_module("services.remote-agent.release_validation")
    resources = runtime.resources
    with runtime.registry.admit(0) as storage:
        binding = dict(
            operation_id=operation_id,
            deadline=datetime.now(UTC) + timedelta(hours=1),
            storage=storage,
        )
        if resources.binding(**binding, start=False) is not None:
            raise TaskBoundaryError("release_validation_reconciliation_required")
        group = None
        try:
            group = resources.binding(**binding, start=True)
            if on_reserved is not None:
                on_reserved(group.request.resources.identity.reservation_id)
            result = executor.run(resources, storage, group, run_id, build, configuration, progress)
        finally:
            group = group or resources.binding(**binding, start=False)
            if group is not None:
                receipt = stop_validation_group(group)
    return result, receipt


def _authorize_project_actor(uow, actor: RecordedCommandActor, project_id: str):
    project = AuthoritativeResource(project_id, "project", project_id)
    manage = authorize_current(uow, actor, project, "project.manage")
    authorize_current(uow, actor, project, "resource.read")
    archive = authorize_current(uow, actor, project, "fact.archive")
    return manage, archive


def _archive_validation_evidence(
    uow,
    actor: RecordedCommandActor,
    record: ReleaseValidationRecord,
    basis: ValidationBasis,
    manage,
    archive,
    configuration: ComposeEnvironmentConfig,
    runtime_spec: ComposeReleaseSpec,
    facts: dict[str, Any],
) -> tuple[EngineeringRef, ...]:
    project_id = record.project_id
    build = basis.build_view
    artifacts = tuple(sorted(build.content.artifacts, key=lambda item: item.role))
    rt_digest = runtime_verification_digest(build.record, artifacts, configuration, runtime=runtime_spec)
    observed_at = datetime.now(UTC)

    if record.source_kind == "task_merge":
        event_id = "artifact-runtime-" + record.operation_id
        tview = basis.task_view
        if isinstance(tview, BuildEvidenceProjection):
            assert basis.task_acceptance_record is not None
            ensure_build_evidence_registered(
                uow.connection,
                project_id,
                tview,
                basis.task_acceptance_record,
                authorization=archive.envelope,
            )
            ev_basis = tview.evidence_metadata.evidence
            acceptance_assets_ref = basis.task_acceptance_record.reference
            primary_ref = tview.evidence_ref
        else:
            report = tview.report
            ev_basis = report.evidence
            acceptance_assets_ref = report.acceptance_assets_ref
            primary_ref = tview.evidence_ref

        env_record = read_registered_reference(uow.connection, project_id, ev_basis.environment_ref)
        scope = _select_evidence_scope(build.record.fixed_inputs.definition, env_record.metadata.support_scope)
        method = MethodMetadata(description=(
            "在开发 Runner 中加载无库项目的归档，按源 Compose 启动并逐服务检查。"
            if not build.record.fixed_inputs.definition.has_migrations else
            "在开发 Runner 中加载项目的 OCI 归档，执行迁移和后置检查并启动全部服务。"
        ) + f"连续检查健康状态并核对资源回收结果。运行记录为 {event_id}。")
        method_ref = _ref("method", "runtime-method-" + record.operation_id, ARTIFACT_RUNTIME_SCHEMA, "integration", method)
        source = TaskFactSource(
            project_id=project_id,
            source_id="runtime-source-" + record.operation_id,
            producer_domain="integration",
            authority="integration",
            principal=actor.principal,
            purpose="product",
            method_ref=method_ref,
        )
        register_fact_source(uow.connection, source, authorization=manage.envelope)
        proof = EvidenceMetadata(
            role="verification",
            check_ids=("artifact_runtime",),
            fact_digest=rt_digest,
            acceptance_assets_ref=acceptance_assets_ref,
            evidence=EvidenceRecord(
                evidence_id=event_id,
                subject_ref=ev_basis.subject_ref,
                input_set_ref=ev_basis.input_set_ref,
                environment_ref=ev_basis.environment_ref,
                method_ref=method_ref,
                observed_at=observed_at,
                support_scope=(scope,),
                result="passed",
            ),
        )
        runtime_ref = _ref("evidence", event_id, ARTIFACT_RUNTIME_SCHEMA, "integration", proof)
        for ref, metadata in ((method_ref, method), (runtime_ref, proof)):
            archive_reference(uow, project_id, source.source_id, ref, metadata, ref.digest, archive)
        raw_refs = [primary_ref, runtime_ref]
    else:
        event_id = "artifact-runtime-" + record.operation_id
        runtime_ref = EngineeringRef(
            kind="evidence",
            object_id="release-validation-" + record.operation_id,
            revision=RELEASE_VALIDATION_SCHEMA,
            authority="releases",
            digest=rt_digest,
            digest_algorithm="sha256",
        )
        build_ref = EngineeringRef(
            kind="build",
            object_id=build.record.build_run_id,
            revision="1",
            authority="builds",
            digest=build_digest(build.record),
            digest_algorithm="sha256",
        )
        raw_refs = [runtime_ref, build_ref]
        if basis.acceptance_ref is not None:
            raw_refs.append(basis.acceptance_ref)

    verification_refs = tuple(sorted(
        {ref.model_dump_json(): ref for ref in raw_refs}.values(),
        key=lambda item: item.model_dump_json(),
    ))
    observation = RuntimeValidationObservation(
        operation_id=record.operation_id,
        source_kind=record.source_kind,
        build_operation_id=record.build_operation_id,
        runtime_verification_digest=rt_digest,
        verification_refs=verification_refs,
        verification_configuration=configuration,
        **facts,
    )
    append_event(
        uow.connection,
        project_id=project_id,
        command_id=record.command_id,
        event_id=event_id,
        aggregate_kind="artifact_runtime",
        aggregate_id=record.operation_id,
        aggregate_version=1,
        event_type="release.runtime_verified",
        schema_version=ARTIFACT_RUNTIME_SCHEMA,
        payload=observation,
    )
    return verification_refs


def _enqueue_after_validation_in_uow(uow, client, record: ReleaseValidationRecord) -> None:
    if client is None or record.state != "succeeded":
        return
    delivery_id = record.delivery_id
    if delivery_id is None and record.task_id is not None:
        delivery_id = uow.connection.scalar(select(project_deliveries.c.delivery_id).where(
            project_deliveries.c.project_id == record.project_id,
            project_deliveries.c.task_id == record.task_id,
        ))
    if delivery_id is not None:
        from modules.releases.requests import enqueue_delivery_advance_in_uow

        permission = source_permission_revision(uow, record.project_id, record.command_id)
        enqueue_delivery_advance_in_uow(
            uow,
            client,
            project_id=record.project_id,
            delivery_id=delivery_id,
            source_command_id=record.command_id,
            permission_revision=permission,
            action="delivery.after_release_validation",
            dedupe_key=f"auto-after-release-validation-{record.operation_id}",
            subject_kind="delivery",
            subject_id=delivery_id,
            trigger_kind="release_validation_finished",
            related_object_kind="release_validation",
            related_object_id=record.operation_id,
        )
        return
    if record.task_id is not None:
        task_row = uow.connection.execute(select(tasks_table).where(
            tasks_table.c.task_id == record.task_id,
            tasks_table.c.deleted_at.is_(None),
        ).with_for_update()).mappings().one_or_none()
        if task_row is not None and task_row["state"] == "completed" and task_row["cancel_requested_at"] is None:
            from modules.collaboration.autopilot import enqueue_autopilot

            enqueue_autopilot(
                uow,
                client,
                "task.after_release_check",
                record.task_id,
                record.command_id,
                f"auto-after-release-check-{record.operation_id}",
                trigger_kind="release_validation_finished",
                related_object_kind="release_validation",
                related_object_id=record.operation_id,
            )


def _transition_validation(
    runtime,
    operation_id: str,
    *,
    event_type: str | None = None,
    **changes,
) -> ReleaseValidationRecord:
    with UnitOfWork(runtime.engine) as uow:
        current = _read_validation_by_id(uow.connection, operation_id, for_update=True)
        if current is None:
            raise TaskBoundaryError("release_validation_not_found", status_code=404)
        if current.state in {"succeeded", "failed", "revoked"}:
            return current
        now = uow.connection.scalar(select(func.clock_timestamp())).astimezone(UTC)
        updated = current.model_copy(update={**changes, "updated_at": now})
        _persist_validation_update(uow.connection, updated, event_type=event_type)
        return updated


def _recover_interrupted_validation(
    runtime,
    record: ReleaseValidationRecord,
    *,
    wait_node: bool = False,
) -> ReleaseValidationRecord:
    with UnitOfWork(runtime.control_engine) as uow:
        verified = uow.connection.scalar(select(event_log.c.payload).where(
            event_log.c.project_id == record.project_id,
            event_log.c.event_type == "release.runtime_verified",
            event_log.c.aggregate_id == record.operation_id,
        ))
    if verified is not None:
        obs = RuntimeValidationObservation.model_validate(verified)
        with UnitOfWork(runtime.engine) as uow:
            current = _read_validation_by_id(uow.connection, record.operation_id, for_update=True)
            if current is None or current.state in {"succeeded", "failed", "revoked"}:
                return current or record
            now = uow.connection.scalar(select(func.clock_timestamp())).astimezone(UTC)
            updated = current.model_copy(update={
                "state": "succeeded",
                "stage": "finished",
                "reservation_id": obs.reservation_id,
                "verification_configuration": obs.verification_configuration,
                "verification_config_digest": delivery_digest(obs.verification_configuration),
                "verification_refs": obs.verification_refs,
                "reason_code": None,
                "updated_at": now,
                "finished_at": now,
            })
            _persist_validation_update(uow.connection, updated, event_type="release.validation_succeeded")
            _enqueue_after_validation_in_uow(uow, runtime.client, updated)
            return updated

    if record.stage != "cleanup":
        record = _transition_validation(runtime, record.operation_id, stage="cleanup")

    def _mark_cleanup(_stage: str) -> None:
        nonlocal record
        if record.stage != "cleanup":
            record = _transition_validation(runtime, record.operation_id, stage="cleanup")

    if not recover_node_check(runtime.resources, record, _mark_cleanup, wait=wait_node):
        group = runtime.resources.binding(
            operation_id=record.operation_id,
            storage=None,
            deadline=None,
            start=False,
        )
        if group is not None:
            stop_validation_group(group)

    with UnitOfWork(runtime.engine) as uow:
        current = _read_validation_by_id(uow.connection, record.operation_id, for_update=True)
        if current is None or current.state in {"succeeded", "failed", "revoked"}:
            return current or record
        now = uow.connection.scalar(select(func.clock_timestamp())).astimezone(UTC)
        failed = current.model_copy(update={
            "state": "failed",
            "stage": "finished",
            "reason_code": current.reason_code or "validation_interrupted",
            "updated_at": now,
            "finished_at": now,
        })
        _persist_validation_update(uow.connection, failed, event_type="release.validation_failed")
        return failed


def _classify_error_code(error: Exception) -> str:
    code = getattr(error, "code", None) or getattr(error, "category", None)
    if type(error) is ValueError and str(error).startswith(("engineering_", "resource_")):
        code = str(error)
    if not isinstance(code, str) or not re.fullmatch("[a-z][a-z0-9_]{0,95}", code):
        return "validation_execution_error"
    return code


def execute_release_validation(runtime, operation_id: str) -> ReleaseValidationRecord:
    """在隔离资源组中实际加载制品并完成健康与回收验证，恢复时先确认原实例停止。"""
    with UnitOfWork(runtime.control_engine) as uow:
        record = _read_validation_by_id(uow.connection, operation_id)
        if record is None:
            raise TaskBoundaryError("release_validation_not_found", status_code=404)
        if record.state in {"succeeded", "failed", "revoked"}:
            return record
        actor = actor_for_command(uow, record.command_id)

    try:
        if record.state == "running":
            return _recover_interrupted_validation(runtime, record, wait_node=False)

        with UnitOfWork(runtime.control_engine) as uow:
            _authorize_project_actor(uow, actor, record.project_id)
            basis = verify_validation_basis(
                uow.connection,
                record.project_id,
                record.source_kind,
                record.build_operation_id,
                expected_acceptance_ref=record.acceptance_ref,
            )
            process = node_runner(uow.connection, basis.build_view)

        build = basis.build_view
        artifacts = tuple(sorted(build.content.artifacts, key=lambda item: item.role))
        release_runtime = build_runtime(build.record.fixed_inputs.definition, artifacts)
        configuration, _ = build_validation_configuration(operation_id, release_runtime)
        config_digest = delivery_digest(configuration)

        record = _transition_validation(
            runtime,
            operation_id,
            state="running",
            stage="running",
            verification_configuration=configuration,
            verification_config_digest=config_digest,
            event_type="release.validation_running",
        )

        def on_stage(stage_name: str) -> None:
            nonlocal record
            if stage_name == "cleanup":
                if record.stage != "cleanup":
                    record = _transition_validation(runtime, operation_id, stage="cleanup")
                return
            if stage_name in {"database_migrate", "service_update"}:
                with UnitOfWork(runtime.control_engine) as uow:
                    _authorize_project_actor(uow, actor, record.project_id)
                    require_release_validation_progress(uow.connection, record.project_id, operation_id)

        def on_reserved(reservation_id: str) -> None:
            nonlocal record
            record = _transition_validation(runtime, operation_id, reservation_id=reservation_id)

        run_id = record.command_id
        if process is None:
            result, receipt = _execute_local(
                runtime, run_id, operation_id, build, configuration, on_stage, on_reserved=on_reserved,
            )
        else:
            from modules.delivery.node_runtime import runtime_recipe, verify_node_runtime

            checks = NodeChecks(
                runtime.resources,
                process,
                build,
                run_id,
                operation_id=operation_id,
                configuration=configuration,
            )
            on_reserved(checks.first.step.reservation_id)
            result = checks.send("runtime")
            verify_node_runtime(runtime_recipe(run_id, build, configuration, checks.request.resources), result)
            receipt = checks.receipt

        facts = dict(
            result,
            reservation_id=receipt.identity.reservation_id,
            reservation_digest=receipt.request_digest,
            stop_sequence=receipt.sequence,
        )
        with UnitOfWork(runtime.engine) as uow:
            current = _read_validation_by_id(uow.connection, operation_id, for_update=True)
            if current is None or current.state in {"succeeded", "failed", "revoked"}:
                return current or record
            manage, archive = _authorize_project_actor(uow, actor, current.project_id)
            latest_basis = verify_validation_basis(
                uow.connection,
                current.project_id,
                current.source_kind,
                current.build_operation_id,
                expected_acceptance_ref=current.acceptance_ref,
            )
            if latest_basis.build_view != build:
                raise TaskBoundaryError("release_evidence_not_applicable")
            verification_refs = _archive_validation_evidence(
                uow, actor, current, latest_basis, manage, archive, configuration, release_runtime, facts,
            )
            now = uow.connection.scalar(select(func.clock_timestamp())).astimezone(UTC)
            settled = current.model_copy(update={
                "state": "succeeded",
                "stage": "finished",
                "reservation_id": receipt.identity.reservation_id,
                "artifacts": artifacts,
                "artifacts_digest": artifacts_digest(artifacts),
                "verification_configuration": configuration,
                "verification_config_digest": config_digest,
                "verification_refs": verification_refs,
                "reason_code": None,
                "updated_at": now,
                "finished_at": now,
            })
            _persist_validation_update(uow.connection, settled, event_type="release.validation_succeeded")
            _enqueue_after_validation_in_uow(uow, runtime.client, settled)
            return settled
    except Exception as error:
        code = _classify_error_code(error)
        if code == "validation_execution_error":
            logger.warning(
                "release_validation_unexpected_error operation_id=%s stage=%s error_type=%s",
                operation_id,
                record.stage,
                type(error).__name__,
            )
        if code in _CLEANUP_UNCERTAIN_CODES or record.stage == "cleanup":
            return _transition_validation(
                runtime,
                operation_id,
                state="running",
                stage="cleanup",
                reason_code=code,
            )
        with UnitOfWork(runtime.engine) as uow:
            current = _read_validation_by_id(uow.connection, operation_id, for_update=True)
            if current is None or current.state in {"succeeded", "failed", "revoked"}:
                return current or record
            now = uow.connection.scalar(select(func.clock_timestamp())).astimezone(UTC)
            failed = current.model_copy(update={
                "state": "failed",
                "stage": "finished",
                "reason_code": code,
                "updated_at": now,
                "finished_at": now,
            })
            _persist_validation_update(uow.connection, failed, event_type="release.validation_failed")
            return failed


def maintain_release_validation_cleanup(runtime) -> int:
    """扫描中断在 running/cleanup 的发布验证，确认停止并回收资源后收口为 failed。"""
    with UnitOfWork(runtime.control_engine) as uow:
        rows = uow.connection.execute(
            select(release_validations.c.operation_id, release_validations.c.stage)
            .where(release_validations.c.state == "running")
            .order_by(release_validations.c.updated_at.asc(), release_validations.c.operation_id.asc())
            .limit(16)
        ).all()

    recovered = 0
    for operation_id, stage in rows:
        if stage != "cleanup":
            workflow = DBOS.get_workflow_status("engineering-" + operation_id)
            if workflow is not None and workflow.status in {"ENQUEUED", "PENDING", "DELAYED"}:
                continue
        result = execute_release_validation(runtime, operation_id)
        if result.state in {"failed", "succeeded"}:
            recovered += 1
    return recovered
