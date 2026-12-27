"""Explicit local maintenance operations with a distinct database authority."""

from datetime import timedelta
import secrets
from uuid import uuid4

from pydantic import SecretStr
from sqlalchemy import func, insert, select, update
from sqlalchemy.engine import Engine

from database.notifications import AGENT_STREAM_CHANNEL, SYNC_EVENTS_CHANNEL, notify_in_uow
from database.uow import UnitOfWork
from modules.identity.authentication import TOKEN_PREFIX, _token_digest
from modules.identity.bootstrap_support import MaintenanceError, require_active_user, require_maintenance
from modules.identity.credential_files import validate_destination, write_credential_file
from modules.identity.grants import MAX_REVISION
from modules.identity.maintenance_audit import record_maintenance
from modules.common.errors import IdentityError
from modules.common.hooks import require_hook
from modules.identity.password_auth import (
    create_pairing_code_in_uow,
    hash_password,
    normalize_username,
)
from modules.identity.tables import device_sessions, user_credentials, users
from packages.contracts.identity.sessions import (
    CreateUserRequest,
    DisableUserRequest,
    IssueSessionRequest,
    MaintenanceIssuePairingCodeRequest,
    MaintenanceResource,
    MaintenanceResult,
    RevokeSessionRequest,
    SetPasswordRequest,
)
from packages.contracts.projects.settings import CreateProjectRequest


def _validated(request, schema):
    if type(request) is not schema:
        raise MaintenanceError("maintenance_request_invalid")
    try:
        return schema.model_validate(request.model_dump(mode="python"))
    except ValueError:
        raise MaintenanceError("maintenance_request_invalid") from None


def _next_revision(revision: int) -> int:
    if revision >= MAX_REVISION:
        raise MaintenanceError("maintenance_revision_exhausted")
    return revision + 1


