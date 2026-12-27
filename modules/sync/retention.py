"""在调用方事务内按批次清理已分发的发件箱记录与过期同步事件前缀。"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import BigInteger, cast, delete, func, select, update
from sqlalchemy.engine import Connection

from database.uow import require_transaction
from modules.sync.tables import dispatch_events, outbox, streams


def prune_outbox_in_uow(
    connection: Connection,
    *,
    cutoff: datetime,
    batch_size: int,
) -> int:
    """删除一批早于截止时间且已分发的发件箱记录，返回删除行数。"""
    require_transaction(connection)
    o = outbox.c
    target_ids = (
        select(o.event_id)
        .where(o.dispatched_at.is_not(None), o.dispatched_at < cutoff)
        .order_by(o.dispatched_at.asc(), o.event_id.asc())
        .limit(batch_size)
    )
    return connection.execute(delete(outbox).where(o.event_id.in_(target_ids))).rowcount


def prune_sync_dispatch_events_batch_in_uow(
    connection: Connection,
    *,
    project_id: str,
    cutoff: datetime,
    batch_size: int,
) -> int | None:
    """在同一事务内锁定项目流头、推进保留游标并删除该游标之前的同步分发事件。"""
    require_transaction(connection)
    de, st = dispatch_events.c, streams.c
    head = (
        connection.execute(
            select(st.last_cursor, st.retained_from)
            .where(st.project_id == project_id)
            .with_for_update()
        )
        .mappings()
        .one_or_none()
    )
    if head is None:
        return None
    batch_cursors = (
        select(de.cursor)
        .where(
            de.project_id == project_id,
            de.dispatched_at < cutoff,
            de.cursor <= head["last_cursor"],
        )
        .order_by(de.cursor.asc())
        .limit(batch_size)
        .subquery("expired_sync_cursors")
    )
    cutoff_cursor = connection.scalar(select(func.max(batch_cursors.c.cursor)))
    if cutoff_cursor is None:
        return None
    # 必须在同一事务内先推进 retained_from 再删除对应游标前缀，避免出现可读空洞。
    connection.execute(
        update(streams)
        .where(st.project_id == project_id)
        .values(retained_from=func.greatest(st.retained_from, cast(cutoff_cursor, BigInteger)))
    )
    return max(
        0,
        int(
            connection.execute(
                delete(dispatch_events).where(
                    de.project_id == project_id,
                    de.cursor <= cutoff_cursor,
                )
            ).rowcount
            or 0
        ),
    )
