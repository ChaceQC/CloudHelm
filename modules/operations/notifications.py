"""按通知策略与可配置通知渠道执行故障告警入队、尝试留痕、送达回查、人工核对与升级管理。"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from sqlalchemy import exists, func, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.engine import Engine

from database.readiness import assert_schema_ready
from database.uow import UnitOfWork
from modules.collaboration.errors import TaskBoundaryError
from modules.identity.grants import user_display_names
from modules.operations.tables import (
    incidents,
    notification_attempts as attempts_table,
    notification_channel_secret_payloads as secret_payloads,
    notification_channels as channels,
    notification_outbox as outbox,
    notification_policies,
)
from modules.operations.webhook import (
    DeliveryOutcome,
    DeliveryQueryOutcome,
    HttpTransport,
    NotificationChannelRuntime,
    NotificationMessage,
    channel_runtime_from_row,
    decrypt_channel_secret,
    deliver_notification,
    query_notification_delivery,
    sanitize_notification_detail,
)
from packages.contracts.operations.incidents import (
    Incident,
    NotificationAttemptView,
    NotificationSettings,
    NotificationView,
)

_ALERT_CHANGES = ("opened", "escalated")
_ENQUEUEABLE_CHANGES = ("opened", "resolved", "closed", "remediation_stopped")
_VALID_MANUAL_RESOLUTIONS = ("confirmed_delivered", "mark_failed", "retry_query")
_MAX_ATTEMPTS_LOG_ITEMS = 64
_ACK_SUPPRESS_DETAIL = "故障已人工确认，停止继续投递"
_RECOVERED_SUPPRESS_DETAIL = "故障已恢复，停止继续投递过时告警"

_ack = outbox.alias("ack")
_confirmed_via_outbox = exists().where(
    _ack.c.incident_id == outbox.c.incident_id,
    _ack.c.change.in_(_ALERT_CHANGES),
    _ack.c.acknowledged_at.is_not(None),
)
_incident_recovered_expr = incidents.c.status.in_(("resolved", "closed"))
_incident_acknowledged_expr = incidents.c.acknowledged_at.is_not(None) | _confirmed_via_outbox
_stop_alert_expr = outbox.c.change.in_(_ALERT_CHANGES) & (_incident_recovered_expr | _incident_acknowledged_expr)

_notices = (
    select(
        outbox,
        notification_policies.c.settings_json,
        incidents.c.project_id,
        incidents.c.binding_id,
        incidents.c.status.label("incident_status"),
        incidents.c.acknowledged_at.label("incident_acknowledged_at"),
        incidents.c.value_json.label("incident_json"),
        channels.c.name.label("channel_name"),
        channels.c.channel_type.label("channel_type"),
        channels.c.config_json.label("channel_config"),
        channels.c.secret_sha256.label("channel_secret_sha256"),
        channels.c.enabled.label("channel_enabled"),
        channels.c.binding_id.label("channel_binding_id"),
        _incident_recovered_expr.label("incident_recovered"),
        _incident_acknowledged_expr.label("incident_acknowledged"),
        _stop_alert_expr.label("stop_alert"),
        func.statement_timestamp().label("now"),
    )
    .select_from(
        outbox.join(incidents)
        .join(notification_policies)
        .outerjoin(channels, channels.c.channel_id == outbox.c.channel_id)
    )
)


def _normalize_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _clean_detail(detail: str | None) -> str | None:
    if detail is None:
        return None
    cleaned = sanitize_notification_detail(detail)
    return cleaned or None


def _can_update_suppression_reason(connection) -> bool:
    return bool(
        connection.scalar(
            text(
                "SELECT has_column_privilege(current_user, "
                "'cloudhelm.notification_outbox', 'suppression_reason', 'UPDATE')"
            )
        )
    )


def _next_attempt_no(connection, notification_id: str) -> int:
    current = connection.scalar(
        select(func.max(attempts_table.c.attempt_no)).where(
            attempts_table.c.notification_id == notification_id
        )
    )
    return int(current or 0) + 1


def _insert_attempt(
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
    attempt_no = _next_attempt_no(connection, notification_id)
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
            detail=_clean_detail(detail),
            external_ref=external_ref[:256] if external_ref else None,
            actor_id=actor_id,
        )
    )
    return attempt_id


def _finish_attempt(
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
            detail=_clean_detail(detail),
            external_ref=external_ref[:256] if external_ref else None,
        )
    )


def _latest_policy_row(connection, binding_id: str) -> dict | None:
    p = notification_policies.c
    row = connection.execute(
        select(notification_policies)
        .where(p.binding_id == binding_id)
        .order_by(p.revision.desc())
        .limit(1)
    ).mappings().first()
    return dict(row) if row is not None else None


def _load_policy_by_id(connection, policy_id: str) -> dict | None:
    row = connection.execute(
        select(notification_policies).where(notification_policies.c.policy_id == policy_id)
    ).mappings().first()
    return dict(row) if row is not None else None


def _is_incident_acknowledged(connection, incident_id: str, incident_ack_at: datetime | None) -> bool:
    if incident_ack_at is not None:
        return True
    q = outbox.c
    return bool(
        connection.scalar(
            select(
                exists().where(
                    q.incident_id == incident_id,
                    q.change.in_(_ALERT_CHANGES),
                    q.acknowledged_at.is_not(None),
                )
            )
        )
    )


def _stop_active_alerts_on_recovery(connection, incident_id: str) -> None:
    q = outbox.c
    pending_values: dict[str, object] = {
        "status": "suppressed",
        "next_attempt_at": None,
        "last_detail": _RECOVERED_SUPPRESS_DETAIL,
    }
    if _can_update_suppression_reason(connection):
        pending_values["suppression_reason"] = "incident_recovered"
    connection.execute(
        update(outbox)
        .where(
            q.incident_id == incident_id,
            q.change.in_(_ALERT_CHANGES),
            q.status == "pending",
        )
        .values(**pending_values)
    )
    connection.execute(
        update(outbox)
        .where(
            q.incident_id == incident_id,
            q.change.in_(_ALERT_CHANGES),
            q.status.in_(("delivered", "unknown")),
            q.next_attempt_at.is_not(None),
        )
        .values(next_attempt_at=None)
    )


def _resolve_enqueue_channels(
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


def _is_in_cooldown(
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
            or_(q.status != "suppressed", q.suppression_reason.is_(None)),
        )
    )
    return bool(last_created is not None and now < _normalize_utc(last_created) + timedelta(seconds=cooldown_seconds))


def _enqueue_escalation(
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


def enqueue_incident_notifications(
    connection,
    incident: Incident,
    change: str,
    now: datetime,
    *,
    detail: str | None = None,
) -> tuple[str, ...]:
    """按最新通知策略与渠道状态为故障变更入队通知，同时记录静默、冷却与停用渠道留痕。"""
    if change not in _ENQUEUEABLE_CHANGES:
        return ()

    current_now = _normalize_utc(now)
    if change == "resolved":
        _stop_active_alerts_on_recovery(connection, incident.incident_id)

    policy_row = _latest_policy_row(connection, incident.binding_id)
    if policy_row is None:
        return ()

    settings = NotificationSettings.model_validate(policy_row["settings_json"])
    policy_id = str(policy_row["policy_id"])
    policy_revision = int(policy_row["revision"])
    active_channels, disabled_channels = _resolve_enqueue_channels(
        connection,
        incident.project_id,
        incident.binding_id,
        settings.channel_ids,
    )
    if not active_channels and not disabled_channels:
        return ()

    suppression_reason: str | None = None
    silence_until: datetime | None = None
    default_detail = _clean_detail(detail)

    if change == "opened":
        if settings.silence_until is not None and current_now < _normalize_utc(settings.silence_until):
            suppression_reason = "silenced"
            silence_until = _normalize_utc(settings.silence_until)
            if default_detail is None:
                default_detail = "当前处于静默窗口内，本次告警仅留痕不发送"
        elif _is_in_cooldown(
            connection,
            binding_id=incident.binding_id,
            group_key=incident.group_key,
            incident_id=incident.incident_id,
            now=current_now,
            cooldown_seconds=settings.cooldown_seconds,
        ):
            suppression_reason = "cooldown"
            if default_detail is None:
                default_detail = "命中同组故障冷却窗口，本次告警仅留痕不发送"

    created_ids: list[str] = []

    def _insert_outbox_row(
        channel_id: str,
        *,
        status: str,
        next_attempt_at: datetime | None,
        row_suppression_reason: str | None,
        row_silence_until: datetime | None,
        row_detail: str | None,
    ) -> None:
        inserted_id = connection.scalar(
            insert(outbox)
            .values(
                notification_id="notify-" + uuid4().hex,
                incident_id=incident.incident_id,
                policy_id=policy_id,
                policy_revision=policy_revision,
                channel_id=channel_id,
                change=change,
                recipient_id=settings.recipient_id,
                status=status,
                created_at=current_now,
                next_attempt_at=next_attempt_at,
                suppression_reason=row_suppression_reason,
                silence_until=row_silence_until,
                last_detail=_clean_detail(row_detail),
                reconciliation_status="none",
            )
            .on_conflict_do_nothing(
                index_elements=[outbox.c.incident_id, outbox.c.change, outbox.c.channel_id]
            )
            .returning(outbox.c.notification_id)
        )
        if inserted_id is not None:
            created_ids.append(str(inserted_id))

    for channel_id in active_channels:
        if suppression_reason is not None:
            _insert_outbox_row(
                channel_id,
                status="suppressed",
                next_attempt_at=None,
                row_suppression_reason=suppression_reason,
                row_silence_until=silence_until,
                row_detail=default_detail,
            )
        else:
            _insert_outbox_row(
                channel_id,
                status="pending",
                next_attempt_at=current_now,
                row_suppression_reason=None,
                row_silence_until=None,
                row_detail=default_detail,
            )

    for channel_id in disabled_channels:
        _insert_outbox_row(
            channel_id,
            status="suppressed",
            next_attempt_at=None,
            row_suppression_reason="channel_disabled",
            row_silence_until=None,
            row_detail=_clean_detail(detail) or "绑定的通知渠道已停用或不存在，本次通知未投递",
        )

    return tuple(created_ids)


def acknowledge_incident_notifications(
    connection,
    *,
    incident_id: str,
    actor_id: str,
    now: datetime,
    notification_id: str | None = None,
) -> None:
    """确认故障或指定已送达通知，并停止该故障后续告警升级与重发，绝不修改故障业务状态。"""
    current_now = _normalize_utc(now)
    incident_row = connection.execute(
        select(incidents)
        .where(incidents.c.incident_id == incident_id)
        .with_for_update()
    ).mappings().one_or_none()
    if incident_row is None:
        raise TaskBoundaryError("incident_not_found", status_code=404)

    q = outbox.c
    if notification_id is not None:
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

    # 锁定并停止该事故所有 opened/escalated 的后续升级和待重试投递（不影响 resolved/closed）。
    alert_rows = connection.execute(
        select(outbox)
        .where(
            q.incident_id == incident_id,
            q.change.in_(_ALERT_CHANGES),
            q.status.in_(("delivered", "pending")),
        )
        .with_for_update()
    ).mappings().all()

    can_set_reason = _can_update_suppression_reason(connection)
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
            suppress_values: dict[str, object] = {
                "status": "suppressed",
                "next_attempt_at": None,
                "last_detail": _ACK_SUPPRESS_DETAIL,
            }
            if can_set_reason:
                suppress_values["suppression_reason"] = "incident_acknowledged"
            connection.execute(update(outbox).where(q.notification_id == row_id).values(**suppress_values))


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

    current_now = _normalize_utc(now)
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

    safe_note = _clean_detail(note)
    policy_row = _load_policy_by_id(connection, row["policy_id"])
    policy_settings = policy_row["settings_json"] if policy_row is not None else {}

    incident_recovered = incident_row["status"] in ("resolved", "closed")
    incident_acknowledged = _is_incident_acknowledged(connection, incident_id, incident_row["acknowledged_at"])
    should_track_alert = row["change"] == "opened" and not incident_recovered and not incident_acknowledged

    if resolution == "confirmed_delivered":
        _insert_attempt(
            connection,
            notification_id=notification_id,
            kind="manual_resolve",
            started_at=current_now,
            finished_at=current_now,
            outcome="manual_confirmed",
            status_code=row["last_status_code"],
            detail=safe_note or resolution,
            external_ref=row["channel_message_ref"],
            actor_id=actor_id,
        )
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
                last_detail=_clean_detail(safe_note or "人工确认已送达"),
            )
        )
        return

    if resolution == "mark_failed":
        _insert_attempt(
            connection,
            notification_id=notification_id,
            kind="manual_resolve",
            started_at=current_now,
            finished_at=current_now,
            outcome="manual_failed",
            status_code=row["last_status_code"],
            detail=safe_note or resolution,
            external_ref=row["channel_message_ref"],
            actor_id=actor_id,
        )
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
                last_detail=_clean_detail(safe_note or "人工确认发送失败"),
            )
        )
        backup_id = policy_settings.get("backup_id")
        if should_track_alert and isinstance(backup_id, str) and backup_id:
            _enqueue_escalation(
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

    # resolution == "retry_query"
    _insert_attempt(
        connection,
        notification_id=notification_id,
        kind="manual_resolve",
        started_at=current_now,
        finished_at=current_now,
        outcome="unknown",
        status_code=row["last_status_code"],
        detail=safe_note or resolution,
        external_ref=row["channel_message_ref"],
        actor_id=actor_id,
    )
    connection.execute(
        update(outbox)
        .where(q.notification_id == notification_id)
        .values(
            reconciliation_status="query_pending",
            next_attempt_at=current_now,
            manual_resolved_by=actor_id,
            manual_resolved_at=current_now,
            manual_resolution_note=safe_note,
            last_detail=_clean_detail(safe_note or "已触发重新回查送达状态"),
        )
    )


def _infer_suppression_reason(row: dict) -> str | None:
    if row["suppression_reason"] is not None:
        return row["suppression_reason"]
    if row["status"] != "suppressed":
        return None
    detail = row.get("last_detail") or ""
    if detail == _ACK_SUPPRESS_DETAIL:
        return "incident_acknowledged"
    if detail == _RECOVERED_SUPPRESS_DETAIL:
        return "incident_recovered"
    return None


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

    names = users
    if names is None:
        names = user_display_names(
            connection,
            (
                *(row["recipient_id"] for row in rows),
                *(row["acknowledged_by"] for row in rows),
            ),
        )

    views: list[NotificationView] = []
    for row in rows:
        row_attempts = attempts_by_notification.get(row["notification_id"], [])
        if len(row_attempts) > _MAX_ATTEMPTS_LOG_ITEMS:
            row_attempts = row_attempts[-_MAX_ATTEMPTS_LOG_ITEMS:]
        views.append(
            NotificationView(
                notification_id=row["notification_id"],
                channel_id=row["channel_id"],
                policy_id=row["policy_id"],
                policy_revision=int(row["policy_revision"]),
                channel_name=row["channel_name"],
                recipient_id=row["recipient_id"],
                recipient_display_name=names.get(row["recipient_id"]),
                change=row["change"],
                status=row["status"],
                suppression_reason=_infer_suppression_reason(dict(row)),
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
                escalated_from_id=row["escalated_from_id"],
                escalation_reason=row["escalation_reason"],
                reconciliation_status=row["reconciliation_status"],
                manual_resolved_by=row["manual_resolved_by"],
                manual_resolved_at=row["manual_resolved_at"],
                manual_resolution_note=row["manual_resolution_note"],
                attempts_log=tuple(row_attempts),
            )
        )
    return tuple(views)


def _load_channel_secret(connection, row) -> str | None:
    if not row.channel_secret_sha256:
        return None
    ciphertext = connection.scalar(
        select(secret_payloads.c.ciphertext).where(secret_payloads.c.channel_id == row.channel_id)
    )
    if ciphertext is None:
        raise TaskBoundaryError("notification_channel_secret_missing")
    return decrypt_channel_secret(row.project_id, row.channel_id, row.channel_type, ciphertext)


def _build_runtime(row, *, secret: str | None) -> NotificationChannelRuntime:
    channel_row = {
        "channel_id": row.channel_id,
        "project_id": row.project_id,
        "binding_id": row.channel_binding_id,
        "name": row.channel_name,
        "channel_type": row.channel_type,
        "config_json": row.channel_config or {},
    }
    return channel_runtime_from_row(channel_row, secret=secret)


def _build_message(row) -> NotificationMessage:
    incident = row.incident_json or {}
    # 仅在首次发送时附带入队阶段写入的停止原因，避免重试时把上次网络错误误当作处置摘要。
    detail = row.last_detail if (row.change == "remediation_stopped" and int(row.attempts) == 0) else None
    return NotificationMessage(
        notification_id=row.notification_id,
        project_id=row.project_id,
        binding_id=row.binding_id,
        environment_id=incident.get("environment_id", ""),
        incident_id=row.incident_id,
        recipient_id=row.recipient_id,
        severity=incident.get("severity", "critical"),
        change=row.change,
        impact=incident.get("impact", ""),
        source=incident.get("source", ""),
        reason=incident.get("reason", ""),
        affected_services=tuple(incident.get("affected_services") or ()),
        detail=detail,
    )


def _handle_delivered_due(connection, row, current_time: datetime) -> None:
    policy = row.settings_json
    ack_deadline = _normalize_utc(row.delivered_at or row.created_at) + timedelta(seconds=int(policy["ack_seconds"]))
    should_escalate = row.change == "opened" and not row.stop_alert
    next_attempt = ack_deadline if (should_escalate and current_time < ack_deadline) else None

    connection.execute(
        update(outbox)
        .where(outbox.c.notification_id == row.notification_id)
        .values(next_attempt_at=next_attempt)
    )
    if should_escalate and current_time >= ack_deadline:
        _enqueue_escalation(
            connection,
            incident_id=row.incident_id,
            policy_id=row.policy_id,
            policy_revision=int(row.policy_revision),
            channel_id=row.channel_id,
            backup_id=policy["backup_id"],
            now=current_time,
            escalation_reason="ack_timeout",
            escalated_from_id=row.notification_id,
        )


def _prepare_query_due(
    connection,
    row,
    current_time: datetime,
) -> tuple[str | None, NotificationChannelRuntime | None]:
    q = outbox.c
    if row.reconciliation_status not in ("query_pending", "none"):
        connection.execute(
            update(outbox).where(q.notification_id == row.notification_id).values(next_attempt_at=None)
        )
        return None, None

    if row.stop_alert:
        stop_detail = _RECOVERED_SUPPRESS_DETAIL if row.incident_recovered else _ACK_SUPPRESS_DETAIL
        connection.execute(
            update(outbox)
            .where(q.notification_id == row.notification_id)
            .values(next_attempt_at=None, last_detail=stop_detail)
        )
        return None, None

    if row.channel_type is None or not row.channel_enabled:
        detail = "通知渠道已停用或不存在，无法自动回查送达状态，请人工核对"
        _insert_attempt(
            connection,
            notification_id=row.notification_id,
            kind="query",
            started_at=current_time,
            finished_at=current_time,
            outcome="unknown",
            detail=detail,
            external_ref=row.channel_message_ref,
        )
        connection.execute(
            update(outbox)
            .where(q.notification_id == row.notification_id)
            .values(
                status="unknown",
                reconciliation_status="manual_required",
                next_attempt_at=None,
                last_attempt_at=current_time,
                last_detail=detail,
            )
        )
        return None, None

    try:
        secret = _load_channel_secret(connection, row)
    except TaskBoundaryError as error:
        detail = f"读取渠道密钥失败（{error.code}），无法自动回查送达状态"
        _insert_attempt(
            connection,
            notification_id=row.notification_id,
            kind="query",
            started_at=current_time,
            finished_at=current_time,
            outcome="unknown",
            detail=detail,
            external_ref=row.channel_message_ref,
        )
        connection.execute(
            update(outbox)
            .where(q.notification_id == row.notification_id)
            .values(
                status="unknown",
                reconciliation_status="manual_required",
                next_attempt_at=None,
                last_attempt_at=current_time,
                last_detail=detail,
            )
        )
        return None, None

    attempt_id = _insert_attempt(
        connection,
        notification_id=row.notification_id,
        kind="query",
        started_at=current_time,
        outcome="in_progress",
        external_ref=row.channel_message_ref,
    )
    retry_seconds = int(row.settings_json["retry_seconds"])
    connection.execute(
        update(outbox)
        .where(q.notification_id == row.notification_id)
        .values(
            last_attempt_at=current_time,
            next_attempt_at=current_time + timedelta(seconds=retry_seconds),
        )
    )
    return attempt_id, _build_runtime(row, secret=secret)


def _apply_query_result(
    connection,
    row,
    *,
    attempt_id: str,
    query_outcome: DeliveryQueryOutcome,
    finish_time: datetime,
    max_retries: int,
) -> None:
    q = outbox.c
    policy = row.settings_json
    ref = query_outcome.external_ref or row.channel_message_ref
    safe_detail = _clean_detail(query_outcome.detail)

    # 若回查期间已有管理员人工核对改写了终态，仅补全本次查询日志，不倒退覆盖人工结论。
    if row.status != "unknown":
        _finish_attempt(
            connection,
            attempt_id,
            finished_at=finish_time,
            outcome="delivered" if query_outcome.state == "delivered" else "unknown",
            status_code=query_outcome.status_code,
            detail=safe_detail,
            external_ref=ref,
        )
        return

    if query_outcome.state == "delivered":
        _finish_attempt(
            connection,
            attempt_id,
            finished_at=finish_time,
            outcome="delivered",
            status_code=query_outcome.status_code,
            detail=safe_detail or "回查确认接收端已收到该通知",
            external_ref=ref,
        )
        ack_deadline = finish_time + timedelta(seconds=int(policy["ack_seconds"]))
        should_escalate = row.change == "opened" and not row.stop_alert
        next_attempt = ack_deadline if (should_escalate and finish_time < ack_deadline) else None
        connection.execute(
            update(outbox)
            .where(q.notification_id == row.notification_id)
            .values(
                status="delivered",
                delivered_at=finish_time,
                next_attempt_at=next_attempt,
                reconciliation_status="none",
                last_attempt_at=finish_time,
                last_status_code=query_outcome.status_code,
                last_detail=safe_detail or "回查确认接收端已收到该通知",
                channel_message_ref=ref,
            )
        )
        if should_escalate and finish_time >= ack_deadline:
            _enqueue_escalation(
                connection,
                incident_id=row.incident_id,
                policy_id=row.policy_id,
                policy_revision=int(row.policy_revision),
                channel_id=row.channel_id,
                backup_id=policy["backup_id"],
                now=finish_time,
                escalation_reason="ack_timeout",
                escalated_from_id=row.notification_id,
            )
        return

    if query_outcome.state == "not_found":
        if row.stop_alert:
            reason = "incident_recovered" if row.incident_recovered else "incident_acknowledged"
            detail = safe_detail or "回查确认对端未收到，且告警已无需继续投递"
            _finish_attempt(
                connection,
                attempt_id,
                finished_at=finish_time,
                outcome="suppressed",
                status_code=query_outcome.status_code,
                detail=detail,
                external_ref=ref,
            )
            values: dict[str, object] = {
                "status": "suppressed",
                "next_attempt_at": None,
                "reconciliation_status": "none",
                "last_attempt_at": finish_time,
                "last_status_code": query_outcome.status_code,
                "last_detail": detail,
                "channel_message_ref": ref,
            }
            if _can_update_suppression_reason(connection):
                values["suppression_reason"] = reason
            connection.execute(update(outbox).where(q.notification_id == row.notification_id).values(**values))
            return

        deadline = _normalize_utc(row.created_at) + timedelta(seconds=int(policy["delivery_seconds"]))
        retry_at = finish_time + timedelta(seconds=int(policy["retry_seconds"]))
        can_retry = int(row.attempts) < max_retries + 1 and finish_time < deadline
        if can_retry:
            detail = safe_detail or "回查确认对端未收到，已重新排入重试队列"
            _finish_attempt(
                connection,
                attempt_id,
                finished_at=finish_time,
                outcome="retryable_failed",
                status_code=query_outcome.status_code,
                detail=detail,
                external_ref=ref,
            )
            connection.execute(
                update(outbox)
                .where(q.notification_id == row.notification_id)
                .values(
                    status="pending",
                    next_attempt_at=min(retry_at, deadline),
                    reconciliation_status="none",
                    last_attempt_at=finish_time,
                    last_status_code=query_outcome.status_code,
                    last_detail=detail,
                    channel_message_ref=ref,
                )
            )
            return

        detail = safe_detail or "回查确认对端未收到，且已超过重试上限或投递时限"
        _finish_attempt(
            connection,
            attempt_id,
            finished_at=finish_time,
            outcome="failed",
            status_code=query_outcome.status_code,
            detail=detail,
            external_ref=ref,
        )
        connection.execute(
            update(outbox)
            .where(q.notification_id == row.notification_id)
            .values(
                status="failed",
                next_attempt_at=None,
                reconciliation_status="none",
                last_attempt_at=finish_time,
                last_status_code=query_outcome.status_code,
                last_detail=detail,
                channel_message_ref=ref,
            )
        )
        if row.change == "opened" and not row.stop_alert:
            _enqueue_escalation(
                connection,
                incident_id=row.incident_id,
                policy_id=row.policy_id,
                policy_revision=int(row.policy_revision),
                channel_id=row.channel_id,
                backup_id=policy["backup_id"],
                now=finish_time,
                escalation_reason="delivery_failed",
                escalated_from_id=row.notification_id,
            )
        return

    # state in ("unknown", "unsupported") -> 保持 status="unknown"，转人工核对，绝不盲发或判成功
    detail = safe_detail or "无法通过回查确认送达状态，请人工核对处置"
    _finish_attempt(
        connection,
        attempt_id,
        finished_at=finish_time,
        outcome="unknown",
        status_code=query_outcome.status_code,
        detail=detail,
        external_ref=ref,
    )
    connection.execute(
        update(outbox)
        .where(q.notification_id == row.notification_id)
        .values(
            status="unknown",
            reconciliation_status="manual_required",
            next_attempt_at=None,
            last_attempt_at=finish_time,
            last_status_code=query_outcome.status_code,
            last_detail=detail,
            channel_message_ref=ref,
        )
    )


def _prepare_send_due(
    connection,
    row,
    current_time: datetime,
) -> tuple[str | None, NotificationChannelRuntime | None, NotificationMessage | None, DeliveryOutcome | None, int]:
    q = outbox.c
    policy = row.settings_json

    if row.stop_alert:
        reason = "incident_recovered" if row.incident_recovered else "incident_acknowledged"
        detail = _RECOVERED_SUPPRESS_DETAIL if row.incident_recovered else _ACK_SUPPRESS_DETAIL
        values: dict[str, object] = {
            "status": "suppressed",
            "next_attempt_at": None,
            "reconciliation_status": "none",
            "last_detail": detail,
        }
        if _can_update_suppression_reason(connection):
            values["suppression_reason"] = reason
        connection.execute(update(outbox).where(q.notification_id == row.notification_id).values(**values))
        return None, None, None, None, 0

    if row.channel_type is None or not row.channel_enabled:
        detail = "通知渠道已停用或不存在，本次通知停止投递"
        values = {
            "status": "suppressed",
            "next_attempt_at": None,
            "reconciliation_status": "none",
            "last_detail": detail,
        }
        if _can_update_suppression_reason(connection):
            values["suppression_reason"] = "channel_disabled"
        connection.execute(update(outbox).where(q.notification_id == row.notification_id).values(**values))
        return None, None, None, None, 0

    channel_config = row.channel_config or {}
    max_retries = int(channel_config.get("max_retries", 3))
    deadline = _normalize_utc(row.created_at) + timedelta(seconds=int(policy["delivery_seconds"]))
    if int(row.attempts) >= max_retries + 1 or (int(row.attempts) > 0 and current_time >= deadline):
        detail = "超过最大重试次数或投递时限"
        connection.execute(
            update(outbox)
            .where(q.notification_id == row.notification_id)
            .values(
                status="failed",
                next_attempt_at=None,
                reconciliation_status="none",
                last_detail=detail,
            )
        )
        if row.change == "opened" and not row.stop_alert:
            _enqueue_escalation(
                connection,
                incident_id=row.incident_id,
                policy_id=row.policy_id,
                policy_revision=int(row.policy_revision),
                channel_id=row.channel_id,
                backup_id=policy["backup_id"],
                now=current_time,
                escalation_reason="delivery_failed",
                escalated_from_id=row.notification_id,
            )
        return None, None, None, None, max_retries

    decrypt_error: DeliveryOutcome | None = None
    secret: str | None = None
    try:
        secret = _load_channel_secret(connection, row)
    except TaskBoundaryError as error:
        decrypt_error = DeliveryOutcome(
            delivered=False,
            retryable=False,
            state="failed",
            status_code=None,
            detail=f"读取渠道密钥失败（{error.code}）",
            supports_query=(row.channel_type == "webhook"),
        )

    attempt_id = _insert_attempt(
        connection,
        notification_id=row.notification_id,
        kind="send",
        started_at=current_time,
        outcome="in_progress",
    )
    retry_at = current_time + timedelta(seconds=int(policy["retry_seconds"]))
    # 先落盘未知状态与回查计划：若网络发送期间进程异常中断，重启后先回查原通知结果而非盲目重发。
    connection.execute(
        update(outbox)
        .where(q.notification_id == row.notification_id)
        .values(
            status="unknown",
            attempts=int(row.attempts) + 1,
            last_attempt_at=current_time,
            reconciliation_status="query_pending",
            next_attempt_at=retry_at,
        )
    )
    if decrypt_error is not None:
        return attempt_id, None, None, decrypt_error, max_retries

    return attempt_id, _build_runtime(row, secret=secret), _build_message(row), None, max_retries


def _apply_send_result(
    connection,
    row,
    *,
    attempt_id: str,
    outcome: DeliveryOutcome,
    finish_time: datetime,
    use_explicit_clock: bool,
    max_retries: int,
) -> None:
    q = outbox.c
    policy = row.settings_json
    deadline = _normalize_utc(row.created_at) + timedelta(seconds=int(policy["delivery_seconds"]))
    retry_seconds = int(policy["retry_seconds"])
    safe_detail = _clean_detail(outcome.detail)
    external_ref = outcome.external_ref or row.channel_message_ref

    if outcome.state == "delivered":
        delivered_at = finish_time if (use_explicit_clock or outcome.delivered_at is None) else _normalize_utc(outcome.delivered_at)
        ack_deadline = delivered_at + timedelta(seconds=int(policy["ack_seconds"]))
        should_escalate = row.change == "opened" and not row.stop_alert
        next_attempt = ack_deadline if (should_escalate and finish_time < ack_deadline) else None
        _finish_attempt(
            connection,
            attempt_id,
            finished_at=finish_time,
            outcome="delivered",
            status_code=outcome.status_code,
            detail=safe_detail or "通知已送达",
            external_ref=external_ref,
        )
        connection.execute(
            update(outbox)
            .where(q.notification_id == row.notification_id)
            .values(
                status="delivered",
                delivered_at=delivered_at,
                next_attempt_at=next_attempt,
                reconciliation_status="none",
                last_attempt_at=finish_time,
                last_status_code=outcome.status_code,
                last_detail=safe_detail or "通知已送达",
                channel_message_ref=external_ref,
            )
        )
        if should_escalate and finish_time >= ack_deadline:
            _enqueue_escalation(
                connection,
                incident_id=row.incident_id,
                policy_id=row.policy_id,
                policy_revision=int(row.policy_revision),
                channel_id=row.channel_id,
                backup_id=policy["backup_id"],
                now=finish_time,
                escalation_reason="ack_timeout",
                escalated_from_id=row.notification_id,
            )
        return

    if outcome.state == "unknown":
        _finish_attempt(
            connection,
            attempt_id,
            finished_at=finish_time,
            outcome="unknown",
            status_code=outcome.status_code,
            detail=safe_detail or "发送超时或响应丢失，无法确认送达状态",
            external_ref=external_ref,
        )
        if row.stop_alert:
            reconciliation_status = "manual_required"
            next_attempt = None
        elif outcome.supports_query:
            reconciliation_status = "query_pending"
            next_attempt = finish_time + timedelta(seconds=min(retry_seconds, 15))
        else:
            reconciliation_status = "manual_required"
            next_attempt = None
        connection.execute(
            update(outbox)
            .where(q.notification_id == row.notification_id)
            .values(
                status="unknown",
                reconciliation_status=reconciliation_status,
                next_attempt_at=next_attempt,
                last_attempt_at=finish_time,
                last_status_code=outcome.status_code,
                last_detail=safe_detail or "发送超时或响应丢失，无法确认送达状态",
                channel_message_ref=external_ref,
            )
        )
        return

    # outcome.state == "failed"
    if row.stop_alert:
        reason = "incident_recovered" if row.incident_recovered else "incident_acknowledged"
        _finish_attempt(
            connection,
            attempt_id,
            finished_at=finish_time,
            outcome="suppressed",
            status_code=outcome.status_code,
            detail=safe_detail,
            external_ref=external_ref,
        )
        values: dict[str, object] = {
            "status": "suppressed",
            "next_attempt_at": None,
            "reconciliation_status": "none",
            "last_attempt_at": finish_time,
            "last_status_code": outcome.status_code,
            "last_detail": safe_detail,
            "channel_message_ref": external_ref,
        }
        if _can_update_suppression_reason(connection):
            values["suppression_reason"] = reason
        connection.execute(update(outbox).where(q.notification_id == row.notification_id).values(**values))
        return

    can_retry = outcome.retryable and int(row.attempts) < max_retries + 1 and finish_time < deadline
    if can_retry:
        next_attempt = min(finish_time + timedelta(seconds=retry_seconds), deadline)
        _finish_attempt(
            connection,
            attempt_id,
            finished_at=finish_time,
            outcome="retryable_failed",
            status_code=outcome.status_code,
            detail=safe_detail,
            external_ref=external_ref,
        )
        connection.execute(
            update(outbox)
            .where(q.notification_id == row.notification_id)
            .values(
                status="pending",
                next_attempt_at=next_attempt,
                reconciliation_status="none",
                last_attempt_at=finish_time,
                last_status_code=outcome.status_code,
                last_detail=safe_detail,
                channel_message_ref=external_ref,
            )
        )
        return

    _finish_attempt(
        connection,
        attempt_id,
        finished_at=finish_time,
        outcome="failed",
        status_code=outcome.status_code,
        detail=safe_detail,
        external_ref=external_ref,
    )
    connection.execute(
        update(outbox)
        .where(q.notification_id == row.notification_id)
        .values(
            status="failed",
            next_attempt_at=None,
            reconciliation_status="none",
            last_attempt_at=finish_time,
            last_status_code=outcome.status_code,
            last_detail=safe_detail,
            channel_message_ref=external_ref,
        )
    )
    if row.change == "opened" and not row.stop_alert:
        _enqueue_escalation(
            connection,
            incident_id=row.incident_id,
            policy_id=row.policy_id,
            policy_revision=int(row.policy_revision),
            channel_id=row.channel_id,
            backup_id=policy["backup_id"],
            now=finish_time,
            escalation_reason="delivery_failed",
            escalated_from_id=row.notification_id,
        )


def dispatch_due(
    engine: Engine,
    *,
    limit: int = 16,
    now: datetime | None = None,
    transport: HttpTransport = None,
    query_fn: Callable[..., DeliveryQueryOutcome] | None = None,
) -> int:
    """由 Worker 定期调用，在事务外执行多渠道告警投递与结果回查，并处理重试与超时升级。"""
    if limit <= 0:
        return 0
    explicit_now = _normalize_utc(now) if now is not None else None
    columns = outbox.c
    cutoff = explicit_now if explicit_now is not None else func.statement_timestamp()
    due = (
        _notices.where(
            columns.status.in_(("pending", "unknown", "delivered")),
            columns.next_attempt_at.is_not(None),
            columns.next_attempt_at <= cutoff,
        )
        .order_by(columns.next_attempt_at, columns.notification_id)
        .limit(1)
        .with_for_update(of=(incidents, outbox), skip_locked=True)
    )

    processed = 0
    while processed < limit:
        action_kind: str | None = None
        notification_id: str | None = None
        attempt_id: str | None = None
        channel_runtime: NotificationChannelRuntime | None = None
        message: NotificationMessage | None = None
        external_ref: str | None = None
        decrypt_error: DeliveryOutcome | None = None
        max_retries = 3

        with UnitOfWork(engine) as uow:
            connection = uow.connection
            assert_schema_ready(connection)
            row = connection.execute(due).one_or_none()
            if row is None:
                break
            processed += 1
            notification_id = row.notification_id
            current_time = explicit_now if explicit_now is not None else _normalize_utc(row.now)
            channel_config = row.channel_config or {}
            max_retries = int(channel_config.get("max_retries", 3))

            if row.status == "delivered":
                _handle_delivered_due(connection, row, current_time)
                continue

            if row.status == "unknown":
                attempt_id, channel_runtime = _prepare_query_due(connection, row, current_time)
                if attempt_id is None or channel_runtime is None:
                    continue
                action_kind = "query"
                external_ref = row.channel_message_ref
            else:
                attempt_id, channel_runtime, message, decrypt_error, max_retries = _prepare_send_due(
                    connection,
                    row,
                    current_time,
                )
                if attempt_id is None:
                    continue
                action_kind = "send"

        # 严格在数据库事务外执行所有网络请求（发送或回查）。
        if action_kind == "query" and channel_runtime is not None and notification_id is not None and attempt_id is not None:
            try:
                if query_fn is not None:
                    query_outcome = query_fn(
                        channel_runtime,
                        notification_id=notification_id,
                        external_ref=external_ref,
                    )
                else:
                    query_outcome = query_notification_delivery(
                        channel_runtime,
                        notification_id=notification_id,
                        external_ref=external_ref,
                        transport=transport,
                    )
            except Exception:
                query_outcome = DeliveryQueryOutcome(
                    state="unknown",
                    status_code=None,
                    detail="query_exception_status_unknown: 回查送达状态时出现异常，无法确认送达状态",
                    external_ref=external_ref,
                )

            with UnitOfWork(engine) as uow:
                connection = uow.connection
                assert_schema_ready(connection)
                current = connection.execute(
                    _notices.where(columns.notification_id == notification_id).with_for_update(of=(incidents, outbox))
                ).one()
                finish_time = explicit_now if explicit_now is not None else _normalize_utc(current.now)
                _apply_query_result(
                    connection,
                    current,
                    attempt_id=attempt_id,
                    query_outcome=query_outcome,
                    finish_time=finish_time,
                    max_retries=max_retries,
                )
            continue

        if action_kind == "send" and notification_id is not None and attempt_id is not None:
            if decrypt_error is not None:
                send_outcome = decrypt_error
            elif channel_runtime is not None and message is not None:
                try:
                    send_outcome = deliver_notification(channel_runtime, message, transport=transport)
                except Exception:
                    send_outcome = DeliveryOutcome(
                        delivered=False,
                        retryable=False,
                        state="unknown",
                        status_code=None,
                        detail="send_exception_status_unknown: 通知发送过程出现异常，无法确认送达状态",
                        supports_query=(channel_runtime.channel_type == "webhook"),
                    )
            else:
                continue

            with UnitOfWork(engine) as uow:
                connection = uow.connection
                assert_schema_ready(connection)
                current = connection.execute(
                    _notices.where(columns.notification_id == notification_id).with_for_update(of=(incidents, outbox))
                ).one()
                finish_time = explicit_now if explicit_now is not None else _normalize_utc(current.now)
                _apply_send_result(
                    connection,
                    current,
                    attempt_id=attempt_id,
                    outcome=send_outcome,
                    finish_time=finish_time,
                    use_explicit_clock=(explicit_now is not None),
                    max_retries=max_retries,
                )

    return processed