class IdentityMaintenance:
    def __init__(self, engine: Engine) -> None:
        self.engine = engine

    def create_user(self, request: CreateUserRequest) -> MaintenanceResult:
        request = _validated(request, CreateUserRequest)
        with UnitOfWork(self.engine) as uow:
            require_maintenance(uow)
            existing = uow.connection.execute(select(users).where(
                users.c.user_id == request.user_id,
            ).with_for_update()).mappings().one_or_none()
            if existing is not None and existing["display_name"] != request.display_name:
                raise MaintenanceError("identity_object_conflict")
            if existing is None:
                uow.connection.execute(insert(users).values(
                    user_id=request.user_id, display_name=request.display_name, status="active", revision=1,
                ))
            revision = existing["revision"] if existing else 1
            operation_id = record_maintenance(uow, "maintenance.user.create", MaintenanceResource(
                resource_kind="user", resource_id=request.user_id, user_id=request.user_id,
            ), revision=revision)
            return MaintenanceResult(
                operation_id=operation_id, outcome="unchanged" if existing else "created", user_id=request.user_id,
            )

    def create_project(self, request: CreateProjectRequest) -> MaintenanceResult:
        request = _validated(request, CreateProjectRequest)
        with UnitOfWork(self.engine) as uow:
            require_maintenance(uow)
            revision, changed = require_hook("projects.create_project")(uow, request)
            operation_id = record_maintenance(uow, "maintenance.project.create", MaintenanceResource(
                resource_kind="project", resource_id=request.project_id,
                project_id=request.project_id, user_id=request.owner_user_id,
            ), revision=revision)
            return MaintenanceResult(
                operation_id=operation_id, outcome="created" if changed else "unchanged",
                user_id=request.owner_user_id, project_id=request.project_id,
            )

    def disable_user(self, request: DisableUserRequest) -> MaintenanceResult:
        request = _validated(request, DisableUserRequest)
        with UnitOfWork(self.engine) as uow:
            require_maintenance(uow)
            user = uow.connection.execute(select(users).where(
                users.c.user_id == request.user_id,
            ).with_for_update()).mappings().one_or_none()
            if user is None:
                raise MaintenanceError("maintenance_user_not_found")
            revision, changed = user["revision"], user["status"] != "disabled"
            if changed:
                revision = _next_revision(revision)
                uow.connection.execute(update(users).where(users.c.user_id == request.user_id)
                    .values(status="disabled", revision=revision))
                uow.invalidate_auth_cache(all_entries=True)
                notify_in_uow(uow.connection, AGENT_STREAM_CHANNEL, "auth:*")
                notify_in_uow(uow.connection, SYNC_EVENTS_CHANNEL, "*")
            operation_id = record_maintenance(uow, "maintenance.user.disable", MaintenanceResource(
                resource_kind="user", resource_id=request.user_id, user_id=request.user_id,
            ), revision=revision)
            return MaintenanceResult(
                operation_id=operation_id, outcome="disabled" if changed else "unchanged", user_id=request.user_id,
            )

    def revoke_session(self, request: RevokeSessionRequest) -> MaintenanceResult:
        request = _validated(request, RevokeSessionRequest)
        with UnitOfWork(self.engine) as uow:
            require_maintenance(uow)
            return _revoke_session(uow, request.session_id)

    def issue_session(self, request: IssueSessionRequest) -> MaintenanceResult:
        request = _validated(request, IssueSessionRequest)
        validate_destination(request.credential_file)
        with UnitOfWork(self.engine) as uow:
            require_maintenance(uow)
            require_active_user(uow, request.user_id)
        session_id = uuid4().hex
        bearer = SecretStr(TOKEN_PREFIX + secrets.token_urlsafe(32))
        path = write_credential_file(request.credential_file, bearer)
        digest = _token_digest(bearer)
        try:
            return self._persist_session(request, session_id, path, digest)
        except Exception:
            raise MaintenanceError("session_issue_unconfirmed", references={
                "user_id": request.user_id, "session_id": session_id, "credential_file": path,
            }) from None

    def _persist_session(self, request, session_id: str, path: str, digest: bytes) -> MaintenanceResult:
        with UnitOfWork(self.engine) as uow:
            require_maintenance(uow)
            operation_id, expires_at = _insert_session(uow, request.user_id, session_id, digest, request.lifetime_seconds)
            return MaintenanceResult(
                operation_id=operation_id, outcome="issued", user_id=request.user_id,
                session_id=session_id, credential_file=path, expires_at=expires_at,
            )

    def set_password(self, request: SetPasswordRequest, *, password: SecretStr) -> MaintenanceResult:
        request = _validated(request, SetPasswordRequest)
        if not isinstance(password, SecretStr):
            raise MaintenanceError("password_invalid")
        try:
            username = normalize_username(request.username)
        except ValueError:
            raise MaintenanceError("username_invalid") from None
        try:
            password_hash = hash_password(password)
        except IdentityError as error:
            raise MaintenanceError(error.code) from None
        with UnitOfWork(self.engine) as uow:
            require_maintenance(uow)
            user = require_active_user(uow, request.user_id, lock=True)
            db = uow.connection
            conflict = db.scalar(
                select(user_credentials.c.user_id).where(
                    user_credentials.c.username == username,
                    user_credentials.c.user_id != request.user_id,
                )
            )
            if conflict is not None:
                raise MaintenanceError("username_already_in_use")
            existing = db.execute(
                select(user_credentials.c.user_id)
                .where(user_credentials.c.user_id == request.user_id)
                .with_for_update()
            ).mappings().one_or_none()
            now = db.scalar(select(func.clock_timestamp()))
            if existing is None:
                db.execute(insert(user_credentials).values(
                    user_id=request.user_id,
                    username=username,
                    password_hash=password_hash,
                    failed_attempts=0,
                    locked_until=None,
                    password_updated_at=now,
                    updated_at=now,
                ))
                outcome = "created"
            else:
                db.execute(
                    update(user_credentials)
                    .where(user_credentials.c.user_id == request.user_id)
                    .values(
                        username=username,
                        password_hash=password_hash,
                        failed_attempts=0,
                        locked_until=None,
                        password_updated_at=now,
                        updated_at=now,
                    )
                )
                outcome = "updated"
            operation_id = record_maintenance(uow, "maintenance.user.set_password", MaintenanceResource(
                resource_kind="user_credential", resource_id=request.user_id, user_id=request.user_id,
            ), revision=user["revision"])
            return MaintenanceResult(
                operation_id=operation_id,
                outcome=outcome,
                user_id=request.user_id,
            )

    def issue_pairing_code(self, request: MaintenanceIssuePairingCodeRequest) -> MaintenanceResult:
        request = _validated(request, MaintenanceIssuePairingCodeRequest)
        with UnitOfWork(self.engine) as uow:
            require_maintenance(uow)
            user = require_active_user(uow, request.user_id, lock=True)
            db = uow.connection
            now = db.scalar(select(func.clock_timestamp()))
            pairing_id, code, expires_at = create_pairing_code_in_uow(
                db,
                user_id=request.user_id,
                lifetime_seconds=request.lifetime_seconds,
                code_ttl_seconds=request.code_ttl_seconds,
                now=now,
            )
            operation_id = record_maintenance(uow, "maintenance.pairing.issue", MaintenanceResource(
                resource_kind="login_pairing_code", resource_id=pairing_id, user_id=request.user_id,
            ), revision=user["revision"])
            return MaintenanceResult(
                operation_id=operation_id,
                outcome="issued",
                user_id=request.user_id,
                pairing_id=pairing_id,
                pairing_code=code,
                lifetime_seconds=request.lifetime_seconds,
                expires_at=expires_at,
            )


