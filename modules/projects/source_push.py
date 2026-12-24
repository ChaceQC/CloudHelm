"""将 Hub 托管裸仓库的分支推送回远端 Git 仓库（支持手动推送与合并后自动推送）。"""

from __future__ import annotations

from datetime import UTC, datetime
import os
from pathlib import Path
import re
import shutil
import subprocess
from uuid import uuid4

import rfc8785
from sqlalchemy import select, update

from database.commands import lock_and_get, save_result
from database.readiness import assert_schema_ready
from database.uow import UnitOfWork, require_transaction
from modules.collaboration.errors import TaskBoundaryError
from modules.identity.actors import AuthoritativeResource, actor_for_command, validate_actor
from modules.identity.authorization import authorize_current
from modules.projects.source_credentials import check_git_credential_in_uow
from modules.projects.source_tables import project_git_sources
from modules.projects.tables import projects
from modules.sync.events import append_event
from modules.sync.tables import event_log
from modules.workspaces.git_objects import managed_repository_slot
from modules.workspaces.git_url_import import _prepare_git_auth_env
from modules.workspaces.safe_paths import PrivateRoot, exists_at
from packages.contracts.p0.decision_common import Contract, Identifier
from packages.contracts.p0.identity_contracts import CommandEnvelope, CommandIntent, request_digest
from packages.contracts.p1.source_requests import (
    GitPushConfigView,
    PushGitSourceRequest,
    SourcePushCommandResult,
    SourcePushHttpResult,
    SourcePushListView,
    SourcePushView,
    UpdateGitPushConfigRequest,
)
from packages.contracts.p1.workspace_git import RegisteredGitSource, content_digest

GIT_SOURCE_PUSH_SCHEMA = "p1-source-git-push-r1"
GIT_PUSH_CONFIG_SCHEMA = "p1-source-git-push-config-r1"
PUSH_AGGREGATE_KIND = "git_push"
PUSH_CONFIG_AGGREGATE_KIND = "git_push_config"
PUSH_ACCEPTED_EVENT = "project.source_push_accepted"
PUSH_FINISHED_EVENT = "project.source_push_finished"
PUSH_CONFIG_EVENT = "project.source_push_config_updated"
MAX_REVISION = 9007199254740991

_URL_CREDS_RE = re.compile(r"(https?://)([^/@\s]+)@")
_SECRET_TOKEN_RE = re.compile(r"(gh[pousr]_[A-Za-z0-9_]{8,}|github_pat_[A-Za-z0-9_]{8,}|glpat-[A-Za-z0-9_-]{8,}|Bearer\s+[A-Za-z0-9._~+/=-]{8,})")


class _PushIntentPayload(Contract):
    operation_id: Identifier
    command_id: Identifier
    auth_command_id: Identifier
    project_id: Identifier
    source: RegisteredGitSource
    trigger: str = "manual"
    source_branch: str
    remote_branch: str
    repository_url: str
    credential_id: Identifier | None = None
    force_with_lease: bool = False
    accepted_at: str


class _PushFinishedPayload(Contract):
    operation_id: Identifier
    state: str
    code: Identifier
    pushed_commit: str | None = None
    detail: str | None = None
    finished_at: str


class _PushConfigPayload(Contract):
    command_id: Identifier
    project_id: Identifier
    auto_push_on_merge: bool = False
    repository_url: str | None = None
    remote_branch: str | None = None
    credential_id: Identifier | None = None
    updated_at: str


def _now_iso() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _short_branch(ref: str) -> str:
    return ref.removeprefix("refs/heads/")


def _sanitize_git_stderr(raw: str) -> str:
    cleaned = _URL_CREDS_RE.sub(r"\1***@", raw or "")
    cleaned = _SECRET_TOKEN_RE.sub("[REDACTED]", cleaned)
    lines = [line.strip() for line in cleaned.splitlines() if line.strip()]
    joined = " | ".join(lines[-4:])
    return joined[:320] if joined else ""


