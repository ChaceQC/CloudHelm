"""按环境和探测来源派发检查，在调用方的事务里保存试跑结果或正式样本。"""

from datetime import datetime, timedelta

from sqlalchemy import BigInteger, String, and_, column, func, select, true, update, values
from sqlalchemy.dialects.postgresql import insert

from modules.delivery.deployment_tables import delivery_targets, environment_bindings, releases
from modules.operations import targets
from modules.operations.drift import effective_plan_id
from modules.operations.evidence_store import record_probe
from modules.operations.tables import probe_policies, probe_samples, probe_trials
from packages.contracts.p1.delivery_records import EnvironmentBinding, NODE_VARIANT, SITE_VARIANT, TargetObservation
from packages.contracts.p1.probe_records import (
    TRIAL_SECONDS, ObservedState, ProbeEntry, ProbeJob, ProbePolicyRevision, ProbeReport, ProbeTrial,
)


def _probe_plans(connection, binding_ids):
    b, m = environment_bindings.c, releases.c
    site = m.value_json["variant"].astext.in_((SITE_VARIANT, NODE_VARIANT))
    query = (select(b.binding_id, effective_plan_id(b.binding_id, b.environment_revision).label("plan_id"),
                    site.label("site"))
        .join(releases, m.release_id == b.release_id).where(b.binding_id.in_(binding_ids)))
    return {row.binding_id: row for row in connection.execute(query)}


def site_plans(connection, binding_ids):
    return {key: plan.plan_id for key, plan in _probe_plans(connection, binding_ids).items() if plan.site}


def _rows(connection, pairs, *, overview: EnvironmentBinding | None = None):
    """一轮轮询批量查各环境的当前策略、最近样本和最后一次试跑。"""
    keys = values(column("binding_id", String), column("source", String), name="requested").data(pairs)
    p, t, s = probe_policies.c, probe_trials.c, probe_samples.c
    policy = select(p.policy_id, p.revision, p.settings_json, p.command_id, p.created_at).where(
        p.binding_id == keys.c.binding_id, p.source == keys.c.source,
    ).order_by(p.revision.desc()).limit(1).lateral("policy")
    trial = select(t.trial_id, t.settings_json.label("trial_settings"), t.command_id.label("trial_command"),
        t.created_at.label("trial_at"), t.result_json.label("trial_result")).where(
        t.binding_id == keys.c.binding_id, t.source == keys.c.source,
    ).order_by(t.created_at.desc(), t.trial_id.desc()).limit(1).lateral("trial")
    latest = select(s.sequence, s.executor_instance, s.generation, s.observed_at, s.received_at, s.result_json).where(
        s.policy_id == policy.c.policy_id,
    ).order_by(s.sequence.desc()).limit(1).lateral("latest")
    query = select(keys, policy, trial, latest, func.clock_timestamp().label("now")).select_from(
        keys.outerjoin(policy, true()).outerjoin(trial, true()).outerjoin(latest, true()))
    if overview:
        target = delivery_targets.c
        success = select(s.observed_at).where(
            s.policy_id == policy.c.policy_id, s.passed,
            s.executor_instance.is_not_distinct_from(latest.c.executor_instance),
            s.generation.is_not_distinct_from(latest.c.generation),
        ).order_by(s.sequence.desc()).limit(1).scalar_subquery()
        query = query.outerjoin(delivery_targets, and_(
            target.project_id == overview.project_id, target.target_id == overview.target_id,
            target.installation_id == overview.installation_id, target.executor_reconciliation["pending"].astext.is_(None),
        )).add_columns(
            target.registration_json["executor_instance"].astext.label("current_executor"),
            target.registration_json["generation"].astext.cast(BigInteger).label("current_generation"),
            success.label("last_success_at"),
        ).order_by(keys.c.source.desc())
    return connection.execute(query)


def _trial(row, now) -> ProbeTrial | None:
    if row.trial_id:
        return ProbeTrial(command_id=row.trial_command, trial_id=row.trial_id, settings=row.trial_settings,
            created_at=row.trial_at, result=row.trial_result,
            expired=row.trial_result is None and now >= row.trial_at + timedelta(seconds=TRIAL_SECONDS))


def _trial_job(row, plan_id=None) -> ProbeJob | None:
    trial = _trial(row, row.now)
    if trial and trial.result is None and not trial.expired:
        return ProbeJob(binding_id=row.binding_id, plan_id=plan_id, trial_id=trial.trial_id, sequence=1, settings=trial.settings)


def _policy_job(row, now, executor_instance=None, generation=None, plan_id=None) -> ProbeJob | None:
    if not row.policy_id:
        return None
    # 换执行器后沿用策略序号，立即重新探测。机外按分钟调度，保留实际观测时间。
    if row.sequence and (row.executor_instance, row.generation) == (executor_instance, generation):
        start = row.received_at if executor_instance else row.observed_at.replace(second=0, microsecond=0)
        if now < start + timedelta(seconds=row.settings_json["interval_seconds"]):
            return None
    return ProbeJob(binding_id=row.binding_id, plan_id=plan_id, policy_id=row.policy_id, settings=row.settings_json,
        sequence=(row.sequence or 0) + 1)


