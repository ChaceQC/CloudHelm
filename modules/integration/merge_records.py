"""读写合并队列持久化记录；已记录的历史尝试与审查保持不可变。"""

from sqlalchemy import func, select, update

from modules.collaboration.errors import TaskBoundaryError
from modules.integration.merge_tables import merge_queue
from modules.sync.tables import event_log
from packages.contracts.integration.merge_queue import (
    IntegrationAttempt,
    IntegrationReview,
    MergeQueueEntry,
    MergeQueuePage,
)

IN_PROGRESS = ("preparing", "applying")
_ACTIVE_STATES = ("queued", "awaiting_evidence", "conflict", *IN_PROGRESS)
_ALL_STATES = frozenset((*_ACTIVE_STATES, "merged", "withdrawn"))


def active_task_entries(task_id, *, ids_only=False):
    return select(merge_queue.c.entry_id if ids_only else merge_queue.c.record_json).where(
        merge_queue.c.task_id == task_id,
        merge_queue.c.state.in_(_ACTIVE_STATES),
    ).order_by(merge_queue.c.position)


def read_entry(connection, entry_id, *, for_update=False):
    statement = select(merge_queue.c.record_json).where(merge_queue.c.entry_id == entry_id)
    payload = connection.scalar(statement.with_for_update() if for_update else statement)
    if payload is None:
        raise TaskBoundaryError("merge_entry_not_found", status_code=404)
    return MergeQueueEntry.model_validate(payload)


def save_entry(connection, entry, **values):
    changed = MergeQueueEntry.model_validate(entry.model_copy(update=values).model_dump())
    connection.execute(update(merge_queue).where(merge_queue.c.entry_id == entry.entry_id).values(
        state=changed.state,
        record_json=changed.model_dump(mode="json"),
    ))
    return changed


def read_attempt(connection, attempt_id):
    payload = connection.scalar(select(event_log.c.payload).where(
        event_log.c.event_id == attempt_id, event_log.c.event_type == "integration.prepared"))
    return IntegrationAttempt.model_validate(payload) if payload is not None else None


def read_review(connection, review_id):
    if review_id is None:
        return None
    payload = connection.scalar(select(event_log.c.payload).where(
        event_log.c.event_id == review_id, event_log.c.event_type == "integration.reviewed"))
    return IntegrationReview.model_validate(payload) if payload is not None else None


def queue_head(connection, project_id, source_id=None, target_branch=None):
    filters = [
        merge_queue.c.project_id == project_id,
        merge_queue.c.state.in_(_ACTIVE_STATES),
    ]
    if source_id is not None:
        filters.append(merge_queue.c.source_id == source_id)
    if target_branch is not None:
        filters.append(merge_queue.c.target_branch == target_branch)
    payload = connection.scalar(select(merge_queue.c.record_json).where(
        *filters,
    ).order_by(merge_queue.c.position).limit(1))
    return None if payload is None else MergeQueueEntry.model_validate(payload)


def queue_rank_for_entry(connection, entry: MergeQueueEntry) -> tuple[int | None, bool]:
    """按所属 (project_id, source_id, target_branch) 分支队列计算当前排位与是否队首。"""
    if entry.state not in _ACTIVE_STATES:
        return None, False
    pos = connection.scalar(select(merge_queue.c.position).where(
        merge_queue.c.entry_id == entry.entry_id,
    ))
    if pos is None:
        return None, False
    rank = connection.scalar(select(func.count()).select_from(merge_queue).where(
        merge_queue.c.project_id == entry.project_id,
        merge_queue.c.source_id == entry.source.source_id,
        merge_queue.c.target_branch == entry.source.target_branch,
        merge_queue.c.state.in_(_ACTIVE_STATES),
        merge_queue.c.position <= pos,
    ))
    if not rank:
        return None, False
    rank_int = int(rank)
    return rank_int, rank_int == 1


def list_entries_page(
    connection,
    project_id: str,
    *,
    source_id: str | None = None,
    target_branch: str | None = None,
    state: str | None = None,
    cursor: int | None = None,
    limit: int = 50,
) -> MergeQueuePage:
    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 128:
        raise TaskBoundaryError("merge_queue_limit_invalid", status_code=422)
    if cursor is not None and (not isinstance(cursor, int) or isinstance(cursor, bool) or cursor < 0):
        raise TaskBoundaryError("merge_queue_cursor_invalid", status_code=422)
    filters = [merge_queue.c.project_id == project_id]
    if source_id is not None:
        filters.append(merge_queue.c.source_id == source_id)
    if target_branch is not None:
        filters.append(merge_queue.c.target_branch == target_branch)
    if state is None:
        filters.append(merge_queue.c.state.in_(_ACTIVE_STATES))
    elif state == "all":
        pass
    elif state in _ALL_STATES:
        filters.append(merge_queue.c.state == state)
    else:
        raise TaskBoundaryError("merge_queue_state_invalid", status_code=422)

    total = int(connection.scalar(select(func.count()).select_from(merge_queue).where(*filters)) or 0)
    page_filters = list(filters)
    if cursor is not None:
        page_filters.append(merge_queue.c.position > cursor)
    rows = connection.execute(
        select(merge_queue.c.position, merge_queue.c.record_json)
        .where(*page_filters)
        .order_by(merge_queue.c.position.asc())
        .limit(limit + 1)
    ).mappings().all()
    has_more = len(rows) > limit
    page_rows = rows[:limit]
    items = tuple(MergeQueueEntry.model_validate(row["record_json"]) for row in page_rows)
    next_cursor = int(page_rows[-1]["position"]) if has_more and page_rows else None
    return MergeQueuePage(items=items, next_cursor=next_cursor, has_more=has_more, total=total)


def entry_for_attempt(connection, attempt_id):
    entry_id = connection.scalar(select(merge_queue.c.entry_id).where(
        merge_queue.c.record_json["attempt_id"].astext == attempt_id))
    if entry_id is None:
        raise TaskBoundaryError("integration_attempt_not_current")
    return read_entry(connection, entry_id)
