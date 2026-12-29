"""项目发布分页列表查询：索引游标分页并复用统一批量有效性核对。"""

from __future__ import annotations

from collections.abc import Sequence

from sqlalchemy import func, select

from database.json_access import json_path, json_text
from database.uow import UnitOfWork
from modules.agent_runtime.tables import agent_runs, agent_sessions
from modules.tasks.tables import task_declarations, tasks
from modules.identity.actors import Actor
from modules.projects.queries import get_project
from modules.projects.tables import project_deliveries
from modules.queries._helpers import trim_text
from modules.queries.pagination import (
    decode_cursor,
    desc_cursor_filter,
    encode_cursor,
    validate_page_limit,
)
from modules.releases.tables import releases
from modules.releases.validity import check_releases_validity_batch
from modules.repositories.tables import source_revisions
from packages.contracts.queries.pages import ReleasePage, ReleaseSummaryItem


def _load_task_context(
    connection, project_id: str, task_ids: Sequence[str],
) -> tuple[dict[str, str | None], dict[str, str | None]]:
    unique_ids = tuple(dict.fromkeys(tid for tid in task_ids if tid))
    if not unique_ids:
        return {}, {}
    decl = task_declarations.c.declaration_json
    rows = connection.execute(
        select(
            tasks.c.task_id,
            func.coalesce(tasks.c.display_title, json_text(decl, "title")).label("title"),
            json_text(decl, "goal").label("goal"),
        )
        .select_from(tasks.join(task_declarations, task_declarations.c.declaration_id == tasks.c.declaration_id))
        .where(tasks.c.project_id == project_id, tasks.c.task_id.in_(unique_ids))
    ).mappings().all()
    titles: dict[str, str | None] = {}
    summaries: dict[str, str | None] = {}
    for row in rows:
        titles[row["task_id"]] = trim_text(row["title"], 160)
        summaries[row["task_id"]] = trim_text(row["goal"], 512)

    runs, sessions = agent_runs.c, agent_sessions.c
    summary_expr = json_text(runs.result_json, "handoff", "summary")
    for row in connection.execute(
        select(sessions.task_id, summary_expr.label("summary"))
        .select_from(agent_runs.join(agent_sessions, sessions.session_id == runs.session_id))
        .where(
            sessions.task_id.in_(unique_ids),
            sessions.deleted_at.is_(None),
            runs.state == "succeeded",
            json_text(runs.start_json, "policy", "role") == "developer",
            json_text(runs.result_json, "turn", "reason_code") == "agent_candidate_ready",
            summary_expr.is_not(None),
            func.btrim(summary_expr) != "",
        )
        .distinct(sessions.task_id)
        .order_by(sessions.task_id, runs.created_at.desc(), runs.run_id.desc())
    ).mappings():
        cleaned = trim_text(row["summary"], 512)
        if cleaned is not None:
            summaries[row["task_id"]] = cleaned
    return titles, summaries


