"""账号密码认证、一次性安全配对码登录、自助改密与会话登出。"""

from __future__ import annotations

import base64
from datetime import datetime, timedelta
import hashlib
import hmac
import re
import secrets
from uuid import uuid4

from pydantic import SecretStr
from sqlalchemy import delete, func, insert, or_, select, text, update
from sqlalchemy.engine import Engine

from database.notifications import AGENT_STREAM_CHANNEL, SYNC_EVENTS_CHANNEL, notify_in_uow
from database.uow import UnitOfWork, require_transaction
from modules.common.errors import IdentityError
from modules.identity.actors import AuthenticatedActor
from modules.identity.authentication import (
    ACCESS_TOKEN_PREFIX,
    REFRESH_TOKEN_PREFIX,
    access_token_digest,
    access_token_ttl_seconds,
    refresh_token_digest,
    refresh_token_ttl_seconds,
)
from modules.identity.grants import MAX_REVISION
from modules.identity.locking import lock_current_subject
from modules.identity.tables import (
    audit_records,
    device_sessions,
    login_pairing_codes,
    session_access_tokens,
    user_credentials,
    users,
)
from packages.contracts.identity.sessions import (
    ChangePasswordRequest,
    ChangePasswordResult,
    CurrentIdentity,
    IssuePairingCodeRequest,
    LoginResult,
    LogoutResult,
    PairingCodeResult,
    PairingExchangeRequest,
    PasswordLoginRequest,
    RefreshSessionRequest,
    RevokeRefreshTokenRequest,
    RevokeRefreshTokenResult,
)

SCRYPT_N = 16384
SCRYPT_R = 8
SCRYPT_P = 1
SCRYPT_DKLEN = 32
SCRYPT_MAXMEM = 64 * 1024 * 1024
MIN_PASSWORD_LENGTH = 8
MAX_PASSWORD_LENGTH = 128
MAX_FAILED_ATTEMPTS = 5
LOCKOUT_DURATION = timedelta(minutes=5)
ACCESS_TOKEN_GRACE_SECONDS = 30

_USERNAME_RE = re.compile(r"^[a-z0-9._@-]{1,160}\Z")
_PAIRING_ALPHABET = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"
_PAIRING_CHARSET = frozenset(_PAIRING_ALPHABET)
_PAIRING_CORE_LENGTH = 8


def normalize_username(raw: str) -> str:
    """将用户名去首尾空白并转为小写，校验合法格式。"""
    normalized = raw.strip().lower()
    if not _USERNAME_RE.fullmatch(normalized):
        raise ValueError("username_invalid")
    return normalized


def validate_password_text(raw: str) -> str:
    """校验密码长度与字符范围，不回显密码内容。"""
    if len(raw) < MIN_PASSWORD_LENGTH:
        raise IdentityError("password_too_short")
    if len(raw) > MAX_PASSWORD_LENGTH or any(ord(ch) < 32 or ord(ch) == 127 for ch in raw):
        raise IdentityError("password_invalid")
    return raw


def hash_password(password: SecretStr) -> str:
    """使用标准库 scrypt 生成带随机盐的密码哈希。"""
    raw = validate_password_text(password.get_secret_value())
    salt = secrets.token_bytes(16)
    derived = hashlib.scrypt(
        raw.encode("utf-8"),
        salt=salt,
        n=SCRYPT_N,
        r=SCRYPT_R,
        p=SCRYPT_P,
        maxmem=SCRYPT_MAXMEM,
        dklen=SCRYPT_DKLEN,
    )
    salt_b64 = base64.urlsafe_b64encode(salt).decode("ascii")
    dk_b64 = base64.urlsafe_b64encode(derived).decode("ascii")
    return f"scrypt${SCRYPT_N}${SCRYPT_R}${SCRYPT_P}${salt_b64}${dk_b64}"


