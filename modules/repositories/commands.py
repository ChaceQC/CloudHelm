"""项目仓库导入、拉取、只读源码版本、推送与凭据命令入口。"""

from __future__ import annotations

from contextlib import closing
from uuid import uuid4

from sqlalchemy import insert, select, update

from database.commands import lock_and_get, save_result
from database.readiness import assert_schema_ready
from database.uow import UnitOfWork
from modules.execution import engineering_registry
from modules.execution.operation_index import register_operation
from modules.identity.actors import AuthenticatedActor, AuthoritativeResource, validate_actor
from modules.identity.authorization import authorize_current
from modules.common.errors import IdentityError
from modules.projects.repository_sync import update_project_repository_state_in_uow
from modules.projects.tables import projects
from modules.repositories.credentials import (
    DecryptedGitCredential,
    check_git_credential_in_uow,
    create_git_credential,
    list_git_credentials,
    load_decrypted_git_credential,
    revoke_git_credential,
)
from modules.repositories.operations import (
    GIT_SOURCE_FETCH_SCHEMA,
    GIT_SOURCE_IMPORT_SCHEMA,
    ScopedFetchGitSourceRequest,
    SourceImportError,
    SourceImportVerificationError,
    import_view,
    list_registered_source_refs,
    read_import_intent,
    resolve_import_operation_in_uow,
)
from modules.repositories.push import (
    accept_git_source_push,
    get_git_push_config,
    list_git_source_pushes,
    update_git_push_config,
)
from modules.repositories.receipts import (
    read_source_registration,
    record_failed_git_import,
    record_verification_failure,
    register_published_import,
    source_binding_in_use,
    verify_failed_git_import,
    verify_published_import,
)
from modules.repositories.revisions import (
    list_source_revisions_in_uow,
    read_registered_repository,
    read_repository_row,
    read_source_revision,
    repository_view_from_row,
    source_revision_view,
)
from modules.repositories.tables import repositories, repository_operations
from modules.sync.events import append_event
from modules.common.git_objects import GitObjectStore
from modules.repositories.git_url_import import (
    ExternalGitImportSpec,
    ExternalGitSourceImporter,
    external_git_import_digest,
)
from modules.common.errors import WorkspaceFileError
from packages.contracts.common.references import EngineeringRef
from packages.contracts.identity.auth import CommandEnvelope, CommandIntent, request_digest
from packages.contracts.projects.sources import (
    CreateGitCredentialRequest,
    FetchGitSourceRequest,
    GitCredentialListView,
    GitCredentialView,
    GitPushConfigView,
    ImportGitSourceRequest,
    PushGitSourceRequest,
    RepositoryListView,
    RepositoryView,
    SourceCommitSummary,
    SourceImportCommandResult,
    SourceImportHttpResult,
    SourceImportListView,
    SourceImportRegistration,
    SourceImportView,
    SourcePushHttpResult,
    SourcePushListView,
    SourceRevisionListView,
    SourceRevisionView,
    UpdateGitPushConfigRequest,
)
from packages.contracts.workspaces.git import RegisteredGitSource

MAX_REVISION = 9007199254740991


def current_project_access(uow, actor, project_id):
    validate_actor(actor)
    if not isinstance(actor, AuthenticatedActor):
        raise IdentityError("authentication_failed")
    resource = AuthoritativeResource(project_id, "project", project_id)
    decision = authorize_current(uow, actor, resource, "project.manage")
    authorize_current(uow, actor, resource, "resource.read")
    return resource, decision


def _has_inflight_operation(connection, project_id: str, repository_id: str) -> bool:
    return connection.scalar(select(repository_operations.c.operation_id).where(
        repository_operations.c.project_id == project_id,
        repository_operations.c.repository_id == repository_id,
        repository_operations.c.failure_code.is_(None),
        repository_operations.c.registered_at.is_(None),
    )) is not None


