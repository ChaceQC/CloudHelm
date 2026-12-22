"""一次申请只签发一次启动许可。许可送达与否都按原操作编号核对。"""

from sqlalchemy import DateTime, func, or_, select

from database.commands import get_by_id
from modules.collaboration.errors import TaskBoundaryError
from modules.delivery.deployment_application import delivery_context
from modules.delivery.deployment_tables import environment_bindings
from modules.delivery.release_recipe import delivery_digest
from modules.delivery.remote_permits import verify_mapping
from modules.delivery.remote_store import save_projection
from modules.delivery.remote_tables import remote_grants
from modules.delivery.target_facts import lock_target_execution
from modules.identity.actors import actor_for_command
from modules.identity.errors import IdentityError
from modules.identity.tables import device_sessions
from modules.operations.restart import current_plan, save_restart
from modules.operations.restart_tables import incident_restarts
from packages.contracts.p0.permit_contracts import GRANT_LIFETIME_US, ONLINE_TIME_DOMAIN, StepPermit
from packages.contracts.p1.restart import RestartJob, RestartOperation, RestartPermit


def _scope(credential):
    rows, bindings = incident_restarts.c, environment_bindings.c
    return select(rows.value_json).join(environment_bindings, rows.binding_id == bindings.binding_id).where(
        bindings.project_id == credential["project_id"], bindings.value_json["target_id"].astext == credential["target_id"],
        bindings.value_json["installation_id"].astext == credential["installation_id"])


def pending_restarts(db, credential):
    rows = incident_restarts.c
    values = db.scalars(_scope(credential).where(or_(rows.status.in_(("issued", "unknown")),
        (rows.status == "approved") & (rows.value_json["plan"]["expires_at"].astext.cast(DateTime(timezone=True))
                                       > func.now()))).order_by(rows.created_at))
    return [RestartJob.model_validate({key: value[key] for key in RestartJob.model_fields}) for value in values]


def _original(db, credential, message):
    value = db.scalar(_scope(credential).where(incident_restarts.c.operation_id == message.operation_id)
                      .with_for_update(of=incident_restarts))
    if not value or value["plan_digest"] != message.plan_digest:
        raise TaskBoundaryError("remote_plan_digest_mismatch")
    return RestartOperation.model_validate(value)


def issue_restart(uow, credential, request, clock):
    db = uow.connection
    current = verify_mapping(db, credential, request, clock)
    record = _original(db, credential, request)
    plan = record.plan
    if (record.status != "approved" or request.mapping.executor_instance != plan.executor_instance
            or request.actual_state_digest != plan.state_digest):
        raise TaskBoundaryError("remote_execution_gate_closed")
    # 再查批准人的账号、原会话、当前角色和策略。只用来查结果的请求不依赖旧权限。
    try:
        actor = actor_for_command(uow, record.approval_command_id)
        approval_cmd = get_by_id(db, record.approval_command_id)
        if approval_cmd is not None and approval_cmd.envelope.action == "deployment.approve":
            delivery_context(uow, actor, credential["project_id"], "incident.respond")
            auth = delivery_context(uow, actor, credential["project_id"], "deployment.approve").authorization.envelope
        else:
            auth = delivery_context(uow, actor, credential["project_id"], "incident.approve").authorization.envelope
        lock_target_execution(db, credential["installation_id"])
        _, now = current_plan(db, credential["project_id"], record.incident_id, plan.incident_revision,
                              auth, previous=plan)
        sessions = device_sessions.c
        expiry = db.scalar(select(sessions.expires_at).where(sessions.session_id == actor.audit_session_id,
            sessions.user_id == record.approved_by, sessions.revoked_at.is_(None), sessions.issued_at <= now))
        if not expiry or now >= expiry:
            raise TaskBoundaryError("deployment_approval_credential_not_current")
    except (IdentityError, TaskBoundaryError):
        save_restart(db, record.model_copy(update=dict(status="invalidated", revision=record.revision + 1)))
        return RestartPermit(grant=None)
    remaining = int((min(plan.expires_at, expiry, credential["expires_at"]) - now).total_seconds() * 1_000_000)
    if remaining <= 0:
        raise TaskBoundaryError("remote_execution_gate_closed")
    binding = request.binding(plan)
    grant = StepPermit(grant_id="grant-" + binding.input_digest[7:], binding=binding, time_domain=ONLINE_TIME_DOMAIN,
        time_epoch=clock.epoch, mapping_epoch=request.mapping.mapping_epoch,
        clock_continuity_id=request.mapping.clock_continuity_id, channel_binding_id=request.mapping.channel_binding_id,
        issued_at=current, expires_at=current + min(GRANT_LIFETIME_US, remaining))
    permit = RestartPermit(grant=grant)
    save_projection(db, remote_grants, credential, grant.grant_id, {"request": request.model_dump(mode="json"),
        "permit": permit.model_dump(mode="json")}, record.operation_id, binding.step_id)
    save_restart(db, record.model_copy(update=dict(status="issued", grant_id=grant.grant_id,
        revision=record.revision + 1)))
    return permit


def report_restart(db, credential, result):
    record = _original(db, credential, result)
    response = {"digest": delivery_digest(result), "status": result.status}
    if (result.grant_id != record.grant_id or result.executor_instance != record.plan.executor_instance
            or result.generation != record.plan.generation):
        raise TaskBoundaryError("remote_result_binding_invalid")
    if record.grant_id:
        grants = remote_grants.c
        value = db.scalar(select(grants.value_json).where(grants.id == result.grant_id,
            grants.operation_id == result.operation_id, grants.credential_id == credential["credential_id"],
            grants.step_id == "restart_backend"))
        if not value:
            raise TaskBoundaryError("remote_result_unbound")
        request = value["request"]
        if result.status == "succeeded" and (
                result.container_digest != request["container_digest"] or result.before_digest != request["before_digest"]
                or not result.after_digest or result.before_digest == result.after_digest
                or result.loaded_image_id != record.plan.loaded_image_id):
            raise TaskBoundaryError("remote_result_binding_invalid")
    elif result.status != "not_started":
        raise TaskBoundaryError("remote_result_unbound")
    if record.result == result:
        return response
    if (record.status not in ("approved", "issued", "unknown")
            or record.status == "unknown" and result.status != "succeeded"):
        raise TaskBoundaryError("remote_terminal_fact_conflict")
    finished = db.scalar(select(func.clock_timestamp())) if result.status == "succeeded" else None
    save_restart(db, record.model_copy(update=dict(status=result.status, result=result,
        revision=record.revision + 1)), finished_at=finished)
    return response
