"""Verify published Git facts outside a UoW, then atomically register their metadata."""

from dataclasses import dataclass, field
from datetime import UTC, datetime

import rfc8785
from pydantic import model_validator
from sqlalchemy import func, insert, select, update

from database.readiness import assert_schema_ready
from database.uow import UnitOfWork, require_transaction
from modules.collaboration.records import read_fact_source, read_registered_reference
from modules.identity.actors import AuthoritativeResource, actor_for_command
from modules.identity.authorization import authorize_current
from modules.projects.source_import_tables import project_source_imports
from modules.projects.source_operations import SourceImportError, read_import_intent
from modules.projects.source_producer import register_imported_source_reference, source_import_producer_id
from modules.projects.source_tables import project_git_sources
from modules.sync.events import append_event
from modules.sync.tables import event_log
from modules.workspaces.git_url_import import (
    ExternalGitImportFailure, ExternalGitImportReceipt, ExternalGitImportSpec, ExternalGitSourceImporter,
)
from packages.contracts.common.primitives import Contract
from packages.contracts.projects.sources import SourceImportRegistration
from packages.contracts.tasks.facts import SourceMetadata
from packages.contracts.workspaces.git import content_digest
from packages.contracts.workspaces.records import GitSourceRecord, workspace_metadata_digest

_PUBLISHED_PROOF = object()
_FAILURE_PROOF = object()
ImportReceipt = ExternalGitImportReceipt


def source_receipt_digest(receipt: ImportReceipt) -> str:
    return content_digest(rfc8785.dumps(receipt.model_dump(mode="json")))


@dataclass(frozen=True, slots=True)
class _VerifiedPublishedImport:
    receipt: ImportReceipt
    observed_at: datetime
    _proof: object = field(repr=False, compare=False)

    def __post_init__(self):
        if self._proof is not _PUBLISHED_PROOF:
            raise SourceImportError("verified_source_receipt_required")


@dataclass(frozen=True, slots=True)
class _VerifiedGitImportFailure:
    failure: ExternalGitImportFailure
    _proof: object = field(repr=False, compare=False)


class _SourceImportedEvent(Contract):
    registration: SourceImportRegistration
    receipt: ImportReceipt

    @model_validator(mode="after")
    def check_receipt(self):
        registration = self.registration
        if (registration.operation_id != self.receipt.operation_id
                or registration.source_record.source != self.receipt.source
                or registration.source_ref.revision != self.receipt.import_commit
                or registration.receipt_digest != source_receipt_digest(self.receipt)):
            raise ValueError("source_registration_receipt_mismatch")
        return self


def verify_published_import(
    operation_id: str, importer: ExternalGitSourceImporter
) -> _VerifiedPublishedImport:
    """Call only outside database transactions; a raw DTO/provider is not a proof."""
    if type(importer) is not ExternalGitSourceImporter:
        raise SourceImportError("trusted_source_importer_required")
    status = importer.query(operation_id)
    if status.state != "published" or status.receipt is None:
        raise SourceImportError("source_import_not_published")
    receipt = ExternalGitImportReceipt.model_validate(status.receipt.model_dump(mode="python"))
    if (receipt.operation_id != operation_id or status.operation_id != operation_id
            or receipt.request_digest != status.request_digest):
        raise SourceImportError("source_import_receipt_binding_mismatch")
    return _VerifiedPublishedImport(receipt, datetime.now(UTC), _PUBLISHED_PROOF)


def verify_failed_git_import(operation_id: str, importer: ExternalGitSourceImporter) -> _VerifiedGitImportFailure:
    if type(importer) is not ExternalGitSourceImporter:
        raise SourceImportError("trusted_source_importer_required")
    status = importer.query(operation_id)
    if status.state != "failed" or status.failure is None:
        raise SourceImportError("source_import_failure_unconfirmed")
    return _VerifiedGitImportFailure(status.failure, _FAILURE_PROOF)


def record_failed_git_import(uow: UnitOfWork, operation_id: str, verified: _VerifiedGitImportFailure) -> str:
    """Release admission only for a bound failure verified outside this transaction."""
    require_transaction(uow.connection)
    if type(verified) is not _VerifiedGitImportFailure or verified._proof is not _FAILURE_PROOF:
        raise SourceImportError("verified_source_failure_required")
    assert_schema_ready(uow.connection)
    row, spec = read_import_intent(uow.connection, operation_id, lock=True)
    failure = verified.failure
    if (not isinstance(spec, ExternalGitImportSpec) or spec.kind not in {"git_url", "git_fetch"}
            or failure.operation_id != operation_id or failure.request_digest != row["request_digest"]):
        raise SourceImportError("source_import_receipt_binding_mismatch")
    actor = actor_for_command(uow, row["command_id"])
    resource = AuthoritativeResource(row["project_id"], "project", row["project_id"])
    authorize_current(uow, actor, resource, "project.manage")
    authorize_current(uow, actor, resource, "resource.read")
    if row["registered_at"] is not None:
        raise SourceImportError("project_source_registration_conflict")
    if row["failure_code"] is not None:
        if (row["failure_code"], row["failed_at"]) != (failure.code, failure.recorded_at):
            raise SourceImportError("source_import_failure_conflict")
        return failure.code
    if spec.kind != "git_fetch" and uow.connection.scalar(select(project_git_sources.c.project_id).where(
        project_git_sources.c.project_id == row["project_id"],
    )) is not None:
        raise SourceImportError("project_source_registration_conflict")
    uow.connection.execute(update(project_source_imports).where(
        project_source_imports.c.operation_id == operation_id,
    ).values(failure_code=failure.code, failed_at=failure.recorded_at))
    return failure.code


