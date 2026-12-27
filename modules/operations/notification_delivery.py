"""告警通知到期领取、渠道发送与回查准备及事务外调度主循环。"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import exists, func, select, update
from sqlalchemy.engine import Engine

from database.readiness import assert_schema_ready
from database.uow import UnitOfWork
from modules.common.errors import TaskBoundaryError
from modules.operations.notification_outcomes import apply_query_result, apply_send_result
from modules.operations.notification_queue import (
    ACK_SUPPRESS_DETAIL,
    ALERT_CHANGES,
    RECOVERED_SUPPRESS_DETAIL,
    enqueue_escalation,
    insert_attempt,
    normalize_utc,
)
from modules.operations.tables import (
    incidents,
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
)

_ack = outbox.alias("ack")
_confirmed_via_outbox = exists().where(
    _ack.c.incident_id == outbox.c.incident_id,
    _ack.c.change.in_(ALERT_CHANGES),
    _ack.c.acknowledged_at.is_not(None),
)
_incident_recovered_expr = incidents.c.status.in_(("resolved", "closed"))
_incident_acknowledged_expr = incidents.c.acknowledged_at.is_not(None) | _confirmed_via_outbox
_stop_alert_expr = outbox.c.change.in_(ALERT_CHANGES) & (_incident_recovered_expr | _incident_acknowledged_expr)

_NOTICES_QUERY = (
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


@dataclass(frozen=True, slots=True)
class _ClaimedWork:
    action_kind: str | None = None
    notification_id: str | None = None
    attempt_id: str | None = None
    channel_runtime: NotificationChannelRuntime | None = None
    message: NotificationMessage | None = None
    external_ref: str | None = None
    decrypt_error: DeliveryOutcome | None = None
    max_retries: int = 3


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
        detail=row.message_detail,
    )


def _handle_delivered_due(connection, row, current_time: datetime) -> None:
    policy = row.settings_json
    ack_deadline = normalize_utc(row.delivered_at or row.created_at) + timedelta(seconds=int(policy["ack_seconds"]))
    should_escalate = row.change == "opened" and not row.stop_alert
    next_attempt = ack_deadline if (should_escalate and current_time < ack_deadline) else None

    connection.execute(
        update(outbox)
        .where(outbox.c.notification_id == row.notification_id)
        .values(next_attempt_at=next_attempt)
    )
    if should_escalate and current_time >= ack_deadline:
        enqueue_escalation(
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


def _mark_query_manual_required(connection, row, current_time: datetime, detail: str) -> None:
    insert_attempt(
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
        .where(outbox.c.notification_id == row.notification_id)
        .values(
            status="unknown",
            reconciliation_status="manual_required",
            next_attempt_at=None,
            last_attempt_at=current_time,
            last_detail=detail,
        )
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
        stop_detail = RECOVERED_SUPPRESS_DETAIL if row.incident_recovered else ACK_SUPPRESS_DETAIL
        connection.execute(
            update(outbox)
            .where(q.notification_id == row.notification_id)
            .values(next_attempt_at=None, last_detail=stop_detail)
        )
        return None, None

    if row.channel_type is None or not row.channel_enabled:
        _mark_query_manual_required(
            connection, row, current_time, "通知渠道已停用或不存在，无法自动回查送达状态，请人工核对",
        )
        return None, None

    try:
        secret = _load_channel_secret(connection, row)
    except TaskBoundaryError as error:
        _mark_query_manual_required(
            connection, row, current_time, f"读取渠道密钥失败（{error.code}），无法自动回查送达状态",
        )
        return None, None

    attempt_id = insert_attempt(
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


def _suppress_before_send(connection, notification_id: str, *, reason: str, detail: str) -> None:
    connection.execute(
        update(outbox)
        .where(outbox.c.notification_id == notification_id)
        .values(
            status="suppressed",
            suppression_reason=reason,
            next_attempt_at=None,
            reconciliation_status="none",
            last_detail=detail,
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
        detail = RECOVERED_SUPPRESS_DETAIL if row.incident_recovered else ACK_SUPPRESS_DETAIL
        _suppress_before_send(connection, row.notification_id, reason=reason, detail=detail)
        return None, None, None, None, 0

    if row.channel_type is None or not row.channel_enabled:
        _suppress_before_send(
            connection,
            row.notification_id,
            reason="channel_disabled",
            detail="通知渠道已停用或不存在，本次通知停止投递",
        )
        return None, None, None, None, 0

    channel_config = row.channel_config or {}
    max_retries = int(channel_config.get("max_retries", 3))
    deadline = normalize_utc(row.created_at) + timedelta(seconds=int(policy["delivery_seconds"]))
    if int(row.attempts) >= max_retries + 1 or (int(row.attempts) > 0 and current_time >= deadline):
        connection.execute(
            update(outbox)
            .where(q.notification_id == row.notification_id)
            .values(
                status="failed",
                next_attempt_at=None,
                reconciliation_status="none",
                last_detail="超过最大重试次数或投递时限",
            )
        )
        if row.change == "opened" and not row.stop_alert:
            enqueue_escalation(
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

    attempt_id = insert_attempt(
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


def _claim_due_notice(engine: Engine, due_query, explicit_now: datetime | None) -> tuple[bool, _ClaimedWork]:
    with UnitOfWork(engine) as uow:
        connection = uow.connection
        assert_schema_ready(connection)
        row = connection.execute(due_query).one_or_none()
        if row is None:
            return False, _ClaimedWork()
        current_time = explicit_now if explicit_now is not None else normalize_utc(row.now)
        channel_config = row.channel_config or {}
        max_retries = int(channel_config.get("max_retries", 3))

        if row.status == "delivered":
            _handle_delivered_due(connection, row, current_time)
            return True, _ClaimedWork()

        if row.status == "unknown":
            attempt_id, channel_runtime = _prepare_query_due(connection, row, current_time)
            if attempt_id is None or channel_runtime is None:
                return True, _ClaimedWork()
            return True, _ClaimedWork(
                action_kind="query",
                notification_id=row.notification_id,
                attempt_id=attempt_id,
                channel_runtime=channel_runtime,
                external_ref=row.channel_message_ref,
                max_retries=max_retries,
            )

        attempt_id, channel_runtime, message, decrypt_error, max_retries = _prepare_send_due(
            connection, row, current_time,
        )
        if attempt_id is None:
            return True, _ClaimedWork()
        return True, _ClaimedWork(
            action_kind="send",
            notification_id=row.notification_id,
            attempt_id=attempt_id,
            channel_runtime=channel_runtime,
            message=message,
            decrypt_error=decrypt_error,
            max_retries=max_retries,
        )


def _execute_query_outside_tx(
    work: _ClaimedWork,
    *,
    transport: HttpTransport,
    query_fn: Callable[..., DeliveryQueryOutcome] | None,
) -> DeliveryQueryOutcome:
    assert work.channel_runtime is not None and work.notification_id is not None
    try:
        if query_fn is not None:
            return query_fn(
                work.channel_runtime,
                notification_id=work.notification_id,
                external_ref=work.external_ref,
            )
        return query_notification_delivery(
            work.channel_runtime,
            notification_id=work.notification_id,
            external_ref=work.external_ref,
            transport=transport,
        )
    except Exception:
        return DeliveryQueryOutcome(
            state="unknown",
            status_code=None,
            detail="query_exception_status_unknown: 回查送达状态时出现异常，无法确认送达状态",
            external_ref=work.external_ref,
        )


def _execute_send_outside_tx(work: _ClaimedWork, *, transport: HttpTransport) -> DeliveryOutcome | None:
    if work.decrypt_error is not None:
        return work.decrypt_error
    if work.channel_runtime is None or work.message is None:
        return None
    try:
        return deliver_notification(work.channel_runtime, work.message, transport=transport)
    except Exception:
        return DeliveryOutcome(
            delivered=False,
            retryable=False,
            state="unknown",
            status_code=None,
            detail="send_exception_status_unknown: 通知发送过程出现异常，无法确认送达状态",
            supports_query=(work.channel_runtime.channel_type == "webhook"),
        )


def _commit_claimed_result(engine: Engine, notification_id: str, explicit_now: datetime | None, apply_fn) -> None:
    with UnitOfWork(engine) as uow:
        connection = uow.connection
        assert_schema_ready(connection)
        current = connection.execute(
            _NOTICES_QUERY.where(outbox.c.notification_id == notification_id).with_for_update(of=(incidents, outbox))
        ).one()
        finish_time = explicit_now if explicit_now is not None else normalize_utc(current.now)
        apply_fn(connection, current, finish_time)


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
    explicit_now = normalize_utc(now) if now is not None else None
    columns = outbox.c
    cutoff = explicit_now if explicit_now is not None else func.statement_timestamp()
    due_query = (
        _NOTICES_QUERY.where(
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
        claimed, work = _claim_due_notice(engine, due_query, explicit_now)
        if not claimed:
            break
        processed += 1

        if work.action_kind == "query" and work.notification_id is not None and work.attempt_id is not None:
            query_outcome = _execute_query_outside_tx(work, transport=transport, query_fn=query_fn)
            _commit_claimed_result(
                engine,
                work.notification_id,
                explicit_now,
                lambda conn, cur, ts, w=work, out=query_outcome: apply_query_result(
                    conn,
                    cur,
                    attempt_id=w.attempt_id,  # type: ignore[arg-type]
                    query_outcome=out,
                    finish_time=ts,
                    max_retries=w.max_retries,
                ),
            )
            continue

        if work.action_kind == "send" and work.notification_id is not None and work.attempt_id is not None:
            send_outcome = _execute_send_outside_tx(work, transport=transport)
            if send_outcome is None:
                continue
            _commit_claimed_result(
                engine,
                work.notification_id,
                explicit_now,
                lambda conn, cur, ts, w=work, out=send_outcome: apply_send_result(
                    conn,
                    cur,
                    attempt_id=w.attempt_id,  # type: ignore[arg-type]
                    outcome=out,
                    finish_time=ts,
                    use_explicit_clock=(explicit_now is not None),
                    max_retries=w.max_retries,
                ),
            )

    return processed
