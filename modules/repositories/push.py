"""将托管裸仓库的分支推送回远端 Git 仓库，按项目与仓库隔离配置和推送记录。"""

from __future__ import annotations

from contextlib import closing
from datetime import UTC, datetime
from importlib import import_module
from typing import Literal
from uuid import uuid4

import rfc8785
from sqlalchemy import func, select, update

from database.commands import lock_and_get, save_result
from database.readiness import assert_schema_ready
from database.uow import UnitOfWork, require_transaction
from modules.collaboration.errors import TaskBoundaryError
from modules.execution.operation_index import register_operation
from modules.identity.actors import AuthoritativeResource, actor_for_command, validate_actor
from modules.identity.authorization import authorize_current
from modules.identity.errors import IdentityError
from modules.integration.merge_tables import merge_queue
from modules.projects.tables import project_deliveries, projects
from modules.repositories.credentials import check_git_credential_in_uow
from modules.repositories.push_git import push_or_reconcile
from modules.repositories.revisions import read_repository_row
from modules.repositories.tables import repositories
from modules.sync.events import append_event
from modules.sync.tables import event_log
from modules.workflow.tables import workflow_bindings
from modules.workspaces.git_objects import GitObjectStore
from modules.workspaces.safe_paths import WorkspaceFileError
from packages.contracts.common.primitives import Contract, Identifier
from packages.contracts.identity.auth import CommandEnvelope, CommandIntent, request_digest
from packages.contracts.projects.sources import (
    GitPushConfigView,
    PushGitSourceRequest,
    SourcePushCommandResult,
    SourcePushHttpResult,
    SourcePushListView,
    SourcePushView,
    UpdateGitPushConfigRequest,
)
from packages.contracts.workspaces.git import GitObjectId, RegisteredGitSource, content_digest

GIT_SOURCE_PUSH_SCHEMA = "source-git-push-r3"
GIT_PUSH_CONFIG_SCHEMA = "source-git-push-config-r2"
PUSH_AGGREGATE_KIND = "git_push"
PUSH_CONFIG_AGGREGATE_KIND = "git_push_config"
PUSH_ACCEPTED_EVENT = "project.source_push_accepted"
PUSH_STARTED_EVENT = "project.source_push_started"
PUSH_UNKNOWN_EVENT = "project.source_push_unknown"
PUSH_FINISHED_EVENT = "project.source_push_finished"
PUSH_CONFIG_EVENT = "project.source_push_config_updated"
MAX_REVISION = 9007199254740991


class _ScopedPushRequest(Contract):
    repository_id: Identifier
    request: PushGitSourceRequest


class _ScopedPushConfigRequest(Contract):
    repository_id: Identifier
    request: UpdateGitPushConfigRequest


class _PushIntentPayload(Contract):
    operation_id: Identifier
    command_id: Identifier
    auth_command_id: Identifier
    project_id: Identifier
    source: RegisteredGitSource
    trigger: Literal["manual", "auto_merge"] = "manual"
    source_branch: str
    source_commit: GitObjectId
    attempt_id: Identifier | None = None
    project_destination: bool = True
    remote_branch: str
    repository_url: str
    credential_id: Identifier | None = None
    force_with_lease: bool = False
    accepted_at: str

    @property
    def execution_digest(self) -> str:
        # 命令幂等比较原始请求，工作流则绑定受理时解析出的提交、仓库和目标分支。
        body = self.model_dump(mode="json", exclude={"accepted_at", "command_id"})
        return content_digest(rfc8785.dumps(body))


class _PushProgressPayload(Contract):
    operation_id: Identifier
    state: Literal["accepted", "pushed", "failed"]
    code: Identifier
    pushed_commit: str | None = None
    detail: str | None = None
    finished_at: str | None = None


class _PushConfigPayload(Contract):
    command_id: Identifier
    project_id: Identifier
    repository_id: Identifier
    auto_push_on_merge: bool = False
    repository_url: str | None = None
    remote_branch: str | None = None
    credential_id: Identifier | None = None
    updated_at: str


def _now_iso() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _short_branch(ref: str) -> str:
    return ref.removeprefix("refs/heads/")


