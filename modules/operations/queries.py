"""读取当前环境的检查结果及项目内故障，历史证据保留原策略和采样时间。"""

from sqlalchemy import func, select

from database.uow import UnitOfWork
from modules.delivery.deployment_application import delivery_context
from modules.delivery.deployment_store import lock_binding
from modules.delivery.deployment_tables import deployment_plans, environment_revisions
from modules.identity.tables import role_bindings
from modules.operations.application import read_incident
from modules.operations.drift import latest_drift
from modules.operations.incident_store import current_policy
from modules.operations.incidents import recovery_progress
from modules.operations.sampling import probe_entries
from modules.operations.tables import drift_records, incidents, notification_outbox, probe_policies, probe_samples
from modules.operations.webhook import webhook_configured
from packages.contracts.p1.incidents import IncidentDetail, IncidentList, NotificationOverview, NotificationView
from packages.contracts.p1.probe_records import ObservedState, ProbeOverview, ProbePolicyRevision


def environment_view(engine, actor, project_id, binding_id, *, notifications=False):
    with UnitOfWork(engine) as uow:
        auth = delivery_context(uow, actor, project_id, "resource.read").authorization.envelope
        db = uow.connection
        _, binding = lock_binding(db, project_id, binding_id)
        manage = auth.role == "project_owner"
        if notifications:
            return NotificationOverview(policy=current_policy(db, binding_id),
                can_manage=manage, webhook_configured=webhook_configured())
        entries = probe_entries(db, binding, db.scalar(select(func.clock_timestamp())))
        return ProbeOverview(can_manage=manage, entries=entries, drift=latest_drift(db, binding_id))


def list_incidents(engine, actor, project_id):
    with UnitOfWork(engine) as uow:
        auth = delivery_context(uow, actor, project_id, "resource.read").authorization.envelope
        db = uow.connection
        manage = auth.role == "project_owner"
        role = role_bindings.c
        grants = {action for actions in db.scalars(select(role.actions).where(
            role.project_id == project_id, role.user_id == actor.principal.subject_id, role.revoked_at.is_(None)))
            for action in actions}
        items = db.scalars(select(incidents.c.value_json).where(incidents.c.project_id == project_id)
                           .order_by(incidents.c.updated_at.desc(), incidents.c.incident_id))
        return IncidentList(items=tuple(items), can_manage=manage, can_respond=manage or "incident.respond" in grants,
                            can_request=manage or "incident.request" in grants,
                            can_approve=manage or "incident.approve" in grants,
                            webhook_configured=webhook_configured())


def incident_detail(engine, actor, project_id, incident_id):
    with UnitOfWork(engine) as uow:
        delivery_context(uow, actor, project_id, "resource.read")
        db = uow.connection
        item = read_incident(db, project_id, incident_id)
        row, binding = lock_binding(db, project_id, item.binding_id)
        policy = db.execute(select(probe_policies).where(probe_policies.c.policy_id == item.policy_id)).one()
        settings = ProbePolicyRevision(policy_id=policy.policy_id, revision=policy.revision,
            settings=policy.settings_json, created_at=policy.created_at, command_id=policy.command_id)
        sample = probe_samples.c
        history = db.execute(select(probe_samples).where(
            sample.policy_id == item.policy_id, sample.observed_at >= item.first_failed_at,
            sample.observed_at <= (item.closed_at or func.now())).order_by(sample.sequence.desc()).limit(40))
        samples = tuple(ObservedState(policy_id=s.policy_id, sequence=s.sequence, executor_instance=s.executor_instance,
            generation=s.generation, observed_at=s.observed_at, received_at=s.received_at, result=s.result_json)
            for s in history)
        drift = db.scalar(select(drift_records.c.value_json).where(drift_records.c.drift_id == item.drift_id)
                          ) if item.drift_id else latest_drift(db, item.binding_id)
        notices = db.execute(select(notification_outbox).where(notification_outbox.c.incident_id == incident_id)
                             .order_by(notification_outbox.c.created_at)).mappings()
        revisions = environment_revisions.c
        services = deployment_plans.c.value_json["step_inputs"]["health_verify"]["required_services"]
        deployment = db.execute(select(revisions.operation_id, services.label("services"))
            .select_from(environment_revisions.join(deployment_plans))
            .where(revisions.binding_id == item.binding_id, revisions.created_at <= item.opened_at)
            .order_by(revisions.environment_revision.desc()).limit(1)).one_or_none()
        return IncidentDetail(incident=item, policy=settings, samples=samples, drift=drift,
            services=tuple(deployment.services) if deployment else (),
            probes=probe_entries(db, binding, db.scalar(select(func.clock_timestamp()))),
            recovery=recovery_progress(db, item.binding_id) if item.status != "closed" else (),
            notifications=tuple(NotificationView(**{key: n[key] for key in NotificationView.model_fields})
                                for n in notices), deployment_id=deployment.operation_id if deployment else None,
            active_operation_id=row["active_operation_id"])
