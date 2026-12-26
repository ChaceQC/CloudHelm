"""项目首页轻量概览契约，包含权限、计数、环境引用与同步游标。"""

from typing import Literal

from pydantic import Field

from packages.contracts.common.primitives import Contract, Digest, Identifier, Revision
from packages.contracts.common.references import UtcTimestamp
from packages.contracts.deployments.records import ObservationStatus
from packages.contracts.identity.auth import Action
from packages.contracts.projects.settings import ProjectView

OVERVIEW_SCHEMA = "overview-r1"


class ProjectOverviewCounts(Contract):
    tasks_total: int = Field(default=0, strict=True, ge=0)
    tasks_active: int = Field(default=0, strict=True, ge=0)
    environments_total: int = Field(default=0, strict=True, ge=0)
    releases_total: int = Field(default=0, strict=True, ge=0)
    plans_total: int = Field(default=0, strict=True, ge=0)
    plans_pending_approval: int = Field(default=0, strict=True, ge=0)
    incidents_open: int = Field(default=0, strict=True, ge=0)
    config_todos_open: int = Field(default=0, strict=True, ge=0)
    human_tests_pending: int = Field(default=0, strict=True, ge=0)


class ProjectEnvironmentRef(Contract):
    binding_id: Identifier
    environment_id: Identifier
    target_id: Identifier | None = None
    revision: Revision = 0
    digest: Digest
    live_release_id: Identifier | None = None
    active_operation_id: Identifier | None = None
    active_delivery_id: Identifier | None = None
    confirmed_delivery_id: Identifier | None = None
    version_status: Literal["uninitialized", "confirmed", "mixed", "unknown"] = "uninitialized"
    observation_status: ObservationStatus = "missing"


class ProjectOverview(Contract):
    schema_revision: Literal["overview-r1"] = OVERVIEW_SCHEMA
    stream_id: Identifier
    cursor: Revision
    permission_revision: Revision
    captured_at: UtcTimestamp
    project: ProjectView
    available_actions: tuple[Action, ...] = Field(default=(), max_length=32)
    counts: ProjectOverviewCounts
    environments: tuple[ProjectEnvironmentRef, ...] = Field(default=(), max_length=128)
