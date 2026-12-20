"""维护报告、待交还决定和解锁记录各写一次，按原维护编号查询。"""

from sqlalchemy import select

from database.uow import UnitOfWork
from modules.collaboration.errors import TaskBoundaryError
from modules.delivery.release_recipe import delivery_digest
from modules.sync.tables import event_log
from packages.contracts.p0.decision_common import Contract, Identifier
from packages.contracts.p1.emergency_contracts import EmergencyReport
from packages.contracts.p1.emergency_management import EmergencyMaintenanceList, EmergencyMaintenanceView


class RecordedMaintenance(Contract):
    report: EmergencyReport
    hub_incarnation: Identifier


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
    decision, receipt = event_log.alias("decision"), event_log.alias("receipt")
    return (select(event_log.c.payload, decision.c.payload.label("decision"), receipt.c.payload.label("receipt"))
        .select_from(event_log)
        .outerjoin(decision, decision.c.event_id == event_log.c.event_id + "-decision")
        .outerjoin(receipt, receipt.c.event_id == event_log.c.event_id + "-unlocked")
        .where(event_log.c.project_id == project_id, event_log.c.event_type == "maintenance.reported"))


def _view(row):
    recorded = RecordedMaintenance.model_validate(row.payload)
    report = recorded.report
    if row.receipt:
        status = "handed_back"
    elif row.decision:
        status = "awaiting_local"
    elif report.outcome != "succeeded" or report.state.unregistered_resources:
        status = "needs_reconciliation"
    else:
        status = "awaiting_hub"
    return recorded.hub_incarnation, EmergencyMaintenanceView(maintenance_id=report.gate.maintenance_id,
        status=status, recovery_result_digest=delivery_digest(report), report=report,
        decision=row.decision, receipt=row.receipt)


def maintenance_record(connection, project_id, maintenance_id):
    key = report_key(project_id, maintenance_id)
    row = connection.execute(_records(project_id).where(event_log.c.event_id == key)).one_or_none()
    if row is None:
        raise TaskBoundaryError("emergency_maintenance_not_found", status_code=404)
    return _view(row)


def query_maintenance(engine, actor, project_id, maintenance_id=None):
    from modules.delivery.deployment_application import delivery_context

    with UnitOfWork(engine) as uow:
        delivery_context(uow, actor, project_id, "resource.read")
        if maintenance_id is not None:
            return maintenance_record(uow.connection, project_id, maintenance_id)[1]
        rows = uow.connection.execute(_records(project_id)
            .order_by(event_log.c.created_at.desc(), event_log.c.event_id.desc()).limit(128))
        return EmergencyMaintenanceList(items=tuple(_view(row)[1] for row in rows))
