"""人工和自动调查都按故障登记授权，共用首次调查确定的预算。"""

from decimal import Decimal
from uuid import uuid4

from sqlalchemy import select, update

from database.commands import lock_and_get, save_result
from database.readiness import assert_runtime_ready
from database.uow import UnitOfWork
from modules.agent_runtime.tables import agent_runs, agent_sessions
from modules.agent_runtime.task_run_detail import query_agent_run_in_uow
from modules.collaboration.errors import TaskBoundaryError
from modules.delivery.deployment_store import read_object
from modules.delivery.deployment_tables import environment_bindings
from modules.identity.actors import AuthoritativeResource
from modules.identity.authorization import authorize_current
from modules.identity.errors import IdentityError
from modules.operations.investigation_tables import incident_investigations
from modules.operations.tables import incidents
from modules.sync.events import append_event
from packages.contracts.p0.identity_contracts import CommandEnvelope, CommandIntent, request_digest
from packages.contracts.p1.delivery_requests import DeliveryCommandBody
from packages.contracts.p1.investigation import InvestigationStarted
from packages.contracts.p1.task_requests import TaskBudget
from packages.contracts.p2.investigation import InvestigationView


def _investigation(db, project_id, incident_id, *, lock):
    link, item, env = incident_investigations.c, incidents.c, environment_bindings.c
    query = select(
        incident_investigations, item.status, item.value_json.label("incident_json"),
        env.value_json.label("binding_json"), env.release_id.label("current_release_id"),
    ).select_from(incident_investigations.join(incidents).join(environment_bindings)).where(
        link.incident_id == incident_id, link.project_id == project_id,
        item.project_id == project_id, env.project_id == project_id,
    )
    row = db.execute(query.with_for_update() if lock else query).mappings().one_or_none()
    if row is None:
        raise TaskBoundaryError("incident_not_found", status_code=404)
    return row


def authorize_investigation(uow, actor, incident_id):
    """入队和运行前按调查命令检查操作者、故障状态和当前线上版本。"""
    db, project_id = uow.connection, actor.source_scope.project_id
    resource = AuthoritativeResource(project_id, "project", project_id)
    decision = authorize_current(uow, actor, resource, "incident.respond")
    authorize_current(uow, actor, resource, "resource.read")
    row = _investigation(db, project_id, incident_id, lock=True)
    if row["status"] not in {"investigating", "observing"}:
        raise TaskBoundaryError("incident_not_active")
    release_id = row["report_json"]["release_id"]
    if not release_id:
        raise TaskBoundaryError("investigation_release_missing")
    if row["current_release_id"] != release_id:
        raise TaskBoundaryError("investigation_release_changed")
    if row["command_id"] != actor.command_id or row["release_id"] != release_id:
        raise TaskBoundaryError("agent_input_not_current")
    release = read_object(db, project_id, "release", release_id).value
    return {**row, "release": release}, decision


def investigation_view(engine, actor, project_id, incident_id):
    with UnitOfWork(engine) as uow:
        db = uow.connection
        resource = AuthoritativeResource(project_id, "project", project_id)
        authorize_current(uow, actor, resource, "resource.read")
        row = _investigation(db, project_id, incident_id, lock=False)
        report = row["report_json"]
        try:
            authorize_current(uow, actor, resource, "incident.respond")
        except IdentityError as error:
            if error.code != "permission_denied":
                raise
            return InvestigationView(incident_id=incident_id, report=report, can_start=False)
        can_start = (row["status"] in {"investigating", "observing"} and report["release_id"] is not None
                     and row["current_release_id"] == report["release_id"])
        if not row["command_id"]:
            return InvestigationView(incident_id=incident_id, report=report, can_start=can_start)
        r = agent_runs.c
        run_id, result = db.execute(select(r.run_id, r.result_json).join(agent_sessions).where(
            agent_sessions.c.incident_id == incident_id, r.source_command_id == row["command_id"],
        )).one()
        run = query_agent_run_in_uow(uow, None, run_id, incident_id=incident_id)
        summary = requested_action = None
        if run.state == "succeeded" and run.reason_code == "agent_diagnosis_ready":
            handoff = result["handoff"]
            summary = handoff["summary"] + "\n建议　" + handoff["next_action"]
            requested_action = handoff.get("requested_action")
        can_start = (can_start and run.state not in {"queued", "running"} and not run.budget.unknown_request_count
                     and Decimal(run.budget.effective_budget_cost) <= Decimal(row["budget_amount"]))
        return InvestigationView(
            incident_id=incident_id, report=report, can_start=can_start,
            budget=TaskBudget(amount=row["budget_amount"], currency=row["budget_currency"]),
            run=run, run_id=run_id, run_state=run.state, reason_code=run.reason_code,
            agent_summary=summary, agent_requested_action=requested_action,
        )


def start_investigation(agents, actor, project_id, incident_id, body, key):
    with UnitOfWork(agents.engine) as uow:
        return queue_investigation(uow, agents, actor, project_id, incident_id, body, key)


def queue_investigation(uow, agents, actor, project_id, incident_id, body, key, *, automatic=False):
    db = uow.connection
    assert_runtime_ready(db, role=agents.runtime_role)
    resource = AuthoritativeResource(project_id, "project", project_id)
    auth = authorize_current(uow, actor, resource, "incident.respond").envelope
    authorize_current(uow, actor, resource, "resource.read")
    row = _investigation(db, project_id, incident_id, lock=True)
    if automatic and row["command_id"]:
        return None
    intent = CommandIntent(request_schema_revision="p5-investigation-r2", caller=actor.principal,
        scope=auth.scope, target=auth.target, action=auth.action, expected_resource_revision=0)
    request = DeliveryCommandBody(target_id=incident_id, request=body.model_dump(mode="json"))
    command = CommandEnvelope(**intent.model_dump(), command_id=uuid4().hex, idempotency_key=key,
                              request_digest=request_digest(intent, request))
    if replay := lock_and_get(db, command):
        return InvestigationStarted.model_validate(replay.result)
    if row["command_id"] and (row["budget_amount"], row["budget_currency"]) != (
        body.budget.amount, body.budget.currency,
    ):
        raise TaskBoundaryError("investigation_budget_mismatch")
    result = InvestigationStarted(incident_id=incident_id, run_id="agent-run-" + command.command_id)
    save_result(db, command, result, status_code=202, authorization=auth)
    db.execute(update(incident_investigations).where(incident_investigations.c.incident_id == incident_id).values(
        command_id=command.command_id, release_id=row["current_release_id"],
        budget_amount=body.budget.amount, budget_currency=body.budget.currency,
    ))
    agents.queue_readonly_run_in_uow(uow, command.command_id, body, incident_id=incident_id)
    append_event(db, command_id=command.command_id, project_id=project_id,
        aggregate_kind="incident_investigation", aggregate_id=incident_id,
        aggregate_version=row["incident_json"]["revision"], event_type="incident.investigation_requested",
        schema_version="p5-investigation-r2", payload=result)
    return result
