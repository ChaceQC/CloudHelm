"""申请与审批都锁住环境，重读故障和线上版本。支持环境内任意已部署服务的单选或多选重启。"""

from datetime import timedelta
from uuid import uuid4

from sqlalchemy import DateTime, func, insert, select, update

from database.commands import lock_and_get, save_result
from database.uow import UnitOfWork
from modules.collaboration.errors import TaskBoundaryError
from modules.delivery.deployment_application import delivery_context
from modules.delivery.deployment_store import lock_binding, read_object
from modules.delivery.deployment_tables import environment_revisions
from modules.delivery.environment_secrets import validate_binding_references
from modules.delivery.release_recipe import delivery_digest
from modules.delivery.target_facts import fresh_target, target_reconciliation_pending
from modules.execution.operation_index import register_operation
from modules.identity.actors import AuthenticatedActor
from modules.identity.tables import role_bindings
from modules.operations.application import ensure_claimed_and_acknowledged_in_uow, read_incident
from modules.operations.drift import latest_drift
from modules.operations.restart_tables import incident_restarts, restart_unconfirmed
from modules.sync.events import append_event
from packages.contracts.deployments.requests import DeliveryCommandBody
from packages.contracts.identity.auth import CommandEnvelope, CommandIntent, request_digest
from packages.contracts.maintenance.restart import RestartList, RestartOperation, RestartPlan


def _init_services(release, deployed_plan) -> set[str]:
    init_set: set[str] = set()
    if deployed_plan is not None:
        init_set.update(deployed_plan.step_inputs.get("health_verify", {}).get("init_services") or ())
    for svc in release.runtime.services.values():
        for dep_role, dep in (svc.depends_on or {}).items():
            if dep.condition == "service_completed_successfully":
                init_set.add(dep_role)
    return init_set


def _ordered_eligible_services(release, state, init_services: set[str]) -> list[str]:
    ordered: list[str] = []
    for role in release.definition.output_roles:
        if role in state.services and role not in init_services and role not in ordered:
            ordered.append(role)
    for role in sorted(state.services):
        if role not in init_services and role not in ordered:
            ordered.append(role)
    return ordered


def _resolve_default_services(incident, release, state, init_services: set[str]) -> tuple[str, ...]:
    eligible = _ordered_eligible_services(release, state, init_services)
    if not eligible:
        raise TaskBoundaryError("restart_state_changed")
    eligible_set = set(eligible)
    affected = tuple(svc for svc in incident.affected_services if svc in eligible_set)
    if affected:
        return affected
    for role in eligible:
        if state.services[role].state != "running":
            return (role,)
    definition = release.definition
    entry = definition.entry_service or (
        definition.preview.entry_service if definition.preview.mode != "none" else None
    )
    if entry and entry in eligible_set:
        return (entry,)
    db_role = definition.migration_config.database_service if definition.migration_config else None
    for role in eligible:
        if role != db_role:
            return (role,)
    return (eligible[0],)


def _restart_impact(services: tuple[str, ...]) -> str:
    joined = "、".join(services)
    if len(services) == 1:
        return f"重启服务 {joined}（保留原镜像与当前环境配置，期间该服务会短暂中断）"
    return f"重启服务 {joined}（保留原镜像与当前环境配置，期间这些服务会短暂中断）"


