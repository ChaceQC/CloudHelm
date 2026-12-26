"""项目故障分页列表查询：索引游标分页、权限标记与批量交付关联回填。"""

from __future__ import annotations

from sqlalchemy import func, select

from database.uow import UnitOfWork
from modules.collaboration.errors import TaskBoundaryError
from modules.identity.actors import Actor
from modules.identity.grants import user_display_names
from modules.operations.tables import incidents
from modules.operations.webhook import channels_configured
from modules.projects.queries import get_project
from modules.queries._helpers import resolve_plan_delivery_ids_batch, user_project_actions
from modules.queries.pagination import (
    decode_cursor,
    desc_cursor_filter,
    encode_cursor,
    validate_page_limit,
)
from packages.contracts.operations.incidents import Incident
from packages.contracts.queries.pages import IncidentPage

_VALID_INCIDENT_STATES = frozenset({"open", "investigating", "observing", "resolved", "closed"})


def list_incidents(
    uow: UnitOfWork,
    actor: Actor,
    project_id: str,
    *,
    limit: int = 20,
    after: str | None = None,
    state: str | None = None,
    binding_id: str | None = None,
) -> IncidentPage:
    """按更新时间降序游标分页返回项目故障列表，批量补齐负责人昵称与交付 ID。"""
    limit = validate_page_limit(limit)
    cursor = decode_cursor(after) if after is not None else None
    if state is not None and state not in _VALID_INCIDENT_STATES:
        raise TaskBoundaryError("invalid_incident_state", status_code=422)

    project = get_project(uow, actor, project_id)
    connection = uow.connection
    actions = user_project_actions(uow, actor, project)
    is_owner = actor.principal.subject_id == project.owner_user_id and actor.principal.kind == "human"

    inc = incidents.c
    filters = [inc.project_id == project_id]
    if binding_id is not None:
        filters.append(inc.binding_id == binding_id)
    if state == "open":
        filters.append(inc.status.notin_(("resolved", "closed")))
    elif state is not None:
        filters.append(inc.status == state)

    total_count = connection.scalar(select(func.count(inc.incident_id)).where(*filters)) or 0

    stmt = select(inc.incident_id, inc.updated_at, inc.value_json).where(*filters)
    if cursor is not None:
        stmt = stmt.where(desc_cursor_filter(inc.updated_at, inc.incident_id, cursor))
    rows = connection.execute(
        stmt.order_by(inc.updated_at.desc(), inc.incident_id.desc()).limit(limit + 1)
    ).mappings().all()

    has_more = len(rows) > limit
    page_rows = rows[:limit]
    parsed = [Incident.model_validate(row["value_json"]) for row in page_rows]

    names = user_display_names(
        connection,
        (uid for item in parsed for uid in (item.owner_id, item.acknowledged_by) if uid),
    )
    delivery_queries = [
        (
            item.confirmed_plan_id or (item.live_source.confirmed_plan_id if item.live_source else None),
            item.confirmed_operation_id or (item.live_source.confirmed_operation_id if item.live_source else None),
            item.confirmed_release_id or (item.live_source.confirmed_release_id if item.live_source else None),
        )
        for item in parsed
    ]
    resolved_deliveries = resolve_plan_delivery_ids_batch(connection, project_id, delivery_queries)

    enriched: list[Incident] = []
    for idx, item in enumerate(parsed):
        updates: dict[str, str | None] = {}
        if item.owner_id:
            updates["owner_display_name"] = names.get(item.owner_id)
        if item.acknowledged_by:
            updates["acknowledged_by_display_name"] = names.get(item.acknowledged_by)
        delivery_id = item.delivery_id or resolved_deliveries[idx]
        if delivery_id != item.delivery_id:
            updates["delivery_id"] = delivery_id
        enriched.append(item.model_copy(update=updates) if updates else item)

    next_cursor = (
        encode_cursor(page_rows[-1]["updated_at"], page_rows[-1]["incident_id"])
        if has_more
        else None
    )
    return IncidentPage(
        items=tuple(enriched),
        next_cursor=next_cursor,
        total_count=int(total_count),
        can_manage=is_owner,
        can_respond=is_owner or ("incident.respond" in actions),
        can_request=is_owner or ("incident.request" in actions),
        can_approve=is_owner or ("incident.approve" in actions),
        channels_configured=channels_configured(connection, project_id),
    )
