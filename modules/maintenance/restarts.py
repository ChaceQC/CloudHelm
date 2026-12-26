"""环境独立服务重启：脱离故障强制绑定，支持多服务来源与环境预授权自动审批。"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Any
from uuid import uuid4

from sqlalchemy import func, insert, select, update

from database.commands import lock_and_get, save_result
from database.uow import UnitOfWork
from modules.collaboration.errors import TaskBoundaryError
from modules.delivery.deployment_application import delivery_context
from modules.delivery.deployment_planning import _database_service_role
from modules.delivery.deployment_store import lock_binding, read_object
from modules.delivery.deployment_tables import environment_bindings
from modules.delivery.environment_secrets import validate_binding_references
from modules.delivery.environment_state import (
    confirmed_plan_record,
    require_live_source_ready,
    resolve_environment_runtime,
)
from modules.delivery.preauthorization import current_authorization
from modules.delivery.target_facts import fresh_target, target_reconciliation_pending
from modules.execution.operation_index import register_operation
from modules.identity.actors import AuthenticatedActor, AuthoritativeResource, actor_for_command
from modules.identity.authorization import authorize_current
from modules.identity.errors import IdentityError
from modules.identity.tables import device_sessions, role_bindings
from modules.maintenance.conflicts import environment_operation_conflict
from modules.maintenance.tables import environment_restarts
from modules.operations.application import ensure_claimed_and_acknowledged_in_uow, read_incident
from modules.operations.response_tables import incident_responses
from modules.operations.responses import record_incident_response
from modules.operations.tables import notification_outbox
from modules.sync.events import append_event
from packages.contracts.common.primitives import delivery_digest
from packages.contracts.deployments.requests import DeliveryCommandBody
from packages.contracts.identity.auth import CommandEnvelope, CommandIntent, request_digest
from packages.contracts.maintenance.restart import (
    QuickApproveRestartRequest,
    RestartApproval,
    RestartList,
    RestartOperation,
    RestartPlan,
    RestartRequest,
    RestartServiceSource,
)

RESTART_EVENT_SCHEMA = "restart-event-r2"
_RESTART_TTL = timedelta(minutes=10)


def _restart_impact(services: tuple[str, ...]) -> str:
    joined = "、".join(services)
    return f"重启服务 {joined}（保留原镜像与当前环境配置，期间服务会短暂中断）"


def _collect_runtime_plans_and_releases(db, project_id: str, runtime, confirmed_plan):
    plans = [confirmed_plan] if confirmed_plan is not None else []
    seen_plan_ids = {confirmed_plan.plan_id} if confirmed_plan is not None else set()
    releases = []
    seen_release_ids: set[str] = set()

    for origin in runtime.services.values():
        if origin.origin_plan_id and origin.origin_plan_id not in seen_plan_ids:
            seen_plan_ids.add(origin.origin_plan_id)
            try:
                plans.append(read_object(db, project_id, "plan", origin.origin_plan_id).value)
            except TaskBoundaryError:
                pass
        if origin.origin_release_id and origin.origin_release_id not in seen_release_ids:
            seen_release_ids.add(origin.origin_release_id)
            try:
                releases.append(read_object(db, project_id, "release", origin.origin_release_id).value)
            except TaskBoundaryError:
                pass

    for fallback_rel in (runtime.effective_release_id, runtime.confirmed_release_id):
        if fallback_rel and fallback_rel not in seen_release_ids:
            seen_release_ids.add(fallback_rel)
            try:
                releases.append(read_object(db, project_id, "release", fallback_rel).value)
            except TaskBoundaryError:
                pass
    return plans, releases


def _collect_init_services(db, project_id: str, runtime, confirmed_plan) -> set[str]:
    plans, releases = _collect_runtime_plans_and_releases(db, project_id, runtime, confirmed_plan)
    init_set: set[str] = set()
    for plan in plans:
        init_set.update(plan.step_inputs.get("health_verify", {}).get("init_services") or ())
    for release in releases:
        for svc in release.runtime.services.values():
            for dep_role, dep in (svc.depends_on or {}).items():
                if dep.condition == "service_completed_successfully":
                    init_set.add(dep_role)
    return init_set


def collect_database_services(db, project_id: str, runtime, confirmed_plan) -> set[str]:
    plans, releases = _collect_runtime_plans_and_releases(db, project_id, runtime, confirmed_plan)
    db_roles: set[str] = set()
    for plan in plans:
        db_role = plan.step_inputs.get("health_verify", {}).get("database_service")
        if db_role:
            db_roles.add(db_role)
    for release in releases:
        db_role = _database_service_role(release.definition, release.runtime.services)
        if db_role:
            db_roles.add(db_role)
    return db_roles


def restart_view(
    record: RestartOperation | Mapping[str, Any],
    *,
    now: datetime | None = None,
) -> RestartOperation:
    """将重启记录转换为对外视图，待批或已批但超过截止时间的显示为 expired。"""
    if isinstance(record, RestartOperation):
        value = record
    elif isinstance(record, Mapping) and "value_json" in record:
        value = RestartOperation.model_validate(record["value_json"])
    else:
        value = RestartOperation.model_validate(record)
    if now is not None and value.status in ("pending", "approved") and now >= value.plan.expires_at:
        return value.model_copy(update={"status": "expired"})
    return value


def _ensure_binding_exists(db, project_id: str, binding_id: str) -> None:
    exists = db.scalar(select(environment_bindings.c.binding_id).where(
        environment_bindings.c.project_id == project_id,
        environment_bindings.c.binding_id == binding_id,
    ))
    if exists is None:
        raise TaskBoundaryError("environment_binding_not_found", status_code=404)


def _has_unacked_incident_notices(db, incident_id: str) -> bool:
    queue = notification_outbox.c
    return bool(db.scalar(select(select(queue.notification_id).where(
        queue.incident_id == incident_id,
        queue.change.in_(("opened", "escalated")),
        queue.status == "delivered",
        queue.acknowledged_at.is_(None),
    ).exists())))


def _validate_selected_references(
    db,
    project_id: str,
    binding_id: str,
    service_sources: dict[str, RestartServiceSource],
) -> None:
    checked_pairs: set[tuple[str, str]] = set()
    for source in service_sources.values():
        if not source.release_id or not source.config_revision_id:
            continue
        pair = (source.release_id, source.config_revision_id)
        if pair in checked_pairs:
            continue
        checked_pairs.add(pair)
        release = read_object(db, project_id, "release", source.release_id).value
        config_rev = read_object(db, project_id, "configuration", source.config_revision_id).value
        validate_binding_references(
            db,
            project_id,
            binding_id,
            release.runtime,
            config_rev.configuration,
            expected_secret_digests=config_rev.secret_digests,
        )


def build_restart_plan(
    db,
    project_id: str,
    binding_id: str,
    auth,
    *,
    expected_environment_revision: int | None = None,
    services: tuple[str, ...] | None = None,
    previous: RestartPlan | None = None,
    exclude_operation_id: str | None = None,
):
    """锁定环境并按现场运行状态生成或复核重启计划，同时返回运行状态与已确认计划。"""
    row, binding = lock_binding(db, project_id, binding_id)
    if expected_environment_revision is not None and row["environment_revision"] != expected_environment_revision:
        raise TaskBoundaryError("restart_environment_revision_mismatch", status_code=409)
    if previous is not None and row["environment_revision"] != previous.environment_revision:
        raise TaskBoundaryError("restart_plan_expired_or_changed")
    if target_reconciliation_pending(db, binding.installation_id):
        raise TaskBoundaryError("restart_environment_busy")

    target, observation, now = fresh_target(db, binding)
    if environment_operation_conflict(
        db,
        binding_id,
        active_deployment_operation_id=row["active_operation_id"],
        now=now,
        exclude_operation_id=exclude_operation_id,
    ) is not None:
        raise TaskBoundaryError("restart_environment_busy")

    runtime = resolve_environment_runtime(db, project_id, row, now)
    require_live_source_ready(runtime)
    confirmed_plan_obj = confirmed_plan_record(db, row)
    confirmed_plan = confirmed_plan_obj.value if confirmed_plan_obj is not None else None

    state = observation.state
    if (
        state.unregistered_resources
        or state.environment_revision != row["environment_revision"]
        or not state.services
        or runtime.version_status in {"uninitialized", "unknown"}
        or not runtime.can_mutate_from_live_source
    ):
        raise TaskBoundaryError("restart_state_changed")

    init_services = _collect_init_services(db, project_id, runtime, confirmed_plan)
    selected = previous.services if previous is not None else tuple(services or ())
    invalid = [role for role in selected if role not in state.services or role in init_services]
    if not selected or invalid:
        if previous is not None:
            raise TaskBoundaryError("restart_state_changed")
        raise TaskBoundaryError("restart_service_invalid", status_code=422, object_ids=tuple(invalid))

    service_sources: dict[str, RestartServiceSource] = {}
    for role in selected:
        origin = runtime.services.get(role)
        observed = state.services[role]
        if (
            origin is None
            or origin.state == "missing"
            or origin.status in {"drifted", "unverified", "transitioning"}
        ):
            raise TaskBoundaryError("restart_state_changed")
        op_id = origin.origin_operation_id or observed.operation_id
        if not op_id:
            raise TaskBoundaryError("restart_state_changed")
        if observed.operation_id and origin.origin_operation_id and observed.operation_id != origin.origin_operation_id:
            raise TaskBoundaryError("restart_state_changed")
        rel_id = origin.origin_release_id or observed.release_id or runtime.effective_release_id
        cfg_id = origin.origin_config_revision_id or observed.config_revision_id or runtime.effective_config_revision_id
        service_sources[role] = RestartServiceSource(
            service=role,
            operation_id=op_id,
            release_id=rel_id,
            config_revision_id=cfg_id,
            loaded_image_id=observed.loaded_image_id,
        )

    _validate_selected_references(db, project_id, binding_id, service_sources)

    if runtime.version_status == "confirmed":
        deployment_id = runtime.effective_operation_id or runtime.confirmed_operation_id
        release_id = runtime.effective_release_id or runtime.confirmed_release_id
        config_revision_id = runtime.effective_config_revision_id or runtime.confirmed_config_revision_id
    else:
        op_ids = {item.operation_id for item in service_sources.values()}
        rel_ids = {item.release_id for item in service_sources.values() if item.release_id}
        cfg_ids = {item.config_revision_id for item in service_sources.values() if item.config_revision_id}
        deployment_id = next(iter(op_ids)) if len(op_ids) == 1 else None
        release_id = (
            next(iter(rel_ids))
            if len(rel_ids) == 1 and all(item.release_id for item in service_sources.values())
            else None
        )
        config_revision_id = (
            next(iter(cfg_ids))
            if len(cfg_ids) == 1 and all(item.config_revision_id for item in service_sources.values())
            else None
        )

    plan = RestartPlan(
        binding=binding,
        deployment_id=deployment_id,
        environment_revision=state.environment_revision,
        release_id=release_id,
        config_revision_id=config_revision_id,
        database_revision=state.database_revision,
        services=selected,
        service_sources=service_sources,
        loaded_image_ids={role: state.services[role].loaded_image_id for role in selected},
        service_states={role: state.services[role].state for role in selected},
        state_digest=delivery_digest(state),
        observation_id=previous.observation_id if previous else observation.observation_id,
        executor_instance=target.executor_instance,
        generation=target.generation,
        policy_revision=auth.policy_revision,
        authorization_revision=auth.permission_revision,
        expires_at=previous.expires_at if previous else now + _RESTART_TTL,
        impact=previous.impact if previous else _restart_impact(selected),
    )
    if previous is not None and (plan != previous or now >= previous.expires_at):
        raise TaskBoundaryError("restart_plan_expired_or_changed")
    return plan, now, runtime, confirmed_plan


def current_plan(
    db,
    project_id: str,
    binding_id: str,
    auth,
    *,
    expected_environment_revision: int | None = None,
    services: tuple[str, ...] | None = None,
    previous: RestartPlan | None = None,
    exclude_operation_id: str | None = None,
) -> tuple[RestartPlan, datetime]:
    plan, now, _, _ = build_restart_plan(
        db,
        project_id,
        binding_id,
        auth,
        expected_environment_revision=expected_environment_revision,
        services=services,
        previous=previous,
        exclude_operation_id=exclude_operation_id,
    )
    return plan, now


def _resolve_restart_preauthorization(
    uow: UnitOfWork,
    project_id: str,
    binding_id: str,
    plan: RestartPlan,
    runtime,
    confirmed_plan,
    now: datetime,
):
    db = uow.connection
    grant = current_authorization(db, project_id, binding_id)
    if (
        grant.scope is None
        or grant.command_id is None
        or grant.updated_by is None
        or now >= grant.scope.expires_at
        or "restart" not in grant.scope.actions
    ):
        return None
    db_services = collect_database_services(db, project_id, runtime, confirmed_plan)
    if any(role in db_services for role in plan.services):
        return None
    try:
        grantor = actor_for_command(uow, grant.command_id)
        resource = AuthoritativeResource(project_id, "project", project_id)
        authorize_current(uow, grantor, resource, "project.manage")
        authorize_current(uow, grantor, resource, "deployment.approve")
        maint_auth = authorize_current(uow, grantor, resource, "maintenance.approve").envelope
    except IdentityError:
        return None
    if (
        maint_auth.policy_revision != plan.policy_revision
        or maint_auth.permission_revision != plan.authorization_revision
    ):
        return None
    return grant, maint_auth


def save_restart(
    db,
    record: RestartOperation,
    *,
    now: datetime | None = None,
    finished_at: datetime | None = None,
    approval_revision: int | None = None,
    creation_command: CommandEnvelope | None = None,
    event_command_id: str | None = None,
) -> RestartOperation:
    updated_at = now if now is not None else db.scalar(select(func.clock_timestamp()))
    payload = record.model_dump(mode="json")
    if creation_command is not None:
        register_operation(
            db,
            operation_id=record.operation_id,
            project_id=record.plan.binding.project_id,
            kind="restart",
            owner_kind="environment",
            owner_id=record.plan.binding.binding_id,
            record_id=record.operation_id,
            command_id=record.command_id,
            request_digest=creation_command.request_digest,
            authorization_action=creation_command.action,
            input_version=record.plan_digest,
        )
        db.execute(insert(environment_restarts).values(
            operation_id=record.operation_id,
            project_id=record.plan.binding.project_id,
            binding_id=record.plan.binding.binding_id,
            incident_id=record.incident_id,
            command_id=record.command_id,
            status=record.status,
            plan_digest=record.plan_digest,
            approval_revision=approval_revision,
            preauthorization_revision=record.preauthorization_revision,
            grant_id=record.grant_id,
            value_json=payload,
            created_at=record.created_at,
            updated_at=updated_at,
            finished_at=finished_at,
        ))
    else:
        values: dict[str, Any] = dict(
            status=record.status,
            preauthorization_revision=record.preauthorization_revision,
            grant_id=record.grant_id,
            value_json=payload,
            updated_at=updated_at,
            finished_at=finished_at,
        )
        if approval_revision is not None:
            values["approval_revision"] = approval_revision
        db.execute(
            update(environment_restarts)
            .where(environment_restarts.c.operation_id == record.operation_id)
            .values(**values)
        )
    append_event(
        db,
        command_id=event_command_id or record.approval_command_id or record.command_id,
        project_id=record.plan.binding.project_id,
        aggregate_kind="environment_restart",
        aggregate_id=record.operation_id,
        aggregate_version=record.revision,
        event_type="environment_restart." + record.status,
        schema_version=RESTART_EVENT_SCHEMA,
        payload=record,
    )
    return record


def _get_restart_record(db, project_id: str, binding_id: str, operation_id: str, *, lock: bool = False) -> RestartOperation:
    rows = environment_restarts.c
    query = select(rows.value_json).where(
        rows.project_id == project_id,
        rows.binding_id == binding_id,
        rows.operation_id == operation_id,
    )
    value = db.scalar(query.with_for_update() if lock else query)
    if not value:
        raise TaskBoundaryError("restart_not_found", status_code=404)
    return RestartOperation.model_validate(value)


def _envelope(actor, auth, schema: str, target_id: str, body, idempotency_key: str) -> CommandEnvelope:
    intent = CommandIntent(
        request_schema_revision=schema,
        caller=actor.principal,
        scope=auth.scope,
        target=auth.target,
        action=auth.action,
        expected_resource_revision=0,
    )
    payload = DeliveryCommandBody(target_id=target_id, request=body.model_dump(mode="json"))
    return CommandEnvelope(
        **intent.model_dump(),
        command_id=uuid4().hex,
        idempotency_key=idempotency_key,
        request_digest=request_digest(intent, payload),
    )


def create_restart(
    engine,
    actor,
    project_id: str,
    binding_id: str,
    body: RestartRequest,
    *,
    idempotency_key: str,
) -> RestartOperation:
    """在指定环境发起服务重启；环境预授权满足条件时直接自动批准，否则进入待审批状态。"""
    if not isinstance(actor, AuthenticatedActor):
        raise TaskBoundaryError("restart_requires_human", status_code=403)
    with UnitOfWork(engine) as uow:
        db = uow.connection
        auth = delivery_context(uow, actor, project_id, "maintenance.request").authorization.envelope
        envelope = _envelope(actor, auth, "restart-create-r2", binding_id, body, idempotency_key)
        if previous := lock_and_get(db, envelope):
            return RestartOperation.model_validate(previous.result)

        if body.incident_id is not None:
            incident = read_incident(db, project_id, body.incident_id)
            if incident.binding_id != binding_id:
                raise TaskBoundaryError("restart_incident_mismatch", status_code=409)

        plan, now, runtime, confirmed_plan = build_restart_plan(
            db,
            project_id,
            binding_id,
            auth,
            expected_environment_revision=body.expected_environment_revision,
            services=body.services,
        )
        preauth = _resolve_restart_preauthorization(
            uow, project_id, binding_id, plan, runtime, confirmed_plan, now,
        )
        operation_id = "restart-" + uuid4().hex
        if preauth is not None:
            grant, grant_auth = preauth
            if grant.scope.expires_at < plan.expires_at:
                plan = plan.model_copy(update={"expires_at": grant.scope.expires_at})
            record = RestartOperation(
                operation_id=operation_id,
                incident_id=body.incident_id,
                command_id=envelope.command_id,
                requested_by=auth.caller.subject_id,
                created_at=now,
                approval_command_id=grant.command_id,
                approved_by=grant.updated_by,
                approved_at=now,
                preauthorization_revision=grant.revision,
                status="approved",
                plan=plan,
                plan_digest=delivery_digest(plan),
                reason=body.reason,
            )
            value = save_restart(
                db,
                record,
                now=now,
                approval_revision=grant_auth.permission_revision,
                creation_command=envelope,
                event_command_id=envelope.command_id,
            )
        else:
            record = RestartOperation(
                operation_id=operation_id,
                incident_id=body.incident_id,
                command_id=envelope.command_id,
                requested_by=auth.caller.subject_id,
                created_at=now,
                status="pending",
                plan=plan,
                plan_digest=delivery_digest(plan),
                reason=body.reason,
            )
            value = save_restart(
                db,
                record,
                now=now,
                creation_command=envelope,
                event_command_id=envelope.command_id,
            )
        if body.incident_id is not None:
            record_incident_response(
                db,
                incident_id=body.incident_id,
                project_id=project_id,
                binding_id=binding_id,
                kind="restart",
                origin="manual",
                target_kind="restart_operation",
                target_id=value.operation_id,
                observation_id=value.plan.observation_id,
                observed_at=runtime.observed_at,
                environment_revision=value.plan.environment_revision,
                release_id=value.plan.release_id,
                created_by=auth.caller.subject_id,
                command_id=envelope.command_id,
                metadata={
                    "target_services": list(value.plan.services),
                    **({"reason": body.reason} if body.reason else {}),
                },
                created_at=now,
            )
        save_result(db, envelope, value, status_code=201, authorization=auth)
        return value


def create_preauthorized_restart_in_uow(
    uow: UnitOfWork,
    project_id: str,
    binding_id: str,
    *,
    incident_id: str,
    services: tuple[str, ...],
    idempotency_key: str,
    reason: str = "故障自动处置预授权重启",
) -> tuple[RestartOperation, str]:
    """供 Worker 自动处置（AUTO-05）发起预授权服务重启：排除数据库/初始化服务，绝不代填人工确认。"""
    db = uow.connection
    row, _ = lock_binding(db, project_id, binding_id)
    now_check = db.scalar(select(func.clock_timestamp()))
    incident = read_incident(db, project_id, incident_id)
    if incident.binding_id != binding_id:
        raise TaskBoundaryError("restart_incident_mismatch", status_code=409)
    if incident.status not in {"investigating", "observing"}:
        raise TaskBoundaryError("incident_not_active", status_code=409)

    grant = current_authorization(db, project_id, binding_id)
    if (
        grant.scope is None
        or grant.command_id is None
        or grant.updated_by is None
        or now_check >= grant.scope.expires_at
        or "restart" not in grant.scope.actions
    ):
        raise TaskBoundaryError("restart_preauthorization_unavailable", status_code=409)

    grantor = actor_for_command(uow, grant.command_id)
    resource = AuthoritativeResource(project_id, "project", project_id)
    authorize_current(uow, grantor, resource, "project.manage")
    authorize_current(uow, grantor, resource, "deployment.approve")
    maint_auth = authorize_current(uow, grantor, resource, "maintenance.approve").envelope

    intent = CommandIntent(
        request_schema_revision="restart-auto-preauth-r1",
        caller=grantor.principal,
        scope=maint_auth.scope,
        target=maint_auth.target,
        action=maint_auth.action,
        expected_resource_revision=0,
    )
    payload = DeliveryCommandBody(
        target_id=binding_id,
        request={"incident_id": incident_id, "services": list(services), "reason": reason},
    )
    envelope = CommandEnvelope(
        **intent.model_dump(),
        command_id=uuid4().hex,
        idempotency_key=idempotency_key,
        request_digest=request_digest(intent, payload),
    )
    if previous := lock_and_get(db, envelope):
        replayed = RestartOperation.model_validate(previous.result)
        existing_resp = db.scalar(
            select(incident_responses.c.response_id).where(
                incident_responses.c.incident_id == incident_id,
                incident_responses.c.kind == "restart",
                incident_responses.c.target_kind == "restart_operation",
                incident_responses.c.target_id == replayed.operation_id,
            )
        )
        if existing_resp is None:
            existing_resp = record_incident_response(
                db,
                incident_id=incident_id,
                project_id=project_id,
                binding_id=binding_id,
                kind="restart",
                origin="automatic",
                target_kind="restart_operation",
                target_id=replayed.operation_id,
                observation_id=replayed.plan.observation_id,
                environment_revision=replayed.plan.environment_revision,
                release_id=replayed.plan.release_id,
                created_by=grant.updated_by,
                command_id=replayed.command_id,
                metadata={"target_services": list(replayed.plan.services), "reason": reason},
                created_at=replayed.created_at,
            )
        return replayed, str(existing_resp)

    plan, now, runtime, confirmed_plan = build_restart_plan(
        db,
        project_id,
        binding_id,
        maint_auth,
        expected_environment_revision=int(row["environment_revision"]),
        services=tuple(services),
    )
    db_services = collect_database_services(db, project_id, runtime, confirmed_plan)
    if any(role in db_services for role in plan.services):
        raise TaskBoundaryError("database_or_init_service_restart_forbidden", status_code=409)
    preauth = _resolve_restart_preauthorization(
        uow, project_id, binding_id, plan, runtime, confirmed_plan, now,
    )
    if preauth is None:
        raise TaskBoundaryError("restart_preauthorization_unavailable", status_code=409)

    grant_rec, grant_auth = preauth
    if grant_rec.scope.expires_at < plan.expires_at:
        plan = plan.model_copy(update={"expires_at": grant_rec.scope.expires_at})
    operation_id = "restart-" + uuid4().hex
    record = RestartOperation(
        operation_id=operation_id,
        incident_id=incident_id,
        command_id=envelope.command_id,
        requested_by=grant_rec.updated_by,
        created_at=now,
        approval_command_id=grant_rec.command_id,
        approved_by=grant_rec.updated_by,
        approved_at=now,
        preauthorization_revision=grant_rec.revision,
        status="approved",
        plan=plan,
        plan_digest=delivery_digest(plan),
        reason=reason,
    )
    value = save_restart(
        db,
        record,
        now=now,
        approval_revision=grant_auth.permission_revision,
        creation_command=envelope,
        event_command_id=envelope.command_id,
    )
    response_id = record_incident_response(
        db,
        incident_id=incident_id,
        project_id=project_id,
        binding_id=binding_id,
        kind="restart",
        origin="automatic",
        target_kind="restart_operation",
        target_id=value.operation_id,
        observation_id=value.plan.observation_id,
        observed_at=runtime.observed_at,
        environment_revision=value.plan.environment_revision,
        release_id=value.plan.release_id,
        created_by=grant_rec.updated_by,
        command_id=envelope.command_id,
        metadata={"target_services": list(value.plan.services), "reason": reason},
        created_at=now,
    )
    save_result(db, envelope, value, status_code=201, authorization=maint_auth)
    return value, response_id


def approve_restart(
    engine,
    actor,
    project_id: str,
    binding_id: str,
    operation_id: str,
    body: RestartApproval,
    *,
    idempotency_key: str,
) -> RestartOperation:
    """人工批准待审批的服务重启请求。"""
    if not isinstance(actor, AuthenticatedActor):
        raise TaskBoundaryError("restart_requires_human", status_code=403)
    with UnitOfWork(engine) as uow:
        db = uow.connection
        auth = delivery_context(uow, actor, project_id, "maintenance.approve").authorization.envelope
        envelope = _envelope(actor, auth, "restart-approve-r2", operation_id, body, idempotency_key)
        if previous := lock_and_get(db, envelope):
            return RestartOperation.model_validate(previous.result)

        lock_binding(db, project_id, binding_id)
        original = _get_restart_record(db, project_id, binding_id, operation_id, lock=True)
        if original.status != "pending" or original.plan_digest != body.plan_digest:
            raise TaskBoundaryError("restart_approval_mismatch")

        _, now = current_plan(
            db,
            project_id,
            binding_id,
            auth,
            previous=original.plan,
            exclude_operation_id=operation_id,
        )
        sessions = device_sessions.c
        session_expires = db.scalar(select(sessions.expires_at).where(
            sessions.session_id == actor.audit_session_id,
            sessions.user_id == auth.caller.subject_id,
            sessions.revoked_at.is_(None),
            sessions.issued_at <= now,
        ))
        if session_expires is None or now >= session_expires:
            raise TaskBoundaryError("deployment_approval_credential_not_current", status_code=403)

        updated = original.model_copy(update=dict(
            approval_command_id=envelope.command_id,
            approved_by=auth.caller.subject_id,
            approved_at=now,
            status="approved",
            revision=original.revision + 1,
        ))
        value = save_restart(
            db,
            updated,
            now=now,
            approval_revision=auth.permission_revision,
            event_command_id=envelope.command_id,
        )
        save_result(db, envelope, value, status_code=200, authorization=auth)
        return value


def quick_approve_restart(
    engine,
    actor,
    project_id: str,
    binding_id: str,
    body: QuickApproveRestartRequest,
    *,
    idempotency_key: str,
) -> RestartOperation:
    """在单事务内直接创建并人工批准服务重启；若关联未结束故障且需认领或确认通知，一并完成。"""
    if not isinstance(actor, AuthenticatedActor):
        raise TaskBoundaryError("restart_requires_human", status_code=403)
    with UnitOfWork(engine) as uow:
        db = uow.connection
        auth = delivery_context(uow, actor, project_id, "maintenance.approve").authorization.envelope
        should_respond = False
        if body.incident_id is not None:
            incident = read_incident(db, project_id, body.incident_id)
            if incident.binding_id != binding_id:
                raise TaskBoundaryError("restart_incident_mismatch", status_code=409)
            if incident.status != "closed" and (
                incident.owner_id is None or _has_unacked_incident_notices(db, incident.incident_id)
            ):
                delivery_context(uow, actor, project_id, "incident.respond")
                should_respond = True

        envelope = _envelope(actor, auth, "restart-quick-approve-r2", binding_id, body, idempotency_key)
        if previous := lock_and_get(db, envelope):
            return RestartOperation.model_validate(previous.result)

        lock_binding(db, project_id, binding_id)
        now_lock = db.scalar(select(func.clock_timestamp()))
        if body.incident_id is not None:
            incident = read_incident(db, project_id, body.incident_id)
            if incident.binding_id != binding_id:
                raise TaskBoundaryError("restart_incident_mismatch", status_code=409)
            if incident.status != "closed" and (
                incident.owner_id is None or _has_unacked_incident_notices(db, incident.incident_id)
            ):
                if not should_respond:
                    delivery_context(uow, actor, project_id, "incident.respond")
                ensure_claimed_and_acknowledged_in_uow(
                    db, incident, user_id=auth.caller.subject_id, command_id=envelope.command_id, now=now_lock,
                )

        plan, now, runtime, _ = build_restart_plan(
            db,
            project_id,
            binding_id,
            auth,
            expected_environment_revision=body.expected_environment_revision,
            services=body.services,
        )
        sessions = device_sessions.c
        session_expires = db.scalar(select(sessions.expires_at).where(
            sessions.session_id == actor.audit_session_id,
            sessions.user_id == auth.caller.subject_id,
            sessions.revoked_at.is_(None),
            sessions.issued_at <= now,
        ))
        if session_expires is None or now >= session_expires:
            raise TaskBoundaryError("deployment_approval_credential_not_current", status_code=403)

        record = RestartOperation(
            operation_id="restart-" + uuid4().hex,
            incident_id=body.incident_id,
            command_id=envelope.command_id,
            requested_by=auth.caller.subject_id,
            created_at=now,
            approval_command_id=envelope.command_id,
            approved_by=auth.caller.subject_id,
            approved_at=now,
            status="approved",
            plan=plan,
            plan_digest=delivery_digest(plan),
            reason=body.reason,
        )
        value = save_restart(
            db,
            record,
            now=now,
            approval_revision=auth.permission_revision,
            creation_command=envelope,
            event_command_id=envelope.command_id,
        )
        if body.incident_id is not None:
            record_incident_response(
                db,
                incident_id=body.incident_id,
                project_id=project_id,
                binding_id=binding_id,
                kind="restart",
                origin="manual",
                target_kind="restart_operation",
                target_id=value.operation_id,
                observation_id=value.plan.observation_id,
                observed_at=runtime.observed_at,
                environment_revision=value.plan.environment_revision,
                release_id=value.plan.release_id,
                created_by=auth.caller.subject_id,
                command_id=envelope.command_id,
                metadata={
                    "target_services": list(value.plan.services),
                    **({"reason": body.reason} if body.reason else {}),
                },
                created_at=now,
            )
        save_result(db, envelope, value, status_code=201, authorization=auth)
        return value


def list_restarts(
    engine,
    actor,
    project_id: str,
    binding_id: str,
    *,
    incident_id: str | None = None,
) -> RestartList:
    """列出环境下的服务重启记录，可按关联故障筛选。"""
    with UnitOfWork(engine) as uow:
        db = uow.connection
        auth = delivery_context(uow, actor, project_id, "resource.read").authorization.envelope
        _ensure_binding_exists(db, project_id, binding_id)
        if incident_id is not None:
            incident = read_incident(db, project_id, incident_id)
            if incident.binding_id != binding_id:
                raise TaskBoundaryError("restart_incident_mismatch", status_code=404)
        now = db.scalar(select(func.clock_timestamp()))
        rows, role = environment_restarts.c, role_bindings.c
        actions = {
            action
            for granted in db.scalars(select(role.actions).where(
                role.project_id == project_id,
                role.user_id == actor.principal.subject_id,
                role.revoked_at.is_(None),
            ))
            for action in granted
        }
        query = select(rows.value_json).where(
            rows.project_id == project_id,
            rows.binding_id == binding_id,
        )
        if incident_id is not None:
            query = query.where(rows.incident_id == incident_id)
        values = db.scalars(query.order_by(rows.created_at.desc()).limit(128))
        return RestartList(
            items=tuple(restart_view(value, now=now) for value in values),
            can_request=auth.role == "project_owner" or "maintenance.request" in actions,
            can_approve=auth.role == "project_owner" or "maintenance.approve" in actions,
        )


def get_restart(
    engine,
    actor,
    project_id: str,
    binding_id: str,
    operation_id: str,
) -> RestartOperation:
    """查询单条环境服务重启操作详情。"""
    with UnitOfWork(engine) as uow:
        db = uow.connection
        delivery_context(uow, actor, project_id, "resource.read")
        _ensure_binding_exists(db, project_id, binding_id)
        now = db.scalar(select(func.clock_timestamp()))
        return restart_view(_get_restart_record(db, project_id, binding_id, operation_id), now=now)
