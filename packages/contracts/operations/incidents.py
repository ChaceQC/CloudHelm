"""故障、可配置通知渠道、通知策略与通知送达记录契约。"""

from __future__ import annotations

import re
from typing import Annotated, Literal

from pydantic import Field, SecretStr, StrictBool, field_validator, model_validator

from packages.contracts.common.primitives import Contract, Digest, Identifier, Revision
from packages.contracts.common.references import UtcTimestamp
from packages.contracts.operations.drift import DriftRecord
from packages.contracts.operations.probes import ObservedState, ProbeEntry, ProbePolicyRevision
from packages.contracts.projects.descriptor import ServiceKey

NotificationChannelType = Literal["webhook", "slack", "feishu", "dingtalk", "wecom", "email_smtp"]
NotificationSigningMode = Literal["none", "hmac_sha256", "feishu_v2", "dingtalk_v2"]
IncidentSource = Literal["internal_http", "external_http", "internal_tcp", "external_tcp", "drift", "container"]

MAX_NOTIFICATION_SECRET_BYTES = 16_384
_HEADER_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
_EMAIL_RE = re.compile(r"^[^@\s\x00]+@[^@\s\x00]+\.[^@\s\x00]+$")
_HTTP_URL_RE = re.compile(r"^https?://[^\s\x00]{1,1000}$")
_HOST_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,252}$")


class Incident(Contract):
    incident_id: Identifier
    project_id: Identifier
    binding_id: Identifier
    environment_id: Identifier
    group_key: Identifier
    source: IncidentSource
    reason: Identifier
    severity: Literal["critical", "warning"]
    impact: str
    policy_id: Identifier | None = None
    command_id: Identifier | None = None
    affected_services: tuple[ServiceKey, ...] = Field(default=(), max_length=16)
    status: Literal["investigating", "observing", "resolved", "closed"]
    opened_at: UtcTimestamp
    updated_at: UtcTimestamp
    first_failed_at: UtcTimestamp
    owner_id: Identifier | None = None
    owner_display_name: Annotated[str, Field(max_length=160)] | None = None
    previous_id: Identifier | None = None
    revision: Revision = 1
    resolved_at: UtcTimestamp | None = None
    closed_at: UtcTimestamp | None = None
    drift_id: Identifier | None = None
    confirmed_plan_id: Identifier | None = None
    confirmed_operation_id: Identifier | None = None
    confirmed_release_id: Identifier | None = None
    confirmed_services: tuple[ServiceKey, ...] = Field(default=(), max_length=16)