def _latest_push_config_row(connection, project_id: str, repository_id: str):
    e = event_log.c
    return connection.execute(
        select(e.aggregate_version, e.payload)
        .where(
            e.project_id == project_id,
            e.aggregate_kind == PUSH_CONFIG_AGGREGATE_KIND,
            e.aggregate_id == repository_id,
            e.event_type == PUSH_CONFIG_EVENT,
        )
        .order_by(e.aggregate_version.desc())
        .limit(1)
    ).mappings().one_or_none()


def read_push_config_in_uow(
    connection, project_id: str, repository_id: str,
) -> tuple[int, _PushConfigPayload | None]:
    row = _latest_push_config_row(connection, project_id, repository_id)
    if row is None:
        return 0, None
    return int(row["aggregate_version"]), _PushConfigPayload.model_validate(row["payload"])


def get_git_push_config(engine, actor, project_id: str, repository_id: str) -> GitPushConfigView:
    with UnitOfWork(engine) as uow:
        validate_actor(actor)
        authorize_current(uow, actor, AuthoritativeResource(project_id, "project", project_id), "resource.read")
        project = uow.connection.execute(
            select(projects.c.revision).where(projects.c.project_id == project_id)
        ).mappings().one_or_none()
        if project is None:
            raise TaskBoundaryError("project_not_found", status_code=404)
        stored = read_repository_row(uow.connection, project_id, repository_id)
        if stored is None:
            raise TaskBoundaryError("repository_not_found", status_code=404)
        _, cfg = read_push_config_in_uow(uow.connection, project_id, repository_id)
        default_branch = _short_branch(stored["target_branch"])
        if cfg is None:
            return GitPushConfigView(
                project_id=project_id,
                repository_id=repository_id,
                project_revision=int(project["revision"]),
                auto_push_on_merge=False,
                repository_url=stored["repository_url"],
                remote_branch=default_branch,
                credential_id=stored["credential_id"],
                updated_at=None,
            )
        return GitPushConfigView(
            command_id=cfg.command_id,
            project_id=project_id,
            repository_id=repository_id,
            project_revision=int(project["revision"]),
            auto_push_on_merge=cfg.auto_push_on_merge,
            repository_url=cfg.repository_url or stored["repository_url"],
            remote_branch=cfg.remote_branch or default_branch,
            credential_id=cfg.credential_id if cfg.credential_id is not None else stored["credential_id"],
            updated_at=cfg.updated_at,
        )


