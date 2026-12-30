"""基于数据库的双令牌认证：短访问令牌校验、TTL 配置与当前身份查询。"""

from __future__ import annotations

import hashlib
import os
import re

from pydantic import SecretStr
from sqlalchemy import func, select

from database.uow import UnitOfWork
from modules.common.errors import IdentityError
from modules.identity.actors import AuthenticatedActor, _authenticated_actor
from modules.identity.tables import device_sessions, session_access_tokens, user_credentials, users
from packages.contracts.identity.sessions import CurrentIdentity

ACCESS_TOKEN_PREFIX = "cha1_"
REFRESH_TOKEN_PREFIX = "chr1_"
_ACCESS_TOKEN_PATTERN = re.compile(re.escape(ACCESS_TOKEN_PREFIX) + r"[A-Za-z0-9_-]{43}\Z")
_REFRESH_TOKEN_PATTERN = re.compile(re.escape(REFRESH_TOKEN_PREFIX) + r"[A-Za-z0-9_-]{43}\Z")

DEFAULT_ACCESS_TOKEN_TTL_SECONDS = 900
MIN_ACCESS_TOKEN_TTL_SECONDS = 60
MAX_ACCESS_TOKEN_TTL_SECONDS = 3600

DEFAULT_REFRESH_TOKEN_TTL_SECONDS = 2592000
MIN_REFRESH_TOKEN_TTL_SECONDS = 60
MAX_REFRESH_TOKEN_TTL_SECONDS = 2592000


def _read_ttl_seconds(env_name: str, *, default: int, minimum: int, maximum: int) -> int:
    raw = os.environ.get(env_name)
    if raw is None or not raw.strip():
        return default
    text = raw.strip()
    if not text.isascii() or not text.isdigit():
        raise ValueError(f"{env_name.lower()}_invalid")
    value = int(text)
    if not minimum <= value <= maximum:
        raise ValueError(f"{env_name.lower()}_out_of_range")
    return value


def access_token_ttl_seconds() -> int:
    """读取短访问令牌有效期（秒），默认 900，允许 60..3600。"""
    return _read_ttl_seconds(
        "CLOUDHELM_ACCESS_TOKEN_TTL_SECONDS",
        default=DEFAULT_ACCESS_TOKEN_TTL_SECONDS,
        minimum=MIN_ACCESS_TOKEN_TTL_SECONDS,
        maximum=MAX_ACCESS_TOKEN_TTL_SECONDS,
    )


def refresh_token_ttl_seconds() -> int:
    """读取长刷新令牌有效期（秒），默认 2592000，允许 60..2592000。"""
    return _read_ttl_seconds(
        "CLOUDHELM_REFRESH_TOKEN_TTL_SECONDS",
        default=DEFAULT_REFRESH_TOKEN_TTL_SECONDS,
        minimum=MIN_REFRESH_TOKEN_TTL_SECONDS,
        maximum=MAX_REFRESH_TOKEN_TTL_SECONDS,
    )


def access_token_digest(bearer: SecretStr) -> bytes:
    """校验短访问令牌格式（cha1_...）并返回 SHA-256 摘要。"""
    if not isinstance(bearer, SecretStr):
        raise IdentityError("authentication_required")
    value = bearer.get_secret_value()
    if not _ACCESS_TOKEN_PATTERN.fullmatch(value):
        raise IdentityError("authentication_failed")
    return hashlib.sha256(value.encode("ascii")).digest()


def refresh_token_digest(token: SecretStr) -> bytes:
    """校验长刷新令牌格式（chr1_...）并返回 SHA-256 摘要。"""
    if not isinstance(token, SecretStr):
        raise IdentityError("refresh_token_invalid")
    value = token.get_secret_value()
    if not _REFRESH_TOKEN_PATTERN.fullmatch(value):
        raise IdentityError("refresh_token_invalid")
    return hashlib.sha256(value.encode("ascii")).digest()


def authenticate_current(uow: UnitOfWork, bearer: SecretStr) -> AuthenticatedActor:
    """通过短访问令牌核验当前会话、有效时间及用户状态。"""
    digest = access_token_digest(bearer)
    row = uow.connection.execute(
        select(
            device_sessions.c.session_id,
            device_sessions.c.user_id,
            device_sessions.c.revision,
            device_sessions.c.issued_at.label("session_issued_at"),
            device_sessions.c.expires_at.label("session_expires_at"),
            device_sessions.c.revoked_at,
            session_access_tokens.c.issued_at.label("access_issued_at"),
            session_access_tokens.c.expires_at.label("access_expires_at"),
            users.c.status,
            user_credentials.c.username,
            func.clock_timestamp().label("checked_at"),
        )
        .select_from(
            session_access_tokens
            .join(device_sessions, device_sessions.c.session_id == session_access_tokens.c.session_id)
            .join(users, users.c.user_id == device_sessions.c.user_id)
            .outerjoin(user_credentials, user_credentials.c.user_id == users.c.user_id)
        )
        .where(session_access_tokens.c.token_digest == digest)
    ).mappings().one_or_none()
    if row is None or row["status"] != "active":
        raise IdentityError("authentication_failed")
    checked_at = row["checked_at"]
    if (
        row["revoked_at"] is not None
        or not row["access_issued_at"] <= checked_at < row["access_expires_at"]
        or not row["session_issued_at"] <= checked_at < row["session_expires_at"]
    ):
        raise IdentityError("authentication_failed")
    return _authenticated_actor(
        row["user_id"],
        row["session_id"],
        row["revision"],
        username=row["username"],
        access_expires_at=row["access_expires_at"],
    )


def current_identity(uow: UnitOfWork, actor: AuthenticatedActor) -> CurrentIdentity:
    """锁定并读取当前已登录用户的身份信息和会话/短令牌到期时间。"""
    from modules.identity.locking import lock_current_subject

    lock_current_subject(uow, actor)
    row = uow.connection.execute(
        select(
            users.c.user_id,
            users.c.display_name,
            user_credentials.c.username,
            device_sessions.c.session_id,
            device_sessions.c.expires_at,
        )
        .select_from(
            users
            .join(device_sessions, users.c.user_id == device_sessions.c.user_id)
            .outerjoin(user_credentials, user_credentials.c.user_id == users.c.user_id)
        )
        .where(device_sessions.c.session_id == actor.session_id)
    ).mappings().one()
    access_expires_at = actor.access_expires_at
    if access_expires_at is None:
        access_expires_at = uow.connection.scalar(
            select(session_access_tokens.c.expires_at)
            .where(session_access_tokens.c.session_id == actor.session_id)
            .order_by(session_access_tokens.c.expires_at.desc())
            .limit(1)
        )
    if access_expires_at is None:
        access_expires_at = row["expires_at"]
    return CurrentIdentity(
        user_id=row["user_id"],
        display_name=row["display_name"],
        username=row["username"],
        session_id=row["session_id"],
        expires_at=row["expires_at"],
        access_expires_at=access_expires_at,
    )