class CreateNotificationChannelRequest(Contract):
    name: str = Field(min_length=1, max_length=80)
    channel_type: NotificationChannelType
    target_url: str | None = Field(default=None, min_length=1, max_length=1024)
    allow_private_network: StrictBool = False
    auth_header_name: str | None = Field(default=None, min_length=1, max_length=64)
    signing_mode: NotificationSigningMode = "none"
    smtp_host: str | None = Field(default=None, min_length=1, max_length=255)
    smtp_port: int | None = Field(default=None, strict=True, ge=1, le=65535)
    smtp_username: str | None = Field(default=None, min_length=1, max_length=255)
    smtp_from: str | None = Field(default=None, min_length=3, max_length=255)
    smtp_to: tuple[str, ...] = Field(default=(), max_length=16)
    smtp_use_tls: StrictBool = True
    secret: SecretStr | None = None
    timeout_seconds: int = Field(default=10, strict=True, ge=1, le=30)
    max_retries: int = Field(default=3, strict=True, ge=0, le=10)
    enabled: StrictBool = True

    @field_validator("target_url")
    @classmethod
    def check_url(cls, value: str | None) -> str | None:
        if value is not None and not _HTTP_URL_RE.fullmatch(value):
            raise ValueError("notification_channel_url_invalid")
        return value

    @field_validator("auth_header_name")
    @classmethod
    def check_header(cls, value: str | None) -> str | None:
        if value is not None and not _HEADER_NAME_RE.fullmatch(value):
            raise ValueError("notification_channel_header_invalid")
        return value

    @field_validator("smtp_host")
    @classmethod
    def check_smtp_host(cls, value: str | None) -> str | None:
        if value is not None and not _HOST_RE.fullmatch(value):
            raise ValueError("notification_channel_smtp_invalid")
        return value

    @field_validator("smtp_from")
    @classmethod
    def check_smtp_from(cls, value: str | None) -> str | None:
        if value is not None and not _EMAIL_RE.fullmatch(value):
            raise ValueError("notification_channel_smtp_invalid")
        return value

    @field_validator("smtp_to")
    @classmethod
    def check_smtp_to(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        for item in values:
            if not _EMAIL_RE.fullmatch(item):
                raise ValueError("notification_channel_smtp_invalid")
        return values

    @model_validator(mode="after")
    def validate_channel(self) -> "CreateNotificationChannelRequest":
        if self.secret is not None:
            raw = self.secret.get_secret_value()
            if not raw or "\x00" in raw or "\r" in raw or "\n" in raw:
                raise ValueError("notification_channel_secret_invalid")
            if len(raw.encode("utf-8")) > MAX_NOTIFICATION_SECRET_BYTES:
                raise ValueError("notification_channel_secret_too_large")
        if self.channel_type == "email_smtp":
            if self.target_url is not None:
                raise ValueError("notification_channel_url_unsupported")
            if not self.smtp_host or self.smtp_port is None or not self.smtp_from or not self.smtp_to:
                raise ValueError("notification_channel_smtp_required")
        else:
            if not self.target_url:
                raise ValueError("notification_channel_url_required")
            if self.signing_mode != "none" and self.secret is None:
                raise ValueError("notification_channel_secret_required")
            if self.auth_header_name is not None and self.secret is None:
                raise ValueError("notification_channel_secret_required")
        return self


class NotificationChannelView(Contract):
    channel_id: Identifier
    project_id: Identifier
    binding_id: Identifier | None = None
    name: str = Field(min_length=1, max_length=80)
    channel_type: NotificationChannelType
    target_url_display: str | None = None
    allow_private_network: StrictBool = False
    auth_header_name: str | None = None
    signing_mode: NotificationSigningMode = "none"
    smtp_host: str | None = None
    smtp_port: int | None = None
    smtp_from: str | None = None
    smtp_to: tuple[str, ...] = ()
    smtp_use_tls: StrictBool = True
    has_secret: StrictBool = False
    secret_sha256: Digest | None = None
    timeout_seconds: int = 10
    max_retries: int = 3
    enabled: StrictBool = True
    created_by: Identifier
    created_at: UtcTimestamp
    updated_at: UtcTimestamp


class NotificationChannelListView(Contract):
    items: tuple[NotificationChannelView, ...] = Field(default=(), max_length=128)


class NotificationTestResult(Contract):
    channel_id: Identifier
    channel_type: NotificationChannelType
    delivered: StrictBool
    status_code: int | None = None
    detail: str
    tested_at: UtcTimestamp


class NotificationSettings(Contract):
    recipient_id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
    backup_id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
    delivery_seconds: int = Field(strict=True, ge=60, le=3600)
    ack_seconds: int = Field(strict=True, ge=60, le=86400)
    retry_seconds: int = Field(strict=True, ge=60, le=3600)
    cooldown_seconds: int = Field(strict=True, ge=0, le=86400)
    silence_until: UtcTimestamp | None = None
    channel_ids: tuple[Identifier, ...] = Field(default=(), max_length=16)

    @model_validator(mode="after")
    def distinct_contacts(self):
        if self.recipient_id == self.backup_id:
            raise ValueError("notification_backup_must_differ")
        if len(set(self.channel_ids)) != len(self.channel_ids):
            raise ValueError("notification_channel_ids_duplicate")
        return self


class NotificationPolicyRevision(Contract):
    policy_id: Identifier
    command_id: Identifier
    settings: NotificationSettings
    revision: Revision
    created_at: UtcTimestamp


class NotificationView(Contract):
    notification_id: Identifier
    channel_id: Identifier = "default"
    recipient_id: Identifier
    recipient_display_name: Annotated[str, Field(max_length=160)] | None = None
    change: Literal["opened", "escalated", "resolved", "closed"]
    status: Literal["pending", "unknown", "delivered", "failed", "suppressed"]
    created_at: UtcTimestamp
    delivered_at: UtcTimestamp | None
    acknowledged_at: UtcTimestamp | None
    acknowledged_by: Identifier | None
    acknowledged_by_display_name: Annotated[str, Field(max_length=160)] | None = None
    attempts: Revision


class NotificationOverview(Contract):
    policy: NotificationPolicyRevision | None
    channels: tuple[NotificationChannelView, ...] = ()
    channels_configured: bool
    can_manage: bool


class IncidentList(Contract):
    items: tuple[Incident, ...]
    can_manage: bool
    can_respond: bool
    can_request: bool
    can_approve: bool
    channels_configured: bool


class IncidentDetail(Contract):
    incident: Incident
    services: tuple[ServiceKey, ...]
    probes: tuple[ProbeEntry, ...]
    policy: ProbePolicyRevision | None = None
    samples: tuple[ObservedState, ...]
    drift: DriftRecord | None
    recovery: tuple[str, ...]
    notifications: tuple[NotificationView, ...]
    deployment_id: Identifier | None
    active_operation_id: Identifier | None
    confirmed_plan_id: Identifier | None = None
    confirmed_operation_id: Identifier | None = None
    confirmed_release_id: Identifier | None = None
    confirmed_services: tuple[ServiceKey, ...] = Field(default=(), max_length=16)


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