def verify_password(password: SecretStr, stored_hash: str) -> bool:
    """恒定时间比对 scrypt 密码哈希。"""
    parts = stored_hash.split("$")
    if len(parts) != 6 or parts[0] != "scrypt":
        return False
    try:
        n = int(parts[1])
        r = int(parts[2])
        p = int(parts[3])
        salt = base64.urlsafe_b64decode(parts[4].encode("ascii"))
        expected = base64.urlsafe_b64decode(parts[5].encode("ascii"))
    except (ValueError, TypeError):
        return False
    if n <= 0 or r <= 0 or p <= 0 or not salt or len(expected) < 16:
        return False
    try:
        actual = hashlib.scrypt(
            password.get_secret_value().encode("utf-8"),
            salt=salt,
            n=n,
            r=r,
            p=p,
            maxmem=SCRYPT_MAXMEM,
            dklen=len(expected),
        )
    except ValueError:
        return False
    return hmac.compare_digest(actual, expected)


def generate_pairing_code() -> str:
    """生成易读的一次性配对码（CH-XXXX-XXXX）。"""
    core = "".join(secrets.choice(_PAIRING_ALPHABET) for _ in range(_PAIRING_CORE_LENGTH))
    return f"CH-{core[:4]}-{core[4:]}"


def normalize_pairing_code(raw: str) -> str:
    """去连字符与空白、不区分大小写地归一化配对码。"""
    cleaned = re.sub(r"[\s-]+", "", raw.strip()).upper()
    if cleaned.startswith("CH") and len(cleaned) == _PAIRING_CORE_LENGTH + 2:
        core = cleaned[2:]
    elif len(cleaned) == _PAIRING_CORE_LENGTH:
        core = cleaned
    else:
        raise IdentityError("pairing_code_invalid")
    if any(ch not in _PAIRING_CHARSET for ch in core):
        raise IdentityError("pairing_code_invalid")
    return f"CH-{core[:4]}-{core[4:]}"


def pairing_code_digest(normalized_code: str) -> bytes:
    return hashlib.sha256(normalized_code.encode("ascii")).digest()


def _record_auth_audit(
    connection,
    *,
    user_id: str,
    session_id: str,
    action: str,
    reason_code: str,
    target: dict[str, object],
) -> None:
    require_transaction(connection)
    connection.execute(insert(audit_records).values(
        decision_id=uuid4().hex,
        audit_session_id=f"auth-{uuid4().hex}",
        authentication_source="device_session",
        caller_kind="human",
        subject_id=user_id,
        device_session_id=session_id,
        project_id=None,
        scope_json={"user_id": user_id},
        target_json=target,
        action=action,
        outcome="allowed",
        reason_code=reason_code,
    ))


def _issue_session_in_uow(
    connection,
    *,
    user_id: str,
    display_name: str,
    username: str | None,
    lifetime_seconds: int,
    now: datetime,
) -> LoginResult:
    require_transaction(connection)
    session_id = uuid4().hex
    effective_refresh_ttl = min(lifetime_seconds, refresh_token_ttl_seconds())
    refresh_token = REFRESH_TOKEN_PREFIX + secrets.token_urlsafe(32)
    refresh_digest = refresh_token_digest(SecretStr(refresh_token))
    refresh_expires_at = now + timedelta(seconds=effective_refresh_ttl)

    access_token_id = uuid4().hex
    access_token = ACCESS_TOKEN_PREFIX + secrets.token_urlsafe(32)
    access_digest = access_token_digest(SecretStr(access_token))
    access_expires_at = min(refresh_expires_at, now + timedelta(seconds=access_token_ttl_seconds()))

    connection.execute(insert(device_sessions).values(
        session_id=session_id,
        user_id=user_id,
        refresh_token_digest=refresh_digest,
        previous_refresh_token_digest=None,
        issued_at=now,
        expires_at=refresh_expires_at,
        last_refreshed_at=None,
        revision=1,
    ))
    connection.execute(insert(session_access_tokens).values(
        access_token_id=access_token_id,
        session_id=session_id,
        token_digest=access_digest,
        issued_at=now,
        expires_at=access_expires_at,
    ))
    return LoginResult(
        access_token=access_token,
        access_expires_at=access_expires_at,
        refresh_token=refresh_token,
        refresh_expires_at=refresh_expires_at,
        identity=CurrentIdentity(
            user_id=user_id,
            display_name=display_name,
            username=username,
            session_id=session_id,
            expires_at=refresh_expires_at,
            access_expires_at=access_expires_at,
        ),
    )


