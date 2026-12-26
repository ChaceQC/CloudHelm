"""在同一事务内保存故障、同步事件、诊断报告以及按通知渠道拆分的独立通知队列。"""

from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace
from uuid import uuid4

from sqlalchemy import func, or_, select, update
from sqlalchemy.dialects.postgresql import insert

from database.commands import commands, get_by_id
from modules.delivery.deployment_tables import (
    deployment_plans,
    environment_bindings,
    environment_revisions,
)
from modules.operations.investigation_report import record_diagnosis
from modules.operations.tables import (
    incidents,
    notification_channels,
    notification_outbox,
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


def persist_incident(connection, incident: Incident, change: str, *, command_id=None, client=None):
    now = incident.updated_at
    values = dict(status=incident.status, updated_at=now, value_json=incident.model_dump(mode="json"))
    if change == "opened":
        connection.execute(
            insert(incidents).values(
                incident_id=incident.incident_id,
                binding_id=incident.binding_id,
                project_id=incident.project_id,
                group_key=incident.group_key,
                opened_at=incident.opened_at,
                **values,
            )
        )
    else:
        connection.execute(update(incidents).where(incidents.c.incident_id == incident.incident_id).values(**values))

    event_command_id = _resolve_event_command_id(connection, incident, command_id)
    if event_command_id:
        append_event(
            connection,
            command_id=event_command_id,
            project_id=incident.project_id,
            aggregate_kind="incident",
            aggregate_id=incident.incident_id,
            aggregate_version=incident.revision,
            event_type="incident." + change,
            schema_version="incident-event-r1",
            payload=incident,
        )

    if change in {"opened", "reopened"}:
        record_diagnosis(connection, incident)

    if change == "opened" and client is not None and _can_enqueue_autopilot(
        connection, incident.project_id, event_command_id
    ):
        from modules.operations.autopilot import enqueue_autopilot

        enqueue_autopilot(
            SimpleNamespace(connection=connection),
            client,
            "incident.auto_investigate",
            incident.incident_id,
            event_command_id,
            f"auto-investigate-{incident.incident_id}",
        )

    if change not in {"opened", "resolved", "closed"}:
        return
    policy = current_policy(connection, incident.binding_id)
    if not policy:
        return
    settings = policy.settings
    target_channels = resolve_target_channel_ids(
        connection,
        incident.project_id,
        incident.binding_id,
        settings.channel_ids,
    )
    if not target_channels:
        return

    silent = bool(settings.silence_until and now < settings.silence_until)
    if change == "opened" and settings.cooldown_seconds:
        queue = notification_outbox.c
        last = connection.scalar(
            select(func.max(queue.created_at))
            .select_from(notification_outbox.join(incidents))
            .where(
                incidents.c.binding_id == incident.binding_id,
                incidents.c.group_key == incident.group_key,
                queue.change == "opened",
                queue.status != "suppressed",
            )
        )
        silent = silent or bool(last and now < last + timedelta(seconds=settings.cooldown_seconds))

    for channel_id in target_channels:
        connection.execute(
            insert(notification_outbox)
            .values(
                notification_id="notify-" + uuid4().hex,
                incident_id=incident.incident_id,
                policy_id=policy.policy_id,
                channel_id=channel_id,
                change=change,
                recipient_id=settings.recipient_id,
                status="suppressed" if silent else "pending",
                created_at=now,
                next_attempt_at=None if silent else now,
            )
            .on_conflict_do_nothing(
                index_elements=[
                    notification_outbox.c.incident_id,
                    notification_outbox.c.change,
                    notification_outbox.c.channel_id,
                ]
            )
        )
