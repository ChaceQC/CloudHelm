"""读取当前环境的探测总览、通知渠道、项目故障详情与故障处置记录。"""

from __future__ import annotations

import re

from sqlalchemy import func, or_, select

from database.uow import UnitOfWork
from modules.delivery.deployment_application import delivery_context
from modules.delivery.deployment_store import lock_binding, read_object
from modules.delivery.environment_state import resolve_environment_runtime, resolve_plan_delivery_id
from modules.delivery.target_facts import latest_observation
from modules.identity.grants import user_display_names
from modules.identity.tables import role_bindings
from modules.operations.application import read_incident
from modules.operations.drift import latest_drift
from modules.operations.incident_store import current_policy
from modules.operations.incidents import build_live_source, evaluate_incident_recovery
from modules.operations.sampling import probe_entries
from modules.operations.tables import (
    drift_records,
    incidents,
    notification_attempts,
    notification_channels,
    notification_outbox,
    probe_policies,
    probe_samples,
)
from modules.operations.webhook import channel_view_from_row, channels_configured
from modules.projects.tables import project_deliveries
from packages.contracts.operations.drift import DriftRecord
from packages.contracts.operations.incidents import (
    Incident,
    IncidentDetail,
    IncidentList,
    IncidentLiveSource,
    IncidentServiceOrigin,
    NotificationOverview,
)
from packages.contracts.operations.probes import ObservedState, ProbeOverview, ProbePolicyRevision
from packages.contracts.operations.responses import IncidentResponseList

_SERVICE_KEY_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,62}$")


def _fallback_incident_live_source(item: Incident) -> IncidentLiveSource | None:
    """兼容未固化 live_source 的历史故障记录，只从故障自身已保存字段拼装，不回退到当前运行态。"""
    if (
        item.confirmed_plan_id is None
        and item.confirmed_operation_id is None
        and item.confirmed_release_id is None
        and not item.confirmed_services
    ):
        return None
    status = "confirmed" if item.confirmed_release_id else "unverified"
    services = tuple(
        IncidentServiceOrigin(
            service=svc,
            status=status,
            origin_release_id=item.confirmed_release_id,
            origin_plan_id=item.confirmed_plan_id,
            origin_operation_id=item.confirmed_operation_id,
        )
        for svc in item.confirmed_services
        if _SERVICE_KEY_RE.fullmatch(svc)
    )[:32]
    return IncidentLiveSource(
        version_status=status,
        confirmed_plan_id=item.confirmed_plan_id,
        confirmed_operation_id=item.confirmed_operation_id,
        confirmed_release_id=item.confirmed_release_id,
        services=services,
    )


def _resolve_incident_delivery_id(db, project_id: str, item: Incident) -> str | None:
    if item.delivery_id:
        return item.delivery_id
    live_source = item.live_source
    plan_id = item.confirmed_plan_id or (live_source.confirmed_plan_id if live_source else None)
    operation_id = item.confirmed_operation_id or (live_source.confirmed_operation_id if live_source else None)
    release_id = item.confirmed_release_id or (live_source.confirmed_release_id if live_source else None)
    if plan_id is None and operation_id is None and release_id is None:
        return None
    return resolve_plan_delivery_id(
        db,
        project_id,
        plan_id=plan_id,
        operation_id=operation_id,
        release_id=release_id,
    )


def _enrich_incident(db, project_id: str, item: Incident, names: dict[str, str]) -> Incident:
    updates: dict[str, str | None] = {}
    if item.owner_id:
        updates["owner_display_name"] = names.get(item.owner_id)
    if item.acknowledged_by:
        updates["acknowledged_by_display_name"] = names.get(item.acknowledged_by)
    delivery_id = _resolve_incident_delivery_id(db, project_id, item)
    if delivery_id != item.delivery_id:
        updates["delivery_id"] = delivery_id
    return item.model_copy(update=updates) if updates else item


def _collect_notification_user_ids(db, incident_id: str) -> list[str]:
    outbox = notification_outbox.c
    attempts = notification_attempts.c
    rows = db.execute(
        select(
            outbox.notification_id,
            outbox.recipient_id,
            outbox.acknowledged_by,
            outbox.manual_resolved_by,
        ).where(outbox.incident_id == incident_id)
    ).mappings().all()
    user_ids: list[str] = []
    notice_ids: list[str] = []
    for row in rows:
        notice_ids.append(row["notification_id"])
        for key in ("recipient_id", "acknowledged_by", "manual_resolved_by"):
            uid = row[key]
            if uid:
                user_ids.append(uid)
    if notice_ids:
        actor_ids = db.scalars(
            select(attempts.actor_id).where(
                attempts.notification_id.in_(notice_ids),
                attempts.actor_id.is_not(None),
            )
        ).all()
        user_ids.extend(uid for uid in actor_ids if uid)
    return user_ids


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
        names = user_display_names(
            db,
            (
                uid
                for item in parsed
                for uid in (item.owner_id, item.acknowledged_by)
                if uid
            ),
        )
        enriched = tuple(_enrich_incident(db, project_id, item, names) for item in parsed)
        return IncidentList(
            items=enriched,
            can_manage=manage,
            can_respond=manage or "incident.respond" in grants,
            can_request=manage or "incident.request" in grants,
            can_approve=manage or "incident.approve" in grants,
            channels_configured=channels_configured(db, project_id),
        )


