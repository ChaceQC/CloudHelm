"""在原观测或探测事务中保存脱敏日志批次，并更新两种粒度的资源与多探针指标。"""

from __future__ import annotations

from datetime import timedelta
import re

from sqlalchemy import case, delete, func
from sqlalchemy.dialects.postgresql import insert

from modules.agent_runtime.source_context import safe_context_text
from modules.operations.evidence_tables import evidence_logs, evidence_metrics
from packages.contracts.operations.evidence import EvidenceLine, LOG_INTERVAL, MAX_EVIDENCE_LINE_CHARS, log_end

LOG_RETENTION = timedelta(hours=2)
MINUTE_RETENTION = timedelta(hours=24)
FIVE_MINUTE_RETENTION = timedelta(days=7)
_INLINE_SECRET_KV_RE = re.compile(
    r"(?i)(\b(?:password|passwd|secret|token|api[_-]?key|access[_-]?key|private[_-]?key|authorization|cookie)\b\s*[:=]\s*)"
    r"(\"[^\"]*\"|'[^']*'|[^\s,;]+)"
)


def probe_metric_source(probe_key: str) -> str:
    """将探针键映射为 evidence_metrics.source 的命名空间前缀。"""
    return f"probe:{probe_key}"[:160]


def sanitize_log_message(message: str) -> str:
    """对日志正文做二次脱敏、清除 NUL 字符并截断到长度上限。"""
    cleaned = message.replace("\x00", "")
    redacted = safe_context_text(cleaned)
    redacted = _INLINE_SECRET_KV_RE.sub(r"\1[REDACTED]", redacted)
    if len(redacted) > MAX_EVIDENCE_LINE_CHARS:
        return redacted[:MAX_EVIDENCE_LINE_CHARS]
    return redacted


def sanitize_evidence_line(line: EvidenceLine) -> EvidenceLine:
    """返回正文经过二次脱敏和长度裁剪的 EvidenceLine。"""
    redacted = sanitize_log_message(line.message)
    if redacted == line.message:
        return line
    return line.model_copy(update={"message": redacted})


def expire_evidence(connection, now, binding_id=None) -> dict[str, int]:
    """按窗口清理过期日志与两档聚合指标，拆分语句确保分别命中时间索引。"""
    logs, metrics = evidence_logs.c, evidence_metrics.c
    batches = delete(evidence_logs).where(logs.at < now - LOG_RETENTION)
    minute_points = delete(evidence_metrics).where(
        metrics.period_seconds == 60,
        metrics.at < now - MINUTE_RETENTION,
    )
    five_minute_points = delete(evidence_metrics).where(
        metrics.period_seconds == 300,
        metrics.at < now - FIVE_MINUTE_RETENTION,
    )
    if binding_id is not None:
        batches = batches.where(logs.binding_id == binding_id)
        minute_points = minute_points.where(metrics.binding_id == binding_id)
        five_minute_points = five_minute_points.where(metrics.binding_id == binding_id)
    deleted_logs = max(0, int(connection.execute(batches).rowcount or 0))
    deleted_minute = max(0, int(connection.execute(minute_points).rowcount or 0))
    deleted_five_minute = max(0, int(connection.execute(five_minute_points).rowcount or 0))
    return {
        "evidence_logs": deleted_logs,
        "evidence_metrics": deleted_minute + deleted_five_minute,
    }


def _aggregate(connection, binding_id, observed_at, samples):
    if not samples:
        return
    minute = observed_at.replace(second=0, microsecond=0)
    windows = ((60, minute), (300, minute.replace(minute=minute.minute // 5 * 5)))
    rows = [
        dict(binding_id=binding_id, last_at=observed_at, period_seconds=period, at=at, samples=1, **sample)
        for sample in samples
        for period, at in windows
    ]
    statement = insert(evidence_metrics).values(rows)
    current, new = evidence_metrics.c, statement.excluded
    connection.execute(statement.on_conflict_do_update(
        index_elements=[current.binding_id, current.period_seconds, current.at, current.source],
        set_={
            "samples": current.samples + 1,
            "last_at": func.greatest(current.last_at, new.last_at),
            "state": case((new.last_at > current.last_at, new.state), else_=current.state),
            "cpu_millicores": func.greatest(current.cpu_millicores, new.cpu_millicores),
            "memory_bytes": func.greatest(current.memory_bytes, new.memory_bytes),
            "duration_ms": func.greatest(current.duration_ms, new.duration_ms),
            "failures": current.failures + new.failures,
            "gap": current.gap | new.gap,
        },
    ))


def record_services(connection, observation, evidence, now):
    if not evidence:
        return
    binding_id = observation.binding_id
    start = log_end(observation.observed_at) - LOG_INTERVAL
    batches = [
        dict(
            binding_id=binding_id,
            service=item.service,
            at=start,
            gap=item.log_gap,
            truncated=item.truncated,
            lines_json=[sanitize_evidence_line(line).model_dump(mode="json") for line in item.logs],
        )
        for item in evidence
    ]
    # 迟到或重发的同一批日志只占一次存储，也只贡献一次资源采样。
    inserted = set(connection.scalars(
        insert(evidence_logs).values(batches).on_conflict_do_nothing().returning(evidence_logs.c.service)
    ))
    if not inserted:
        return
    samples = []
    for item in evidence:
        if item.service in inserted:
            state = observation.state.services[item.service].state
            samples.append(dict(
                source=item.service,
                state=state,
                cpu_millicores=item.cpu_millicores,
                memory_bytes=item.memory_bytes,
                failures=0,
                gap=state == "running" and (item.cpu_millicores is None or item.memory_bytes is None),
            ))
    _aggregate(connection, binding_id, observation.observed_at, samples)
    expire_evidence(connection, now, binding_id)


def record_probe(connection, row, report, gap_before: bool = False):
    source = probe_metric_source(report.job.probe_key)
    _aggregate(connection, row.binding_id, report.observed_at, [dict(
        source=source,
        duration_ms=report.result.duration_ms,
        failures=int(not report.result.passed),
        gap=bool(gap_before),
    )])
