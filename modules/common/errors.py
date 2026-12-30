"""全平台公开边界错误基类，仅保留稳定错误码和受控摘要字段。"""

from __future__ import annotations

import re

from packages.contracts.identity.sessions import (
    IdentityErrorCode,
    IdentityErrorResponse,
    ManagementRejectionCode,
)

_IDENTITY_STATUS_CODES: dict[str, int] = {
    "authentication_required": 401,
    "authentication_failed": 401,
    "identity_not_current": 403,
    "permission_denied": 403,
    "role_action_denied": 403,
    "delegation_not_current": 403,
    "authorization_binding_mismatch": 403,
    "policy_not_current": 403,
    "recorded_actor_not_found": 409,
    "invalid_credentials": 401,
    "account_temporarily_locked": 429,
    "password_not_configured": 403,
    "password_too_short": 422,
    "password_invalid": 422,
    "pairing_code_invalid": 401,
    "pairing_code_expired": 401,
    "pairing_code_consumed": 409,
    "refresh_token_invalid": 401,
    "refresh_token_expired": 401,
    "refresh_token_revoked": 401,
    "refresh_token_reused": 401,
}


class TaskBoundaryError(ValueError):
    """任务与控制面边界拒绝错误。"""

    def __init__(
        self,
        code: str,
        *,
        status_code: int = 409,
        object_ids: tuple[str, ...] = (),
        details: dict[str, object] | None = None,
    ) -> None:
        super().__init__(code)
        self.code = code
        self.status_code = status_code
        self.object_ids = object_ids
        self.details = dict(details) if details else {}

    def as_response(self) -> dict[str, object]:
        return {"code": self.code, "blocking_object_ids": list(self.object_ids)}


class BuildBoundaryError(TaskBoundaryError):
    """构建模块边界错误。"""


class RunDisqualified(TaskBoundaryError):
    """当前 Agent Run 已失去继续执行条件，必须立即停止。"""

    _stop_run = True


class ArtifactContentError(ValueError):
    """制品内容校验与归档存取错误。"""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


class ResourceError(Exception):
    """宿主资源与预留操作边界错误。"""

    def __init__(self, code: str) -> None:
        self.code = code if re.fullmatch(r"[a-z][a-z0-9_]{0,79}", code) else "resource_request_invalid"
        self.status_code = 404 if self.code == "resource_reservation_not_found" else 409
        super().__init__(self.code)


class IdentityError(Exception):
    """身份认证与权限核验错误。"""

    def __init__(self, code: IdentityErrorCode) -> None:
        if code not in _IDENTITY_STATUS_CODES:
            raise ValueError("unknown_identity_error")
        self.code = code
        self.status_code = _IDENTITY_STATUS_CODES[code]
        super().__init__(code)

    def as_response(self) -> IdentityErrorResponse:
        return IdentityErrorResponse(code=self.code)


class ManagementRejection(Exception):
    """已授权管理请求触发的业务拒绝，结果可按原样保存并重放。"""

    def __init__(self, code: ManagementRejectionCode) -> None:
        self.code = code
        super().__init__(code)


class SyncBoundaryError(RuntimeError):
    """增量同步边界错误。"""

    def __init__(self, code: str, status_code: int = 409) -> None:
        super().__init__(code)
        self.code = code
        self.status_code = status_code


class WorkspaceFileError(ValueError):
    """工作区路径与文件系统安全操作错误。"""

    def __init__(self, code: str, *, details: dict[str, object] | None = None) -> None:
        self.code = code
        self.details = dict(details) if details else {}
        super().__init__(code)
