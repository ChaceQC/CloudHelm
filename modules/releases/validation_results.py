"""发布验证的结果落库、底层依据核对、运行期证据归档与视图查询。"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
import re
from typing import Any, Literal

from pydantic import Field, ValidationError
import rfc8785
from sqlalchemy import func, select, update

from database.uow import require_transaction
from modules.common.errors import BuildBoundaryError, TaskBoundaryError
from modules.common.text_safety import safe_context_text
from modules.builds.queries import build_view, read_build_intent
from modules.tasks.guards import read_declaration
from modules.tasks.guards import read_task
from modules.tasks.records import (
    ensure_build_evidence_registered,
    read_fact_source,
    read_registered_reference,
    register_fact_source,
)
from modules.tasks.tables import task_inputs
from modules.identity.actors import RecordedCommandActor
from modules.integration.candidates import candidate_reference, archive_reference
from modules.integration.merge_validity import (
    BuildEvidenceProjection,
    build_completion_projection,
    require_merged_build,
    require_merged_report,
    verified_final_build,
)
from modules.integration.validity import require_verified_report
from modules.releases.acceptance import require_source_acceptance_valid
from modules.releases.human import check_release_human, check_source_revision_human
from modules.releases.tables import release_validations
from modules.compose.validation_recipe import delivery_digest, runtime_verification_digest
from modules.repositories.revisions import find_source_revision_by_commit, read_source_revision
from modules.sync.events import append_event
from modules.sync.tables import event_log
from packages.contracts.common.primitives import Contract, Digest, Identifier, Revision
from packages.contracts.common.references import EngineeringRef, EvidenceRecord
from packages.contracts.nodes.runner_checks import NodeRuntime
from packages.contracts.releases.build_records import BuildView, build_digest
from packages.contracts.releases.compose import ComposeEnvironmentConfig, ComposeReleaseSpec
from packages.contracts.releases.validations import (
    ReleaseSourceKind,
    ReleaseValidationListView,
    ReleaseValidationRecord,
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
RELEASE_VALIDATION_DIAGNOSTIC_SCHEMA = "release-validation-diagnostic-r1"
RELEASE_VALIDATION_DIAGNOSTIC_EVENT_TYPE = "release.validation_diagnostic"
ARTIFACT_RUNTIME_SCHEMA = "artifact-runtime-r1"
GENERIC_ACCEPTANCE_SCOPE = "generic_acceptance"

_MAX_DIAGNOSTIC_SERVICES = 8
_MAX_DIAGNOSTIC_LOG_BYTES = 3072
_MAX_DIAGNOSTIC_EVENT_BYTES = 48_000
_DIAGNOSTIC_CODE_RE = re.compile(r"^[a-z][a-z0-9_]{0,95}$")

_DIAGNOSTIC_STEP_LABELS: dict[str, str] = {
    "preflight": "准备验证环境",
    "validate": "校验验证配方",
    "artifact_prepare": "加载镜像制品",
    "runtime_input_check": "核对运行配置与镜像",
    "database_prepare": "准备数据库与凭据",
    "database_migrate": "执行数据库迁移",
    "service_update": "启动服务容器",
    "health_verify": "健康与运行验证",
    "runtime": "执行发布验证",
    "finalize": "归档验证证据",
    "cleanup": "清理验证资源",
}

_DIAGNOSTIC_FALLBACK_REASONS: dict[str, str] = {
    "release_validation_step_unconfirmed": "发布前验证步骤未通过",
    "release_validation_service_unconfirmed": "服务容器未进入预期运行状态",
    "release_validation_health_incomplete": "健康检查持续时长或采样次数未达要求",
    "release_validation_migration_unconfirmed": "数据库迁移结果未能确认通过",
    "release_validation_cleanup_unconfirmed": "验证容器或临时资源的清理结果尚未确认",
    "release_validation_state_changed": "验证过程中运行状态出现预期外变动",
    "release_validation_reconciliation_required": "上次验证残留资源尚未核清，暂不能重复启动",
    "release_validation_start_rejected": "本地资源宿主拒绝启动隔离验证资源组",
    "release_validation_resource_mismatch": "验证资源配额与宿主预留额度不一致",
    "release_validation_disk_exhausted": "验证临时磁盘剩余空间不足",
    "release_validation_parameter_unresolvable": "部分运行参数无法自动生成有效的验证样本值",
    "release_validation_input_mismatch": "节点验证结果与预期构建制品或配置不一致",
    "release_build_not_verified": "源构建尚未成功或缺少有效验证结果",
    "release_evidence_not_applicable": "构建或验收证据已变更，不再适用于本次验证",
    "release_build_input_not_current": "任务输入已变更，关联构建不再有效",
    "release_task_deleted": "关联任务已被删除",
    "shared_host_capacity_exceeded": "宿主机剩余资源不足，无法分配验证资源组",
    "resource_conflict": "宿主机资源冲突，未能分配验证资源组",
    "validation_interrupted": "验证中途中断，未能获得完整结果",
    "validation_execution_error": "验证执行过程发生意外错误",
    "remote_health_failed": "服务健康检查未通过",
    "remote_service_failed": "服务容器启动或运行失败",
    "remote_service_update_failed": "服务容器启动或更新失败",
    "remote_migration_command_failed": "数据库迁移命令执行失败",
}


class ReleaseValidationServiceDiagnostic(Contract):
    """发布验证失败时单个服务容器的脱敏状态与末尾日志。"""

    service: str = Field(min_length=1, max_length=128)
    state: str = Field(min_length=1, max_length=64)
    exit_code: int | None = None
    oom_killed: bool = False
    health_status: str | None = Field(default=None, max_length=64)
    error: str | None = Field(default=None, max_length=512)
    logs_tail: str = Field(default="", max_length=3200)


class ReleaseValidationDiagnostic(Contract):
    """发布前运行验证失败时的脱敏诊断事件载荷。"""

    schema_revision: Literal["release-validation-diagnostic-r1"] = RELEASE_VALIDATION_DIAGNOSTIC_SCHEMA
    failed_step: str = Field(min_length=1, max_length=64)
    step_label: str = Field(min_length=1, max_length=128)
    reason_code: Identifier
    underlying_reason_code: Identifier | None = None
    summary: str = Field(min_length=1, max_length=512)
    services: tuple[ReleaseValidationServiceDiagnostic, ...] = Field(default=(), max_length=_MAX_DIAGNOSTIC_SERVICES)


def _trim_utf8_tail(text: str, max_bytes: int) -> str:
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text
    prefix = "...(已截断前面日志)\n".encode("utf-8")
    budget = max(0, max_bytes - len(prefix))
    tail = encoded[-budget:] if budget else b""
    start = 0
    while start < len(tail) and (tail[start] & 0xC0) == 0x80:
        start += 1
    return (prefix + tail[start:]).decode("utf-8", errors="ignore")


def _clean_diag_code(raw: Any) -> str | None:
    if isinstance(raw, str):
        cleaned = raw.strip()
        if _DIAGNOSTIC_CODE_RE.fullmatch(cleaned):
            return cleaned
    return None


def _clean_diag_text(raw: Any, max_chars: int) -> str | None:
    if not isinstance(raw, str):
        return None
    sanitized = safe_context_text(raw.replace("\x00", "")).strip()
    if not sanitized:
        return None
    return sanitized[:max_chars]


def _sanitize_service_diagnostic(item: Any, *, max_log_bytes: int) -> ReleaseValidationServiceDiagnostic | None:
    if not isinstance(item, Mapping):
        return None
    service = _clean_diag_text(item.get("service"), 128)
    if not service:
        return None
    state = _clean_diag_text(item.get("state"), 64) or "unknown"
    raw_exit = item.get("exit_code")
    exit_code = int(raw_exit) if isinstance(raw_exit, int) and not isinstance(raw_exit, bool) else None
    oom_killed = bool(item.get("oom_killed", False))
    health_status = _clean_diag_text(item.get("health_status"), 64)
    error_text = _clean_diag_text(item.get("error"), 512)
    raw_logs = item.get("logs_tail")
    logs_tail = ""
    if isinstance(raw_logs, str) and raw_logs.strip():
        logs_tail = _trim_utf8_tail(safe_context_text(raw_logs.replace("\x00", "")), max_log_bytes)
    return ReleaseValidationServiceDiagnostic(
        service=service,
        state=state,
        exit_code=exit_code,
        oom_killed=oom_killed,
        health_status=health_status,
        error=error_text,
        logs_tail=logs_tail,
    )


def build_validation_diagnostic(
    raw_details: Any,
    *,
    reason_code: str,
    fallback_step: str = "preflight",
) -> ReleaseValidationDiagnostic:
    """将执行器诊断或前置失败原因规整为脱敏且体积受限的诊断事件载荷。"""
    resolved_code = _clean_diag_code(reason_code) or "validation_execution_error"
    source = raw_details if isinstance(raw_details, Mapping) else {}
    failed_step = _clean_diag_code(source.get("failed_step")) or _clean_diag_code(fallback_step) or "preflight"
    step_label = _clean_diag_text(source.get("step_label"), 128) or _DIAGNOSTIC_STEP_LABELS.get(failed_step, failed_step)
    underlying = _clean_diag_code(source.get("underlying_reason_code"))
    if underlying == resolved_code:
        underlying = None
    summary = _clean_diag_text(source.get("summary"), 512)
    if not summary:
        reason_hint = _DIAGNOSTIC_FALLBACK_REASONS.get(underlying or resolved_code) or _DIAGNOSTIC_FALLBACK_REASONS.get(resolved_code)
        if reason_hint:
            summary = f"在「{step_label}」步骤失败：{reason_hint}（{resolved_code}）。"
        else:
            summary = f"在「{step_label}」步骤失败（{resolved_code}）。"
        summary = summary[:512]

    raw_services = source.get("services")
    service_items = list(raw_services)[:_MAX_DIAGNOSTIC_SERVICES] if isinstance(raw_services, (list, tuple)) else []
    for log_budget in (_MAX_DIAGNOSTIC_LOG_BYTES, 1536, 768, 256, 0):
        sanitized_services = tuple(
            parsed
            for item in service_items
            if (parsed := _sanitize_service_diagnostic(item, max_log_bytes=log_budget)) is not None
        )
        candidate = ReleaseValidationDiagnostic(
            failed_step=failed_step,
            step_label=step_label,
            reason_code=resolved_code,
            underlying_reason_code=underlying,
            summary=summary,
            services=sanitized_services,
        )
        if len(rfc8785.dumps(candidate.model_dump(mode="json"))) <= _MAX_DIAGNOSTIC_EVENT_BYTES:
            return candidate
    return ReleaseValidationDiagnostic(
        failed_step=failed_step,
        step_label=step_label,
        reason_code=resolved_code,
        underlying_reason_code=underlying,
        summary=summary[:256],
        services=(),
    )


def append_validation_diagnostic(
    connection,
    record: ReleaseValidationRecord,
    diagnostic: ReleaseValidationDiagnostic,
    *,
    event_command_id: str | None = None,
) -> None:
    """在当前事务内追加脱敏后的发布验证失败诊断事件。"""
    require_transaction(connection)
    append_event(
        connection,
        command_id=event_command_id or record.command_id,
        project_id=record.project_id,
        aggregate_kind="release_validation",
        aggregate_id=record.operation_id,
        aggregate_version=_next_event_version(connection, record.operation_id),
        event_type=RELEASE_VALIDATION_DIAGNOSTIC_EVENT_TYPE,
        schema_version=RELEASE_VALIDATION_DIAGNOSTIC_SCHEMA,
        payload=diagnostic,
    )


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
    connection, record: ReleaseValidationRecord,
    *, event_type: str | None = None, event_command_id: str | None = None,
) -> ReleaseValidationRecord:
    digest = delivery_digest(record)
    connection.execute(update(release_validations).where(
        release_validations.c.operation_id == record.operation_id,
    ).values(
        acceptance_ref_json=record.acceptance_ref.model_dump(mode="json") if record.acceptance_ref else None,
        human_test_ref_json=record.human_test_ref.model_dump(mode="json") if record.human_test_ref else None,
        state=record.state, stage=record.stage, reservation_id=record.reservation_id,
        artifacts_digest=record.artifacts_digest, verification_config_digest=record.verification_config_digest,
        value_json=record.model_dump(mode="json"), digest=digest,
        revoked_at=record.revoked_at, revoked_reason=record.revoked_reason,
        updated_at=record.updated_at, finished_at=record.finished_at,
    ))
    if event_type is not None:
        append_event(
            connection, command_id=event_command_id or record.command_id, project_id=record.project_id,
            aggregate_kind="release_validation", aggregate_id=record.operation_id,
            aggregate_version=_next_event_version(connection, record.operation_id),
            event_type=event_type, schema_version=RELEASE_VALIDATION_SCHEMA, payload=record,
        )
    return record


def _load_verified_build_for_validation(connection, project_id: str, build_operation_id: str):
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
    return build_row, build_record, bview


def _verify_source_revision_validation_basis(
    connection, project_id: str, build_row, build_record, bview: BuildView,
    source_acceptance_id: str | None, expected_acceptance_ref: EngineeringRef | None,
) -> ValidationBasis:
    if build_record.source_kind != "source_revision" or build_record.task_id is not None:
        raise TaskBoundaryError("release_source_kind_mismatch")
    rev = read_source_revision(connection, project_id, build_record.source_revision_id).record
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
        connection, project_id, build_record, acceptance_id=effective_acceptance_id,
    )
    if expected_acceptance_ref is not None and acceptance_ref != expected_acceptance_ref:
        raise TaskBoundaryError("source_acceptance_binding_mismatch")
    human_ref = check_source_revision_human(
        connection, project_id,
        source_revision_id=build_record.source_revision_id, build_operation_id=build_record.operation_id,
    )
    return ValidationBasis(
        build_row=build_row, build_view=bview, source_kind="source_revision",
        source_revision_id=build_record.source_revision_id, task_id=None, task=None, declaration=None,
        acceptance_ref=acceptance_ref, human_test_ref=human_ref, task_view=None, task_acceptance_record=None,
    )


def _resolve_task_merge_evidence(
    connection, task, build_record, acceptance,
    report_id: str | None, expected_acceptance_ref: EngineeringRef | None,
):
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
        return tview, tview.evidence_ref, tview.report.evidence.subject_ref

    if acceptance.metadata.acceptance_mode != "none":
        raise TaskBoundaryError("release_evidence_not_applicable")
    entry = require_merged_build(connection, task, build_record.operation_id)
    fbview = verified_final_build(connection, task, entry, build_record.operation_id)
    if acceptance.reference != build_record.fixed_inputs.definition.acceptance_assets_ref:
        raise TaskBoundaryError("release_evidence_not_applicable")
    tview = build_completion_projection(fbview, entry, acceptance)
    if expected_acceptance_ref is not None and tview.evidence_ref != expected_acceptance_ref:
        raise TaskBoundaryError("release_evidence_not_applicable")
    return tview, tview.evidence_ref, tview.candidate_ref


def _verify_task_merge_validation_basis(
    connection, project_id: str, build_row, build_record, bview: BuildView,
    report_id: str | None, expected_acceptance_ref: EngineeringRef | None, for_update_task: bool,
) -> ValidationBasis:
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

    tview, acceptance_ref, subject_ref = _resolve_task_merge_evidence(
        connection, task, build_record, acceptance, report_id, expected_acceptance_ref,
    )
    human_ref = check_release_human(
        connection, task, declaration, subject_ref,
        expected_evidence_ref=acceptance_ref, expected_build_operation_id=build_record.operation_id,
    )
    merged_rev = find_source_revision_by_commit(
        connection, project_id, build_record.repository_id, build_record.source_commit, build_record.source.subdirectory,
    )
    source_revision_id = merged_rev.source_revision_id if merged_rev is not None else build_record.source_revision_id
    return ValidationBasis(
        build_row=build_row, build_view=bview, source_kind="task_merge", source_revision_id=source_revision_id,
        task_id=task["task_id"], task=task, declaration=declaration,
        acceptance_ref=acceptance_ref, human_test_ref=human_ref, task_view=tview, task_acceptance_record=acceptance,
    )


def verify_validation_basis(
    connection, project_id: str, source_kind: ReleaseSourceKind, build_operation_id: str,
    *, report_id: str | None = None, source_acceptance_id: str | None = None,
    expected_acceptance_ref: EngineeringRef | None = None, for_update_task: bool = False,
) -> ValidationBasis:
    """按来源类型核对构建证据、验收记录与人工测试结论是否仍然有效。"""
    require_transaction(connection)
    build_row, build_record, bview = _load_verified_build_for_validation(connection, project_id, build_operation_id)
    if source_kind == "source_revision":
        return _verify_source_revision_validation_basis(
            connection, project_id, build_row, build_record, bview, source_acceptance_id, expected_acceptance_ref,
        )
    return _verify_task_merge_validation_basis(
        connection, project_id, build_row, build_record, bview, report_id, expected_acceptance_ref, for_update_task,
    )


def read_release_validation(
    connection, project_id: str, operation_id: str, *, for_update: bool = False,
) -> ReleaseValidationRecord | None:
    """读取项目下指定操作 ID 的发布验证记录。"""
    require_transaction(connection)
    stmt = select(release_validations).where(
        release_validations.c.project_id == project_id, release_validations.c.operation_id == operation_id,
    )
    if for_update:
        stmt = stmt.with_for_update()
    row = connection.execute(stmt).mappings().one_or_none()
    return _row_to_validation(row) if row is not None else None


def _read_validation_by_id(connection, operation_id: str, *, for_update: bool = False) -> ReleaseValidationRecord | None:
    require_transaction(connection)
    stmt = select(release_validations).where(release_validations.c.operation_id == operation_id)
    if for_update:
        stmt = stmt.with_for_update()
    row = connection.execute(stmt).mappings().one_or_none()
    return _row_to_validation(row) if row is not None else None


def list_release_validations(
    connection, project_id: str,
    *, build_operation_id: str | None = None, source_revision_id: str | None = None, limit: int = 50,
) -> ReleaseValidationListView:
    """按项目、构建操作或源码版本列出发布验证记录。"""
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
    connection, project_id: str, build_operation_id: str,
) -> ReleaseValidationRecord | None:
    """查询指定构建操作最近一次发布验证记录。"""
    require_transaction(connection)
    row = connection.execute(
        select(release_validations)
        .where(release_validations.c.project_id == project_id, release_validations.c.build_operation_id == build_operation_id)
        .order_by(release_validations.c.created_at.desc(), release_validations.c.operation_id.desc()).limit(1)
    ).mappings().one_or_none()
    return _row_to_validation(row) if row is not None else None


def latest_release_validation_for_delivery(
    connection, project_id: str, delivery_id: str,
) -> ReleaseValidationRecord | None:
    """查询指定交付最近一次发布验证记录。"""
    require_transaction(connection)
    row = connection.execute(
        select(release_validations)
        .where(release_validations.c.project_id == project_id, release_validations.c.delivery_id == delivery_id)
        .order_by(release_validations.c.created_at.desc(), release_validations.c.operation_id.desc()).limit(1)
    ).mappings().one_or_none()
    return _row_to_validation(row) if row is not None else None


def require_release_validation_progress(connection, project_id: str, operation_id: str) -> ReleaseValidationRecord:
    """在隔离资源启动前核对发布验证仍处于运行期且底层证据仍然有效。"""
    record = read_release_validation(connection, project_id, operation_id)
    if record is None or record.state != "running" or record.stage == "cleanup" or record.revoked_at is not None:
        raise TaskBoundaryError("release_check_not_current")
    verify_validation_basis(
        connection, project_id, record.source_kind, record.build_operation_id,
        expected_acceptance_ref=record.acceptance_ref,
    )
    return record


def _archive_task_merge_evidence(
    uow, actor: RecordedCommandActor, record: ReleaseValidationRecord, basis: ValidationBasis,
    manage, archive, rt_digest: str, observed_at: datetime, event_id: str,
) -> list[EngineeringRef]:
    project_id, build, tview = record.project_id, basis.build_view, basis.task_view
    if isinstance(tview, BuildEvidenceProjection):
        assert basis.task_acceptance_record is not None
        ensure_build_evidence_registered(
            uow.connection, project_id, tview, basis.task_acceptance_record, authorization=archive.envelope,
        )
        ev_basis = tview.evidence_metadata.evidence
        acceptance_assets_ref = basis.task_acceptance_record.reference
        primary_ref = tview.evidence_ref
    else:
        ev_basis = tview.report.evidence
        acceptance_assets_ref = tview.report.acceptance_assets_ref
        primary_ref = tview.evidence_ref

    env_record = read_registered_reference(uow.connection, project_id, ev_basis.environment_ref)
    scope = _select_evidence_scope(build.record.fixed_inputs.definition, env_record.metadata.support_scope)
    method = MethodMetadata(description=(
        "在开发 Runner 中加载无库项目的归档，按源 Compose 启动并逐服务检查。"
        if not build.record.fixed_inputs.definition.has_migrations else
        "在开发 Runner 中加载项目的 OCI 归档，执行迁移和后置检查并启动全部服务。"
    ) + f"连续检查健康状态并核对资源回收结果。运行记录为 {event_id}。")
    method_ref = candidate_reference("method", "runtime-method-" + record.operation_id, ARTIFACT_RUNTIME_SCHEMA, "integration", method)
    source = TaskFactSource(
        project_id=project_id, source_id="runtime-source-" + record.operation_id,
        producer_domain="integration", authority="integration", principal=actor.principal,
        purpose="product", method_ref=method_ref,
    )
    register_fact_source(uow.connection, source, authorization=manage.envelope)
    proof = EvidenceMetadata(
        role="verification", check_ids=("artifact_runtime",), fact_digest=rt_digest,
        acceptance_assets_ref=acceptance_assets_ref,
        evidence=EvidenceRecord(
            evidence_id=event_id, subject_ref=ev_basis.subject_ref, input_set_ref=ev_basis.input_set_ref,
            environment_ref=ev_basis.environment_ref, method_ref=method_ref,
            observed_at=observed_at, support_scope=(scope,), result="passed",
        ),
    )
    runtime_ref = candidate_reference("evidence", event_id, ARTIFACT_RUNTIME_SCHEMA, "integration", proof)
    for ref, metadata in ((method_ref, method), (runtime_ref, proof)):
        archive_reference(uow, project_id, source.source_id, ref, metadata, ref.digest, archive)
    return [primary_ref, runtime_ref]


def _archive_validation_evidence(
    uow, actor: RecordedCommandActor, record: ReleaseValidationRecord, basis: ValidationBasis,
    manage, archive, configuration: ComposeEnvironmentConfig, runtime_spec: ComposeReleaseSpec,
    facts: dict[str, Any],
) -> tuple[EngineeringRef, ...]:
    """归档运行期验证证据并写入 release.runtime_verified 事件。"""
    project_id, build = record.project_id, basis.build_view
    artifacts = tuple(sorted(build.content.artifacts, key=lambda item: item.role))
    rt_digest = runtime_verification_digest(build.record, artifacts, configuration, runtime=runtime_spec)
    observed_at = datetime.now(UTC)
    event_id = "artifact-runtime-" + record.operation_id

    if record.source_kind == "task_merge":
        raw_refs = _archive_task_merge_evidence(
            uow, actor, record, basis, manage, archive, rt_digest, observed_at, event_id,
        )
    else:
        runtime_ref = EngineeringRef(
            kind="evidence", object_id="release-validation-" + record.operation_id,
            revision=RELEASE_VALIDATION_SCHEMA, authority="releases", digest=rt_digest, digest_algorithm="sha256",
        )
        build_ref = EngineeringRef(
            kind="build", object_id=build.record.build_run_id, revision="1",
            authority="builds", digest=build_digest(build.record), digest_algorithm="sha256",
        )
        raw_refs = [runtime_ref, build_ref]
        if basis.acceptance_ref is not None:
            raw_refs.append(basis.acceptance_ref)

    verification_refs = tuple(sorted(
        {ref.model_dump_json(): ref for ref in raw_refs}.values(),
        key=lambda item: item.model_dump_json(),
    ))
    observation = RuntimeValidationObservation(
        operation_id=record.operation_id, source_kind=record.source_kind, build_operation_id=record.build_operation_id,
        runtime_verification_digest=rt_digest, verification_refs=verification_refs,
        verification_configuration=configuration, **facts,
    )
    append_event(
        uow.connection, project_id=project_id, command_id=record.command_id, event_id=event_id,
        aggregate_kind="artifact_runtime", aggregate_id=record.operation_id, aggregate_version=1,
        event_type="release.runtime_verified", schema_version=ARTIFACT_RUNTIME_SCHEMA, payload=observation,
    )
    return verification_refs
