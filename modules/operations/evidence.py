"""查询已授权环境的运行证据窗口、脱敏服务日志尾部与实时增量日志游标。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import and_, func, or_, select
from sqlalchemy.dialects.postgresql import distinct_on

from modules.collaboration.errors import TaskBoundaryError
from modules.delivery.deployment_tables import environment_bindings, environment_revisions
from modules.operations.evidence_store import (
    FIVE_MINUTE_RETENTION,
    LOG_RETENTION,
    MINUTE_RETENTION,
    probe_metric_source,
    sanitize_evidence_line,
)
from modules.operations.evidence_tables import evidence_logs, evidence_metrics
from modules.operations.tables import probe_policies
from modules.sync.tables import event_log
from packages.contracts.operations.evidence import (
    EvidenceEvent,
    EvidenceLine,
    EvidenceMetric,
    EvidenceWindow,
    LOG_INTERVAL,
    LogLevel,
    LogStream,
    Service,
    ServiceLogTailResponse,
    log_end,
)

_MAX_WINDOW_LOG_LINES = 1000
_MAX_TAIL_LINES = 1000
_INCREMENTAL_LOOKBACK = timedelta(minutes=2)


def _require_binding(connection, project_id: str, binding_id: str) -> None:
    found = connection.scalar(
        select(environment_bindings.c.binding_id).where(
            environment_bindings.c.project_id == project_id,
            environment_bindings.c.binding_id == binding_id,
        )
    )
    if found is None:
        raise TaskBoundaryError("environment_binding_not_found", status_code=404)


def _logs(connection, binding_id: str, service: str, since: datetime, until: datetime, now: datetime):
    start = log_end(since)
    stop = min(log_end(now), log_end(until - timedelta(microseconds=1)) + LOG_INTERVAL)
    logs = evidence_logs.c
    scope = (
        logs.binding_id == binding_id,
        logs.service == service,
        logs.at >= start,
        logs.at < stop,
        logs.at >= now - LOG_RETENTION,
    )
    count, missing, truncated = connection.execute(
        select(func.count(), func.bool_or(logs.gap), func.bool_or(logs.truncated)).where(*scope)
    ).one()
    gap = count < (stop - start) // LOG_INTERVAL or bool(missing)
    query = select(logs.lines_json).where(*scope).order_by(logs.at.desc()).execution_options(yield_per=8)
    lines: list[EvidenceLine] = []
    size = 2
    # 从最新批次向前读，达到数量或字节上限立即停止加载更早批次。
    with connection.execute(query) as batches:
        for batch in batches.scalars():
            for raw in reversed(batch):
                line = sanitize_evidence_line(EvidenceLine.model_validate(raw))
                if not since <= line.at < until:
                    continue
                size += len(line.model_dump_json().encode("utf-8")) + 1
                if len(lines) == _MAX_WINDOW_LOG_LINES or size > 1024**2:
                    return tuple(reversed(lines)), gap, True
                lines.append(line)
    return tuple(reversed(lines)), gap, bool(truncated)


def _metrics(connection, binding_id: str, service: str, since: datetime, until: datetime, now: datetime):
    # 交界处对齐完整的五分钟段，避免两种粒度重复计数。
    day = now - MINUTE_RETENTION
    switch = day.replace(minute=day.minute // 5 * 5, second=0, microsecond=0) + timedelta(minutes=5)
    m = evidence_metrics.c
    rows = connection.execute(
        select(evidence_metrics).where(
            m.binding_id == binding_id,
            or_(
                m.source == service,
                m.source.like("probe:%"),
            ),
            m.at >= max(since, now - FIVE_MINUTE_RETENTION),
            m.at < until,
            m.last_at < until,
            or_(and_(m.at < switch, m.period_seconds == 300), and_(m.at >= switch, m.period_seconds == 60)),
        )
    )
    points = {(row.at, row.source): row for row in rows}

    p = probe_policies.c
    initial = (
        select(p.policy_id)
        .ext(distinct_on(p.probe_key))
        .where(p.binding_id == binding_id, p.created_at <= since)
        .order_by(p.probe_key, p.revision.desc())
    )
    policy_rows = list(
        connection.execute(
            select(p.probe_key, p.created_at, p.settings_json)
            .where(
                p.binding_id == binding_id,
                p.created_at < until,
                or_(p.created_at > since, p.policy_id.in_(initial)),
            )
            .order_by(p.created_at, p.revision)
        )
    )
    probe_sources = sorted(
        {probe_metric_source(row.probe_key) for row in policy_rows}
        | {source for _, source in points if source != service}
    )
    ordered_sources = (service, *probe_sources)

    policies = iter(policy_rows)
    policy = next(policies, None)
    intervals: dict[str, timedelta] = {}
    due: dict[str, datetime] = {}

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
            source_key = probe_metric_source(policy.probe_key)
            if policy.settings_json.get("enabled", True):
                interval = timedelta(seconds=policy.settings_json["interval_seconds"])
                intervals[source_key] = interval
                due[source_key] = max(since, policy.created_at) + interval
            else:
                intervals.pop(source_key, None)
                due.pop(source_key, None)
            policy = next(policies, None)

        for source in ordered_sources:
            row = points.get((at, source))
            if row:
                partial = source == service and end <= until and row.samples < period // 30
                yield EvidenceMetric(
                    at=at,
                    period_seconds=period,
                    source=source,
                    samples=row.samples,
                    state=row.state,
                    cpu_millicores=row.cpu_millicores,
                    memory_bytes=row.memory_bytes,
                    duration_ms=row.duration_ms,
                    failures=row.failures,
                    gap=row.gap or partial,
                )
                if source in intervals:
                    due[source] = max(due[source], row.last_at + intervals[source])
            elif source == service or (source in due and due[source] <= end <= until):
                yield EvidenceMetric(at=at, period_seconds=period, source=source, samples=0, gap=True)
                if source in intervals:
                    due[source] += ((end - due[source]) // intervals[source] + 1) * intervals[source]
        at = end


def read_window(connection, project_id, binding_id, service: Service, minutes=15, end_epoch=0) -> EvidenceWindow:
    """调用者校验当前身份读取权限；这里核对项目归属，避免跨项目访问环境证据。"""
    _require_binding(connection, project_id, binding_id)
    now = connection.scalar(select(func.clock_timestamp()))
    until = datetime.fromtimestamp(end_epoch, UTC) if end_epoch else now
    if until > now:
        raise TaskBoundaryError("evidence_window_in_future", status_code=422)
    since = until - timedelta(minutes=minutes)
    logs, gap, truncated = _logs(connection, binding_id, service, since, until, now)
    events, revisions = event_log.c, environment_revisions.c
    operations = select(revisions.operation_id).where(revisions.binding_id == binding_id)
    query = (
        select(events.created_at.label("at"), events.event_id, events.event_type)
        .where(
            events.project_id == project_id,
            events.created_at >= since,
            events.created_at < until,
            or_(
                events.aggregate_id == binding_id,
                events.payload["binding_id"].astext == binding_id,
                and_(events.aggregate_kind == "deployment", events.aggregate_id.in_(operations)),
            ),
        )
        .order_by(events.created_at.desc(), events.event_id.desc())
        .limit(101)
    )
    history = connection.execute(query).mappings().all()
    return EvidenceWindow(
        binding_id=binding_id,
        service=service,
        since=since,
        until=until,
        logs=logs,
        log_gap=gap,
        truncated=truncated or len(history) > 100,
        events=tuple(EvidenceEvent(**row) for row in reversed(history[:100])),
        metrics=tuple(_metrics(connection, binding_id, service, since, until, now)),
    )


def _line_matches(line: EvidenceLine, *, level: LogLevel | None, stream: LogStream | None) -> bool:
    if level is not None and line.level != level:
        return False
    if stream is not None and line.stream != stream:
        return False
    return True


def tail_service_logs(
    connection,
    project_id: str,
    binding_id: str,
    service: Service,
    tail: int = 200,
    *,
    level: LogLevel | None = None,
    stream: LogStream | None = None,
) -> ServiceLogTailResponse:
    """读取指定服务最近 N 行脱敏日志（按时间正序排列）。"""
    response, _, _ = read_service_logs_batch(
        connection,
        project_id,
        binding_id,
        service,
        tail=tail,
        level=level,
        stream=stream,
    )
    return response


def read_service_logs_batch(
    connection,
    project_id: str,
    binding_id: str,
    service: Service,
    *,
    tail: int = 200,
    after_batch_at: datetime | None = None,
    seen_batches: set[datetime] | None = None,
    level: LogLevel | None = None,
    stream: LogStream | None = None,
) -> tuple[ServiceLogTailResponse, datetime | None, tuple[datetime, ...]]:
    """支持初始尾部读取与增量游标拉取：首次返回最近 tail 行，后续按批次正序推送新入库日志。"""
    if not 1 <= tail <= _MAX_TAIL_LINES:
        raise TaskBoundaryError("log_tail_out_of_range", status_code=422)
    _require_binding(connection, project_id, binding_id)
    now = connection.scalar(select(func.clock_timestamp()))
    logs = evidence_logs.c
    retention_floor = now - LOG_RETENTION

    if after_batch_at is None:
        query = (
            select(logs.at, logs.lines_json, logs.truncated, logs.gap)
            .where(
                logs.binding_id == binding_id,
                logs.service == service,
                logs.at >= retention_floor,
            )
            .order_by(logs.at.desc())
            .execution_options(yield_per=8)
        )
        collected: list[EvidenceLine] = []
        batch_times: list[datetime] = []
        any_gap = False
        any_truncated = False
        latest_batch: datetime | None = None
        reached_limit = False

        with connection.execute(query) as rows:
            for row in rows:
                if latest_batch is None:
                    latest_batch = row.at
                batch_times.append(row.at)
                any_gap = any_gap or bool(row.gap)
                any_truncated = any_truncated or bool(row.truncated)
                for raw in reversed(row.lines_json):
                    line = sanitize_evidence_line(EvidenceLine.model_validate(raw))
                    if not _line_matches(line, level=level, stream=stream):
                        continue
                    if len(collected) >= tail:
                        reached_limit = True
                        break
                    collected.append(line)
                if reached_limit:
                    break

        response = ServiceLogTailResponse(
            binding_id=binding_id,
            service=service,
            lines=tuple(reversed(collected)),
            truncated=any_truncated or reached_limit,
            log_gap=any_gap,
            source="stored_evidence",
        )
        return response, latest_batch, tuple(batch_times)

    # 增量轮询：读取晚于游标或近 2 分钟窗口内尚未推送的批次（按时间正序）。
    seen = seen_batches or set()
    scan_floor = max(retention_floor, after_batch_at - _INCREMENTAL_LOOKBACK)
    query = (
        select(logs.at, logs.lines_json, logs.truncated, logs.gap)
        .where(
            logs.binding_id == binding_id,
            logs.service == service,
            logs.at >= scan_floor,
        )
        .order_by(logs.at.asc())
    )
    new_lines: list[EvidenceLine] = []
    new_batches: list[datetime] = []
    latest_batch = after_batch_at
    any_gap = False
    any_truncated = False

    for row in connection.execute(query):
        if row.at in seen:
            continue
        new_batches.append(row.at)
        if row.at > latest_batch:
            latest_batch = row.at
        any_gap = any_gap or bool(row.gap)
        any_truncated = any_truncated or bool(row.truncated)
        for raw in row.lines_json:
            line = sanitize_evidence_line(EvidenceLine.model_validate(raw))
            if not _line_matches(line, level=level, stream=stream):
                continue
            if len(new_lines) >= _MAX_TAIL_LINES:
                any_truncated = True
                break
            new_lines.append(line)
        if len(new_lines) >= _MAX_TAIL_LINES:
            break

    response = ServiceLogTailResponse(
        binding_id=binding_id,
        service=service,
        lines=tuple(new_lines),
        truncated=any_truncated,
        log_gap=any_gap,
        source="stored_evidence",
    )
    return response, latest_batch, tuple(new_batches)
