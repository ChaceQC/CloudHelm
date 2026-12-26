"""基于 probe_schedules 统一管理机内与机外探针的秒级调度、在途防重、缺口留痕与样本入库。"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
import inspect
from types import SimpleNamespace
from uuid import uuid4

from sqlalchemy import BigInteger, String, and_, case, column, exists, func, or_, select, true, update, values
from sqlalchemy.dialects.postgresql import insert as pg_insert

from modules.collaboration.errors import TaskBoundaryError
from modules.delivery.deployment_store import lock_binding, read_object
from modules.delivery.deployment_tables import delivery_targets, environment_bindings
from modules.delivery.target_facts import latest_observation, read_target
from modules.operations.evidence_store import record_probe, record_services
from modules.operations.monitoring_activation import evaluate_monitoring_observation_on_sample
from modules.operations.tables import probe_policies, probe_samples, probe_schedules, probe_trials
from modules.sync.events import append_event
from packages.contracts.deployments.records import EnvironmentBinding, TargetObservation
from packages.contracts.nodes.remote_channel import (
    RemoteEvidenceReportAck,
    RemoteEvidenceReportRequest,
    RemoteProbeReportAck,
    RemoteProbeReportRequest,
)
from packages.contracts.operations.probes import (
    ObservedState,
    ProbeEntry,
    ProbeGapReason,
    ProbeJob,
    ProbePolicyRevision,
    ProbeReport,
    ProbeSettings,
    ProbeTrial,
    TRIAL_SECONDS,
)

INTERNAL_PROBE_SOURCES = ("internal_http", "internal_tcp")
EXTERNAL_PROBE_SOURCES = ("external_http", "external_tcp")
POLICY_EVENT_SCHEMA = "policy-event-r1"
_MAX_PROBE_BATCH_LIMIT = 64
_NODE_HEARTBEAT_TIMEOUT_SECONDS = 60
_EARLIEST_UTC = datetime.min.replace(tzinfo=UTC)


@dataclass(frozen=True)
class _PlannedDispatch:
    sequence: int
    scheduled_at: datetime
    expires_at: datetime
    gap_reason: ProbeGapReason | None
    gap_at: datetime | None
    consecutive_gaps: int
    executor_changed: bool


def _job_expires_at(scheduled_at: datetime, interval_seconds: int, timeout_seconds: int) -> datetime:
    return scheduled_at + timedelta(seconds=max(int(interval_seconds), int(timeout_seconds) + 15))


def _call_evaluate(connection, binding_id: str, *, client=None, now: datetime | None = None) -> None:
    from modules.operations.incidents import evaluate

    params = inspect.signature(evaluate).parameters
    if "now" in params:
        evaluate(connection, binding_id, client=client, now=now)
    else:
        evaluate(connection, binding_id, client=client)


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
            inflight_sequence=None,
            inflight_scheduled_at=None,
            inflight_expires_at=None,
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

    ps = probe_schedules.c
    if enabled:
        values_dict = dict(
            policy_id=policy_id,
            binding_id=binding_id,
            probe_key=probe_key,
            source=source,
            enabled=True,
            interval_seconds=interval_seconds,
            executor_instance=None,
            generation=None,
            last_sequence=0,
            next_scheduled_at=now,
            inflight_sequence=None,
            inflight_scheduled_at=None,
            inflight_expires_at=None,
            last_scheduled_at=None,
            last_observed_at=None,
            last_received_at=None,
            last_gap_at=None,
            last_gap_reason=None,
            last_sampler_error=None,
            consecutive_gaps=0,
            updated_at=now,
        )
        update_dict = dict(
            enabled=True,
            interval_seconds=interval_seconds,
            next_scheduled_at=now,
            last_sequence=0,
            inflight_sequence=None,
            inflight_scheduled_at=None,
            inflight_expires_at=None,
            last_sampler_error=None,
            consecutive_gaps=0,
            updated_at=now,
        )
    else:
        values_dict = dict(
            policy_id=policy_id,
            binding_id=binding_id,
            probe_key=probe_key,
            source=source,
            enabled=False,
            interval_seconds=interval_seconds,
            executor_instance=None,
            generation=None,
            last_sequence=0,
            next_scheduled_at=None,
            inflight_sequence=None,
            inflight_scheduled_at=None,
            inflight_expires_at=None,
            last_scheduled_at=None,
            last_observed_at=None,
            last_received_at=None,
            last_gap_at=now,
            last_gap_reason="policy_disabled",
            last_sampler_error=None,
            consecutive_gaps=0,
            updated_at=now,
        )
        update_dict = dict(
            enabled=False,
            interval_seconds=interval_seconds,
            next_scheduled_at=None,
            inflight_sequence=None,
            inflight_scheduled_at=None,
            inflight_expires_at=None,
            last_gap_at=now,
            last_gap_reason="policy_disabled",
            updated_at=now,
        )

    connection.execute(
        pg_insert(probe_schedules)
        .values(**values_dict)
        .on_conflict_do_update(index_elements=[ps.policy_id], set_=update_dict)
    )


def _ensure_missing_schedules(
    connection,
    *,
    now: datetime,
    binding_ids: Sequence[str] | None = None,
    sources: tuple[str, ...] | None = None,
    policy_id: str | None = None,
) -> None:
    """为历史数据或直接写入 probe_policies 但缺少 probe_schedules 行的最新策略自动补齐调度记录。"""
    p, ps, s = probe_policies.c, probe_schedules.c, probe_samples.c
    if policy_id is not None:
        missing_query = select(
            p.policy_id,
            p.binding_id,
            p.probe_key,
            p.source,
            p.settings_json,
            p.created_at,
        ).where(
            p.policy_id == policy_id,
            ~exists(select(1).where(ps.policy_id == p.policy_id)),
        )
    else:
        latest_sub = (
            select(
                p.policy_id,
                p.binding_id,
                p.probe_key,
                p.source,
                p.settings_json,
                p.created_at,
            )
            .distinct(p.binding_id, p.probe_key)
            .order_by(p.binding_id, p.probe_key, p.revision.desc())
        )
        if binding_ids is not None:
            ids = tuple(dict.fromkeys(binding_ids))
            if not ids:
                return
            latest_sub = latest_sub.where(p.binding_id.in_(ids))
        latest = latest_sub.subquery("latest_probe_policies")
        missing_query = select(latest).where(
            ~exists(select(1).where(ps.policy_id == latest.c.policy_id))
        )
        if sources is not None:
            missing_query = missing_query.where(latest.c.source.in_(sources))

    missing_rows = list(connection.execute(missing_query))
    if not missing_rows:
        return

    for row in missing_rows:
        settings_dict = dict(row.settings_json)
        enabled = bool(settings_dict.get("enabled", True))
        interval = int(settings_dict["interval_seconds"])
        _disable_other_schedules(
            connection,
            binding_id=row.binding_id,
            probe_key=row.probe_key,
            keep_policy_id=row.policy_id,
            now=now,
        )
        latest_sample = connection.execute(
            select(
                s.sequence,
                s.executor_instance,
                s.generation,
                s.scheduled_at,
                s.observed_at,
                s.received_at,
                s.gap_before,
                s.gap_reason,
                s.sampler_error,
            )
            .where(s.policy_id == row.policy_id)
            .order_by(s.sequence.desc())
            .limit(1)
        ).one_or_none()

        if latest_sample is not None:
            anchor = latest_sample.scheduled_at or latest_sample.observed_at
            next_due = (anchor + timedelta(seconds=interval)) if enabled else None
            values_dict = dict(
                policy_id=row.policy_id,
                binding_id=row.binding_id,
                probe_key=row.probe_key,
                source=row.source,
                enabled=enabled,
                interval_seconds=interval,
                executor_instance=latest_sample.executor_instance,
                generation=latest_sample.generation,
                last_sequence=int(latest_sample.sequence),
                next_scheduled_at=next_due,
                inflight_sequence=None,
                inflight_scheduled_at=None,
                inflight_expires_at=None,
                last_scheduled_at=latest_sample.scheduled_at,
                last_observed_at=latest_sample.observed_at,
                last_received_at=latest_sample.received_at,
                last_gap_at=(
                    now
                    if not enabled
                    else (latest_sample.observed_at if latest_sample.gap_before else None)
                ),
                last_gap_reason=("policy_disabled" if not enabled else latest_sample.gap_reason),
                last_sampler_error=latest_sample.sampler_error,
                consecutive_gaps=0,
                updated_at=now,
            )
        else:
            values_dict = dict(
                policy_id=row.policy_id,
                binding_id=row.binding_id,
                probe_key=row.probe_key,
                source=row.source,
                enabled=enabled,
                interval_seconds=interval,
                executor_instance=None,
                generation=None,
                last_sequence=0,
                next_scheduled_at=now if enabled else None,
                inflight_sequence=None,
                inflight_scheduled_at=None,
                inflight_expires_at=None,
                last_scheduled_at=None,
                last_observed_at=None,
                last_received_at=None,
                last_gap_at=None if enabled else now,
                last_gap_reason=None if enabled else "policy_disabled",
                last_sampler_error=None,
                consecutive_gaps=0,
                updated_at=now,
            )

        connection.execute(
            pg_insert(probe_schedules)
            .values(**values_dict)
            .on_conflict_do_nothing(index_elements=[ps.policy_id])
        )


def _binding_plans(connection, binding_ids: Sequence[str]) -> dict[str, str | None]:
    if not binding_ids:
        return {}
    b = environment_bindings.c
    query = select(b.binding_id, b.confirmed_plan_id).where(
        b.binding_id.in_(tuple(binding_ids)),
        b.confirmed_plan_id.is_not(None),
    )
    return {row.binding_id: row.confirmed_plan_id for row in connection.execute(query)}


def _binding_executors(connection, binding_ids: Sequence[str]) -> dict[str, tuple[str | None, int | None]]:
    if not binding_ids:
        return {}
    b, target = environment_bindings.c, delivery_targets.c
    query = (
        select(
            b.binding_id,
            target.registration_json["executor_instance"].astext.label("executor_instance"),
            target.registration_json["generation"].astext.cast(BigInteger).label("generation"),
        )
        .select_from(
            environment_bindings.outerjoin(
                delivery_targets,
                and_(
                    target.project_id == b.project_id,
                    target.target_id == b.value_json["target_id"].astext,
                    target.installation_id == b.value_json["installation_id"].astext,
                    target.executor_reconciliation["pending"].astext.is_(None),
                ),
            )
        )
        .where(b.binding_id.in_(tuple(binding_ids)))
    )
    return {row.binding_id: (row.executor_instance, row.generation) for row in connection.execute(query)}


def _probe_key_pairs(
    connection,
    binding_ids: Sequence[str],
    *,
    probe_key: str | None = None,
) -> list[tuple[str, str]]:
    if not binding_ids:
        return []
    ids = tuple(dict.fromkeys(binding_ids))
    p, t = probe_policies.c, probe_trials.c
    policy_query = select(p.binding_id, p.probe_key).where(p.binding_id.in_(ids)).distinct()
    trial_query = select(t.binding_id, t.probe_key).where(t.binding_id.in_(ids)).distinct()
    if probe_key is not None:
        policy_query = policy_query.where(p.probe_key == probe_key)
        trial_query = trial_query.where(t.probe_key == probe_key)
    pairs = {
        (row.binding_id, row.probe_key)
        for row in connection.execute(policy_query)
    } | {
        (row.binding_id, row.probe_key)
        for row in connection.execute(trial_query)
    }
    return sorted(pairs)


def _rows_for_pairs(
    connection,
    pairs: Sequence[tuple[str, str]],
    *,
    overview: EnvironmentBinding | None = None,
):
    """按 (binding_id, probe_key) 批量查最新策略修订、调度账本、最新试跑与最新样本。"""
    if not pairs:
        return []
    keys = values(column("binding_id", String), column("probe_key", String), name="requested").data(list(pairs))
    p, t, s, ps = probe_policies.c, probe_trials.c, probe_samples.c, probe_schedules.c
    policy = (
        select(
            p.policy_id,
            p.source.label("policy_source"),
            p.revision,
            p.settings_json,
            p.command_id,
            p.created_at,
        )
        .where(p.binding_id == keys.c.binding_id, p.probe_key == keys.c.probe_key)
        .order_by(p.revision.desc())
        .limit(1)
        .lateral("policy")
    )
    trial = (
        select(
            t.trial_id,
            t.source.label("trial_source"),
            t.settings_json.label("trial_settings"),
            t.command_id.label("trial_command"),
            t.created_at.label("trial_at"),
            t.result_json.label("trial_result"),
        )
        .where(t.binding_id == keys.c.binding_id, t.probe_key == keys.c.probe_key)
        .order_by(t.created_at.desc(), t.trial_id.desc())
        .limit(1)
        .lateral("trial")
    )
    latest = (
        select(
            s.sequence,
            s.executor_instance,
            s.generation,
            s.observed_at,
            s.received_at,
            s.result_json,
            s.scheduled_at,
            s.expires_at,
            s.gap_before,
            s.gap_reason,
            s.sampler_error,
        )
        .where(s.policy_id == policy.c.policy_id)
        .order_by(s.sequence.desc())
        .limit(1)
        .lateral("latest")
    )
    query = (
        select(
            keys,
            policy,
            trial,
            latest,
            ps.policy_id.label("schedule_policy_id"),
            ps.enabled.label("schedule_enabled"),
            ps.interval_seconds.label("schedule_interval_seconds"),
            ps.executor_instance.label("schedule_executor"),
            ps.generation.label("schedule_generation"),
            ps.last_sequence.label("schedule_last_sequence"),
            ps.next_scheduled_at.label("schedule_next_scheduled_at"),
            ps.inflight_sequence.label("schedule_inflight_sequence"),
            ps.inflight_scheduled_at.label("schedule_inflight_scheduled_at"),
            ps.inflight_expires_at.label("schedule_inflight_expires_at"),
            ps.last_scheduled_at.label("schedule_last_scheduled_at"),
            ps.last_observed_at.label("schedule_last_observed_at"),
            ps.last_received_at.label("schedule_last_received_at"),
            ps.last_gap_at.label("schedule_last_gap_at"),
            ps.last_gap_reason.label("schedule_last_gap_reason"),
            ps.last_sampler_error.label("schedule_last_sampler_error"),
            ps.consecutive_gaps.label("schedule_consecutive_gaps"),
            func.clock_timestamp().label("now"),
        )
        .select_from(
            keys.outerjoin(policy, true())
            .outerjoin(probe_schedules, ps.policy_id == policy.c.policy_id)
            .outerjoin(trial, true())
            .outerjoin(latest, true())
        )
    )
    if overview is not None:
        target = delivery_targets.c
        success = (
            select(s.observed_at)
            .where(
                s.policy_id == policy.c.policy_id,
                s.passed,
                s.executor_instance.is_not_distinct_from(latest.c.executor_instance),
                s.generation.is_not_distinct_from(latest.c.generation),
            )
            .order_by(s.sequence.desc())
            .limit(1)
            .scalar_subquery()
        )
        query = (
            query.outerjoin(
                delivery_targets,
                and_(
                    target.project_id == overview.project_id,
                    target.target_id == overview.target_id,
                    target.installation_id == overview.installation_id,
                    target.executor_reconciliation["pending"].astext.is_(None),
                ),
            )
            .add_columns(
                target.registration_json["executor_instance"].astext.label("current_executor"),
                target.registration_json["generation"].astext.cast(BigInteger).label("current_generation"),
                success.label("last_success_at"),
            )
        )
    return list(connection.execute(query))


def _trial(row, now: datetime) -> ProbeTrial | None:
    if not row.trial_id:
        return None
    return ProbeTrial(
        command_id=row.trial_command,
        trial_id=row.trial_id,
        probe_key=row.probe_key,
        settings=row.trial_settings,
        created_at=row.trial_at,
        result=row.trial_result,
        expired=row.trial_result is None and now >= row.trial_at + timedelta(seconds=TRIAL_SECONDS),
    )


def _trial_job(
    row,
    plan_id=None,
    *,
    now: datetime | None = None,
    allowed_sources: tuple[str, ...] | None = None,
) -> ProbeJob | None:
    trial = _trial(row, now or row.now)
    if trial is None or trial.result is not None or trial.expired:
        return None
    if allowed_sources is not None and trial.settings.source not in allowed_sources:
        return None
    return ProbeJob(
        binding_id=row.binding_id,
        probe_key=row.probe_key,
        plan_id=plan_id,
        trial_id=trial.trial_id,
        sequence=1,
        settings=trial.settings,
        scheduled_at=trial.created_at,
        expires_at=trial.created_at + timedelta(seconds=TRIAL_SECONDS),
    )


def _trial_job_matches(job: ProbeJob, expected: ProbeJob | None) -> bool:
    if expected is None:
        return False
    if (
        job.binding_id != expected.binding_id
        or job.probe_key != expected.probe_key
        or job.plan_id != expected.plan_id
        or job.trial_id != expected.trial_id
        or job.policy_id is not None
        or job.sequence != expected.sequence
        or job.settings != expected.settings
    ):
        return False
    if job.scheduled_at is not None and expected.scheduled_at is not None:
        if job.scheduled_at != expected.scheduled_at:
            return False
    return True


def _schedule_view_from_row(row, now: datetime) -> SimpleNamespace:
    """将联合查询行或回退样本信息统一整理为调度状态视图。"""
    if row.schedule_policy_id is not None:
        return SimpleNamespace(
            enabled=bool(row.schedule_enabled),
            interval_seconds=int(row.schedule_interval_seconds),
            executor_instance=row.schedule_executor,
            generation=row.schedule_generation,
            last_sequence=int(row.schedule_last_sequence or 0),
            next_scheduled_at=row.schedule_next_scheduled_at,
            inflight_sequence=row.schedule_inflight_sequence,
            inflight_scheduled_at=row.schedule_inflight_scheduled_at,
            inflight_expires_at=row.schedule_inflight_expires_at,
            last_scheduled_at=row.schedule_last_scheduled_at,
            last_observed_at=row.schedule_last_observed_at,
            last_received_at=row.schedule_last_received_at,
            last_gap_at=row.schedule_last_gap_at,
            last_gap_reason=row.schedule_last_gap_reason,
            last_sampler_error=row.schedule_last_sampler_error,
            consecutive_gaps=int(row.schedule_consecutive_gaps or 0),
        )
    settings_dict = row.settings_json or {}
    enabled = bool(settings_dict.get("enabled", True))
    interval = int(settings_dict.get("interval_seconds", 60))
    if row.sequence:
        anchor = row.scheduled_at or row.observed_at
        next_due = (anchor + timedelta(seconds=interval)) if enabled and anchor is not None else None
    else:
        next_due = now if enabled else None
    return SimpleNamespace(
        enabled=enabled,
        interval_seconds=interval,
        executor_instance=row.executor_instance,
        generation=row.generation,
        last_sequence=int(row.sequence or 0),
        next_scheduled_at=next_due,
        inflight_sequence=None,
        inflight_scheduled_at=None,
        inflight_expires_at=None,
        last_scheduled_at=row.scheduled_at,
        last_observed_at=row.observed_at,
        last_received_at=row.received_at,
        last_gap_at=row.observed_at if row.gap_before else None,
        last_gap_reason=row.gap_reason,
        last_sampler_error=row.sampler_error,
        consecutive_gaps=0,
    )


def _plan_next_dispatch(
    schedule,
    settings: ProbeSettings,
    now: datetime,
    *,
    executor_instance: str | None = None,
    generation: int | None = None,
    is_internal: bool = False,
) -> _PlannedDispatch | None:
    """基于精确秒级调度账本决定当前是否派发新探针、序号、计划时间与缺口标记。"""
    if not settings.enabled or not schedule.enabled:
        return None
    interval = int(settings.interval_seconds)
    timeout = int(settings.timeout_seconds)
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
        next_seq = max(last_sequence, int(inflight_seq or 0)) + 1
        scheduled_at = now
        return _PlannedDispatch(
            sequence=next_seq,
            scheduled_at=scheduled_at,
            expires_at=_job_expires_at(scheduled_at, interval, timeout),
            gap_reason="executor_changed",
            gap_at=now,
            consecutive_gaps=consecutive_gaps + 1,
            executor_changed=True,
        )

    if inflight_seq is not None:
        inflight_expires = schedule.inflight_expires_at
        if inflight_expires is not None and now < inflight_expires:
            return None
        next_seq = max(last_sequence, int(inflight_seq)) + 1
        scheduled_at = now
        return _PlannedDispatch(
            sequence=next_seq,
            scheduled_at=scheduled_at,
            expires_at=_job_expires_at(scheduled_at, interval, timeout),
            gap_reason="expired",
            gap_at=now,
            consecutive_gaps=consecutive_gaps + 1,
            executor_changed=False,
        )

    due_at = schedule.next_scheduled_at or now
    if now < due_at:
        return None

    next_seq = last_sequence + 1
    if now >= due_at + timedelta(seconds=interval):
        scheduled_at = now
        return _PlannedDispatch(
            sequence=next_seq,
            scheduled_at=scheduled_at,
            expires_at=_job_expires_at(scheduled_at, interval, timeout),
            gap_reason="missed_window",
            gap_at=now,
            consecutive_gaps=consecutive_gaps + 1,
            executor_changed=False,
        )

    scheduled_at = due_at
    return _PlannedDispatch(
        sequence=next_seq,
        scheduled_at=scheduled_at,
        expires_at=_job_expires_at(scheduled_at, interval, timeout),
        gap_reason=None,
        gap_at=None,
        consecutive_gaps=consecutive_gaps,
        executor_changed=False,
    )


def _apply_schedule_dispatch(
    connection,
    *,
    policy_id: str,
    plan: _PlannedDispatch,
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
    plans = _binding_plans(connection, ids)
    active_ids = [bid for bid in ids if bid in plans]
    if not active_ids:
        return (), False

    _ensure_missing_schedules(connection, now=now, binding_ids=active_ids, sources=INTERNAL_PROBE_SOURCES)
    pairs = _probe_key_pairs(connection, active_ids)
    if not pairs:
        return (), False
    executors = (
        {}
        if executor_instance is not None and generation is not None
        else _binding_executors(connection, active_ids)
    )

    candidates: list[tuple[tuple, ProbeJob, str | None, _PlannedDispatch | None, str | None, int | None]] = []
    for row in _rows_for_pairs(connection, pairs):
        plan_id = plans.get(row.binding_id)
        exec_inst, gen = (
            (executor_instance, generation)
            if executor_instance is not None and generation is not None
            else executors.get(row.binding_id, (None, None))
        )
        trial_job = _trial_job(row, plan_id, now=now, allowed_sources=INTERNAL_PROBE_SOURCES)
        if trial_job is not None:
            sort_key = (0, 0, row.trial_at, row.binding_id, row.probe_key)
            candidates.append((sort_key, trial_job, None, None, exec_inst, gen))
            continue

        if not row.policy_id or row.policy_source not in INTERNAL_PROBE_SOURCES:
            continue
        settings = ProbeSettings.model_validate(row.settings_json)
        schedule = _schedule_view_from_row(row, now)
        planned = _plan_next_dispatch(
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
        sort_key = (1, never_probed, due_at, row.binding_id, row.probe_key)
        candidates.append((sort_key, job, row.policy_id, planned, exec_inst, gen))

    candidates.sort(key=lambda item: item[0])
    clamped = max(1, min(_MAX_PROBE_BATCH_LIMIT, int(limit)))
    selected = candidates[:clamped]

    # 对本次实际下发的机内策略作业逐条加行锁登记在途，避免多轮快速轮询重复下发同一序号。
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
        fresh_plan = _plan_next_dispatch(
            fresh_schedule,
            job.settings,
            now,
            executor_instance=exec_inst,
            generation=gen,
            is_internal=True,
        )
        if fresh_plan is None:
            continue
        _apply_schedule_dispatch(
            connection,
            policy_id=policy_id,
            plan=fresh_plan,
            now=now,
            executor_instance=exec_inst,
            generation=gen,
            update_executor=bool(fresh_plan.executor_changed or (fresh_schedule.executor_instance is None and exec_inst is not None)),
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

    return tuple(dispatched), len(candidates) > clamped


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
        b.value_json["installation_id"].astext == installation_id,
        b.confirmed_plan_id.is_not(None),
    )
    if project_id is not None:
        query = query.where(b.project_id == project_id)
    if target_id is not None:
        query = query.where(b.value_json["target_id"].astext == target_id)
    binding_ids = tuple(connection.scalars(query.order_by(b.binding_id.asc())).all())
    return _due_internal_jobs_for_bindings(
        connection,
        binding_ids,
        now,
        limit=limit,
        executor_instance=executor_instance,
        generation=generation,
    )


def internal_jobs(
    connection,
    bindings: tuple[EnvironmentBinding, ...],
    executor_instance: str,
    generation: int,
) -> tuple[ProbeJob, ...]:
    """兼容调用入口，按当前时间返回首批机内探针作业。"""
    now = connection.scalar(select(func.clock_timestamp()))
    ids = tuple(item.binding_id for item in bindings)
    batch, _ = _due_internal_jobs_for_bindings(
        connection,
        ids,
        now,
        limit=_MAX_PROBE_BATCH_LIMIT,
        executor_instance=executor_instance,
        generation=generation,
    )
    return batch


def claim_due_external_probe_batches(
    connection,
    now: datetime,
    *,
    max_bindings: int = 32,
    max_per_binding: int = 32,
) -> tuple[tuple[str, tuple[ProbeJob, ...]], ...]:
    """按到期时间升序分环境领取到期机外探针与试跑作业，使用行锁和在途登记防止重复派发。"""
    max_bindings = max(1, int(max_bindings))
    max_per_binding = max(1, int(max_per_binding))

    _ensure_missing_schedules(connection, now=now, sources=EXTERNAL_PROBE_SOURCES)

    batches: dict[str, list[ProbeJob]] = {}
    earliest_due: dict[str, datetime] = {}

    # 1. 收集未完成且未过期的机外试跑（试跑不改写 probe_schedules）。
    t = probe_trials.c
    trial_cutoff = now - timedelta(seconds=TRIAL_SECONDS)
    trial_rows = connection.execute(
        select(t.trial_id, t.binding_id, t.probe_key, t.settings_json, t.created_at)
        .where(
            t.source.in_(EXTERNAL_PROBE_SOURCES),
            t.result_json.is_(None),
            t.created_at > trial_cutoff,
        )
        .order_by(t.created_at.asc(), t.binding_id.asc(), t.probe_key.asc())
        .limit(max_bindings * max_per_binding)
    )
    for row in trial_rows:
        binding_id = row.binding_id
        if binding_id not in batches and len(batches) >= max_bindings:
            continue
        bucket = batches.setdefault(binding_id, [])
        if len(bucket) >= max_per_binding:
            continue
        settings = ProbeSettings.model_validate(row.settings_json)
        bucket.append(
            ProbeJob(
                binding_id=binding_id,
                probe_key=row.probe_key,
                trial_id=row.trial_id,
                sequence=1,
                settings=settings,
                scheduled_at=row.created_at,
                expires_at=row.created_at + timedelta(seconds=TRIAL_SECONDS),
            )
        )
        prev = earliest_due.get(binding_id)
        if prev is None or row.created_at < prev:
            earliest_due[binding_id] = row.created_at

    # 2. 按 next_scheduled_at ASC 加行锁领取到期且不在有效在途中的机外策略作业。
    ps, p = probe_schedules.c, probe_policies.c
    due_rows = connection.execute(
        select(
            ps.policy_id,
            ps.binding_id,
            ps.probe_key,
            ps.source,
            ps.enabled,
            ps.interval_seconds,
            ps.executor_instance,
            ps.generation,
            ps.last_sequence,
            ps.next_scheduled_at,
            ps.inflight_sequence,
            ps.inflight_scheduled_at,
            ps.inflight_expires_at,
            ps.last_gap_at,
            ps.last_gap_reason,
            ps.consecutive_gaps,
            p.settings_json,
        )
        .select_from(probe_schedules.join(probe_policies, p.policy_id == ps.policy_id))
        .where(
            ps.source.in_(EXTERNAL_PROBE_SOURCES),
            ps.enabled.is_(True),
            or_(ps.next_scheduled_at.is_(None), ps.next_scheduled_at <= now),
            or_(
                ps.inflight_sequence.is_(None),
                ps.inflight_expires_at.is_(None),
                ps.inflight_expires_at <= now,
            ),
        )
        .order_by(
            func.coalesce(ps.next_scheduled_at, now).asc(),
            ps.binding_id.asc(),
            ps.probe_key.asc(),
        )
        .limit(max_bindings * max_per_binding)
        .with_for_update(of=probe_schedules, skip_locked=True)
    ).mappings().all()

    for row in due_rows:
        binding_id = row["binding_id"]
        if binding_id not in batches and len(batches) >= max_bindings:
            continue
        bucket = batches.setdefault(binding_id, [])
        if len(bucket) >= max_per_binding:
            continue
        settings = ProbeSettings.model_validate(row["settings_json"])
        if not settings.enabled:
            connection.execute(
                update(probe_schedules)
                .where(ps.policy_id == row["policy_id"])
                .values(
                    enabled=False,
                    next_scheduled_at=None,
                    inflight_sequence=None,
                    inflight_scheduled_at=None,
                    inflight_expires_at=None,
                    last_gap_reason="policy_disabled",
                    last_gap_at=now,
                    updated_at=now,
                )
            )
            continue
        schedule = SimpleNamespace(**row)
        planned = _plan_next_dispatch(schedule, settings, now, is_internal=False)
        if planned is None:
            continue
        _apply_schedule_dispatch(
            connection,
            policy_id=row["policy_id"],
            plan=planned,
            now=now,
        )
        bucket.append(
            ProbeJob(
                binding_id=binding_id,
                probe_key=row["probe_key"],
                policy_id=row["policy_id"],
                sequence=planned.sequence,
                settings=settings,
                scheduled_at=planned.scheduled_at,
                expires_at=planned.expires_at,
            )
        )
        due_time = row["next_scheduled_at"] or now
        prev = earliest_due.get(binding_id)
        if prev is None or due_time < prev:
            earliest_due[binding_id] = due_time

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
            .where(
                ps.policy_id == job.policy_id,
                ps.inflight_sequence == job.sequence,
            )
            .values(
                inflight_sequence=None,
                inflight_scheduled_at=None,
                inflight_expires_at=None,
                updated_at=now,
            )
        )


def external_jobs(connection, binding_id: str, now: datetime) -> tuple[ProbeJob, ...]:
    """兼容调用入口：按 probe_schedules 秒级到期返回指定环境待试跑或到期的机外探针作业。"""
    _ensure_missing_schedules(connection, now=now, binding_ids=[binding_id], sources=EXTERNAL_PROBE_SOURCES)
    pairs = _probe_key_pairs(connection, [binding_id])
    if not pairs:
        return ()
    jobs: list[ProbeJob] = []
    for row in _rows_for_pairs(connection, pairs):
        trial_job = _trial_job(row, now=now, allowed_sources=EXTERNAL_PROBE_SOURCES)
        if trial_job is not None:
            jobs.append(trial_job)
            continue
        if not row.policy_id or row.policy_source not in EXTERNAL_PROBE_SOURCES:
            continue
        settings = ProbeSettings.model_validate(row.settings_json)
        schedule = _schedule_view_from_row(row, now)
        planned = _plan_next_dispatch(schedule, settings, now, is_internal=False)
        if planned is None:
            continue
        jobs.append(
            ProbeJob(
                binding_id=row.binding_id,
                probe_key=row.probe_key,
                policy_id=row.policy_id,
                settings=settings,
                sequence=planned.sequence,
                scheduled_at=planned.scheduled_at,
                expires_at=planned.expires_at,
            )
        )
    return tuple(jobs)


def external_job(connection, binding_id: str, now: datetime) -> ProbeJob | None:
    jobs = external_jobs(connection, binding_id, now)
    return jobs[0] if jobs else None


def record_external_sampler_error(
    connection,
    job: ProbeJob,
    error_detail: str,
    now: datetime,
) -> None:
    """记录机外采样器自身异常（如 SSRF 拦截、参数错误或内部异常），不伪造目标服务探测样本。"""
    if job.policy_id is None:
        return
    _ensure_missing_schedules(connection, now=now, policy_id=job.policy_id)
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
            .values(
                inflight_sequence=None,
                inflight_scheduled_at=None,
                inflight_expires_at=None,
                updated_at=now,
            )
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
            inflight_sequence=None,
            inflight_scheduled_at=None,
            inflight_expires_at=None,
            next_scheduled_at=now + timedelta(seconds=interval),
            updated_at=now,
        )
    )


def _record_sample(
    connection,
    row,
    report: ProbeReport,
    executor_instance: str | None = None,
    generation: int | None = None,
    *,
    allowed_sources: tuple[str, ...],
    evaluate_after: bool = True,
    client=None,
    now: datetime | None = None,
) -> bool:
    job = report.job
    if not row.policy_id or job.policy_id != row.policy_id or job.trial_id is not None:
        return False
    if row.policy_source not in allowed_sources or job.settings.source not in allowed_sources:
        return False
    if job.binding_id != row.binding_id or job.probe_key != row.probe_key:
        return False
    expected_settings = ProbeSettings.model_validate(row.settings_json)
    if not expected_settings.enabled or job.settings != expected_settings:
        return False

    effective_now = now if now is not None else row.now
    observed_at = effective_now if report.observed_at > effective_now else report.observed_at
    if observed_at < row.created_at:
        return False

    _ensure_missing_schedules(connection, now=effective_now, policy_id=row.policy_id)
    ps = probe_schedules.c
    sched_row = connection.execute(
        select(probe_schedules)
        .where(ps.policy_id == row.policy_id)
        .with_for_update()
    ).mappings().one_or_none()
    if sched_row is None or not sched_row["enabled"]:
        return False

    is_internal = job.settings.source in INTERNAL_PROBE_SOURCES
    last_sequence = int(sched_row["last_sequence"] or 0)
    inflight_seq = sched_row["inflight_sequence"]
    interval = int(expected_settings.interval_seconds)

    # 先判定重复序号或已落后序号：严格幂等返回 False，绝不覆盖调度账本。
    if job.sequence <= last_sequence:
        return False

    # 判定是否属于执行器变更（对比调度账本和最近一条落盘样本）。
    schedule_executor_changed = (
        is_internal
        and last_sequence > 0
        and (sched_row["executor_instance"], sched_row["generation"]) != (executor_instance, generation)
    )
    sample_executor_changed = (
        is_internal
        and bool(row.sequence)
        and last_sequence == int(row.sequence)
        and (row.executor_instance, row.generation) != (executor_instance, generation)
    )
    executor_changed = (
        schedule_executor_changed
        or sample_executor_changed
        or (
            int(sched_row["consecutive_gaps"] or 0) > 0
            and sched_row["last_gap_reason"] == "executor_changed"
        )
    )

    # 核对期望序号与计划时间。
    if inflight_seq is not None:
        if schedule_executor_changed:
            expected_seq = max(last_sequence, int(inflight_seq)) + 1
            if job.sequence not in {expected_seq, last_sequence + 1}:
                return False
        else:
            if job.sequence != int(inflight_seq):
                return False
            if (
                job.scheduled_at is not None
                and sched_row["inflight_scheduled_at"] is not None
                and job.scheduled_at != sched_row["inflight_scheduled_at"]
            ):
                return False
    else:
        if job.sequence != last_sequence + 1:
            return False
        if (
            not executor_changed
            and sched_row["next_scheduled_at"] is not None
            and effective_now < sched_row["next_scheduled_at"]
        ):
            return False

    last_observed_at = sched_row["last_observed_at"] or row.observed_at
    if not executor_changed and last_observed_at is not None and observed_at <= last_observed_at:
        return False

    # 计算本次样本绑定的计划时间、有效期与前序缺口标记。
    sample_scheduled_at = (
        job.scheduled_at
        or sched_row["inflight_scheduled_at"]
        or sched_row["next_scheduled_at"]
        or observed_at
    )
    sample_expires_at = job.expires_at or sched_row["inflight_expires_at"] or _job_expires_at(
        sample_scheduled_at, interval, expected_settings.timeout_seconds
    )

    gap_before = False
    gap_reason: str | None = None
    sample_sampler_error: str | None = None
    if executor_changed:
        gap_before = True
        gap_reason = "executor_changed"
    elif int(sched_row["consecutive_gaps"] or 0) > 0 and sched_row["last_gap_reason"]:
        gap_before = True
        gap_reason = str(sched_row["last_gap_reason"])
        if gap_reason == "sampler_error" and sched_row["last_sampler_error"]:
            sample_sampler_error = str(sched_row["last_sampler_error"])[:256]
    elif last_sequence > 0:
        prev_anchor = sched_row["last_scheduled_at"] or last_observed_at
        if prev_anchor is not None:
            expected_due = prev_anchor + timedelta(seconds=interval)
            if sample_scheduled_at >= expected_due + timedelta(seconds=interval):
                gap_before = True
                gap_reason = "missed_window"
            elif job.scheduled_at is None and observed_at >= prev_anchor + timedelta(seconds=2 * interval):
                gap_before = True
                gap_reason = "missed_window"

    inserted = connection.scalar(
        pg_insert(probe_samples)
        .values(
            policy_id=row.policy_id,
            sequence=job.sequence,
            executor_instance=executor_instance,
            generation=generation,
            observed_at=observed_at,
            received_at=effective_now,
            passed=report.result.passed,
            result_json=report.result.model_dump(mode="json"),
            scheduled_at=sample_scheduled_at,
            expires_at=sample_expires_at,
            gap_before=gap_before,
            gap_reason=gap_reason,
            sampler_error=sample_sampler_error,
        )
        .on_conflict_do_nothing()
        .returning(probe_samples.c.sequence)
    )
    if not inserted:
        return False

    # 仅在样本实际落盘后推进调度账本；若当前时间已落后下一窗口一个周期以上，记录缺口并重锚，不补造样本。
    next_due = sample_scheduled_at + timedelta(seconds=interval)
    if effective_now >= next_due + timedelta(seconds=interval):
        reanchored = observed_at + timedelta(seconds=interval)
        next_scheduled_at = reanchored if reanchored > effective_now else effective_now
        next_consecutive_gaps = 1
        next_last_gap_at = effective_now
        next_last_gap_reason = "missed_window"
    else:
        next_scheduled_at = next_due
        next_consecutive_gaps = 0
        prior_gap_recorded = int(sched_row["consecutive_gaps"] or 0) > 0 and sched_row["last_gap_at"] is not None
        next_last_gap_at = (
            effective_now
            if (gap_before and not prior_gap_recorded)
            else sched_row["last_gap_at"]
        )
        next_last_gap_reason = gap_reason if gap_before else sched_row["last_gap_reason"]

    connection.execute(
        update(probe_schedules)
        .where(ps.policy_id == row.policy_id)
        .values(
            executor_instance=executor_instance if is_internal else sched_row["executor_instance"],
            generation=generation if is_internal else sched_row["generation"],
            last_sequence=job.sequence,
            next_scheduled_at=next_scheduled_at,
            inflight_sequence=None,
            inflight_scheduled_at=None,
            inflight_expires_at=None,
            last_scheduled_at=sample_scheduled_at,
            last_observed_at=observed_at,
            last_received_at=effective_now,
            last_gap_at=next_last_gap_at,
            last_gap_reason=next_last_gap_reason,
            last_sampler_error=None,
            consecutive_gaps=next_consecutive_gaps,
            updated_at=effective_now,
        )
    )

    normalized_report = report if observed_at == report.observed_at else report.model_copy(update={"observed_at": observed_at})
    record_probe(connection, row, normalized_report, gap_before=gap_before)
    evaluate_monitoring_observation_on_sample(
        connection,
        binding_id=row.binding_id,
        probe_key=row.probe_key,
        passed=report.result.passed,
        observed_at=observed_at,
        executor_instance=executor_instance,
        generation=generation,
        client=client,
    )
    if evaluate_after:
        _call_evaluate(connection, row.binding_id, client=client, now=now)
    return True


def _persist_internal_probe_reports(
    connection,
    *,
    binding_id: str,
    plan_id: str | None,
    executor_instance: str,
    generation: int,
    reports: Sequence[ProbeReport],
    reference_observed_at: datetime | None = None,
    enforce_observation_window: bool = True,
    client=None,
    now: datetime | None = None,
) -> int:
    valid_reports: list[ProbeReport] = []
    for report in reports:
        job = report.job
        if job.binding_id != binding_id or job.settings.source not in INTERNAL_PROBE_SOURCES:
            continue
        if (
            enforce_observation_window
            and reference_observed_at is not None
            and abs((reference_observed_at - report.observed_at).total_seconds()) > 60
        ):
            continue
        if job.plan_id is not None and plan_id is not None and job.plan_id != plan_id:
            continue
        if not job.trial_id and plan_id is None:
            continue
        valid_reports.append(report)
    if not valid_reports:
        return 0

    pairs = sorted({(binding_id, report.job.probe_key) for report in valid_reports})
    rows_by_key = {row.probe_key: row for row in _rows_for_pairs(connection, pairs)}
    recorded = 0
    samples_inserted = 0

    for report in valid_reports:
        row = rows_by_key.get(report.job.probe_key)
        if row is None:
            continue
        effective_now = now if now is not None else row.now
        normalized = (
            report.model_copy(update={"observed_at": effective_now})
            if report.observed_at > effective_now
            else report
        )
        job = normalized.job
        if job.trial_id:
            expected_trial = _trial_job(row, plan_id, now=effective_now, allowed_sources=INTERNAL_PROBE_SOURCES)
            if _trial_job_matches(job, expected_trial) and normalized.observed_at >= row.trial_at:
                connection.execute(
                    update(probe_trials)
                    .where(probe_trials.c.trial_id == job.trial_id)
                    .values(result_json=normalized.result.model_dump(mode="json"))
                )
                recorded += 1
            continue
        if _record_sample(
            connection,
            row,
            normalized,
            executor_instance,
            generation,
            allowed_sources=INTERNAL_PROBE_SOURCES,
            evaluate_after=False,
            client=client,
            now=now,
        ):
            recorded += 1
            samples_inserted += 1

    if samples_inserted > 0:
        _call_evaluate(connection, binding_id, client=client, now=now)
    return recorded


def record_remote_probes(
    connection,
    binding: EnvironmentBinding | str | None,
    observation: TargetObservation,
    reports: Sequence[ProbeReport],
    *,
    client=None,
    now: datetime | None = None,
) -> int:
    """批量保存随观测附带的机内探针上报结果，聚合指标并驱动监测观察与故障评估。"""
    binding_id = (
        binding.binding_id
        if isinstance(binding, EnvironmentBinding)
        else (binding or observation.binding_id)
    )
    if binding_id != observation.binding_id or not reports:
        return 0
    plans = _binding_plans(connection, [binding_id])
    if binding_id not in plans:
        return 0
    return _persist_internal_probe_reports(
        connection,
        binding_id=binding_id,
        plan_id=plans[binding_id],
        executor_instance=observation.executor_instance,
        generation=observation.generation,
        reports=reports,
        reference_observed_at=observation.observed_at,
        enforce_observation_window=True,
        client=client,
        now=now,
    )


def record_async_remote_probes(
    uow,
    credential,
    request: RemoteProbeReportRequest,
    *,
    client=None,
    now: datetime | None = None,
) -> RemoteProbeReportAck:
    """异步独立探针上报入库：核对执行器与确认计划，不受 60 秒主循环观测窗口约束。"""
    connection = uow.connection
    project_id = credential["project_id"]
    row, binding = lock_binding(connection, project_id, request.binding_id)
    if (
        binding.target_id != credential["target_id"]
        or binding.installation_id != credential["installation_id"]
    ):
        raise TaskBoundaryError("remote_target_scope_mismatch", status_code=403)
    target = read_target(connection, project_id, binding.target_id, binding.installation_id)
    if request.executor_instance != target.executor_instance or request.generation != target.generation:
        raise TaskBoundaryError("remote_executor_stale")
    accepted = _persist_internal_probe_reports(
        connection,
        binding_id=binding.binding_id,
        plan_id=row["confirmed_plan_id"],
        executor_instance=request.executor_instance,
        generation=request.generation,
        reports=request.probes,
        reference_observed_at=None,
        enforce_observation_window=False,
        client=client,
        now=now,
    )
    return RemoteProbeReportAck(binding_id=binding.binding_id, accepted=accepted)


def record_async_remote_evidence(
    uow,
    credential,
    request: RemoteEvidenceReportRequest,
    *,
    client=None,
) -> RemoteEvidenceReportAck:
    """异步独立服务日志与资源指标上报入库，核对执行器归属与已知服务清单。"""
    del client
    connection = uow.connection
    project_id = credential["project_id"]
    row, binding = lock_binding(connection, project_id, request.binding_id)
    if (
        binding.target_id != credential["target_id"]
        or binding.installation_id != credential["installation_id"]
    ):
        raise TaskBoundaryError("remote_target_scope_mismatch", status_code=403)
    target = read_target(connection, project_id, binding.target_id, binding.installation_id)
    if request.executor_instance != target.executor_instance or request.generation != target.generation:
        raise TaskBoundaryError("remote_executor_stale")

    now = connection.scalar(select(func.clock_timestamp()))
    obs = latest_observation(connection, binding, current_only=True)
    known_services: dict[str, str] = {}
    if obs is not None:
        for role, svc in obs.state.services.items():
            if svc.operation_id:
                known_services[role] = svc.state
    if row["confirmed_plan_id"]:
        try:
            plan = read_object(connection, project_id, "plan", row["confirmed_plan_id"]).value
            for role in plan.normalized_spec.services:
                known_services.setdefault(role, "running")
        except TaskBoundaryError:
            pass

    valid_samples = tuple(
        sample for sample in request.evidence.samples if sample.service in known_services
    )
    if not valid_samples:
        return RemoteEvidenceReportAck(binding_id=binding.binding_id, accepted=0)

    effective_at = min(request.observed_at, now)
    synthetic_observation = SimpleNamespace(
        binding_id=binding.binding_id,
        observed_at=effective_at,
        state=SimpleNamespace(
            services={
                role: SimpleNamespace(state=state)
                for role, state in known_services.items()
            }
        ),
    )
    record_services(connection, synthetic_observation, valid_samples, now)
    return RemoteEvidenceReportAck(binding_id=binding.binding_id, accepted=len(valid_samples))


def record_internal(
    connection,
    observation: TargetObservation,
    report: ProbeReport,
    *,
    client=None,
    now: datetime | None = None,
) -> int:
    """兼容单条机内探针上报入口。"""
    return record_remote_probes(
        connection,
        observation.binding_id,
        observation,
        (report,),
        client=client,
        now=now,
    )


def record_external(
    connection,
    report: ProbeReport,
    *,
    client=None,
    now: datetime | None = None,
    evaluate_after: bool = True,
) -> bool:
    """保存机外探针试跑结果或正式样本，聚合指标并按需驱动故障评估。"""
    job = report.job
    if job.settings.source not in EXTERNAL_PROBE_SOURCES:
        return False
    binding_id = job.binding_id
    locked = connection.scalar(
        select(environment_bindings.c.binding_id)
        .where(environment_bindings.c.binding_id == binding_id)
        .with_for_update()
    )
    if locked is None:
        return False
    rows = _rows_for_pairs(connection, [(binding_id, job.probe_key)])
    if not rows:
        return False
    row = rows[0]
    effective_now = now if now is not None else row.now
    normalized = (
        report.model_copy(update={"observed_at": effective_now})
        if report.observed_at > effective_now
        else report
    )
    if job.trial_id:
        expected_trial = _trial_job(row, now=effective_now, allowed_sources=EXTERNAL_PROBE_SOURCES)
        if _trial_job_matches(job, expected_trial) and normalized.observed_at >= row.trial_at:
            connection.execute(
                update(probe_trials)
                .where(probe_trials.c.trial_id == job.trial_id)
                .values(result_json=normalized.result.model_dump(mode="json"))
            )
            return True
        return False
    return _record_sample(
        connection,
        row,
        normalized,
        allowed_sources=EXTERNAL_PROBE_SOURCES,
        evaluate_after=evaluate_after,
        client=client,
        now=now,
    )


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

    settings = policy.settings
    interval = int(settings.interval_seconds)
    schedule = _schedule_view_from_row(row, now)
    next_scheduled_at = schedule.next_scheduled_at
    last_gap_at = schedule.last_gap_at
    consecutive_gaps = int(schedule.consecutive_gaps or 0)
    last_sampler_error = schedule.last_sampler_error

    # 判断机内探针是否因节点心跳超过 60 秒失联。
    node_unreachable = False
    if internal:
        if not available:
            node_unreachable = True
        elif latest_obs is not None:
            if now >= latest_obs.observed_at + timedelta(seconds=_NODE_HEARTBEAT_TIMEOUT_SECONDS):
                node_unreachable = True
                if last_gap_at is None or last_gap_at < latest_obs.observed_at:
                    last_gap_at = latest_obs.observed_at + timedelta(seconds=_NODE_HEARTBEAT_TIMEOUT_SECONDS)
        else:
            has_fresh_sample = bool(
                latest is not None
                and latest.observed_at <= now < (latest.scheduled_at or latest.observed_at) + timedelta(seconds=2 * interval)
            )
            if not has_fresh_sample and now >= policy.created_at + timedelta(seconds=_NODE_HEARTBEAT_TIMEOUT_SECONDS):
                node_unreachable = True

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


def probe_entries(connection, binding: EnvironmentBinding, now: datetime) -> tuple[ProbeEntry, ...]:
    """返回指定环境当前全部有效命名探针（以及未删除探针的试跑、调度状态与最近样本）。"""
    pairs = _probe_key_pairs(connection, [binding.binding_id])
    if not pairs:
        return ()
    latest_obs = latest_observation(connection, binding, current_only=True)
    entries: list[ProbeEntry] = []
    for row in _rows_for_pairs(connection, pairs, overview=binding):
        trial = _trial(row, now)
        policy_enabled = bool(row.policy_id and row.settings_json.get("enabled", True))
        # 若最新正式策略已被停用且之后没有发起过新试跑，则从活跃探针列表中移除。
        if row.policy_id and not policy_enabled:
            if trial is None or trial.created_at < row.created_at:
                continue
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
            continue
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

        (
            coverage,
            next_scheduled_at,
            gap_reason,
            last_gap_at,
            consecutive_gaps,
            last_sampler_error,
        ) = _compute_entry_gap_and_coverage(
            row=row,
            policy=policy,
            latest=latest,
            internal=internal,
            available=available,
            latest_obs=latest_obs,
            now=now,
        )
        entries.append(
            ProbeEntry(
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
        )
    entries.sort(key=lambda item: (item.source, item.probe_key))
    return tuple(entries)