def internal_jobs(connection, bindings: tuple[EnvironmentBinding, ...], executor_instance: str,
                  generation: int) -> tuple[ProbeJob, ...]:
    if not bindings:
        return ()
    jobs = []
    plans = _probe_plans(connection, [binding.binding_id for binding in bindings])
    for row in _rows(connection, [(binding.binding_id, "internal_http") for binding in bindings]):
        plan = plans.get(row.binding_id)
        if not plan:
            continue
        job = _trial_job(row, plan.plan_id) or _policy_job(row, row.now, executor_instance, generation, plan.plan_id)
        if job and (job.settings.check == "site") == plan.site:
            jobs.append(job)
    return tuple(jobs)


def external_job(connection, binding_id: str, now: datetime) -> ProbeJob | None:
    if binding_id != targets.external_binding_id() or site_plans(connection, [binding_id]):
        return None
    row = _rows(connection, [(binding_id, "external_http")]).one()
    return _policy_job(row, now)


def _record_sample(connection, row, report, executor_instance=None, generation=None, *, client=None):
    sample_time = row.now if executor_instance else report.observed_at
    if report.job != _policy_job(row, sample_time, executor_instance, generation, report.job.plan_id):
        return
    if not row.created_at <= report.observed_at <= row.now:
        return
    if row.generation == generation and row.observed_at and report.observed_at <= row.observed_at:
        return
    inserted = connection.scalar(insert(probe_samples).values(
        policy_id=row.policy_id, sequence=report.job.sequence, executor_instance=executor_instance, generation=generation,
        observed_at=report.observed_at, received_at=row.now, passed=report.result.passed,
        result_json=report.result.model_dump(mode="json"),
    ).on_conflict_do_nothing().returning(probe_samples.c.sequence))
    if inserted:
        from modules.operations.incidents import evaluate

        record_probe(connection, row, report)
        evaluate(connection, row.binding_id, client=client)


def record_internal(connection, observation: TargetObservation, report: ProbeReport, *, client=None):
    # 认证通道已核对执行器、上报时间并锁住环境。丢弃不匹配的探测，不影响环境上报。
    job = report.job
    if job.binding_id != observation.binding_id or report.observed_at != observation.observed_at:
        return
    row = _rows(connection, [(observation.binding_id, "internal_http")]).one()
    plan = _probe_plans(connection, [job.binding_id]).get(job.binding_id)
    if not plan or plan.plan_id != job.plan_id or (job.settings.check == "site") != plan.site:
        return
    if report.observed_at > row.now:
        report = report.model_copy(update={"observed_at": row.now})
    if job.trial_id:
        if job == _trial_job(row, plan.plan_id) and report.observed_at >= row.trial_at:
            connection.execute(update(probe_trials).where(probe_trials.c.trial_id == job.trial_id)
                .values(result_json=report.result.model_dump(mode="json")))
        return
    _record_sample(connection, row, report, observation.executor_instance, observation.generation, client=client)


def record_external(connection, report: ProbeReport, *, client=None):
    binding_id = report.job.binding_id
    if binding_id != targets.external_binding_id():
        return
    connection.execute(select(environment_bindings.c.binding_id).where(
        environment_bindings.c.binding_id == binding_id).with_for_update())
    row = _rows(connection, [(binding_id, "external_http")]).one()
    _record_sample(connection, row, report, client=client)


def probe_entries(connection, binding: EnvironmentBinding, now: datetime) -> tuple[ProbeEntry, ...]:
    entries = []
    site = bool(site_plans(connection, [binding.binding_id]))
    pairs = [(binding.binding_id, "internal_http")]
    if not site:
        pairs.append((binding.binding_id, "external_http"))
    for row in _rows(connection, pairs, overview=binding):
        internal = row.source == "internal_http"
        available = row.current_executor is not None if internal else binding.binding_id == targets.external_binding_id()
        policy = latest = None
        coverage = "missing"
        if row.policy_id and (row.settings_json["check"] == "site") == site:
            policy = ProbePolicyRevision(command_id=row.command_id, policy_id=row.policy_id, revision=row.revision,
                settings=row.settings_json, created_at=row.created_at)
        if policy and row.sequence and (not internal or (row.executor_instance, row.generation) == (
                row.current_executor, row.current_generation)):
            latest = ObservedState(policy_id=row.policy_id, sequence=row.sequence, executor_instance=row.executor_instance,
                generation=row.generation, observed_at=row.observed_at, received_at=row.received_at, result=row.result_json)
            expires = row.observed_at + timedelta(seconds=2 * policy.settings.interval_seconds)
            coverage = "current" if available and row.observed_at <= now < expires else "stale"
        entries.append(ProbeEntry(source=row.source, site=site, available=available, coverage=coverage, policy=policy,
            trial=_trial(row, now), latest=latest, last_success_at=row.last_success_at if latest else None))
    return tuple(entries)
