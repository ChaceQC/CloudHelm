"""Read-only Hub stack health summary for Desktop and operators (secret-free)."""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from packages.contracts.p0.decision_common import Contract, Identifier
from packages.contracts.p0.engineering_contracts import UtcTimestamp


class StackDatabaseHealth(Contract):
    ready: bool
    installation_id: Identifier | None = None
    business_revision: str | None = None
    application_version: str | None = None


class StackWorkerHealth(Contract):
    online: bool
    detail: Literal["lock_active", "lock_not_held", "lock_unavailable", "unsupported_platform"]


class StackResourceHostHealth(Contract):
    configured: bool
    reachable: bool


class StackRemoteChannelHealth(Contract):
    target_count: int = Field(ge=0, strict=True)
    online_target_count: int = Field(ge=0, strict=True)
    stale_target_count: int = Field(ge=0, strict=True)


class StackHealthView(Contract):
    status: Literal["healthy", "degraded"]
    checked_at: UtcTimestamp
    database: StackDatabaseHealth
    worker: StackWorkerHealth
    resource_host: StackResourceHostHealth
    remote_channel: StackRemoteChannelHealth
    engineering_registered: bool
    hub_monitor_configured: bool
    warnings: tuple[Identifier, ...] = Field(default=(), max_length=32)