def update_git_push_config(
    engine,
    actor,
    project_id: str,
    repository_id: str,
    request: UpdateGitPushConfigRequest,
    *,
    idempotency_key: str,
) -> GitPushConfigView:
    from modules.repositories.commands import current_project_access

    with UnitOfWork(engine) as uow:
        resource, authorization = current_project_access(uow, actor, project_id)
        project = uow.connection.execute(
            select(projects).where(projects.c.project_id == project_id).with_for_update()
        ).mappings().one()
        intent = CommandIntent(
            request_schema_revision=GIT_PUSH_CONFIG_SCHEMA,
            caller=actor.principal,
            scope=resource.scope,
            target=resource.target_scope,
            action="project.manage",
            expected_resource_revision=request.expected_project_revision,
        )
        scoped = _ScopedPushConfigRequest(repository_id=repository_id, request=request)
        envelope = CommandEnvelope(
            **intent.model_dump(),
            command_id=uuid4().hex,
            idempotency_key=idempotency_key,
            request_digest=request_digest(intent, scoped),
        )
        existing = lock_and_get(uow.connection, envelope)
        if existing is not None:
            return GitPushConfigView.model_validate(existing.result)
        if project["revision"] != request.expected_project_revision:
            raise TaskBoundaryError("resource_revision_conflict", status_code=409)
        if project["revision"] >= MAX_REVISION:
            raise TaskBoundaryError("revision_limit_reached", status_code=409)
        stored = read_repository_row(uow.connection, project_id, repository_id)
        if stored is None:
            raise TaskBoundaryError("repository_not_found", status_code=404)
        repository_url = request.repository_url or stored["repository_url"]
        credential_id = request.credential_id if request.credential_id is not None else stored["credential_id"]
        if request.auto_push_on_merge and not repository_url:
            raise TaskBoundaryError("project_source_remote_unconfigured", status_code=409)
        if credential_id is not None:
            err = check_git_credential_in_uow(
                uow.connection, project_id, credential_id, repository_url=repository_url,
            )
            if err is not None:
                raise TaskBoundaryError(err, status_code=409)
        remote_branch = request.remote_branch or _short_branch(stored["target_branch"])
        new_revision = int(project["revision"]) + 1
        uow.connection.execute(
            update(projects)
            .where(projects.c.project_id == project_id, projects.c.revision == project["revision"])
            .values(revision=new_revision)
        )
        uow.invalidate_auth_cache(project_id=project_id)
        prev_ver, _ = read_push_config_in_uow(uow.connection, project_id, repository_id)
        now_iso = _now_iso()
        payload = _PushConfigPayload(
            command_id=envelope.command_id,
            project_id=project_id,
            repository_id=repository_id,
            auto_push_on_merge=request.auto_push_on_merge,
            repository_url=repository_url,
            remote_branch=remote_branch,
            credential_id=credential_id,
            updated_at=now_iso,
        )
        append_event(
            uow.connection,
            command_id=envelope.command_id,
            project_id=project_id,
            aggregate_kind=PUSH_CONFIG_AGGREGATE_KIND,
            aggregate_id=repository_id,
            aggregate_version=prev_ver + 1,
            event_type=PUSH_CONFIG_EVENT,
            schema_version=GIT_PUSH_CONFIG_SCHEMA,
            payload=payload,
        )
        view = GitPushConfigView(
            command_id=envelope.command_id,
            project_id=project_id,
            repository_id=repository_id,
            project_revision=new_revision,
            auto_push_on_merge=request.auto_push_on_merge,
            repository_url=repository_url,
            remote_branch=remote_branch,
            credential_id=credential_id,
            updated_at=now_iso,
        )
        save_result(uow.connection, envelope, view, status_code=200, authorization=authorization.envelope)
        return view