def _revoke_reused_session_in_uow(uow: UnitOfWork, session_row) -> None:
    db = uow.connection
    session_id = session_row["session_id"]
    if session_row["revoked_at"] is None:
        next_revision = min(int(session_row["revision"]) + 1, MAX_REVISION)
        db.execute(
            update(device_sessions)
            .where(device_sessions.c.session_id == session_id)
            .values(revoked_at=func.clock_timestamp(), revision=next_revision)
        )
        db.execute(
            delete(session_access_tokens).where(
                session_access_tokens.c.session_id == session_id
            )
        )
        uow.invalidate_auth_cache(all_entries=True)
        notify_in_uow(db, AGENT_STREAM_CHANNEL, "auth:*")
        notify_in_uow(db, SYNC_EVENTS_CHANNEL, "*")
        _record_auth_audit(
            db,
            user_id=session_row["user_id"],
            session_id=session_id,
            action="auth.revoke",
            reason_code="refresh_token_reused",
            target={"session_id": session_id, "reason": "refresh_token_reused"},
        )
    else:
        db.execute(
            delete(session_access_tokens).where(
                session_access_tokens.c.session_id == session_id
            )
        )


def _rotate_session_tokens_in_uow(
    db,
    *,
    session_row,
    user_row,
    old_refresh_digest: bytes,
    now: datetime,
) -> LoginResult:
    session_id = session_row["session_id"]
    session_expires_at = session_row["expires_at"]
    new_refresh_token = REFRESH_TOKEN_PREFIX + secrets.token_urlsafe(32)
    new_refresh_digest = refresh_token_digest(SecretStr(new_refresh_token))
    new_access_token_id = uuid4().hex
    new_access_token = ACCESS_TOKEN_PREFIX + secrets.token_urlsafe(32)
    new_access_digest = access_token_digest(SecretStr(new_access_token))
    access_expires_at = min(session_expires_at, now + timedelta(seconds=access_token_ttl_seconds()))

    db.execute(
        update(device_sessions)
        .where(device_sessions.c.session_id == session_id)
        .values(
            previous_refresh_token_digest=old_refresh_digest,
            refresh_token_digest=new_refresh_digest,
            last_refreshed_at=now,
        )
    )
    db.execute(
        delete(session_access_tokens).where(
            session_access_tokens.c.session_id == session_id,
            session_access_tokens.c.expires_at <= now,
        )
    )
    grace_deadline = now + timedelta(seconds=ACCESS_TOKEN_GRACE_SECONDS)
    db.execute(
        update(session_access_tokens)
        .where(
            session_access_tokens.c.session_id == session_id,
            session_access_tokens.c.expires_at > now,
        )
        .values(
            expires_at=func.greatest(
                session_access_tokens.c.issued_at + text("interval '1 millisecond'"),
                func.least(session_access_tokens.c.expires_at, grace_deadline),
            )
        )
    )
    db.execute(insert(session_access_tokens).values(
        access_token_id=new_access_token_id,
        session_id=session_id,
        token_digest=new_access_digest,
        issued_at=now,
        expires_at=access_expires_at,
    ))
    _record_auth_audit(
        db,
        user_id=user_row["user_id"],
        session_id=session_id,
        action="auth.refresh",
        reason_code="session_refreshed",
        target={"session_id": session_id, "access_token_id": new_access_token_id},
    )
    return LoginResult(
        access_token=new_access_token,
        access_expires_at=access_expires_at,
        refresh_token=new_refresh_token,
        refresh_expires_at=session_expires_at,
        identity=CurrentIdentity(
            user_id=user_row["user_id"],
            display_name=user_row["display_name"],
            username=user_row["username"],
            session_id=session_id,
            expires_at=session_expires_at,
            access_expires_at=access_expires_at,
        ),
    )


