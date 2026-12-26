"""已部署应用的通用只读探测输入和结果（支持 HTTP/TCP、多服务、多探针与自定义断言）。"""

from __future__ import annotations

import re
from typing import Literal

from pydantic import Field, StrictBool, field_validator, model_validator

from packages.contracts.common.primitives import Contract, Identifier, Revision
from packages.contracts.common.references import UtcTimestamp
from packages.contracts.operations.drift import DriftRecord
from packages.contracts.projects.descriptor import ServiceKey

ProbeSource = Literal["internal_http", "external_http", "internal_tcp", "external_tcp"]
ProbeKind = Literal["http", "tcp"]
ProbeHttpMethod = Literal["GET", "HEAD"]
ProbeGapReason = Literal[
    "missed_window",
    "node_unreachable",
    "sampler_error",
    "worker_restart",
    "executor_changed",
    "policy_disabled",
    "expired",
]

_HEADER_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
_JSON_PATH_RE = re.compile(r"^[A-Za-z0-9_.-]{1,128}$")
_EXTERNAL_URL_RE = re.compile(r"^(?:https?|tcp)://[^\s\x00]{1,500}$")


class ProbeSettings(Contract):
    probe_key: Identifier = "default"
    source: ProbeSource
    kind: ProbeKind = "http"
    service: ServiceKey
    port: int = Field(strict=True, ge=1, le=65535)
    path: str | None = Field(default="/", min_length=1, max_length=256)
    method: ProbeHttpMethod = "GET"
    headers: dict[str, str] = Field(default_factory=dict, max_length=16)
    expected_statuses: tuple[int, ...] = Field(default=(200,), min_length=1, max_length=16)
    body_contains: str | None = Field(default=None, min_length=1, max_length=256)
    json_assertions: dict[str, str | int | float | bool | None] | None = Field(default=None, max_length=16)
    external_url: str | None = Field(default=None, min_length=1, max_length=512)
    interval_seconds: int = Field(default=60, strict=True, ge=15, le=3600)
    timeout_seconds: int = Field(default=5, strict=True, ge=1, le=30)
    failure_threshold: int = Field(default=3, strict=True, ge=1, le=10)
    recovery_seconds: int = Field(default=60, strict=True, ge=15, le=3600)
    enabled: StrictBool = True

    @field_validator("path")
    @classmethod
    def check_path(cls, value: str | None) -> str | None:
        if value is not None and (not value.startswith("/") or any(ch in value for ch in "\r\n\x00 ")):
            raise ValueError("probe_path_invalid")
        return value

    @field_validator("expected_statuses")
    @classmethod
    def check_statuses(cls, values: tuple[int, ...]) -> tuple[int, ...]:
        if any(not (100 <= code <= 599) for code in values) or len(set(values)) != len(values):
            raise ValueError("probe_expected_statuses_invalid")
        return values

    @field_validator("headers")
    @classmethod
    def check_headers(cls, headers: dict[str, str]) -> dict[str, str]:
        for key, val in headers.items():
            if not _HEADER_NAME_RE.fullmatch(key) or len(val) > 512 or any(ch in val for ch in "\r\n\x00"):
                raise ValueError("probe_header_invalid")
        return headers

    @field_validator("json_assertions")
    @classmethod
    def check_json_assertions(
        cls, value: dict[str, str | int | float | bool | None] | None,
    ) -> dict[str, str | int | float | bool | None] | None:
        if value is None:
            return None
        for key in value:
            if not _JSON_PATH_RE.fullmatch(key):
                raise ValueError("probe_json_assertion_path_invalid")
        return value

    @field_validator("external_url")
    @classmethod
    def check_external_url(cls, value: str | None) -> str | None:
        if value is not None and not _EXTERNAL_URL_RE.fullmatch(value):
            raise ValueError("probe_external_url_invalid")
        return value

    @model_validator(mode="before")
    @classmethod
    def sync_kind_from_source(cls, data: object) -> object:
        if not isinstance(data, dict):
            return data
        updated = dict(data)
        source = updated.get("source")
        if source in {"internal_tcp", "external_tcp"}:
            updated.setdefault("kind", "tcp")
            if "path" not in updated:
                updated["path"] = None
        elif source in {"internal_http", "external_http"}:
            updated.setdefault("kind", "http")
        return updated

    @model_validator(mode="after")
    def check_settings(self) -> "ProbeSettings":
        expected_kind = "tcp" if self.source.endswith("_tcp") else "http"
        if self.kind != expected_kind:
            raise ValueError("probe_source_kind_mismatch")
        if self.kind == "http":
            if self.path is None:
                raise ValueError("probe_http_path_required")
        else:
            if self.path is not None or self.headers or self.body_contains is not None or self.json_assertions:
                raise ValueError("probe_tcp_http_fields_unsupported")
        if self.source.startswith("external_"):
            if self.external_url is None:
                raise ValueError("probe_external_url_required")
            if self.kind == "http" and not self.external_url.startswith(("http://", "https://")):
                raise ValueError("probe_external_url_scheme_invalid")
            if self.kind == "tcp" and not self.external_url.startswith("tcp://"):
                raise ValueError("probe_external_url_scheme_invalid")
        elif self.external_url is not None:
            raise ValueError("probe_internal_external_url_unsupported")
        if self.recovery_seconds < self.interval_seconds:
            raise ValueError("probe_recovery_too_short")
        return self