def _persist_source_intent(
    uow, envelope: CommandEnvelope, authorization, project, request, spec: ExternalGitImportSpec,
) -> SourceImportCommandResult:
    assert_schema_ready(uow.connection)
    digest, revision = external_git_import_digest(spec), project["revision"] + 1
    operation_id = "source-import-" + envelope.command_id
    project_id = project["project_id"]
    repository_id = spec.source.source_id
    register_operation(
        uow.connection,
        operation_id=operation_id,
        project_id=project_id,
        kind="source",
        owner_kind="project",
        owner_id=project_id,
        record_id=operation_id,
        command_id=envelope.command_id,
        request_digest=digest,
        authorization_action=envelope.action,
        input_version=str(revision),
    )
    uow.connection.execute(insert(repository_operations).values(
        operation_id=operation_id,
        project_id=project_id,
        repository_id=repository_id,
        command_id=envelope.command_id,
        authorization_decision_id=authorization.envelope.decision_id,
        expected_project_revision=request.expected_project_revision,
        accepted_project_revision=revision,
        request_json=request.model_dump(mode="json"),
        command_request_digest=envelope.request_digest,
        spec_json=spec.model_dump(mode="json"),
        request_digest=digest,
    ))
    update_project_repository_state_in_uow(
        uow.connection,
        project_id=project_id,
        expected_revision=project["revision"],
        new_revision=revision,
    )
    uow.invalidate_auth_cache(project_id=project_id)
    result = SourceImportCommandResult(
        command_id=envelope.command_id,
        project_id=project_id,
        project_revision=revision,
        outcome="accepted",
        code="source_import_awaiting_executor",
        operation_id=operation_id,
        repository_id=repository_id,
        source=spec.source,
        request_digest=digest,
    )
    append_event(
        uow.connection,
        command_id=envelope.command_id,
        project_id=project_id,
        aggregate_kind="project",
        aggregate_id=project_id,
        aggregate_version=revision,
        event_type="project.source_import_accepted",
        schema_version="source-import-event-r1",
        payload=result,
    )
    return result


def accept_git_source_import(
    uow, actor, project_id, request: ImportGitSourceRequest, *, idempotency_key, enqueue_operation=None,
) -> SourceImportHttpResult:
    """受理新仓库导入或空仓初始化，一个项目允许登记多个仓库。"""
    if type(request) is not ImportGitSourceRequest:
        raise SourceImportError("source_import_request_invalid")
    resource, authorization = current_project_access(uow, actor, project_id)
    project = uow.connection.execute(select(projects).where(
        projects.c.project_id == project_id,
    ).with_for_update()).mappings().one()
    intent = CommandIntent(
        request_schema_revision=GIT_SOURCE_IMPORT_SCHEMA,
        caller=actor.principal,
        scope=resource.scope,
        target=resource.target_scope,
        action="project.manage",
        expected_resource_revision=request.expected_project_revision,
    )
    envelope = CommandEnvelope(
        **intent.model_dump(),
        command_id=uuid4().hex,
        idempotency_key=idempotency_key,
        request_digest=request_digest(intent, request),
    )
    existing = lock_and_get(uow.connection, envelope)
    if existing is not None:
        return SourceImportHttpResult(
            status_code=existing.status_code,
            body=SourceImportCommandResult.model_validate(existing.result),
        )
    code = None
    if project["revision"] != request.expected_project_revision:
        code = "resource_revision_conflict"
    elif project["revision"] >= MAX_REVISION:
        code = "revision_limit_reached"
    elif request.credential_id is not None:
        code = check_git_credential_in_uow(
            uow.connection, project_id, request.credential_id, repository_url=request.repository_url,
        )

    if code is not None:
        result = SourceImportCommandResult(
            command_id=envelope.command_id,
            project_id=project_id,
            project_revision=project["revision"],
            outcome="rejected",
            code=code,
        )
        status = 409
    else:
        repository_id = "repo-" + envelope.command_id
        source = RegisteredGitSource(
            project_id=project_id,
            source_id=repository_id,
            source_revision=1,
            kind="managed_bare",
            target_branch=request.target_branch,
            source_prefix=request.source_prefix,
            object_format="sha1",
            access_mode="read_write",
        )
        spec = ExternalGitImportSpec(
            kind=request.source_kind,
            source=source,
            repository_url=request.repository_url,
            git_ref=request.git_ref,
            credential_id=request.credential_id,
        )
        result = _persist_source_intent(uow, envelope, authorization, project, request, spec)
        status = 202
    save_result(uow.connection, envelope, result, status_code=status, authorization=authorization.envelope)
    if status == 202 and enqueue_operation is not None:
        enqueue_operation(
            uow, result.operation_id, envelope.command_id, project_id,
            result.project_revision, envelope.request_digest,
        )
    return SourceImportHttpResult(status_code=status, body=result)


