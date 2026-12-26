"""在同一事务内保存故障、同步事件、初诊报告、通知入队和自动调查任务。"""

from __future__ import annotations

from datetime import datetime
import inspect
from types import SimpleNamespace

from sqlalchemy import or_, select, update
from sqlalchemy.dialects.postgresql import insert

from database.commands import commands, get_by_id
from modules.delivery.deployment_tables import (
    deployment_plans,
    environment_bindings,
    environment_revisions,
)
from modules.operations.investigation_report import record_diagnosis
from modules.operations.response_tables import incident_remediation_states
from modules.operations.tables import (
    incidents,
    notification_channels,
    notification_policies,
)
from modules.releases.tables import releases
from modules.sync.events import append_event
from packages.contracts.operations.incidents import Incident, NotificationPolicyRevision


def current_policy(connection, binding_id: str) -> NotificationPolicyRevision | None:
    policy = notification_policies.c
    row = connection.execute(
        select(notification_policies)
        .where(policy.binding_id == binding_id)
        .order_by(policy.revision.desc())
        .limit(1)
    ).mappings().first()
    if row:
        return NotificationPolicyRevision(
            policy_id=row["policy_id"],
            revision=row["revision"],
            command_id=row["command_id"],
            created_at=row["created_at"],
            settings=row["settings_json"],
        )
    return None


def resolve_target_channel_ids(
    connection,
    project_id: str,
    binding_id: str,
    channel_ids: tuple[str, ...],
) -> tuple[str, ...]:
    """按通知策略解析应投递的已启用渠道列表；未指定 channel_ids 时默认投递环境/项目下全部已启用渠道。"""
    c = notification_channels.c
    rows = connection.execute(
        select(c.channel_id)
        .where(
            c.project_id == project_id,
            c.enabled.is_(True),
            or_(c.binding_id == binding_id, c.binding_id.is_(None)),
        )
        .order_by(c.created_at.asc(), c.channel_id.asc())
    ).scalars().all()
    if not channel_ids:
        return tuple(rows)
    enabled_set = set(rows)
    return tuple(cid for cid in channel_ids if cid in enabled_set)


def _resolve_event_command_id(connection, incident: Incident, explicit_command_id: str | None) -> str | None:
    candidate = explicit_command_id or incident.command_id
    if candidate:
        return candidate
    rev, plans = environment_revisions.c, deployment_plans.c
    plan_cmd = connection.scalar(
        select(plans.command_id)
        .select_from(environment_revisions.join(deployment_plans, rev.plan_id == plans.plan_id))
        .where(rev.binding_id == incident.binding_id)
        .order_by(rev.environment_revision.desc())
        .limit(1)
    )
    if plan_cmd:
        return plan_cmd
    env, rel = environment_bindings.c, releases.c
    release_cmd = connection.scalar(
        select(rel.command_id)
        .select_from(environment_bindings.join(releases, env.confirmed_release_id == rel.release_id))
        .where(env.binding_id == incident.binding_id)
        .limit(1)
    )
    if release_cmd:
        return release_cmd
    policy_cmd = connection.scalar(
        select(notification_policies.c.command_id)
        .where(notification_policies.c.binding_id == incident.binding_id)
        .order_by(notification_policies.c.revision.desc())
        .limit(1)
    )
    if policy_cmd:
        return policy_cmd
    return connection.scalar(
        select(commands.c.command_id)
        .where(
            commands.c.project_id == incident.project_id,
            commands.c.status_code >= 200,
            commands.c.status_code < 300,
        )
        .order_by(commands.c.created_at.desc())
        .limit(1)
    )


def _can_enqueue_autopilot(connection, project_id: str, command_id: str | None) -> bool:
    if not command_id:
        return False
    record = get_by_id(connection, command_id)
    return bool(
        record is not None
        and 200 <= record.status_code < 300
        and record.envelope.scope.project_id == project_id
    )


def _record_initial_diagnosis(connection, incident: Incident, ts: datetime) -> None:
    params = inspect.signature(record_diagnosis).parameters
    if len(params) >= 3:
        record_diagnosis(connection, incident, ts)
    else:
        record_diagnosis(connection, incident)


def persist_incident(
    connection,
    incident: Incident,
    change: str,
    *,
    command_id: str | None = None,
    client=None,
    now: datetime | None = None,
) -> None:
    """在同一事务中保存故障状态变化、同步事件、初诊、通知入队及新单自动调查。"""
    ts = now or incident.updated_at
    last_observed = incident.last_observed_at or incident.first_failed_at or incident.opened_at
    stored = (
        incident.model_copy(update={"updated_at": ts, "last_observed_at": last_observed})
        if incident.updated_at != ts or incident.last_observed_at != last_observed
        else incident
    )
    if change == "opened":
        connection.execute(
            insert(incidents).values(
                incident_id=stored.incident_id,
                binding_id=stored.binding_id,
                project_id=stored.project_id,
                group_key=stored.group_key,
                opened_at=stored.opened_at,
                status=stored.status,
                updated_at=ts,
                last_observed_at=last_observed,
                previous_id=stored.previous_id,
                acknowledged_at=stored.acknowledged_at,
                acknowledged_by=stored.acknowledged_by,
                value_json=stored.model_dump(mode="json"),
            )
        )
    else:
        update_values: dict[str, object] = dict(
            status=stored.status,
            updated_at=ts,
            last_observed_at=last_observed,
            value_json=stored.model_dump(mode="json"),
        )
        if change == "acknowledged":
            update_values["acknowledged_at"] = stored.acknowledged_at
            update_values["acknowledged_by"] = stored.acknowledged_by
        connection.execute(
            update(incidents)
            .where(incidents.c.incident_id == stored.incident_id)
            .values(**update_values)
        )

    event_command_id = _resolve_event_command_id(connection, stored, command_id)
    if event_command_id:
        append_event(
            connection,
            command_id=event_command_id,
            project_id=stored.project_id,
            aggregate_kind="incident",
            aggregate_id=stored.incident_id,
            aggregate_version=stored.revision,
            event_type="incident." + change,
            schema_version="incident-event-r1",
            payload=stored,
        )

    if change == "opened":
        _record_initial_diagnosis(connection, stored, ts)
        if client is not None and _can_enqueue_autopilot(connection, stored.project_id, event_command_id):
            from modules.operations.autopilot import enqueue_autopilot

            enqueue_autopilot(
                SimpleNamespace(connection=connection),
                client,
                "incident.auto_investigate",
                stored.incident_id,
                event_command_id,
                f"auto-investigate-{stored.incident_id}",
            )

    if change in {"resolved", "closed"}:
        from modules.operations.remediation import sync_remediation_on_recovery_in_uow

        sync_remediation_on_recovery_in_uow(
            SimpleNamespace(connection=connection),
            stored.incident_id,
            change,
            now=ts,
        )

    if change == "regressed" and client is not None:
        rem_status = connection.scalar(
            select(incident_remediation_states.c.status).where(
                incident_remediation_states.c.incident_id == stored.incident_id,
            )
        )
        if rem_status == "waiting_observation":
            from modules.operations.remediation import enqueue_auto_remediation

            enqueue_auto_remediation(
                connection,
                client=client,
                project_id=stored.project_id,
                incident_id=stored.incident_id,
                trigger_key=f"regressed-r{stored.revision}",
                command_id=event_command_id,
                now=ts,
            )

    if change in {"opened", "resolved", "closed"}:
        from modules.operations.notifications import enqueue_incident_notifications

        enqueue_incident_notifications(connection, stored, change, ts)
