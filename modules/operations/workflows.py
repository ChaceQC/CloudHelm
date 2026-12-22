"""Worker 每分钟检查一次机外探测和到期通知，过期的调度直接跳过。"""

from datetime import UTC, datetime, timedelta

from dbos import DBOS, WorkflowSerializationFormat
from sqlalchemy import select
from sqlalchemy.engine import Engine

from database.tables import runtime_baseline
from database.uow import UnitOfWork
from modules.workflow.preflight import EXTERNAL_PROBE_WORKFLOW, NOTIFICATIONS_WORKFLOW
from packages.contracts.p1.probe_records import ProbeReport

from .evidence_store import expire_evidence
from .http_probe import run_probe
from .notifications import dispatch_due
from .sampling import external_job, record_external
from .targets import external_binding_id

_engine: Engine
_client = None


def _current_schedule(scheduled_at: datetime) -> bool:
    return scheduled_at <= datetime.now(UTC) < scheduled_at + timedelta(minutes=1)


def run_external_probe(engine: Engine, *, scheduled_at: datetime | None = None, client=None) -> None:
    binding_id = external_binding_id()
    if scheduled_at is not None and not _current_schedule(scheduled_at):
        return
    with UnitOfWork(engine) as uow:
        if uow.connection.scalar(select(runtime_baseline.c.mode)) != "ready":
            return
        now = datetime.now(UTC)
        expire_evidence(uow.connection, now)
        if binding_id is None:
            return
        job = external_job(uow.connection, binding_id, now)
    if job is None:
        return

    result = run_probe(job.settings)
    report = ProbeReport(job=job, observed_at=datetime.now(UTC), result=result)
    with UnitOfWork(engine) as uow:
        record_external(uow.connection, report, client=client)


@DBOS.step(name="operations.external_probe.apply.v1", retries_allowed=False)
def _probe(scheduled_at: datetime) -> None:
    run_external_probe(_engine, scheduled_at=scheduled_at, client=_client)


@DBOS.workflow(name=EXTERNAL_PROBE_WORKFLOW, serialization_type=WorkflowSerializationFormat.PORTABLE,
               max_recovery_attempts=3)
def external_probe(scheduled_at: datetime, context) -> None:
    _probe(scheduled_at)


@DBOS.step(name="operations.notifications.apply.v1", retries_allowed=False)
def _dispatch(scheduled_at: datetime) -> None:
    if _current_schedule(scheduled_at):
        dispatch_due(_engine)


@DBOS.workflow(name=NOTIFICATIONS_WORKFLOW, serialization_type=WorkflowSerializationFormat.PORTABLE,
               max_recovery_attempts=3)
def notifications(scheduled_at: datetime, context) -> None:
    _dispatch(scheduled_at)


def register_operations_workflows(engine: Engine, *, client=None) -> None:
    global _engine, _client
    _engine = engine
    _client = client