def accept_git_source_fetch(
    uow,
    actor,
    project_id: str,
    repository_id: str,
    request: FetchGitSourceRequest,
    *,
    idempotency_key,
    enqueue_operation=None,
) -> SourceImportHttpResult:
    """按指定仓库受理远端拉取更新，按 (project_id, repository_id) 保证在途操作唯一。"""
    if type(request) is not FetchGitSourceRequest:
        raise SourceImportError("source_import_request_invalid")
    resource, authorization = current_project_access(uow, actor, project_id)
    project = uow.connection.execute(select(projects).where(
        projects.c.project_id == project_id,
    ).with_for_update()).mappings().one()
    intent = CommandIntent(
        request_schema_revision=GIT_SOURCE_FETCH_SCHEMA,
        caller=actor.principal,
        scope=resource.scope,
        target=resource.target_scope,
        action="project.manage",
        expected_resource_revision=request.expected_project_revision,
    )
    scoped = ScopedFetchGitSourceRequest(repository_id=repository_id, request=request)
    envelope = CommandEnvelope(
        **intent.model_dump(),
        command_id=uuid4().hex,
        idempotency_key=idempotency_key,
        request_digest=request_digest(intent, scoped),
    )
    existing = lock_and_get(uow.connection, envelope)
    if existing is not None:
        return SourceImportHttpResult(
            status_code=existing.status_code,
            body=SourceImportCommandResult.model_validate(existing.result),
        )
    stored = read_repository_row(uow.connection, project_id, repository_id)

    repository_url = request.repository_url if request.repository_url is not None else (
        stored["repository_url"] if stored is not None else None
    )
    credential_id = request.credential_id if request.credential_id is not None else (
        stored["credential_id"] if stored is not None else None
    )

    existing_source = (
        RegisteredGitSource.model_validate(stored["source_json"])
        if stored is not None else None
    )
    target_branch = (
        request.target_branch or existing_source.target_branch
        if existing_source is not None else None
    )
    branch_changed = (
        existing_source is not None
        and target_branch is not None
        and target_branch != existing_source.target_branch
    )

    code = None
    if project["revision"] != request.expected_project_revision:
        code = "resource_revision_conflict"
    elif project["revision"] >= MAX_REVISION:
        code = "revision_limit_reached"
    elif stored is None or existing_source is None:
        code = "project_source_not_registered"
    elif _has_inflight_operation(uow.connection, project_id, repository_id):
        code = "project_source_import_already_requested"
    elif not repository_url:
        code = "project_source_remote_unconfigured"
    elif branch_changed and source_binding_in_use(
        uow.connection, project_id, existing_source.source_id, existing_source.source_revision,
    ):
        code = "project_source_target_branch_in_use"
    elif credential_id is not None:
        code = check_git_credential_in_uow(
            uow.connection, project_id, credential_id, repository_url=repository_url,
        )

    if code is not None:
        result = SourceImportCommandResult(
            command_id=envelope.command_id,
            project_id=project_id,
            project_revision=project["revision"],
            outcome="rejected",
            code=code,
        )
        status = 409
    else:
        source = existing_source.model_copy(update={"target_branch": target_branch})
        spec = ExternalGitImportSpec(
            kind="git_fetch",
            source=source,
            repository_url=repository_url,
            git_ref=request.git_ref,
            credential_id=credential_id,
        )
        result = _persist_source_intent(uow, envelope, authorization, project, request, spec)
        status = 202
    save_result(uow.connection, envelope, result, status_code=status, authorization=authorization.envelope)
    if status == 202 and enqueue_operation is not None:
        enqueue_operation(
            uow, result.operation_id, envelope.command_id, project_id,
            result.project_revision, envelope.request_digest,
        )
    return SourceImportHttpResult(status_code=status, body=result)


