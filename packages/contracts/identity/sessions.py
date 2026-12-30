"""Public identity projections; authentication proofs are never request fields."""

from datetime import datetime
from typing import Annotated, Literal

from pydantic import Field, SecretStr, field_validator, model_validator

from packages.contracts.common.primitives import Contract, Identifier, Revision
from packages.contracts.identity.auth import Action

IDENTITY_SCHEMA_REVISION = "identity-r1"
MemberRole = Literal["developer", "reviewer", "tester", "deployment_approver"]
IdentityErrorCode = Literal[
    "authentication_required", "authentication_failed", "identity_not_current",
    "permission_denied", "role_action_denied", "delegation_not_current",
    "authorization_binding_mismatch", "policy_not_current", "recorded_actor_not_found",
    "invalid_credentials", "account_temporarily_locked", "password_not_configured",
    "password_too_short", "password_invalid",
    "pairing_code_invalid", "pairing_code_expired", "pairing_code_consumed",
    "refresh_token_invalid", "refresh_token_expired", "refresh_token_revoked", "refresh_token_reused",
]


class IdentityErrorResponse(Contract):
    code: IdentityErrorCode


class CurrentIdentity(Contract):
    schema_revision: Literal["identity-r1"] = IDENTITY_SCHEMA_REVISION
    user_id: Identifier
    display_name: str = Field(min_length=1, max_length=160)
    username: Annotated[str, Field(min_length=1, max_length=160)] | None = None
    session_id: Identifier
    expires_at: datetime
    access_expires_at: datetime

    @field_validator("expires_at", "access_expires_at")
    @classmethod
    def aware_expiry(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("timezone_required")
        return value


class RoleBindingView(Contract):
    binding_id: Identifier
    project_id: Identifier
    user_id: Identifier
    display_name: Annotated[str, Field(max_length=160)] | None = None
    role: MemberRole
    actions: tuple[Action, ...] = Field(min_length=1, max_length=20)
    revision: Revision
    revoked: bool

    @model_validator(mode="after")
    def distinct_actions(self) -> "RoleBindingView":
        if len(set(self.actions)) != len(self.actions):
            raise ValueError("duplicate_actions")
        return self


class RoleBindingPage(Contract):
    items: tuple[RoleBindingView, ...] = Field(max_length=100)
    next_cursor: Identifier | None = None


GrantableAction = Literal[
    "resource.read", "task.command", "task.cancel", "operation.query",
    "operation.stop", "operation.reconcile", "fact.archive",
    "workspace.write", "candidate.submit", "operation.request",
    "deployment.approve", "incident.respond", "incident.request", "incident.approve",
    "maintenance.request", "maintenance.approve", "actions.dispatch",
    "review.submit",
    "human_test.enter", "human_test.pass", "human_test.request_changes", "human_test.skip",
]


class GrantProjectRoleRequest(Contract):
    expected_project_revision: Revision
    expected_permission_revision: Revision
    user_id: Identifier
    role: MemberRole
    actions: tuple[GrantableAction, ...] = Field(min_length=1, max_length=20)

    @model_validator(mode="after")
    def distinct_actions(self) -> "GrantProjectRoleRequest":
        if len(set(self.actions)) != len(self.actions):
            raise ValueError("duplicate_actions")
        return self


class RevokeProjectRoleRequest(Contract):
    expected_project_revision: Revision
    expected_permission_revision: Revision
    binding_id: Identifier


class CreateUserRequest(Contract):
    user_id: Identifier
    display_name: str = Field(min_length=1, max_length=160)


class DisableUserRequest(Contract):
    user_id: Identifier


class RevokeSessionRequest(Contract):
    session_id: Identifier


MaintenanceAction = Literal[
    "maintenance.user.create", "maintenance.project.create",
    "maintenance.user.disable", "maintenance.session.revoke",
    "maintenance.user.set_password", "maintenance.pairing.issue",
]


class MaintenanceResource(Contract):
    resource_kind: Literal["user", "project", "device_session", "user_credential", "login_pairing_code"]
    resource_id: Identifier
    user_id: Identifier
    project_id: Identifier | None = None


ManagementRejectionCode = Literal[
    "resource_revision_conflict", "permission_revision_conflict", "target_user_not_current",
    "role_binding_not_found", "role_action_denied", "revision_limit_reached", "project_already_exists",
    "deployment_binding_not_found",
]


class MaintenanceResult(Contract):
    operation_id: Identifier
    outcome: Literal["created", "updated", "issued", "disabled", "revoked", "unchanged"]
    user_id: Identifier
    project_id: Identifier | None = None
    session_id: Identifier | None = None
    pairing_id: Identifier | None = None
    pairing_code: str | None = Field(default=None, max_length=32)
    lifetime_seconds: int | None = None
    expires_at: datetime | None = None


class SetPasswordRequest(Contract):
    user_id: Identifier
    username: str = Field(min_length=1, max_length=160)


class MaintenanceIssuePairingCodeRequest(Contract):
    user_id: Identifier
    lifetime_seconds: int = Field(default=2592000, strict=True, ge=60, le=2592000)
    code_ttl_seconds: int = Field(default=600, strict=True, ge=60, le=3600)


class PasswordLoginRequest(Contract):
    username: str = Field(min_length=1, max_length=160)
    password: SecretStr = Field(min_length=1, max_length=128)
    lifetime_seconds: int = Field(default=2592000, strict=True, ge=60, le=2592000)


class PairingExchangeRequest(Contract):
    pairing_code: str = Field(min_length=1, max_length=64)


class LoginResult(Contract):
    access_token: str = Field(min_length=1, max_length=128)
    access_expires_at: datetime
    refresh_token: str = Field(min_length=1, max_length=128)
    refresh_expires_at: datetime
    identity: CurrentIdentity

    @field_validator("access_expires_at", "refresh_expires_at")
    @classmethod
    def aware_expiry(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("timezone_required")
        return value


class RefreshSessionRequest(Contract):
    refresh_token: SecretStr = Field(min_length=1, max_length=128)


class RevokeRefreshTokenRequest(Contract):
    refresh_token: SecretStr = Field(min_length=1, max_length=128)


class RevokeRefreshTokenResult(Contract):
    session_id: Identifier
    revoked_at: datetime

    @field_validator("revoked_at")
    @classmethod
    def aware_revoked_at(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("timezone_required")
        return value


class IssuePairingCodeRequest(Contract):
    lifetime_seconds: int = Field(default=2592000, strict=True, ge=60, le=2592000)
    code_ttl_seconds: int = Field(default=600, strict=True, ge=60, le=3600)


class PairingCodeResult(Contract):
    pairing_id: Identifier
    pairing_code: str = Field(min_length=1, max_length=32)
    user_id: Identifier
    lifetime_seconds: int
    expires_at: datetime

    @field_validator("expires_at")
    @classmethod
    def aware_expiry(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("timezone_required")
        return value


class ChangePasswordRequest(Contract):
    current_password: SecretStr = Field(min_length=1, max_length=128)
    new_password: SecretStr = Field(min_length=1, max_length=128)


class ChangePasswordResult(Contract):
    user_id: Identifier
    password_updated_at: datetime

    @field_validator("password_updated_at")
    @classmethod
    def aware_updated_at(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("timezone_required")
        return value


class LogoutResult(Contract):
    session_id: Identifier
    revoked_at: datetime

    @field_validator("revoked_at")
    @classmethod
    def aware_revoked_at(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("timezone_required")
        return value
