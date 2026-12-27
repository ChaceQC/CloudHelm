"""告警通知确认与人工核对命令、通知列表视图构建与对外统一入口。"""

from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import select, update

from modules.common.errors import TaskBoundaryError
from modules.identity.grants import user_display_names
from modules.operations.notification_delivery import dispatch_due
from modules.operations.notification_queue import (
    ACK_SUPPRESS_DETAIL,
    ALERT_CHANGES,
    clean_detail,
    enqueue_escalation,
    enqueue_incident_notifications,
    insert_attempt,
    is_incident_acknowledged,
    load_policy_by_id,
    normalize_utc,
)
from modules.operations.tables import (
    incidents,
    notification_attempts as attempts_table,
    notification_channels as channels,
    notification_outbox as outbox,
)
from packages.contracts.operations.incidents import (
    Incident,
    NotificationAttemptView,
    NotificationView,
)

_MAX_ATTEMPTS_LOG_ITEMS = 64
_VALID_MANUAL_RESOLUTIONS = ("confirmed_delivered", "mark_failed", "retry_query")

__all__ = [
    "enqueue_incident_notifications",
    "acknowledge_incident_notifications",
    "reconcile_notification_action",
    "list_incident_notifications",
    "dispatch_due",
]


def _acknowledge_target_outbox(
    connection,
    *,
    incident_id: str,
    notification_id: str,
    actor_id: str,
    current_now: datetime,
) -> None:
    q = outbox.c
    target = connection.execute(
        select(outbox)
        .where(q.notification_id == notification_id, q.incident_id == incident_id)
        .with_for_update()
    ).mappings().one_or_none()
    if target is None:
        raise TaskBoundaryError("notification_not_found", status_code=404)
    if target["status"] != "delivered":
        raise TaskBoundaryError("notification_not_delivered")
    if target["acknowledged_at"] is None or target["next_attempt_at"] is not None:
        connection.execute(
            update(outbox)
            .where(q.notification_id == notification_id)
            .values(
                acknowledged_at=target["acknowledged_at"] or current_now,
                acknowledged_by=target["acknowledged_by"] or actor_id,
                next_attempt_at=None,
            )
        )


def _sync_incident_acknowledged(
    connection,
    incident_row,
    *,
    incident_id: str,
    actor_id: str,
    current_now: datetime,
) -> None:
    existing_ack_at = incident_row["acknowledged_at"]
    existing_ack_by = incident_row["acknowledged_by"]
    parsed_incident = Incident.model_validate(incident_row["value_json"])
    if existing_ack_at is None:
        updated_incident = parsed_incident.model_copy(
            update={"acknowledged_at": current_now, "acknowledged_by": actor_id}
        )
        connection.execute(
            update(incidents)
            .where(incidents.c.incident_id == incident_id)
            .values(
                acknowledged_at=current_now,
                acknowledged_by=actor_id,
                value_json=updated_incident.model_dump(mode="json"),
            )
        )
    elif parsed_incident.acknowledged_at is None:
        updated_incident = parsed_incident.model_copy(
            update={"acknowledged_at": existing_ack_at, "acknowledged_by": existing_ack_by or actor_id}
        )
        connection.execute(
            update(incidents)
            .where(incidents.c.incident_id == incident_id)
            .values(value_json=updated_incident.model_dump(mode="json"))
        )


def _stop_alert_outbox_after_ack(
    connection,
    *,
    incident_id: str,
    actor_id: str,
    current_now: datetime,
    notification_id: str | None,
) -> None:
    """锁定并停止该事故所有 opened/escalated 的后续升级和待重试投递（不影响 resolved/closed）。"""
    q = outbox.c
    alert_rows = connection.execute(
        select(outbox)
        .where(
            q.incident_id == incident_id,
            q.change.in_(ALERT_CHANGES),
            q.status.in_(("delivered", "pending")),
        )
        .with_for_update()
    ).mappings().all()

    for row in alert_rows:
        row_id = row["notification_id"]
        if row["status"] == "delivered":
            if notification_id is None:
                update_values: dict[str, object] = {}
                if row["acknowledged_at"] is None:
                    update_values["acknowledged_at"] = current_now
                    update_values["acknowledged_by"] = actor_id
                if row["next_attempt_at"] is not None:
                    update_values["next_attempt_at"] = None
                if update_values:
                    connection.execute(update(outbox).where(q.notification_id == row_id).values(**update_values))
            elif row["next_attempt_at"] is not None:
                connection.execute(
                    update(outbox).where(q.notification_id == row_id).values(next_attempt_at=None)
                )
        elif row["status"] == "pending":
            connection.execute(
                update(outbox)
                .where(q.notification_id == row_id)
                .values(
                    status="suppressed",
                    suppression_reason="incident_acknowledged",
                    next_attempt_at=None,
                    last_detail=ACK_SUPPRESS_DETAIL,
                )
            )