def create_pairing_code_in_uow(
    connection,
    *,
    user_id: str,
    lifetime_seconds: int,
    code_ttl_seconds: int,
    now: datetime,
) -> tuple[str, str, datetime]:
    """在调用方事务内写入一条一次性配对码记录，返回 (pairing_id, pairing_code, expires_at)。"""
    require_transaction(connection)
    pairing_id = "pair-" + uuid4().hex[:24]
    code = generate_pairing_code()
    expires_at = now + timedelta(seconds=code_ttl_seconds)
    connection.execute(insert(login_pairing_codes).values(
        pairing_id=pairing_id,
        user_id=user_id,
        code_digest=pairing_code_digest(code),
        lifetime_seconds=lifetime_seconds,
        created_at=now,
        expires_at=expires_at,
    ))
    return pairing_id, code, expires_at


def login_with_password(engine: Engine, request: PasswordLoginRequest) -> LoginResult:
    """校验用户名与密码并签发新的设备会话；连续 5 次密码错误锁定 5 分钟。"""
    try:
        username = normalize_username(request.username)
    except ValueError:
        raise IdentityError("invalid_credentials") from None

    failure_code: str | None = None
    result: LoginResult | None = None
    with UnitOfWork(engine) as uow:
        db = uow.connection
        row = db.execute(
            select(
                user_credentials.c.user_id,
                user_credentials.c.username,
                user_credentials.c.password_hash,
                user_credentials.c.failed_attempts,
                user_credentials.c.locked_until,
                users.c.display_name,
                users.c.status,
            )
            .join(users, users.c.user_id == user_credentials.c.user_id)
            .where(user_credentials.c.username == username)
            .with_for_update(of=user_credentials)
        ).mappings().one_or_none()

        if row is None:
            existing_user = db.execute(
                select(users.c.status).where(users.c.user_id == username)
            ).mappings().one_or_none()
            if existing_user is not None:
                if existing_user["status"] != "active":
                    raise IdentityError("identity_not_current")
                raise IdentityError("password_not_configured")
            raise IdentityError("invalid_credentials")

        if row["status"] != "active":
            raise IdentityError("identity_not_current")

        now = db.scalar(select(func.clock_timestamp()))
        locked_until = row["locked_until"]
        if locked_until is not None and locked_until > now:
            raise IdentityError("account_temporarily_locked")

        if not verify_password(request.password, row["password_hash"]):
            previous_attempts = 0 if (locked_until is not None and locked_until <= now) else int(row["failed_attempts"])
            attempts = previous_attempts + 1
            new_locked_until = now + LOCKOUT_DURATION if attempts >= MAX_FAILED_ATTEMPTS else None
            db.execute(
                update(user_credentials)
                .where(user_credentials.c.user_id == row["user_id"])
                .values(
                    failed_attempts=attempts,
                    locked_until=new_locked_until,
                    updated_at=now,
                )
            )
            failure_code = "invalid_credentials"
        else:
            db.execute(
                update(user_credentials)
                .where(user_credentials.c.user_id == row["user_id"])
                .values(failed_attempts=0, locked_until=None, updated_at=now)
            )
            result = _issue_session_in_uow(
                db,
                user_id=row["user_id"],
                display_name=row["display_name"],
                username=row["username"],
                lifetime_seconds=request.lifetime_seconds,
                now=now,
            )
            _record_auth_audit(
                db,
                user_id=row["user_id"],
                session_id=result.identity.session_id,
                action="auth.login",
                reason_code="password_login_succeeded",
                target={"session_id": result.identity.session_id, "method": "password"},
            )

    # 失败计数与锁定状态已在事务中提交，退出事务后再抛出认证异常。
    if failure_code is not None:
        raise IdentityError(failure_code)
    assert result is not None
    return result


