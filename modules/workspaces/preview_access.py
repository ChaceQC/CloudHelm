"""当前预览授权、一次性事务兑换、无锁只读验权与主动撤销失效通知。"""

from __future__ import annotations

import hashlib
import json
import secrets
import threading
import time
from datetime import datetime, timedelta
from typing import Callable
from uuid import uuid4

from pydantic import SecretStr
from sqlalchemy import event, func, insert, select, update

from database.commands import lock_and_get, save_result
from database.readiness import assert_schema_ready
from database.uow import UnitOfWork
from modules.collaboration.command_support import lock_task_access
from modules.collaboration.facts import read_declaration
from modules.collaboration.guards import check_task_revisions, read_task, task_resource
from modules.collaboration.records import reference_key
from modules.identity.actors import (
    AuthoritativeResource, RecordedCommandActor, actor_for_command, check_recorded_scope, validate_actor,
)
from modules.identity.authorization import _current_role, authorize_current
from modules.identity.errors import IdentityError
from modules.identity.locking import check_request_session
from modules.identity.policy import POLICY_REVISION
from modules.identity.tables import device_sessions, project_policies, users
from modules.integration.candidates import _current_input, _read, _ref
from modules.integration.human_test_records import now_utc, read_session, save_session
from modules.integration.human_test_tables import human_test_sessions
from modules.projects.tables import projects
from modules.sync.events import append_event
from modules.workspaces.operations import WorkspaceError, read_workspace_row
from modules.workspaces.preview_access_tables import preview_authorizations, preview_environments
from modules.workspaces.preview_timing import PreviewClock, preview_clock
from packages.contracts.p0.decision_common import Contract, Identifier
from packages.contracts.p0.identity_contracts import CommandEnvelope, CommandIntent, request_digest
from packages.contracts.p0.preview_contracts import (
    PreviewBinding, PreviewProxyClosure, PreviewRevocation, REVOKE_TIMEOUT_MS, check_client_route, revocation_status,
)
from packages.contracts.p2.human_tests import HumanTestSession
from packages.contracts.p2.preview_environments import PreviewRevocationResult
from packages.contracts.p2.previews import (
    PreviewAccessRequest, PreviewAuthenticated, PreviewAuthorizationRecord, PreviewEnvironmentRecord,
    PreviewIssueResult, PreviewLocalClosure, PreviewRedeemResult, is_local_dev_host, normalize_preview_origin,
)

ACTIVITY_THROTTLE_SECONDS = 30.0
_AFTER_COMMIT_KEY = "_cloudhelm_preview_after_commit"
_HOOK_LOCK = threading.Lock()
_AUTH_INVALIDATION_HOOKS: list[Callable[[str], None]] = []
_ENV_INVALIDATION_HOOKS: list[Callable[[str], None]] = []


def _on_connection_commit(conn) -> None:
    callbacks = conn.info.pop(_AFTER_COMMIT_KEY, None)
    if not callbacks:
        return
    for callback in callbacks:
        try:
            callback()
        except Exception:
            pass


def _on_connection_rollback(conn) -> None:
    conn.info.pop(_AFTER_COMMIT_KEY, None)


def schedule_after_commit(connection, callback: Callable[[], None]) -> None:
    """在当前数据库事务真正提交后执行进程内回调；若事务回滚则自动丢弃。"""
    engine = connection.engine
    if not event.contains(engine, "commit", _on_connection_commit):
        event.listen(engine, "commit", _on_connection_commit)
    if not event.contains(engine, "rollback", _on_connection_rollback):
        event.listen(engine, "rollback", _on_connection_rollback)
    connection.info.setdefault(_AFTER_COMMIT_KEY, []).append(callback)


def _register_global_hooks(
    *,
    on_authorization: Callable[[str], None] | None = None,
    on_environment: Callable[[str], None] | None = None,
) -> None:
    with _HOOK_LOCK:
        if on_authorization is not None and on_authorization not in _AUTH_INVALIDATION_HOOKS:
            _AUTH_INVALIDATION_HOOKS.append(on_authorization)
        if on_environment is not None and on_environment not in _ENV_INVALIDATION_HOOKS:
            _ENV_INVALIDATION_HOOKS.append(on_environment)


