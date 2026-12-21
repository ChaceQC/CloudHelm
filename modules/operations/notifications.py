"""按通知策略投递、查询接收结果，并在超时后通知备用接收人。"""

from datetime import datetime, timedelta
from uuid import uuid4

from sqlalchemy import exists, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.engine import Engine

from database.readiness import assert_schema_ready
from database.uow import UnitOfWork
from modules.operations.tables import incidents, notification_outbox as outbox, notification_policies
from modules.operations.webhook import deliver, lookup, webhook_configured

_ack = outbox.alias("ack")
_alert = ("opened", "escalated")
_confirmed = exists().where(
    _ack.c.incident_id == outbox.c.incident_id, _ack.c.change.in_(_alert), _ack.c.acknowledged_at.is_not(None),
)
_notices = select(
    outbox, notification_policies.c.settings_json, incidents.c.project_id,
    incidents.c.value_json["environment_id"].astext.label("environment_id"),
    incidents.c.value_json["severity"].astext.label("severity"),
    (outbox.c.change.in_(_alert) & (incidents.c.status.in_(("resolved", "closed")) | _confirmed)).label("stop_alert"),
    func.statement_timestamp().label("now"),
).select_from(outbox.join(incidents).join(notification_policies))


def _record(connection, row, result):
    policy, now = row.settings_json, row.now
    deadline = row.created_at + timedelta(seconds=policy["delivery_seconds"])
    retry = now + timedelta(seconds=policy["retry_seconds"])
    escalate = row.change == "opened" and not row.stop_alert
    next_attempt = delivered_at = None
    if isinstance(result, datetime):
        status, delivered_at = "delivered", result
        deadline = delivered_at + timedelta(seconds=policy["ack_seconds"])
        if escalate and now < deadline:
            next_attempt = deadline
    elif result == "unknown":
        # 发送超时后仍要查清原通知，不能因已通知备用接收人而丢失原结果。
        status = "unknown"
        next_attempt = min(retry, deadline) if now < deadline else retry
    elif row.stop_alert:
        status = "suppressed"
    elif now >= deadline:
        status = "failed"
    else:
        status = "pending"
        # 查询本身已等待了 retry_seconds。只有明确未收到时才可立即重试。
        next_attempt = now if result == "missing" else min(retry, deadline)

    connection.execute(update(outbox).where(outbox.c.notification_id == row.notification_id).values(
        status=status, delivered_at=delivered_at, next_attempt_at=next_attempt))
    if escalate and now >= deadline:
        connection.execute(insert(outbox).values(
            notification_id="notify-" + uuid4().hex, incident_id=row.incident_id, policy_id=row.policy_id,
            change="escalated", recipient_id=policy["backup_id"], status="pending",
            created_at=now, next_attempt_at=now,
        ).on_conflict_do_nothing(index_elements=[outbox.c.incident_id, outbox.c.change]))


def dispatch_due(engine: Engine) -> int:
    """每分钟由维护队列调用，返回处理的到期记录次数。"""
    columns = outbox.c
    due = _notices.where(
        columns.status.in_(("pending", "unknown", "delivered")),
        columns.next_attempt_at <= func.statement_timestamp(),
    ).order_by(columns.next_attempt_at, columns.notification_id).limit(1).with_for_update(
        of=(incidents, outbox), skip_locked=True)
    processed = 0
    # 单次 HTTPS 请求最多 3 秒，给同队列的其他维护任务留出时间。
    while processed < 16:
        with UnitOfWork(engine) as uow:
            connection = uow.connection
            assert_schema_ready(connection)
            row = connection.execute(due).one_or_none()
            if row is None:
                break
            processed += 1
            if row.status == "delivered":
                _record(connection, row, row.delivered_at)
                continue
            posting = row.status == "pending"
            deadline = row.created_at + timedelta(seconds=row.settings_json["delivery_seconds"])
            # 分钟调度可能在发送时限刚过时首次取到记录，仍给首次投递一次机会。
            if (posting and (row.stop_alert or (row.attempts and row.now >= deadline))) or not webhook_configured():
                _record(connection, row, row.status)
                continue
            # 先提交未知状态。若本轮中断，重启后只能用同一 ID 查询。
            retry = row.now + timedelta(seconds=row.settings_json["retry_seconds"])
            connection.execute(update(outbox).where(columns.notification_id == row.notification_id).values(
                status="unknown", attempts=row.attempts + int(posting), next_attempt_at=min(retry, deadline)))

        if posting:
            result = deliver(row.notification_id, project_id=row.project_id, environment_id=row.environment_id,
                             incident_id=row.incident_id, recipient_id=row.recipient_id,
                             severity=row.severity, change=row.change)
        else:
            result = lookup(row.notification_id)

        # 网络请求期间故障可能已恢复或有人确认收到，升级前重新读取。
        with UnitOfWork(engine) as uow:
            connection = uow.connection
            assert_schema_ready(connection)
            current = connection.execute(_notices.where(columns.notification_id == row.notification_id)
                                         .with_for_update(of=(incidents, outbox))).one()
            _record(connection, current, result)

    return processed