def exchange_pairing_code(engine: Engine, request: PairingExchangeRequest) -> LoginResult:
    """校验并原子消费一次性配对码，签发设备会话。"""
    normalized = normalize_pairing_code(request.pairing_code)
    digest = pairing_code_digest(normalized)

    with UnitOfWork(engine) as uow:
        db = uow.connection
        row = db.execute(
            select(
                login_pairing_codes.c.pairing_id,
                login_pairing_codes.c.user_id,
                login_pairing_codes.c.lifetime_seconds,
                login_pairing_codes.c.expires_at,
                login_pairing_codes.c.consumed_at,
                users.c.display_name,
                users.c.status,
                user_credentials.c.username,
            )
            .select_from(
                login_pairing_codes
                .join(users, users.c.user_id == login_pairing_codes.c.user_id)
                .outerjoin(user_credentials, user_credentials.c.user_id == users.c.user_id)
            )
            .where(login_pairing_codes.c.code_digest == digest)
            .with_for_update(of=login_pairing_codes)
        ).mappings().one_or_none()

        if row is None:
            raise IdentityError("pairing_code_invalid")
        if row["consumed_at"] is not None:
            raise IdentityError("pairing_code_consumed")
        now = db.scalar(select(func.clock_timestamp()))
        if row["expires_at"] <= now:
            raise IdentityError("pairing_code_expired")
        if row["status"] != "active":
            raise IdentityError("identity_not_current")

        result = _issue_session_in_uow(
            db,
            user_id=row["user_id"],
            display_name=row["display_name"],
            username=row["username"],
            lifetime_seconds=int(row["lifetime_seconds"]),
            now=now,
        )
        updated = db.execute(
            update(login_pairing_codes)
            .where(
                login_pairing_codes.c.pairing_id == row["pairing_id"],
                login_pairing_codes.c.consumed_at.is_(None),
            )
            .values(consumed_at=now, consumed_session_id=result.identity.session_id)
        )
        if updated.rowcount != 1:
            raise IdentityError("pairing_code_consumed")
        _record_auth_audit(
            db,
            user_id=row["user_id"],
            session_id=result.identity.session_id,
            action="auth.pairing.exchange",
            reason_code="pairing_code_exchanged",
            target={"pairing_id": row["pairing_id"], "session_id": result.identity.session_id},
        )
        return result


def issue_user_pairing_code(
    engine: Engine,
    actor: AuthenticatedActor,
    request: IssuePairingCodeRequest,
) -> PairingCodeResult:
    """已登录用户为本人签发一个一次性配对码。"""
    with UnitOfWork(engine) as uow:
        lock_current_subject(uow, actor)
        db = uow.connection
        now = db.scalar(select(func.clock_timestamp()))
        pairing_id, code, expires_at = create_pairing_code_in_uow(
            db,
            user_id=actor.principal.subject_id,
            lifetime_seconds=request.lifetime_seconds,
            code_ttl_seconds=request.code_ttl_seconds,
            now=now,
        )
        _record_auth_audit(
            db,
            user_id=actor.principal.subject_id,
            session_id=actor.session_id,
            action="auth.pairing.issue",
            reason_code="pairing_code_issued",
            target={"pairing_id": pairing_id},
        )
        return PairingCodeResult(
            pairing_id=pairing_id,
            pairing_code=code,
            user_id=actor.principal.subject_id,
            lifetime_seconds=request.lifetime_seconds,
            expires_at=expires_at,
        )