def _notify_authorization_hooks(
    authorization_id: str, extra: tuple[Callable[[str], None], ...] = (),
) -> None:
    with _HOOK_LOCK:
        hooks = list(_AUTH_INVALIDATION_HOOKS)
    for hook in extra:
        if hook not in hooks:
            hooks.append(hook)
    for hook in hooks:
        try:
            hook(authorization_id)
        except Exception:
            pass


def _notify_environment_hooks(
    environment_id: str, extra: tuple[Callable[[str], None], ...] = (),
) -> None:
    with _HOOK_LOCK:
        hooks = list(_ENV_INVALIDATION_HOOKS)
    for hook in extra:
        if hook not in hooks:
            hooks.append(hook)
    for hook in hooks:
        try:
            hook(environment_id)
        except Exception:
            pass


class _Issue(Contract):
    environment_id: Identifier
    source_origin: str
    request: PreviewAccessRequest


class _Revoke(Contract):
    authorization_id: Identifier


def _now(connection):
    return connection.scalar(select(func.clock_timestamp()))


def _secret_digest(value: SecretStr):
    return hashlib.sha256(value.get_secret_value().encode("utf-8")).hexdigest()


def _environment(connection, environment_id, *, lock=False):
    query = select(preview_environments).where(preview_environments.c.environment_id == environment_id)
    if lock:
        query = query.with_for_update()
    row = connection.execute(query).mappings().one_or_none()
    if row is None:
        raise WorkspaceError("preview_environment_not_found", status_code=404)
    return PreviewEnvironmentRecord.model_validate(row["record_json"])


def _authorization(connection, authorization_id, *, lock=False):
    query = select(preview_authorizations).where(preview_authorizations.c.authorization_id == authorization_id)
    if lock:
        query = query.with_for_update()
    row = connection.execute(query).mappings().one_or_none()
    if row is None:
        raise WorkspaceError("preview_authorization_not_found", status_code=404)
    return row, PreviewAuthorizationRecord.model_validate(row["record_json"])


def _save(connection, record, **columns):
    connection.execute(update(preview_authorizations).where(
        preview_authorizations.c.authorization_id == record.binding.authorization_id,
    ).values(state=record.state, record_json=record.model_dump(mode="json"), **columns))


def _request_revocation(record, at, clock: PreviewClock):
    # 在事务提交前采样单调时钟，确保将提交耗时一并计入撤销窗口。
    started = clock.sample()
    revocation = PreviewRevocation(binding=record.binding,
        revoke_revision=record.binding.authorization_revision + 1,
        requested_at=at, deadline_at=at + timedelta(milliseconds=REVOKE_TIMEOUT_MS),
        hub_clock_epoch=clock.epoch, observed_hub_clock_epoch=clock.epoch, elapsed_upper_ms=0,
        timing_evidence_current=started is not None, required_proxies=record.required_proxies)
    return record.model_copy(update={"state": "revoking", "revocation": revocation,
        "revocation_started_boottime_ns": started})


def revoke_environment_in_uow(uow, environment_id, now=None, *, clock: PreviewClock = preview_clock):
    """在当前事务中撤销环境名下全部活动授权，并在提交后立即通知本进程代理失效。"""
    _environment(uow.connection, environment_id, lock=True)
    rows = uow.connection.execute(select(preview_authorizations).where(
        preview_authorizations.c.environment_id == environment_id,
        preview_authorizations.c.state.in_(("active", "revoking")),
    ).order_by(preview_authorizations.c.authorization_id).with_for_update()).mappings().all()
    at = _now(uow.connection) if now is None else now
    records = []
    for row in rows:
        record = PreviewAuthorizationRecord.model_validate(row["record_json"])
        if record.state == "active":
            record = _request_revocation(record, at, clock)
            _save(uow.connection, record)
        records.append(record)
    auth_ids = tuple(item.binding.authorization_id for item in records)

    def _after_commit():
        _notify_environment_hooks(environment_id)
        for auth_id in auth_ids:
            _notify_authorization_hooks(auth_id)

    schedule_after_commit(uow.connection, _after_commit)
    return tuple(records)