def _classify_push_error(stderr: str) -> str:
    lower = (stderr or "").lower()
    if any(m in lower for m in (
        "non-fast-forward", "fetch first", "stale info", "updates were rejected", "cannot lock ref",
    )):
        return "git_push_non_fast_forward"
    if any(m in lower for m in (
        "authentication failed", "permission denied", "could not read username",
        "403", "401", "invalid username or password", "write access to repository not granted",
        "host key verification failed", "publickey",
    )):
        return "git_push_auth_failed"
    if any(m in lower for m in (
        "could not resolve host", "failed to connect", "timed out", "connection reset",
        "network is unreachable", "proxy", "gnutls", "openssl", "ssl", "tls",
    )):
        return "git_push_network_failed"
    return "git_push_failed"


def _latest_push_config_row(connection, project_id: str):
    e = event_log.c
    return connection.execute(
        select(e.aggregate_version, e.payload)
        .where(
            e.project_id == project_id,
            e.aggregate_kind == PUSH_CONFIG_AGGREGATE_KIND,
            e.aggregate_id == project_id,
            e.event_type == PUSH_CONFIG_EVENT,
        )
        .order_by(e.aggregate_version.desc())
        .limit(1)
    ).mappings().one_or_none()


def read_push_config_in_uow(connection, project_id: str) -> tuple[int, _PushConfigPayload | None]:
    row = _latest_push_config_row(connection, project_id)
    if row is None:
        return 0, None
    return int(row["aggregate_version"]), _PushConfigPayload.model_validate(row["payload"])


def get_git_push_config(engine, actor, project_id: str) -> GitPushConfigView:
    with UnitOfWork(engine) as uow:
        validate_actor(actor)
        authorize_current(uow, actor, AuthoritativeResource(project_id, "project", project_id), "resource.read")
        project = uow.connection.execute(
            select(projects.c.revision).where(projects.c.project_id == project_id)
        ).mappings().one_or_none()
        if project is None:
            raise TaskBoundaryError("project_not_found", status_code=404)
        stored = uow.connection.execute(
            select(project_git_sources).where(project_git_sources.c.project_id == project_id)
        ).mappings().one_or_none()
        _, cfg = read_push_config_in_uow(uow.connection, project_id)
        default_branch = None
        if stored is not None:
            src = RegisteredGitSource.model_validate(stored["source_json"])
            default_branch = _short_branch(src.target_branch)
        if cfg is None:
            return GitPushConfigView(
                project_id=project_id,
                project_revision=int(project["revision"]),
                auto_push_on_merge=False,
                repository_url=stored["repository_url"] if stored else None,
                remote_branch=default_branch,
                credential_id=stored["credential_id"] if stored else None,
                updated_at=None,
            )
        return GitPushConfigView(
            command_id=cfg.command_id,
            project_id=project_id,
            project_revision=int(project["revision"]),
            auto_push_on_merge=cfg.auto_push_on_merge,
            repository_url=cfg.repository_url or (stored["repository_url"] if stored else None),
            remote_branch=cfg.remote_branch or default_branch,
            credential_id=cfg.credential_id if cfg.credential_id is not None else (stored["credential_id"] if stored else None),
            updated_at=cfg.updated_at,
        )