def acknowledge_incident_notifications(
    connection,
    *,
    incident_id: str,
    actor_id: str,
    now: datetime,
    notification_id: str | None = None,
) -> None:
    """确认故障或指定已送达通知，并停止该故障后续告警升级与重发，绝不修改故障业务状态。"""
    current_now = normalize_utc(now)
    incident_row = connection.execute(
        select(incidents)
        .where(incidents.c.incident_id == incident_id)
        .with_for_update()
    ).mappings().one_or_none()
    if incident_row is None:
        raise TaskBoundaryError("incident_not_found", status_code=404)

    if notification_id is not None:
        _acknowledge_target_outbox(
            connection,
            incident_id=incident_id,
            notification_id=notification_id,
            actor_id=actor_id,
            current_now=current_now,
        )
    _sync_incident_acknowledged(
        connection,
        incident_row,
        incident_id=incident_id,
        actor_id=actor_id,
        current_now=current_now,
    )
    _stop_alert_outbox_after_ack(
        connection,
        incident_id=incident_id,
        actor_id=actor_id,
        current_now=current_now,
        notification_id=notification_id,
    )


def _apply_manual_resolution(
    connection,
    row,
    *,
    incident_id: str,
    resolution: str,
    safe_note: str | None,
    actor_id: str,
    current_now: datetime,
    policy_settings: dict,
    should_track_alert: bool,
) -> None:
    notification_id = row["notification_id"]
    outcome_map = {
        "confirmed_delivered": "manual_confirmed",
        "mark_failed": "manual_failed",
        "retry_query": "unknown",
    }
    insert_attempt(
        connection,
        notification_id=notification_id,
        kind="manual_resolve",
        started_at=current_now,
        finished_at=current_now,
        outcome=outcome_map[resolution],
        status_code=row["last_status_code"],
        detail=safe_note or resolution,
        external_ref=row["channel_message_ref"],
        actor_id=actor_id,
    )
    q = outbox.c
    if resolution == "confirmed_delivered":
        ack_seconds = int(policy_settings.get("ack_seconds", 0))
        next_attempt = (
            current_now + timedelta(seconds=ack_seconds)
            if (should_track_alert and ack_seconds > 0)
            else None
        )
        connection.execute(
            update(outbox)
            .where(q.notification_id == notification_id)
            .values(
                status="delivered",
                delivered_at=current_now,
                next_attempt_at=next_attempt,
                reconciliation_status="manual_confirmed",
                manual_resolved_by=actor_id,
                manual_resolved_at=current_now,
                manual_resolution_note=safe_note,
                last_detail=clean_detail(safe_note or "人工确认已送达"),
            )
        )
        return

    if resolution == "mark_failed":
        connection.execute(
            update(outbox)
            .where(q.notification_id == notification_id)
            .values(
                status="failed",
                next_attempt_at=None,
                reconciliation_status="manual_failed",
                manual_resolved_by=actor_id,
                manual_resolved_at=current_now,
                manual_resolution_note=safe_note,
                last_detail=clean_detail(safe_note or "人工确认发送失败"),
            )
        )
        backup_id = policy_settings.get("backup_id")
        if should_track_alert and isinstance(backup_id, str) and backup_id:
            enqueue_escalation(
                connection,
                incident_id=incident_id,
                policy_id=row["policy_id"],
                policy_revision=int(row["policy_revision"]),
                channel_id=row["channel_id"],
                backup_id=backup_id,
                now=current_now,
                escalation_reason="manual_failed",
                escalated_from_id=notification_id,
            )
        return

    connection.execute(
        update(outbox)
        .where(q.notification_id == notification_id)
        .values(
            reconciliation_status="query_pending",
            next_attempt_at=current_now,
            manual_resolved_by=actor_id,
            manual_resolved_at=current_now,
            manual_resolution_note=safe_note,
            last_detail=clean_detail(safe_note or "已触发重新回查送达状态"),
        )
    )


