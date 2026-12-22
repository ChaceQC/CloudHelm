"""节点只上报可公开的日志分类，不接收任意日志正文、路径或标签。"""

from datetime import datetime, timedelta
from typing import Literal

from pydantic import Field, StrictBool

from packages.contracts.p0.decision_common import Contract, Identifier
from packages.contracts.p0.engineering_contracts import UtcTimestamp
from packages.contracts.p1.probes import ProbeSource
from packages.contracts.p1.project_descriptor import ServiceKey

Service = ServiceKey
LOG_INTERVAL = timedelta(seconds=30)


def log_end(at: datetime) -> datetime:
    """上报之前最后一个完整的 30 秒时段的结束时刻。"""
    return at.replace(second=at.second // 30 * 30, microsecond=0)


class EvidenceLine(Contract):
    at: UtcTimestamp
    stream: Literal["stdout", "stderr"]
    message: str = Field(pattern=(
        r"^(?:HTTP (?:GET|HEAD|POST|PUT|PATCH|DELETE|OPTIONS) "
        r"(?:/|/health|/ready|/api/notes|/api/notes/:id|other) [1-5][0-9]{2}"
        r"|INFO|WARN|ERROR|FATAL|PANIC|STARTUP|SHUTDOWN|OTHER)$"
    ))


class ServiceSample(Contract):
    service: Service
    cpu_millicores: int | None = Field(strict=True, ge=0, le=2**53 - 1)
    memory_bytes: int | None = Field(strict=True, ge=0, le=2**53 - 1)
    logs: tuple[EvidenceLine, ...] = Field(max_length=128)
    truncated: StrictBool
    log_gap: StrictBool


class EvidenceMetric(Contract):
    at: UtcTimestamp
    period_seconds: Literal[60, 300]
    source: Service | ProbeSource
    samples: int
    state: Literal["running", "stopped"] | None = None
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
    logs: tuple[EvidenceLine, ...] = Field(max_length=500)
    events: tuple[EvidenceEvent, ...] = Field(max_length=100)
    metrics: tuple[EvidenceMetric, ...]
