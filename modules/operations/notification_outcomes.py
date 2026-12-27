"""告警通知外发与回查结果写回、重试排期及失败升级处理。"""

from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import update

from modules.operations.notification_queue import (
    clean_detail,
    enqueue_escalation,
    finish_attempt,
    normalize_utc,
)
from modules.operations.tables import notification_outbox as outbox
from modules.operations.webhook import DeliveryOutcome, DeliveryQueryOutcome


def _mark_attempt_delivered(
    connection,
    row,
    *,
    attempt_id: str,
    delivered_at: datetime,
    finish_time: datetime,
    status_code: int | None,
    detail: str,
    external_ref: str | None,
) -> None:
    policy = row.settings_json
    ack_deadline = delivered_at + timedelta(seconds=int(policy["ack_seconds"]))
    should_escalate = row.change == "opened" and not row.stop_alert
    next_attempt = ack_deadline if (should_escalate and finish_time < ack_deadline) else None
    finish_attempt(
        connection,
        attempt_id,
        finished_at=finish_time,
        outcome="delivered",
        status_code=status_code,
        detail=detail,
        external_ref=external_ref,
    )
    connection.execute(
        update(outbox)
        .where(outbox.c.notification_id == row.notification_id)
        .values(
            status="delivered",
            delivered_at=delivered_at,
            next_attempt_at=next_attempt,
            reconciliation_status="none",
            last_attempt_at=finish_time,
            last_status_code=status_code,
            last_detail=detail,
            channel_message_ref=external_ref,
        )
    )
    if should_escalate and finish_time >= ack_deadline:
        enqueue_escalation(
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


def _mark_attempt_suppressed(
    connection,
    row,
    *,
    attempt_id: str,
    finish_time: datetime,
    status_code: int | None,
    detail: str | None,
    external_ref: str | None,
) -> None:
    reason = "incident_recovered" if row.incident_recovered else "incident_acknowledged"
    finish_attempt(
        connection,
        attempt_id,
        finished_at=finish_time,
        outcome="suppressed",
        status_code=status_code,
        detail=detail,
        external_ref=external_ref,
    )
    connection.execute(
        update(outbox)
        .where(outbox.c.notification_id == row.notification_id)
        .values(
            status="suppressed",
            suppression_reason=reason,
            next_attempt_at=None,
            reconciliation_status="none",
            last_attempt_at=finish_time,
            last_status_code=status_code,
            last_detail=detail,
            channel_message_ref=external_ref,
        )
    )


def _mark_attempt_retryable_failed(
    connection,
    row,
    *,
    attempt_id: str,
    finish_time: datetime,
    next_attempt: datetime,
    status_code: int | None,
    detail: str | None,
    external_ref: str | None,
) -> None:
    finish_attempt(
        connection,
        attempt_id,
        finished_at=finish_time,
        outcome="retryable_failed",
        status_code=status_code,
        detail=detail,
        external_ref=external_ref,
    )
    connection.execute(
        update(outbox)
        .where(outbox.c.notification_id == row.notification_id)
        .values(
            status="pending",
            next_attempt_at=next_attempt,
            reconciliation_status="none",
            last_attempt_at=finish_time,
            last_status_code=status_code,
            last_detail=detail,
            channel_message_ref=external_ref,
        )
    )


def _mark_attempt_failed(
    connection,
    row,
    *,
    attempt_id: str,
    finish_time: datetime,
    status_code: int | None,
    detail: str | None,
    external_ref: str | None,
) -> None:
    finish_attempt(
        connection,
        attempt_id,
        finished_at=finish_time,
        outcome="failed",
        status_code=status_code,
        detail=detail,
        external_ref=external_ref,
    )
    connection.execute(
        update(outbox)
        .where(outbox.c.notification_id == row.notification_id)
        .values(
            status="failed",
            next_attempt_at=None,
            reconciliation_status="none",
            last_attempt_at=finish_time,
            last_status_code=status_code,
            last_detail=detail,
            channel_message_ref=external_ref,
        )
    )
    if row.change == "opened" and not row.stop_alert:
        enqueue_escalation(
            connection,
            incident_id=row.incident_id,
            policy_id=row.policy_id,
            policy_revision=int(row.policy_revision),
            channel_id=row.channel_id,
            backup_id=row.settings_json["backup_id"],
            now=finish_time,
            escalation_reason="delivery_failed",
            escalated_from_id=row.notification_id,
        )


def _apply_query_not_found(
    connection,
    row,
    *,
    attempt_id: str,
    status_code: int | None,
    safe_detail: str | None,
    external_ref: str | None,
    finish_time: datetime,
    max_retries: int,
) -> None:
    if row.stop_alert:
        _mark_attempt_suppressed(
            connection,
            row,
            attempt_id=attempt_id,
            finish_time=finish_time,
            status_code=status_code,
            detail=safe_detail or "回查确认对端未收到，且告警已无需继续投递",
            external_ref=external_ref,
        )
        return

    policy = row.settings_json
    deadline = normalize_utc(row.created_at) + timedelta(seconds=int(policy["delivery_seconds"]))
    retry_at = finish_time + timedelta(seconds=int(policy["retry_seconds"]))
    if int(row.attempts) < max_retries + 1 and finish_time < deadline:
        _mark_attempt_retryable_failed(
            connection,
            row,
            attempt_id=attempt_id,
            finish_time=finish_time,
            next_attempt=min(retry_at, deadline),
            status_code=status_code,
            detail=safe_detail or "回查确认对端未收到，已重新排入重试队列",
            external_ref=external_ref,
        )
        return

    _mark_attempt_failed(
        connection,
        row,
        attempt_id=attempt_id,
        finish_time=finish_time,
        status_code=status_code,
        detail=safe_detail or "回查确认对端未收到，且已超过重试上限或投递时限",
        external_ref=external_ref,
    )


def apply_query_result(
    connection,
    row,
    *,
    attempt_id: str,
    query_outcome: DeliveryQueryOutcome,
    finish_time: datetime,
    max_retries: int,
) -> None:
    """将送达回查结果写回通知外发队列与尝试日志。"""
    ref = query_outcome.external_ref or row.channel_message_ref
    safe_detail = clean_detail(query_outcome.detail)

    # 若回查期间已有管理员人工核对改写了终态，仅补全本次查询日志，不倒退覆盖人工结论。
    if row.status != "unknown":
        finish_attempt(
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
        _mark_attempt_delivered(
            connection,
            row,
            attempt_id=attempt_id,
            delivered_at=finish_time,
            finish_time=finish_time,
            status_code=query_outcome.status_code,
            detail=safe_detail or "回查确认接收端已收到该通知",
            external_ref=ref,
        )
        return

    if query_outcome.state == "not_found":
        _apply_query_not_found(
            connection,
            row,
            attempt_id=attempt_id,
            status_code=query_outcome.status_code,
            safe_detail=safe_detail,
            external_ref=ref,
            finish_time=finish_time,
            max_retries=max_retries,
        )
        return

    # state in ("unknown", "unsupported") -> 保持 status="unknown"，转人工核对，绝不盲发或判成功。
    detail = safe_detail or "无法通过回查确认送达状态，请人工核对处置"
    finish_attempt(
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
        .where(outbox.c.notification_id == row.notification_id)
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


def _apply_send_unknown(
    connection,
    row,
    *,
    attempt_id: str,
    outcome: DeliveryOutcome,
    finish_time: datetime,
    safe_detail: str | None,
    external_ref: str | None,
) -> None:
    retry_seconds = int(row.settings_json["retry_seconds"])
    detail = safe_detail or "发送超时或响应丢失，无法确认送达状态"
    finish_attempt(
        connection,
        attempt_id,
        finished_at=finish_time,
        outcome="unknown",
        status_code=outcome.status_code,
        detail=detail,
        external_ref=external_ref,
    )
    if row.stop_alert or not outcome.supports_query:
        reconciliation_status = "manual_required"
        next_attempt = None
    else:
        reconciliation_status = "query_pending"
        next_attempt = finish_time + timedelta(seconds=min(retry_seconds, 15))
    connection.execute(
        update(outbox)
        .where(outbox.c.notification_id == row.notification_id)
        .values(
            status="unknown",
            reconciliation_status=reconciliation_status,
            next_attempt_at=next_attempt,
            last_attempt_at=finish_time,
            last_status_code=outcome.status_code,
            last_detail=detail,
            channel_message_ref=external_ref,
        )
    )


def apply_send_result(
    connection,
    row,
    *,
    attempt_id: str,
    outcome: DeliveryOutcome,
    finish_time: datetime,
    use_explicit_clock: bool,
    max_retries: int,
) -> None:
    """将单次外发结果写回通知外发队列与尝试日志，并按策略决定重试、抑制或升级。"""
    policy = row.settings_json
    deadline = normalize_utc(row.created_at) + timedelta(seconds=int(policy["delivery_seconds"]))
    retry_seconds = int(policy["retry_seconds"])
    safe_detail = clean_detail(outcome.detail)
    external_ref = outcome.external_ref or row.channel_message_ref

    if outcome.state == "delivered":
        delivered_at = (
            finish_time
            if (use_explicit_clock or outcome.delivered_at is None)
            else normalize_utc(outcome.delivered_at)
        )
        _mark_attempt_delivered(
            connection,
            row,
            attempt_id=attempt_id,
            delivered_at=delivered_at,
            finish_time=finish_time,
            status_code=outcome.status_code,
            detail=safe_detail or "通知已送达",
            external_ref=external_ref,
        )
        return

    if outcome.state == "unknown":
        _apply_send_unknown(
            connection,
            row,
            attempt_id=attempt_id,
            outcome=outcome,
            finish_time=finish_time,
            safe_detail=safe_detail,
            external_ref=external_ref,
        )
        return

    if row.stop_alert:
        _mark_attempt_suppressed(
            connection,
            row,
            attempt_id=attempt_id,
            finish_time=finish_time,
            status_code=outcome.status_code,
            detail=safe_detail,
            external_ref=external_ref,
        )
        return

    if outcome.retryable and int(row.attempts) < max_retries + 1 and finish_time < deadline:
        _mark_attempt_retryable_failed(
            connection,
            row,
            attempt_id=attempt_id,
            finish_time=finish_time,
            next_attempt=min(finish_time + timedelta(seconds=retry_seconds), deadline),
            status_code=outcome.status_code,
            detail=safe_detail,
            external_ref=external_ref,
        )
        return

    _mark_attempt_failed(
        connection,
        row,
        attempt_id=attempt_id,
        finish_time=finish_time,
        status_code=outcome.status_code,
        detail=safe_detail,
        external_ref=external_ref,
    )
