"""在调用方事务内写入公开领域事件、发件箱记录与同步通知。"""

from uuid import uuid4

from sqlalchemy import insert, text
from sqlalchemy.engine import Connection

from database.uow import require_transaction
from modules.sync.tables import event_log, outbox
from packages.contracts.common.primitives import Contract
from packages.contracts.workflow.commands import EventEnvelope, contract_payload


def append_event(
    connection: Connection,
    *,
    command_id: str,
    project_id: str,
    aggregate_kind: str,
    aggregate_id: str,
    aggregate_version: int,
    event_type: str,
    schema_version: str,
    payload: Contract,
    event_id: str | None = None,
    correlation_id: str | None = None,
) -> str:
    """事件 ID 只标识提交记录，不代表分发游标；事务提交后触发监听唤醒。"""
    require_transaction(connection)
    public_payload = contract_payload(payload)
    try:
        event = EventEnvelope(
            event_id=event_id if event_id is not None else uuid4().hex,
            command_id=command_id, project_id=project_id,
            aggregate_kind=aggregate_kind, aggregate_id=aggregate_id,
            aggregate_version=aggregate_version, event_type=event_type,
            schema_version=schema_version, correlation_id=correlation_id,
            payload=public_payload,
        )
    except ValueError:
        raise ValueError("event_envelope_invalid") from None
    connection.execute(insert(event_log).values(**event.model_dump(mode="json")))
    connection.execute(insert(outbox).values(event_id=event.event_id))
    connection.execute(text("SELECT pg_notify('cloudhelm_sync_events', :pid)"), {"pid": project_id})
    return event.event_id
