"""从故障现场创建关联的修复草稿，原任务、发布和故障状态保持不变。"""

from uuid import uuid4

from sqlalchemy import func, insert, select

from database.commands import lock_and_get, save_result
from database.uow import UnitOfWork
from modules.agent_runtime.source_context import safe_context_text
from modules.collaboration.errors import TaskBoundaryError
from modules.collaboration.facts import read_declaration
from modules.collaboration.guards import read_task
from modules.collaboration.lifecycle_commands import _insert_task
from modules.delivery.deployment_application import delivery_context
from modules.delivery.deployment_store import lock_binding
from modules.delivery.release_recipe import delivery_digest
from modules.operations.application import read_incident
from modules.operations.repair_live import ensure_branch, live_source, verified_repository
from modules.operations.repair_source import bind_task_inputs, linked_declaration, register_task_commit
from modules.operations.repair_tables import incident_repairs
from modules.projects.tables import projects
from modules.sync.events import append_event
from packages.contracts.p0.identity_contracts import CommandEnvelope, CommandIntent, request_digest
from packages.contracts.p1.delivery_requests import DeliveryCommandBody
from packages.contracts.p1.repair import IncidentRepair
from packages.contracts.p1.task_requests import CreateTaskRequest


def _existing(db, project_id, incident_id):
    repair = incident_repairs.c
    value = db.scalar(select(repair.value_json).where(repair.project_id == project_id,
                                                     repair.incident_id == incident_id))
    return IncidentRepair.model_validate(value) if value else None


def read_repair(engine, actor, project_id, incident_id):
    with UnitOfWork(engine) as uow:
        delivery_context(uow, actor, project_id, "resource.read")
        read_incident(uow.connection, project_id, incident_id)
        return _existing(uow.connection, project_id, incident_id)


def read_repair_source(engine, registration, actor, project_id, incident_id):
    with UnitOfWork(engine) as uow:
        delivery_context(uow, actor, project_id, "resource.read")
        incident = read_incident(uow.connection, project_id, incident_id)
        row, binding = lock_binding(uow.connection, project_id, incident.binding_id)
        source, repository, digest = live_source(uow.connection, row, binding)
    with verified_repository(registration, source, repository, digest):
        return source


def _begin(uow, actor, project_id, incident_id, body, key):
    db = uow.connection
    context = delivery_context(uow, actor, project_id, "incident.request")
    auth = context.authorization.envelope
    intent = CommandIntent(request_schema_revision="p5-incident-repair-r1", caller=actor.principal,
        scope=auth.scope, target=auth.target, action=auth.action, expected_resource_revision=0)
    request = DeliveryCommandBody(target_id=incident_id, request=body.model_dump(mode="json"))
    context.envelope = CommandEnvelope(**intent.model_dump(), command_id=uuid4().hex, idempotency_key=key,
                                      request_digest=request_digest(intent, request))
    if replay := lock_and_get(db, context.envelope):
        return IncidentRepair.model_validate(replay.result)
    item = read_incident(db, project_id, incident_id)
    row, binding = lock_binding(db, project_id, item.binding_id)
    if previous := _existing(db, project_id, incident_id):
        if previous.acceptance_criteria != body.acceptance_criteria:
            raise TaskBoundaryError("repair_already_created", object_ids=(previous.task_id,))
        save_result(db, context.envelope, previous, status_code=201, authorization=auth)
        return previous
    item = read_incident(db, project_id, incident_id)
    if item.status not in ("investigating", "observing"):
        raise TaskBoundaryError("repair_incident_inactive")
    return context, item, live_source(db, row, binding, requested=body.observation_id)


def _create(context, incident, source, criteria):
    uow, project_id, envelope = context.uow, context.project_id, context.envelope
    db, auth = uow.connection, context.authorization.envelope
    project = db.execute(select(projects).where(projects.c.project_id == project_id).with_for_update()).mappings().one()
    original = read_declaration(db, read_task(db, source.original_task_id, include_deleted=True))
    reference = register_task_commit(db, project_id, source.repository_id, source.source_commit, source.observed_at, auth)
    declaration = linked_declaration(db, envelope, auth, original, reference,
        title="修复线上故障：" + incident.impact,
        goal=(f"修复故障 {incident.incident_id}。{incident.impact}。\n"
              f"从线上版本 {source.release_id} 的提交 {source.source_commit} 修复。\n验收要求：{criteria}"))
    created = _insert_task(uow, envelope, project, CreateTaskRequest(
        expected_project_revision=project["revision"], declaration=declaration))
    bind_task_inputs(uow, context.actor, context.authorization, envelope, source.original_task_id, created, declaration)
    branch = "refs/heads/cloudhelm/repair-" + delivery_digest([incident.incident_id, source.source_commit])[7:]
    result = IncidentRepair(incident_id=incident.incident_id, project_id=project_id, command_id=envelope.command_id,
        task_id=created.task_id, source=source, maintenance_branch=branch, acceptance_criteria=criteria,
        created_at=db.scalar(select(func.clock_timestamp())))
    db.execute(insert(incident_repairs).values(incident_id=incident.incident_id, project_id=project_id,
        command_id=envelope.command_id, task_id=created.task_id, maintenance_branch=branch,
        repository_id=source.repository_id, source_commit=source.source_commit, value_json=result.model_dump(mode="json")))
    append_event(db, command_id=envelope.command_id, project_id=project_id, aggregate_kind="incident_repair",
        aggregate_id=incident.incident_id, aggregate_version=1, event_type="incident.repair_created",
        schema_version="p5-incident-repair-r1", payload=result)
    save_result(db, envelope, result, status_code=201, authorization=auth)
    return result


def request_repair(engine, registration, actor, project_id, incident_id, body, key):
    if safe_context_text(body.acceptance_criteria) != body.acceptance_criteria:
        raise TaskBoundaryError("repair_criteria_contains_credentials", status_code=422)
    with UnitOfWork(engine) as uow:
        prepared = _begin(uow, actor, project_id, incident_id, body, key)
        if isinstance(prepared, IncidentRepair):
            return prepared
        _, _, (source, repository, digest) = prepared
    with verified_repository(registration, source, repository, digest) as git:
        # 读取 Git 对象可能耗时。创建前重新检查权限、故障和现场，持锁到分支创建完毕。
        with UnitOfWork(engine) as uow:
            current = _begin(uow, actor, project_id, incident_id, body, key)
            if isinstance(current, IncidentRepair):
                return current
            context, incident, (latest, current_repo, current_digest) = current
            if (latest.source_commit, current_repo, current_digest) != (source.source_commit, repository, digest):
                raise TaskBoundaryError("repair_observation_changed")
            result = _create(context, incident, latest, body.acceptance_criteria)
            ensure_branch(git, repository, result.maintenance_branch, source.source_commit)
            return result
