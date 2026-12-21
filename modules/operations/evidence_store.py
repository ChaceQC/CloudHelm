"""在原观测或探测事务中更新两种粒度的峰值、末次状态和失败次数。"""

from datetime import timedelta

from sqlalchemy import case, delete, func
from sqlalchemy.dialects.postgresql import insert

from modules.operations.evidence_tables import evidence_logs, evidence_metrics
from packages.contracts.p1.evidence import LOG_INTERVAL, log_end

LOG_RETENTION = timedelta(hours=2)
MINUTE_RETENTION = timedelta(hours=24)
FIVE_MINUTE_RETENTION = timedelta(days=7)


def expire_evidence(connection, now, binding_id=None):
    # 有上报时按环境限量；维护任务还要清理已离线的环境。
    logs, metrics = evidence_logs.c, evidence_metrics.c
    batches = delete(evidence_logs).where(logs.at < now - LOG_RETENTION)
    points = delete(evidence_metrics).where(
        ((metrics.period_seconds == 60) & (metrics.at < now - MINUTE_RETENTION))
        | ((metrics.period_seconds == 300) & (metrics.at < now - FIVE_MINUTE_RETENTION)))
    if binding_id is not None:
        batches = batches.where(logs.binding_id == binding_id)
        points = points.where(metrics.binding_id == binding_id)
    connection.execute(batches)
    connection.execute(points)


def _aggregate(connection, binding_id, observed_at, samples):
    minute = observed_at.replace(second=0, microsecond=0)
    windows = ((60, minute), (300, minute.replace(minute=minute.minute // 5 * 5)))
    rows = [dict(binding_id=binding_id, last_at=observed_at, period_seconds=period, at=at, samples=1, **sample)
            for sample in samples for period, at in windows]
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
        }))


def record_services(connection, observation, evidence, now):
    binding_id = observation.binding_id
    start = log_end(observation.observed_at) - LOG_INTERVAL
    batches = [dict(binding_id=binding_id, service=item.service, at=start, gap=item.log_gap,
                    truncated=item.truncated, lines_json=[line.model_dump(mode="json") for line in item.logs])
               for item in evidence]
    # 迟到或重发的同一批日志只占一次存储，也只贡献一次资源采样。
    inserted = set(connection.scalars(insert(evidence_logs).values(batches).on_conflict_do_nothing()
                                      .returning(evidence_logs.c.service)))
    if not inserted:
        return
    samples = []
    for item in evidence:
        if item.service in inserted:
            state = observation.state.services[item.service].state
            samples.append(dict(source=item.service, state=state, cpu_millicores=item.cpu_millicores,
                memory_bytes=item.memory_bytes, failures=0,
                gap=state == "running" and (item.cpu_millicores is None or item.memory_bytes is None)))
    _aggregate(connection, binding_id, observation.observed_at, samples)
    expire_evidence(connection, now, binding_id)


def record_probe(connection, row, report):
    interval = timedelta(seconds=report.job.settings.interval_seconds)
    missed = row.observed_at is not None and report.observed_at - row.observed_at >= 2 * interval
    _aggregate(connection, row.binding_id, report.observed_at, [dict(source=row.source,
        duration_ms=report.result.duration_ms, failures=int(not report.result.passed), gap=missed)])