def _event_id(command_id: str) -> str:
    return "source-import-registered-" + command_id


def latest_registered_import_row(connection, project_id: str, *, source_id: str | None = None):
    """查询项目最新一条已成功登记的源码导入或拉取记录，跳过在途与失败记录。"""
    filters = [
        project_source_imports.c.project_id == project_id,
        project_source_imports.c.failure_code.is_(None),
        project_source_imports.c.registered_at.is_not(None),
    ]
    if source_id is not None:
        filters.append(project_source_imports.c.source_id == source_id)
    return connection.execute(
        select(project_source_imports)
        .where(*filters)
        .order_by(
            project_source_imports.c.registered_at.desc(),
            project_source_imports.c.accepted_at.desc(),
            project_source_imports.c.command_id.desc(),
        )
        .limit(1)
    ).mappings().one_or_none()


def source_binding_in_use(
    connection,
    project_id: str,
    source_id: str,
    source_revision: int,
    *,
    target_branch: str | None = None,
) -> bool:
    """按 (project_id, source_id, target_branch) 检查源码修订是否被工作区或活跃合并队列占用。"""
    from modules.integration.merge_tables import merge_queue
    from modules.workspaces.tables import workspaces

    has_workspace = connection.scalar(select(workspaces.c.workspace_id).where(
        workspaces.c.project_id == project_id,
        workspaces.c.source_id == source_id,
        workspaces.c.source_revision == source_revision,
    ).limit(1)) is not None
    if has_workspace:
        return True
    resolved_branch = target_branch
    if resolved_branch is None:
        resolved_branch = connection.scalar(select(
            project_git_sources.c.source_json["target_branch"].astext,
        ).where(
            project_git_sources.c.project_id == project_id,
            project_git_sources.c.source_id == source_id,
            project_git_sources.c.source_revision == source_revision,
        ).limit(1))
    filters = [
        merge_queue.c.project_id == project_id,
        merge_queue.c.source_id == source_id,
        merge_queue.c.state.not_in(("merged", "withdrawn")),
    ]
    if resolved_branch is not None:
        filters.append(merge_queue.c.target_branch == resolved_branch)
    return connection.scalar(select(merge_queue.c.entry_id).where(*filters).limit(1)) is not None


SOURCE_REGISTRATION_EVENT_SCHEMA = "source-registration-event-r1"


def read_source_registration(connection, row) -> SourceImportRegistration | None:
    """Read an immutable registration fact; this is not a live storage health check."""
    payload = read_source_registration_event(connection, row)
    return payload.registration if payload else None


def read_source_registration_event(connection, row) -> _SourceImportedEvent | None:
    """同时核对登记引用和导入文件清单，供按提交读取源码时使用。"""
    event = connection.execute(select(event_log).where(
        event_log.c.event_id == _event_id(row["command_id"]),
    )).mappings().one_or_none()
    if event is None:
        return None
    try:
        payload = _SourceImportedEvent.model_validate(event["payload"])
        registration = payload.registration
        if not all((event["command_id"] == row["command_id"], event["project_id"] == row["project_id"],
                    event["aggregate_kind"] == "project_source", event["aggregate_id"] == row["source_id"],
                    event["aggregate_version"] >= 1, event["event_type"] == "project.source_registered",
                    event["schema_version"] == SOURCE_REGISTRATION_EVENT_SCHEMA,
                    registration.operation_id == row["operation_id"],
                    payload.receipt.request_digest == row["request_digest"])):
            raise ValueError
        stored = connection.execute(select(project_git_sources).where(
            project_git_sources.c.project_id == row["project_id"],
        )).mappings().one_or_none()
        if stored is None:
            raise ValueError
        source = registration.source_record
        if not all((stored["source_id"] == source.source.source_id,
                    1 <= source.source.source_revision <= stored["source_revision"],
                    stored["registered_by_command_id"] == source.registered_by_command_id,
                    stored["authorization_decision_id"] == source.authorization_decision_id,
                    stored["registered_at"] == source.registered_at)):
            raise ValueError
        record = read_registered_reference(connection, row["project_id"], registration.source_ref)
        producer = read_fact_source(connection, row["project_id"], record.source_id)
        allowed_producers = {
            source_import_producer_id(row["command_id"]),
            source_import_producer_id(stored["registered_by_command_id"]),
        }
        if (not isinstance(record.metadata, SourceMetadata) or record.metadata.commit != payload.receipt.import_commit
                or record.source_id not in allowed_producers
                or producer.producer_domain != "projects" or producer.purpose != "product"):
            raise ValueError
    except (ValueError, TypeError, KeyError):
        raise SourceImportError("source_registration_fact_invalid") from None
    return payload