def update_git_push_config(
    engine, actor, project_id: str, request: UpdateGitPushConfigRequest, *, idempotency_key: str,
) -> GitPushConfigView:
    from modules.projects.source_commands import current_project_access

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
        envelope = CommandEnvelope(
            **intent.model_dump(),
            command_id=uuid4().hex,
            idempotency_key=idempotency_key,
            request_digest=request_digest(intent, request),
        )
        existing = lock_and_get(uow.connection, envelope)
        if existing is not None:
            return GitPushConfigView.model_validate(existing.result)
        if project["revision"] != request.expected_project_revision:
            raise TaskBoundaryError("resource_revision_conflict", status_code=409)
        if project["revision"] >= MAX_REVISION:
            raise TaskBoundaryError("revision_limit_reached", status_code=409)
        stored = uow.connection.execute(
            select(project_git_sources).where(project_git_sources.c.project_id == project_id)
        ).mappings().one_or_none()
        if stored is None:
            raise TaskBoundaryError("project_source_not_registered", status_code=409)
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
        src = RegisteredGitSource.model_validate(stored["source_json"])
        remote_branch = request.remote_branch or _short_branch(src.target_branch)
        new_revision = int(project["revision"]) + 1
        uow.connection.execute(
            update(projects)
            .where(projects.c.project_id == project_id, projects.c.revision == project["revision"])
            .values(revision=new_revision)
        )
        prev_ver, _ = read_push_config_in_uow(uow.connection, project_id)
        now_iso = _now_iso()
        payload = _PushConfigPayload(
            command_id=envelope.command_id,
            project_id=project_id,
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
            aggregate_id=project_id,
            aggregate_version=prev_ver + 1,
            event_type=PUSH_CONFIG_EVENT,
            schema_version=GIT_PUSH_CONFIG_SCHEMA,
            payload=payload,
        )
        view = GitPushConfigView(
            command_id=envelope.command_id,
            project_id=project_id,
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
    request: PushGitSourceRequest,
    *,
    idempotency_key: str,
    enqueue_operation=None,
) -> SourcePushHttpResult:
    from modules.projects.source_commands import current_project_access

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
    envelope = CommandEnvelope(
        **intent.model_dump(),
        command_id=uuid4().hex,
        idempotency_key=idempotency_key,
        request_digest=request_digest(intent, request),
    )
    existing = lock_and_get(uow.connection, envelope)
    if existing is not None:
        return SourcePushHttpResult(
            status_code=existing.status_code,
            body=SourcePushCommandResult.model_validate(existing.result),
        )
    stored = uow.connection.execute(
        select(project_git_sources).where(project_git_sources.c.project_id == project_id)
    ).mappings().one_or_none()
    _, saved_cfg = read_push_config_in_uow(uow.connection, project_id)

    source = RegisteredGitSource.model_validate(stored["source_json"]) if stored is not None else None
    repository_url = (
        request.repository_url
        or (saved_cfg.repository_url if saved_cfg else None)
        or (stored["repository_url"] if stored else None)
    )
    credential_id = (
        request.credential_id
        if request.credential_id is not None
        else (
            saved_cfg.credential_id
            if saved_cfg and saved_cfg.credential_id is not None
            else (stored["credential_id"] if stored else None)
        )
    )
    source_branch = (request.source_branch or source.target_branch) if source is not None else None
    remote_branch = (
        request.remote_branch
        or (saved_cfg.remote_branch if saved_cfg and saved_cfg.remote_branch else None)
        or (_short_branch(source_branch) if source_branch else None)
    )

    code = None
    if project["revision"] != request.expected_project_revision:
        code = "resource_revision_conflict"
    elif project["revision"] >= MAX_REVISION:
        code = "revision_limit_reached"
    elif stored is None or source is None or source_branch is None or remote_branch is None:
        code = "project_source_not_registered"
    elif not repository_url:
        code = "project_source_remote_unconfigured"
    elif credential_id is not None:
        code = check_git_credential_in_uow(
            uow.connection, project_id, credential_id, repository_url=repository_url,
        )

    if code is not None:
        result = SourcePushCommandResult(
            command_id=envelope.command_id,
            project_id=project_id,
            project_revision=int(project["revision"]),
            outcome="rejected",
            code=code,
        )
        status = 409
    else:
        assert source is not None and source_branch is not None and remote_branch is not None and repository_url is not None
        new_revision = int(project["revision"]) + 1
        operation_id = "source-push-" + envelope.command_id
        uow.connection.execute(
            update(projects)
            .where(projects.c.project_id == project_id, projects.c.revision == project["revision"])
            .values(revision=new_revision)
        )
        payload = _PushIntentPayload(
            operation_id=operation_id,
            command_id=envelope.command_id,
            auth_command_id=envelope.command_id,
            project_id=project_id,
            source=source,
            trigger="manual",
            source_branch=source_branch,
            remote_branch=remote_branch,
            repository_url=repository_url,
            credential_id=credential_id,
            force_with_lease=bool(request.force_with_lease),
            accepted_at=_now_iso(),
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
            envelope.request_digest,
        )
    return SourcePushHttpResult(status_code=status, body=result)


