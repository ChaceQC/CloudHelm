"""用户为一个环境设置的自动执行范围。"""

from typing import Literal

from pydantic import Field, field_validator

from packages.contracts.common.primitives import Contract, Identifier, Revision
from packages.contracts.common.references import UtcTimestamp
from packages.contracts.execution.resources import ResourceVector
from packages.contracts.projects.sources import normalize_target_branch


PreauthorizationAction = Literal["deploy", "restart", "rollback", "repair", "backup"]


class EnvironmentScope(Contract):
    source_id: Identifier
    target_branch: str
    actions: tuple[PreauthorizationAction, ...] = Field(min_length=1, max_length=5)
    configuration_plan_id: Identifier | None = None
    resources: ResourceVector
    migration: Literal["none", "alembic"]
    expires_at: UtcTimestamp

    _branch = field_validator("target_branch")(normalize_target_branch)

    @field_validator("actions")
    @classmethod
    def distinct_actions(cls, actions: tuple[PreauthorizationAction, ...]) -> tuple[PreauthorizationAction, ...]:
        if len(set(actions)) != len(actions):
            raise ValueError("environment_authorization_actions_duplicate")
        return actions

    @field_validator("resources")
    @classmethod
    def positive_limits(cls, limits: ResourceVector) -> ResourceVector:
        if min(limits.memory_mib, limits.cpu_millicores, limits.disk_bytes, limits.pids) <= 0:
            raise ValueError("deployment_resource_limit_required")
        return limits


class PreauthorizationSummary(Contract):
    revision: Revision = Field(ge=1)
    command_id: Identifier
    granted_by: Identifier
    source_id: Identifier
    target_branch: str = Field(min_length=1, max_length=200)
    actions: tuple[PreauthorizationAction, ...] = Field(min_length=1, max_length=5)
    configuration_plan_id: Identifier | None = None
    migration: Literal["none", "alembic"]
    resources: ResourceVector
    expires_at: UtcTimestamp


class SetEnvironmentAuthorization(Contract):
    expected_revision: Revision
    scope: EnvironmentScope | None


class EnvironmentAuthorization(Contract):
    project_id: Identifier
    binding_id: Identifier
    revision: Revision = 0
    command_id: Identifier | None = None
    scope: EnvironmentScope | None = None
    updated_by: Identifier | None = None
    updated_at: UtcTimestamp | None = None
