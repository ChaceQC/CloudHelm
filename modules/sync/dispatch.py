"""已提交发件箱事件的异步搬运与只读流游标读取。"""

from __future__ import annotations

import hashlib
from uuid import uuid4

from sqlalchemy import BigInteger, cast, func, insert, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from database.uow import UnitOfWork
from modules.common.errors import SyncBoundaryError
from modules.sync.domains import resolve_event_effects
from modules.sync.tables import dispatch_events, event_log, outbox, streams
from packages.contracts.queries.sync import SyncBatch, SyncEvent

_MAX_SAFE_CURSOR = 9007199254740991
_DEFAULT_DISPATCH_BATCH_SIZE = 64
_MAX_DISPATCH_BATCHES_PER_ROUND = 8
_READ_BATCH_SIZE = 32


def _project_dispatch_lock_key(project_id: str) -> int:
    digest = hashlib.sha256(f"cloudhelm.sync.dispatch:{project_id}".encode("utf-8")).digest()
    return int.from_bytes(digest[:8], "big", signed=True)


def stream_head(connection, project_id, *, lock=False):
    """读取项目同步流头；只读模式优先纯 SELECT，不存在时再补建行。"""
    statement = select(streams).where(streams.c.project_id == project_id)
    if lock:
        statement = statement.with_for_update()
    row = connection.execute(statement).mappings().one_or_none()
    if row is not None:
        return row
    connection.execute(
        pg_insert(streams)
        .values(project_id=project_id, stream_id=uuid4().hex)
        .on_conflict_do_nothing(index_elements=[streams.c.project_id])
    )
    return connection.execute(statement).mappings().one()


def public_stream_id(head, epoch):
    # 服务重启（包括从旧备份还原）后，旧的实时流游标全部失效。
    return head["stream_id"] + "." + epoch


def has_pending_outbox(connection, project_id: str) -> bool:
    """只读轻量检查该项目是否存在待搬运发件箱记录，命中未分发部分索引。"""
    row = connection.execute(
        select(outbox.c.event_id)
        .join(event_log, outbox.c.event_id == event_log.c.event_id)
        .where(
            outbox.c.dispatched_at.is_(None),
            event_log.c.project_id == project_id,
        )
        .limit(1)
    ).first()
    return row is not None


def dispatch_pending(connection, head, *, batch_size: int = _READ_BATCH_SIZE):
    """在已持有 sync_streams 行锁的事务内搬运一批待分发事件并返回新游标。"""
    limit = max(1, int(batch_size))
    pending = connection.execute(
        select(outbox.c.event_id)
        .join(event_log, outbox.c.event_id == event_log.c.event_id)
        .where(
            event_log.c.project_id == head["project_id"],
            outbox.c.dispatched_at.is_(None),
        )
        .order_by(outbox.c.created_at, outbox.c.event_id)
        .limit(limit)
    ).scalars().all()
    cursor = head["last_cursor"]
    if not pending:
        return cursor
    if cursor + len(pending) > _MAX_SAFE_CURSOR:
        raise SyncBoundaryError("sync_cursor_exhausted")
    dispatched_at = connection.scalar(select(func.clock_timestamp()))
    rows = []
    for event_id in pending:
        cursor += 1
        rows.append({
            "project_id": head["project_id"],
            "cursor": cursor,
            "event_id": event_id,
            "dispatched_at": dispatched_at,
        })
    connection.execute(insert(dispatch_events), rows)
    connection.execute(
        update(outbox)
        .where(outbox.c.event_id.in_(pending))
        .values(dispatched_at=dispatched_at)
    )
    connection.execute(
        update(streams)
        .where(streams.c.project_id == head["project_id"])
        .values(last_cursor=cursor)
    )
    return cursor


def dispatch_project_outbox(
    engine,
    project_id: str,
    *,
    batch_size: int = _DEFAULT_DISPATCH_BATCH_SIZE,
    max_batches: int = _MAX_DISPATCH_BATCHES_PER_ROUND,
) -> int:
    """在独立短写事务中非阻塞尝试搬运项目未分发事件，拿不到跨进程锁立即返回。"""
    limit = max(1, int(batch_size))
    rounds = max(1, int(max_batches))
    lock_key = _project_dispatch_lock_key(project_id)
    total = 0
    for _ in range(rounds):
        with UnitOfWork(engine) as uow:
            acquired = bool(
                uow.connection.scalar(
                    select(func.pg_try_advisory_xact_lock(cast(lock_key, BigInteger)))
                )
            )
            if not acquired:
                return total
            if not has_pending_outbox(uow.connection, project_id):
                return total
            head = stream_head(uow.connection, project_id, lock=True)
            before = int(head["last_cursor"])
            after = dispatch_pending(uow.connection, head, batch_size=limit)
            moved = after - before
            total += moved
        if moved < limit:
            break
    return total


def read_batch(connection, project_id, head, epoch, after):
    rows = connection.execute(select(
        dispatch_events.c.cursor, event_log.c.event_id, event_log.c.project_id,
        event_log.c.aggregate_kind, event_log.c.aggregate_id, event_log.c.aggregate_version,
        event_log.c.event_type, event_log.c.schema_version, event_log.c.payload,
    ).join(event_log, dispatch_events.c.event_id == event_log.c.event_id).where(
        dispatch_events.c.project_id == project_id, dispatch_events.c.cursor > after,
    ).order_by(dispatch_events.c.cursor).limit(_READ_BATCH_SIZE)).mappings().all()
    events = []
    for row in rows:
        domains, binding_ids = resolve_event_effects(
            row["aggregate_kind"],
            row["aggregate_id"],
            row["event_type"],
            row["payload"],
        )
        events.append(SyncEvent(
            cursor=row["cursor"],
            event_id=row["event_id"],
            project_id=row["project_id"],
            aggregate_kind=row["aggregate_kind"],
            aggregate_id=row["aggregate_id"],
            aggregate_version=row["aggregate_version"],
            event_type=row["event_type"],
            schema_version=row["schema_version"],
            affected_domains=domains,
            affected_binding_ids=binding_ids,
        ))
    event_tuple = tuple(events)
    return SyncBatch(stream_id=public_stream_id(head, epoch),
                     cursor=event_tuple[-1].cursor if event_tuple else after, events=event_tuple)
