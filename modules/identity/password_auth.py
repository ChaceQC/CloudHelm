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
from sqlalchemy import func, insert, select, update
from sqlalchemy.engine import Engine

from database.notifications import AGENT_STREAM_CHANNEL, SYNC_EVENTS_CHANNEL, notify_in_uow
from database.uow import UnitOfWork, require_transaction
from modules.common.errors import IdentityError
from modules.identity.actors import AuthenticatedActor
from modules.identity.authentication import TOKEN_PREFIX, _token_digest
from modules.identity.grants import MAX_REVISION
from modules.identity.locking import lock_current_subject
from modules.identity.tables import audit_records, device_sessions, login_pairing_codes, user_credentials, users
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
    lifetime_seconds: int,
    now: datetime,
) -> LoginResult:
    require_transaction(connection)
    session_id = uuid4().hex
    token = TOKEN_PREFIX + secrets.token_urlsafe(32)
    digest = _token_digest(SecretStr(token))
    expires_at = now + timedelta(seconds=lifetime_seconds)
    connection.execute(insert(device_sessions).values(
        session_id=session_id,
        user_id=user_id,
        token_digest=digest,
        issued_at=now,
        expires_at=expires_at,
        revision=1,
    ))
    return LoginResult(
        token=token,
        identity=CurrentIdentity(
            user_id=user_id,
            display_name=display_name,
            session_id=session_id,
            expires_at=expires_at,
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
            )
            .join(users, users.c.user_id == login_pairing_codes.c.user_id)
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
        _record_auth_audit(
            db,
            user_id=actor.principal.subject_id,
            session_id=actor.session_id,
            action="auth.password.change",
            reason_code="password_changed",
            target={"user_id": actor.principal.subject_id},
        )
        return ChangePasswordResult(user_id=actor.principal.subject_id, password_updated_at=now)


def logout_current_session(engine: Engine, actor: AuthenticatedActor) -> LogoutResult:
    """吊销当前设备会话并广播认证失效通知。"""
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