def _binding(environment, authorization_id, subject_id):
    return PreviewBinding(
        authorization_id=authorization_id, authorization_revision=1, subject_id=subject_id,
        project_id=environment.project_id, environment_ref=environment.environment_ref,
        policy_ref=environment.policy_ref, purpose=environment.purpose, workspace_id=environment.workspace_id,
        candidate_ref=environment.candidate_ref, input_set_ref=environment.input_set_ref,
        artifact_ref=environment.artifact_ref, human_test_session_id=environment.human_test_session_id,
        test_round=environment.test_round,
    )


def require_preview_device(actor):
    if actor.principal.kind != "human" or actor.authentication_source != "device_session":
        raise WorkspaceError("preview_human_required", status_code=403)


def _check_actor_permission_readonly(
    uow: UnitOfWork, actor, resource: AuthoritativeResource, action: str,
) -> None:
    """纯只读无锁权限核验：不使用 FOR UPDATE，不写审计记录。"""
    validate_actor(actor)
    principal = actor.principal
    if principal.kind != "human":
        raise IdentityError("permission_denied")
    user_id = principal.subject_id
    status = uow.connection.scalar(select(users.c.status).where(users.c.user_id == user_id))
    if status != "active":
        raise IdentityError("identity_not_current")
    if isinstance(actor, RecordedCommandActor):
        check_recorded_scope(actor, resource)
    policy = uow.connection.execute(select(project_policies).where(
        project_policies.c.project_id == resource.project_id,
    )).mappings().one_or_none()
    if policy is None:
        raise IdentityError("permission_denied")
    if policy["policy_revision"] != POLICY_REVISION:
        raise IdentityError("policy_not_current")
    project = uow.connection.execute(select(projects).where(
        projects.c.project_id == resource.project_id,
    )).mappings().one_or_none()
    if project is None:
        raise IdentityError("permission_denied")
    _current_role(uow, user_id, project, action)
    check_request_session(uow, actor, lock=False)
    if isinstance(actor, RecordedCommandActor):
        session_row = uow.connection.execute(select(
            device_sessions.c.user_id, device_sessions.c.issued_at,
            device_sessions.c.expires_at, device_sessions.c.revoked_at,
        ).where(device_sessions.c.session_id == actor.audit_session_id)).mappings().one_or_none()
        if session_row is not None:
            now = _now(uow.connection)
            if (session_row["user_id"] != user_id
                    or session_row["revoked_at"] is not None
                    or not session_row["issued_at"] <= now < session_row["expires_at"]):
                raise IdentityError("authentication_failed")


