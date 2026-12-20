"""保留原维护报告和历次审批，查询时只展示最近一次核对对应的决定。"""

from dataclasses import dataclass

from sqlalchemy import func, select, true

from database.uow import UnitOfWork
from modules.collaboration.errors import TaskBoundaryError
from modules.delivery.release_recipe import delivery_digest
from modules.sync.tables import event_log
from packages.contracts.p0.decision_common import Contract, Digest, Identifier, Revision
from packages.contracts.p1.emergency_contracts import EmergencyReport
from packages.contracts.p1.emergency_management import EmergencyMaintenanceList, EmergencyMaintenanceView


class RecordedMaintenance(Contract):
    report: EmergencyReport
    hub_incarnation: Identifier


class RecordedRecheck(Contract):
    hub_incarnation: Identifier
    recovery_result_digest: Digest
    generation: Revision


@dataclass(frozen=True)
class MaintenanceState:
    hub_incarnation: str
    generation: int
    version: int


def report_key(project_id, maintenance_id):
    return "maintenance-" + delivery_digest([project_id, maintenance_id])[7:]


def maintenance_pending(installation_id):
    unlocked = event_log.alias("unlocked")
    return select(event_log.c.event_id).where(
        event_log.c.event_type == "maintenance.reported",
        event_log.c.payload["report"]["gate"]["installation_id"].astext == installation_id,
        ~select(unlocked.c.event_id).where(unlocked.c.event_id == event_log.c.event_id + "-unlocked").exists(),
    ).exists()


def _records(project_id):
    checks = event_log.alias("checks").c
    latest = (select(checks.event_id, checks.payload, checks.aggregate_version)
        .where(checks.project_id == event_log.c.project_id, checks.aggregate_id == event_log.c.aggregate_id,
            checks.event_type == "maintenance.rechecked")
        .order_by(checks.aggregate_version.desc()).limit(1).lateral("latest"))
    decision, receipt = event_log.alias("decision"), event_log.alias("receipt")
    evidence = func.coalesce(latest.c.event_id, event_log.c.event_id)
    version = func.coalesce(receipt.c.aggregate_version, decision.c.aggregate_version,
        latest.c.aggregate_version, event_log.c.aggregate_version)
    return (select(event_log.c.payload, latest.c.event_id.label("recheck_id"), latest.c.payload.label("recheck"),
            decision.c.payload.label("decision"), receipt.c.payload.label("receipt"), version.label("version"))
        .select_from(event_log)
        .outerjoin(latest, true())
        .outerjoin(decision, decision.c.event_id == evidence + "-decision")
        .outerjoin(receipt, receipt.c.event_id == event_log.c.event_id + "-unlocked")
        .where(event_log.c.project_id == project_id, event_log.c.event_type == "maintenance.reported"))


def _view(row):
    recorded = RecordedMaintenance.model_validate(row.payload)
    report = recorded.report
    recheck = RecordedRecheck.model_validate(row.recheck) if row.recheck else None
    if row.receipt:
        status = "handed_back"
    elif row.decision:
        status = "awaiting_local"
    elif report.outcome != "succeeded" or report.state.unregistered_resources:
        status = "needs_reconciliation"
    else:
        status = "awaiting_hub"
    view = EmergencyMaintenanceView(maintenance_id=report.gate.maintenance_id, recheck_id=row.recheck_id,
        status=status, recovery_result_digest=delivery_digest(report), report=report, decision=row.decision,
        receipt=row.receipt)
    generation = recheck.generation if recheck else report.generation
    state = MaintenanceState(hub_incarnation=recheck.hub_incarnation if recheck else recorded.hub_incarnation,
        generation=view.decision.expected_generation if view.decision else generation, version=row.version)
    return state, view


def find_maintenance(connection, project_id, key):
    row = connection.execute(_records(project_id).where(event_log.c.event_id == key)).one_or_none()
    return _view(row) if row else None


def maintenance_record(connection, project_id, maintenance_id):
    record = find_maintenance(connection, project_id, report_key(project_id, maintenance_id))
    if record is None:
        raise TaskBoundaryError("emergency_maintenance_not_found", status_code=404)
    return record


def query_maintenance(engine, actor, project_id, maintenance_id=None):
    from modules.delivery.deployment_application import delivery_context

    with UnitOfWork(engine) as uow:
        delivery_context(uow, actor, project_id, "resource.read")
        if maintenance_id is not None:
            return maintenance_record(uow.connection, project_id, maintenance_id)[1]
        rows = uow.connection.execute(_records(project_id)
            .order_by(event_log.c.created_at.desc(), event_log.c.event_id.desc()).limit(128))
        return EmergencyMaintenanceList(items=tuple(_view(row)[1] for row in rows))
