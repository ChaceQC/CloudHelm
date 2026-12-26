"""机外探针独立队列调度、按环境并发隔离批次执行、无探针环境巡检与通知派发工作流。"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import UTC, datetime, timedelta
import inspect
from threading import Lock
from uuid import uuid4

from dbos import DBOS, WorkflowSerializationFormat
from sqlalchemy import select
from sqlalchemy.engine import Engine

from database.tables import runtime_baseline
from database.uow import UnitOfWork
from modules.delivery.deployment_tables import environment_bindings
from modules.operations.tables import incidents
from modules.workflow.preflight import (
    EXTERNAL_PROBE_BATCH_WORKFLOW,
    EXTERNAL_PROBE_QUEUE,
    EXTERNAL_PROBE_WORKFLOW,
    NOTIFICATIONS_WORKFLOW,
)
from modules.workflow.version import APPLICATION_NAME, APPLICATION_VERSION
from packages.contracts.operations.probes import ProbeJob, ProbeReport, ProbeResult, ProbeSettings

from .evidence_store import expire_evidence
from .http_probe import ProbeSamplerError, run_probe
from .incidents import evaluate
from .notifications import dispatch_due
from .sampling import (
    claim_due_external_probe_batches,
    record_external,
    record_external_sampler_error,
    release_external_inflight,
)

_engine: Engine
_client = None

_SCHEDULE_FRESH_WINDOW_SECONDS = 30
_IDLE_EVAL_INTERVAL_SECONDS = 15
_MAX_BINDING_CONCURRENCY = 4
_MAX_PER_BINDING_CONCURRENCY = 4
_last_idle_eval_lock = Lock()
_last_idle_eval: dict[str, datetime] = {}


def _schedule_fresh(
    scheduled_at: datetime,
    *,
    now: datetime | None = None,
    window_seconds: int = _SCHEDULE_FRESH_WINDOW_SECONDS,
) -> bool:
    current = now if now is not None else datetime.now(UTC)
    return scheduled_at - timedelta(seconds=5) <= current < scheduled_at + timedelta(seconds=window_seconds)


def _evaluate_binding(connection, binding_id: str, *, client=None, now: datetime | None = None) -> None:
    params = inspect.signature(evaluate).parameters
    if "now" in params:
        evaluate(connection, binding_id, client=client, now=now)
    else:
        evaluate(connection, binding_id, client=client)


def _evaluation_binding_ids(connection) -> tuple[str, ...]:
    b = environment_bindings.c
    deployed = connection.scalars(
        select(b.binding_id).where(b.confirmed_plan_id.is_not(None))
    ).all()
    active_incident_bindings = connection.scalars(
        select(incidents.c.binding_id)
        .where(incidents.c.status.in_(("investigating", "observing")))
        .distinct()
    ).all()
    return tuple(sorted(set(deployed) | set(active_incident_bindings)))


def _should_run_idle_evaluation(binding_id: str, current_time: datetime) -> bool:
    with _last_idle_eval_lock:
        previous = _last_idle_eval.get(binding_id)
        if previous is not None and timedelta(0) <= (current_time - previous) < timedelta(seconds=_IDLE_EVAL_INTERVAL_SECONDS):
            return False
        _last_idle_eval[binding_id] = current_time
        return True


def _normalize_jobs(binding_id: str, jobs_payload: Sequence[ProbeJob | dict]) -> tuple[ProbeJob, ...]:
    parsed: list[ProbeJob] = []
    for item in jobs_payload:
        job = item if isinstance(item, ProbeJob) else ProbeJob.model_validate(item)
        if job.binding_id == binding_id:
            parsed.append(job)
    return tuple(parsed)


def _execute_single_probe(
    job: ProbeJob,
    runner: Callable[[ProbeSettings], ProbeResult],
    *,
    now: datetime | None,
) -> tuple[str, ProbeJob, ProbeResult | str | None, datetime]:
    check_time = now if now is not None else datetime.now(UTC)
    if job.expires_at is not None and check_time >= job.expires_at:
        return "expired", job, None, check_time
    try:
        result = runner(job.settings)
        observed_at = now if now is not None else datetime.now(UTC)
        return "sample", job, result, observed_at
    except ProbeSamplerError as error:
        err_at = now if now is not None else datetime.now(UTC)
        return "sampler_error", job, f"{error.code}: {error.message}", err_at
    except Exception as error:
        err_at = now if now is not None else datetime.now(UTC)
        return "sampler_error", job, f"{type(error).__name__}: {error}", err_at


def _persist_probe_outcome(
    engine: Engine,
    kind: str,
    job: ProbeJob,
    payload: ProbeResult | str | None,
    observed_at: datetime,
    *,
    client=None,
    now: datetime | None = None,
) -> bool:
    if kind == "expired":
        return False
    if kind == "sample" and isinstance(payload, ProbeResult):
        report = ProbeReport(job=job, observed_at=observed_at, result=payload)
        with UnitOfWork(engine) as uow:
            return record_external(
                uow.connection,
                report,
                client=client,
                now=now,
                evaluate_after=False,
            )
    if kind == "sampler_error":
        detail = str(payload or "sampler_error")
        with UnitOfWork(engine) as uow:
            record_external_sampler_error(uow.connection, job, detail, observed_at)
        return False
    return False


def run_external_probe_batch(
    engine: Engine,
    binding_id: str,
    jobs_payload: Sequence[ProbeJob | dict],
    *,
    client=None,
    now: datetime | None = None,
    probe_runner: Callable[[ProbeSettings], ProbeResult] | None = None,
) -> int:
    """在事务外执行单个环境的机外探针批次，逐条在独立短事务落盘，完成后统一评估该环境故障。"""
    jobs = _normalize_jobs(binding_id, jobs_payload)
    if not jobs:
        return 0
    runner = probe_runner if probe_runner is not None else run_probe
    recorded = 0
    has_policy_job = any(job.policy_id is not None for job in jobs)

    if len(jobs) == 1:
        kind, job, payload, observed_at = _execute_single_probe(jobs[0], runner, now=now)
        if _persist_probe_outcome(engine, kind, job, payload, observed_at, client=client, now=now):
            recorded += 1
    else:
        workers = min(_MAX_PER_BINDING_CONCURRENCY, len(jobs))
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="cloudhelm-ext-probe") as pool:
            futures = [pool.submit(_execute_single_probe, job, runner, now=now) for job in jobs]
            for future in as_completed(futures):
                kind, job, payload, observed_at = future.result()
                if _persist_probe_outcome(engine, kind, job, payload, observed_at, client=client, now=now):
                    recorded += 1

    if has_policy_job:
        with UnitOfWork(engine) as uow:
            _evaluate_binding(uow.connection, binding_id, client=client, now=now)
    return recorded


def _enqueue_external_probe_batch(client, binding_id: str, jobs: Sequence[ProbeJob]) -> None:
    jobs_payload = [job.model_dump(mode="json") for job in jobs]
    timeout_budget = min(
        300.0,
        float(max(30, sum(int(job.settings.timeout_seconds) for job in jobs) + 30)),
    )
    workflow_id = f"ext-probe-batch-{binding_id[:48]}-{uuid4().hex[:16]}"
    client.enqueue(
        {
            "workflow_name": EXTERNAL_PROBE_BATCH_WORKFLOW,
            "queue_name": EXTERNAL_PROBE_QUEUE,
            "workflow_id": workflow_id,
            "workflow_id_reuse_policy": "reject",
            "app_version": APPLICATION_VERSION,
            "application_name": APPLICATION_NAME,
            "serialization_type": WorkflowSerializationFormat.PORTABLE,
            "workflow_timeout": timeout_budget,
        },
        binding_id,
        jobs_payload,
    )


def run_external_probe(
    engine: Engine,
    *,
    scheduled_at: datetime | None = None,
    client=None,
    now: datetime | None = None,
    probe_runner: Callable[[ProbeSettings], ProbeResult] | None = None,
    inline: bool | None = None,
) -> int:
    """机外探针调度主入口：短事务领取到期批次，按环境异步入队或有限并发隔离执行。"""
    current_time = now if now is not None else datetime.now(UTC)
    if scheduled_at is not None and not _schedule_fresh(scheduled_at, now=current_time):
        return 0

    batches: tuple[tuple[str, tuple[ProbeJob, ...]], ...] = ()
    eval_bindings: tuple[str, ...] = ()
    with UnitOfWork(engine) as uow:
        if uow.connection.scalar(select(runtime_baseline.c.mode)) != "ready":
            return 0
        expire_evidence(uow.connection, current_time)
        batches = claim_due_external_probe_batches(uow.connection, current_time)
        eval_bindings = _evaluation_binding_ids(uow.connection)

    dispatched_bindings = {binding_id for binding_id, _ in batches}
    use_dbos_queue = (
        client is not None
        and inline is not True
        and probe_runner is None
        and hasattr(client, "enqueue")
    )
    dispatched_count = 0

    if use_dbos_queue:
        for binding_id, jobs in batches:
            try:
                _enqueue_external_probe_batch(client, binding_id, jobs)
                dispatched_count += len(jobs)
            except Exception:
                with UnitOfWork(engine) as uow:
                    release_external_inflight(uow.connection, jobs, current_time)
    elif len(batches) == 1:
        binding_id, jobs = batches[0]
        dispatched_count += run_external_probe_batch(
            engine,
            binding_id,
            jobs,
            client=client,
            now=now,
            probe_runner=probe_runner,
        )
    elif len(batches) > 1:
        workers = min(_MAX_BINDING_CONCURRENCY, len(batches))
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="cloudhelm-ext-env") as pool:
            futures = [
                pool.submit(
                    run_external_probe_batch,
                    engine,
                    binding_id,
                    jobs,
                    client=client,
                    now=now,
                    probe_runner=probe_runner,
                )
                for binding_id, jobs in batches
            ]
            for future in as_completed(futures):
                try:
                    dispatched_count += future.result()
                except Exception:
                    pass

    # 对本轮没有机外探针批次的已部署环境或活跃故障环境，按节流周期执行容器异常与恢复评估。
    for binding_id in eval_bindings:
        if binding_id in dispatched_bindings:
            continue
        if not _should_run_idle_evaluation(binding_id, current_time):
            continue
        with UnitOfWork(engine) as uow:
            _evaluate_binding(uow.connection, binding_id, client=client, now=now)

    return dispatched_count


@DBOS.step(name="operations.external_probe.apply.v1", retries_allowed=False)
def _probe(scheduled_at: datetime) -> int:
    return run_external_probe(_engine, scheduled_at=scheduled_at, client=_client)


@DBOS.workflow(
    name=EXTERNAL_PROBE_WORKFLOW,
    serialization_type=WorkflowSerializationFormat.PORTABLE,
    max_recovery_attempts=3,
)
def external_probe(scheduled_at: datetime, context) -> int:
    return _probe(scheduled_at)


@DBOS.step(name="operations.external_probe_batch.apply.v1", retries_allowed=False)
def _probe_batch(binding_id: str, jobs_payload: list[dict]) -> int:
    return run_external_probe_batch(_engine, binding_id, jobs_payload, client=_client)


@DBOS.workflow(
    name=EXTERNAL_PROBE_BATCH_WORKFLOW,
    serialization_type=WorkflowSerializationFormat.PORTABLE,
    max_recovery_attempts=1,
)
def external_probe_batch(binding_id: str, jobs_payload: list[dict]) -> int:
    return _probe_batch(binding_id, jobs_payload)


@DBOS.step(name="operations.notifications.apply.v1", retries_allowed=False)
def _dispatch(scheduled_at: datetime) -> None:
    if _schedule_fresh(scheduled_at):
        dispatch_due(_engine)


@DBOS.workflow(
    name=NOTIFICATIONS_WORKFLOW,
    serialization_type=WorkflowSerializationFormat.PORTABLE,
    max_recovery_attempts=3,
)
def notifications(scheduled_at: datetime, context) -> None:
    _dispatch(scheduled_at)


def register_operations_workflows(engine: Engine, *, client=None) -> None:
    global _engine, _client
    _engine = engine
    _client = client
    _ = (external_probe, external_probe_batch, notifications)