def _read_commit_summary(
    engineering_registration,
    source: RegisteredGitSource,
    commit: str | None,
) -> SourceCommitSummary | None:
    if engineering_registration is None:
        return None
    try:
        with (
            engineering_registry.EngineeringRegistry(engineering_registration).admit(0) as storage,
            closing(GitObjectStore(storage.git_root)) as git,
        ):
            metadata = git.read_commit_metadata(source, commit=commit)
            if metadata is None and commit is not None:
                metadata = git.read_commit_metadata(source)
    except (
        OSError, ValueError, WorkspaceFileError,
        engineering_registry.DevelopmentStorageError, engineering_registry.EngineeringRegistryError,
    ):
        return None
    if metadata is None:
        return None
    return SourceCommitSummary(
        sha=metadata.sha,
        subject=metadata.subject,
        authored_at=metadata.authored_at,
    )


class RepositoryApplication:
    def __init__(
        self, engine, control_engine, *, enqueue_operation=None, engineering_registration=None,
    ) -> None:
        self.engine, self.control_engine = engine, control_engine
        self.enqueue_operation = enqueue_operation
        self.engineering_registration = engineering_registration

    def list_repositories(self, actor, project_id: str, *, limit: int = 50) -> RepositoryListView:
        with UnitOfWork(self.control_engine) as uow:
            validate_actor(actor)
            authorize_current(uow, actor, AuthoritativeResource(project_id, "project", project_id), "resource.read")
            rows = uow.connection.execute(
                select(repositories)
                .where(repositories.c.project_id == project_id)
                .order_by(repositories.c.registered_at.desc(), repositories.c.repository_id.desc())
                .limit(min(max(1, limit), 100))
            ).mappings().all()
            items = [repository_view_from_row(row) for row in rows]
        enriched = []
        for item in items:
            summary = _read_commit_summary(self.engineering_registration, item.source, item.latest_commit)
            enriched.append(
                item.model_copy(update={"latest_commit_summary": summary}) if summary is not None else item
            )
        return RepositoryListView(items=tuple(enriched))

    def get_repository(self, actor, project_id: str, repository_id: str) -> RepositoryView:
        with UnitOfWork(self.control_engine) as uow:
            validate_actor(actor)
            authorize_current(uow, actor, AuthoritativeResource(project_id, "project", project_id), "resource.read")
            row, _ = read_registered_repository(uow.connection, project_id, repository_id)
            view = repository_view_from_row(row)
        summary = _read_commit_summary(self.engineering_registration, view.source, view.latest_commit)
        return view.model_copy(update={"latest_commit_summary": summary}) if summary is not None else view

    def import_git_repository(
        self, actor, project_id: str, request: ImportGitSourceRequest, *, idempotency_key: str,
    ) -> SourceImportHttpResult:
        with UnitOfWork(self.engine) as uow:
            return accept_git_source_import(
                uow, actor, project_id, request, idempotency_key=idempotency_key,
                enqueue_operation=self.enqueue_operation,
            )

    def fetch_git_repository(
        self, actor, project_id: str, repository_id: str, request: FetchGitSourceRequest, *, idempotency_key: str,
    ) -> SourceImportHttpResult:
        with UnitOfWork(self.engine) as uow:
            return accept_git_source_fetch(
                uow, actor, project_id, repository_id, request, idempotency_key=idempotency_key,
                enqueue_operation=self.enqueue_operation,
            )

    def list_source_revisions(
        self, actor, project_id: str, *, repository_id: str | None = None, limit: int = 50,
    ) -> SourceRevisionListView:
        with UnitOfWork(self.control_engine) as uow:
            validate_actor(actor)
            authorize_current(uow, actor, AuthoritativeResource(project_id, "project", project_id), "resource.read")
            return list_source_revisions_in_uow(
                uow.connection, project_id, repository_id=repository_id, limit=limit,
            )

    def get_source_revision(self, actor, project_id: str, source_revision_id: str) -> SourceRevisionView:
        with UnitOfWork(self.control_engine) as uow:
            validate_actor(actor)
            authorize_current(uow, actor, AuthoritativeResource(project_id, "project", project_id), "resource.read")
            resolved = read_source_revision(uow.connection, project_id, source_revision_id)
            view = source_revision_view(resolved.record, resolved.digest)
            source = resolved.source
        summary = _read_commit_summary(self.engineering_registration, source, view.commit_sha)
        return view.model_copy(update={"commit_summary": summary}) if summary is not None else view

    def push_git_repository(
        self, actor, project_id: str, repository_id: str, request: PushGitSourceRequest, *, idempotency_key: str,
    ) -> SourcePushHttpResult:
        with UnitOfWork(self.engine) as uow:
            return accept_git_source_push(
                uow, actor, project_id, repository_id, request, idempotency_key=idempotency_key,
                engineering_registration=self.engineering_registration,
                enqueue_operation=self.enqueue_operation,
            )

    def list_pushes(self, actor, project_id: str, repository_id: str, *, limit: int = 30) -> SourcePushListView:
        return list_git_source_pushes(self.control_engine, actor, project_id, repository_id, limit=limit)

    def get_push_config(self, actor, project_id: str, repository_id: str) -> GitPushConfigView:
        return get_git_push_config(self.control_engine, actor, project_id, repository_id)

    def update_push_config(
        self,
        actor,
        project_id: str,
        repository_id: str,
        request: UpdateGitPushConfigRequest,
        *,
        idempotency_key: str,
    ) -> GitPushConfigView:
        return update_git_push_config(
            self.engine, actor, project_id, repository_id, request, idempotency_key=idempotency_key,
        )

    def create_git_credential(
        self, actor, project_id: str, request: CreateGitCredentialRequest,
    ) -> GitCredentialView:
        return create_git_credential(self.engine, actor, project_id, request)

    def list_git_credentials(self, actor, project_id: str) -> GitCredentialListView:
        return list_git_credentials(self.control_engine, actor, project_id)

    def revoke_git_credential(self, actor, project_id: str, credential_id: str) -> GitCredentialView:
        return revoke_git_credential(self.engine, actor, project_id, credential_id)

    def resolve_git_credential(self, project_id: str, credential_id: str) -> DecryptedGitCredential:
        return load_decrypted_git_credential(self.control_engine, project_id, credential_id)

    def list_imports(
        self, actor, project_id: str, *, repository_id: str | None = None, limit: int = 50,
    ) -> SourceImportListView:
        with UnitOfWork(self.control_engine) as uow:
            validate_actor(actor)
            authorize_current(uow, actor, AuthoritativeResource(project_id, "project", project_id), "resource.read")
            statement = select(repository_operations).where(repository_operations.c.project_id == project_id)
            if repository_id is not None:
                statement = statement.where(repository_operations.c.repository_id == repository_id)
            rows = uow.connection.execute(
                statement.order_by(
                    repository_operations.c.accepted_at.desc(),
                    repository_operations.c.operation_id.desc(),
                ).limit(min(max(1, limit), 100))
            ).mappings().all()
            items: list[SourceImportView] = []
            refs_cache: dict[tuple[str, str], tuple[EngineeringRef, ...]] = {}
            for row in rows:
                spec = ExternalGitImportSpec.model_validate(row["spec_json"])
                registration = read_source_registration(uow.connection, row)
                registered_refs: tuple[EngineeringRef, ...] = ()
                if registration is not None:
                    cache_key = (
                        registration.source_record.registered_by_command_id,
                        registration.source_record.source.source_id,
                    )
                    if cache_key not in refs_cache:
                        refs_cache[cache_key] = list_registered_source_refs(
                            uow.connection, project_id, registration,
                        )
                    registered_refs = refs_cache[cache_key]
                items.append(import_view(
                    row, spec, registration, registered_source_refs=registered_refs,
                ))
        latest_idx = next(
            (idx for idx, item in enumerate(items) if item.registration is not None),
            None,
        )
        if latest_idx is not None:
            latest_item = items[latest_idx]
            latest_commit = _read_commit_summary(
                self.engineering_registration,
                latest_item.source,
                latest_item.registration.source_ref.revision,
            )
            if latest_commit is not None:
                items[latest_idx] = latest_item.model_copy(update={"latest_commit": latest_commit})
        return SourceImportListView(items=tuple(items))

    def query_operation(
        self, actor, project_id: str, repository_id: str, operation_id: str,
    ) -> SourceImportView:
        with UnitOfWork(self.control_engine) as uow:
            current_project_access(uow, actor, project_id)
            row, spec = read_import_intent(uow.connection, operation_id)
            if row["project_id"] != project_id or row["repository_id"] != repository_id:
                raise SourceImportError("source_import_not_found")
            registration = read_source_registration(uow.connection, row)
            registered_refs = list_registered_source_refs(uow.connection, project_id, registration)
            view = import_view(row, spec, registration, registered_source_refs=registered_refs)
        if view.registration is not None:
            latest_commit = _read_commit_summary(
                self.engineering_registration,
                view.source,
                view.registration.source_ref.revision,
            )
            if latest_commit is not None:
                view = view.model_copy(update={"latest_commit": latest_commit})
        return view

    def query(self, actor, project_id: str, operation_id: str) -> SourceImportView:
        with UnitOfWork(self.control_engine) as uow:
            current_project_access(uow, actor, project_id)
            row, spec = read_import_intent(uow.connection, operation_id)
            if row["project_id"] != project_id:
                raise SourceImportError("source_import_not_found")
            registration = read_source_registration(uow.connection, row)
            registered_refs = list_registered_source_refs(uow.connection, project_id, registration)
            view = import_view(row, spec, registration, registered_source_refs=registered_refs)
        if view.registration is not None:
            latest_commit = _read_commit_summary(
                self.engineering_registration,
                view.source,
                view.registration.source_ref.revision,
            )
            if latest_commit is not None:
                view = view.model_copy(update={"latest_commit": latest_commit})
        return view

    def latest_registered(
        self, actor, project_id: str, *, repository_id: str | None = None,
    ) -> SourceImportRegistration | None:
        with UnitOfWork(self.control_engine) as uow:
            current_project_access(uow, actor, project_id)
            statement = select(repository_operations).where(
                repository_operations.c.project_id == project_id,
                repository_operations.c.failure_code.is_(None),
            )
            if repository_id is not None:
                statement = statement.where(repository_operations.c.repository_id == repository_id)
            rows = uow.connection.execute(
                statement.order_by(
                    repository_operations.c.accepted_at.desc(),
                    repository_operations.c.operation_id.desc(),
                ).limit(32)
            ).mappings().all()
            for row in rows:
                registration = read_source_registration(uow.connection, row)
                if registration is not None:
                    return registration
            return None

    def finish_failed_git_import(self, operation_id: str, importer: ExternalGitSourceImporter) -> str:
        verified = verify_failed_git_import(operation_id, importer)
        with UnitOfWork(self.engine) as uow:
            return record_failed_git_import(uow, operation_id, verified)

    def finish_verification_failure(self, operation_id: str) -> str:
        with UnitOfWork(self.engine) as uow:
            return record_verification_failure(uow, operation_id)

    def finish_import(
        self, operation_id: str, importer: ExternalGitSourceImporter,
    ) -> SourceImportRegistration:
        try:
            verified = verify_published_import(operation_id, importer)
        except SourceImportVerificationError:
            self.finish_verification_failure(operation_id)
            raise
        with UnitOfWork(self.engine) as uow:
            return register_published_import(uow, operation_id, verified)

    def resolve_import_operation(self, operation_id: str) -> ExternalGitImportSpec:
        with UnitOfWork(self.control_engine) as uow:
            return resolve_import_operation_in_uow(uow, operation_id)

    def list_repo_tree(self, actor, project_id: str, source_id: str, *, ref: str | None = None, path: str = ""):
        from modules.repositories.file_browser import list_repo_tree

        return list_repo_tree(
            self.control_engine,
            actor,
            project_id,
            source_id,
            ref=ref,
            path=path,
            engineering_registration=self.engineering_registration,
        )

    def read_repo_file(
        self, actor, project_id: str, source_id: str, *, path: str, ref: str | None = None, max_bytes: int | None = None,
    ):
        from modules.repositories.file_browser import read_repo_file

        return read_repo_file(
            self.control_engine,
            actor,
            project_id,
            source_id,
            path=path,
            ref=ref,
            max_bytes=max_bytes,
            engineering_registration=self.engineering_registration,
        )

    def open_repo_raw(self, actor, project_id: str, source_id: str, *, path: str, ref: str | None = None):
        from modules.repositories.file_browser import open_repo_raw

        return open_repo_raw(
            self.control_engine,
            actor,
            project_id,
            source_id,
            path=path,
            ref=ref,
            engineering_registration=self.engineering_registration,
        )

    def stream_repo_archive(self, actor, project_id: str, source_id: str, *, ref: str | None = None, path: str = ""):
        from modules.repositories.file_browser import stream_repo_archive

        return stream_repo_archive(
            self.control_engine,
            actor,
            project_id,
            source_id,
            ref=ref,
            path=path,
            engineering_registration=self.engineering_registration,
        )

    def apply_repo_change(
        self, actor, project_id: str, source_id: str, request, *, idempotency_key: str | None = None,
    ):
        from modules.repositories.file_writer import apply_repo_change

        return apply_repo_change(
            self.engine,
            actor,
            project_id,
            source_id,
            request,
            idempotency_key=idempotency_key,
            engineering_registration=self.engineering_registration,
        )

    def upload_repo_files(
        self,
        actor,
        project_id: str,
        source_id: str,
        raw_files,
        *,
        target_dir: str = "",
        extract_archive: bool = False,
        branch: str | None = None,
        expected_commit: str | None = None,
        commit_message: str | None = None,
        idempotency_key: str | None = None,
    ):
        from modules.repositories.file_writer import upload_repo_files

        return upload_repo_files(
            self.engine,
            actor,
            project_id,
            source_id,
            raw_files,
            target_dir=target_dir,
            extract_archive=extract_archive,
            branch=branch,
            expected_commit=expected_commit,
            commit_message=commit_message,
            idempotency_key=idempotency_key,
            engineering_registration=self.engineering_registration,
        )

    def import_repo_from_upload(
        self,
        actor,
        project_id: str,
        raw_files,
        *,
        target_dir: str = "",
        extract_archive: bool = False,
        display_name: str | None = None,
        default_branch: str = "refs/heads/main",
        source_prefix: str = "",
        commit_message: str | None = None,
        idempotency_key: str | None = None,
    ):
        from modules.repositories.file_writer import import_repo_from_upload

        return import_repo_from_upload(
            self.engine,
            actor,
            project_id,
            raw_files,
            target_dir=target_dir,
            extract_archive=extract_archive,
            display_name=display_name,
            default_branch=default_branch,
            source_prefix=source_prefix,
            commit_message=commit_message,
            idempotency_key=idempotency_key,
            engineering_registration=self.engineering_registration,
        )


SourceImportApplication = RepositoryApplication