def accept_git_source_push(
    uow: UnitOfWork,
    actor,
    project_id: str,
    repository_id: str,
    request: PushGitSourceRequest,
    *,
    idempotency_key: str,
    engineering_registration,
    enqueue_operation=None,
) -> SourcePushHttpResult:
    from modules.repositories.commands import current_project_access

    require_transaction(uow.connection)
    assert_schema_ready(uow.connection)
    resource, authorization = current_project_access(uow, actor, project_id)
    project = uow.connection.execute(
        select(projects).where(projects.c.project_id == project_id).with_for_update()
    ).mappings().one()
    intent = CommandIntent(
        request_schema_revision=GIT_SOURCE_PUSH_SCHEMA,
        caller=actor.principal,
        scope=resource.scope,
        target=resource.target_scope,
        action="project.manage",
        expected_resource_revision=request.expected_project_revision,
    )
    scoped = _ScopedPushRequest(repository_id=repository_id, request=request)
    envelope = CommandEnvelope(
        **intent.model_dump(),
        command_id=uuid4().hex,
        idempotency_key=idempotency_key,
        request_digest=request_digest(intent, scoped),
    )
    existing = lock_and_get(uow.connection, envelope)
    if existing is not None:
        return SourcePushHttpResult(
            status_code=existing.status_code,
            body=SourcePushCommandResult.model_validate(existing.result),
        )
    stored = read_repository_row(uow.connection, project_id, repository_id)
    _, saved_cfg = read_push_config_in_uow(uow.connection, project_id, repository_id)

    source = RegisteredGitSource.model_validate(stored["source_json"]) if stored is not None else None
    project_url = (saved_cfg and saved_cfg.repository_url) or (stored and stored["repository_url"])
    repository_url = request.repository_url or project_url
    credential_id = (
        request.credential_id
        if request.credential_id is not None
        else (
            saved_cfg.credential_id
            if saved_cfg and saved_cfg.credential_id is not None
            else (stored["credential_id"] if stored else None)
        )
    )
    code = None
    if project["revision"] != request.expected_project_revision:
        code = "resource_revision_conflict"
    elif project["revision"] >= MAX_REVISION:
        code = "revision_limit_reached"
    elif source is None:
        code = "project_source_not_registered"
    elif not repository_url:
        code = "project_source_remote_unconfigured"
    elif credential_id is not None:
        code = check_git_credential_in_uow(
            uow.connection, project_id, credential_id, repository_url=repository_url,
        )

    attempt_id = task_id = None
    if code is None and request.delivery_id is not None:
        d, m, e = project_deliveries.c, merge_queue.c, event_log.c
        merged = uow.connection.execute(select(
            m.target_branch, e.event_id, e.payload["snapshot"]["candidate_commit"].astext.label("commit"), d.task_id,
        ).select_from(project_deliveries.join(merge_queue, m.task_id == d.task_id)
                      .join(event_log, e.event_id == m.record_json["attempt_id"].astext)).where(
            d.delivery_id == request.delivery_id, d.project_id == project_id, d.source_id == source.source_id,
            m.project_id == project_id, m.source_id == d.source_id, m.target_branch == d.target_branch,
            m.state == "merged", e.project_id == project_id, e.event_type == "integration.prepared",
        ).order_by(m.position.desc()).limit(1)).one_or_none()
        if merged is None or (request.source_branch and request.source_branch != merged.target_branch):
            code = "git_push_delivery_mismatch"
        else:
            source_branch, attempt_id, source_commit, task_id = merged
    elif code is None:
        source_branch = request.source_branch or source.target_branch
        registry = import_module("services.dev-runner.engineering_registry")
        try:
            with (
                registry.EngineeringRegistry(engineering_registration).admit(0) as storage,
                closing(GitObjectStore(storage.git_root)) as git,
            ):
                head = git.read_commit_metadata(source, commit=source_branch)
        except (registry.DevelopmentStorageError, registry.EngineeringRegistryError, WorkspaceFileError, OSError):
            raise TaskBoundaryError("git_source_storage_unavailable") from None
        if head is None:
            code = "git_push_branch_missing"
        else:
            source_commit = head.sha

    if code is None:
        configured_branch = saved_cfg.remote_branch if saved_cfg and source_branch == source.target_branch else None
        target = configured_branch or _short_branch(source_branch)
        remote_branch = request.remote_branch or target
        project_destination = (
            _short_branch(remote_branch) == _short_branch(target)
            and repository_url == (project_url or repository_url)
        )
        if request.delivery_id is not None and not project_destination:
            code = "git_push_delivery_mismatch"

    if code is not None:
        result = SourcePushCommandResult(
            command_id=envelope.command_id,
            project_id=project_id,
            repository_id=repository_id,
            project_revision=int(project["revision"]),
            outcome="rejected",
            code=code,
        )
        status = 409
    else:
        assert source is not None and repository_url is not None
        new_revision = int(project["revision"]) + 1
        operation_id = "source-push-" + envelope.command_id
        uow.connection.execute(
            update(projects)
            .where(projects.c.project_id == project_id, projects.c.revision == project["revision"])
            .values(revision=new_revision)
        )
        uow.invalidate_auth_cache(project_id=project_id)
        payload = _PushIntentPayload(
            operation_id=operation_id,
            command_id=envelope.command_id,
            auth_command_id=envelope.command_id,
            project_id=project_id,
            source=source,
            trigger="manual",
            source_branch=source_branch,
            source_commit=source_commit,
            attempt_id=attempt_id,
            project_destination=project_destination,
            remote_branch=remote_branch,
            repository_url=repository_url,
            credential_id=credential_id,
            force_with_lease=bool(request.force_with_lease),
            accepted_at=_now_iso(),
        )
        register_operation(
            uow.connection,
            operation_id=operation_id,
            project_id=project_id,
            kind="source_push",
            owner_kind="project",
            owner_id=project_id,
            task_id=task_id,
            record_id=operation_id,
            command_id=envelope.command_id,
            request_digest=payload.execution_digest,
            authorization_action=envelope.action,
            input_version=source_commit,
        )
        append_event(
            uow.connection,
            command_id=envelope.command_id,
            project_id=project_id,
            aggregate_kind=PUSH_AGGREGATE_KIND,
            aggregate_id=operation_id,
            aggregate_version=1,
            event_type=PUSH_ACCEPTED_EVENT,
            schema_version=GIT_SOURCE_PUSH_SCHEMA,
            payload=payload,
        )
        result = SourcePushCommandResult(
            command_id=envelope.command_id,
            project_id=project_id,
            repository_id=repository_id,
            project_revision=new_revision,
            outcome="accepted",
            code="source_push_awaiting_executor",
            operation_id=operation_id,
            source_branch=source_branch,
            remote_branch=remote_branch,
            repository_url=repository_url,
            credential_id=credential_id,
        )
        status = 202
    save_result(uow.connection, envelope, result, status_code=status, authorization=authorization.envelope)
    if status == 202 and enqueue_operation is not None:
        enqueue_operation(
            uow,
            result.operation_id,
            envelope.command_id,
            project_id,
            result.project_revision,
            payload.execution_digest,
        )
    return SourcePushHttpResult(status_code=status, body=result)


