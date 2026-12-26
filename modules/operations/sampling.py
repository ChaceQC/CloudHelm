"""按环境和探针键派发多探针检查，在调用方事务内保存试跑、正式样本并驱动故障评估。"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timedelta
from uuid import uuid4

from sqlalchemy import BigInteger, String, and_, column, func, select, true, update, values
from sqlalchemy.dialects.postgresql import insert

from modules.collaboration.errors import TaskBoundaryError
from modules.delivery.deployment_tables import delivery_targets, environment_bindings
from modules.operations.drift import effective_plan_id
from modules.operations.evidence_store import record_probe
from modules.operations.tables import probe_policies, probe_samples, probe_trials
from modules.sync.events import append_event
from packages.contracts.deployments.records import EnvironmentBinding, TargetObservation
from packages.contracts.operations.probes import (
    ObservedState,
    ProbeEntry,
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


def _binding_plans(connection, binding_ids: Sequence[str]) -> dict[str, str | None]:
    if not binding_ids:
        return {}
    b = environment_bindings.c
    query = select(
        b.binding_id,
        b.release_id,
        b.config_revision_id,
        effective_plan_id(b.binding_id, b.environment_revision).label("plan_id"),
    ).where(b.binding_id.in_(tuple(binding_ids)))
    plans: dict[str, str | None] = {}
    for row in connection.execute(query):
        if row.release_id is not None or row.config_revision_id is not None:
            plans[row.binding_id] = row.plan_id
    return plans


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
    """按 (binding_id, probe_key) 批量查最新策略修订、最新试跑与最新样本。"""
    if not pairs:
        return []
    keys = values(column("binding_id", String), column("probe_key", String), name="requested").data(list(pairs))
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
        select(s.sequence, s.executor_instance, s.generation, s.observed_at, s.received_at, s.result_json)
        .where(s.policy_id == policy.c.policy_id)
        .order_by(s.sequence.desc())
        .limit(1)
        .lateral("latest")
    )
    query = select(keys, policy, trial, latest, func.clock_timestamp().label("now")).select_from(
        keys.outerjoin(policy, true()).outerjoin(trial, true()).outerjoin(latest, true())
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


def _trial_job(row, plan_id=None, *, allowed_sources: tuple[str, ...] | None = None) -> ProbeJob | None:
    trial = _trial(row, row.now)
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
    )


def _policy_job(
    row,
    now: datetime,
    executor_instance: str | None = None,
    generation: int | None = None,
    plan_id: str | None = None,
    *,
    allowed_sources: tuple[str, ...] | None = None,
) -> ProbeJob | None:
    if not row.policy_id:
        return None
    if allowed_sources is not None and row.policy_source not in allowed_sources:
        return None
    if not row.settings_json.get("enabled", True):
        return None
    # 换执行器后沿用策略序号立即重新探测；外部探针按分钟调度保留实际观测时间。
    if row.sequence and (row.executor_instance, row.generation) == (executor_instance, generation):
        start = row.received_at if executor_instance else row.observed_at.replace(second=0, microsecond=0)
        if now < start + timedelta(seconds=row.settings_json["interval_seconds"]):
            return None
    return ProbeJob(
        binding_id=row.binding_id,
        probe_key=row.probe_key,
        plan_id=plan_id,
        policy_id=row.policy_id,
        settings=row.settings_json,
        sequence=(row.sequence or 0) + 1,
    )


def next_remote_probes(
    connection,
    binding_ids: Sequence[str] | Sequence[EnvironmentBinding],
    executor_instance: str | None = None,
    generation: int | None = None,
) -> tuple[ProbeJob, ...]:
    """为每个绑定返回全部已启用的机内 HTTP/TCP 探针作业及待执行试跑。"""
    if not binding_ids:
        return ()
    ids = tuple(
        item.binding_id if isinstance(item, EnvironmentBinding) else item
        for item in binding_ids
    )
    plans = _binding_plans(connection, ids)
    active_ids = [bid for bid in ids if bid in plans]
    if not active_ids:
        return ()
    pairs = _probe_key_pairs(connection, active_ids)
    if not pairs:
        return ()
    executors = (
        {}
        if executor_instance is not None and generation is not None
        else _binding_executors(connection, active_ids)
    )
    jobs: list[ProbeJob] = []
    for row in _rows_for_pairs(connection, pairs):
        plan_id = plans.get(row.binding_id)
        exec_inst, gen = (
            (executor_instance, generation)
            if executor_instance is not None and generation is not None
            else executors.get(row.binding_id, (None, None))
        )
        job = _trial_job(row, plan_id, allowed_sources=INTERNAL_PROBE_SOURCES) or _policy_job(
            row,
            row.now,
            exec_inst,
            gen,
            plan_id,
            allowed_sources=INTERNAL_PROBE_SOURCES,
        )
        if job is not None:
            jobs.append(job)
    return tuple(jobs)


def internal_jobs(
    connection,
    bindings: tuple[EnvironmentBinding, ...],
    executor_instance: str,
    generation: int,
) -> tuple[ProbeJob, ...]:
    """兼容调用入口，返回当前批次全部机内探针作业。"""
    return next_remote_probes(connection, bindings, executor_instance=executor_instance, generation=generation)


def external_jobs(connection, binding_id: str, now: datetime) -> tuple[ProbeJob, ...]:
    """返回指定环境绑定下全部待试跑或到期的机外 HTTP/TCP 探针作业。"""
    pairs = _probe_key_pairs(connection, [binding_id])
    if not pairs:
        return ()
    jobs: list[ProbeJob] = []
    for row in _rows_for_pairs(connection, pairs):
        job = _trial_job(row, allowed_sources=EXTERNAL_PROBE_SOURCES) or _policy_job(
            row,
            now,
            allowed_sources=EXTERNAL_PROBE_SOURCES,
        )
        if job is not None:
            jobs.append(job)
    return tuple(jobs)


def external_job(connection, binding_id: str, now: datetime) -> ProbeJob | None:
    jobs = external_jobs(connection, binding_id, now)
    return jobs[0] if jobs else None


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
) -> bool:
    sample_time = row.now if executor_instance else report.observed_at
    expected = _policy_job(
        row,
        sample_time,
        executor_instance,
        generation,
        report.job.plan_id,
        allowed_sources=allowed_sources,
    )
    if report.job != expected:
        return False
    if not row.created_at <= report.observed_at <= row.now:
        return False
    if row.generation == generation and row.observed_at and report.observed_at <= row.observed_at:
        return False
    inserted = connection.scalar(
        insert(probe_samples)
        .values(
            policy_id=row.policy_id,
            sequence=report.job.sequence,
            executor_instance=executor_instance,
            generation=generation,
            observed_at=report.observed_at,
            received_at=row.now,
            passed=report.result.passed,
            result_json=report.result.model_dump(mode="json"),
        )
        .on_conflict_do_nothing()
        .returning(probe_samples.c.sequence)
    )
    if not inserted:
        return False
    record_probe(connection, row, report)
    if evaluate_after:
        from modules.operations.incidents import evaluate

        evaluate(connection, row.binding_id, client=client)
    return True


def record_remote_probes(
    connection,
    binding: EnvironmentBinding | str | None,
    observation: TargetObservation,
    reports: Sequence[ProbeReport],
    *,
    client=None,
) -> int:
    """批量保存机内探针上报结果（试跑或正式样本），聚合指标并统一驱动故障评估。"""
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
    plan_id = plans[binding_id]

    valid_reports: list[ProbeReport] = []
    for report in reports:
        job = report.job
        if job.binding_id != binding_id or job.settings.source not in INTERNAL_PROBE_SOURCES:
            continue
        if abs((observation.observed_at - report.observed_at).total_seconds()) > 60:
            continue
        if job.plan_id is not None and plan_id is not None and job.plan_id != plan_id:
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
        normalized = (
            report.model_copy(update={"observed_at": row.now})
            if report.observed_at > row.now
            else report
        )
        job = normalized.job
        if job.trial_id:
            if (
                job == _trial_job(row, plan_id, allowed_sources=INTERNAL_PROBE_SOURCES)
                and normalized.observed_at >= row.trial_at
            ):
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
            observation.executor_instance,
            observation.generation,
            allowed_sources=INTERNAL_PROBE_SOURCES,
            evaluate_after=False,
        ):
            recorded += 1
            samples_inserted += 1

    if samples_inserted > 0:
        from modules.operations.incidents import evaluate

        evaluate(connection, binding_id, client=client)
    return recorded


def record_internal(connection, observation: TargetObservation, report: ProbeReport, *, client=None) -> int:
    """兼容单条机内探针上报入口。"""
    return record_remote_probes(connection, observation.binding_id, observation, (report,), client=client)


def record_external(connection, report: ProbeReport, *, client=None) -> bool:
    """保存机外探针试跑结果或正式样本，聚合指标并驱动故障状态机。"""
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
    normalized = (
        report.model_copy(update={"observed_at": row.now})
        if report.observed_at > row.now
        else report
    )
    if job.trial_id:
        if (
            job == _trial_job(row, allowed_sources=EXTERNAL_PROBE_SOURCES)
            and normalized.observed_at >= row.trial_at
        ):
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
        evaluate_after=True,
        client=client,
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
    """通过写入一条 enabled=False 的新修订逻辑停用指定 probe_key 的探针策略。"""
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
    connection.execute(
        insert(probe_policies).values(
            policy_id=policy_id,
            binding_id=binding_id,
            probe_key=probe_key,
            source=disabled.source,
            revision=revision,
            settings_json=disabled.model_dump(mode="json"),
            created_at=now,
            command_id=command_id,
        )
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


def probe_entries(connection, binding: EnvironmentBinding, now: datetime) -> tuple[ProbeEntry, ...]:
    """返回指定环境当前全部有效命名探针（以及未删除探针的试跑与最近样本）。"""
    pairs = _probe_key_pairs(connection, [binding.binding_id])
    if not pairs:
        return ()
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
        coverage = "missing"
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
            )
            expires = row.observed_at + timedelta(seconds=2 * policy.settings.interval_seconds)
            coverage = "current" if available and row.observed_at <= now < expires else "stale"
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
            )
        )
    entries.sort(key=lambda item: (item.source, item.probe_key))
    return tuple(entries)
