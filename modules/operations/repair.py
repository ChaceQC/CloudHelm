"""从故障现场创建独立的多次修复任务与维护分支，彻底脱离原任务依赖并写入统一处置账本。"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Literal
from uuid import uuid4

from sqlalchemy import func, insert, select, update

from database.commands import lock_and_get, save_result
from database.uow import UnitOfWork
from modules.agent_runtime.source_context import safe_context_text
from modules.collaboration.errors import TaskBoundaryError
from modules.collaboration.guards import read_task
from modules.collaboration.input_commands import bind_initial_input_in_uow
from modules.collaboration.lifecycle_commands import create_task, insert_task_in_uow, start_task_in_uow
from modules.collaboration.project_inputs import project_checks
from modules.collaboration.writable_paths import DEFAULT_PROTECTED_GLOBS
from modules.delivery.deployment_application import delivery_context
from modules.delivery.deployment_store import lock_binding
from modules.identity.actors import actor_for_command
from modules.operations.application import ensure_claimed_and_acknowledged_in_uow, read_incident
from modules.operations.investigation_tables import incident_investigations
from modules.operations.repair_live import (
    ensure_branch,
    read_commit_descriptor,
    resolve_live_source,
    verified_repository,
)
from modules.operations.repair_source import (
    bind_standalone_task_inputs,
    register_task_commit,
    standalone_repair_declaration_and_inputs,
)
from modules.operations.repair_tables import incident_repairs
from modules.operations.responses import record_incident_response
from modules.projects.deliveries import record_delivery
from modules.projects.tables import project_deliveries, projects
from modules.releases.tables import releases
from modules.releases.validation_recipe import delivery_digest
from modules.sync.events import append_event
from packages.contracts.deployments.requests import DeliveryCommandBody
from packages.contracts.identity.auth import CommandEnvelope, CommandIntent, request_digest
from packages.contracts.operations.repair import IncidentRepair, IncidentRepairList, RepairSource
from packages.contracts.tasks.requests import CreateTaskRequest, StartTaskRequest, TaskBudget
from packages.contracts.tasks.results import BindInitialTaskInputRequest

_MAX_REPAIR_LIST = 64


def _latest_repair_row(db, project_id: str, incident_id: str):
    repair = incident_repairs.c
    return db.execute(
        select(incident_repairs)
        .where(repair.project_id == project_id, repair.incident_id == incident_id)
        .order_by(repair.created_at.desc(), repair.response_id.desc())
        .limit(1)
    ).mappings().one_or_none()


def _repair_from_row(row) -> IncidentRepair:
    data = dict(row["value_json"])
    data.setdefault("response_id", row["response_id"])
    data.setdefault("origin", row["origin"])
    data.setdefault("delivery_id", row["delivery_id"])
    data.setdefault("created_by", row["created_by"])
    return IncidentRepair.model_validate(data)


def read_repair(engine, actor, project_id: str, incident_id: str) -> IncidentRepair | None:
    """读取故障最新一条修复记录；尚无修复记录时返回 None（兼容 GET /repair）。"""
    with UnitOfWork(engine) as uow:
        delivery_context(uow, actor, project_id, "resource.read")
        read_incident(uow.connection, project_id, incident_id)
        row = _latest_repair_row(uow.connection, project_id, incident_id)
        return _repair_from_row(row) if row is not None else None


def get_repair(engine, actor, project_id: str, incident_id: str) -> IncidentRepair:
    """读取故障最新一条修复记录；不存在时返回 404。"""
    current = read_repair(engine, actor, project_id, incident_id)
    if current is None:
        raise TaskBoundaryError("incident_repair_not_found", status_code=404)
    return current


def list_repairs(engine, actor, project_id: str, incident_id: str) -> IncidentRepairList:
    """按创建时间升序返回故障关联的全部历史修复记录。"""
    with UnitOfWork(engine) as uow:
        delivery_context(uow, actor, project_id, "resource.read")
        read_incident(uow.connection, project_id, incident_id)
        repair = incident_repairs.c
        rows = uow.connection.execute(
            select(incident_repairs)
            .where(repair.project_id == project_id, repair.incident_id == incident_id)
            .order_by(repair.created_at.asc(), repair.response_id.asc())
            .limit(_MAX_REPAIR_LIST)
        ).mappings().all()
        return IncidentRepairList(
            incident_id=incident_id,
            items=tuple(_repair_from_row(row) for row in rows),
        )


def read_repair_source(
    engine,
    registration,
    actor,
    project_id: str,
    incident_id: str,
    *,
    target_services: Sequence[str] = (),
) -> RepairSource:
    """核对当前线上版本来源并校验源码提交可读性，支持混合版本按受影响服务定位。"""
    with UnitOfWork(engine) as uow:
        delivery_context(uow, actor, project_id, "resource.read")
        incident = read_incident(uow.connection, project_id, incident_id)
        row, binding = lock_binding(uow.connection, project_id, incident.binding_id)
        source, repository, digest = resolve_live_source(
            uow.connection,
            row,
            binding,
            incident=incident,
            target_services=target_services,
        )
    with verified_repository(registration, source, repository, digest):
        return source


def _default_repair_criteria(db, incident) -> str:
    parts = [f"修复线上故障：{incident.impact}，确保探测与全部正式验收项恢复通过。"]
    report = db.scalar(
        select(incident_investigations.c.report_json).where(
            incident_investigations.c.incident_id == incident.incident_id,
        )
    )
    if isinstance(report, dict):
        inferences = report.get("inferences") or ()
        if inferences and isinstance(inferences[0], str):
            parts.append("初诊判断：" + inferences[0])
    text = safe_context_text(" ".join(parts)).strip()
    return text[:2048] if text else "修复当前线上故障并确保全部正式验收通过。"


def _begin_repair(
    uow,
    actor,
    project_id: str,
    incident_id: str,
    *,
    schema_revision: str,
    request_payload: dict[str, Any],
    idempotency_key: str,
    observation_id: str | None,
    target_services: Sequence[str],
    auto_start: bool,
    claim_and_acknowledge: bool,
):
    db = uow.connection
    if claim_and_acknowledge:
        delivery_context(uow, actor, project_id, "incident.respond")
    if auto_start:
        delivery_context(uow, actor, project_id, "task.command")
        delivery_context(uow, actor, project_id, "project.manage")
        delivery_context(uow, actor, project_id, "fact.archive")
    context = delivery_context(uow, actor, project_id, "incident.request")
    auth = context.authorization.envelope
    intent = CommandIntent(
        request_schema_revision=schema_revision,
        caller=actor.principal,
        scope=auth.scope,
        target=auth.target,
        action=auth.action,
        expected_resource_revision=0,
    )
    request = DeliveryCommandBody(target_id=incident_id, request=request_payload)
    context.envelope = CommandEnvelope(
        **intent.model_dump(),
        command_id=uuid4().hex,
        idempotency_key=idempotency_key,
        request_digest=request_digest(intent, request),
    )
    if replay := lock_and_get(db, context.envelope):
        return IncidentRepair.model_validate(replay.result)
    item = read_incident(db, project_id, incident_id)
    row, binding = lock_binding(db, project_id, item.binding_id)
    item = read_incident(db, project_id, incident_id)
    if item.status not in ("investigating", "observing"):
        raise TaskBoundaryError("repair_incident_inactive")
    resolved = resolve_live_source(
        db,
        row,
        binding,
        incident=item,
        requested=observation_id,
        target_services=target_services,
    )
    return context, item, resolved


def _create(
    context,
    incident,
    source: RepairSource,
    criteria: str,
    *,
    origin: Literal["manual", "automatic"] = "manual",
    budget_override: TaskBudget | None = None,
    collaboration_mode: str | None = None,
    rework_limit: int | None = None,
    source_deployment_id: str | None = None,
    parent_delivery_id: str | None = None,
    dbos_client=None,
    auto_start: bool = False,
    descriptor=None,
    writable_globs=(),
    protected_globs=DEFAULT_PROTECTED_GLOBS,
) -> IncidentRepair:
    uow, project_id, envelope = context.uow, context.project_id, context.envelope
    db, auth = uow.connection, context.authorization.envelope
    actor_user_id = auth.caller.subject_id
    project = db.execute(
        select(projects).where(projects.c.project_id == project_id).with_for_update()
    ).mappings().one()
    reference = register_task_commit(
        db, project_id, source.repository_id, source.source_commit, source.observed_at, auth,
    )

    response_id = "resp-rep-" + envelope.command_id
    branch_hash = delivery_digest([incident.incident_id, response_id, source.source_commit])[7:]
    branch = "refs/heads/cloudhelm/repair-" + branch_hash

    focus_services = source.target_services or incident.affected_services
    affected_line = f"受影响服务：{'、'.join(focus_services)}。\n" if focus_services else ""
    title = "修复线上故障：" + incident.impact
    goal = (
        f"修复故障 {incident.incident_id}。{incident.impact}。\n"
        f"{affected_line}"
        f"从线上版本 {source.release_id} 的提交 {source.source_commit} 修复。\n验收要求：{criteria}"
    )

    checks = project_checks(descriptor)
    declaration, standalone_input_set_ref = standalone_repair_declaration_and_inputs(
        db,
        context.actor,
        envelope,
        auth,
        project,
        reference,
        checks,
        target_branch=branch,
        title=title,
        goal=goal,
        budget_override=budget_override,
        rework_limit=rework_limit,
        writable_globs=writable_globs,
        protected_globs=protected_globs,
    )
    effective_mode = collaboration_mode or project.get("default_collaboration_mode") or "single"
    create_request = CreateTaskRequest(
        expected_project_revision=project["revision"],
        declaration=declaration,
        collaboration_mode=effective_mode,
    )
    if auto_start and dbos_client is not None:
        created_http = create_task(
            uow,
            context.actor,
            project_id,
            create_request,
            f"repair-task-{envelope.command_id}",
        )
        if created_http.status_code != 201:
            raise TaskBoundaryError(created_http.body.code, status_code=created_http.status_code)
        created = created_http.body
        task_actor = actor_for_command(uow, created.command_id, created_task_id=created.task_id)
        bound_http = bind_initial_input_in_uow(
            uow,
            task_actor,
            created.task_id,
            BindInitialTaskInputRequest(
                expected_version=created.version,
                expected_control_revision=created.control_revision,
                expected_input_validity_revision=created.input_validity_revision,
                input_set_ref=standalone_input_set_ref,
            ),
            idempotency_key=f"repair-bind-{envelope.command_id}",
        )
        if bound_http.status_code != 200:
            raise TaskBoundaryError(bound_http.body.code, status_code=bound_http.status_code)
    else:
        created = insert_task_in_uow(uow, envelope, project, create_request)
        bind_standalone_task_inputs(
            uow, context.actor, context.authorization, envelope, created, standalone_input_set_ref,
        )
        task_actor = context.actor

    delivery_id = record_delivery(
        db,
        project_id,
        envelope.command_id,
        created.task_id,
        "incident_repair",
        reference,
        branch,
        binding_ids=[incident.binding_id],
        source_revision_id=source.source_revision_id,
    )
    effective_parent_delivery_id = parent_delivery_id
    if effective_parent_delivery_id is None:
        effective_parent_delivery_id = db.scalar(
            select(releases.c.delivery_id).where(
                releases.c.project_id == project_id,
                releases.c.release_id == source.release_id,
            )
        )
    effective_source_deployment_id = source_deployment_id or (
        incident.live_source.confirmed_operation_id
        if incident.live_source is not None and incident.live_source.confirmed_operation_id
        else incident.confirmed_operation_id
    )
    delivery_updates: dict[str, Any] = {
        "incident_id": incident.incident_id,
        "budget_limit_amount": declaration.budget.amount,
        "budget_limit_currency": declaration.budget.currency,
    }
    if effective_parent_delivery_id is not None:
        delivery_updates["parent_delivery_id"] = effective_parent_delivery_id
    if effective_source_deployment_id is not None:
        delivery_updates["source_deployment_id"] = effective_source_deployment_id
    if rework_limit is not None:
        delivery_updates["rework_limit"] = rework_limit
    db.execute(
        update(project_deliveries)
        .where(project_deliveries.c.delivery_id == delivery_id)
        .values(**delivery_updates)
    )

    now = db.scalar(select(func.clock_timestamp()))
    record_incident_response(
        db,
        incident_id=incident.incident_id,
        project_id=project_id,
        binding_id=incident.binding_id,
        kind="repair",
        origin=origin,
        target_kind="task",
        target_id=created.task_id,
        observation_id=source.observation_id,
        observed_at=source.observed_at,
        environment_revision=source.environment_revision,
        release_id=source.release_id,
        created_by=actor_user_id,
        command_id=envelope.command_id,
        metadata={
            "target_services": list(source.target_services),
            "delivery_id": delivery_id,
            "maintenance_branch": branch,
        },
        response_id=response_id,
        created_at=now,
    )

    result = IncidentRepair(
        command_id=envelope.command_id,
        incident_id=incident.incident_id,
        project_id=project_id,
        task_id=created.task_id,
        source=source,
        maintenance_branch=branch,
        acceptance_criteria=criteria,
        created_at=now,
        response_id=response_id,
        origin=origin,
        delivery_id=delivery_id,
        created_by=actor_user_id,
    )
    db.execute(
        insert(incident_repairs).values(
            response_id=response_id,
            incident_id=incident.incident_id,
            task_id=created.task_id,
            project_id=project_id,
            repository_id=source.repository_id,
            source_commit=source.source_commit,
            maintenance_branch=branch,
            delivery_id=delivery_id,
            origin=origin,
            created_by=actor_user_id,
            created_at=now,
            value_json=result.model_dump(mode="json"),
            command_id=envelope.command_id,
        )
    )
    existing_count = int(
        db.scalar(
            select(func.count())
            .select_from(incident_repairs)
            .where(
                incident_repairs.c.project_id == project_id,
                incident_repairs.c.incident_id == incident.incident_id,
            )
        )
        or 1
    )
    append_event(
        db,
        command_id=envelope.command_id,
        project_id=project_id,
        aggregate_kind="incident_repair",
        aggregate_id=incident.incident_id,
        aggregate_version=existing_count,
        event_type="incident.repair_created",
        schema_version="incident-repair-r1",
        payload=result,
    )
    if auto_start and dbos_client is not None:
        bound_task = read_task(db, created.task_id)
        started = start_task_in_uow(
            uow,
            task_actor,
            created.task_id,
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


def create_incident_repair(
    engine,
    registration,
    actor,
    project_id: str,
    incident_id: str,
    *,
    idempotency_key: str,
    observation_id: str | None = None,
    acceptance_criteria: str | None = None,
    target_services: Sequence[str] = (),
    origin: Literal["manual", "automatic"] = "automatic",
    budget_override: TaskBudget | None = None,
    collaboration_mode: str | None = None,
    rework_limit: int | None = None,
    source_deployment_id: str | None = None,
    parent_delivery_id: str | None = None,
    dbos_client=None,
    auto_start: bool = False,
    claim_and_acknowledge: bool = False,
    schema_revision: str = "incident-repair-auto-r1",
    request_payload: dict[str, Any] | None = None,
) -> IncidentRepair:
    """统一的故障修复任务创建入口，供人工请求、快速启动及自动编排（AUTO-05）复用。

    自动处置（origin='automatic'）不会代填人工 acknowledged_at。
    """
    if acceptance_criteria is not None and safe_context_text(acceptance_criteria) != acceptance_criteria:
        raise TaskBoundaryError("repair_criteria_contains_credentials", status_code=422)
    if auto_start and dbos_client is None:
        raise TaskBoundaryError("workflow_client_unavailable", status_code=500)
    allow_ack = bool(claim_and_acknowledge and origin == "manual")

    payload = (
        request_payload
        if request_payload is not None
        else {
            "origin": origin,
            "observation_id": observation_id,
            "acceptance_criteria": acceptance_criteria,
            "target_services": list(target_services),
            "budget_override": budget_override.model_dump(mode="json") if budget_override is not None else None,
            "collaboration_mode": collaboration_mode,
            "rework_limit": rework_limit,
            "source_deployment_id": source_deployment_id,
            "parent_delivery_id": parent_delivery_id,
            "auto_start": auto_start,
        }
    )

    with UnitOfWork(engine) as uow:
        prepared = _begin_repair(
            uow,
            actor,
            project_id,
            incident_id,
            schema_revision=schema_revision,
            request_payload=payload,
            idempotency_key=idempotency_key,
            observation_id=observation_id,
            target_services=target_services,
            auto_start=auto_start,
            claim_and_acknowledge=allow_ack,
        )
        if isinstance(prepared, IncidentRepair):
            return prepared
        _, _, (source, repository, digest) = prepared

    with verified_repository(registration, source, repository, digest) as git:
        writable_globs, protected_globs, descriptor = read_commit_descriptor(
            git, repository, source.source_commit,
        )
        # 读取 Git 对象可能耗时。创建前重新核对权限、故障和现场，持锁到分支创建完毕。
        with UnitOfWork(engine) as uow:
            current = _begin_repair(
                uow,
                actor,
                project_id,
                incident_id,
                schema_revision=schema_revision,
                request_payload=payload,
                idempotency_key=idempotency_key,
                observation_id=observation_id,
                target_services=target_services,
                auto_start=auto_start,
                claim_and_acknowledge=allow_ack,
            )
            if isinstance(current, IncidentRepair):
                return current
            context, incident, (latest, current_repo, current_digest) = current
            if (
                latest.release_id != source.release_id
                or latest.config_revision_id != source.config_revision_id
                or latest.source_commit != source.source_commit
                or latest.target_services != source.target_services
                or current_repo != repository
                or current_digest != digest
            ):
                raise TaskBoundaryError("repair_source_changed")
            db = uow.connection
            auth = context.authorization.envelope
            if allow_ack:
                now = db.scalar(select(func.clock_timestamp()))
                incident = ensure_claimed_and_acknowledged_in_uow(
                    db, incident, user_id=auth.caller.subject_id, command_id=context.envelope.command_id, now=now,
                )
            criteria = acceptance_criteria or _default_repair_criteria(db, incident)
            result = _create(
                context,
                incident,
                latest,
                criteria,
                origin=origin,
                budget_override=budget_override,
                collaboration_mode=collaboration_mode,
                rework_limit=rework_limit,
                source_deployment_id=source_deployment_id,
                parent_delivery_id=parent_delivery_id,
                dbos_client=dbos_client,
                auto_start=auto_start,
                descriptor=descriptor,
                writable_globs=writable_globs,
                protected_globs=protected_globs,
            )
            ensure_branch(git, repository, result.maintenance_branch, source.source_commit)
            return result


def quick_start_repair(engine, registration, actor, project_id, incident_id, body, key, *, dbos_client):
    """补齐人工故障认领与通知确认，基于线上版本创建修复任务并直接启动自动研发流水线。"""
    return create_incident_repair(
        engine,
        registration,
        actor,
        project_id,
        incident_id,
        idempotency_key=key,
        observation_id=body.observation_id,
        acceptance_criteria=body.acceptance_criteria,
        target_services=body.target_services,
        origin="manual",
        budget_override=body.budget,
        collaboration_mode=body.collaboration_mode,
        dbos_client=dbos_client,
        auto_start=True,
        claim_and_acknowledge=True,
        schema_revision="incident-repair-quick-r1",
        request_payload=body.model_dump(mode="json"),
    )


def request_repair(engine, registration, actor, project_id, incident_id, body, key):
    """基于核实后的线上版本创建独立修复草稿任务。"""
    return create_incident_repair(
        engine,
        registration,
        actor,
        project_id,
        incident_id,
        idempotency_key=key,
        observation_id=body.observation_id,
        acceptance_criteria=body.acceptance_criteria,
        target_services=body.target_services,
        origin="manual",
        auto_start=False,
        claim_and_acknowledge=False,
        schema_revision="incident-repair-r1",
        request_payload=body.model_dump(mode="json"),
    )
