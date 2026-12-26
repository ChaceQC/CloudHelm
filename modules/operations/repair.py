"""从故障现场创建关联的修复草稿，原任务、发布和故障状态保持不变。"""

from uuid import uuid4

from sqlalchemy import func, insert, select

from database.commands import lock_and_get, save_result
from database.uow import UnitOfWork
from modules.agent_runtime.source_context import safe_context_text
from modules.collaboration.errors import TaskBoundaryError
from modules.collaboration.facts import read_declaration
from modules.collaboration.guards import read_task
from modules.collaboration.lifecycle_commands import _insert_task, start_task_in_uow
from modules.collaboration.project_inputs import project_checks
from modules.collaboration.writable_paths import DEFAULT_PROTECTED_GLOBS
from modules.delivery.deployment_application import delivery_context
from modules.delivery.deployment_store import lock_binding
from modules.releases.validation_recipe import delivery_digest
from modules.operations.application import ensure_claimed_and_acknowledged_in_uow, read_incident
from modules.operations.investigation_tables import incident_investigations
from modules.operations.repair_live import ensure_branch, live_source, read_commit_descriptor, verified_repository
from modules.operations.repair_source import (
    bind_standalone_task_inputs,
    bind_task_inputs,
    linked_declaration,
    register_task_commit,
    standalone_repair_declaration_and_inputs,
)
from modules.operations.repair_tables import incident_repairs
from modules.projects.deliveries import record_delivery
from modules.projects.tables import projects
from modules.sync.events import append_event
from packages.contracts.deployments.requests import DeliveryCommandBody
from packages.contracts.identity.auth import CommandEnvelope, CommandIntent, request_digest
from packages.contracts.operations.repair import IncidentRepair
from packages.contracts.tasks.requests import CreateTaskRequest, StartTaskRequest, TaskBudget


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
    intent = CommandIntent(request_schema_revision="incident-repair-r1", caller=actor.principal,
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


def _create(
    context,
    incident,
    source,
    criteria,
    *,
    budget=None,
    collaboration_mode=None,
    dbos_client=None,
    descriptor=None,
    writable_globs=(),
    protected_globs=DEFAULT_PROTECTED_GLOBS,
):
    uow, project_id, envelope = context.uow, context.project_id, context.envelope
    db, auth = uow.connection, context.authorization.envelope
    project = db.execute(select(projects).where(projects.c.project_id == project_id).with_for_update()).mappings().one()
    reference = register_task_commit(db, project_id, source.repository_id, source.source_commit, source.observed_at, auth)
    affected_line = (
        f"受影响服务：{'、'.join(incident.affected_services)}。\n"
        if incident.affected_services else ""
    )
    branch = "refs/heads/cloudhelm/repair-" + delivery_digest([incident.incident_id, source.source_commit])[7:]
    title = "修复线上故障：" + incident.impact
    goal = (
        f"修复故障 {incident.incident_id}。{incident.impact}。\n"
        f"{affected_line}"
        f"从线上版本 {source.release_id} 的提交 {source.source_commit} 修复。\n验收要求：{criteria}"
    )
    if source.original_task_id is not None:
        original = read_declaration(db, read_task(db, source.original_task_id, include_deleted=True))
        declaration = linked_declaration(
            db, envelope, auth, original, reference, target_branch=branch,
            title=title, goal=goal, budget=budget,
        )
        standalone_input_set_ref = None
    else:
        # 无原任务的 Release 直接以当前源码提交、项目描述与默认策略构建修复任务，不查原 Task。
        checks = project_checks(descriptor)
        declaration, standalone_input_set_ref = standalone_repair_declaration_and_inputs(
            db, context.actor, envelope, auth, project, reference, checks,
            target_branch=branch, title=title, goal=goal, budget=budget,
            writable_globs=writable_globs, protected_globs=protected_globs,
        )
    create_request = CreateTaskRequest(
        expected_project_revision=project["revision"], declaration=declaration,
        collaboration_mode=collaboration_mode or "single",
    )
    created = _insert_task(uow, envelope, project, create_request)
    if source.original_task_id is not None:
        bind_task_inputs(uow, context.actor, context.authorization, envelope, source.original_task_id, created, declaration)
    else:
        bind_standalone_task_inputs(
            uow, context.actor, context.authorization, envelope, created, standalone_input_set_ref,
        )
    record_delivery(
        db, project_id, envelope.command_id, created.task_id, "incident_repair", reference,
        branch, binding_id=incident.binding_id, source_revision_id=source.source_revision_id,
    )
    result = IncidentRepair(incident_id=incident.incident_id, project_id=project_id, command_id=envelope.command_id,
        task_id=created.task_id, source=source, maintenance_branch=branch, acceptance_criteria=criteria,
        created_at=db.scalar(select(func.clock_timestamp())))
    db.execute(insert(incident_repairs).values(incident_id=incident.incident_id, project_id=project_id,
        command_id=envelope.command_id, task_id=created.task_id, maintenance_branch=branch,
        repository_id=source.repository_id, source_commit=source.source_commit, value_json=result.model_dump(mode="json")))
    append_event(db, command_id=envelope.command_id, project_id=project_id, aggregate_kind="incident_repair",
        aggregate_id=incident.incident_id, aggregate_version=1, event_type="incident.repair_created",
        schema_version="incident-repair-r1", payload=result)
    if dbos_client is not None:
        bound_task = read_task(db, created.task_id)
        started = start_task_in_uow(
            uow, context.actor, created.task_id,
            StartTaskRequest(
                expected_version=bound_task["version"],
                expected_control_revision=bound_task["control_revision"],
                expected_input_validity_revision=bound_task["input_validity_revision"],
            ),
            dbos_client,
            idempotency_key=f"quick-repair-start-{envelope.command_id}",
        )
        if started.status_code != 202:
            raise TaskBoundaryError(started.body.code, status_code=started.status_code)
    save_result(db, envelope, result, status_code=201, authorization=auth)
    return result


def _default_repair_criteria(db, incident) -> str:
    parts = [f"修复线上故障：{incident.impact}，确保探测与全部正式验收项恢复通过。"]
    report = db.scalar(select(incident_investigations.c.report_json).where(
        incident_investigations.c.incident_id == incident.incident_id,
    ))
    if isinstance(report, dict):
        inferences = report.get("inferences") or ()
        if inferences and isinstance(inferences[0], str):
            parts.append("初诊判断：" + inferences[0])
    text = safe_context_text(" ".join(parts)).strip()
    return text[:2048] if text else "修复当前线上故障并确保全部正式验收通过。"


def _begin_quick(uow, actor, project_id, incident_id, body, key):
    db = uow.connection
    delivery_context(uow, actor, project_id, "incident.respond")
    delivery_context(uow, actor, project_id, "task.command")
    delivery_context(uow, actor, project_id, "project.manage")
    delivery_context(uow, actor, project_id, "fact.archive")
    context = delivery_context(uow, actor, project_id, "incident.request")
    auth = context.authorization.envelope
    intent = CommandIntent(request_schema_revision="incident-repair-quick-r1", caller=actor.principal,
        scope=auth.scope, target=auth.target, action=auth.action, expected_resource_revision=0)
    request = DeliveryCommandBody(target_id=incident_id, request=body.model_dump(mode="json"))
    context.envelope = CommandEnvelope(**intent.model_dump(), command_id=uuid4().hex, idempotency_key=key,
                                      request_digest=request_digest(intent, request))
    if replay := lock_and_get(db, context.envelope):
        return IncidentRepair.model_validate(replay.result)
    item = read_incident(db, project_id, incident_id)
    row, binding = lock_binding(db, project_id, item.binding_id)
    if previous := _existing(db, project_id, incident_id):
        if body.acceptance_criteria is not None and previous.acceptance_criteria != body.acceptance_criteria:
            raise TaskBoundaryError("repair_already_created", object_ids=(previous.task_id,))
        save_result(db, context.envelope, previous, status_code=201, authorization=auth)
        return previous
    item = read_incident(db, project_id, incident_id)
    if item.status not in ("investigating", "observing"):
        raise TaskBoundaryError("repair_incident_inactive")
    return context, item, live_source(db, row, binding, requested=body.observation_id)


def quick_start_repair(engine, registration, actor, project_id, incident_id, body, key, *, dbos_client):
    """补齐故障认领与通知确认，基于线上版本创建修复任务并直接启动自动研发流水线。"""
    if body.acceptance_criteria is not None and safe_context_text(body.acceptance_criteria) != body.acceptance_criteria:
        raise TaskBoundaryError("repair_criteria_contains_credentials", status_code=422)
    if dbos_client is None:
        raise TaskBoundaryError("workflow_client_unavailable", status_code=500)
    with UnitOfWork(engine) as uow:
        prepared = _begin_quick(uow, actor, project_id, incident_id, body, key)
        if isinstance(prepared, IncidentRepair):
            return prepared
        _, _, (source, repository, digest) = prepared
    with verified_repository(registration, source, repository, digest) as git:
        writable_globs, protected_globs, descriptor = (
            read_commit_descriptor(git, repository, source.source_commit)
            if source.original_task_id is None
            else ((), DEFAULT_PROTECTED_GLOBS, None)
        )
        with UnitOfWork(engine) as uow:
            current = _begin_quick(uow, actor, project_id, incident_id, body, key)
            if isinstance(current, IncidentRepair):
                return current
            context, incident, (latest, current_repo, current_digest) = current
            if (latest.source_commit, current_repo, current_digest) != (source.source_commit, repository, digest):
                raise TaskBoundaryError("repair_observation_changed")
            db = uow.connection
            auth = context.authorization.envelope
            now = db.scalar(select(func.clock_timestamp()))
            incident = ensure_claimed_and_acknowledged_in_uow(
                db, incident, user_id=auth.caller.subject_id, command_id=context.envelope.command_id, now=now,
            )
            project = db.execute(select(
                projects.c.default_budget_amount, projects.c.default_budget_currency,
                projects.c.default_collaboration_mode,
            ).where(projects.c.project_id == project_id)).mappings().one()
            criteria = body.acceptance_criteria or _default_repair_criteria(db, incident)
            effective_budget = body.budget or TaskBudget(
                amount=project["default_budget_amount"], currency=project["default_budget_currency"],
            )
            effective_mode = body.collaboration_mode or project["default_collaboration_mode"]
            result = _create(
                context, incident, latest, criteria,
                budget=effective_budget, collaboration_mode=effective_mode, dbos_client=dbos_client,
                descriptor=descriptor, writable_globs=writable_globs, protected_globs=protected_globs,
            )
            ensure_branch(git, repository, result.maintenance_branch, source.source_commit)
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
        writable_globs, protected_globs, descriptor = (
            read_commit_descriptor(git, repository, source.source_commit)
            if source.original_task_id is None
            else ((), DEFAULT_PROTECTED_GLOBS, None)
        )
        # 读取 Git 对象可能耗时。创建前重新检查权限、故障和现场，持锁到分支创建完毕。
        with UnitOfWork(engine) as uow:
            current = _begin(uow, actor, project_id, incident_id, body, key)
            if isinstance(current, IncidentRepair):
                return current
            context, incident, (latest, current_repo, current_digest) = current
            if (latest.source_commit, current_repo, current_digest) != (source.source_commit, repository, digest):
                raise TaskBoundaryError("repair_observation_changed")
            result = _create(
                context, incident, latest, body.acceptance_criteria,
                descriptor=descriptor, writable_globs=writable_globs, protected_globs=protected_globs,
            )
            ensure_branch(git, repository, result.maintenance_branch, source.source_commit)
            return result