def enqueue_auto_push_after_merge_in_uow(
    uow: UnitOfWork,
    client,
    *,
    project_id: str,
    source: RegisteredGitSource,
    attempt_id: str,
    merge_command_id: str,
) -> str | None:
    """若项目开启了“合并后自动推送”，在合并落库同一事务内排入受控推送任务。"""
    require_transaction(uow.connection)
    if client is None:
        return None
    _, cfg = read_push_config_in_uow(uow.connection, project_id)
    if cfg is None or not cfg.auto_push_on_merge:
        return None
    stored = uow.connection.execute(
        select(project_git_sources).where(project_git_sources.c.project_id == project_id)
    ).mappings().one_or_none()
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
    e = event_log.c
    already = uow.connection.scalar(
        select(e.event_id).where(
            e.project_id == project_id,
            e.aggregate_kind == PUSH_AGGREGATE_KIND,
            e.aggregate_id == operation_id,
            e.aggregate_version == 1,
        )
    )
    if already is not None:
        return operation_id
    new_revision = int(project["revision"]) + 1
    uow.connection.execute(
        update(projects)
        .where(projects.c.project_id == project_id, projects.c.revision == project["revision"])
        .values(revision=new_revision)
    )
    payload = _PushIntentPayload(
        operation_id=operation_id,
        command_id=merge_command_id,
        auth_command_id=cfg.command_id,
        project_id=project_id,
        source=stored_source,
        trigger="auto_merge",
        source_branch=source.target_branch,
        remote_branch=remote_branch,
        repository_url=repository_url,
        credential_id=credential_id,
        force_with_lease=False,
        accepted_at=_now_iso(),
    )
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
    digest = content_digest(rfc8785.dumps(payload.model_dump(mode="json")))
    from modules.workflow.engineering_enqueuers import engineering_enqueuer

    enqueue = engineering_enqueuer(client, "project")
    enqueue(uow, operation_id, merge_command_id, project_id, new_revision, digest)
    return operation_id


def list_git_source_pushes(engine, actor, project_id: str, *, limit: int = 30) -> SourcePushListView:
    with UnitOfWork(engine) as uow:
        validate_actor(actor)
        authorize_current(uow, actor, AuthoritativeResource(project_id, "project", project_id), "resource.read")
        e = event_log.c
        rows = uow.connection.execute(
            select(e.aggregate_id, e.aggregate_version, e.event_type, e.payload, e.created_at)
            .where(e.project_id == project_id, e.aggregate_kind == PUSH_AGGREGATE_KIND)
            .order_by(e.created_at.desc(), e.aggregate_version.desc())
            .limit(min(max(1, limit), 100) * 2)
        ).mappings().all()
        accepted: dict[str, _PushIntentPayload] = {}
        finished: dict[str, _PushFinishedPayload] = {}
        order: list[str] = []
        for row in rows:
            op_id = row["aggregate_id"]
            if row["event_type"] == PUSH_ACCEPTED_EVENT and op_id not in accepted:
                accepted[op_id] = _PushIntentPayload.model_validate(row["payload"])
                order.append(op_id)
            elif row["event_type"] == PUSH_FINISHED_EVENT and op_id not in finished:
                finished[op_id] = _PushFinishedPayload.model_validate(row["payload"])
        items: list[SourcePushView] = []
        for op_id in order[: min(max(1, limit), 100)]:
            intent = accepted[op_id]
            done = finished.get(op_id)
            items.append(SourcePushView(
                operation_id=intent.operation_id,
                command_id=intent.command_id,
                project_id=intent.project_id,
                source_id=intent.source.source_id,
                trigger="auto_merge" if intent.trigger == "auto_merge" else "manual",
                source_branch=intent.source_branch,
                remote_branch=intent.remote_branch,
                repository_url=intent.repository_url,
                credential_id=intent.credential_id,
                force_with_lease=intent.force_with_lease,
                state=done.state if done else "accepted",
                code=done.code if done else "source_push_awaiting_executor",
                pushed_commit=done.pushed_commit if done else None,
                detail=done.detail if done else None,
                accepted_at=intent.accepted_at,
                finished_at=done.finished_at if done else None,
            ))
        return SourcePushListView(items=tuple(items))