def list_releases(
    uow: UnitOfWork,
    actor: Actor,
    project_id: str,
    *,
    limit: int = 20,
    after: str | None = None,
) -> ReleasePage:
    """按创建时间降序游标分页返回项目发布摘要，批量关联任务标题、交付 ID 与完整有效性。"""
    limit = validate_page_limit(limit)
    cursor = decode_cursor(after) if after is not None else None
    get_project(uow, actor, project_id)
    connection = uow.connection

    r = releases.c
    total_count = connection.scalar(
        select(func.count(r.release_id)).where(r.project_id == project_id)
    ) or 0

    ranked = (
        select(
            r.release_id,
            r.project_id,
            r.digest,
            r.value_json,
            r.created_at,
            r.source_kind,
            r.source_revision_id,
            r.task_id,
            r.delivery_id,
            r.validation_operation_id,
            r.build_operation_id,
            r.variant_digest,
            r.revoked_at,
            r.revoked_reason,
            json_text(r.value_json, "source_commit").label("commit_sha"),
            json_path(r.value_json, "definition", "output_roles").label("output_roles"),
            func.row_number()
            .over(partition_by=r.project_id, order_by=(r.created_at.asc(), r.release_id.asc()))
            .label("sequence_number"),
        )
        .where(r.project_id == project_id)
        .subquery()
    )

    stmt = select(ranked)
    if cursor is not None:
        stmt = stmt.where(desc_cursor_filter(ranked.c.created_at, ranked.c.release_id, cursor))
    rows = connection.execute(
        stmt.order_by(ranked.c.created_at.desc(), ranked.c.release_id.desc()).limit(limit + 1)
    ).mappings().all()

    has_more = len(rows) > limit
    page_rows = rows[:limit]
    if not page_rows:
        return ReleasePage(items=(), next_cursor=None, total_count=int(total_count))

    release_ids = tuple(row["release_id"] for row in page_rows)
    rev_ids = tuple(dict.fromkeys(row["source_revision_id"] for row in page_rows if row["source_revision_id"]))
    task_ids = tuple(dict.fromkeys(row["task_id"] for row in page_rows if row["task_id"]))

    branches: dict[str, str] = {}
    if rev_ids:
        for rev_id, branch in connection.execute(
            select(source_revisions.c.source_revision_id, source_revisions.c.branch).where(
                source_revisions.c.project_id == project_id,
                source_revisions.c.source_revision_id.in_(rev_ids),
            )
        ):
            branches[rev_id] = branch

    titles, task_summaries = _load_task_context(connection, project_id, task_ids)

    d = project_deliveries.c
    latest_deliveries = dict(
        connection.execute(
            select(d.release_id, d.delivery_id)
            .where(d.project_id == project_id, d.release_id.in_(release_ids))
            .distinct(d.release_id)
            .order_by(d.release_id, d.created_at.desc(), d.delivery_id.desc())
        ).all()
    )

    validity_map = check_releases_validity_batch(connection, project_id, page_rows)

    items: list[ReleaseSummaryItem] = []
    for row in page_rows:
        rid = row["release_id"]
        tid = row["task_id"]
        rev_id = row["source_revision_id"]
        branch = branches.get(rev_id) if rev_id else None
        commit_sha = row["commit_sha"]
        if tid is not None:
            change_summary = task_summaries.get(tid)
        else:
            prefix = f"分支 {branch} · " if branch else ""
            short_sha = commit_sha[:12] if isinstance(commit_sha, str) else ""
            change_summary = trim_text(f"{prefix}源码版本 {rev_id}（提交 {short_sha}）", 512)

        raw_roles = row["output_roles"]
        service_names = tuple(
            str(role) for role in raw_roles if isinstance(role, str) and 1 <= len(role) <= 160
        )[:32] if isinstance(raw_roles, list) else ()
        validity = validity_map[rid]

        items.append(
            ReleaseSummaryItem(
                release_id=rid,
                object_id=rid,
                digest=row["digest"],
                created_at=row["created_at"],
                sequence_number=int(row["sequence_number"]),
                source_kind=row["source_kind"],
                source_revision_id=rev_id,
                task_id=tid,
                task_title=titles.get(tid) if tid else None,
                change_summary=change_summary,
                delivery_id=row["delivery_id"],
                latest_delivery_id=latest_deliveries.get(rid) or row["delivery_id"],
                commit_sha=commit_sha,
                target_branch=branch,
                service_names=service_names,
                validation_operation_id=row["validation_operation_id"],
                build_operation_id=row["build_operation_id"],
                valid=validity.valid,
                invalid_reasons=validity.reasons,
                revoked_at=row["revoked_at"] or validity.revoked_at,
                revoked_reason=row["revoked_reason"] or validity.revoked_reason,
            )
        )

    last_row = page_rows[-1]
    next_cursor = encode_cursor(last_row["created_at"], last_row["release_id"]) if has_more else None
    return ReleasePage(items=tuple(items), next_cursor=next_cursor, total_count=int(total_count))