def _insert_session(uow, user_id, session_id, digest, lifetime_seconds):
    require_active_user(uow, user_id, lock=True)
    now = uow.connection.scalar(select(func.clock_timestamp()))
    expires_at = now + timedelta(seconds=lifetime_seconds)
    uow.connection.execute(insert(device_sessions).values(
        session_id=session_id, user_id=user_id, token_digest=digest,
        issued_at=now, expires_at=expires_at, revision=1,
    ))
    operation_id = record_maintenance(uow, "maintenance.session.issue", MaintenanceResource(
        resource_kind="device_session", resource_id=session_id, user_id=user_id,
    ), revision=1)
    return operation_id, expires_at


def _revoke_session(uow, session_id):
    user_id = uow.connection.scalar(select(device_sessions.c.user_id).where(
        device_sessions.c.session_id == session_id,
    ))
    if user_id is None:
        raise MaintenanceError("maintenance_session_not_found")
    uow.connection.execute(select(users.c.user_id).where(users.c.user_id == user_id).with_for_update()).one()
    row = uow.connection.execute(select(
        device_sessions.c.revision, device_sessions.c.revoked_at,
    ).where(device_sessions.c.session_id == session_id).with_for_update()).mappings().one()
    revision, changed = row["revision"], row["revoked_at"] is None
    if changed:
        revision = _next_revision(revision)
        uow.connection.execute(update(device_sessions).where(device_sessions.c.session_id == session_id)
            .values(revoked_at=func.clock_timestamp(), revision=revision))
        uow.invalidate_auth_cache(all_entries=True)
        notify_in_uow(uow.connection, AGENT_STREAM_CHANNEL, "auth:*")
        notify_in_uow(uow.connection, SYNC_EVENTS_CHANNEL, "*")
    operation_id = record_maintenance(uow, "maintenance.session.revoke", MaintenanceResource(
        resource_kind="device_session", resource_id=session_id, user_id=user_id,
    ), revision=revision)
    return MaintenanceResult(
        operation_id=operation_id, outcome="revoked" if changed else "unchanged",
        user_id=user_id, session_id=session_id,
    )
