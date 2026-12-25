"""Read immutable source intents and reauthorize their accepted command identity."""

from pydantic import ValidationError
from sqlalchemy import select

from database.commands import get_by_id
from database.uow import UnitOfWork, require_transaction
from modules.collaboration.tables import task_reference_records
from modules.identity.actors import AuthoritativeResource, actor_for_command
from modules.identity.authorization import authorize_current
from modules.projects.source_import_tables import project_source_imports
from modules.projects.source_producer import source_import_producer_id
from modules.workspaces.git_url_import import ExternalGitImportSpec, external_git_import_digest
from packages.contracts.p0.engineering_contracts import EngineeringRef
from packages.contracts.p0.identity_contracts import CommandIntent, ResourceScope, request_digest
from packages.contracts.p1.source_records import SourceImportRegistration
from packages.contracts.p1.source_requests import (
    FetchGitSourceRequest, ImportGitSourceRequest, SourceCommitSummary,
    SourceImportCommandResult, SourceImportView,
)

GIT_SOURCE_IMPORT_SCHEMA = "p1-source-git-url-import-r1"
GIT_SOURCE_FETCH_SCHEMA = "p1-source-git-fetch-r1"


class SourceImportError(ValueError):
    """Fixed reason only; no database or filesystem diagnostics."""


class SourceImportAlreadyFailed(SourceImportError):
    """The operation has a terminal failure and cannot start another fetch."""


def read_import_intent(connection, operation_id: str, *, lock: bool = False):
    require_transaction(connection)
    statement = select(project_source_imports).where(
        project_source_imports.c.operation_id == operation_id,
    )
    row = connection.execute(statement.with_for_update() if lock else statement).mappings().one_or_none()
    if row is None:
        raise SourceImportError("source_import_not_found")
    try:
        spec = ExternalGitImportSpec.model_validate(row["spec_json"])
        if spec.kind == "git_fetch":
            request = FetchGitSourceRequest.model_validate(row["request_json"])
            expected_schema = GIT_SOURCE_FETCH_SCHEMA
            request_matches_spec = all((
                request.git_ref == spec.git_ref,
                request.target_branch is None or request.target_branch == spec.source.target_branch,
                request.repository_url is None or request.repository_url == spec.repository_url,
                request.credential_id is None or request.credential_id == spec.credential_id,
            ))
            source_id_ok = bool(row["source_id"]) and spec.source.source_id == row["source_id"]
        else:
            request = ImportGitSourceRequest.model_validate(row["request_json"])
            expected_schema = GIT_SOURCE_IMPORT_SCHEMA
            request_matches_spec = all((
                request.source_kind == spec.kind,
                request.repository_url == spec.repository_url,
                request.git_ref == spec.git_ref,
                request.target_branch == spec.source.target_branch,
                request.source_prefix == spec.source.source_prefix,
                request.credential_id == spec.credential_id,
            ))
            source_id_ok = spec.source.source_id == row["source_id"] == "source-" + row["command_id"]
        expected_spec_digest = external_git_import_digest(spec)
        command = get_by_id(connection, row["command_id"])
        if command is None:
            raise ValueError
        envelope = command.envelope
        intent = CommandIntent.model_validate(envelope.model_dump(include=set(CommandIntent.model_fields)))
        result = SourceImportCommandResult.model_validate(command.result)
        scope = ResourceScope(project_id=row["project_id"], resource_kind="project", resource_id=row["project_id"])
        if not all((
            command.status_code == 202, result.outcome == "accepted",
            envelope.request_schema_revision == expected_schema, envelope.action == "project.manage",
            envelope.scope == scope, envelope.target == scope,
            envelope.request_digest == row["command_request_digest"] == request_digest(intent, request),
            envelope.expected_resource_revision == request.expected_project_revision == row["expected_project_revision"],
            command.authorization_decision_id == row["authorization_decision_id"],
            result.command_id == row["command_id"], result.project_id == row["project_id"],
            result.project_revision == row["accepted_project_revision"],
            result.operation_id == row["operation_id"] == "source-import-" + row["command_id"],
            result.source == spec.source, spec.source.project_id == row["project_id"],
            source_id_ok,
            request_matches_spec,
            result.request_digest == row["request_digest"] == expected_spec_digest,
        )):
            raise ValueError
    except (ValueError, TypeError, KeyError, ValidationError):
        raise SourceImportError("source_import_intent_invalid") from None
    return row, spec


def list_registered_source_refs(
    connection,
    project_id: str,
    registration: SourceImportRegistration | None,
    *,
    limit: int = 20,
) -> tuple[EngineeringRef, ...]:
    if registration is None:
        return ()
    producer = source_import_producer_id(registration.source_record.registered_by_command_id)
    refs = task_reference_records.c
    rows = connection.scalars(
        select(refs.record_json["reference"])
        .where(
            refs.project_id == project_id,
            refs.source_id == producer,
            refs.reference_kind == "source",
            refs.object_id == registration.source_record.source.source_id,
        )
        .order_by(refs.registered_at.desc(), refs.reference_key.desc())
        .limit(limit)
    ).all()
    return tuple(EngineeringRef.model_validate(item) for item in rows)


def import_view(
    row,
    spec: ExternalGitImportSpec,
    registration: SourceImportRegistration | None,
    *,
    latest_commit: SourceCommitSummary | None = None,
    registered_source_refs: tuple[EngineeringRef, ...] = (),
) -> SourceImportView:
    if registration is not None:
        state, code = "registered", "source_import_registered"
    elif row["failure_code"] is not None:
        state, code = "failed", row["failure_code"]
    else:
        state, code = "accepted", "source_import_awaiting_executor"
    return SourceImportView(
        source_kind=spec.kind,
        operation_id=row["operation_id"], command_id=row["command_id"], source=spec.source,
        repository_url=spec.repository_url, git_ref=spec.git_ref, credential_id=spec.credential_id,
        request_digest=row["request_digest"], accepted_project_revision=row["accepted_project_revision"],
        accepted_at=row["accepted_at"], state=state, code=code, registration=registration,
        latest_commit=latest_commit, registered_source_refs=registered_source_refs,
    )


def resolve_import_operation_in_uow(uow: UnitOfWork, operation_id: str) -> ExternalGitImportSpec:
    """Recheck accepted-command authority; the executor still owes real storage admission.

    RecordedCommandActor ignores device-session logout and rechecks current user,
    project role/ownership and policy. Call again before every new physical step.
    This read does not enqueue, claim, execute or report an import.
    """
    row, spec = read_import_intent(uow.connection, operation_id)
    actor = actor_for_command(uow, row["command_id"])
    resource = AuthoritativeResource(row["project_id"], "project", row["project_id"])
    authorize_current(uow, actor, resource, "project.manage")
    authorize_current(uow, actor, resource, "resource.read")
    if row["failure_code"] is not None:
        raise SourceImportAlreadyFailed(row["failure_code"])
    return spec
