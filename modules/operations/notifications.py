"""按通知策略与可配置通知渠道异步投递故障告警，支持加密密钥解密、重试和超时升级。"""

from __future__ import annotations

from datetime import datetime, timedelta
from uuid import uuid4

from sqlalchemy import exists, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.engine import Engine

from database.readiness import assert_schema_ready
from database.uow import UnitOfWork
from modules.collaboration.errors import TaskBoundaryError
from modules.operations.tables import (
    incidents,
    notification_channel_secret_payloads as secret_payloads,
    notification_channels as channels,
    notification_outbox as outbox,
    notification_policies,
)
from modules.operations.webhook import (
    DeliveryOutcome,
    NotificationMessage,
    channel_runtime_from_row,
    decrypt_channel_secret,
    deliver_notification,
)

_ack = outbox.alias("ack")
_alert = ("opened", "escalated")
_confirmed = exists().where(
    _ack.c.incident_id == outbox.c.incident_id,
    _ack.c.change.in_(_alert),
    _ack.c.acknowledged_at.is_not(None),
)
_notices = (
    select(
        outbox,
        notification_policies.c.settings_json,
        incidents.c.project_id,
        incidents.c.binding_id,
        incidents.c.value_json.label("incident_json"),
        channels.c.name.label("channel_name"),
        channels.c.channel_type.label("channel_type"),
        channels.c.config_json.label("channel_config"),
        channels.c.secret_sha256.label("channel_secret_sha256"),
        channels.c.enabled.label("channel_enabled"),
        channels.c.binding_id.label("channel_binding_id"),
        (outbox.c.change.in_(_alert) & (incidents.c.status.in_(("resolved", "closed")) | _confirmed)).label(
            "stop_alert"
        ),
        func.statement_timestamp().label("now"),
    )
    .select_from(
        outbox.join(incidents)
        .join(notification_policies)
        .outerjoin(channels, channels.c.channel_id == outbox.c.channel_id)
    )
)


def _enqueue_escalation(connection, row, now: datetime) -> None:
    policy = row.settings_json
    connection.execute(
        insert(outbox)
        .values(
            notification_id="notify-" + uuid4().hex,
            incident_id=row.incident_id,
            policy_id=row.policy_id,
            channel_id=row.channel_id,
            change="escalated",
            recipient_id=policy["backup_id"],
            status="pending",
            created_at=now,
            next_attempt_at=now,
        )
        .on_conflict_do_nothing(
            index_elements=[outbox.c.incident_id, outbox.c.change, outbox.c.channel_id]
        )
    )


def _record_outcome(connection, row, outcome: DeliveryOutcome | None, *, max_retries: int) -> None:
    policy, now = row.settings_json, row.now
    deadline = row.created_at + timedelta(seconds=policy["delivery_seconds"])
    retry = now + timedelta(seconds=policy["retry_seconds"])
    escalate = row.change == "opened" and not row.stop_alert
    next_attempt = None
    delivered_at = row.delivered_at

    if row.status == "delivered" and outcome is None:
        ack_deadline = (row.delivered_at or row.created_at) + timedelta(seconds=policy["ack_seconds"])
        if escalate and now < ack_deadline:
            next_attempt = ack_deadline
        connection.execute(
            update(outbox)
            .where(outbox.c.notification_id == row.notification_id)
            .values(next_attempt_at=next_attempt)
        )
        if escalate and now >= ack_deadline:
            _enqueue_escalation(connection, row, now)
        return

    if outcome is not None and outcome.delivered:
        status = "delivered"
        delivered_at = outcome.delivered_at or now
        ack_deadline = delivered_at + timedelta(seconds=policy["ack_seconds"])
        if escalate and now < ack_deadline:
            next_attempt = ack_deadline
        connection.execute(
            update(outbox)
            .where(outbox.c.notification_id == row.notification_id)
            .values(status=status, delivered_at=delivered_at, next_attempt_at=next_attempt)
        )
        if escalate and now >= ack_deadline:
            _enqueue_escalation(connection, row, now)
        return

    if row.stop_alert:
        status = "suppressed"
    elif (
        outcome is None
        or not outcome.retryable
        or row.attempts >= max_retries + 1
        or now >= deadline
    ):
        status = "failed"
    else:
        status = "pending"
        next_attempt = min(retry, deadline)

    connection.execute(
        update(outbox)
        .where(outbox.c.notification_id == row.notification_id)
        .values(status=status, next_attempt_at=next_attempt)
    )
    if escalate and status == "failed":
        _enqueue_escalation(connection, row, now)