def reconcile_notification_action(
    connection,
    *,
    project_id: str,
    incident_id: str,
    notification_id: str,
    resolution: str,
    note: str | None,
    actor_id: str,
    now: datetime,
) -> None:
    """对结果不明（unknown）的通知执行人工核对：确认已送达、标为失败并按需升级，或触发重新回查。"""
    if resolution not in _VALID_MANUAL_RESOLUTIONS:
        raise TaskBoundaryError("notification_resolution_invalid", status_code=422)

    current_now = normalize_utc(now)
    incident_row = connection.execute(
        select(incidents)
        .where(incidents.c.incident_id == incident_id, incidents.c.project_id == project_id)
        .with_for_update()
    ).mappings().one_or_none()
    if incident_row is None:
        raise TaskBoundaryError("incident_not_found", status_code=404)

    q = outbox.c
    row = connection.execute(
        select(outbox)
        .where(q.notification_id == notification_id, q.incident_id == incident_id)
        .with_for_update()
    ).mappings().one_or_none()
    if row is None:
        raise TaskBoundaryError("notification_not_found", status_code=404)
    if row["status"] != "unknown":
        raise TaskBoundaryError("notification_not_unknown")

    policy_row = load_policy_by_id(connection, row["policy_id"])
    policy_settings = policy_row["settings_json"] if policy_row is not None else {}
    incident_recovered = incident_row["status"] in ("resolved", "closed")
    incident_acknowledged = is_incident_acknowledged(connection, incident_id, incident_row["acknowledged_at"])
    should_track_alert = row["change"] == "opened" and not incident_recovered and not incident_acknowledged

    _apply_manual_resolution(
        connection,
        row,
        incident_id=incident_id,
        resolution=resolution,
        safe_note=clean_detail(note),
        actor_id=actor_id,
        current_now=current_now,
        policy_settings=policy_settings,
        should_track_alert=should_track_alert,
    )


def _load_attempts_by_notification(
    connection,
    notification_ids: list[str],
) -> dict[str, list[NotificationAttemptView]]:
    a = attempts_table.c
    attempt_rows = connection.execute(
        select(attempts_table)
        .where(a.notification_id.in_(notification_ids))
        .order_by(a.notification_id.asc(), a.attempt_no.asc())
    ).mappings().all()

    attempts_by_notification: dict[str, list[NotificationAttemptView]] = {}
    for item in attempt_rows:
        attempts_by_notification.setdefault(item["notification_id"], []).append(
            NotificationAttemptView(
                attempt_id=item["attempt_id"],
                attempt_no=int(item["attempt_no"]),
                kind=item["kind"],
                started_at=item["started_at"],
                finished_at=item["finished_at"],
                outcome=item["outcome"],
                status_code=int(item["status_code"]) if item["status_code"] is not None else None,
                detail=item["detail"],
                external_ref=item["external_ref"],
                actor_id=item["actor_id"],
            )
        )
    return attempts_by_notification


def _build_notification_view(
    row,
    names: dict[str, str],
    row_attempts: list[NotificationAttemptView],
) -> NotificationView:
    if len(row_attempts) > _MAX_ATTEMPTS_LOG_ITEMS:
        row_attempts = row_attempts[-_MAX_ATTEMPTS_LOG_ITEMS:]
    return NotificationView(
        notification_id=row["notification_id"],
        channel_id=row["channel_id"],
        policy_id=row["policy_id"],
        policy_revision=int(row["policy_revision"]),
        channel_name=row["channel_name"],
        recipient_id=row["recipient_id"],
        recipient_display_name=names.get(row["recipient_id"]),
        change=row["change"],
        status=row["status"],
        suppression_reason=row["suppression_reason"],
        silence_until=row["silence_until"],
        created_at=row["created_at"],
        delivered_at=row["delivered_at"],
        acknowledged_at=row["acknowledged_at"],
        acknowledged_by=row["acknowledged_by"],
        acknowledged_by_display_name=(
            names.get(row["acknowledged_by"]) if row["acknowledged_by"] else None
        ),
        attempts=int(row["attempts"]),
        next_attempt_at=row["next_attempt_at"],
        last_attempt_at=row["last_attempt_at"],
        last_status_code=int(row["last_status_code"]) if row["last_status_code"] is not None else None,
        last_detail=row["last_detail"],
        message_detail=row["message_detail"],
        escalated_from_id=row["escalated_from_id"],
        escalation_reason=row["escalation_reason"],
        reconciliation_status=row["reconciliation_status"],
        manual_resolved_by=row["manual_resolved_by"],
        manual_resolved_at=row["manual_resolved_at"],
        manual_resolution_note=row["manual_resolution_note"],
        attempts_log=tuple(row_attempts),
    )


def list_incident_notifications(
    connection,
    incident_id: str,
    *,
    users: dict[str, str] | None = None,
) -> tuple[NotificationView, ...]:
    """查询故障下的全部通知记录，并附带渠道名称、用户展示名和尝试留痕日志。"""
    q = outbox.c
    rows = connection.execute(
        select(outbox, channels.c.name.label("channel_name"))
        .select_from(outbox.outerjoin(channels, channels.c.channel_id == q.channel_id))
        .where(q.incident_id == incident_id)
        .order_by(q.created_at.asc(), q.notification_id.asc())
    ).mappings().all()
    if not rows:
        return ()

    notification_ids = [row["notification_id"] for row in rows]
    attempts_by_notification = _load_attempts_by_notification(connection, notification_ids)
    names = users
    if names is None:
        names = user_display_names(
            connection,
            (
                *(row["recipient_id"] for row in rows),
                *(row["acknowledged_by"] for row in rows),
            ),
        )
    return tuple(
        _build_notification_view(row, names, attempts_by_notification.get(row["notification_id"], []))
        for row in rows
    )
