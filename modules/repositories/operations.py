"""读取不可变的仓库导入/拉取意图，并在执行前重新核对原命令授权。"""

from pydantic import ValidationError
from sqlalchemy import select

from database.commands import get_by_id
from database.uow import UnitOfWork, require_transaction
from modules.collaboration.tables import task_reference_records
from modules.identity.actors import AuthoritativeResource, actor_for_command
from modules.identity.authorization import authorize_current
from modules.repositories.producer import source_import_producer_id
from modules.repositories.tables import repository_operations
from modules.workspaces.git_url_import import ExternalGitImportSpec, external_git_import_digest
from packages.contracts.common.primitives import Contract, Identifier
from packages.contracts.common.references import EngineeringRef
from packages.contracts.identity.auth import CommandIntent, ResourceScope, request_digest
from packages.contracts.projects.sources import (
    FetchGitSourceRequest,
    ImportGitSourceRequest,
    SourceCommitSummary,
    SourceImportCommandResult,
    SourceImportRegistration,
    SourceImportView,
)

GIT_SOURCE_IMPORT_SCHEMA = "source-git-url-import-r2"
GIT_SOURCE_FETCH_SCHEMA = "source-git-fetch-r2"


class ScopedFetchGitSourceRequest(Contract):
    """拉取命令的摘要同时绑定目标仓库编号与请求内容，避免跨仓库冲突。"""

    repository_id: Identifier
    request: FetchGitSourceRequest


class SourceImportError(ValueError):
    """对外只暴露固定错误码，不泄露数据库或文件系统诊断信息。"""


class SourceImportAlreadyFailed(SourceImportError):
    """操作已确认失败，不再发起新的拉取。"""


class SourceImportVerificationError(SourceImportError):
    """裸仓内容与导入收据摘要核对不一致，需保留旧版本并标记操作失败。"""


def read_import_intent(connection, operation_id: str, *, lock: bool = False):
    require_transaction(connection)
    statement = select(repository_operations).where(
        repository_operations.c.operation_id == operation_id,
    )
    row = connection.execute(statement.with_for_update() if lock else statement).mappings().one_or_none()
    if row is None:
        raise SourceImportError("source_import_not_found")
    try:
        spec = ExternalGitImportSpec.model_validate(row["spec_json"])
        if spec.kind == "git_fetch":
            request = FetchGitSourceRequest.model_validate(row["request_json"])
            expected_schema = GIT_SOURCE_FETCH_SCHEMA
            digest_payload: Contract = ScopedFetchGitSourceRequest(
                repository_id=row["repository_id"],
                request=request,
            )
            request_matches_spec = all((
                request.git_ref == spec.git_ref,
                request.target_branch is None or request.target_branch == spec.source.target_branch,
                request.repository_url is None or request.repository_url == spec.repository_url,
                request.credential_id is None or request.credential_id == spec.credential_id,
            ))
            repo_id_ok = bool(row["repository_id"]) and spec.source.source_id == row["repository_id"]
        else:
            request = ImportGitSourceRequest.model_validate(row["request_json"])
            expected_schema = GIT_SOURCE_IMPORT_SCHEMA
            digest_payload = request
            request_matches_spec = all((
                request.source_kind == spec.kind,
                request.repository_url == spec.repository_url,
                request.git_ref == spec.git_ref,
                request.target_branch == spec.source.target_branch,
                request.source_prefix == spec.source.source_prefix,
                request.credential_id == spec.credential_id,
            ))
            repo_id_ok = (
                spec.source.source_id == row["repository_id"]
                and row["repository_id"] in {"repo-" + row["command_id"], "source-" + row["command_id"]}
            )
        expected_spec_digest = external_git_import_digest(spec)
        command = get_by_id(connection, row["command_id"])
        if command is None:
            raise ValueError
        envelope = command.envelope
        intent = CommandIntent.model_validate(envelope.model_dump(include=set(CommandIntent.model_fields)))
        result = SourceImportCommandResult.model_validate(command.result)
        scope = ResourceScope(project_id=row["project_id"], resource_kind="project", resource_id=row["project_id"])
        if not all((
            command.status_code == 202,
            result.outcome == "accepted",
            envelope.request_schema_revision == expected_schema,
            envelope.action == "project.manage",
            envelope.scope == scope,
            envelope.target == scope,
            envelope.request_digest == row["command_request_digest"] == request_digest(intent, digest_payload),
            envelope.expected_resource_revision == request.expected_project_revision == row["expected_project_revision"],
            command.authorization_decision_id == row["authorization_decision_id"],
            result.command_id == row["command_id"],
            result.project_id == row["project_id"],
            result.project_revision == row["accepted_project_revision"],
            result.operation_id == row["operation_id"] == "source-import-" + row["command_id"],
            result.repository_id == row["repository_id"],
            result.source == spec.source,
            spec.source.project_id == row["project_id"],
            repo_id_ok,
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
        source_revision_id = registration.source_revision_id
    elif row["failure_code"] is not None:
        state, code = "failed", row["failure_code"]
        source_revision_id = None
    else:
        state, code = "accepted", "source_import_awaiting_executor"
        source_revision_id = None
    return SourceImportView(
        source_kind=spec.kind,
        operation_id=row["operation_id"],
        command_id=row["command_id"],
        repository_id=row["repository_id"],
        source_revision_id=source_revision_id,
        source=spec.source,
        repository_url=spec.repository_url,
        git_ref=spec.git_ref,
        credential_id=spec.credential_id,
        request_digest=row["request_digest"],
        accepted_project_revision=row["accepted_project_revision"],
        accepted_at=row["accepted_at"],
        state=state,
        code=code,
        registration=registration,
        latest_commit=latest_commit,
        registered_source_refs=registered_source_refs,
    )


def resolve_import_operation_in_uow(uow: UnitOfWork, operation_id: str) -> ExternalGitImportSpec:
    """重新检查原命令对应的当前项目权限，确认未失败后再交由执行器处理。"""
    row, spec = read_import_intent(uow.connection, operation_id)
    actor = actor_for_command(uow, row["command_id"])
    resource = AuthoritativeResource(row["project_id"], "project", row["project_id"])
    authorize_current(uow, actor, resource, "project.manage")
    authorize_current(uow, actor, resource, "resource.read")
    if row["failure_code"] is not None:
        raise SourceImportAlreadyFailed(row["failure_code"])
    return spec