def enqueue_auto_push_after_merge_in_uow(
    uow: UnitOfWork,
    client,
    *,
    project_id: str,
    source: RegisteredGitSource,
    integrated_commit: str,
    attempt_id: str,
    merge_command_id: str,
    task_id: str | None = None,
) -> str | None:
    """在合并登记事务内排入本次合入提交的推送任务。"""
    require_transaction(uow.connection)
    if client is None:
        return None
    repository_id = source.source_id
    _, cfg = read_push_config_in_uow(uow.connection, project_id, repository_id)
    if cfg is None or not cfg.auto_push_on_merge:
        return None
    stored = read_repository_row(uow.connection, project_id, repository_id)
    if stored is None:
        return None
    stored_source = RegisteredGitSource.model_validate(stored["source_json"])
    if source.source_id != stored_source.source_id or source.target_branch != stored_source.target_branch:
        return None
    repository_url = cfg.repository_url or stored["repository_url"]
    if not repository_url:
        return None
    credential_id = cfg.credential_id if cfg.credential_id is not None else stored["credential_id"]
    remote_branch = cfg.remote_branch or _short_branch(source.target_branch)
    project = uow.connection.execute(
        select(projects).where(projects.c.project_id == project_id).with_for_update()
    ).mappings().one_or_none()
    if project is None or int(project["revision"]) >= MAX_REVISION:
        return None
    operation_id = "source-push-auto-" + content_digest(attempt_id.encode("utf-8"))[7:39]
    payload = _PushIntentPayload(
        operation_id=operation_id,
        command_id=merge_command_id,
        auth_command_id=cfg.command_id,
        project_id=project_id,
        source=stored_source,
        trigger="auto_merge",
        source_branch=source.target_branch,
        source_commit=integrated_commit,
        attempt_id=attempt_id,
        remote_branch=remote_branch,
        repository_url=repository_url,
        credential_id=credential_id,
        force_with_lease=False,
        accepted_at=_now_iso(),
    )
    if not register_operation(
        uow.connection,
        operation_id=operation_id,
        project_id=project_id,
        kind="source_push",
        owner_kind="project",
        owner_id=project_id,
        task_id=task_id,
        record_id=operation_id,
        command_id=merge_command_id,
        request_digest=payload.execution_digest,
        authorization_action="project.manage",
        input_version=integrated_commit,
    ):
        return operation_id
    new_revision = int(project["revision"]) + 1
    uow.connection.execute(
        update(projects)
        .where(projects.c.project_id == project_id, projects.c.revision == project["revision"])
        .values(revision=new_revision)
    )
    uow.invalidate_auth_cache(project_id=project_id)
    append_event(
        uow.connection,
        command_id=merge_command_id,
        project_id=project_id,
        aggregate_kind=PUSH_AGGREGATE_KIND,
        aggregate_id=operation_id,
        aggregate_version=1,
        event_type=PUSH_ACCEPTED_EVENT,
        schema_version=GIT_SOURCE_PUSH_SCHEMA,
        payload=payload,
    )
    from modules.workflow.engineering_enqueuers import engineering_enqueuer

    enqueue = engineering_enqueuer(client, "project")
    enqueue(uow, operation_id, merge_command_id, project_id, new_revision, payload.execution_digest)
    return operation_id


