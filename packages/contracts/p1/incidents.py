"""故障、通知策略与通知送达记录。"""

from typing import Literal

from pydantic import Field, model_validator

from packages.contracts.p0.decision_common import Contract, Identifier, Revision
from packages.contracts.p0.engineering_contracts import UtcTimestamp
from packages.contracts.p1.drift import DriftRecord
from packages.contracts.p1.probe_records import ObservedState, ProbeEntry, ProbePolicyRevision
from packages.contracts.p1.project_descriptor import ServiceKey


class Incident(Contract):
    incident_id: Identifier
    project_id: Identifier
    binding_id: Identifier
    environment_id: Identifier
    group_key: Identifier
    source: Literal["internal_http", "external_http", "drift"]
    reason: Identifier
    severity: Literal["critical", "warning"]
    impact: str
    policy_id: Identifier
    command_id: Identifier
    status: Literal["investigating", "observing", "resolved", "closed"]
    opened_at: UtcTimestamp
    updated_at: UtcTimestamp
    first_failed_at: UtcTimestamp
    owner_id: Identifier | None = None
    previous_id: Identifier | None = None
    revision: Revision = 1
    resolved_at: UtcTimestamp | None = None
    closed_at: UtcTimestamp | None = None
    drift_id: Identifier | None = None


class NotificationSettings(Contract):
    recipient_id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
    backup_id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
    delivery_seconds: int = Field(strict=True, ge=60, le=3600)
    ack_seconds: int = Field(strict=True, ge=60, le=86400)
    retry_seconds: int = Field(strict=True, ge=60, le=3600)
    cooldown_seconds: int = Field(strict=True, ge=0, le=86400)
    silence_until: UtcTimestamp | None = None

    @model_validator(mode="after")
    def distinct_contacts(self):
        if self.recipient_id == self.backup_id:
            raise ValueError("notification_backup_must_differ")
        return self


class NotificationPolicyRevision(Contract):
    policy_id: Identifier
    command_id: Identifier
    settings: NotificationSettings
    revision: Revision
    created_at: UtcTimestamp


class NotificationView(Contract):
    notification_id: Identifier
    recipient_id: Identifier
    change: Literal["opened", "escalated", "resolved", "closed"]
    status: Literal["pending", "unknown", "delivered", "failed", "suppressed"]
    created_at: UtcTimestamp
    delivered_at: UtcTimestamp | None
    acknowledged_at: UtcTimestamp | None
    acknowledged_by: Identifier | None
    attempts: Revision


class NotificationOverview(Contract):
    policy: NotificationPolicyRevision | None
    webhook_configured: bool
    can_manage: bool


class IncidentList(Contract):
    items: tuple[Incident, ...]
    can_manage: bool
    can_respond: bool
    can_request: bool
    can_approve: bool
    webhook_configured: bool


class IncidentDetail(Contract):
    incident: Incident
    services: tuple[ServiceKey, ...]
    probes: tuple[ProbeEntry, ...]
    policy: ProbePolicyRevision
    samples: tuple[ObservedState, ...]
    drift: DriftRecord | None
    recovery: tuple[str, ...]
    notifications: tuple[NotificationView, ...]
    deployment_id: Identifier | None
    active_operation_id: Identifier | None


class IncidentAction(Contract):
    action: Literal["claim", "close", "acknowledge"]
    notification_id: Identifier | None = None

    @model_validator(mode="after")
    def require_notification(self):
        if (self.action == "acknowledge") != (self.notification_id is not None):
            raise ValueError("notification_id_mismatch")
        return self


class IncidentActionResult(Contract):
    command_id: Identifier
    incident_id: Identifier
    action: Literal["claim", "close", "acknowledge"]