def _record_push_finished(
    engine,
    intent: _PushIntentPayload,
    *,
    state: str,
    code: str,
    pushed_commit: str | None = None,
    detail: str | None = None,
) -> dict:
    done = _PushFinishedPayload(
        operation_id=intent.operation_id,
        state=state,
        code=code,
        pushed_commit=pushed_commit,
        detail=(detail[:320] if detail else None),
        finished_at=_now_iso(),
    )
    with UnitOfWork(engine) as uow:
        e = event_log.c
        existing = uow.connection.scalar(
            select(e.event_id).where(
                e.project_id == intent.project_id,
                e.aggregate_kind == PUSH_AGGREGATE_KIND,
                e.aggregate_id == intent.operation_id,
                e.aggregate_version == 2,
            )
        )
        if existing is None:
            append_event(
                uow.connection,
                command_id=intent.command_id,
                project_id=intent.project_id,
                aggregate_kind=PUSH_AGGREGATE_KIND,
                aggregate_id=intent.operation_id,
                aggregate_version=2,
                event_type=PUSH_FINISHED_EVENT,
                schema_version=GIT_SOURCE_PUSH_SCHEMA,
                payload=done,
            )
            if state == "pushed":
                # 首次从空白仓库推送成功后，记住远端地址和凭据，方便后续一键拉取与推送。
                stored = uow.connection.execute(
                    select(project_git_sources.c.repository_url, project_git_sources.c.credential_id)
                    .where(project_git_sources.c.project_id == intent.project_id)
                ).mappings().one_or_none()
                if stored is not None and not stored["repository_url"]:
                    uow.connection.execute(
                        update(project_git_sources)
                        .where(project_git_sources.c.project_id == intent.project_id)
                        .values(
                            repository_url=intent.repository_url,
                            credential_id=intent.credential_id or stored["credential_id"],
                        )
                    )
    return {
        "operation_id": intent.operation_id,
        "state": state,
        "code": code,
        "pushed_commit": pushed_commit,
    }


def _run_controlled_git(args: list[str], *, cwd: Path, credential=None, timeout: int = 120) -> subprocess.CompletedProcess[str]:
    git_bin = shutil.which("git")
    if not git_bin:
        raise RuntimeError("git_binary_unavailable")
    env = {
        "PATH": "/usr/bin:/bin",
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "HOME": "/nonexistent",
        "XDG_CONFIG_HOME": "/nonexistent",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_SYSTEM": "/dev/null",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_ATTR_NOSYSTEM": "1",
        "GIT_NO_REPLACE_OBJECTS": "1",
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_ASKPASS": "/bin/false",
        "GIT_ALLOW_PROTOCOL": "https:http:ssh",
    }
    explicit_proxy = os.environ.get("CLOUDHELM_GIT_PROXY", "").strip()
    if explicit_proxy and not any(ch in explicit_proxy for ch in ("\r", "\n", "\x00")):
        env["HTTP_PROXY"] = explicit_proxy
        env["HTTPS_PROXY"] = explicit_proxy
        env["http_proxy"] = explicit_proxy
        env["https_proxy"] = explicit_proxy
    else:
        for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
            value = os.environ.get(key, "").strip()
            if value and not any(ch in value for ch in ("\r", "\n", "\x00")):
                env[key] = value
    no_proxy = (
        os.environ.get("CLOUDHELM_GIT_NO_PROXY", "").strip()
        or os.environ.get("NO_PROXY", "").strip()
        or os.environ.get("no_proxy", "").strip()
        or "127.0.0.1,localhost"
    )
    if not any(ch in no_proxy for ch in ("\r", "\n", "\x00")):
        env["NO_PROXY"] = no_proxy
        env["no_proxy"] = no_proxy
    tmp_dir: Path | None = None
    try:
        if credential is not None:
            tmp_dir = _prepare_git_auth_env(env, credential)
        return subprocess.run(
            [git_bin, "-c", "core.hooksPath=/dev/null", "-c", "core.symlinks=false",
             "-c", "credential.helper=", *args],
            cwd=cwd, env=env, stdin=subprocess.DEVNULL, umask=0o077,
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=timeout, check=False,
        )
    finally:
        if tmp_dir is not None:
            shutil.rmtree(tmp_dir, ignore_errors=True)