def require_current_preview_access(uow, actor, task, environment, *, record=None, lock: bool = True):
    connection = uow.connection
    now = _now(connection)
    if (actor.principal.kind != "human" or environment.project_id != task["project_id"]
            or environment.task_id != task["task_id"] or environment.state != "ready"
            or now >= environment.expires_at
            or task["state"] not in ({"active", "completed"} if environment.purpose == "human_test" else {"active"})
            or task["cancel_requested_at"] is not None
            or task["ordinary_progress_closed"] and task["state"] != "completed"
            or task["input_status"] != "valid"):
        raise WorkspaceError("preview_access_denied", status_code=403)
    if environment.client_route is None:
        raise WorkspaceError("preview_route_unavailable")
    try:
        check_client_route(environment.client_route)
    except ValueError:
        raise WorkspaceError("preview_route_unavailable") from None
    if record is not None and (record.state != "active" or now >= record.expires_at
            or record.environment_revision != environment.revision
            or record.control_revision != task["control_revision"] and task["state"] != "completed"
            or record.input_validity_revision != task["input_validity_revision"]
            or record.binding != _binding(environment, record.binding.authorization_id, actor.principal.subject_id)):
        raise WorkspaceError("preview_access_denied", status_code=403)
    declaration = read_declaration(connection, task)
    policy = declaration.human_test_policy_ref if environment.purpose == "human_test" else declaration.resource_scope_ref
    if environment.policy_ref != policy:
        raise WorkspaceError("preview_policy_stale")
    if environment.purpose == "development":
        workspace = read_workspace_row(connection, environment.workspace_id, for_update=lock)
        if (workspace["project_id"], workspace["task_id"]) != (environment.project_id, environment.task_id):
            raise WorkspaceError("preview_workspace_stale")
        return now
    candidate = _read(connection, task, environment.candidate_id)
    candidate_ref = _ref("candidate", candidate.candidate_id, candidate.schema_revision, "integration", candidate)
    if (candidate_ref != environment.candidate_ref or candidate.source_input_set_ref != environment.input_set_ref
            or environment.artifact_ref not in candidate.input_set.references
            or task["control_revision"] != candidate.control_revision and task["state"] != "completed"
            or task["input_validity_revision"] != candidate.input_validity_revision
            or _current_input(connection, task) != reference_key(task["project_id"], candidate.source_input_set_ref)):
        raise WorkspaceError("preview_candidate_stale")
    if environment.purpose == "human_test":
        query = select(human_test_sessions).where(
            human_test_sessions.c.session_id == environment.human_test_session_id,
        )
        if lock:
            query = query.with_for_update()
        row = connection.execute(query).mappings().one_or_none()
        if row is None:
            raise WorkspaceError("preview_human_test_stale")
        session = HumanTestSession.model_validate(row["record_json"])
        latest = connection.scalar(select(human_test_sessions.c.session_id).where(
            human_test_sessions.c.task_id == task["task_id"],
        ).order_by(human_test_sessions.c.created_at.desc(), human_test_sessions.c.session_id.desc()).limit(1))
        if (latest != session.session_id or session.project_id != task["project_id"]
                or session.task_id != task["task_id"] or session.state not in {"preparing", "awaiting_human", "testing"}
                or session.tester != actor.principal or session.candidate_id != candidate.candidate_id
                or session.candidate_ref != environment.candidate_ref or session.source_input_set_ref != environment.input_set_ref
                or environment.artifact_ref not in session.artifact_refs or session.policy_ref != environment.policy_ref
                or session.environment_id not in {None, environment.environment_id}
                or session.expires_at is not None and now >= session.expires_at):
            raise WorkspaceError("preview_human_test_stale")
        session_resource = AuthoritativeResource(
            task["project_id"], "human_test_session", session.session_id,
            revision=session.revision, task_id=task["task_id"],
        )
        if lock:
            authorize_current(uow, actor, session_resource, "human_test.enter")
        else:
            _check_actor_permission_readonly(uow, actor, session_resource, "human_test.enter")
    return now


def _extract_entry_env_ids(target_origin: str) -> tuple[str, ...]:
    """从 <entry_name>--<env_id>.<domain> 形式的附加入口主机名提取候选 environment_id。"""
    try:
        _, host, _ = normalize_preview_origin(target_origin)
    except ValueError:
        return ()
    first_label = host.split(".", 1)[0]
    if "--" not in first_label:
        return ()
    candidates: list[str] = []
    _, _, right = first_label.partition("--")
    if right:
        candidates.append(right)
    _, _, tail = first_label.rpartition("--")
    if tail and tail not in candidates:
        candidates.append(tail)
    return tuple(candidates)


def _requires_external_tls(entry_origin: str | None) -> bool:
    if not entry_origin:
        return True
    try:
        scheme, host, _ = normalize_preview_origin(entry_origin)
    except ValueError:
        return True
    return not (scheme == "http" and is_local_dev_host(host))


