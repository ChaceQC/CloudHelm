"""通用日志取证与实时日志流契约（脱敏截断后的真实日志行，兼容 TTY 与多探针指标）。"""

from datetime import datetime, timedelta
from typing import Literal

from pydantic import Field, StrictBool, model_validator

from packages.contracts.common.primitives import Contract, Identifier
from packages.contracts.common.references import UtcTimestamp
from packages.contracts.projects.descriptor import ServiceKey

Service = ServiceKey
LOG_INTERVAL = timedelta(seconds=30)
LogLevel = Literal["DEBUG", "INFO", "WARN", "ERROR", "FATAL", "OTHER"]
LogStream = Literal["stdout", "stderr", "tty"]
MAX_EVIDENCE_LINE_CHARS = 2048


def log_end(at: datetime) -> datetime:
    """上报之前最后一个完整的 30 秒时段的结束时刻。"""
    return at.replace(second=at.second // 30 * 30, microsecond=0)


class EvidenceLine(Contract):
    at: UtcTimestamp
    stream: LogStream
    level: LogLevel = "INFO"
    message: str = Field(max_length=MAX_EVIDENCE_LINE_CHARS)


class ServiceSample(Contract):
    service: Service
    cpu_millicores: int | None = Field(strict=True, ge=0, le=2**53 - 1)
    memory_bytes: int | None = Field(strict=True, ge=0, le=2**53 - 1)
    logs: tuple[EvidenceLine, ...] = Field(max_length=256)
    truncated: StrictBool
    log_gap: StrictBool


class EvidenceBatch(Contract):
    samples: tuple[ServiceSample, ...] = Field(min_length=1, max_length=16)

    @model_validator(mode="after")
    def distinct_services(self) -> "EvidenceBatch":
        if len({item.service for item in self.samples}) != len(self.samples):
            raise ValueError("remote_evidence_service_duplicate")
        return self


class EvidenceMetric(Contract):
    at: UtcTimestamp
    period_seconds: Literal[60, 300]
    source: str = Field(min_length=1, max_length=160)
    samples: int
    state: Literal["running", "stopped", "completed"] | None = None
    cpu_millicores: int | None = None
    memory_bytes: int | None = None
    duration_ms: int | None = None
    failures: int = 0
    gap: bool


class EvidenceEvent(Contract):
    at: UtcTimestamp
    event_id: Identifier
    event_type: Identifier


class EvidenceWindow(Contract):
    binding_id: Identifier
    service: Service
    since: UtcTimestamp
    until: UtcTimestamp
    truncated: bool
    log_gap: bool
    logs: tuple[EvidenceLine, ...] = Field(max_length=1000)
    events: tuple[EvidenceEvent, ...] = Field(max_length=100)
    metrics: tuple[EvidenceMetric, ...]


class ServiceLogTailResponse(Contract):
    binding_id: Identifier
    service: Service
    lines: tuple[EvidenceLine, ...] = Field(default=(), max_length=1000)
    truncated: bool = False
    log_gap: bool = False
    source: Literal["live_node", "stored_evidence"] = "stored_evidence"