def current_plan(db, project_id, incident_id, revision, auth, *, services=None, previous=None):
    binding_id = (previous.binding.binding_id if previous else read_incident(db, project_id, incident_id).binding_id)
    row, binding = lock_binding(db, project_id, binding_id)
    item = read_incident(db, project_id, incident_id)
    if item.binding_id != binding_id or item.status != "investigating" or item.revision != revision:
        raise TaskBoundaryError("restart_incident_changed")
    if (row["active_operation_id"] or not row["release_id"] or not row["config_revision_id"]
            or target_reconciliation_pending(db, binding.installation_id)
            or restart_unconfirmed(db, binding.binding_id)):
        raise TaskBoundaryError("restart_environment_busy")
    target, observation, now = fresh_target(db, binding)
    state, drift = observation.state, latest_drift(db, binding.binding_id)
    history = environment_revisions.c
    rev_row = db.execute(select(history.operation_id, history.plan_id).where(
        history.binding_id == binding.binding_id,
        history.environment_revision == row["environment_revision"],
    )).one_or_none()
    deployment = rev_row.operation_id if rev_row else None
    if (not deployment or not drift or drift.kind != "matched" or state.unregistered_resources
            or state.environment_revision != row["environment_revision"] or not state.services):
        raise TaskBoundaryError("restart_state_changed")
    release = read_object(db, project_id, "release", row["release_id"]).value
    config_rev = read_object(db, project_id, "configuration", row["config_revision_id"]).value
    deployed_plan = read_object(db, project_id, "plan", rev_row.plan_id).value if rev_row and rev_row.plan_id else None
    init_services = _init_services(release, deployed_plan)

    if previous is not None:
        selected = previous.services
    elif services is not None:
        selected = tuple(services)
    else:
        selected = _resolve_default_services(item, release, state, init_services)

    invalid = [role for role in selected if role not in state.services or role in init_services]
    if not selected or invalid:
        if previous is not None:
            raise TaskBoundaryError("restart_state_changed")
        raise TaskBoundaryError("restart_service_invalid", status_code=422, object_ids=tuple(invalid))

    known_ops = set(db.scalars(select(history.operation_id).where(
        history.binding_id == binding.binding_id,
        history.environment_revision <= row["environment_revision"],
    )))
    if any(state.services[role].operation_id not in known_ops for role in selected):
        raise TaskBoundaryError("restart_state_changed")

    validate_binding_references(
        db,
        project_id,
        binding.binding_id,
        release.runtime,
        config_rev.configuration,
        expected_secret_digests=config_rev.secret_digests,
    )
    plan = RestartPlan(
        incident_id=incident_id,
        incident_revision=revision,
        binding=binding,
        deployment_id=deployment,
        environment_revision=state.environment_revision,
        release_id=row["release_id"],
        config_revision_id=row["config_revision_id"],
        database_revision=state.database_revision,
        services=selected,
        loaded_image_ids={role: state.services[role].loaded_image_id for role in selected},
        service_states={role: state.services[role].state for role in selected},
        state_digest=delivery_digest(state),
        observation_id=previous.observation_id if previous else observation.observation_id,
        executor_instance=target.executor_instance,
        generation=target.generation,
        policy_revision=auth.policy_revision,
        authorization_revision=auth.permission_revision,
        expires_at=previous.expires_at if previous else now + timedelta(minutes=10),
        impact=previous.impact if previous else _restart_impact(selected),
    )
    if previous and (plan != previous or now >= previous.expires_at):
        raise TaskBoundaryError("restart_plan_expired_or_changed")
    return plan, now


def save_restart(db, record, *, finished_at=None, creation_command: CommandEnvelope | None = None):
    values = dict(status=record.status, value_json=record.model_dump(mode="json"))
    if creation_command is not None:
        register_operation(
            db, operation_id=record.operation_id, project_id=record.plan.binding.project_id, kind="restart",
            owner_kind="incident", owner_id=record.incident_id, record_id=record.operation_id,
            command_id=record.command_id, request_digest=creation_command.request_digest,
            authorization_action=creation_command.action, input_version=record.plan_digest,
        )
        db.execute(insert(incident_restarts).values(operation_id=record.operation_id, incident_id=record.incident_id,
            binding_id=record.plan.binding.binding_id, created_at=record.created_at, **values))
    else:
        db.execute(update(incident_restarts).where(incident_restarts.c.operation_id == record.operation_id)
            .values(finished_at=finished_at, **values))
    append_event(db, command_id=record.approval_command_id or record.command_id,
        project_id=record.plan.binding.project_id, aggregate_kind="incident_restart",
        aggregate_id=record.operation_id, aggregate_version=record.revision,
        event_type="incident_restart." + record.status, schema_version="p5-restart-event-r1", payload=record)
    return record


def _get(db, incident_id, operation_id, *, lock=False):
    rows = incident_restarts.c
    query = select(rows.value_json).where(rows.incident_id == incident_id, rows.operation_id == operation_id)
    value = db.scalar(query.with_for_update() if lock else query)
    if not value:
        raise TaskBoundaryError("restart_not_found", status_code=404)
    return RestartOperation.model_validate(value)


def _request(db, auth, project_id, incident_id, envelope, revision, services):
    plan, now = current_plan(db, project_id, incident_id, revision, auth, services=services)
    rows = incident_restarts.c
    pending = select(rows.operation_id).where(rows.binding_id == plan.binding.binding_id,
        rows.status.in_(("pending", "approved")),
        rows.value_json["plan"]["expires_at"].astext.cast(DateTime(timezone=True)) > now)
    if db.scalar(select(pending.exists())):
        raise TaskBoundaryError("restart_environment_busy")
    return save_restart(db, RestartOperation(operation_id="restart-" + uuid4().hex, incident_id=incident_id,
        command_id=envelope.command_id, requested_by=auth.caller.subject_id, created_at=now, status="pending",
        plan=plan, plan_digest=delivery_digest(plan)), creation_command=envelope)


def _approve(db, auth, project_id, incident_id, command_id, operation_id, digest):
    read_incident(db, project_id, incident_id)
    original = _get(db, incident_id, operation_id, lock=True)
    if original.status != "pending" or original.plan_digest != digest:
        raise TaskBoundaryError("restart_approval_mismatch")
    _, now = current_plan(db, project_id, incident_id, original.plan.incident_revision, auth, previous=original.plan)
    return save_restart(db, original.model_copy(update=dict(approval_command_id=command_id,
        approved_by=auth.caller.subject_id, approved_at=now, status="approved", revision=original.revision + 1)))


