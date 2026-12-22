"""已部署应用的只读探测输入和结果。"""

from typing import Annotated, Literal

from pydantic import Field, StrictBool, model_validator

from packages.contracts.p0.decision_common import Contract

ProbeSource = Literal["internal_http", "external_http"]
NoteId = Annotated[int, Field(strict=True, gt=0, le=9007199254740991)]


class ProbeSettings(Contract):
    source: ProbeSource
    check: Literal["note_id", "search_ids", "health", "ready", "site"]
    note_id: NoteId | None = None
    expected_ids: tuple[NoteId, NoteId] | None = None
    interval_seconds: int = Field(strict=True, ge=60, le=3600, multiple_of=60)
    timeout_seconds: int = Field(strict=True, ge=1, le=5)
    failure_threshold: int = Field(strict=True, ge=1, le=10)
    recovery_seconds: int = Field(strict=True, ge=60, le=3600, multiple_of=60)

    @model_validator(mode="after")
    def check_settings(self):
        if self.check == "site" and self.source != "internal_http":
            raise ValueError("site_probe_requires_internal_http")
        if (self.check == "note_id") != (self.note_id is not None):
            raise ValueError("probe_note_id_mismatch")
        if self.check == "search_ids":
            if self.source != "internal_http":
                raise ValueError("probe_search_requires_internal_http")
            if self.expected_ids is None or self.expected_ids[0] >= self.expected_ids[1]:
                raise ValueError("probe_search_ids_invalid")
        elif self.expected_ids is not None:
            raise ValueError("probe_search_ids_mismatch")
        if self.recovery_seconds < self.interval_seconds:
            raise ValueError("probe_recovery_too_short")
        return self

    @property
    def path(self) -> str:
        if self.check == "site":
            return "/"
        if self.check == "note_id":
            return f"/api/notes/{self.note_id}"
        if self.check == "search_ids":
            return "/api/notes?q=周报"
        return f"/{self.check}"


class ProbeResult(Contract):
    status_code: int | None = Field(strict=True, ge=100, le=599)
    duration_ms: int = Field(strict=True, ge=0)
    passed: StrictBool
    reason: Literal["ok", "http_status", "assertion_failed", "timeout", "unreachable",
                    "too_large", "invalid_response"]

    @model_validator(mode="after")
    def check_result(self):
        if self.passed != (self.reason == "ok"):
            raise ValueError("probe_result_mismatch")
        if self.reason in {"ok", "assertion_failed", "too_large"} and self.status_code != 200:
            raise ValueError("probe_status_mismatch")
        if (self.reason == "http_status") != (self.status_code not in (None, 200)):
            raise ValueError("probe_status_mismatch")
        return self