def _load_channel_secret(connection, row) -> str | None:
    if not row.channel_secret_sha256:
        return None
    ciphertext = connection.scalar(
        select(secret_payloads.c.ciphertext).where(secret_payloads.c.channel_id == row.channel_id)
    )
    if ciphertext is None:
        raise TaskBoundaryError("notification_channel_secret_missing")
    return decrypt_channel_secret(row.project_id, row.channel_id, row.channel_type, ciphertext)


def _build_message(row) -> NotificationMessage:
    incident = row.incident_json or {}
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
    )


def dispatch_due(engine: Engine) -> int:
    """由 Worker 定期调用，投递所有到期的多渠道通知并处理重试与超时升级。"""
    columns = outbox.c
    due = (
        _notices.where(
            columns.status.in_(("pending", "unknown", "delivered")),
            columns.next_attempt_at <= func.statement_timestamp(),
        )
        .order_by(columns.next_attempt_at, columns.notification_id)
        .limit(1)
        .with_for_update(of=(incidents, outbox), skip_locked=True)
    )
    processed = 0
    while processed < 16:
        channel_runtime = None
        message = None
        max_retries = 3
        notification_id = None
        decrypt_error: DeliveryOutcome | None = None

        with UnitOfWork(engine) as uow:
            connection = uow.connection
            assert_schema_ready(connection)
            row = connection.execute(due).one_or_none()
            if row is None:
                break
            processed += 1
            notification_id = row.notification_id

            if row.status == "delivered":
                _record_outcome(connection, row, None, max_retries=0)
                continue

            if row.stop_alert:
                _record_outcome(connection, row, None, max_retries=0)
                continue

            if row.channel_type is None or not row.channel_enabled:
                _record_outcome(
                    connection,
                    row,
                    DeliveryOutcome(
                        delivered=False,
                        status_code=None,
                        detail="通知渠道不存在或已停用",
                        retryable=False,
                    ),
                    max_retries=0,
                )
                continue

            channel_config = row.channel_config or {}
            max_retries = int(channel_config.get("max_retries", 3))
            deadline = row.created_at + timedelta(seconds=row.settings_json["delivery_seconds"])
            if row.attempts >= max_retries + 1 or (row.attempts > 0 and row.now >= deadline):
                _record_outcome(
                    connection,
                    row,
                    DeliveryOutcome(
                        delivered=False,
                        status_code=None,
                        detail="超过最大重试次数或投递时限",
                        retryable=False,
                    ),
                    max_retries=max_retries,
                )
                continue

            try:
                secret = _load_channel_secret(connection, row)
            except TaskBoundaryError as error:
                decrypt_error = DeliveryOutcome(
                    delivered=False,
                    status_code=None,
                    detail=f"读取渠道密钥失败（{error.code}）",
                    retryable=False,
                )
                secret = None

            retry_at = row.now + timedelta(seconds=row.settings_json["retry_seconds"])
            connection.execute(
                update(outbox)
                .where(columns.notification_id == row.notification_id)
                .values(
                    status="unknown",
                    attempts=row.attempts + 1,
                    next_attempt_at=min(retry_at, deadline),
                )
            )
            if decrypt_error is None:
                channel_row = {
                    "channel_id": row.channel_id,
                    "project_id": row.project_id,
                    "binding_id": row.channel_binding_id,
                    "name": row.channel_name,
                    "channel_type": row.channel_type,
                    "config_json": channel_config,
                }
                channel_runtime = channel_runtime_from_row(channel_row, secret=secret)
                message = _build_message(row)

        if decrypt_error is not None:
            outcome = decrypt_error
        elif channel_runtime is not None and message is not None:
            outcome = deliver_notification(channel_runtime, message)
        else:
            continue

        # 网络发送期间故障可能已恢复或已被人工确认，提交状态前重新锁定核对。
        with UnitOfWork(engine) as uow:
            connection = uow.connection
            assert_schema_ready(connection)
            current = connection.execute(
                _notices.where(columns.notification_id == notification_id).with_for_update(of=(incidents, outbox))
            ).one()
            _record_outcome(connection, current, outcome, max_retries=max_retries)

    return processed
