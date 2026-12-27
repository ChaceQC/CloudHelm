"""探针策略停用、覆盖与缺口查询视图及调度/入库统一对外入口。"""

from __future__ import annotations

from datetime import datetime, timedelta
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from modules.common.errors import TaskBoundaryError
from modules.delivery.target_facts import latest_observation
from modules.operations.sampling_ingest import (
    record_async_remote_evidence,
    record_async_remote_probes,
    record_external,
    record_remote_probes,
)
from modules.operations.sampling_queries import (
    EXTERNAL_PROBE_SOURCES,
    INTERNAL_PROBE_SOURCES,
    POLICY_EVENT_SCHEMA,
    build_trial,
    probe_key_pairs,
    rows_for_pairs,
    schedule_view_from_row,
)
from modules.operations.sampling_schedule import (
    claim_due_external_probe_batches,
    next_remote_probes,
    record_external_sampler_error,
    release_external_inflight,
    sync_probe_schedule,
)
from modules.operations.tables import probe_policies
from modules.sync.events import append_event
from packages.contracts.deployments.records import EnvironmentBinding, TargetObservation
from packages.contracts.operations.probes import (
    ObservedState,
    ProbeEntry,
    ProbeGapReason,
    ProbePolicyRevision,
    ProbeSettings,
)

_NODE_HEARTBEAT_TIMEOUT_SECONDS = 60

__all__ = [
    "INTERNAL_PROBE_SOURCES",
    "EXTERNAL_PROBE_SOURCES",
    "POLICY_EVENT_SCHEMA",
    "sync_probe_schedule",
    "next_remote_probes",
    "claim_due_external_probe_batches",
    "release_external_inflight",
    "record_external_sampler_error",
    "record_remote_probes",
    "record_async_remote_probes",
    "record_async_remote_evidence",
    "record_external",
    "delete_probe_policy",
    "probe_entries",
]


def delete_probe_policy(
    connection,
    *,
    project_id: str,
    binding_id: str,
    probe_key: str,
    command_id: str,
    now: datetime,
) -> ProbePolicyRevision:
    """通过写入一条 enabled=False 的新修订逻辑停用指定 probe_key 的探针策略，并同步停用调度账本。"""
    p = probe_policies.c
    row = connection.execute(
        select(probe_policies)
        .where(p.binding_id == binding_id, p.probe_key == probe_key)
        .order_by(p.revision.desc())
        .limit(1)
    ).mappings().first()
    if row is None:
        raise TaskBoundaryError("probe_policy_not_found", status_code=404)

    disabled = ProbeSettings.model_validate({**row["settings_json"], "enabled": False})
    revision = row["revision"] + 1
    policy_id = "probe-policy-" + uuid4().hex
    dumped = disabled.model_dump(mode="json")
    connection.execute(
        pg_insert(probe_policies).values(
            policy_id=policy_id,
            binding_id=binding_id,
            probe_key=probe_key,
            source=disabled.source,
            revision=revision,
            settings_json=dumped,
            created_at=now,
            command_id=command_id,
        )
    )
    sync_probe_schedule(
        connection,
        policy_id=policy_id,
        binding_id=binding_id,
        probe_key=probe_key,
        source=disabled.source,
        settings=dumped,
        now=now,
    )
    value = ProbePolicyRevision(
        command_id=command_id,
        policy_id=policy_id,
        probe_key=probe_key,
        revision=revision,
        settings=disabled,
        created_at=now,
    )
    append_event(
        connection,
        command_id=command_id,
        project_id=project_id,
        aggregate_kind="probe-policy",
        aggregate_id=binding_id,
        aggregate_version=revision,
        event_type="probe-policy.deleted",
        schema_version=POLICY_EVENT_SCHEMA,
        payload=value,
    )
    return value


def _check_internal_node_unreachable(
    *,
    policy: ProbePolicyRevision,
    latest: ObservedState | None,
    interval: int,
    available: bool,
    latest_obs: TargetObservation | None,
    last_gap_at: datetime | None,
    now: datetime,
) -> tuple[bool, datetime | None]:
    """判断机内探针是否因节点心跳超过 60 秒失联，并返回更新后的最近缺口时间。"""
    if not available:
        return True, last_gap_at
    if latest_obs is not None:
        timeout_at = latest_obs.observed_at + timedelta(seconds=_NODE_HEARTBEAT_TIMEOUT_SECONDS)
        if now >= timeout_at:
            updated_gap_at = timeout_at if (last_gap_at is None or last_gap_at < latest_obs.observed_at) else last_gap_at
            return True, updated_gap_at
        return False, last_gap_at
    has_fresh_sample = bool(
        latest is not None
        and latest.observed_at <= now < (latest.scheduled_at or latest.observed_at) + timedelta(seconds=2 * interval)
    )
    unreachable = not has_fresh_sample and now >= policy.created_at + timedelta(seconds=_NODE_HEARTBEAT_TIMEOUT_SECONDS)
    return unreachable, last_gap_at


