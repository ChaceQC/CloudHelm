"""可配置的数据保留窗口清理任务：定期分批清理 DBOS 历史工作流、证据与高频业务表。"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
import logging
import os
from typing import TypedDict

from dbos import DBOS, WorkflowSerializationFormat
from sqlalchemy import BigInteger, cast, delete, exists, func, or_, select, true, tuple_, update
from sqlalchemy.engine import Connection, Engine

from database.tables import runtime_baseline
from database.uow import UnitOfWork
from modules.agent_runtime.tables import agent_run_stream_chunks, agent_runs
from modules.delivery.deployment_tables import target_observations
from modules.delivery.remote_tables import remote_samples
from modules.operations.evidence_store import expire_evidence
from modules.operations.tables import (
    drift_records,
    incidents,
    notification_attempts,
    notification_outbox,
    probe_samples,
)
from modules.sync.tables import dispatch_events, outbox, streams
from modules.workflow.preflight import DATA_RETENTION_WORKFLOW, UNBOUND_EPHEMERAL_WORKFLOWS
from modules.workflow.tables import autopilot_jobs
from modules.workflow.version import APPLICATION_NAME

logger = logging.getLogger(__name__)

_engine: Engine | None = None
_client = None

_TERMINAL_DBOS_STATUSES = ("SUCCESS", "ERROR", "CANCELLED")
_TERMINAL_AGENT_RUN_STATES = ("succeeded", "failed", "interrupted")
_TERMINAL_NOTIFICATION_STATUSES = ("delivered", "failed", "suppressed")
_BLOCKED_RECONCILIATION_STATUSES = ("query_pending", "manual_required")
_PROBE_MIN_KEEP_SAMPLES = 16
_PROBE_MIN_RETENTION = timedelta(hours=24)
_SCHEDULE_FRESH_WINDOW_SECONDS = 300
_MIN_BATCH_SIZE = 1
_MAX_BATCH_SIZE = 5000
_MIN_MAX_BATCHES = 1
_MAX_MAX_BATCHES = 200


class RetentionSummary(TypedDict, total=False):
    dbos_scheduled_workflows: int
    dbos_business_workflows: int
    evidence_logs: int
    evidence_metrics: int
    drift_records: int
    delivery_target_observations: int
    probe_samples: int
    delivery_remote_samples: int
    agent_run_stream_chunks: int
    outbox: int
    sync_dispatch_events: int
    notification_attempts: int


def _validate_int_range(name: str, value: int, *, minimum: int, maximum: int | None = None) -> None:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"retention_{name}_invalid")
    if value < minimum or (maximum is not None and value > maximum):
        raise ValueError(f"retention_{name}_out_of_range")


def _read_env_int(values: Mapping[str, str], env_name: str, default: int) -> int:
    raw = values.get(env_name)
    if raw is None or not raw.strip():
        return default
    try:
        return int(raw.strip())
    except ValueError:
        raise ValueError(f"retention_env_invalid:{env_name}") from None


@dataclass(frozen=True, slots=True)
class RetentionPolicy:
    """高频业务表与 DBOS 历史工作流的保留窗口和分批清理参数。"""

    dbos_scheduled_hours: int = 24
    dbos_workflow_days: int = 7
    observations_days: int = 7
    probe_samples_days: int = 7
    remote_samples_hours: int = 24
    stream_chunks_days: int = 7
    outbox_hours: int = 24
    sync_events_days: int = 7
    notification_attempts_days: int = 30
    batch_size: int = 500
    max_batches_per_table: int = 20

    def __post_init__(self) -> None:
        _validate_int_range("dbos_scheduled_hours", self.dbos_scheduled_hours, minimum=1)
        _validate_int_range("dbos_workflow_days", self.dbos_workflow_days, minimum=1)
        _validate_int_range("observations_days", self.observations_days, minimum=1)
        _validate_int_range("probe_samples_days", self.probe_samples_days, minimum=1)
        _validate_int_range("remote_samples_hours", self.remote_samples_hours, minimum=1)
        _validate_int_range("stream_chunks_days", self.stream_chunks_days, minimum=1)
        _validate_int_range("outbox_hours", self.outbox_hours, minimum=1)
        _validate_int_range("sync_events_days", self.sync_events_days, minimum=1)
        _validate_int_range("notification_attempts_days", self.notification_attempts_days, minimum=1)
        _validate_int_range("batch_size", self.batch_size, minimum=_MIN_BATCH_SIZE, maximum=_MAX_BATCH_SIZE)
        _validate_int_range(
            "max_batches_per_table",
            self.max_batches_per_table,
            minimum=_MIN_MAX_BATCHES,
            maximum=_MAX_MAX_BATCHES,
        )
        # 探针样本保留窗口不得短于 24 小时，严格大于单探针最大 3600 秒恢复观察窗。
        if self.probe_samples_retention < _PROBE_MIN_RETENTION:
            raise ValueError("retention_probe_samples_below_minimum")

    @property
    def dbos_scheduled_retention(self) -> timedelta:
        return timedelta(hours=self.dbos_scheduled_hours)

    @property
    def dbos_workflow_retention(self) -> timedelta:
        return timedelta(days=self.dbos_workflow_days)

    @property
    def observations_retention(self) -> timedelta:
        return timedelta(days=self.observations_days)

    @property
    def probe_samples_retention(self) -> timedelta:
        return timedelta(days=self.probe_samples_days)

    @property
    def remote_samples_retention(self) -> timedelta:
        return timedelta(hours=self.remote_samples_hours)

    @property
    def stream_chunks_retention(self) -> timedelta:
        return timedelta(days=self.stream_chunks_days)

    @property
    def outbox_retention(self) -> timedelta:
        return timedelta(hours=self.outbox_hours)

    @property
    def sync_events_retention(self) -> timedelta:
        return timedelta(days=self.sync_events_days)

    @property
    def notification_attempts_retention(self) -> timedelta:
        return timedelta(days=self.notification_attempts_days)

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> RetentionPolicy:
        values = os.environ if environ is None else environ
        return cls(
            dbos_scheduled_hours=_read_env_int(values, "CLOUDHELM_RETENTION_DBOS_SCHEDULED_HOURS", 24),
            dbos_workflow_days=_read_env_int(values, "CLOUDHELM_RETENTION_DBOS_WORKFLOW_DAYS", 7),
            observations_days=_read_env_int(values, "CLOUDHELM_RETENTION_OBSERVATIONS_DAYS", 7),
            probe_samples_days=_read_env_int(values, "CLOUDHELM_RETENTION_PROBE_SAMPLES_DAYS", 7),
            remote_samples_hours=_read_env_int(values, "CLOUDHELM_RETENTION_REMOTE_SAMPLES_HOURS", 24),
            stream_chunks_days=_read_env_int(values, "CLOUDHELM_RETENTION_STREAM_CHUNKS_DAYS", 7),
            outbox_hours=_read_env_int(values, "CLOUDHELM_RETENTION_OUTBOX_HOURS", 24),
            sync_events_days=_read_env_int(values, "CLOUDHELM_RETENTION_SYNC_EVENTS_DAYS", 7),
            notification_attempts_days=_read_env_int(values, "CLOUDHELM_RETENTION_NOTIFICATION_ATTEMPTS_DAYS", 30),
            batch_size=_read_env_int(values, "CLOUDHELM_RETENTION_BATCH_SIZE", 500),
            max_batches_per_table=_read_env_int(values, "CLOUDHELM_RETENTION_MAX_BATCHES", 20),
        )


def _normalize_utc(value: datetime | None) -> datetime:
    if value is None:
        return datetime.now(UTC)
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _schedule_fresh(scheduled_at: datetime, *, now: datetime) -> bool:
    scheduled = _normalize_utc(scheduled_at)
    return scheduled - timedelta(seconds=5) <= now < scheduled + timedelta(seconds=_SCHEDULE_FRESH_WINDOW_SECONDS)


def _active_business_workflow_ids(connection_or_engine: Connection | Engine) -> set[str]:
    def _load(connection: Connection) -> set[str]:
        active_autopilot = connection.scalars(
            select(autopilot_jobs.c.workflow_id).where(
                autopilot_jobs.c.state.in_(("queued", "running"))
            )
        ).all()
        active_runs = connection.scalars(
            select(agent_runs.c.workflow_id).where(
                agent_runs.c.state.in_(("queued", "running"))
            )
        ).all()
        return set(active_autopilot) | set(active_runs)

    if isinstance(connection_or_engine, Engine):
        with UnitOfWork(connection_or_engine) as uow:
            return _load(uow.connection)
    return _load(connection_or_engine)


def _is_ephemeral_workflow(item) -> bool:
    return bool(getattr(item, "schedule_name", None)) or getattr(item, "name", None) in UNBOUND_EPHEMERAL_WORKFLOWS


def _delete_dbos_category(
    client,
    *,
    cutoff: datetime,
    ephemeral_only: bool,
    protected_ids: set[str],
    policy: RetentionPolicy,
) -> int:
    cutoff_iso = cutoff.astimezone(UTC).isoformat()
    deleted_total = 0
    offset = 0
    for _ in range(policy.max_batches_per_table):
        kwargs = {
            "status": list(_TERMINAL_DBOS_STATUSES),
            "completed_before": cutoff_iso,
            "application_name": APPLICATION_NAME,
            "load_input": False,
            "load_output": False,
            "limit": policy.batch_size,
        }
        if offset > 0:
            kwargs["offset"] = offset
        rows = client.list_workflows(**kwargs)
        if not rows:
            break
        deletable = [
            item.workflow_id
            for item in rows
            if (
                _is_ephemeral_workflow(item) is ephemeral_only
                and getattr(item, "status", None) in _TERMINAL_DBOS_STATUSES
                and item.workflow_id not in protected_ids
            )
        ]
        if deletable:
            client.delete_workflows(deletable, delete_children=False)
            deleted_total += len(deletable)
        offset += len(rows) - len(deletable)
        if len(rows) < policy.batch_size:
            break
    return deleted_total


def cleanup_dbos_workflows(
    connection_or_engine: Connection | Engine,
    client,
    now: datetime | None = None,
    policy: RetentionPolicy | None = None,
) -> RetentionSummary:
    """通过 DBOS 官方接口按两档窗口清理已结束的历史工作流，跳过仍活跃的业务工作流。"""
    if client is None:
        return {"dbos_scheduled_workflows": 0, "dbos_business_workflows": 0}
    current = _normalize_utc(now)
    active_policy = policy if policy is not None else RetentionPolicy.from_env()
    protected_ids = _active_business_workflow_ids(connection_or_engine)
    current_workflow_id = getattr(DBOS, "workflow_id", None)
    if isinstance(current_workflow_id, str) and current_workflow_id:
        protected_ids.add(current_workflow_id)

    scheduled_deleted = _delete_dbos_category(
        client,
        cutoff=current - active_policy.dbos_scheduled_retention,
        ephemeral_only=True,
        protected_ids=protected_ids,
        policy=active_policy,
    )
    business_deleted = _delete_dbos_category(
        client,
        cutoff=current - active_policy.dbos_workflow_retention,
        ephemeral_only=False,
        protected_ids=protected_ids,
        policy=active_policy,
    )
    return {
        "dbos_scheduled_workflows": scheduled_deleted,
        "dbos_business_workflows": business_deleted,
    }


def _run_batched_deletes(engine: Engine, policy: RetentionPolicy, delete_one_batch) -> int:
    total = 0
    for _ in range(policy.max_batches_per_table):
        with UnitOfWork(engine) as uow:
            deleted = max(0, int(delete_one_batch(uow.connection) or 0))
        total += deleted
        if deleted < policy.batch_size:
            break
    return total


def _cleanup_drift_records(engine: Engine, cutoff: datetime, policy: RetentionPolicy) -> int:
    d, inc = drift_records.c, incidents.c
    d_latest = drift_records.alias("drift_latest_src")
    latest = (
        select(d_latest.c.drift_id)
        .distinct(d_latest.c.binding_id)
        .order_by(
            d_latest.c.binding_id,
            d_latest.c.observed_at.desc(),
            d_latest.c.observation_id.desc(),
            d_latest.c.drift_id.desc(),
        )
        .subquery("latest_drifts")
    )
    is_latest = exists(select(1).select_from(latest).where(latest.c.drift_id == d.drift_id))
    referenced_by_open_incident = exists(
        select(1).where(
            inc.status != "closed",
            or_(
                inc.value_json["drift_id"].astext == d.drift_id,
                inc.value_json[("trigger_sample", "drift_id")].astext == d.drift_id,
            ),
        )
    )

    def _batch(connection: Connection) -> int:
        target_ids = (
            select(d.drift_id)
            .where(d.observed_at < cutoff, ~is_latest, ~referenced_by_open_incident)
            .order_by(d.observed_at.asc(), d.drift_id.asc())
            .limit(policy.batch_size)
        )
        return connection.execute(delete(drift_records).where(d.drift_id.in_(target_ids))).rowcount

    return _run_batched_deletes(engine, policy, _batch)


def _cleanup_target_observations(engine: Engine, cutoff: datetime, policy: RetentionPolicy) -> int:
    obs, d, inc = target_observations.c, drift_records.c, incidents.c
    obs_latest = target_observations.alias("obs_latest_src")
    latest = (
        select(obs_latest.c.observation_id)
        .distinct(obs_latest.c.binding_id)
        .order_by(
            obs_latest.c.binding_id,
            obs_latest.c.observed_at.desc(),
            obs_latest.c.observation_id.desc(),
        )
        .subquery("latest_observations")
    )
    is_latest = exists(
        select(1).select_from(latest).where(latest.c.observation_id == obs.observation_id)
    )
    referenced_by_drift = exists(select(1).where(d.observation_id == obs.observation_id))
    referenced_by_open_incident = exists(
        select(1).where(
            inc.status != "closed",
            or_(
                inc.value_json[("live_source", "observation_id")].astext == obs.observation_id,
                inc.value_json[("trigger_sample", "observation_id")].astext == obs.observation_id,
                inc.value_json["observation_id"].astext == obs.observation_id,
            ),
        )
    )

    def _batch(connection: Connection) -> int:
        target_ids = (
            select(obs.observation_id)
            .where(
                obs.observed_at < cutoff,
                ~is_latest,
                ~referenced_by_drift,
                ~referenced_by_open_incident,
            )
            .order_by(obs.observed_at.asc(), obs.observation_id.asc())
            .limit(policy.batch_size)
        )
        return connection.execute(
            delete(target_observations).where(obs.observation_id.in_(target_ids))
        ).rowcount

    return _run_batched_deletes(engine, policy, _batch)


def _cleanup_probe_samples(engine: Engine, cutoff: datetime, policy: RetentionPolicy) -> int:
    s = probe_samples.c
    s_keep = probe_samples.alias("probe_keep_src")
    with UnitOfWork(engine) as uow:
        expired_policies = (
            select(s.policy_id)
            .where(s.received_at < cutoff)
            .distinct()
            .subquery("expired_probe_policies")
        )
        keep_boundary = (
            select(s_keep.c.sequence.label("min_keep_seq"))
            .where(s_keep.c.policy_id == expired_policies.c.policy_id)
            .order_by(s_keep.c.sequence.desc())
            .offset(_PROBE_MIN_KEEP_SAMPLES - 1)
            .limit(1)
            .lateral("keep_boundary")
        )
        boundaries = uow.connection.execute(
            select(expired_policies.c.policy_id, keep_boundary.c.min_keep_seq).select_from(
                expired_policies.join(keep_boundary, true())
            )
        ).all()

    total = 0
    remaining_batches = policy.max_batches_per_table
    for policy_id, min_keep_seq in boundaries:
        while remaining_batches > 0:
            with UnitOfWork(engine) as uow:
                target_keys = (
                    select(s.policy_id, s.sequence)
                    .where(
                        s.policy_id == policy_id,
                        s.sequence < min_keep_seq,
                        s.received_at < cutoff,
                    )
                    .order_by(s.sequence.asc())
                    .limit(policy.batch_size)
                )
                deleted = max(
                    0,
                    int(
                        uow.connection.execute(
                            delete(probe_samples).where(tuple_(s.policy_id, s.sequence).in_(target_keys))
                        ).rowcount
                        or 0
                    ),
                )
            remaining_batches -= 1
            total += deleted
            if deleted < policy.batch_size:
                break
        if remaining_batches <= 0:
            break
    return total


def _cleanup_remote_samples(engine: Engine, cutoff: datetime, policy: RetentionPolicy) -> int:
    rs = remote_samples.c

    def _batch(connection: Connection) -> int:
        target_ids = (
            select(rs.id)
            .where(rs.created_at < cutoff)
            .order_by(rs.created_at.asc(), rs.id.asc())
            .limit(policy.batch_size)
        )
        return connection.execute(delete(remote_samples).where(rs.id.in_(target_ids))).rowcount

    return _run_batched_deletes(engine, policy, _batch)


def _cleanup_stream_chunks(engine: Engine, cutoff: datetime, policy: RetentionPolicy) -> int:
    c, r = agent_run_stream_chunks.c, agent_runs.c

    def _batch(connection: Connection) -> int:
        target_keys = (
            select(c.run_id, c.seq)
            .join(agent_runs, r.run_id == c.run_id)
            .where(
                c.created_at < cutoff,
                r.state.in_(_TERMINAL_AGENT_RUN_STATES),
            )
            .order_by(c.created_at.asc(), c.run_id.asc(), c.seq.asc())
            .limit(policy.batch_size)
        )
        return connection.execute(
            delete(agent_run_stream_chunks).where(tuple_(c.run_id, c.seq).in_(target_keys))
        ).rowcount

    return _run_batched_deletes(engine, policy, _batch)


def _cleanup_outbox(engine: Engine, cutoff: datetime, policy: RetentionPolicy) -> int:
    o = outbox.c

    def _batch(connection: Connection) -> int:
        target_ids = (
            select(o.event_id)
            .where(o.dispatched_at.is_not(None), o.dispatched_at < cutoff)
            .order_by(o.dispatched_at.asc(), o.event_id.asc())
            .limit(policy.batch_size)
        )
        return connection.execute(delete(outbox).where(o.event_id.in_(target_ids))).rowcount

    return _run_batched_deletes(engine, policy, _batch)


def _cleanup_sync_dispatch_events(engine: Engine, cutoff: datetime, policy: RetentionPolicy) -> int:
    de, st = dispatch_events.c, streams.c
    with UnitOfWork(engine) as uow:
        project_ids = uow.connection.scalars(
            select(de.project_id).where(de.dispatched_at < cutoff).distinct()
        ).all()

    total = 0
    remaining_batches = policy.max_batches_per_table
    for project_id in project_ids:
        while remaining_batches > 0:
            with UnitOfWork(engine) as uow:
                head = (
                    uow.connection.execute(
                        select(st.last_cursor, st.retained_from)
                        .where(st.project_id == project_id)
                        .with_for_update()
                    )
                    .mappings()
                    .one_or_none()
                )
                if head is None:
                    break
                batch_cursors = (
                    select(de.cursor)
                    .where(
                        de.project_id == project_id,
                        de.dispatched_at < cutoff,
                        de.cursor <= head["last_cursor"],
                    )
                    .order_by(de.cursor.asc())
                    .limit(policy.batch_size)
                    .subquery("expired_sync_cursors")
                )
                cutoff_cursor = uow.connection.scalar(select(func.max(batch_cursors.c.cursor)))
                if cutoff_cursor is None:
                    break
                # 必须在同一事务内先推进 retained_from 再删除对应游标前缀，避免出现可读空洞。
                uow.connection.execute(
                    update(streams)
                    .where(st.project_id == project_id)
                    .values(retained_from=func.greatest(st.retained_from, cast(cutoff_cursor, BigInteger)))
                )
                deleted = max(
                    0,
                    int(
                        uow.connection.execute(
                            delete(dispatch_events).where(
                                de.project_id == project_id,
                                de.cursor <= cutoff_cursor,
                            )
                        ).rowcount
                        or 0
                    ),
                )
            remaining_batches -= 1
            total += deleted
            if deleted < policy.batch_size:
                break
        if remaining_batches <= 0:
            break
    return total


def _cleanup_notification_attempts(engine: Engine, cutoff: datetime, policy: RetentionPolicy) -> int:
    a, o = notification_attempts.c, notification_outbox.c

    def _batch(connection: Connection) -> int:
        target_ids = (
            select(a.attempt_id)
            .join(notification_outbox, o.notification_id == a.notification_id)
            .where(
                a.started_at < cutoff,
                o.status.in_(_TERMINAL_NOTIFICATION_STATUSES),
                o.reconciliation_status.not_in(_BLOCKED_RECONCILIATION_STATUSES),
            )
            .order_by(a.started_at.asc(), a.attempt_id.asc())
            .limit(policy.batch_size)
        )
        return connection.execute(
            delete(notification_attempts).where(a.attempt_id.in_(target_ids))
        ).rowcount

    return _run_batched_deletes(engine, policy, _batch)


def cleanup_business_tables(
    engine: Engine,
    now: datetime | None = None,
    policy: RetentionPolicy | None = None,
) -> RetentionSummary:
    """按保留窗口分表、分批在独立短事务中清理证据表与 7 张高频业务表。"""
    current = _normalize_utc(now)
    active_policy = policy if policy is not None else RetentionPolicy.from_env()

    with UnitOfWork(engine) as uow:
        evidence_counts = expire_evidence(uow.connection, current)

    obs_cutoff = current - active_policy.observations_retention
    drift_deleted = _cleanup_drift_records(engine, obs_cutoff, active_policy)
    obs_deleted = _cleanup_target_observations(engine, obs_cutoff, active_policy)
    probe_deleted = _cleanup_probe_samples(engine, current - active_policy.probe_samples_retention, active_policy)
    remote_deleted = _cleanup_remote_samples(engine, current - active_policy.remote_samples_retention, active_policy)
    chunks_deleted = _cleanup_stream_chunks(engine, current - active_policy.stream_chunks_retention, active_policy)
    outbox_deleted = _cleanup_outbox(engine, current - active_policy.outbox_retention, active_policy)
    sync_deleted = _cleanup_sync_dispatch_events(engine, current - active_policy.sync_events_retention, active_policy)
    attempts_deleted = _cleanup_notification_attempts(
        engine, current - active_policy.notification_attempts_retention, active_policy,
    )

    return {
        "evidence_logs": evidence_counts["evidence_logs"],
        "evidence_metrics": evidence_counts["evidence_metrics"],
        "drift_records": drift_deleted,
        "delivery_target_observations": obs_deleted,
        "probe_samples": probe_deleted,
        "delivery_remote_samples": remote_deleted,
        "agent_run_stream_chunks": chunks_deleted,
        "outbox": outbox_deleted,
        "sync_dispatch_events": sync_deleted,
        "notification_attempts": attempts_deleted,
    }


def run_data_retention(
    engine: Engine,
    client=None,
    *,
    scheduled_at: datetime | None = None,
    now: datetime | None = None,
    policy: RetentionPolicy | None = None,
) -> RetentionSummary:
    """数据保留清理主入口：合并执行 DBOS 历史工作流清理与高频业务表清理并返回汇总计数。"""
    current = _normalize_utc(now)
    if scheduled_at is not None and not _schedule_fresh(scheduled_at, now=current):
        return {}
    with UnitOfWork(engine) as uow:
        if uow.connection.scalar(select(runtime_baseline.c.mode)) != "ready":
            return {}
    active_policy = policy if policy is not None else RetentionPolicy.from_env()
    dbos_summary = cleanup_dbos_workflows(engine, client, current, active_policy)
    business_summary = cleanup_business_tables(engine, current, active_policy)
    summary: RetentionSummary = {**dbos_summary, **business_summary}
    logger.info("data_retention_completed summary=%s", summary)
    return summary


@DBOS.step(name="operations.data_retention.apply.v1", retries_allowed=False)
def _apply_data_retention(scheduled_at: datetime) -> dict[str, int]:
    if _engine is None:
        raise RuntimeError("retention_workflow_not_configured")
    return dict(run_data_retention(_engine, _client, scheduled_at=scheduled_at))


@DBOS.workflow(
    name=DATA_RETENTION_WORKFLOW,
    serialization_type=WorkflowSerializationFormat.PORTABLE,
    max_recovery_attempts=2,
)
def data_retention(scheduled_at: datetime, context) -> dict[str, int]:
    return _apply_data_retention(scheduled_at)


def register_retention_workflow(engine: Engine, client=None) -> None:
    """向当前 Worker 进程绑定数据保留清理工作流使用的业务引擎与 DBOS 客户端。"""
    global _engine, _client
    _engine = engine
    _client = client
    _ = data_retention
