"""查询已授权环境的一段历史。仅返回日志分类、指标和事件编号，不返回事件正文。"""

from datetime import UTC, datetime, timedelta

from sqlalchemy import and_, func, or_, select
from sqlalchemy.dialects.postgresql import distinct_on

from modules.collaboration.errors import TaskBoundaryError
from modules.delivery.deployment_store import lock_binding
from modules.delivery.deployment_tables import environment_revisions
from modules.operations.evidence_store import FIVE_MINUTE_RETENTION, LOG_RETENTION, MINUTE_RETENTION
from modules.operations.evidence_tables import evidence_logs, evidence_metrics
from modules.operations.tables import probe_policies
from modules.sync.tables import event_log
from packages.contracts.p1.evidence import (
    LOG_INTERVAL, EvidenceEvent, EvidenceLine, EvidenceMetric, EvidenceWindow, Service, log_end,
)


def _logs(connection, binding_id, service, since, until, now):
    start = log_end(since)
    stop = min(log_end(now), log_end(until - timedelta(microseconds=1)) + LOG_INTERVAL)
    logs = evidence_logs.c
    scope = (logs.binding_id == binding_id, logs.service == service, logs.at >= start, logs.at < stop,
             logs.at >= now - LOG_RETENTION)
    count, missing, truncated = connection.execute(select(
        func.count(), func.bool_or(logs.gap), func.bool_or(logs.truncated)).where(*scope)).one()
    gap = count < (stop - start) // LOG_INTERVAL or bool(missing)
    query = select(logs.lines_json).where(*scope).order_by(logs.at.desc()).execution_options(yield_per=8)
    lines, size = [], 2
    # 每次从最新批次开始读。达到查询上限后，不继续向 Hub 进程加载旧日志。
    with connection.execute(query) as batches:
        for batch in batches.scalars():
            for raw in reversed(batch):
                line = EvidenceLine.model_validate(raw)
                if not since <= line.at < until:
                    continue
                size += len(line.model_dump_json().encode("utf-8")) + 1
                if len(lines) == 500 or size > 1024**2:
                    return tuple(reversed(lines)), gap, True
                lines.append(line)
    return tuple(reversed(lines)), gap, bool(truncated)


def _metrics(connection, binding_id, service, since, until, now):
    # 交界处用完整的五分钟段，避免两种粒度重复计数。
    day = now - MINUTE_RETENTION
    switch = day.replace(minute=day.minute // 5 * 5, second=0, microsecond=0) + timedelta(minutes=5)
    m = evidence_metrics.c
    rows = connection.execute(select(evidence_metrics).where(
        m.binding_id == binding_id, m.source.in_((service, "internal_http", "external_http")),
        m.at >= max(since, now - FIVE_MINUTE_RETENTION), m.at < until, m.last_at < until,
        or_(and_(m.at < switch, m.period_seconds == 300), and_(m.at >= switch, m.period_seconds == 60))))
    points = {(row.at, row.source): row for row in rows}
    p = probe_policies.c
    # 窗口起点的有效策略和窗口中途的变更，分别决定机内、机外从何时起应有样本。
    initial = select(p.policy_id).ext(distinct_on(p.source)).where(
        p.binding_id == binding_id, p.created_at <= since).order_by(p.source, p.revision.desc())
    policies = iter(connection.execute(select(p.source, p.created_at, p.settings_json).where(
        p.binding_id == binding_id, p.created_at < until, or_(p.created_at > since, p.policy_id.in_(initial))
    ).order_by(p.created_at, p.revision)))
    policy = next(policies, None)
    intervals, due = {}, {}
    at = since.replace(second=0, microsecond=0)
    if at < since:
        at += timedelta(minutes=1)
    if at < switch and at.minute % 5:
        at += timedelta(minutes=5 - at.minute % 5)
    if at >= until:
        yield EvidenceMetric(at=since, period_seconds=300, source=service, samples=0, gap=True)
    while at < until:
        period = 300 if at < switch else 60
        end = at + timedelta(seconds=period)
        while policy and policy.created_at < min(end, until):
            interval = timedelta(seconds=policy.settings_json["interval_seconds"])
            intervals[policy.source] = interval
            due[policy.source] = max(since, policy.created_at) + interval
            policy = next(policies, None)
        for source in (service, "internal_http", "external_http"):
            row = points.get((at, source))
            if row:
                partial = source == service and end <= until and row.samples < period // 30
                yield EvidenceMetric(at=at, period_seconds=period, source=source, samples=row.samples,
                    state=row.state, cpu_millicores=row.cpu_millicores, memory_bytes=row.memory_bytes,
                    duration_ms=row.duration_ms, failures=row.failures, gap=row.gap or partial)
                if source in intervals:
                    due[source] = max(due[source], row.last_at + intervals[source])
            elif source == service or source in due and due[source] <= end <= until:
                yield EvidenceMetric(at=at, period_seconds=period, source=source, samples=0, gap=True)
                if source in intervals:
                    due[source] += ((end - due[source]) // intervals[source] + 1) * intervals[source]
        at = end


def read_window(connection, project_id, binding_id, service: Service, minutes=15, end_epoch=0) -> EvidenceWindow:
    """调用者检查当前身份的读取权限。这里核对项目归属，以免跨项目使用环境编号。"""
    lock_binding(connection, project_id, binding_id)
    now = connection.scalar(select(func.clock_timestamp()))
    until = datetime.fromtimestamp(end_epoch, UTC) if end_epoch else now
    if until > now:
        raise TaskBoundaryError("evidence_window_in_future", status_code=422)
    since = until - timedelta(minutes=minutes)
    logs, gap, truncated = _logs(connection, binding_id, service, since, until, now)
    events, revisions = event_log.c, environment_revisions.c
    operations = select(revisions.operation_id).where(revisions.binding_id == binding_id)
    query = select(events.created_at.label("at"), events.event_id, events.event_type).where(
        events.project_id == project_id, events.created_at >= since, events.created_at < until,
        or_(events.aggregate_id == binding_id, events.payload["binding_id"].astext == binding_id,
            and_(events.aggregate_kind == "deployment", events.aggregate_id.in_(operations))),
    ).order_by(events.created_at.desc(), events.event_id.desc()).limit(101)
    history = connection.execute(query).mappings().all()
    return EvidenceWindow(binding_id=binding_id, service=service, since=since, until=until,
        logs=logs, log_gap=gap, truncated=truncated or len(history) > 100,
        events=tuple(EvidenceEvent(**row) for row in reversed(history[:100])),
        metrics=tuple(_metrics(connection, binding_id, service, since, until, now)))
