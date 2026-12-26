"""读取当前环境的探测总览、通知渠道与项目故障详情，兼容无探针故障记录。"""

from __future__ import annotations

from sqlalchemy import func, or_, select

from database.uow import UnitOfWork
from modules.delivery.deployment_application import delivery_context
from modules.delivery.deployment_store import lock_binding, read_object
from modules.delivery.environment_state import resolve_environment_runtime
from modules.identity.grants import user_display_names
from modules.identity.tables import role_bindings
from modules.operations.application import read_incident
from modules.operations.drift import latest_drift
from modules.operations.incident_store import current_policy
from modules.operations.incidents import recovery_progress
from modules.operations.sampling import probe_entries
from modules.operations.tables import (
    drift_records,
    incidents,
    notification_channels,
    notification_outbox,
    probe_policies,
    probe_samples,
)
from modules.operations.webhook import channel_view_from_row, channels_configured
from packages.contracts.operations.incidents import (
    Incident,
    IncidentDetail,
    IncidentList,
    NotificationOverview,
    NotificationView,
)
from packages.contracts.operations.probes import ObservedState, ProbeOverview, ProbePolicyRevision


def environment_view(engine, actor, project_id, binding_id, *, notifications=False):
    with UnitOfWork(engine) as uow:
        auth = delivery_context(uow, actor, project_id, "resource.read").authorization.envelope
        db = uow.connection
        _, binding = lock_binding(db, project_id, binding_id)
        manage = auth.role == "project_owner"
        if notifications:
            c = notification_channels.c
            rows = db.execute(
                select(notification_channels)
                .where(
                    c.project_id == project_id,
                    or_(c.binding_id == binding_id, c.binding_id.is_(None)),
                )
                .order_by(c.created_at.desc(), c.channel_id.desc())
            ).mappings().all()
            views = tuple(channel_view_from_row(row) for row in rows)
            return NotificationOverview(
                policy=current_policy(db, binding_id),
                channels=views,
                channels_configured=any(item.enabled for item in views),
                can_manage=manage,
            )
        entries = probe_entries(db, binding, db.scalar(select(func.clock_timestamp())))
        return ProbeOverview(can_manage=manage, entries=entries, drift=latest_drift(db, binding_id))


def list_incidents(engine, actor, project_id):
    with UnitOfWork(engine) as uow:
        auth = delivery_context(uow, actor, project_id, "resource.read").authorization.envelope
        db = uow.connection
        manage = auth.role == "project_owner"
        role = role_bindings.c
        grants = {
            action
            for actions in db.scalars(
                select(role.actions).where(
                    role.project_id == project_id,
                    role.user_id == actor.principal.subject_id,
                    role.revoked_at.is_(None),
                )
            )
            for action in actions
        }
        raw_items = db.scalars(
            select(incidents.c.value_json)
            .where(incidents.c.project_id == project_id)
            .order_by(incidents.c.updated_at.desc(), incidents.c.incident_id)
        ).all()
        parsed = [Incident.model_validate(raw) for raw in raw_items]
        names = user_display_names(db, (item.owner_id for item in parsed))
        enriched = tuple(
            item.model_copy(update={"owner_display_name": names.get(item.owner_id)})
            if item.owner_id else item
            for item in parsed
        )
        return IncidentList(
            items=enriched,
            can_manage=manage,
            can_respond=manage or "incident.respond" in grants,
            can_request=manage or "incident.request" in grants,
            can_approve=manage or "incident.approve" in grants,
            channels_configured=channels_configured(db, project_id),
        )


