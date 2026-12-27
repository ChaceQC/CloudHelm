"""探针调度账本维护、到期计算、机内作业下发与机外批次领取。"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from sqlalchemy import case, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from modules.delivery.deployment_tables import environment_bindings
from modules.operations.sampling_queries import (
    EXTERNAL_PROBE_SOURCES,
    INTERNAL_PROBE_SOURCES,
    binding_executors,
    binding_plans,
    build_trial_job,
    job_expires_at,
    probe_key_pairs,
    rows_for_pairs,
    schedule_view_from_row,
)
from modules.operations.tables import probe_policies, probe_schedules, probe_trials
from packages.contracts.operations.probes import ProbeGapReason, ProbeJob, ProbeSettings, TRIAL_SECONDS

_MAX_PROBE_BATCH_LIMIT = 64
_EARLIEST_UTC = datetime.min.replace(tzinfo=UTC)
_CLEAR_INFLIGHT = {
    "inflight_sequence": None,
    "inflight_scheduled_at": None,
    "inflight_expires_at": None,
}


@dataclass(frozen=True)
class PlannedDispatch:
    sequence: int
    scheduled_at: datetime
    expires_at: datetime
    gap_reason: ProbeGapReason | None
    gap_at: datetime | None
    consecutive_gaps: int
    executor_changed: bool


def _disable_other_schedules(
    connection,
    *,
    binding_id: str,
    probe_key: str,
    keep_policy_id: str,
    now: datetime,
) -> None:
    ps = probe_schedules.c
    connection.execute(
        update(probe_schedules)
        .where(
            ps.binding_id == binding_id,
            ps.probe_key == probe_key,
            ps.policy_id != keep_policy_id,
        )
        .values(
            enabled=False,
            next_scheduled_at=None,
            **_CLEAR_INFLIGHT,
            last_gap_reason=case((ps.enabled.is_(True), "policy_disabled"), else_=ps.last_gap_reason),
            last_gap_at=case((ps.enabled.is_(True), now), else_=ps.last_gap_at),
            updated_at=now,
        )
    )


def sync_probe_schedule(
    connection,
    *,
    policy_id: str,
    binding_id: str,
    probe_key: str,
    source: str,
    settings: dict,
    now: datetime,
) -> None:
    """在保存或停用探针策略时，在同一事务内同步 probe_schedules 调度账本。"""
    settings_dict = (
        settings.model_dump(mode="json") if isinstance(settings, ProbeSettings) else dict(settings)
    )
    enabled = bool(settings_dict.get("enabled", True))
    interval_seconds = int(settings_dict["interval_seconds"])

    _disable_other_schedules(
        connection,
        binding_id=binding_id,
        probe_key=probe_key,
        keep_policy_id=policy_id,
        now=now,
    )

    values_dict: dict[str, object] = {
        "policy_id": policy_id,
        "binding_id": binding_id,
        "probe_key": probe_key,
        "source": source,
        "enabled": enabled,
        "interval_seconds": interval_seconds,
        "executor_instance": None,
        "generation": None,
        "last_sequence": 0,
        "next_scheduled_at": now if enabled else None,
        **_CLEAR_INFLIGHT,
        "last_scheduled_at": None,
        "last_observed_at": None,
        "last_received_at": None,
        "last_gap_at": None if enabled else now,
        "last_gap_reason": None if enabled else "policy_disabled",
        "last_sampler_error": None,
        "consecutive_gaps": 0,
        "updated_at": now,
    }
    update_dict: dict[str, object] = {
        "enabled": enabled,
        "interval_seconds": interval_seconds,
        "next_scheduled_at": now if enabled else None,
        **_CLEAR_INFLIGHT,
        "updated_at": now,
    }
    if enabled:
        update_dict.update(last_sequence=0, last_sampler_error=None, consecutive_gaps=0)
    else:
        update_dict.update(last_gap_at=now, last_gap_reason="policy_disabled")

    connection.execute(
        pg_insert(probe_schedules)
        .values(**values_dict)
        .on_conflict_do_update(index_elements=[probe_schedules.c.policy_id], set_=update_dict)
    )


def _gap_dispatch(
    sequence: int, now: datetime, interval: int, timeout: int, gap_reason: ProbeGapReason, consecutive_gaps: int, *, executor_changed: bool = False
) -> PlannedDispatch:
    return PlannedDispatch(
        sequence=sequence, scheduled_at=now, expires_at=job_expires_at(now, interval, timeout),
        gap_reason=gap_reason, gap_at=now, consecutive_gaps=consecutive_gaps + 1, executor_changed=executor_changed,
    )


def plan_next_dispatch(
    schedule,
    settings: ProbeSettings,
    now: datetime,
    *,
    executor_instance: str | None = None,
    generation: int | None = None,
    is_internal: bool = False,
) -> PlannedDispatch | None:
    """基于精确秒级调度账本决定当前是否派发新探针、序号、计划时间与缺口标记。"""
    if not settings.enabled or not schedule.enabled:
        return None
    interval, timeout = int(settings.interval_seconds), int(settings.timeout_seconds)
    last_sequence = int(schedule.last_sequence or 0)
    inflight_seq = schedule.inflight_sequence
    consecutive_gaps = int(schedule.consecutive_gaps or 0)

    has_prior_executor = bool(
        (last_sequence > 0 or inflight_seq is not None)
        and (schedule.executor_instance is not None or schedule.generation is not None)
    )
    executor_changed = (
        is_internal
        and has_prior_executor
        and (schedule.executor_instance, schedule.generation) != (executor_instance, generation)
    )
    if executor_changed:
        return _gap_dispatch(
            max(last_sequence, int(inflight_seq or 0)) + 1, now, interval, timeout,
            "executor_changed", consecutive_gaps, executor_changed=True,
        )

    if inflight_seq is not None:
        if schedule.inflight_expires_at is not None and now < schedule.inflight_expires_at:
            return None
        return _gap_dispatch(
            max(last_sequence, int(inflight_seq)) + 1, now, interval, timeout, "expired", consecutive_gaps,
        )

    due_at = schedule.next_scheduled_at or now
    if now < due_at:
        return None

    next_seq = last_sequence + 1
    if now >= due_at + timedelta(seconds=interval):
        return _gap_dispatch(next_seq, now, interval, timeout, "missed_window", consecutive_gaps)

    return PlannedDispatch(
        sequence=next_seq, scheduled_at=due_at, expires_at=job_expires_at(due_at, interval, timeout),
        gap_reason=None, gap_at=None, consecutive_gaps=consecutive_gaps, executor_changed=False,
    )


def apply_schedule_dispatch(
    connection,
    *,
    policy_id: str,
    plan: PlannedDispatch,
    now: datetime,
    executor_instance: str | None = None,
    generation: int | None = None,
    update_executor: bool = False,
) -> None:
    values_dict: dict[str, object] = {
        "inflight_sequence": plan.sequence,
        "inflight_scheduled_at": plan.scheduled_at,
        "inflight_expires_at": plan.expires_at,
        "next_scheduled_at": plan.scheduled_at,
        "updated_at": now,
    }
    if plan.gap_reason is not None:
        values_dict["last_gap_reason"] = plan.gap_reason
        values_dict["last_gap_at"] = plan.gap_at or now
        values_dict["consecutive_gaps"] = plan.consecutive_gaps
    if update_executor:
        values_dict["executor_instance"] = executor_instance
        values_dict["generation"] = generation
    connection.execute(
        update(probe_schedules)
        .where(probe_schedules.c.policy_id == policy_id)
        .values(**values_dict)
    )


def _collect_internal_candidates(
    connection,
    pairs: Sequence[tuple[str, str]],
    plans: dict[str, str | None],
    executors: dict[str, tuple[str | None, int | None]],
    now: datetime,
    *,
    executor_instance: str | None,
    generation: int | None,
) -> list[tuple[tuple, ProbeJob, str | None, PlannedDispatch | None, str | None, int | None]]:
    candidates: list[tuple[tuple, ProbeJob, str | None, PlannedDispatch | None, str | None, int | None]] = []
    for row in rows_for_pairs(connection, pairs):
        plan_id = plans.get(row.binding_id)
        exec_inst, gen = (
            (executor_instance, generation)
            if executor_instance is not None and generation is not None
            else executors.get(row.binding_id, (None, None))
        )
        trial_job = build_trial_job(row, plan_id, now=now, allowed_sources=INTERNAL_PROBE_SOURCES)
        if trial_job is not None:
            candidates.append(((0, 0, row.trial_at, row.binding_id, row.probe_key), trial_job, None, None, exec_inst, gen))
            continue

        if not row.policy_id or row.policy_source not in INTERNAL_PROBE_SOURCES:
            continue
        settings = ProbeSettings.model_validate(row.settings_json)
        schedule = schedule_view_from_row(row)
        if schedule is None:
            continue
        planned = plan_next_dispatch(
            schedule,
            settings,
            now,
            executor_instance=exec_inst,
            generation=gen,
            is_internal=True,
        )
        if planned is None:
            continue
        never_probed = 0 if (schedule.last_sequence == 0 or planned.executor_changed) else 1
        due_at = _EARLIEST_UTC if never_probed == 0 else (schedule.next_scheduled_at or now)
        job = ProbeJob(
            binding_id=row.binding_id,
            probe_key=row.probe_key,
            plan_id=plan_id,
            policy_id=row.policy_id,
            settings=settings,
            sequence=planned.sequence,
            scheduled_at=planned.scheduled_at,
            expires_at=planned.expires_at,
        )
        candidates.append(((1, never_probed, due_at, row.binding_id, row.probe_key), job, row.policy_id, planned, exec_inst, gen))
    return candidates


def _lock_and_dispatch_internal(
    connection,
    selected: Sequence[tuple[tuple, ProbeJob, str | None, PlannedDispatch | None, str | None, int | None]],
    now: datetime,
) -> tuple[ProbeJob, ...]:
    """对实际下发的机内策略作业逐条加行锁登记在途，避免多轮快速轮询重复下发同一序号。"""
    ps = probe_schedules.c
    dispatched: list[ProbeJob] = []
    for _, job, policy_id, planned, exec_inst, gen in selected:
        if policy_id is None or planned is None:
            dispatched.append(job)
            continue
        locked_row = connection.execute(
            select(probe_schedules)
            .where(ps.policy_id == policy_id)
            .with_for_update(skip_locked=True)
        ).mappings().one_or_none()
        if locked_row is None:
            continue
        fresh_schedule = SimpleNamespace(**locked_row)
        fresh_plan = plan_next_dispatch(
            fresh_schedule,
            job.settings,
            now,
            executor_instance=exec_inst,
            generation=gen,
            is_internal=True,
        )
        if fresh_plan is None:
            continue
        update_executor = bool(
            fresh_plan.executor_changed or (fresh_schedule.executor_instance is None and exec_inst is not None)
        )
        apply_schedule_dispatch(
            connection,
            policy_id=policy_id,
            plan=fresh_plan,
            now=now,
            executor_instance=exec_inst,
            generation=gen,
            update_executor=update_executor,
        )
        dispatched.append(
            job.model_copy(
                update={
                    "sequence": fresh_plan.sequence,
                    "scheduled_at": fresh_plan.scheduled_at,
                    "expires_at": fresh_plan.expires_at,
                }
            )
        )
    return tuple(dispatched)


def _due_internal_jobs_for_bindings(
    connection,
    binding_ids: Sequence[str],
    now: datetime,
    *,
    limit: int = _MAX_PROBE_BATCH_LIMIT,
    executor_instance: str | None = None,
    generation: int | None = None,
) -> tuple[tuple[ProbeJob, ...], bool]:
    if not binding_ids:
        return (), False
    ids = tuple(dict.fromkeys(binding_ids))
    plans = binding_plans(connection, ids)
    active_ids = [bid for bid in ids if bid in plans]
    if not active_ids:
        return (), False

    pairs = probe_key_pairs(connection, active_ids)
    if not pairs:
        return (), False
    executors = (
        {}
        if executor_instance is not None and generation is not None
        else binding_executors(connection, active_ids)
    )
    candidates = _collect_internal_candidates(
        connection,
        pairs,
        plans,
        executors,
        now,
        executor_instance=executor_instance,
        generation=generation,
    )
    candidates.sort(key=lambda item: item[0])
    clamped = max(1, min(_MAX_PROBE_BATCH_LIMIT, int(limit)))
    dispatched = _lock_and_dispatch_internal(connection, candidates[:clamped], now)
    return dispatched, len(candidates) > clamped


def next_remote_probes(
    connection,
    installation_id: str,
    now: datetime,
    *,
    limit: int = _MAX_PROBE_BATCH_LIMIT,
    project_id: str | None = None,
    target_id: str | None = None,
    executor_instance: str | None = None,
    generation: int | None = None,
) -> tuple[tuple[ProbeJob, ...], bool]:
    """按到期时间分批返回指定安装下的机内 HTTP/TCP 探针作业（每批最多 64 条）与是否仍有剩余。"""
    b = environment_bindings.c
    query = select(b.binding_id).where(
        b.installation_id == installation_id,
        b.confirmed_plan_id.is_not(None),
    )
    if project_id is not None:
        query = query.where(b.project_id == project_id)
    if target_id is not None:
        query = query.where(b.target_id == target_id)
    binding_ids = tuple(connection.scalars(query.order_by(b.binding_id.asc())).all())
    return _due_internal_jobs_for_bindings(
        connection,
        binding_ids,
        now,
        limit=limit,
        executor_instance=executor_instance,
        generation=generation,
    )


def _reserve_batch_bucket(
    batches: dict[str, list[ProbeJob]],
    binding_id: str,
    max_bindings: int,
    max_per_binding: int,
) -> list[ProbeJob] | None:
    if binding_id not in batches and len(batches) >= max_bindings:
        return None
    bucket = batches.setdefault(binding_id, [])
    if len(bucket) >= max_per_binding:
        return None
    return bucket


def _record_earliest_due(earliest_due: dict[str, datetime], binding_id: str, due_time: datetime) -> None:
    prev = earliest_due.get(binding_id)
    if prev is None or due_time < prev:
        earliest_due[binding_id] = due_time


def _collect_due_external_trials(
    connection,
    now: datetime,
    *,
    max_bindings: int,
    max_per_binding: int,
    batches: dict[str, list[ProbeJob]],
    earliest_due: dict[str, datetime],
) -> None:
    """收集未完成且未过期的机外试跑（不改写 probe_schedules）。"""
    t = probe_trials.c
    trial_rows = connection.execute(
        select(t.trial_id, t.binding_id, t.probe_key, t.settings_json, t.created_at)
        .where(
            t.source.in_(EXTERNAL_PROBE_SOURCES),
            t.result_json.is_(None),
            t.created_at > now - timedelta(seconds=TRIAL_SECONDS),
        )
        .order_by(t.created_at.asc(), t.binding_id.asc(), t.probe_key.asc())
        .limit(max_bindings * max_per_binding)
    )
    for row in trial_rows:
        bucket = _reserve_batch_bucket(batches, row.binding_id, max_bindings, max_per_binding)
        if bucket is None:
            continue
        bucket.append(
            ProbeJob(
                binding_id=row.binding_id,
                probe_key=row.probe_key,
                trial_id=row.trial_id,
                sequence=1,
                settings=ProbeSettings.model_validate(row.settings_json),
                scheduled_at=row.created_at,
                expires_at=row.created_at + timedelta(seconds=TRIAL_SECONDS),
            )
        )
        _record_earliest_due(earliest_due, row.binding_id, row.created_at)


def _claim_due_external_policies(
    connection,
    now: datetime,
    *,
    max_bindings: int,
    max_per_binding: int,
    batches: dict[str, list[ProbeJob]],
    earliest_due: dict[str, datetime],
) -> None:
    """按到期时间升序加行锁领取机外策略作业，并登记在途状态。"""
    ps, p = probe_schedules.c, probe_policies.c
    due_rows = connection.execute(
        select(probe_schedules, p.settings_json)
        .select_from(probe_schedules.join(probe_policies, p.policy_id == ps.policy_id))
        .where(
            ps.source.in_(EXTERNAL_PROBE_SOURCES),
            ps.enabled.is_(True),
            or_(ps.next_scheduled_at.is_(None), ps.next_scheduled_at <= now),
            or_(ps.inflight_sequence.is_(None), ps.inflight_expires_at.is_(None), ps.inflight_expires_at <= now),
        )
        .order_by(func.coalesce(ps.next_scheduled_at, now).asc(), ps.binding_id.asc(), ps.probe_key.asc())
        .limit(max_bindings * max_per_binding)
        .with_for_update(of=probe_schedules, skip_locked=True)
    ).mappings().all()

    for row in due_rows:
        bucket = _reserve_batch_bucket(batches, row["binding_id"], max_bindings, max_per_binding)
        if bucket is None:
            continue
        settings = ProbeSettings.model_validate(row["settings_json"])
        if not settings.enabled:
            connection.execute(
                update(probe_schedules)
                .where(ps.policy_id == row["policy_id"])
                .values(
                    enabled=False,
                    next_scheduled_at=None,
                    **_CLEAR_INFLIGHT,
                    last_gap_reason="policy_disabled",
                    last_gap_at=now,
                    updated_at=now,
                )
            )
            continue
        planned = plan_next_dispatch(SimpleNamespace(**row), settings, now, is_internal=False)
        if planned is None:
            continue
        apply_schedule_dispatch(connection, policy_id=row["policy_id"], plan=planned, now=now)
        bucket.append(
            ProbeJob(
                binding_id=row["binding_id"],
                probe_key=row["probe_key"],
                policy_id=row["policy_id"],
                sequence=planned.sequence,
                settings=settings,
                scheduled_at=planned.scheduled_at,
                expires_at=planned.expires_at,
            )
        )
        _record_earliest_due(earliest_due, row["binding_id"], row["next_scheduled_at"] or now)


def claim_due_external_probe_batches(
    connection,
    now: datetime,
    *,
    max_bindings: int = 32,
    max_per_binding: int = 32,
) -> tuple[tuple[str, tuple[ProbeJob, ...]], ...]:
    """按到期时间升序分环境领取到期机外探针与试跑作业，使用行锁和在途登记防止重复派发。"""
    clamped_bindings = max(1, int(max_bindings))
    clamped_per_binding = max(1, int(max_per_binding))
    batches: dict[str, list[ProbeJob]] = {}
    earliest_due: dict[str, datetime] = {}

    _collect_due_external_trials(
        connection,
        now,
        max_bindings=clamped_bindings,
        max_per_binding=clamped_per_binding,
        batches=batches,
        earliest_due=earliest_due,
    )
    _claim_due_external_policies(
        connection,
        now,
        max_bindings=clamped_bindings,
        max_per_binding=clamped_per_binding,
        batches=batches,
        earliest_due=earliest_due,
    )

    ordered_bindings = sorted(batches.keys(), key=lambda bid: (earliest_due.get(bid, now), bid))
    return tuple((bid, tuple(batches[bid])) for bid in ordered_bindings if batches[bid])


def release_external_inflight(connection, jobs: Sequence[ProbeJob], now: datetime) -> None:
    """当批次异步入队失败时清除对应在途标记，允许下一轮调度尽快重试。"""
    ps = probe_schedules.c
    for job in jobs:
        if job.policy_id is None:
            continue
        connection.execute(
            update(probe_schedules)
            .where(ps.policy_id == job.policy_id, ps.inflight_sequence == job.sequence)
            .values(**_CLEAR_INFLIGHT, updated_at=now)
        )


def record_external_sampler_error(
    connection,
    job: ProbeJob,
    error_detail: str,
    now: datetime,
) -> None:
    """记录机外采样器自身异常（如 SSRF 拦截、参数错误或内部异常），不伪造目标服务探测样本。"""
    if job.policy_id is None:
        return
    ps = probe_schedules.c
    row = connection.execute(
        select(probe_schedules)
        .where(ps.policy_id == job.policy_id)
        .with_for_update()
    ).mappings().one_or_none()
    if row is None:
        return
    if row["inflight_sequence"] is not None and int(row["inflight_sequence"]) != job.sequence:
        return
    cleaned_detail = (error_detail or "sampler_error").strip()[:256]
    if not row["enabled"]:
        connection.execute(
            update(probe_schedules)
            .where(ps.policy_id == job.policy_id)
            .values(**_CLEAR_INFLIGHT, updated_at=now)
        )
        return
    interval = int(row["interval_seconds"])
    connection.execute(
        update(probe_schedules)
        .where(ps.policy_id == job.policy_id)
        .values(
            last_gap_at=now,
            last_gap_reason="sampler_error",
            last_sampler_error=cleaned_detail,
            consecutive_gaps=int(row["consecutive_gaps"] or 0) + 1,
            **_CLEAR_INFLIGHT,
            next_scheduled_at=now + timedelta(seconds=interval),
            updated_at=now,
        )
    )