def incident_responses(engine, actor, project_id, incident_id) -> IncidentResponseList:
    """读取单条故障关联的全部处置记录及实时状态。"""
    from modules.operations.responses import list_incident_responses

    with UnitOfWork(engine) as uow:
        delivery_context(uow, actor, project_id, "resource.read")
        db = uow.connection
        read_incident(db, project_id, incident_id)
        items = list_incident_responses(db, project_id, incident_id)
        return IncidentResponseList(incident_id=incident_id, items=items)


def incident_detail(engine, actor, project_id, incident_id):
    from modules.operations.notifications import list_incident_notifications
    from modules.operations.responses import list_incident_responses, read_remediation_state_view

    with UnitOfWork(engine) as uow:
        delivery_context(uow, actor, project_id, "resource.read")
        db = uow.connection
        item = read_incident(db, project_id, incident_id)
        row, binding = lock_binding(db, project_id, item.binding_id)
        now = db.scalar(select(func.clock_timestamp()))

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
                        sample.observed_at <= (item.closed_at or now),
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
                        scheduled_at=s.scheduled_at,
                        gap_before=bool(s.gap_before),
                        gap_reason=s.gap_reason,
                        sampler_error=s.sampler_error,
                    )
                    for s in history
                )

        if item.drift_id:
            raw_drift = db.scalar(
                select(drift_records.c.value_json).where(drift_records.c.drift_id == item.drift_id)
            )
            drift = DriftRecord.model_validate(raw_drift) if raw_drift else None
        else:
            drift = latest_drift(db, item.binding_id)

        user_ids = [
            *(uid for uid in (item.owner_id, item.acknowledged_by) if uid),
            *_collect_notification_user_ids(db, incident_id),
        ]
        names = user_display_names(db, user_ids)
        enriched_item = _enrich_incident(db, project_id, item, names)
        repair_delivery_ids = tuple(
            db.scalars(
                select(project_deliveries.c.delivery_id)
                .where(
                    project_deliveries.c.project_id == project_id,
                    project_deliveries.c.incident_id == incident_id,
                )
                .order_by(project_deliveries.c.created_at.desc(), project_deliveries.c.delivery_id.desc())
                .limit(64)
            ).all()
        )

        notifications = list_incident_notifications(db, incident_id, users=names)
        responses = list_incident_responses(db, project_id, incident_id)
        remediation = read_remediation_state_view(db, incident_id)

        runtime = resolve_environment_runtime(db, project_id, row, now)
        current_obs = latest_observation(db, binding, current_only=True)
        current_runtime = build_live_source(
            runtime,
            current_obs,
            environment_revision=int(row["environment_revision"]),
        )
        incident_live_source = item.live_source or _fallback_incident_live_source(item)

        # 只读取建单时固化下来的历史来源，绝不拿当前环境运行态顶替。
        confirmed_plan_id = item.confirmed_plan_id or (
            incident_live_source.confirmed_plan_id if incident_live_source else None
        )
        confirmed_operation_id = item.confirmed_operation_id or (
            incident_live_source.confirmed_operation_id if incident_live_source else None
        )
        confirmed_release_id = item.confirmed_release_id or (
            incident_live_source.confirmed_release_id if incident_live_source else None
        )

        service_list: list[str] = []

        def _append_service(name: str) -> None:
            if name not in service_list and _SERVICE_KEY_RE.fullmatch(name):
                service_list.append(name)

        if confirmed_plan_id:
            try:
                plan = read_object(db, project_id, "plan", confirmed_plan_id).value
                health = plan.step_inputs.get("health_verify") or {}
                for key in ("required_services", "init_services"):
                    for svc in health.get(key) or ():
                        _append_service(str(svc))
            except Exception:
                pass
        if incident_live_source is not None:
            for svc_origin in incident_live_source.services:
                _append_service(svc_origin.service)
        for svc in item.confirmed_services:
            _append_service(svc)
        for svc in sorted(runtime.services):
            _append_service(svc)
        for svc in item.affected_services:
            _append_service(svc)

        probes = probe_entries(db, binding, now)
        if item.status == "closed":
            has_business_probes = any(entry.policy is not None for entry in probes)
            recovery: tuple[str, ...] = ()
            recovery_note = (
                "事故已关闭"
                if has_business_probes
                else "事故已关闭；当前环境未配置业务探针，已按容器运行状态与版本核对判定"
            )
        else:
            blocked, waiting, has_business_probes, recovery_note = evaluate_incident_recovery(
                db, item.binding_id, item, now=now
            )
            recovery = (*blocked, *waiting)
            if item.status == "resolved" and not blocked and not waiting:
                recovery_note = (
                    "当前环境未配置业务探针，已按容器运行状态与版本核对判定；等待人工关闭"
                    if not has_business_probes
                    else "已满足全部恢复条件，等待人工关闭"
                )

        return IncidentDetail(
            incident=enriched_item,
            policy=settings,
            samples=samples,
            drift=drift,
            services=tuple(service_list)[:16],
            probes=probes,
            recovery=recovery,
            notifications=notifications,
            delivery_id=enriched_item.delivery_id,
            repair_delivery_ids=repair_delivery_ids,
            deployment_id=confirmed_operation_id,
            active_operation_id=row["active_operation_id"],
            confirmed_plan_id=confirmed_plan_id,
            confirmed_operation_id=confirmed_operation_id,
            confirmed_release_id=confirmed_release_id,
            confirmed_services=item.confirmed_services,
            incident_live_source=incident_live_source,
            current_runtime=current_runtime,
            has_business_probes=has_business_probes,
            recovery_note=recovery_note,
            responses=responses,
            remediation=remediation,
        )
