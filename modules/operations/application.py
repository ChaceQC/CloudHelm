"""项目用户的运维配置与故障操作。写入前重新检查当前权限和命令编号。"""

from uuid import uuid4

from sqlalchemy import func, insert, select, update

from database.commands import lock_and_get, save_result
from database.uow import UnitOfWork
from modules.collaboration.errors import TaskBoundaryError
from modules.delivery.deployment_application import delivery_context
from modules.delivery.deployment_store import lock_binding
from modules.operations.http_probe import run_probe
from modules.operations.incident_store import persist_incident
from modules.operations.incidents import recovery_progress
from modules.operations.sampling import site_plans
from modules.operations.tables import incidents, notification_outbox, notification_policies, probe_policies, probe_trials
from modules.operations.targets import external_binding_id
from modules.sync.events import append_event
from packages.contracts.p0.decision_common import Contract, Identifier
from packages.contracts.p0.identity_contracts import CommandEnvelope, CommandIntent, request_digest
from packages.contracts.p1.incidents import (
    Incident, IncidentAction, IncidentActionResult, NotificationPolicyRevision, NotificationSettings,
)
from packages.contracts.p1.probe_records import ProbePolicyRevision, ProbeTrial
from packages.contracts.p1.probes import ProbeSettings


class OperationsRequest(Contract):
    object_id: Identifier
    body: ProbeSettings | NotificationSettings | IncidentAction


def _begin(uow, actor, project_id, object_id, body, key, operation):
    action = "incident.respond" if isinstance(body, IncidentAction) else "project.manage"
    auth = delivery_context(uow, actor, project_id, action).authorization.envelope
    intent = CommandIntent(request_schema_revision=f"p5-{operation}-r1", caller=actor.principal,
        scope=auth.scope, target=auth.target, action=action, expected_resource_revision=0)
    envelope = CommandEnvelope(**intent.model_dump(), command_id=uuid4().hex, idempotency_key=key,
        request_digest=request_digest(intent, OperationsRequest(object_id=object_id, body=body)))
    return auth, envelope, lock_and_get(uow.connection, envelope)


def save_policy(engine, actor, project_id, binding_id, body, key, *, trial=False):
    notify = isinstance(body, NotificationSettings)
    model = NotificationPolicyRevision if notify else ProbeTrial if trial else ProbePolicyRevision
    operation = "notification-policy" if notify else "probe-trial" if trial else "probe-policy"
    with UnitOfWork(engine) as uow:
        db = uow.connection
        auth, envelope, replay = _begin(uow, actor, project_id, binding_id, body, key, operation)
        if replay:
            if trial and body.source == "external_http":
                # 机外试跑在事务提交后才得到结果。重试查原记录，不再请求入口。
                result = db.scalar(select(probe_trials.c.result_json).where(
                    probe_trials.c.trial_id == replay.result["trial_id"]))
                return ProbeTrial.model_validate({**replay.result, "result": result})
            return model.model_validate(replay.result)
        lock_binding(db, project_id, binding_id)
        if not notify and (body.check == "site") != bool(site_plans(db, [binding_id])):
            raise TaskBoundaryError("probe_service_not_deployed", status_code=409)
        if not notify and body.source == "external_http" and binding_id != external_binding_id():
            raise TaskBoundaryError("external_probe_not_registered", status_code=409)
        now = db.scalar(select(func.clock_timestamp()))
        fields = dict(binding_id=binding_id, command_id=envelope.command_id,
                      settings_json=body.model_dump(mode="json"), created_at=now)
        if not notify:
            fields["source"] = body.source
        if trial:
            trial_id = "trial-" + uuid4().hex
            db.execute(insert(probe_trials).values(trial_id=trial_id, **fields))
            value = ProbeTrial(command_id=envelope.command_id, trial_id=trial_id, settings=body, created_at=now)
        else:
            table = notification_policies if notify else probe_policies
            query = select(func.max(table.c.revision)).where(table.c.binding_id == binding_id)
            if not notify:
                query = query.where(table.c.source == body.source)
            revision = (db.scalar(query) or 0) + 1
            policy_id = operation + "-" + uuid4().hex
            db.execute(insert(table).values(policy_id=policy_id, revision=revision, **fields))
            value = model(command_id=envelope.command_id, policy_id=policy_id, revision=revision,
                          settings=body, created_at=now)
            append_event(db, command_id=envelope.command_id, project_id=project_id, aggregate_kind=operation,
                aggregate_id=binding_id, aggregate_version=revision, event_type=operation + ".saved",
                schema_version="p5-policy-event-r1", payload=value)
        save_result(db, envelope, value, status_code=202 if trial else 201, authorization=auth)
    # 试跑独立于正式策略。机内由下一次通道请求领取，机外读取期间不持有数据库锁。
    if trial and body.source == "external_http":
        result = run_probe(body)
        with UnitOfWork(engine) as uow:
            uow.connection.execute(update(probe_trials).where(probe_trials.c.trial_id == value.trial_id)
                                   .values(result_json=result.model_dump(mode="json")))
        return value.model_copy(update={"result": result})
    return value