def change_user_password(
    engine: Engine,
    actor: AuthenticatedActor,
    request: ChangePasswordRequest,
) -> ChangePasswordResult:
    """已登录用户验证当前密码后更新本人登录密码。"""
    new_hash = hash_password(request.new_password)
    with UnitOfWork(engine) as uow:
        lock_current_subject(uow, actor)
        db = uow.connection
        row = db.execute(
            select(user_credentials.c.password_hash)
            .where(user_credentials.c.user_id == actor.principal.subject_id)
            .with_for_update()
        ).mappings().one_or_none()
        if row is None:
            raise IdentityError("password_not_configured")
        if not verify_password(request.current_password, row["password_hash"]):
            raise IdentityError("invalid_credentials")
        now = db.scalar(select(func.clock_timestamp()))
        db.execute(
            update(user_credentials)
            .where(user_credentials.c.user_id == actor.principal.subject_id)
            .values(
                password_hash=new_hash,
                failed_attempts=0,
                locked_until=None,
                password_updated_at=now,
                updated_at=now,
            )
        )
        other_sessions = db.execute(
            select(device_sessions.c.session_id, device_sessions.c.revision)
            .where(
                device_sessions.c.user_id == actor.principal.subject_id,
                device_sessions.c.session_id != actor.session_id,
                device_sessions.c.revoked_at.is_(None),
            )
            .order_by(device_sessions.c.session_id)
            .with_for_update()
        ).mappings().all()
        if other_sessions:
            other_session_ids = [item["session_id"] for item in other_sessions]
            for item in other_sessions:
                next_rev = min(int(item["revision"]) + 1, MAX_REVISION)
                db.execute(
                    update(device_sessions)
                    .where(device_sessions.c.session_id == item["session_id"])
                    .values(revoked_at=now, revision=next_rev)
                )
            db.execute(
                delete(session_access_tokens).where(
                    session_access_tokens.c.session_id.in_(other_session_ids)
                )
            )
            uow.invalidate_auth_cache(all_entries=True)
            notify_in_uow(db, AGENT_STREAM_CHANNEL, "auth:*")
            notify_in_uow(db, SYNC_EVENTS_CHANNEL, "*")
        _record_auth_audit(
            db,
            user_id=actor.principal.subject_id,
            session_id=actor.session_id,
            action="auth.password.change",
            reason_code="password_changed",
            target={"user_id": actor.principal.subject_id},
        )
        return ChangePasswordResult(user_id=actor.principal.subject_id, password_updated_at=now)


def refresh_session(engine: Engine, request: RefreshSessionRequest) -> LoginResult:
    """使用长刷新令牌轮换双令牌；若检测到旧刷新令牌重放，吊销整条会话并提交。"""
    digest = refresh_token_digest(request.refresh_token)
    failure_code: str | None = None
    result: LoginResult | None = None
    with UnitOfWork(engine) as uow:
        db = uow.connection
        session_row = db.execute(
            select(
                device_sessions.c.session_id,
                device_sessions.c.user_id,
                device_sessions.c.issued_at,
                device_sessions.c.expires_at,
                device_sessions.c.revoked_at,
                device_sessions.c.revision,
            )
            .where(device_sessions.c.refresh_token_digest == digest)
            .with_for_update()
        ).mappings().one_or_none()

        if session_row is None:
            reused_row = db.execute(
                select(
                    device_sessions.c.session_id,
                    device_sessions.c.user_id,
                    device_sessions.c.revoked_at,
                    device_sessions.c.revision,
                )
                .where(device_sessions.c.previous_refresh_token_digest == digest)
                .with_for_update()
            ).mappings().one_or_none()
            if reused_row is None:
                raise IdentityError("refresh_token_invalid")
            _revoke_reused_session_in_uow(uow, reused_row)
            failure_code = "refresh_token_reused"
        else:
            if session_row["revoked_at"] is not None:
                raise IdentityError("refresh_token_revoked")
            now = db.scalar(select(func.clock_timestamp()))
            if now >= session_row["expires_at"]:
                raise IdentityError("refresh_token_expired")
            if now < session_row["issued_at"]:
                raise IdentityError("refresh_token_invalid")
            user_row = db.execute(
                select(
                    users.c.user_id,
                    users.c.display_name,
                    users.c.status,
                    user_credentials.c.username,
                )
                .select_from(
                    users.outerjoin(user_credentials, user_credentials.c.user_id == users.c.user_id)
                )
                .where(users.c.user_id == session_row["user_id"])
            ).mappings().one_or_none()
            if user_row is None or user_row["status"] != "active":
                raise IdentityError("identity_not_current")
            result = _rotate_session_tokens_in_uow(
                db,
                session_row=session_row,
                user_row=user_row,
                old_refresh_digest=digest,
                now=now,
            )

    if failure_code is not None:
        raise IdentityError(failure_code)
    assert result is not None
    return result


