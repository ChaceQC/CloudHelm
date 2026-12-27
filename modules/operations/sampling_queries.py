"""探针策略、试跑、调度账本与最新样本的基础联合查询和视图行转换。"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timedelta
from types import SimpleNamespace

from sqlalchemy import BigInteger, String, and_, column, func, select, true, values

from modules.delivery.deployment_tables import delivery_targets, environment_bindings
from modules.operations.tables import probe_policies, probe_samples, probe_schedules, probe_trials
from packages.contracts.deployments.records import EnvironmentBinding
from packages.contracts.operations.probes import ProbeJob, ProbeTrial, TRIAL_SECONDS

INTERNAL_PROBE_SOURCES = ("internal_http", "internal_tcp")
EXTERNAL_PROBE_SOURCES = ("external_http", "external_tcp")
POLICY_EVENT_SCHEMA = "policy-event-r1"


def job_expires_at(scheduled_at: datetime, interval_seconds: int, timeout_seconds: int) -> datetime:
    return scheduled_at + timedelta(seconds=max(int(interval_seconds), int(timeout_seconds) + 15))


def binding_plans(connection, binding_ids: Sequence[str]) -> dict[str, str | None]:
    if not binding_ids:
        return {}
    b = environment_bindings.c
    query = select(b.binding_id, b.confirmed_plan_id).where(
        b.binding_id.in_(tuple(binding_ids)),
        b.confirmed_plan_id.is_not(None),
    )
    return {row.binding_id: row.confirmed_plan_id for row in connection.execute(query)}


def binding_executors(connection, binding_ids: Sequence[str]) -> dict[str, tuple[str | None, int | None]]:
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
                    target.target_id == b.target_id,
                    target.installation_id == b.installation_id,
                    target.executor_reconciliation["pending"].astext.is_(None),
                ),
            )
        )
        .where(b.binding_id.in_(tuple(binding_ids)))
    )
    return {row.binding_id: (row.executor_instance, row.generation) for row in connection.execute(query)}


def probe_key_pairs(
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


def _pair_laterals(keys):
    p, t, s = probe_policies.c, probe_trials.c, probe_samples.c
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
    return policy, trial, latest


def rows_for_pairs(
    connection,
    pairs: Sequence[tuple[str, str]],
    *,
    overview: EnvironmentBinding | None = None,
):
    """按 (binding_id, probe_key) 批量查最新策略修订、调度账本、最新试跑与最新样本。"""
    if not pairs:
        return []
    keys = values(column("binding_id", String), column("probe_key", String), name="requested").data(list(pairs))
    policy, trial, latest = _pair_laterals(keys)
    ps, s = probe_schedules.c, probe_samples.c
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


def build_trial(row, now: datetime) -> ProbeTrial | None:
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


def build_trial_job(
    row,
    plan_id=None,
    *,
    now: datetime | None = None,
    allowed_sources: tuple[str, ...] | None = None,
) -> ProbeJob | None:
    trial = build_trial(row, now or row.now)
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


def trial_job_matches(job: ProbeJob, expected: ProbeJob | None) -> bool:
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


def schedule_view_from_row(row) -> SimpleNamespace | None:
    """将联合查询行整理为调度状态视图；缺少调度账本行时返回 None。"""
    if row.schedule_policy_id is None:
        return None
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