def change_restart(engine, actor, project_id, incident_id, key, body, *, operation_id=None):
    if not isinstance(actor, AuthenticatedActor):
        raise TaskBoundaryError("restart_requires_human", status_code=403)
    action = "incident.approve" if operation_id else "incident.request"
    with UnitOfWork(engine) as uow:
        db = uow.connection
        auth = delivery_context(uow, actor, project_id, action).authorization.envelope
        intent = CommandIntent(request_schema_revision="p5-restart-r1", caller=actor.principal,
            scope=auth.scope, target=auth.target, action=action, expected_resource_revision=0)
        request = DeliveryCommandBody(target_id=operation_id,
            request={"incident_id": incident_id, **body.model_dump(mode="json")})
        envelope = CommandEnvelope(**intent.model_dump(), command_id=uuid4().hex, idempotency_key=key,
            request_digest=request_digest(intent, request))
        if previous := lock_and_get(db, envelope):
            return RestartOperation.model_validate(previous.result)
        if operation_id:
            value = _approve(db, auth, project_id, incident_id, envelope.command_id, operation_id, body.plan_digest)
        else:
            value = _request(db, auth, project_id, incident_id, envelope, body.incident_revision, body.services)
        save_result(db, envelope, value, status_code=200 if operation_id else 201, authorization=auth)
        return value


def quick_approve_restart(engine, actor, project_id, incident_id, key, body):
    """单事务补齐故障认领与通知确认，并直接创建和批准服务重启请求。"""
    if not isinstance(actor, AuthenticatedActor):
        raise TaskBoundaryError("restart_requires_human", status_code=403)
    with UnitOfWork(engine) as uow:
        db = uow.connection
        delivery_context(uow, actor, project_id, "incident.respond")
        auth = delivery_context(uow, actor, project_id, "incident.approve").authorization.envelope
        intent = CommandIntent(request_schema_revision="p5-restart-quick-approve-r1", caller=actor.principal,
            scope=auth.scope, target=auth.target, action="incident.approve", expected_resource_revision=0)
        request = DeliveryCommandBody(target_id=incident_id, request=body.model_dump(mode="json"))
        envelope = CommandEnvelope(**intent.model_dump(), command_id=uuid4().hex, idempotency_key=key,
            request_digest=request_digest(intent, request))
        if previous := lock_and_get(db, envelope):
            return RestartOperation.model_validate(previous.result)
        item = read_incident(db, project_id, incident_id)
        lock_binding(db, project_id, item.binding_id)
        item = read_incident(db, project_id, incident_id)
        if item.status != "investigating":
            raise TaskBoundaryError("restart_incident_changed")
        if body.incident_revision is not None and item.revision != body.incident_revision:
            raise TaskBoundaryError("restart_incident_changed")
        now = db.scalar(select(func.clock_timestamp()))
        item = ensure_claimed_and_acknowledged_in_uow(
            db, item, user_id=auth.caller.subject_id, command_id=envelope.command_id, now=now,
        )
        plan, now = current_plan(db, project_id, incident_id, item.revision, auth, services=body.services)
        rows = incident_restarts.c
        pending = select(rows.operation_id).where(rows.binding_id == plan.binding.binding_id,
            rows.status.in_(("pending", "approved")),
            rows.value_json["plan"]["expires_at"].astext.cast(DateTime(timezone=True)) > now)
        if db.scalar(select(pending.exists())):
            raise TaskBoundaryError("restart_environment_busy")
        value = save_restart(db, RestartOperation(
            operation_id="restart-" + uuid4().hex, incident_id=incident_id,
            command_id=envelope.command_id, requested_by=auth.caller.subject_id, created_at=now,
            approval_command_id=envelope.command_id, approved_by=auth.caller.subject_id, approved_at=now,
            status="approved", plan=plan, plan_digest=delivery_digest(plan),
        ), creation_command=envelope)
        save_result(db, envelope, value, status_code=201, authorization=auth)
        return value


def read_restarts(engine, actor, project_id, incident_id, operation_id=None):
    with UnitOfWork(engine) as uow:
        auth = delivery_context(uow, actor, project_id, "resource.read").authorization.envelope
        db = uow.connection
        read_incident(db, project_id, incident_id)
        now = db.scalar(select(func.clock_timestamp()))

        def visible(record):
            if record.status in ("pending", "approved") and now >= record.plan.expires_at:
                return record.model_copy(update={"status": "expired"})
            return record

        if operation_id:
            return visible(_get(db, incident_id, operation_id))
        rows, role = incident_restarts.c, role_bindings.c
        actions = {action for granted in db.scalars(select(role.actions).where(role.project_id == project_id,
            role.user_id == actor.principal.subject_id, role.revoked_at.is_(None))) for action in granted}
        values = db.scalars(select(rows.value_json).where(rows.incident_id == incident_id)
            .order_by(rows.created_at.desc()))
        return RestartList(items=tuple(visible(RestartOperation.model_validate(value)) for value in values),
            can_request=auth.role == "project_owner" or "incident.request" in actions,
            can_approve=auth.role == "project_owner" or "incident.approve" in actions)
