"""告警通知入队、静默与冷却策略评估、升级排队及尝试留痕写入。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

from sqlalchemy import exists, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert

from modules.operations.tables import (
    incidents,
    notification_attempts as attempts_table,
    notification_channels as channels,
    notification_outbox as outbox,
    notification_policies,
)
from modules.operations.webhook import sanitize_notification_detail
from packages.contracts.operations.incidents import Incident, NotificationSettings

ALERT_CHANGES = ("opened", "escalated")
ENQUEUEABLE_CHANGES = ("opened", "resolved", "closed", "remediation_stopped")
ACK_SUPPRESS_DETAIL = "故障已人工确认，停止继续投递"
RECOVERED_SUPPRESS_DETAIL = "故障已恢复，停止继续投递过时告警"


def normalize_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def clean_detail(detail: str | None) -> str | None:
    if detail is None:
        return None
    cleaned = sanitize_notification_detail(detail)
    return cleaned or None


def next_attempt_no(connection, notification_id: str) -> int:
    current = connection.scalar(
        select(func.max(attempts_table.c.attempt_no)).where(
            attempts_table.c.notification_id == notification_id
        )
    )
    return int(current or 0) + 1


def insert_attempt(
    connection,
    *,
    notification_id: str,
    kind: str,
    started_at: datetime,
    outcome: str,
    finished_at: datetime | None = None,
    status_code: int | None = None,
    detail: str | None = None,
    external_ref: str | None = None,
    actor_id: str | None = None,
) -> str:
    attempt_id = "natt-" + uuid4().hex
    attempt_no = next_attempt_no(connection, notification_id)
    connection.execute(
        insert(attempts_table).values(
            attempt_id=attempt_id,
            notification_id=notification_id,
            attempt_no=attempt_no,
            kind=kind,
            started_at=started_at,
            finished_at=finished_at,
            outcome=outcome,
            status_code=status_code,
            detail=clean_detail(detail),
            external_ref=external_ref[:256] if external_ref else None,
            actor_id=actor_id,
        )
    )
    return attempt_id


def finish_attempt(
    connection,
    attempt_id: str,
    *,
    finished_at: datetime,
    outcome: str,
    status_code: int | None = None,
    detail: str | None = None,
    external_ref: str | None = None,
) -> None:
    connection.execute(
        update(attempts_table)
        .where(attempts_table.c.attempt_id == attempt_id)
        .values(
            finished_at=finished_at,
            outcome=outcome,
            status_code=status_code,
            detail=clean_detail(detail),
            external_ref=external_ref[:256] if external_ref else None,
        )
    )


def latest_policy_row(connection, binding_id: str) -> dict | None:
    p = notification_policies.c
    row = connection.execute(
        select(notification_policies)
        .where(p.binding_id == binding_id)
        .order_by(p.revision.desc())
        .limit(1)
    ).mappings().first()
    return dict(row) if row is not None else None


def load_policy_by_id(connection, policy_id: str) -> dict | None:
    row = connection.execute(
        select(notification_policies).where(notification_policies.c.policy_id == policy_id)
    ).mappings().first()
    return dict(row) if row is not None else None


def is_incident_acknowledged(connection, incident_id: str, incident_ack_at: datetime | None) -> bool:
    if incident_ack_at is not None:
        return True
    q = outbox.c
    return bool(
        connection.scalar(
            select(
                exists().where(
                    q.incident_id == incident_id,
                    q.change.in_(ALERT_CHANGES),
                    q.acknowledged_at.is_not(None),
                )
            )
        )
    )


def stop_active_alerts_on_recovery(connection, incident_id: str) -> None:
    q = outbox.c
    connection.execute(
        update(outbox)
        .where(
            q.incident_id == incident_id,
            q.change.in_(ALERT_CHANGES),
            q.status == "pending",
        )
        .values(
            status="suppressed",
            suppression_reason="incident_recovered",
            next_attempt_at=None,
            last_detail=RECOVERED_SUPPRESS_DETAIL,
        )
    )
    connection.execute(
        update(outbox)
        .where(
            q.incident_id == incident_id,
            q.change.in_(ALERT_CHANGES),
            q.status.in_(("delivered", "unknown")),
            q.next_attempt_at.is_not(None),
        )
        .values(next_attempt_at=None)
    )


def resolve_enqueue_channels(
    connection,
    project_id: str,
    binding_id: str,
    configured_ids: tuple[str, ...],
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """返回（已启用待投递渠道 ID 列表，已禁用需留痕渠道 ID 列表）。"""
    c = channels.c
    rows = connection.execute(
        select(c.channel_id, c.enabled)
        .where(
            c.project_id == project_id,
            or_(c.binding_id == binding_id, c.binding_id.is_(None)),
        )
        .order_by(c.created_at.asc(), c.channel_id.asc())
    ).mappings().all()
    enabled_map = {row["channel_id"]: bool(row["enabled"]) for row in rows}

    if configured_ids:
        active = tuple(cid for cid in configured_ids if enabled_map.get(cid) is True)
        disabled = tuple(cid for cid in configured_ids if enabled_map.get(cid) is not True)
        return active, disabled

    active = tuple(row["channel_id"] for row in rows if row["enabled"])
    if active:
        return active, ()
    disabled = tuple(row["channel_id"] for row in rows if not row["enabled"])
    return (), disabled


def is_in_cooldown(
    connection,
    *,
    binding_id: str,
    group_key: str,
    incident_id: str,
    now: datetime,
    cooldown_seconds: int,
) -> bool:
    if cooldown_seconds <= 0:
        return False
    q = outbox.c
    last_created = connection.scalar(
        select(func.max(q.created_at))
        .select_from(outbox.join(incidents, q.incident_id == incidents.c.incident_id))
        .where(
            incidents.c.binding_id == binding_id,
            incidents.c.group_key == group_key,
            incidents.c.incident_id != incident_id,
            q.change == "opened",
            q.status != "suppressed",
        )
    )
    return bool(last_created is not None and now < normalize_utc(last_created) + timedelta(seconds=cooldown_seconds))


def enqueue_escalation(
    connection,
    *,
    incident_id: str,
    policy_id: str,
    policy_revision: int,
    channel_id: str,
    backup_id: str,
    now: datetime,
    escalation_reason: str,
    escalated_from_id: str,
) -> str | None:
    inserted_id = connection.scalar(
        insert(outbox)
        .values(
            notification_id="notify-" + uuid4().hex,
            incident_id=incident_id,
            policy_id=policy_id,
            policy_revision=int(policy_revision),
            channel_id=channel_id,
            change="escalated",
            recipient_id=backup_id,
            status="pending",
            created_at=now,
            next_attempt_at=now,
            escalation_reason=escalation_reason,
            escalated_from_id=escalated_from_id,
            reconciliation_status="none",
        )
        .on_conflict_do_nothing(
            index_elements=[outbox.c.incident_id, outbox.c.change, outbox.c.channel_id]
        )
        .returning(outbox.c.notification_id)
    )
    return str(inserted_id) if inserted_id is not None else None


def _evaluate_opened_suppression(
    connection,
    incident: Incident,
    settings: NotificationSettings,
    current_now: datetime,
) -> tuple[str | None, datetime | None, str | None]:
    if settings.silence_until is not None and current_now < normalize_utc(settings.silence_until):
        return (
            "silenced",
            normalize_utc(settings.silence_until),
            "当前处于静默窗口内，本次告警仅留痕不发送",
        )
    if is_in_cooldown(
        connection,
        binding_id=incident.binding_id,
        group_key=incident.group_key,
        incident_id=incident.incident_id,
        now=current_now,
        cooldown_seconds=settings.cooldown_seconds,
    ):
        return (
            "cooldown",
            None,
            "命中同组故障冷却窗口，本次告警仅留痕不发送",
        )
    return None, None, None


def _insert_outbox_row(
    connection,
    *,
    incident_id: str,
    policy_id: str,
    policy_revision: int,
    channel_id: str,
    change: str,
    recipient_id: str,
    status: str,
    created_at: datetime,
    next_attempt_at: datetime | None,
    suppression_reason: str | None,
    silence_until: datetime | None,
    last_detail: str | None,
    message_detail: str | None,
) -> str | None:
    inserted_id = connection.scalar(
        insert(outbox)
        .values(
            notification_id="notify-" + uuid4().hex,
            incident_id=incident_id,
            policy_id=policy_id,
            policy_revision=policy_revision,
            channel_id=channel_id,
            change=change,
            recipient_id=recipient_id,
            status=status,
            created_at=created_at,
            next_attempt_at=next_attempt_at,
            suppression_reason=suppression_reason,
            silence_until=silence_until,
            last_detail=clean_detail(last_detail),
            message_detail=message_detail,
            reconciliation_status="none",
        )
        .on_conflict_do_nothing(
            index_elements=[outbox.c.incident_id, outbox.c.change, outbox.c.channel_id]
        )
        .returning(outbox.c.notification_id)
    )
    return str(inserted_id) if inserted_id is not None else None


def enqueue_incident_notifications(
    connection,
    incident: Incident,
    change: str,
    now: datetime,
    *,
    detail: str | None = None,
) -> tuple[str, ...]:
    """按最新通知策略与渠道状态为故障变更入队通知，同时记录静默、冷却与停用渠道留痕。"""
    if change not in ENQUEUEABLE_CHANGES:
        return ()

    current_now = normalize_utc(now)
    if change == "resolved":
        stop_active_alerts_on_recovery(connection, incident.incident_id)

    policy_row = latest_policy_row(connection, incident.binding_id)
    if policy_row is None:
        return ()

    settings = NotificationSettings.model_validate(policy_row["settings_json"])
    policy_id = str(policy_row["policy_id"])
    policy_revision = int(policy_row["revision"])
    active_channels, disabled_channels = resolve_enqueue_channels(
        connection,
        incident.project_id,
        incident.binding_id,
        settings.channel_ids,
    )
    if not active_channels and not disabled_channels:
        return ()

    suppression_reason: str | None = None
    silence_until: datetime | None = None
    suppress_detail: str | None = None
    message_detail = clean_detail(detail)
    if change == "opened":
        suppression_reason, silence_until, suppress_detail = _evaluate_opened_suppression(
            connection, incident, settings, current_now,
        )

    created_ids: list[str] = []
    for channel_id in active_channels:
        inserted_id = _insert_outbox_row(
            connection,
            incident_id=incident.incident_id,
            policy_id=policy_id,
            policy_revision=policy_revision,
            channel_id=channel_id,
            change=change,
            recipient_id=settings.recipient_id,
            status="suppressed" if suppression_reason is not None else "pending",
            created_at=current_now,
            next_attempt_at=None if suppression_reason is not None else current_now,
            suppression_reason=suppression_reason,
            silence_until=silence_until,
            last_detail=suppress_detail,
            message_detail=message_detail,
        )
        if inserted_id is not None:
            created_ids.append(inserted_id)

    for channel_id in disabled_channels:
        inserted_id = _insert_outbox_row(
            connection,
            incident_id=incident.incident_id,
            policy_id=policy_id,
            policy_revision=policy_revision,
            channel_id=channel_id,
            change=change,
            recipient_id=settings.recipient_id,
            status="suppressed",
            created_at=current_now,
            next_attempt_at=None,
            suppression_reason="channel_disabled",
            silence_until=None,
            last_detail="绑定的通知渠道已停用或不存在，本次通知未投递",
            message_detail=message_detail,
        )
        if inserted_id is not None:
            created_ids.append(inserted_id)

    return tuple(created_ids)