def register_published_import(
    uow: UnitOfWork, operation_id: str, verified: _VerifiedPublishedImport,
) -> SourceImportRegistration:
    """Caller-owned short transaction; private proof can only come from a real query."""
    require_transaction(uow.connection)
    if type(verified) is not _VerifiedPublishedImport or verified._proof is not _PUBLISHED_PROOF:
        raise SourceImportError("verified_source_receipt_required")
    assert_schema_ready(uow.connection)
    row, spec = read_import_intent(uow.connection, operation_id, lock=True)
    if row["failure_code"] is not None:
        raise SourceImportError("source_import_failure_conflict")
    actor = actor_for_command(uow, row["command_id"])
    resource = AuthoritativeResource(row["project_id"], "project", row["project_id"])
    management = authorize_current(uow, actor, resource, "project.manage")
    authorize_current(uow, actor, resource, "resource.read")
    receipt = verified.receipt
    if (not isinstance(receipt, ExternalGitImportReceipt) or not isinstance(spec, ExternalGitImportSpec)
            or receipt.kind != spec.kind or receipt.operation_id != operation_id
            or receipt.source != spec.source or receipt.request_digest != row["request_digest"]):
        raise SourceImportError("source_import_receipt_binding_mismatch")
    existing = read_source_registration(uow.connection, row)
    digest = source_receipt_digest(receipt)
    if existing is not None:
        if existing.receipt_digest != digest:
            raise SourceImportError("source_import_physical_digest_conflict")
        return existing

    existing_source_row = uow.connection.execute(
        select(project_git_sources).where(project_git_sources.c.project_id == row["project_id"]).with_for_update()
    ).mappings().one_or_none()
    archive = authorize_current(uow, actor, resource, "fact.archive")

    if spec.kind == "git_fetch":
        if existing_source_row is None or existing_source_row["source_id"] != receipt.source.source_id:
            raise SourceImportError("project_source_registration_conflict")
        current_revision = existing_source_row["source_revision"]
        if receipt.source.source_revision != current_revision:
            raise SourceImportError("project_source_registration_conflict")
        if (
            existing_source_row["source_json"].get("target_branch") != receipt.source.target_branch
            and source_binding_in_use(
                uow.connection, row["project_id"], receipt.source.source_id, current_revision,
                target_branch=existing_source_row["source_json"].get("target_branch"),
            )
        ):
            raise SourceImportError("project_source_registration_conflict")
        source_ref = register_imported_source_reference(
            uow, row, receipt, actor, management, archive, verified.observed_at,
            existing_command_id=existing_source_row["registered_by_command_id"],
        )
        stored = uow.connection.execute(update(project_git_sources).where(
            project_git_sources.c.project_id == row["project_id"],
            project_git_sources.c.source_id == receipt.source.source_id,
        ).values(
            source_json=receipt.source.model_dump(mode="json"),
            source_digest=workspace_metadata_digest(receipt.source),
            repository_url=spec.repository_url,
            credential_id=spec.credential_id,
            latest_commit=receipt.import_commit,
            updated_at=func.now(),
        ).returning(*project_git_sources.c)).mappings().one()
        aggregate_version = row["accepted_project_revision"]
    else:
        if existing_source_row is not None:
            raise SourceImportError("project_source_registration_conflict")
        source_ref = register_imported_source_reference(
            uow, row, receipt, actor, management, archive, verified.observed_at,
        )
        stored = uow.connection.execute(insert(project_git_sources).values(
            project_id=row["project_id"],
            source_id=receipt.source.source_id,
            source_revision=receipt.source.source_revision,
            source_json=receipt.source.model_dump(mode="json"),
            source_digest=workspace_metadata_digest(receipt.source),
            repository_url=spec.repository_url,
            credential_id=spec.credential_id,
            latest_commit=receipt.import_commit,
            registered_by_command_id=row["command_id"],
            authorization_decision_id=management.envelope.decision_id,
        ).returning(*project_git_sources.c)).mappings().one()
        aggregate_version = 1

    uow.connection.execute(update(project_source_imports).where(
        project_source_imports.c.operation_id == operation_id,
    ).values(registered_at=func.now()))

    source_record = GitSourceRecord(
        source=receipt.source, source_digest=stored["source_digest"],
        registered_by_command_id=stored["registered_by_command_id"],
        authorization_decision_id=stored["authorization_decision_id"], registered_at=stored["registered_at"],
    )
    registration = SourceImportRegistration(
        operation_id=operation_id, receipt_digest=digest, source_record=source_record, source_ref=source_ref,
    )
    append_event(
        uow.connection, command_id=row["command_id"], project_id=row["project_id"],
        aggregate_kind="project_source", aggregate_id=row["source_id"], aggregate_version=aggregate_version,
        event_type="project.source_registered", schema_version=SOURCE_REGISTRATION_EVENT_SCHEMA,
        event_id=_event_id(row["command_id"]),
        payload=_SourceImportedEvent(registration=registration, receipt=receipt),
    )
    return registration