def revoke_session_by_refresh_token(
    engine: Engine,
    request: RevokeRefreshTokenRequest,
) -> RevokeRefreshTokenResult:
    """凭长刷新令牌吊销对应设备会话及短访问令牌（已吊销时幂等返回）。"""
    digest = refresh_token_digest(request.refresh_token)
    with UnitOfWork(engine) as uow:
        db = uow.connection
        row = db.execute(
            select(
                device_sessions.c.session_id,
                device_sessions.c.user_id,
                device_sessions.c.revision,
                device_sessions.c.revoked_at,
            )
            .where(
                or_(
                    device_sessions.c.refresh_token_digest == digest,
                    device_sessions.c.previous_refresh_token_digest == digest,
                )
            )
            .with_for_update()
        ).mappings().one_or_none()
        if row is None:
            raise IdentityError("refresh_token_invalid")
        if row["revoked_at"] is not None:
            return RevokeRefreshTokenResult(
                session_id=row["session_id"],
                revoked_at=row["revoked_at"],
            )
        next_revision = min(int(row["revision"]) + 1, MAX_REVISION)
        now = db.scalar(select(func.clock_timestamp()))
        db.execute(
            update(device_sessions)
            .where(device_sessions.c.session_id == row["session_id"])
            .values(revoked_at=now, revision=next_revision)
        )
        db.execute(
            delete(session_access_tokens).where(
                session_access_tokens.c.session_id == row["session_id"]
            )
        )
        uow.invalidate_auth_cache(all_entries=True)
        notify_in_uow(db, AGENT_STREAM_CHANNEL, "auth:*")
        notify_in_uow(db, SYNC_EVENTS_CHANNEL, "*")
        _record_auth_audit(
            db,
            user_id=row["user_id"],
            session_id=row["session_id"],
            action="auth.revoke",
            reason_code="session_revoked_by_refresh_token",
            target={"session_id": row["session_id"]},
        )
        return RevokeRefreshTokenResult(session_id=row["session_id"], revoked_at=now)


def logout_current_session(engine: Engine, actor: AuthenticatedActor) -> LogoutResult:
    """吊销当前设备会话并清理短访问令牌，同时广播认证失效通知。"""
    with UnitOfWork(engine) as uow:
        lock_current_subject(uow, actor)
        db = uow.connection
        row = db.execute(
            select(device_sessions.c.revision)
            .where(device_sessions.c.session_id == actor.session_id)
            .with_for_update()
        ).mappings().one()
        next_revision = int(row["revision"]) + 1
        if next_revision > MAX_REVISION:
            raise IdentityError("identity_not_current")
        now = db.scalar(select(func.clock_timestamp()))
        db.execute(
            update(device_sessions)
            .where(device_sessions.c.session_id == actor.session_id)
            .values(revoked_at=now, revision=next_revision)
        )
        db.execute(
            delete(session_access_tokens).where(
                session_access_tokens.c.session_id == actor.session_id
            )
        )
        uow.invalidate_auth_cache(all_entries=True)
        notify_in_uow(db, AGENT_STREAM_CHANNEL, "auth:*")
        notify_in_uow(db, SYNC_EVENTS_CHANNEL, "*")
        _record_auth_audit(
            db,
            user_id=actor.principal.subject_id,
            session_id=actor.session_id,
            action="auth.logout",
            reason_code="session_logged_out",
            target={"session_id": actor.session_id},
        )
        return LogoutResult(session_id=actor.session_id, revoked_at=now)
