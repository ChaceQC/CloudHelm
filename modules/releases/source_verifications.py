"""项目级独立源码验证（只测试）的受理、持久化更新、列表与详情查询。"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
import json
from typing import Any
from uuid import uuid4

from pydantic import ValidationError
from sqlalchemy import func, insert, select, update

from database.commands import CommandConflict, lock_and_get, save_result
from database.readiness import assert_schema_ready
from database.uow import require_transaction
from modules.builds.queries import read_build_intent
from modules.common.errors import BuildBoundaryError, TaskBoundaryError
from modules.common.text_safety import safe_context_text, safe_context_value
from modules.compose.compose import is_secret_env_name
from modules.execution.operation_index import register_operation
from modules.identity.actors import AuthoritativeResource, validate_actor
from modules.identity.authorization import authorize_current
from modules.projects.tables import project_deliveries
from modules.releases.tables import source_verifications
from modules.repositories.revisions import read_source_revision
from modules.sync.events import append_event
from packages.contracts.common.primitives import Contract, Identifier
from packages.contracts.common.references import UtcTimestamp
from packages.contracts.identity.auth import CommandEnvelope, CommandIntent, request_digest
from packages.contracts.releases.source_verifications import (
    SOURCE_VERIFICATION_SCHEMA,
    SourceVerificationListView,
    SourceVerificationMode,
    SourceVerificationStatus,
    SourceVerificationView,
    StartSourceVerificationRequest,
)

_UNSET = object()
_MAX_SUMMARY_JSON_BYTES = 120_000
_MAX_OUTPUT_MARKDOWN_BYTES = 240_000


class _InternalVerificationDigestBody(Contract):
    request: StartSourceVerificationRequest
    delivery_id: Identifier | None = None
    build_operation_id: Identifier | None = None


class _SourceVerificationEventPayload(Contract):
    verification_id: Identifier
    project_id: Identifier
    source_id: Identifier
    source_revision_id: Identifier
    mode: SourceVerificationMode
    status: SourceVerificationStatus
    build_operation_id: Identifier | None = None
    acceptance_id: Identifier | None = None
    delivery_id: Identifier | None = None
    error_code: Identifier | None = None
    updated_at: UtcTimestamp
    finished_at: UtcTimestamp | None = None


def _trim_utf8_prefix(text: str, max_bytes: int, *, suffix: str = "\n...(已截断)\n") -> str:
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text
    suffix_bytes = suffix.encode("utf-8")
    budget = max(0, max_bytes - len(suffix_bytes))
    head = encoded[:budget]
    while head and (head[-1] & 0xC0) == 0x80:
        head = head[:-1]
    if head and (head[-1] & 0x80) != 0:
        # 若末尾落入多字节 UTF-8 起始字节，解码时忽略不完整字符。
        return head.decode("utf-8", errors="ignore") + suffix
    return head.decode("utf-8", errors="ignore") + suffix


def sanitize_verification_markdown(text: str | None) -> str | None:
    if text is None:
        return None
    cleaned = safe_context_text(text.replace("\x00", ""))
    return _trim_utf8_prefix(cleaned, _MAX_OUTPUT_MARKDOWN_BYTES, suffix="\n\n...(报告已截断)\n")


def _json_byte_size(payload: Mapping[str, Any]) -> int:
    return len(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def sanitize_verification_summary(summary: Mapping[str, Any] | None) -> dict[str, Any]:
    if not isinstance(summary, Mapping):
        return {}
    sanitized = safe_context_value(dict(summary))
    if not isinstance(sanitized, dict):
        return {}
    if _json_byte_size(sanitized) <= _MAX_SUMMARY_JSON_BYTES:
        return sanitized

    compact = dict(sanitized)
    if isinstance(compact.get("commands"), list):
        for budget in (2048, 512, 128, 0):
            trimmed_cmds = []
            for item in compact["commands"]:
                if not isinstance(item, Mapping):
                    continue
                entry = dict(item)
                for field in ("stdout", "stderr"):
                    raw = entry.get(field)
                    if isinstance(raw, str):
                        entry[field] = "" if budget == 0 else _trim_utf8_prefix(raw, budget, suffix="...(已截断)")
                trimmed_cmds.append(entry)
            compact["commands"] = trimmed_cmds
            if _json_byte_size(compact) <= _MAX_SUMMARY_JSON_BYTES:
                return compact

    fallback: dict[str, Any] = {
        "mode": compact.get("mode"),
        "truncated": True,
    }
    for key in ("total_commands", "passed_commands", "failed_commands", "duration_ms",
                "model_config_id", "model_name", "api_protocol", "acceptance_mode",
                "required_checks", "passed_checks", "failed_checks"):
        if key in compact:
            fallback[key] = compact[key]
    return fallback


def _row_to_view(row: Mapping[str, Any]) -> SourceVerificationView:
    try:
        return SourceVerificationView(
            verification_id=row["verification_id"],
            project_id=row["project_id"],
            source_id=row["source_id"],
            source_revision_id=row["source_revision_id"],
            mode=row["mode"],
            status=row["status"],
            commands=tuple(row["commands_json"] or ()),
            prompt=row["prompt"],
            build_operation_id=row["build_operation_id"],
            acceptance_id=row["acceptance_id"],
            delivery_id=row["delivery_id"],
            summary=dict(row["summary_json"] or {}),
            output_markdown=row["output_markdown"],
            error_code=row["error_code"],
            command_id=row["command_id"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            finished_at=row["finished_at"],
        )
    except ValidationError:
        raise TaskBoundaryError("source_verification_record_invalid") from None


def _check_safe_verification_request(request: StartSourceVerificationRequest) -> None:
    for cmd in request.commands:
        if safe_context_text(cmd) != cmd:
            raise TaskBoundaryError("source_verification_sensitive_value", status_code=422)
    if request.prompt and safe_context_text(request.prompt) != request.prompt:
        raise TaskBoundaryError("source_verification_sensitive_value", status_code=422)
    for key, value in request.build_args.items():
        if (
            is_secret_env_name(key)
            or "secret://" in value
            or safe_context_text(f"{key}={value}") != f"{key}={value}"
        ):
            raise TaskBoundaryError("build_arg_sensitive_value", status_code=422)


def _next_event_version(connection, verification_id: str) -> int:
    from modules.sync.tables import event_log

    current = connection.scalar(
        select(func.coalesce(func.max(event_log.c.aggregate_version), 0)).where(
            event_log.c.aggregate_kind == "source_verification",
            event_log.c.aggregate_id == verification_id,
        )
    )
    return int(current or 0) + 1


def _event_payload(view: SourceVerificationView) -> _SourceVerificationEventPayload:
    return _SourceVerificationEventPayload(
        verification_id=view.verification_id,
        project_id=view.project_id,
        source_id=view.source_id,
        source_revision_id=view.source_revision_id,
        mode=view.mode,
        status=view.status,
        build_operation_id=view.build_operation_id,
        acceptance_id=view.acceptance_id,
        delivery_id=view.delivery_id,
        error_code=view.error_code,
        updated_at=view.updated_at,
        finished_at=view.finished_at,
    )


def accept_source_verification(
    uow,
    actor,
    project_id: str,
    request: StartSourceVerificationRequest,
    *,
    idempotency_key: str,
    enqueue_operation=None,
    delivery_id: str | None = None,
    build_operation_id: str | None = None,
) -> SourceVerificationView:
    """受理独立源码验证请求，在同一短事务内落库、登记工程操作并入队 validation 队列。"""
    db = uow.connection
    require_transaction(db)
    validate_actor(actor)
    assert_schema_ready(db)
    if type(request) is not StartSourceVerificationRequest:
        raise TaskBoundaryError("source_verification_request_invalid", status_code=422)
    _check_safe_verification_request(request)

    resource = AuthoritativeResource(project_id, "project", project_id)
    manage = authorize_current(uow, actor, resource, "project.manage")
    authorize_current(uow, actor, resource, "resource.read")
    authorize_current(uow, actor, resource, "fact.archive")

    intent = CommandIntent(
        request_schema_revision=SOURCE_VERIFICATION_SCHEMA,
        caller=actor.principal,
        scope=resource.scope,
        target=resource.target_scope,
        action="project.manage",
        expected_resource_revision=0,
    )
    digest_body: Contract = (
        request
        if delivery_id is None and build_operation_id is None
        else _InternalVerificationDigestBody(
            request=request,
            delivery_id=delivery_id,
            build_operation_id=build_operation_id,
        )
    )
    envelope = CommandEnvelope(
        **intent.model_dump(),
        command_id=uuid4().hex,
        idempotency_key=idempotency_key,
        request_digest=request_digest(intent, digest_body),
    )
    try:
        existing = lock_and_get(db, envelope)
    except CommandConflict as error:
        raise TaskBoundaryError(str(error)) from None
    if existing is not None:
        return SourceVerificationView.model_validate(existing.result)

    resolved = read_source_revision(db, project_id, request.source_revision_id)
    if delivery_id is not None:
        delivery_exists = db.scalar(select(project_deliveries.c.delivery_id).where(
            project_deliveries.c.project_id == project_id,
            project_deliveries.c.delivery_id == delivery_id,
        ))
        if delivery_exists is None:
            raise TaskBoundaryError("delivery_not_found", status_code=404)
    if build_operation_id is not None:
        try:
            _, build_record = read_build_intent(db, build_operation_id)
        except BuildBoundaryError as error:
            raise TaskBoundaryError(error.code, status_code=error.status_code) from None
        if build_record.project_id != project_id:
            raise TaskBoundaryError("build_not_found", status_code=404)
        if build_record.source_revision_id != request.source_revision_id:
            raise TaskBoundaryError("source_verification_revision_mismatch", status_code=409)

    now = db.scalar(select(func.clock_timestamp())).astimezone(UTC)
    verification_id = "src-ver-" + envelope.command_id
    initial_summary: dict[str, Any] = {"mode": request.mode}
    if request.model_config_id is not None:
        initial_summary["model_config_id"] = request.model_config_id
    if request.build_args:
        initial_summary["build_args"] = dict(request.build_args)
    sanitized_summary = sanitize_verification_summary(initial_summary)

    view = SourceVerificationView(
        verification_id=verification_id,
        project_id=project_id,
        source_id=resolved.record.repository_id,
        source_revision_id=resolved.record.source_revision_id,
        mode=request.mode,
        status="queued",
        commands=request.commands,
        prompt=request.prompt,
        build_operation_id=build_operation_id,
        acceptance_id=None,
        delivery_id=delivery_id,
        summary=sanitized_summary,
        output_markdown=None,
        error_code=None,
        command_id=envelope.command_id,
        created_at=now,
        updated_at=now,
        finished_at=None,
    )
    save_result(db, envelope, view, status_code=202, authorization=manage.envelope)
    register_operation(
        db,
        operation_id=verification_id,
        project_id=project_id,
        kind="source_verification",
        owner_kind="project",
        owner_id=project_id,
        command_id=envelope.command_id,
        request_digest=envelope.request_digest,
        record_id=verification_id,
        authorization_action=envelope.action,
        input_version=resolved.record.source_revision_id,
        task_id=None,
        control_revision=None,
    )
    db.execute(insert(source_verifications).values(
        verification_id=verification_id,
        project_id=project_id,
        source_id=resolved.record.repository_id,
        source_revision_id=resolved.record.source_revision_id,
        mode=request.mode,
        status="queued",
        commands_json=list(request.commands),
        prompt=request.prompt,
        build_operation_id=build_operation_id,
        acceptance_id=None,
        delivery_id=delivery_id,
        summary_json=sanitized_summary,
        output_markdown=None,
        error_code=None,
        command_id=envelope.command_id,
        authorization_decision_id=manage.envelope.decision_id,
        created_at=now,
        updated_at=now,
        finished_at=None,
    ))
    append_event(
        db,
        command_id=envelope.command_id,
        project_id=project_id,
        aggregate_kind="source_verification",
        aggregate_id=verification_id,
        aggregate_version=1,
        event_type="release.source_verification_queued",
        schema_version=SOURCE_VERIFICATION_SCHEMA,
        payload=_event_payload(view),
    )
    if enqueue_operation is not None:
        enqueue_operation(
            uow,
            verification_id,
            envelope.command_id,
            verification_id,
            1,
            envelope.request_digest,
        )
    return view


def read_source_verification(
    connection,
    project_id: str,
    verification_id: str,
    *,
    for_update: bool = False,
) -> SourceVerificationView | None:
    require_transaction(connection)
    stmt = select(source_verifications).where(
        source_verifications.c.project_id == project_id,
        source_verifications.c.verification_id == verification_id,
    )
    if for_update:
        stmt = stmt.with_for_update()
    row = connection.execute(stmt).mappings().one_or_none()
    return _row_to_view(row) if row is not None else None


def read_source_verification_by_id(
    connection,
    verification_id: str,
    *,
    for_update: bool = False,
) -> SourceVerificationView | None:
    require_transaction(connection)
    stmt = select(source_verifications).where(
        source_verifications.c.verification_id == verification_id,
    )
    if for_update:
        stmt = stmt.with_for_update()
    row = connection.execute(stmt).mappings().one_or_none()
    return _row_to_view(row) if row is not None else None


def list_source_verifications(
    connection,
    project_id: str,
    *,
    source_revision_id: str | None = None,
    delivery_id: str | None = None,
    limit: int = 50,
) -> SourceVerificationListView:
    require_transaction(connection)
    stmt = select(source_verifications).where(source_verifications.c.project_id == project_id)
    if source_revision_id is not None:
        stmt = stmt.where(source_verifications.c.source_revision_id == source_revision_id)
    if delivery_id is not None:
        stmt = stmt.where(source_verifications.c.delivery_id == delivery_id)
    rows = connection.execute(
        stmt.order_by(
            source_verifications.c.created_at.desc(),
            source_verifications.c.verification_id.desc(),
        ).limit(min(max(1, limit), 128))
    ).mappings().all()
    return SourceVerificationListView(items=tuple(_row_to_view(row) for row in rows))


def latest_source_verification_for_delivery(
    connection,
    project_id: str,
    delivery_id: str,
    *,
    mode: SourceVerificationMode = "acceptance",
    build_operation_id: str | None = None,
) -> SourceVerificationView | None:
    """查询指定交付最近一条同模式（及可选构建）的源码验证记录。"""
    require_transaction(connection)
    stmt = select(source_verifications).where(
        source_verifications.c.project_id == project_id,
        source_verifications.c.delivery_id == delivery_id,
        source_verifications.c.mode == mode,
    )
    if build_operation_id is not None:
        stmt = stmt.where(source_verifications.c.build_operation_id == build_operation_id)
    row = connection.execute(
        stmt.order_by(
            source_verifications.c.created_at.desc(),
            source_verifications.c.verification_id.desc(),
        ).limit(1)
    ).mappings().one_or_none()
    return _row_to_view(row) if row is not None else None


def update_source_verification_in_uow(
    connection,
    verification_id: str,
    *,
    status: Any = _UNSET,
    build_operation_id: Any = _UNSET,
    acceptance_id: Any = _UNSET,
    summary: Any = _UNSET,
    output_markdown: Any = _UNSET,
    error_code: Any = _UNSET,
    finished_at: Any = _UNSET,
    event_type: str | None = None,
) -> SourceVerificationView:
    """在事务内原子更新源码验证状态、结果摘要与报告，并按需记录领域事件。"""
    require_transaction(connection)
    current = read_source_verification_by_id(connection, verification_id, for_update=True)
    if current is None:
        raise TaskBoundaryError("source_verification_not_found", status_code=404)

    now: datetime = connection.scalar(select(func.clock_timestamp())).astimezone(UTC)
    values: dict[str, Any] = {"updated_at": now}
    updates: dict[str, Any] = {"updated_at": now}

    if status is not _UNSET:
        values["status"] = status
        updates["status"] = status
    if build_operation_id is not _UNSET:
        values["build_operation_id"] = build_operation_id
        updates["build_operation_id"] = build_operation_id
    if acceptance_id is not _UNSET:
        values["acceptance_id"] = acceptance_id
        updates["acceptance_id"] = acceptance_id
    if summary is not _UNSET:
        clean_summary = sanitize_verification_summary(summary)
        values["summary_json"] = clean_summary
        updates["summary"] = clean_summary
    if output_markdown is not _UNSET:
        clean_md = sanitize_verification_markdown(output_markdown)
        values["output_markdown"] = clean_md
        updates["output_markdown"] = clean_md
    if error_code is not _UNSET:
        values["error_code"] = error_code
        updates["error_code"] = error_code
    if finished_at is not _UNSET:
        values["finished_at"] = finished_at
        updates["finished_at"] = finished_at

    connection.execute(
        update(source_verifications)
        .where(source_verifications.c.verification_id == verification_id)
        .values(**values)
    )
    updated = current.model_copy(update=updates)
    if event_type is not None:
        append_event(
            connection,
            command_id=updated.command_id,
            project_id=updated.project_id,
            aggregate_kind="source_verification",
            aggregate_id=updated.verification_id,
            aggregate_version=_next_event_version(connection, updated.verification_id),
            event_type=event_type,
            schema_version=SOURCE_VERIFICATION_SCHEMA,
            payload=_event_payload(updated),
        )
    return updated