def read_incident(connection, project_id, incident_id):
    value = connection.scalar(select(incidents.c.value_json).where(
        incidents.c.project_id == project_id, incidents.c.incident_id == incident_id))
    if not value:
        raise TaskBoundaryError("incident_not_found", status_code=404)
    return Incident.model_validate(value)


def ensure_claimed_and_acknowledged_in_uow(db, item: Incident, *, user_id: str, command_id: str, now) -> Incident:
    """在已锁住环境的同一事务里补齐认领和未确认通知，返回更新后的故障对象。"""
    current = item
    if current.owner_id is None:
        current = current.model_copy(update={
            "revision": current.revision + 1, "updated_at": now, "owner_id": user_id,
        })
        persist_incident(db, current, "claimed", command_id=command_id)
    queue = notification_outbox.c
    notices = db.scalars(select(queue.notification_id).where(
        queue.incident_id == current.incident_id,
        queue.change.in_(("opened", "escalated")),
        queue.status == "delivered",
        queue.acknowledged_at.is_(None),
    ).with_for_update()).all()
    if notices:
        db.execute(update(notification_outbox).where(
            queue.notification_id.in_(notices),
        ).values(acknowledged_at=now, acknowledged_by=user_id))
        current = current.model_copy(update={"revision": current.revision + 1, "updated_at": now})
        persist_incident(db, current, "acknowledged", command_id=command_id)
    return current


def respond(engine, actor, project_id, incident_id, body, key):
    with UnitOfWork(engine) as uow:
        db = uow.connection
        auth, envelope, replay = _begin(uow, actor, project_id, incident_id, body, key, "incident-action")
        if replay:
            return IncidentActionResult.model_validate(replay.result)
        item = read_incident(db, project_id, incident_id)
        lock_binding(db, project_id, item.binding_id)
        item = read_incident(db, project_id, incident_id)
        now, user = db.scalar(select(func.clock_timestamp())), actor.principal.subject_id
        fields = dict(revision=item.revision + 1, updated_at=now)
        if body.action == "claim":
            if item.status == "closed" or item.owner_id not in (None, user):
                raise TaskBoundaryError("incident_claim_conflict")
            if item.owner_id is None:
                persist_incident(db, item.model_copy(update={**fields, "owner_id": user}), "claimed",
                    command_id=envelope.command_id)
        elif body.action == "close":
            if item.status != "resolved" or recovery_progress(db, item.binding_id):
                raise TaskBoundaryError("incident_recovery_incomplete")
            persist_incident(db, item.model_copy(update={**fields, "status": "closed", "closed_at": now}),
                             "closed", command_id=envelope.command_id)
        else:
            queue = notification_outbox.c
            notice = db.execute(select(notification_outbox).where(queue.incident_id == incident_id,
                queue.notification_id == body.notification_id, queue.change.in_(("opened", "escalated")),
                queue.status == "delivered").with_for_update()).mappings().one_or_none()
            if not notice:
                raise TaskBoundaryError("notification_not_delivered")
            if not notice["acknowledged_at"]:
                db.execute(update(notification_outbox).where(queue.notification_id == body.notification_id)
                           .values(acknowledged_at=now, acknowledged_by=user))
                persist_incident(db, item.model_copy(update=fields), "acknowledged", command_id=envelope.command_id)
        result = IncidentActionResult(command_id=envelope.command_id, incident_id=incident_id, action=body.action)
        save_result(db, envelope, result, status_code=200, authorization=auth)
        return result
