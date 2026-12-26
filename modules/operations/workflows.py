"""Worker 每分钟巡检全部环境的外部探针、容器健康与故障恢复评估，并调度到期通知投递。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from dbos import DBOS, WorkflowSerializationFormat
from sqlalchemy import or_, select
from sqlalchemy.engine import Engine

from database.tables import runtime_baseline
from database.uow import UnitOfWork
from modules.delivery.deployment_tables import environment_bindings
from modules.operations.tables import incidents
from modules.workflow.preflight import EXTERNAL_PROBE_WORKFLOW, NOTIFICATIONS_WORKFLOW
from packages.contracts.operations.probes import ProbeJob, ProbeReport

from .evidence_store import expire_evidence
from .http_probe import run_probe
from .incidents import evaluate
from .notifications import dispatch_due
from .sampling import external_jobs, record_external
from .targets import external_probe_binding_ids

_engine: Engine
_client = None


def _current_schedule(scheduled_at: datetime) -> bool:
    return scheduled_at <= datetime.now(UTC) < scheduled_at + timedelta(minutes=1)


def _evaluation_binding_ids(connection) -> tuple[str, ...]:
    b = environment_bindings.c
    deployed = connection.scalars(
        select(b.binding_id).where(
            or_(b.release_id.is_not(None), b.config_revision_id.is_not(None))
        )
    ).all()
    active_incident_bindings = connection.scalars(
        select(incidents.c.binding_id)
        .where(incidents.c.status.in_(("investigating", "observing")))
        .distinct()
    ).all()
    return tuple(sorted(set(deployed) | set(active_incident_bindings)))


def run_external_probe(engine: Engine, *, scheduled_at: datetime | None = None, client=None) -> None:
    if scheduled_at is not None and not _current_schedule(scheduled_at):
        return

    jobs: list[ProbeJob] = []
    eval_bindings: tuple[str, ...] = ()
    with UnitOfWork(engine) as uow:
        if uow.connection.scalar(select(runtime_baseline.c.mode)) != "ready":
            return
        now = datetime.now(UTC)
        expire_evidence(uow.connection, now)
        for binding_id in external_probe_binding_ids(uow.connection, now=now):
            jobs.extend(external_jobs(uow.connection, binding_id, now))
        eval_bindings = _evaluation_binding_ids(uow.connection)

    evaluated_bindings: set[str] = set()
    for job in jobs:
        result = run_probe(job.settings)
        report = ProbeReport(job=job, observed_at=datetime.now(UTC), result=result)
        with UnitOfWork(engine) as uow:
            if record_external(uow.connection, report, client=client) and job.policy_id is not None:
                evaluated_bindings.add(job.binding_id)

    # 对本轮未通过外部探针样本触发过评估的已部署环境或活跃故障环境执行容器异常与恢复评估。
    for binding_id in eval_bindings:
        if binding_id in evaluated_bindings:
            continue
        with UnitOfWork(engine) as uow:
            evaluate(uow.connection, binding_id, client=client)


@DBOS.step(name="operations.external_probe.apply.v1", retries_allowed=False)
def _probe(scheduled_at: datetime) -> None:
    run_external_probe(_engine, scheduled_at=scheduled_at, client=_client)


@DBOS.workflow(
    name=EXTERNAL_PROBE_WORKFLOW,
    serialization_type=WorkflowSerializationFormat.PORTABLE,
    max_recovery_attempts=3,
)
def external_probe(scheduled_at: datetime, context) -> None:
    _probe(scheduled_at)


@DBOS.step(name="operations.notifications.apply.v1", retries_allowed=False)
def _dispatch(scheduled_at: datetime) -> None:
    if _current_schedule(scheduled_at):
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
