"""用户为一个环境设置的自动执行范围。"""

from typing import Literal

from pydantic import Field, field_validator

from packages.contracts.p0.decision_common import Contract, Identifier, Revision
from packages.contracts.p0.engineering_contracts import UtcTimestamp
from packages.contracts.p0.resource_contracts import ResourceVector
from packages.contracts.p1.source_requests import normalize_target_branch


class EnvironmentScope(Contract):
    source_id: Identifier
    target_branch: str
    actions: tuple[Literal["deploy", "restart", "rollback", "repair"], ...] = Field(min_length=1, max_length=4)
    configuration_plan_id: Identifier | None = None
    resources: ResourceVector
    migration: Literal["none", "alembic"]
    expires_at: UtcTimestamp

    _branch = field_validator("target_branch")(normalize_target_branch)

    @field_validator("resources")
    @classmethod
    def positive_limits(cls, limits: ResourceVector) -> ResourceVector:
        if min(limits.memory_mib, limits.cpu_millicores, limits.disk_bytes, limits.pids) <= 0:
            raise ValueError("deployment_resource_limit_required")
        return limits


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