def read_push_views(
    connection,
    project_id: str,
    *,
    repository_id: str | None = None,
    limit: int,
    operation_ids: tuple[str, ...] | None = None,
) -> tuple[SourcePushView, ...]:
    e = event_log.c
    accepted = select(e.payload).where(
        e.project_id == project_id,
        e.aggregate_kind == PUSH_AGGREGATE_KIND,
        e.event_type == PUSH_ACCEPTED_EVENT,
    )
    if repository_id is not None:
        accepted = accepted.where(e.payload["source"]["source_id"].astext == repository_id)
    if operation_ids is not None:
        accepted = accepted.where(e.aggregate_id.in_(operation_ids))
    intents = [
        _PushIntentPayload.model_validate(payload)
        for payload in connection.scalars(accepted.order_by(e.created_at.desc(), e.aggregate_id.desc()).limit(limit))
    ]
    if not intents:
        return ()
    latest = {
        row.aggregate_id: _PushProgressPayload.model_validate(row.payload)
        for row in connection.execute(select(e.aggregate_id, e.payload).where(
            e.project_id == project_id,
            e.aggregate_kind == PUSH_AGGREGATE_KIND,
            e.aggregate_id.in_([intent.operation_id for intent in intents]),
            e.aggregate_version > 1,
        ).order_by(e.aggregate_version))
    }
    items = []
    for intent in intents:
        progress = latest.get(intent.operation_id)
        items.append(SourcePushView(
            operation_id=intent.operation_id,
            command_id=intent.command_id,
            project_id=project_id,
            repository_id=intent.source.source_id,
            source_id=intent.source.source_id,
            trigger=intent.trigger,
            source_branch=intent.source_branch,
            remote_branch=intent.remote_branch,
            repository_url=intent.repository_url,
            credential_id=intent.credential_id,
            force_with_lease=intent.force_with_lease,
            accepted_at=intent.accepted_at,
            state=progress.state if progress else "accepted",
            code=progress.code if progress else "source_push_awaiting_executor",
            pushed_commit=progress.pushed_commit if progress else None,
            detail=progress.detail if progress else None,
            finished_at=progress.finished_at if progress else None,
        ))
    return tuple(items)


def list_git_source_pushes(
    engine, actor, project_id: str, repository_id: str | None = None, *, limit: int = 30,
) -> SourcePushListView:
    with UnitOfWork(engine) as uow:
        validate_actor(actor)
        authorize_current(uow, actor, AuthoritativeResource(project_id, "project", project_id), "resource.read")
        if repository_id is not None and read_repository_row(uow.connection, project_id, repository_id) is None:
            raise TaskBoundaryError("repository_not_found", status_code=404)
        return SourcePushListView(items=read_push_views(
            uow.connection, project_id, repository_id=repository_id, limit=min(max(1, limit), 100),
        ))


def _lock_push_events(connection, operation_id: str):
    connection.execute(select(func.pg_advisory_xact_lock(func.hashtext(operation_id))))
    e = event_log.c
    return connection.execute(select(e.aggregate_version, e.event_type, e.payload).where(
        e.aggregate_kind == PUSH_AGGREGATE_KIND, e.aggregate_id == operation_id,
    ).order_by(e.aggregate_version)).all()


