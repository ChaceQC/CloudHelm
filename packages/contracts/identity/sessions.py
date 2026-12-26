"""Public identity projections; authentication proofs are never request fields."""

from datetime import datetime
from typing import Annotated, Literal

from pydantic import Field, field_validator, model_validator

from packages.contracts.common.primitives import Contract, Identifier, Revision
from packages.contracts.identity.auth import Action

IDENTITY_SCHEMA_REVISION = "identity-r1"
MemberRole = Literal["developer", "reviewer", "tester", "deployment_approver"]
IdentityErrorCode = Literal[
    "authentication_required", "authentication_failed", "identity_not_current",
    "permission_denied", "role_action_denied", "delegation_not_current",
    "authorization_binding_mismatch", "policy_not_current", "recorded_actor_not_found",
]


class IdentityErrorResponse(Contract):
    code: IdentityErrorCode


class CurrentIdentity(Contract):
    schema_revision: Literal["identity-r1"] = IDENTITY_SCHEMA_REVISION
    user_id: Identifier
    display_name: str = Field(min_length=1, max_length=160)
    session_id: Identifier
    expires_at: datetime

    @field_validator("expires_at")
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


class IssueSessionRequest(Contract):
    user_id: Identifier
    credential_file: str = Field(min_length=1, max_length=4096)
    lifetime_seconds: int = Field(default=28800, strict=True, ge=60, le=2592000)


class DisableUserRequest(Contract):
    user_id: Identifier


class RevokeSessionRequest(Contract):
    session_id: Identifier


MaintenanceAction = Literal[
    "maintenance.user.create", "maintenance.project.create", "maintenance.session.issue",
    "maintenance.user.disable", "maintenance.session.revoke",
]


class MaintenanceResource(Contract):
    resource_kind: Literal["user", "project", "device_session"]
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
    outcome: Literal["created", "issued", "disabled", "revoked", "unchanged"]
    user_id: Identifier
    project_id: Identifier | None = None
    session_id: Identifier | None = None
    credential_file: str | None = Field(default=None, max_length=4096)
    expires_at: datetime | None = None
