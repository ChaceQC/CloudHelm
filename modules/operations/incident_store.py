"""同一事务保存故障、同步事件和独立于客户端的通知队列。"""

from datetime import timedelta
from types import SimpleNamespace
from uuid import uuid4

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert

from modules.operations.tables import incidents, notification_outbox, notification_policies
from modules.operations.investigation_report import record_diagnosis
from modules.sync.events import append_event
from packages.contracts.p1.incidents import Incident, NotificationPolicyRevision


def current_policy(connection, binding_id) -> NotificationPolicyRevision | None:
    policy = notification_policies.c
    row = connection.execute(select(notification_policies).where(
        policy.binding_id == binding_id).order_by(policy.revision.desc()).limit(1)).mappings().first()
    if row:
        return NotificationPolicyRevision(policy_id=row["policy_id"], revision=row["revision"],
            command_id=row["command_id"], created_at=row["created_at"], settings=row["settings_json"])


def persist_incident(connection, incident: Incident, change: str, *, command_id=None, client=None):
    now = incident.updated_at
    values = dict(status=incident.status, updated_at=now, value_json=incident.model_dump(mode="json"))
    if change == "opened":
        connection.execute(insert(incidents).values(incident_id=incident.incident_id, binding_id=incident.binding_id,
            project_id=incident.project_id, group_key=incident.group_key, opened_at=incident.opened_at, **values))
    else:
        connection.execute(update(incidents).where(incidents.c.incident_id == incident.incident_id).values(**values))
    append_event(connection, command_id=command_id or incident.command_id, project_id=incident.project_id,
        aggregate_kind="incident", aggregate_id=incident.incident_id, aggregate_version=incident.revision,
        event_type="incident." + change, schema_version="p5-incident-event-r1", payload=incident)
    if change in {"opened", "reopened"}:
        record_diagnosis(connection, incident)
    if change == "opened" and client is not None:
        from modules.workflow.autopilot import enqueue_autopilot

        enqueue_autopilot(
            SimpleNamespace(connection=connection),
            client,
            "incident.auto_investigate",
            incident.incident_id,
            incident.command_id,
            f"auto-investigate-{incident.incident_id}",
        )
    if change not in {"opened", "resolved", "closed"}:
        return
    policy = current_policy(connection, incident.binding_id)
    if not policy:
        return
    settings = policy.settings
    silent = settings.silence_until and now < settings.silence_until
    if change == "opened" and settings.cooldown_seconds:
        queue = notification_outbox.c
        last = connection.scalar(select(func.max(queue.created_at)).select_from(
            notification_outbox.join(incidents)).where(incidents.c.binding_id == incident.binding_id,
            incidents.c.group_key == incident.group_key, queue.change == "opened", queue.status != "suppressed"))
        silent = silent or (last and now < last + timedelta(seconds=settings.cooldown_seconds))
    connection.execute(insert(notification_outbox).values(
        notification_id="notify-" + uuid4().hex, incident_id=incident.incident_id, policy_id=policy.policy_id,
        change=change, recipient_id=settings.recipient_id, status="suppressed" if silent else "pending",
        created_at=now, next_attempt_at=None if silent else now).on_conflict_do_nothing(
            index_elements=[notification_outbox.c.incident_id, notification_outbox.c.change]))