class ProbeResult(Contract):
    status_code: int | None = Field(default=None, strict=True, ge=100, le=599)
    duration_ms: int = Field(strict=True, ge=0)
    passed: StrictBool
    reason: Literal[
        "ok", "http_status", "assertion_failed", "timeout", "unreachable",
        "too_large", "invalid_response", "tcp_refused",
    ]

    @model_validator(mode="after")
    def check_result(self) -> "ProbeResult":
        if self.passed != (self.reason == "ok"):
            raise ValueError("probe_result_mismatch")
        if self.reason == "http_status" and self.status_code is None:
            raise ValueError("probe_status_mismatch")
        return self


TRIAL_SECONDS = 120


class ProbePolicyRevision(Contract):
    command_id: Identifier
    policy_id: Identifier
    probe_key: Identifier = "default"
    revision: Revision
    settings: ProbeSettings
    created_at: UtcTimestamp


class ProbeTrial(Contract):
    command_id: Identifier
    trial_id: Identifier
    probe_key: Identifier = "default"
    settings: ProbeSettings
    created_at: UtcTimestamp
    result: ProbeResult | None = None
    expired: bool = False


class ProbeJob(Contract):
    binding_id: Identifier
    probe_key: Identifier = "default"
    plan_id: Identifier | None = None
    policy_id: Identifier | None = None
    trial_id: Identifier | None = None
    sequence: Revision = Field(ge=1)
    settings: ProbeSettings
    scheduled_at: UtcTimestamp | None = None
    expires_at: UtcTimestamp | None = None

    @model_validator(mode="after")
    def one_source(self):
        if (self.policy_id is None) == (self.trial_id is None):
            raise ValueError("probe_job_identity_invalid")
        if self.probe_key != self.settings.probe_key:
            raise ValueError("probe_job_key_mismatch")
        return self


class ProbeReport(Contract):
    job: ProbeJob
    observed_at: UtcTimestamp
    result: ProbeResult


class ObservedState(Contract):
    policy_id: Identifier
    sequence: Revision
    executor_instance: Identifier | None
    generation: Revision | None
    observed_at: UtcTimestamp
    received_at: UtcTimestamp
    result: ProbeResult
    scheduled_at: UtcTimestamp | None = None
    gap_before: StrictBool = False
    gap_reason: ProbeGapReason | None = None
    sampler_error: str | None = Field(default=None, max_length=256)


class ProbeEntry(Contract):
    probe_key: Identifier = "default"
    source: ProbeSource
    available: bool
    policy: ProbePolicyRevision | None
    trial: ProbeTrial | None
    latest: ObservedState | None
    last_success_at: UtcTimestamp | None
    coverage: Literal["current", "stale", "missing"]
    next_scheduled_at: UtcTimestamp | None = None
    gap_reason: ProbeGapReason | None = None
    last_gap_at: UtcTimestamp | None = None
    consecutive_gaps: int = Field(default=0, strict=True, ge=0)
    last_sampler_error: str | None = Field(default=None, max_length=256)


class ProbeOverview(Contract):
    can_manage: bool
    entries: tuple[ProbeEntry, ...]
    drift: DriftRecord | None