def incident_detail(engine, actor, project_id, incident_id):
    with UnitOfWork(engine) as uow:
        delivery_context(uow, actor, project_id, "resource.read")
        db = uow.connection
        item = read_incident(db, project_id, incident_id)
        row, binding = lock_binding(db, project_id, item.binding_id)

        settings: ProbePolicyRevision | None = None
        samples: tuple[ObservedState, ...] = ()
        if item.policy_id is not None:
            policy = db.execute(
                select(probe_policies).where(probe_policies.c.policy_id == item.policy_id)
            ).one_or_none()
            if policy is not None:
                settings = ProbePolicyRevision(
                    policy_id=policy.policy_id,
                    probe_key=policy.probe_key,
                    revision=policy.revision,
                    settings=policy.settings_json,
                    created_at=policy.created_at,
                    command_id=policy.command_id,
                )
                sample = probe_samples.c
                history = db.execute(
                    select(probe_samples)
                    .where(
                        sample.policy_id == item.policy_id,
                        sample.observed_at >= item.first_failed_at,
                        sample.observed_at <= (item.closed_at or func.now()),
                    )
                    .order_by(sample.sequence.desc())
                    .limit(40)
                )
                samples = tuple(
                    ObservedState(
                        policy_id=s.policy_id,
                        sequence=s.sequence,
                        executor_instance=s.executor_instance,
                        generation=s.generation,
                        observed_at=s.observed_at,
                        received_at=s.received_at,
                        result=s.result_json,
                    )
                    for s in history
                )

        drift = (
            db.scalar(select(drift_records.c.value_json).where(drift_records.c.drift_id == item.drift_id))
            if item.drift_id
            else latest_drift(db, item.binding_id)
        )
        notices = db.execute(
            select(notification_outbox)
            .where(notification_outbox.c.incident_id == incident_id)
            .order_by(notification_outbox.c.created_at, notification_outbox.c.notification_id)
        ).mappings().all()
        names = user_display_names(
            db,
            (
                item.owner_id,
                *(n["recipient_id"] for n in notices),
                *(n["acknowledged_by"] for n in notices),
            ),
        )
        enriched_item = (
            item.model_copy(update={"owner_display_name": names.get(item.owner_id)})
            if item.owner_id else item
        )
        now = db.scalar(select(func.clock_timestamp()))
        runtime = resolve_environment_runtime(db, project_id, row, now)

        confirmed_plan_id = item.confirmed_plan_id or runtime.confirmed_plan_id
        confirmed_operation_id = item.confirmed_operation_id or runtime.confirmed_operation_id
        confirmed_release_id = item.confirmed_release_id or runtime.effective_release_id or runtime.confirmed_release_id

        service_list: list[str] = []
        if confirmed_plan_id:
            try:
                plan = read_object(db, project_id, "plan", confirmed_plan_id).value
                health = plan.step_inputs.get("health_verify") or {}
                for key in ("required_services", "init_services"):
                    for svc in health.get(key) or ():
                        if svc not in service_list:
                            service_list.append(svc)
            except Exception:
                pass
        for svc in item.confirmed_services:
            if svc not in service_list:
                service_list.append(svc)
        for svc in sorted(runtime.services):
            if svc not in service_list:
                service_list.append(svc)
        for svc in item.affected_services:
            if svc not in service_list:
                service_list.append(svc)

        return IncidentDetail(
            incident=enriched_item,
            policy=settings,
            samples=samples,
            drift=drift,
            services=tuple(service_list)[:16],
            probes=probe_entries(db, binding, now),
            recovery=recovery_progress(db, item.binding_id) if item.status != "closed" else (),
            notifications=tuple(
                NotificationView(
                    notification_id=n["notification_id"],
                    channel_id=n["channel_id"],
                    recipient_id=n["recipient_id"],
                    recipient_display_name=names.get(n["recipient_id"]),
                    change=n["change"],
                    status=n["status"],
                    created_at=n["created_at"],
                    delivered_at=n["delivered_at"],
                    acknowledged_at=n["acknowledged_at"],
                    acknowledged_by=n["acknowledged_by"],
                    acknowledged_by_display_name=names.get(n["acknowledged_by"]) if n["acknowledged_by"] else None,
                    attempts=n["attempts"],
                )
                for n in notices
            ),
            deployment_id=confirmed_operation_id,
            active_operation_id=row["active_operation_id"],
            confirmed_plan_id=confirmed_plan_id,
            confirmed_operation_id=confirmed_operation_id,
            confirmed_release_id=confirmed_release_id,
            confirmed_services=item.confirmed_services,
        )