def execute_source_push(runtime, operation_id: str) -> dict:
    """在 Hub Worker 侧执行受控 git push，凭据仅在 Worker 内存解密并立即销毁。"""
    with UnitOfWork(runtime.control_engine) as uow:
        e = event_log.c
        rows = uow.connection.execute(
            select(e.aggregate_version, e.event_type, e.payload)
            .where(e.aggregate_kind == PUSH_AGGREGATE_KIND, e.aggregate_id == operation_id)
            .order_by(e.aggregate_version.asc())
        ).mappings().all()
        accepted_row = next((r for r in rows if r["event_type"] == PUSH_ACCEPTED_EVENT), None)
        if accepted_row is None:
            return {"operation_id": operation_id, "state": "failed", "code": "source_push_not_found"}
        intent = _PushIntentPayload.model_validate(accepted_row["payload"])
        finished_row = next((r for r in rows if r["event_type"] == PUSH_FINISHED_EVENT), None)
        if finished_row is not None:
            done = _PushFinishedPayload.model_validate(finished_row["payload"])
            return {
                "operation_id": operation_id,
                "state": done.state,
                "code": done.code,
                "pushed_commit": done.pushed_commit,
            }
        try:
            actor = actor_for_command(uow, intent.auth_command_id)
            resource = AuthoritativeResource(intent.project_id, "project", intent.project_id)
            authorize_current(uow, actor, resource, "project.manage")
            authorize_current(uow, actor, resource, "resource.read")
        except Exception:
            return _record_push_finished(
                runtime.engine, intent, state="failed", code="git_push_not_authorized",
                detail="授权用户已失效或不再具备项目管理权限。",
            )

    credential = None
    if intent.credential_id is not None:
        try:
            credential = runtime.sources.resolve_git_credential(intent.project_id, intent.credential_id)
        except Exception as exc:
            code = getattr(exc, "code", None)
            return _record_push_finished(
                runtime.engine, intent, state="failed",
                code=code if isinstance(code, str) and code else "git_credential_unavailable",
                detail="无法加载或解密所选 Git 访问凭据，请检查凭据是否已撤销。",
            )

    with runtime.registry.admit(0) as storage:
        slot = managed_repository_slot(intent.source)
        root = PrivateRoot(storage.git_root)
        try:
            with root.exclusive() as root_fd:
                if not exists_at(root_fd, slot):
                    return _record_push_finished(
                        runtime.engine, intent, state="failed", code="source_import_repository_missing",
                        detail="托管 Git 仓库不存在，请先导入源码。",
                    )
                repo_path = Path(storage.git_root) / slot
                rev = _run_controlled_git(
                    ["rev-parse", "--verify", f"{intent.source_branch}^{{commit}}"],
                    cwd=repo_path, timeout=30,
                )
                if rev.returncode != 0:
                    return _record_push_finished(
                        runtime.engine, intent, state="failed", code="git_push_branch_missing",
                        detail=f"托管仓库中找不到分支 {intent.source_branch}。",
                    )
                commit = rev.stdout.strip()
                remote_ref = (
                    intent.remote_branch
                    if intent.remote_branch.startswith("refs/")
                    else f"refs/heads/{intent.remote_branch}"
                )
                push_args = ["push"]
                if intent.force_with_lease:
                    push_args.append("--force-with-lease")
                push_args.extend(["--", intent.repository_url, f"{commit}:{remote_ref}"])
                try:
                    pushed = _run_controlled_git(push_args, cwd=repo_path, credential=credential, timeout=120)
                except subprocess.TimeoutExpired:
                    return _record_push_finished(
                        runtime.engine, intent, state="failed", code="git_push_timeout",
                        detail="推送远端仓库超时（超过 120 秒），请检查网络或代理配置。",
                    )
        finally:
            root.close()

    if pushed.returncode != 0:
        detail = _sanitize_git_stderr(pushed.stderr or pushed.stdout)
        return _record_push_finished(
            runtime.engine, intent, state="failed", code=_classify_push_error(detail), detail=detail,
        )
    return _record_push_finished(
        runtime.engine, intent, state="pushed", code="source_push_succeeded", pushed_commit=commit,
    )
