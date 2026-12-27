"""探针结果入库、漏采缺口判定、调度账本推进及故障状态联动触发。"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timedelta
from types import SimpleNamespace

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from modules.common.errors import TaskBoundaryError
from modules.delivery.deployment_store import lock_binding, read_object
from modules.delivery.deployment_tables import environment_bindings
from modules.delivery.target_facts import latest_observation, read_target
from modules.operations.evidence_store import record_probe, record_services
from modules.operations.monitoring_activation import evaluate_monitoring_observation_on_sample
from modules.operations.sampling_queries import (
    EXTERNAL_PROBE_SOURCES,
    INTERNAL_PROBE_SOURCES,
    binding_plans,
    build_trial_job,
    job_expires_at,
    rows_for_pairs,
    trial_job_matches,
)
from modules.operations.tables import probe_samples, probe_schedules, probe_trials
from packages.contracts.deployments.records import EnvironmentBinding, TargetObservation
from packages.contracts.nodes.remote_channel import (
    RemoteEvidenceReportAck,
    RemoteEvidenceReportRequest,
    RemoteProbeReportAck,
    RemoteProbeReportRequest,
)
from packages.contracts.operations.probes import ProbeJob, ProbeReport, ProbeSettings


def _call_evaluate(connection, binding_id: str, *, client=None, now: datetime | None = None) -> None:
    from modules.operations.incidents import evaluate

    evaluate(connection, binding_id, client=client, now=now)


def _validate_sample_context(
    row,
    report: ProbeReport,
    *,
    allowed_sources: tuple[str, ...],
    now: datetime | None,
) -> tuple[ProbeSettings, datetime, datetime] | None:
    job = report.job
    if not row.policy_id or job.policy_id != row.policy_id or job.trial_id is not None:
        return None
    if row.policy_source not in allowed_sources or job.settings.source not in allowed_sources:
        return None
    if job.binding_id != row.binding_id or job.probe_key != row.probe_key:
        return None
    expected_settings = ProbeSettings.model_validate(row.settings_json)
    if not expected_settings.enabled or job.settings != expected_settings:
        return None
    effective_now = now if now is not None else row.now
    observed_at = effective_now if report.observed_at > effective_now else report.observed_at
    if observed_at < row.created_at:
        return None
    return expected_settings, effective_now, observed_at


def _detect_executor_change(
    row,
    sched_row,
    *,
    is_internal: bool,
    last_sequence: int,
    executor_instance: str | None,
    generation: int | None,
) -> tuple[bool, bool]:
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
    return executor_changed, schedule_executor_changed


def _verify_sequence_and_window(
    job: ProbeJob,
    sched_row,
    *,
    last_sequence: int,
    last_observed_at: datetime | None,
    observed_at: datetime,
    effective_now: datetime,
    executor_changed: bool,
    schedule_executor_changed: bool,
) -> bool:
    if job.sequence <= last_sequence:
        return False

    inflight_seq = sched_row["inflight_sequence"]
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

    if not executor_changed and last_observed_at is not None and observed_at <= last_observed_at:
        return False
    return True


def _determine_sample_gap(
    job: ProbeJob,
    sched_row,
    *,
    interval: int,
    last_sequence: int,
    last_observed_at: datetime | None,
    observed_at: datetime,
    sample_scheduled_at: datetime,
    executor_changed: bool,
) -> tuple[bool, str | None, str | None]:
    if executor_changed:
        return True, "executor_changed", None
    if int(sched_row["consecutive_gaps"] or 0) > 0 and sched_row["last_gap_reason"]:
        gap_reason = str(sched_row["last_gap_reason"])
        sampler_error = (
            str(sched_row["last_sampler_error"])[:256]
            if gap_reason == "sampler_error" and sched_row["last_sampler_error"]
            else None
        )
        return True, gap_reason, sampler_error
    if last_sequence > 0:
        prev_anchor = sched_row["last_scheduled_at"] or last_observed_at
        if prev_anchor is not None:
            expected_due = prev_anchor + timedelta(seconds=interval)
            if sample_scheduled_at >= expected_due + timedelta(seconds=interval):
                return True, "missed_window", None
            if job.scheduled_at is None and observed_at >= prev_anchor + timedelta(seconds=2 * interval):
                return True, "missed_window", None
    return False, None, None


def _advance_schedule_after_sample(
    connection,
    *,
    policy_id: str,
    sched_row,
    is_internal: bool,
    executor_instance: str | None,
    generation: int | None,
    sequence: int,
    interval: int,
    observed_at: datetime,
    sample_scheduled_at: datetime,
    effective_now: datetime,
    gap_before: bool,
    gap_reason: str | None,
) -> None:
    """仅在样本实际落盘后推进调度账本；落后下一窗口一个周期以上时记录缺口并重锚，不补造样本。"""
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
        next_last_gap_at = effective_now if (gap_before and not prior_gap_recorded) else sched_row["last_gap_at"]
        next_last_gap_reason = gap_reason if gap_before else sched_row["last_gap_reason"]

    connection.execute(
        update(probe_schedules)
        .where(probe_schedules.c.policy_id == policy_id)
        .values(
            executor_instance=executor_instance if is_internal else sched_row["executor_instance"],
            generation=generation if is_internal else sched_row["generation"],
            last_sequence=sequence,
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


def _persist_sample_and_notify(
    connection,
    row,
    report: ProbeReport,
    sched_row,
    *,
    is_internal: bool,
    executor_instance: str | None,
    generation: int | None,
    interval: int,
    observed_at: datetime,
    effective_now: datetime,
    sample_scheduled_at: datetime,
    sample_expires_at: datetime,
    gap_before: bool,
    gap_reason: str | None,
    sample_sampler_error: str | None,
    evaluate_after: bool,
    client,
    now: datetime | None,
) -> bool:
    inserted = connection.scalar(
        pg_insert(probe_samples)
        .values(
            policy_id=row.policy_id,
            sequence=report.job.sequence,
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

    _advance_schedule_after_sample(
        connection,
        policy_id=row.policy_id,
        sched_row=sched_row,
        is_internal=is_internal,
        executor_instance=executor_instance,
        generation=generation,
        sequence=report.job.sequence,
        interval=interval,
        observed_at=observed_at,
        sample_scheduled_at=sample_scheduled_at,
        effective_now=effective_now,
        gap_before=gap_before,
        gap_reason=gap_reason,
    )
    normalized_report = (
        report if observed_at == report.observed_at else report.model_copy(update={"observed_at": observed_at})
    )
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
    validated = _validate_sample_context(row, report, allowed_sources=allowed_sources, now=now)
    if validated is None:
        return False
    expected_settings, effective_now, observed_at = validated

    sched_row = connection.execute(
        select(probe_schedules)
        .where(probe_schedules.c.policy_id == row.policy_id)
        .with_for_update()
    ).mappings().one_or_none()
    if sched_row is None or not sched_row["enabled"]:
        return False

    job = report.job
    is_internal = job.settings.source in INTERNAL_PROBE_SOURCES
    last_sequence = int(sched_row["last_sequence"] or 0)
    last_observed_at = sched_row["last_observed_at"] or row.observed_at
    interval = int(expected_settings.interval_seconds)

    executor_changed, schedule_executor_changed = _detect_executor_change(
        row,
        sched_row,
        is_internal=is_internal,
        last_sequence=last_sequence,
        executor_instance=executor_instance,
        generation=generation,
    )
    if not _verify_sequence_and_window(
        job,
        sched_row,
        last_sequence=last_sequence,
        last_observed_at=last_observed_at,
        observed_at=observed_at,
        effective_now=effective_now,
        executor_changed=executor_changed,
        schedule_executor_changed=schedule_executor_changed,
    ):
        return False

    sample_scheduled_at = (
        job.scheduled_at or sched_row["inflight_scheduled_at"] or sched_row["next_scheduled_at"] or observed_at
    )
    sample_expires_at = job.expires_at or sched_row["inflight_expires_at"] or job_expires_at(
        sample_scheduled_at, interval, expected_settings.timeout_seconds
    )
    gap_before, gap_reason, sample_sampler_error = _determine_sample_gap(
        job,
        sched_row,
        interval=interval,
        last_sequence=last_sequence,
        last_observed_at=last_observed_at,
        observed_at=observed_at,
        sample_scheduled_at=sample_scheduled_at,
        executor_changed=executor_changed,
    )
    return _persist_sample_and_notify(
        connection,
        row,
        report,
        sched_row,
        is_internal=is_internal,
        executor_instance=executor_instance,
        generation=generation,
        interval=interval,
        observed_at=observed_at,
        effective_now=effective_now,
        sample_scheduled_at=sample_scheduled_at,
        sample_expires_at=sample_expires_at,
        gap_before=gap_before,
        gap_reason=gap_reason,
        sample_sampler_error=sample_sampler_error,
        evaluate_after=evaluate_after,
        client=client,
        now=now,
    )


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
    rows_by_key = {row.probe_key: row for row in rows_for_pairs(connection, pairs)}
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
            expected_trial = build_trial_job(row, plan_id, now=effective_now, allowed_sources=INTERNAL_PROBE_SOURCES)
            if trial_job_matches(job, expected_trial) and normalized.observed_at >= row.trial_at:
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


def _lock_and_verify_remote_binding(connection, credential, request):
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
    return project_id, row, binding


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
    plans = binding_plans(connection, [binding_id])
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
    _, row, binding = _lock_and_verify_remote_binding(connection, credential, request)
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
    project_id, row, binding = _lock_and_verify_remote_binding(connection, credential, request)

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

    synthetic_observation = SimpleNamespace(
        binding_id=binding.binding_id,
        observed_at=min(request.observed_at, now),
        state=SimpleNamespace(
            services={role: SimpleNamespace(state=state) for role, state in known_services.items()}
        ),
    )
    record_services(connection, synthetic_observation, valid_samples, now)
    return RemoteEvidenceReportAck(binding_id=binding.binding_id, accepted=len(valid_samples))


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
    rows = rows_for_pairs(connection, [(binding_id, job.probe_key)])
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
        expected_trial = build_trial_job(row, now=effective_now, allowed_sources=EXTERNAL_PROBE_SOURCES)
        if trial_job_matches(job, expected_trial) and normalized.observed_at >= row.trial_at:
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