class PreviewAccessApplication:
    def __init__(self, engine, control_engine, *, proxy_identity=None, clock: PreviewClock = preview_clock):
        self.engine, self.control_engine, self.proxy_identity = engine, control_engine, proxy_identity
        self.clock = clock
        self._auth_hooks: list[Callable[[str], None]] = []
        self._env_hooks: list[Callable[[str], None]] = []
        self._activity_lock = threading.Lock()
        self._activity_touched: dict[str, float] = {}
        self._activity_inflight: set[str] = set()

    def register_invalidation_hook(
        self,
        on_authorization: Callable[[str], None] | None = None,
        on_environment: Callable[[str], None] | None = None,
    ) -> None:
        if on_authorization is not None and on_authorization not in self._auth_hooks:
            self._auth_hooks.append(on_authorization)
        if on_environment is not None and on_environment not in self._env_hooks:
            self._env_hooks.append(on_environment)
        _register_global_hooks(on_authorization=on_authorization, on_environment=on_environment)

    def _schedule_human_activity_touch(self, session_id: str) -> None:
        now_mono = time.monotonic()
        with self._activity_lock:
            last = self._activity_touched.get(session_id)
            if last is not None and now_mono - last < ACTIVITY_THROTTLE_SECONDS:
                return
            if session_id in self._activity_inflight:
                return
            self._activity_touched[session_id] = now_mono
            self._activity_inflight.add(session_id)
            if len(self._activity_touched) > 1024:
                cutoff = now_mono - ACTIVITY_THROTTLE_SECONDS * 2
                stale = [key for key, ts in self._activity_touched.items() if ts < cutoff]
                for key in stale:
                    self._activity_touched.pop(key, None)

        def _worker():
            try:
                self._touch_human_activity(session_id)
            except Exception:
                pass
            finally:
                with self._activity_lock:
                    self._activity_inflight.discard(session_id)

        threading.Thread(target=_worker, name="preview-activity-touch", daemon=True).start()

    def _touch_human_activity(self, session_id: str) -> None:
        with UnitOfWork(self.engine) as uow:
            session = read_session(uow.connection, session_id, for_update=True)
            at = now_utc(uow.connection)
            if session.state not in {"awaiting_human", "testing"} or session.expires_at is None or at >= session.expires_at:
                return
            if (session.last_human_activity_at is not None
                    and (at - session.last_human_activity_at).total_seconds() < ACTIVITY_THROTTLE_SECONDS):
                return
            save_session(uow.connection, session, state="testing", last_human_activity_at=at, idle_warning_at=None)

    def environment_for_origin(self, target_origin: str) -> PreviewEnvironmentRecord:
        with UnitOfWork(self.control_engine) as uow:
            environment_id = uow.connection.scalar(select(preview_environments.c.environment_id).where(
                preview_environments.c.entry_origin == target_origin))
            if environment_id is not None:
                return _environment(uow.connection, environment_id)
            for candidate_env_id in _extract_entry_env_ids(target_origin):
                row = uow.connection.execute(select(preview_environments.c.record_json).where(
                    preview_environments.c.environment_id == candidate_env_id,
                )).mappings().one_or_none()
                if row is None:
                    continue
                env = PreviewEnvironmentRecord.model_validate(row["record_json"])
                if env.entry_for_origin(target_origin) is not None:
                    return env
            raise WorkspaceError("preview_environment_not_found", status_code=404)

    def issue(self, actor, environment_id, request: PreviewAccessRequest, key, source_origin):
        require_preview_device(actor)
        with UnitOfWork(self.engine) as uow:
            initial = _environment(uow.connection, environment_id)
            task, authorization = lock_task_access(uow, actor, initial.task_id, "resource.read")
            environment = _environment(uow.connection, environment_id, lock=True)
            resource = task_resource(task)
            intent = CommandIntent(request_schema_revision="p2-preview-issue-r1", caller=actor.principal,
                scope=resource.scope, target=resource.target_scope, action="resource.read",
                expected_resource_revision=request.expected_version)
            command = CommandEnvelope(**intent.model_dump(), command_id=uuid4().hex, idempotency_key=key,
                request_digest=request_digest(intent, _Issue(environment_id=environment_id,
                    source_origin=source_origin, request=request)))
            existing = lock_and_get(uow.connection, command)
            if existing is not None:
                result = PreviewAuthorizationRecord.model_validate(existing.result)
                _, current = _authorization(uow.connection, result.binding.authorization_id)
                return PreviewIssueResult(current)
            assert_schema_ready(uow.connection)
            check_task_revisions(task, expected_version=request.expected_version,
                expected_control_revision=request.expected_control_revision,
                expected_input_validity_revision=request.expected_input_validity_revision)
            now = require_current_preview_access(uow, actor, task, environment, lock=True)
            if (source_origin != environment.management_origin or environment.revision != request.expected_environment_revision
                    or not now < request.expires_at <= environment.expires_at):
                raise WorkspaceError("preview_request_binding_invalid")
            existing_open = uow.connection.scalar(select(preview_authorizations.c.authorization_id).where(
                preview_authorizations.c.environment_id == environment_id,
                preview_authorizations.c.subject_id == actor.principal.subject_id,
                preview_authorizations.c.state.in_(("active", "revoking"))).limit(1))
            if existing_open is not None:
                raise WorkspaceError("preview_previous_authorization_open")
            if self.clock.sample() is None:
                raise WorkspaceError("preview_clock_unavailable", status_code=503)
            ticket = SecretStr(secrets.token_urlsafe(32))
            record = PreviewAuthorizationRecord(command_id=command.command_id, environment_id=environment_id,
                environment_revision=environment.revision,
                binding=_binding(environment, "preview-auth-" + command.command_id, actor.principal.subject_id),
                control_revision=task["control_revision"], input_validity_revision=task["input_validity_revision"],
                issued_at=now, expires_at=request.expires_at, ticket_expires_at=min(now + timedelta(seconds=60), request.expires_at),
                required_proxies=environment.required_proxies)
            uow.connection.execute(insert(preview_authorizations).values(
                authorization_id=record.binding.authorization_id, environment_id=environment_id,
                subject_id=record.binding.subject_id, command_id=command.command_id, state=record.state,
                ticket_digest=_secret_digest(ticket), record_json=record.model_dump(mode="json")))
            save_result(uow.connection, command, record, status_code=201, authorization=authorization.envelope)
            append_event(uow.connection, command_id=command.command_id, project_id=task["project_id"],
                aggregate_kind="preview_authorization", aggregate_id=record.binding.authorization_id,
                aggregate_version=1, event_type="preview.authorization_issued", schema_version="p2-preview-access-r1",
                payload=record)
            return PreviewIssueResult(record, ticket)

    def redeem(self, origin, target_origin, secret: SecretStr):
        with UnitOfWork(self.engine) as uow:
            authorization_id = uow.connection.scalar(select(preview_authorizations.c.authorization_id).where(
                preview_authorizations.c.ticket_digest == _secret_digest(secret)))
            if authorization_id is None:
                raise WorkspaceError("preview_access_denied", status_code=403)
            _, initial = _authorization(uow.connection, authorization_id)
            environment = _environment(uow.connection, initial.environment_id)
            actor = actor_for_command(uow, initial.command_id)
            task, _ = lock_task_access(uow, actor, environment.task_id, "resource.read")
            environment = _environment(uow.connection, initial.environment_id, lock=True)
            _, record = _authorization(uow.connection, authorization_id, lock=True)
            now = require_current_preview_access(uow, actor, task, environment, record=record, lock=True)
            if (origin != environment.management_origin or environment.entry_for_origin(target_origin) is None
                    or record.ticket_state != "unused" or now >= record.ticket_expires_at):
                raise WorkspaceError("preview_access_denied", status_code=403)
            cookie = SecretStr(secrets.token_urlsafe(32))
            record = record.model_copy(update={"ticket_state": "consumed", "redemption_id": "redemption-" + uuid4().hex,
                                               "session_id": "preview-session-" + uuid4().hex})
            _save(uow.connection, record, session_digest=_secret_digest(cookie))
            return PreviewRedeemResult(record, record.session_id, cookie)

    def authenticate_readonly(self, cookie: SecretStr, environment_id: str) -> PreviewAuthenticated:
        """纯只读无锁鉴权：零 FOR UPDATE、零写操作，仅在人测模式下低频异步刷新活跃时间。"""
        with UnitOfWork(self.control_engine) as uow:
            row = uow.connection.execute(select(
                preview_authorizations.c.authorization_id,
                preview_authorizations.c.record_json,
            ).where(
                preview_authorizations.c.session_digest == _secret_digest(cookie),
            )).mappings().one_or_none()
            if row is None:
                raise WorkspaceError("preview_access_denied", status_code=403)
            record = PreviewAuthorizationRecord.model_validate(row["record_json"])
            if (record.state != "active" or record.ticket_state != "consumed"
                    or record.environment_id != environment_id):
                raise WorkspaceError("preview_access_denied", status_code=403)
            environment = _environment(uow.connection, record.environment_id, lock=False)
            actor = actor_for_command(uow, record.command_id)
            task = read_task(uow.connection, environment.task_id, for_update=False)
            _check_actor_permission_readonly(uow, actor, task_resource(task), "resource.read")
            require_current_preview_access(uow, actor, task, environment, record=record, lock=False)
            result = PreviewAuthenticated(record, environment)
        if environment.purpose == "human_test" and environment.human_test_session_id is not None:
            self._schedule_human_activity_touch(environment.human_test_session_id)
        return result

    def authenticate(self, cookie: SecretStr, environment_id):
        return self.authenticate_readonly(cookie, environment_id)

    def query(self, actor, authorization_id):
        with UnitOfWork(self.control_engine) as uow:
            _, initial = _authorization(uow.connection, authorization_id)
            environment = _environment(uow.connection, initial.environment_id)
            lock_task_access(uow, actor, environment.task_id, "resource.read")
            if actor.principal.kind != "human" or actor.principal.subject_id != initial.binding.subject_id:
                raise WorkspaceError("preview_authorization_not_found", status_code=404)
            return self.clock.observe(_authorization(uow.connection, authorization_id)[1])

    def revoke(self, actor, authorization_id, key):
        require_preview_device(actor)
        should_notify = False
        with UnitOfWork(self.engine) as uow:
            _, initial = _authorization(uow.connection, authorization_id)
            environment = _environment(uow.connection, initial.environment_id)
            task, authorization = lock_task_access(uow, actor, environment.task_id, "resource.read")
            environment = _environment(uow.connection, initial.environment_id, lock=True)
            _, record = _authorization(uow.connection, authorization_id, lock=True)
            if record.binding.subject_id != actor.principal.subject_id:
                raise WorkspaceError("preview_authorization_not_found", status_code=404)
            resource = task_resource(task)
            intent = CommandIntent(request_schema_revision="p2-preview-revoke-r1", caller=actor.principal,
                scope=resource.scope, target=resource.target_scope, action="resource.read", expected_resource_revision=0)
            command = CommandEnvelope(**intent.model_dump(), command_id=uuid4().hex, idempotency_key=key,
                request_digest=request_digest(intent, _Revoke(authorization_id=authorization_id)))
            existing = lock_and_get(uow.connection, command)
            if existing is not None:
                return PreviewRevocationResult.model_validate(existing.result)
            if record.state == "active":
                record = _request_revocation(record, _now(uow.connection), self.clock)
                _save(uow.connection, record)
                append_event(uow.connection, command_id=command.command_id, project_id=task["project_id"],
                    aggregate_kind="preview_authorization", aggregate_id=authorization_id, aggregate_version=2,
                    event_type="preview.revocation_requested", schema_version="p2-preview-access-r1", payload=record)
                should_notify = True
            elif record.state == "revoking":
                should_notify = True
            result = PreviewRevocationResult(command_id=command.command_id,
                authorization_id=authorization_id, state=record.state)
            save_result(uow.connection, command, result, status_code=200, authorization=authorization.envelope)
        if should_notify:
            _notify_authorization_hooks(authorization_id, tuple(self._auth_hooks))
        return result

    def pending_revocations(self, proxy):
        with UnitOfWork(self.control_engine) as uow:
            rows = uow.connection.scalars(select(preview_authorizations.c.record_json).where(
                preview_authorizations.c.state == "revoking"))
            records = (self.clock.observe(PreviewAuthorizationRecord.model_validate(row)) for row in rows)
            return tuple(record for record in records if any(
                item.proxy_id == proxy.proxy_id for item in record.revocation.required_proxies))

    def record_local_proxy_closure(self, authorization_id, proxy, denied_at, closed_at,
                                   client_connections, upstream_connections):
        fact = PreviewLocalClosure(proxy=proxy, denied_at=denied_at, closed_at=closed_at,
            client_connections=client_connections, upstream_connections=upstream_connections)
        with UnitOfWork(self.engine) as uow:
            _, record = _authorization(uow.connection, authorization_id, lock=True)
            if record.revocation is None or proxy not in record.revocation.required_proxies:
                raise WorkspaceError("preview_proxy_closure_binding_invalid")
            existing = next((item for item in record.local_closures if item.proxy == proxy), None)
            if existing is not None and existing.model_copy(update={"transport_receipt_digest": None}) != fact:
                raise WorkspaceError("preview_proxy_closure_conflict")
            closures = record.local_closures if existing is not None else (*record.local_closures, fact)
            record = record.model_copy(update={"local_closures": closures})
            _save(uow.connection, record)
            return record

    def record_proxy_transport_closure(self, authorization_id, proxy, receipt):
        """核验代理上报的物理关闭回执；HTTPS 强校验外部 TLS，本机开发 HTTP 回环放行非 TLS 但仍强校验连接断开与描述符关闭。"""
        owner = receipt["transport_owner"]
        denied, closed = receipt["denied"], receipt["closed"]
        if (owner["started"] is None
                or proxy != self.proxy_identity or receipt["client_connections"] != 0
                or receipt["upstream_connections"] != 0
                or not owner["started"]["boottime"] <= denied["boottime"] <= closed["boottime"]):
            raise WorkspaceError("preview_transport_closure_invalid")
        digest = "sha256:" + hashlib.sha256(json.dumps(receipt, sort_keys=True,
            separators=(",", ":")).encode("utf-8")).hexdigest()
        with UnitOfWork(self.engine) as uow:
            _, record = _authorization(uow.connection, authorization_id, lock=True)
            environment = _environment(uow.connection, record.environment_id)
            require_tls = _requires_external_tls(environment.entry_origin)
            if require_tls and not owner["external_tls"]:
                raise WorkspaceError("preview_transport_closure_invalid")
            for connection in receipt["connections"]:
                downstream, upstream = connection["downstream"], connection["upstream"]
                if ((require_tls and not downstream["external_tls"])
                        or downstream["connection_lost"] is None
                        or (upstream is not None and upstream["descriptor_closed"] is None)):
                    raise WorkspaceError("preview_transport_closure_invalid")
            revocation = record.revocation
            if revocation is None or proxy not in revocation.required_proxies:
                raise WorkspaceError("preview_proxy_closure_binding_invalid")
            previous = next((item for item in record.local_closures if item.proxy == proxy), None)
            fact = PreviewLocalClosure(proxy=proxy, denied_at=datetime.fromisoformat(denied["utc"]),
                closed_at=datetime.fromisoformat(closed["utc"]), client_connections=0,
                upstream_connections=0, transport_receipt_digest=digest)
            if previous is not None and previous.transport_receipt_digest is not None and previous != fact:
                raise WorkspaceError("preview_proxy_closure_conflict")
            if previous != fact:
                record = record.model_copy(update={"local_closures": tuple(
                    item for item in record.local_closures if item.proxy != proxy) + (fact,)})
                _save(uow.connection, record)
            existing = next((item for item in revocation.closures if item.proxy == proxy), None)
            if existing is not None:
                return record
            observed = self.clock.observe(record)
            closure = PreviewProxyClosure(proxy=proxy, binding=record.binding,
                revoke_revision=revocation.revoke_revision, hub_clock_epoch=revocation.hub_clock_epoch,
                received_elapsed_upper_ms=observed.revocation.elapsed_upper_ms, new_access_denied=True,
                all_routes_closed=True, sessions_disabled=True, remaining_client_connections=0,
                remaining_upstream_connections=0, denied_at=fact.denied_at, connections_closed_at=fact.closed_at)
        return self.confirm_proxy_closure(authorization_id, closure)

    def confirm_proxy_closure(self, authorization_id, closure: PreviewProxyClosure):
        with UnitOfWork(self.engine) as uow:
            _, record = _authorization(uow.connection, authorization_id, lock=True)
            if record.revocation is None:
                raise WorkspaceError("preview_proxy_closure_binding_invalid")
            record = self.clock.observe(record)
            revocation = record.revocation
            previous = next((item for item in revocation.closures if item.proxy == closure.proxy), None)
            if previous is not None and previous != closure:
                raise WorkspaceError("preview_proxy_closure_conflict")
            if previous is None:
                revocation = PreviewRevocation.model_validate({**revocation.model_dump(),
                    "closures": (*revocation.closures, closure),
                    "elapsed_upper_ms": max(revocation.elapsed_upper_ms, closure.received_elapsed_upper_ms)})
                record = record.model_copy(update={"revocation": revocation})
            if revocation_status(revocation) in {"effective", "effective_late"}:
                record = record.model_copy(update={"state": "revoked"})
            _save(uow.connection, record)
            return record