def _record_push_progress(connection, intent, latest, state, code, detail=None) -> dict:
    if latest.event_type == PUSH_FINISHED_EVENT:
        saved = _PushProgressPayload.model_validate(latest.payload)
        return saved.model_dump(include={"operation_id", "state", "code", "pushed_commit"})
    event_type = {"running": PUSH_STARTED_EVENT, "unknown": PUSH_UNKNOWN_EVENT}.get(state, PUSH_FINISHED_EVENT)
    finished = event_type == PUSH_FINISHED_EVENT
    progress = _PushProgressPayload(
        operation_id=intent.operation_id,
        state=state if finished else "accepted",
        code=code,
        pushed_commit=intent.source_commit if state == "pushed" else None,
        detail=detail,
        finished_at=_now_iso() if finished else None,
    )
    if event_type != latest.event_type:
        append_event(
            connection,
            command_id=intent.command_id,
            project_id=intent.project_id,
            aggregate_kind=PUSH_AGGREGATE_KIND,
            aggregate_id=intent.operation_id,
            aggregate_version=latest.aggregate_version + 1,
            event_type=event_type,
            schema_version=GIT_SOURCE_PUSH_SCHEMA,
            payload=progress,
        )
    if state == "pushed":
        # 空白仓库首次推送成功后记住远端地址和凭据。
        r = repositories.c
        connection.execute(update(repositories).where(
            r.project_id == intent.project_id,
            r.repository_id == intent.source.source_id,
            r.repository_url.is_(None),
        ).values(repository_url=intent.repository_url, credential_id=intent.credential_id or r.credential_id))
    return {"operation_id": intent.operation_id, "state": state, "code": code, "pushed_commit": progress.pushed_commit}


def execute_source_push(runtime, operation_id: str) -> dict:
    """先登记推送开始；恢复时沿用原操作核对远端，绝不盲目重发推送。"""
    with UnitOfWork(runtime.engine) as uow:
        db = uow.connection
        events = _lock_push_events(db, operation_id)
        if not events or events[0].event_type != PUSH_ACCEPTED_EVENT:
            return {"operation_id": operation_id, "state": "failed", "code": "source_push_not_found"}
        intent = _PushIntentPayload.model_validate(events[0].payload)
        latest = events[-1]
        if latest.event_type == PUSH_FINISHED_EVENT:
            saved = _PushProgressPayload.model_validate(latest.payload)
            return saved.model_dump(include={"operation_id", "state", "code", "pushed_commit"})
        reconcile = latest.event_type != PUSH_ACCEPTED_EVENT
        try:
            actor = actor_for_command(uow, intent.auth_command_id)
            resource = AuthoritativeResource(intent.project_id, "project", intent.project_id)
            authorize_current(uow, actor, resource, "project.manage")
            authorize_current(uow, actor, resource, "resource.read")
            binding = db.scalar(select(workflow_bindings.c.request_digest).where(
                workflow_bindings.c.workflow_id == "engineering-" + operation_id,
            ))
            if binding != intent.execution_digest:
                raise TaskBoundaryError("git_push_request_digest_conflict")
            if intent.trigger == "auto_merge" and not reconcile:
                _, cfg = read_push_config_in_uow(db, intent.project_id, intent.source.source_id)
                if cfg is None or not cfg.auto_push_on_merge or cfg.command_id != intent.auth_command_id:
                    raise TaskBoundaryError("git_push_config_changed")
            credential = None
            if intent.credential_id is not None:
                credential = runtime.repositories.resolve_git_credential(intent.project_id, intent.credential_id)
        except (IdentityError, TaskBoundaryError) as error:
            if reconcile:
                return _record_push_progress(
                    db, intent, latest, "unknown", "git_push_result_unknown",
                    "无法核对远端分支，请检查项目权限和 Git 凭据。",
                )
            code = "git_push_not_authorized" if isinstance(error, IdentityError) else error.code
            return _record_push_progress(db, intent, latest, "failed", code)
        if not reconcile:
            _record_push_progress(db, intent, latest, "running", "git_push_running", "正在推送到远端仓库。")

    result = push_or_reconcile(runtime.registry, intent, credential, reconcile=reconcile)
    with UnitOfWork(runtime.engine) as uow:
        latest = _lock_push_events(uow.connection, operation_id)[-1]
        progress = _record_push_progress(uow.connection, intent, latest, *result)
        if (latest.event_type != PUSH_FINISHED_EVENT and progress["state"] == "pushed"
                and intent.project_destination and runtime.client is not None):
            from modules.releases.requests import resume_after_push_in_uow

            resume_after_push_in_uow(
                uow,
                runtime.client,
                project_id=intent.project_id,
                source_id=intent.source.source_id,
                source_commit=intent.source_commit,
                target_branch=intent.source_branch,
                attempt_id=intent.attempt_id,
            )
        return progress