def _compute_entry_gap_and_coverage(
    *,
    row,
    policy: ProbePolicyRevision | None,
    latest: ObservedState | None,
    internal: bool,
    available: bool,
    latest_obs: TargetObservation | None,
    now: datetime,
) -> tuple[str, datetime | None, ProbeGapReason | None, datetime | None, int, str | None]:
    """结合 probe_schedules 与节点心跳计算单个探针的覆盖状态、下次计划时间和当前缺口。"""
    if policy is None:
        return "missing", None, None, None, 0, None

    interval = int(policy.settings.interval_seconds)
    schedule = schedule_view_from_row(row)
    if schedule is None:
        return "missing", None, None, None, 0, None
    next_scheduled_at = schedule.next_scheduled_at
    last_gap_at = schedule.last_gap_at
    consecutive_gaps = int(schedule.consecutive_gaps or 0)
    last_sampler_error = schedule.last_sampler_error

    node_unreachable = False
    if internal:
        node_unreachable, last_gap_at = _check_internal_node_unreachable(
            policy=policy,
            latest=latest,
            interval=interval,
            available=available,
            latest_obs=latest_obs,
            last_gap_at=last_gap_at,
            now=now,
        )

    executor_switched_without_sample = bool(
        internal
        and row.sequence
        and (row.executor_instance, row.generation) != (row.current_executor, row.current_generation)
    )
    inflight_expired = bool(
        schedule.inflight_sequence is not None
        and schedule.inflight_expires_at is not None
        and now >= schedule.inflight_expires_at
    )
    window_missed = bool(
        next_scheduled_at is not None
        and now >= next_scheduled_at + timedelta(seconds=interval)
    )

    active_gap_reason: ProbeGapReason | None = None
    if node_unreachable:
        active_gap_reason = "node_unreachable"
        consecutive_gaps = max(consecutive_gaps, 1)
    elif consecutive_gaps > 0 and schedule.last_gap_reason == "sampler_error":
        active_gap_reason = "sampler_error"
    elif inflight_expired:
        active_gap_reason = "expired"
        consecutive_gaps = max(consecutive_gaps, 1)
    elif window_missed:
        active_gap_reason = "missed_window"
        consecutive_gaps = max(consecutive_gaps, 1)
    elif consecutive_gaps > 0 and schedule.last_gap_reason is not None:
        active_gap_reason = schedule.last_gap_reason
    elif executor_switched_without_sample:
        active_gap_reason = "executor_changed"

    if latest is None:
        coverage = "missing"
    else:
        anchor = latest.scheduled_at or latest.observed_at
        fresh_until = anchor + timedelta(seconds=2 * interval)
        sample_fresh = available and latest.observed_at <= now < fresh_until
        coverage = "current" if (sample_fresh and active_gap_reason is None) else "stale"

    return (
        coverage,
        next_scheduled_at,
        active_gap_reason,
        last_gap_at,
        consecutive_gaps,
        last_sampler_error,
    )


def _build_probe_entry(row, latest_obs: TargetObservation | None, now: datetime) -> ProbeEntry | None:
    trial = build_trial(row, now)
    policy_enabled = bool(row.policy_id and row.settings_json.get("enabled", True))
    # 若最新正式策略已被停用且之后没有发起过新试跑，则从活跃探针列表中移除。
    if row.policy_id and not policy_enabled:
        if trial is None or trial.created_at < row.created_at:
            return None
    policy = (
        ProbePolicyRevision(
            command_id=row.command_id,
            policy_id=row.policy_id,
            probe_key=row.probe_key,
            revision=row.revision,
            settings=row.settings_json,
            created_at=row.created_at,
        )
        if policy_enabled
        else None
    )
    if policy is None and trial is None:
        return None
    source = policy.settings.source if policy is not None else trial.settings.source  # type: ignore[union-attr]
    internal = source in INTERNAL_PROBE_SOURCES
    available = row.current_executor is not None if internal else True
    latest = None
    if policy is not None and row.sequence and (
        not internal or (row.executor_instance, row.generation) == (row.current_executor, row.current_generation)
    ):
        latest = ObservedState(
            policy_id=row.policy_id,
            sequence=row.sequence,
            executor_instance=row.executor_instance,
            generation=row.generation,
            observed_at=row.observed_at,
            received_at=row.received_at,
            result=row.result_json,
            scheduled_at=row.scheduled_at,
            gap_before=bool(row.gap_before),
            gap_reason=row.gap_reason,
            sampler_error=row.sampler_error,
        )

    coverage, next_scheduled_at, gap_reason, last_gap_at, consecutive_gaps, last_sampler_error = (
        _compute_entry_gap_and_coverage(
            row=row,
            policy=policy,
            latest=latest,
            internal=internal,
            available=available,
            latest_obs=latest_obs,
            now=now,
        )
    )
    return ProbeEntry(
        probe_key=row.probe_key,
        source=source,
        available=available,
        policy=policy,
        trial=trial,
        latest=latest,
        last_success_at=row.last_success_at if latest else None,
        coverage=coverage,
        next_scheduled_at=next_scheduled_at,
        gap_reason=gap_reason,
        last_gap_at=last_gap_at,
        consecutive_gaps=consecutive_gaps,
        last_sampler_error=last_sampler_error,
    )


def probe_entries(connection, binding: EnvironmentBinding, now: datetime) -> tuple[ProbeEntry, ...]:
    """返回指定环境当前全部有效命名探针（以及未删除探针的试跑、调度状态与最近样本）。"""
    pairs = probe_key_pairs(connection, [binding.binding_id])
    if not pairs:
        return ()
    latest_obs = latest_observation(connection, binding, current_only=True)
    entries: list[ProbeEntry] = []
    for row in rows_for_pairs(connection, pairs, overview=binding):
        entry = _build_probe_entry(row, latest_obs, now)
        if entry is not None:
            entries.append(entry)
    entries.sort(key=lambda item: (item.source, item.probe_key))
    return tuple(entries)
