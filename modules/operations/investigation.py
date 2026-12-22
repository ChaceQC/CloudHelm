"""把模型调查关联到独立任务。原开发任务只提供已登记的输入，不参与运行或计费。"""

from typing import Literal
from uuid import uuid4

from sqlalchemy import insert, select, update

from database.commands import lock_and_get
from database.readiness import assert_runtime_ready
from database.uow import UnitOfWork
from modules.agent_runtime.tables import agent_runs, agent_sessions
from modules.collaboration.command_support import (
    TaskCommandContext, command_result, lock_task_access, record_event, update_task,
)
from modules.collaboration.errors import TaskBoundaryError
from modules.collaboration.facts import read_declaration
from modules.collaboration.guards import read_task, task_resource
from modules.collaboration.lifecycle_commands import create_task
from modules.collaboration.tables import work_items
from modules.delivery.deployment_application import delivery_context
from modules.delivery.deployment_store import read_object
from modules.identity.authorization import authorize_current
from modules.identity.errors import IdentityError
from modules.identity.tables import role_bindings
from modules.operations.application import read_incident
from modules.operations.investigation_tables import incident_investigations
from modules.operations.repair_source import bind_task_inputs
from packages.contracts.p0.identity_contracts import CommandEnvelope, CommandIntent, request_digest
from packages.contracts.p1.investigation import InvestigationView
from packages.contracts.p1.task_requests import CreateTaskRequest
from packages.contracts.p2.task_agent import StartTaskAgentRequest, TaskAgentCommandResult


class _OperatorRun(StartTaskAgentRequest):
    role: Literal["operator"] = "operator"


def investigation_view(engine, actor, project_id, incident_id):
    with UnitOfWork(engine) as uow:
        db = uow.connection
        auth = delivery_context(uow, actor, project_id, "resource.read").authorization.envelope
        item = read_incident(db, project_id, incident_id)
        link = db.execute(select(incident_investigations).where(
            incident_investigations.c.incident_id == incident_id)).one()
        can_start = item.status in {"investigating", "observing"} and bool(link.report_json["release_id"])
        if can_start and auth.role != "project_owner":
            role = role_bindings.c
            grants = {action for actions in db.scalars(select(role.actions).where(
                role.project_id == project_id, role.user_id == actor.principal.subject_id, role.revoked_at.is_(None)))
                for action in actions}
            can_start = {"task.command", "operation.query", "incident.respond"} <= grants
        budget = run = summary = requested_action = reason = None
        if link.task_id:
            task = read_task(db, link.task_id, include_deleted=True)
            try:
                authorize_current(uow, actor, task_resource(task), "operation.query")
            except IdentityError as error:
                if error.code != "permission_denied":
                    raise
                # 无权查询 Run 时，仍可查看故障建单时的预设诊断。
                return InvestigationView(incident_id=incident_id, report=link.report_json, can_start=False,
                    task_id=None, budget=None, run_id=None, run_state=None, agent_summary=None,
                    agent_requested_action=None, reason_code=None)
            budget = read_declaration(db, task).budget
            runs = agent_runs.c
            run = db.execute(select(runs.run_id, runs.state, runs.result_json).join(agent_sessions).where(
                agent_sessions.c.task_id == link.task_id, agent_sessions.c.deleted_at.is_(None),
                runs.start_json["policy"]["role"].astext == "operator",
            ).order_by(runs.created_at.desc()).limit(1)).first()
            can_start = (can_start and task["state"] == "active" and not task["ordinary_progress_closed"]
                         and task["input_status"] == "valid" and not task["deleted_at"]
                         and (not run or run.state not in {"queued", "running"}))
            if run and run.result_json:
                reason = run.result_json["turn"]["reason_code"]
                if run.state == "succeeded" and reason == "agent_diagnosis_ready":
                    handoff = run.result_json["handoff"]
                    summary = handoff["summary"] + "\n建议　" + handoff["next_action"]
                    requested_action = handoff.get("requested_action")
        return InvestigationView(incident_id=incident_id, task_id=link.task_id, report=link.report_json,
            budget=budget, run_id=run.run_id if run else None, run_state=run.state if run else None,
            agent_summary=summary, agent_requested_action=requested_action, reason_code=reason, can_start=can_start)


def _create_investigation(uow, actor, auth, item, link, budget):
    db = uow.connection
    release_id = link.report_json["release_id"]
    if not release_id:
        raise TaskBoundaryError("investigation_release_missing")
    release = read_object(db, item.project_id, "release", release_id).value
    original = read_task(db, release.task_id, include_deleted=True)
    declaration = read_declaration(db, original).model_copy(update={
        "title": f"调查故障 {item.incident_id}",
        "goal": f"调查故障 {item.incident_id}。核对探测、上线版本和服务状态，说明原因和下一步建议。",
        "budget": budget,
    })
    result = create_task(uow, actor, item.project_id, CreateTaskRequest(
        expected_project_revision=auth.resource_revision, declaration=declaration), "investigation-" + uuid4().hex)
    if result.status_code != 201:
        raise TaskBoundaryError(result.body.code, status_code=result.status_code)
    created = result.body
    db.execute(update(incident_investigations).where(incident_investigations.c.incident_id == item.incident_id)
        .values(task_id=created.task_id))
    return created, release.task_id, declaration


def start_investigation(agents, actor, project_id, incident_id, body, key):
    with UnitOfWork(agents.engine) as uow:
        db = uow.connection
        assert_runtime_ready(db, role=getattr(agents, "runtime_role", "api"))
        auth = delivery_context(uow, actor, project_id, "incident.respond").authorization.envelope
        item = read_incident(db, project_id, incident_id)
        link = db.execute(select(incident_investigations).where(
            incident_investigations.c.incident_id == incident_id).with_for_update()).one()
        task_id = link.task_id
        if not task_id:
            created, original_id, declaration = _create_investigation(uow, actor, auth, item, link, body.budget)
            task_id = created.task_id
        task, decision = lock_task_access(uow, actor, task_id, "task.command")
        authorize_current(uow, actor, task_resource(task), "operation.query")
        intent = CommandIntent(request_schema_revision="p5-investigation-r1", caller=actor.principal,
            scope=decision.envelope.scope, target=decision.envelope.target, action="task.command",
            expected_resource_revision=0)
        envelope = CommandEnvelope(**intent.model_dump(), command_id=uuid4().hex, idempotency_key=key,
                                   request_digest=request_digest(intent, body))
        if replay := lock_and_get(db, envelope):
            return TaskAgentCommandResult.model_validate(replay.result)
        if item.status not in {"investigating", "observing"}:
            raise TaskBoundaryError("incident_not_active")
        context = TaskCommandContext(uow, actor, task, decision, envelope)
        item_id = "investigation-" + task_id
        if not link.task_id:
            bind_task_inputs(uow, actor, decision, envelope, original_id, created, declaration)
            context.task = read_task(db, task_id)
            update_task(context, state="active")
            db.execute(insert(work_items).values(work_item_id=item_id, task_id=task_id,
                declaration_id=context.task["declaration_id"], state="ready", goal=declaration.goal))
            record_event(context, command_result(context, "started", "task_started"), "task.started")
        elif read_declaration(db, task).budget != body.budget:
            raise TaskBoundaryError("investigation_budget_mismatch")
        task = context.task
        request = _OperatorRun(work_item_id=item_id, expected_version=task["version"],
            expected_control_revision=task["control_revision"],
            expected_input_validity_revision=task["input_validity_revision"],
            model_config_id=body.model_config_id, model_name=body.model_name)
        return agents.queue_run_in_uow(context, request)
