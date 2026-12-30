"""用户身份查询、账号密码登录、一次性配对码登录、令牌刷新/吊销、自助改密与登出路由。"""

from typing import Annotated

from fastapi import APIRouter, Depends, Request

from database.uow import UnitOfWork
from modules.identity.actors import AuthenticatedActor
from modules.identity.authentication import current_identity
from modules.identity.password_auth import (
    change_user_password,
    exchange_pairing_code,
    issue_user_pairing_code,
    login_with_password,
    logout_current_session,
    refresh_session,
    revoke_session_by_refresh_token,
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
from .auth import control_actor, get_runtime
from .requests import strict_body

router = APIRouter(prefix="/api/auth", tags=["identity"])


@router.get("/me", response_model=CurrentIdentity, name="identity.current")
def current_session(request: Request, actor: Annotated[AuthenticatedActor, Depends(control_actor)]):
    with UnitOfWork(get_runtime(request).pools.control) as uow:
        return current_identity(uow, actor)


@router.post("/login", response_model=LoginResult, name="identity.login")
def password_login(
    request: Request,
    body: PasswordLoginRequest = Depends(strict_body(PasswordLoginRequest)),
):
    return login_with_password(get_runtime(request).pools.control, body)


@router.post("/pairing/exchange", response_model=LoginResult, name="identity.pairing_exchange")
def pairing_exchange(
    request: Request,
    body: PairingExchangeRequest = Depends(strict_body(PairingExchangeRequest)),
):
    return exchange_pairing_code(get_runtime(request).pools.control, body)


@router.post("/refresh", response_model=LoginResult, name="identity.refresh")
def refresh_tokens(
    request: Request,
    body: RefreshSessionRequest = Depends(strict_body(RefreshSessionRequest)),
):
    return refresh_session(get_runtime(request).pools.control, body)


@router.post("/revoke", response_model=RevokeRefreshTokenResult, name="identity.revoke")
def revoke_refresh_token(
    request: Request,
    body: RevokeRefreshTokenRequest = Depends(strict_body(RevokeRefreshTokenRequest)),
):
    return revoke_session_by_refresh_token(get_runtime(request).pools.control, body)


@router.post("/pairing-codes", response_model=PairingCodeResult, status_code=201, name="identity.pairing_issue")
def create_pairing_code(
    request: Request,
    actor: Annotated[AuthenticatedActor, Depends(control_actor)],
    body: IssuePairingCodeRequest = Depends(strict_body(IssuePairingCodeRequest)),
):
    return issue_user_pairing_code(get_runtime(request).pools.control, actor, body)


@router.post("/password", response_model=ChangePasswordResult, name="identity.password_change")
def update_password(
    request: Request,
    actor: Annotated[AuthenticatedActor, Depends(control_actor)],
    body: ChangePasswordRequest = Depends(strict_body(ChangePasswordRequest)),
):
    return change_user_password(get_runtime(request).pools.control, actor, body)


@router.post("/logout", response_model=LogoutResult, name="identity.logout")
def logout(
    request: Request,
    actor: Annotated[AuthenticatedActor, Depends(control_actor)],
):
    return logout_current_session(get_runtime(request).pools.control, actor)
