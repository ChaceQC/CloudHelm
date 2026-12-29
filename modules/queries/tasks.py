"""项目任务分页列表查询：单次鉴权、索引游标分页与本页批量摘要回填。"""

from __future__ import annotations

from sqlalchemy import and_, case, func, or_, select

from database.uow import UnitOfWork
from modules.agent_runtime.tables import agent_sessions, agent_tool_io
from modules.common.errors import TaskBoundaryError
from modules.tasks.tables import task_declarations, tasks
from modules.identity.actors import Actor
from modules.projects.queries import get_project
from modules.projects.tables import project_deliveries
from modules.queries._helpers import parse_task_workflow, scoped_agent_task_id, trim_text
from modules.queries._task_stage_batch import batch_derive_task_states
from modules.queries.pagination import (
    decode_task_cursor,
    desc_task_cursor_filter,
    encode_task_cursor,
    escape_like,
    to_utc,
    validate_page_limit,
)
from modules.repositories.tables import repositories, source_revisions
from packages.contracts.queries.pages import TaskPage, TaskSummaryItem
from packages.contracts.tasks.requests import resolve_workflow_stages

_VALID_TASK_STATES = frozenset({
    "draft", "active", "paused", "waiting_input", "completed", "failed", "cancelled",
})
_ACTIVE_SUBAGENT_STATES = ("queued", "running", "waiting_external")
_CODE_CHANGE_ACTIONS = ("workspace.create_file", "workspace.apply_patch", "workspace.delete_file")


def _safe_nonneg_int(value: object) -> int:
    return value if type(value) is int and value >= 0 else 0


def _load_subagent_counts(connection, task_ids: tuple[str, ...]) -> dict[str, tuple[int, int]]:
    """按页批量统计任务下未删除子 Agent 的总数与活跃数。"""
    if not task_ids:
        return {}
    s = agent_sessions.c
    rows = connection.execute(
        select(
            s.task_id,
            func.count(s.session_id).label("subagent_count"),
            func.coalesce(
                func.sum(case((s.state.in_(_ACTIVE_SUBAGENT_STATES), 1), else_=0)),
                0,
            ).label("active_subagent_count"),
        )
        .where(
            s.task_id.in_(task_ids),
            s.deleted_at.is_(None),
            s.parent_session_id.is_not(None),
        )
        .group_by(s.task_id)
    ).mappings()
    return {
        row["task_id"]: (int(row["subagent_count"] or 0), int(row["active_subagent_count"] or 0))
        for row in rows
        if row["task_id"]
    }


def _load_code_change_stats(connection, task_ids: tuple[str, ...]) -> dict[str, tuple[int, int, int]]:
    """按页批量统计任务已成功落盘的改动文件数与增删行数。"""
    if not task_ids:
        return {}
    io = agent_tool_io.c
    files_by_task: dict[str, set[str]] = {}
    added_by_task: dict[str, int] = {}
    removed_by_task: dict[str, int] = {}
    rows = connection.execute(
        select(io.task_id, io.output_json).where(
            io.task_id.in_(task_ids),
            io.action.in_(_CODE_CHANGE_ACTIONS),
            io.ok.is_(True),
        )
    )
    for tid, output_json in rows:
        if not tid or not isinstance(output_json, dict):
            continue
        if output_json.get("status") != "applied":
            continue
        raw_path = output_json.get("path")
        if isinstance(raw_path, str):
            trimmed_path = raw_path.strip()
            if trimmed_path:
                files_by_task.setdefault(tid, set()).add(trimmed_path)
        added_by_task[tid] = added_by_task.get(tid, 0) + _safe_nonneg_int(output_json.get("lines_added"))
        removed_by_task[tid] = removed_by_task.get(tid, 0) + _safe_nonneg_int(output_json.get("lines_removed"))

    all_tids = set(files_by_task) | set(added_by_task) | set(removed_by_task)
    return {
        tid: (len(files_by_task.get(tid, ())), added_by_task.get(tid, 0), removed_by_task.get(tid, 0))
        for tid in all_tids
    }


def _load_source_branches(
    connection, project_id: str, task_rows,
) -> tuple[dict[str, str], dict[str, tuple[str | None, str | None, str | None, tuple[str, ...]]]]:
    """批量加载本页任务对应的仓库默认分支与交付分支/策略信息。"""
    source_ids: list[str] = []
    task_ids = tuple(row["task_id"] for row in task_rows)
    commit_pairs: set[tuple[str, str]] = set()
    for row in task_rows:
        decl = row["declaration_json"] if isinstance(row["declaration_json"], dict) else {}
        src_ref = decl.get("source_ref") if isinstance(decl.get("source_ref"), dict) else {}
        sid = src_ref.get("object_id")
        commit = src_ref.get("revision")
        if isinstance(sid, str) and sid:
            source_ids.append(sid)
            if isinstance(commit, str) and commit:
                commit_pairs.add((sid, commit))

    del_info: dict[str, tuple[str | None, str | None, str | None, tuple[str, ...]]] = {}
    if task_ids:
        for tid, sid, branch, policy_json, binding_ids in connection.execute(
            select(
                project_deliveries.c.task_id,
                project_deliveries.c.source_id,
                project_deliveries.c.target_branch,
                project_deliveries.c.policy_json,
                project_deliveries.c.binding_ids,
            ).where(
                project_deliveries.c.project_id == project_id,
                project_deliveries.c.task_id.in_(task_ids),
            )
        ):
            if tid:
                policy_release = policy_json.get("release") if isinstance(policy_json, dict) else None
                bindings = tuple(str(b) for b in (binding_ids or ()) if isinstance(b, str) and b)
                del_info[tid] = (sid, branch, policy_release, bindings)
                if sid:
                    source_ids.append(sid)

    unique_sources = tuple(dict.fromkeys(source_ids))
    repo_branches: dict[str, str] = {}
    if unique_sources:
        for repo_id, branch in connection.execute(
            select(repositories.c.repository_id, repositories.c.target_branch).where(
                repositories.c.project_id == project_id,
                repositories.c.repository_id.in_(unique_sources),
            )
        ):
            repo_branches[repo_id] = branch

    rev_branches: dict[tuple[str, str], str] = {}
    if commit_pairs:
        commits = tuple(dict.fromkeys(c for _, c in commit_pairs))
        for repo_id, commit_sha, branch in connection.execute(
            select(
                source_revisions.c.repository_id,
                source_revisions.c.commit_sha,
                source_revisions.c.branch,
            ).where(
                source_revisions.c.project_id == project_id,
                source_revisions.c.commit_sha.in_(commits),
            )
        ):
            rev_branches[(repo_id, commit_sha)] = branch

    resolved_branch: dict[str, str] = {}
    for row in task_rows:
        tid = row["task_id"]
        decl = row["declaration_json"] if isinstance(row["declaration_json"], dict) else {}
        src_ref = decl.get("source_ref") if isinstance(decl.get("source_ref"), dict) else {}
        sid = src_ref.get("object_id") or (del_info.get(tid, (None, None, None, ()))[0])
        commit = src_ref.get("revision")
        branch = (
            rev_branches.get((sid, commit))
            if (sid and commit)
            else None
        ) or (repo_branches.get(sid) if sid else None)
        if branch:
            resolved_branch[tid] = branch
    return resolved_branch, del_info


def list_tasks(
    uow: UnitOfWork,
    actor: Actor,
    project_id: str,
    *,
    limit: int = 20,
    after: str | None = None,
    state: str | None = None,
    search: str | None = None,
) -> TaskPage:
    """按置顶优先、置顶/创建时间降序游标分页返回项目任务摘要，批量回填阶段、工作项数与交付关联。"""
    limit = validate_page_limit(limit)
    cursor = decode_task_cursor(after) if after is not None else None
    if state is not None and state not in _VALID_TASK_STATES:
        raise TaskBoundaryError("invalid_task_state", status_code=422)
    keyword: str | None = None
    if search is not None:
        if not isinstance(search, str) or len(search) > 80:
            raise TaskBoundaryError("invalid_search_query", status_code=422)
        stripped = search.strip()
        if stripped:
            keyword = stripped

    project = get_project(uow, actor, project_id)
    connection = uow.connection
    default_policy_release = project.automation.delivery_policy.release
    default_has_targets = bool(project.automation.default_deployment_binding_ids)
    scoped_task = scoped_agent_task_id(uow, actor)

    t, td = tasks.c, task_declarations.c
    base_from = tasks.join(
        task_declarations,
        and_(td.project_id == t.project_id, td.declaration_id == t.declaration_id),
    )
    filters = [t.project_id == project_id, t.deleted_at.is_(None)]
    if scoped_task is not None:
        filters.append(t.task_id == scoped_task)
    if state == "active":
        filters.append(t.state.notin_(("completed", "cancelled")))
    elif state is not None:
        filters.append(t.state == state)
    if keyword is not None:
        pattern = f"%{escape_like(keyword)}%"
        filters.append(
            or_(
                t.task_id.ilike(pattern, escape="\\"),
                t.display_title.ilike(pattern, escape="\\"),
                td.declaration_json["title"].astext.ilike(pattern, escape="\\"),
            )
        )

    total_count = connection.scalar(
        select(func.count(t.task_id)).select_from(base_from).where(*filters)
    ) or 0

    pinned_flag = case((t.pinned_at.is_not(None), 1), else_=0)
    sort_ts = func.coalesce(t.pinned_at, t.created_at)
    page_stmt = (
        select(
            tasks,
            td.declaration_json.label("declaration_json"),
            func.coalesce(t.display_title, td.declaration_json["title"].astext).label("title"),
            td.declaration_json["target_branch"].astext.label("decl_target_branch"),
        )
        .select_from(base_from)
        .where(*filters)
    )
    if cursor is not None:
        page_stmt = page_stmt.where(
            desc_task_cursor_filter(pinned_flag, sort_ts, t.created_at, t.task_id, cursor)
        )
    rows = connection.execute(
        page_stmt.order_by(
            pinned_flag.desc(),
            sort_ts.desc(),
            t.created_at.desc(),
            t.task_id.desc(),
        ).limit(limit + 1)
    ).mappings().all()

    has_more = len(rows) > limit
    page_rows = rows[:limit]
    if not page_rows:
        return TaskPage(items=(), next_cursor=None, total_count=int(total_count))

    batch_states = batch_derive_task_states(connection, project_id, page_rows)
    source_branches, del_info = _load_source_branches(connection, project_id, page_rows)
    page_task_ids = tuple(row["task_id"] for row in page_rows)
    subagent_counts = _load_subagent_counts(connection, page_task_ids)
    change_stats = _load_code_change_stats(connection, page_task_ids)

    items: list[TaskSummaryItem] = []
    for row in page_rows:
        tid = row["task_id"]
        info = batch_states[tid]
        decl = row["declaration_json"] if isinstance(row["declaration_json"], dict) else {}
        src_ref = decl.get("source_ref") if isinstance(decl.get("source_ref"), dict) else {}
        del_src, del_target_branch, del_policy_release, del_bindings = del_info.get(
            tid, (None, None, None, ()),
        )
        source_id = src_ref.get("object_id") or del_src
        target_branch = row["decl_target_branch"] or del_target_branch
        workflow = parse_task_workflow(decl)
        effective_policy_release = del_policy_release if tid in del_info else default_policy_release
        effective_has_targets = bool(del_bindings) if tid in del_info else default_has_targets
        workflow_stages = resolve_workflow_stages(
            workflow,
            policy_release=effective_policy_release,
            include_deploy=True,
            has_deploy_targets=effective_has_targets,
        )
        subagent_count, active_subagent_count = subagent_counts.get(tid, (0, 0))
        changed_files_count, lines_added, lines_removed = change_stats.get(tid, (0, 0, 0))
        pinned_at = to_utc(row["pinned_at"])
        items.append(
            TaskSummaryItem(
                task_id=tid,
                project_id=row["project_id"],
                title=trim_text(row["title"], 160, fallback=tid) or tid,
                pinned=pinned_at is not None,
                pinned_at=pinned_at,
                state=row["state"],
                version=int(row["version"]),
                control_revision=int(row["control_revision"]),
                input_validity_revision=int(row["input_validity_revision"]),
                input_status=row["input_status"],
                ordinary_progress_closed=bool(row["ordinary_progress_closed"]),
                delivery_id=info.delivery_id,
                source_id=source_id,
                source_branch=source_branches.get(tid) or target_branch,
                target_branch=target_branch,
                stage=info.stage,
                attention=info.attention,
                workflow=workflow,
                workflow_stages=workflow_stages,
                cancellation=info.cancellation,
                work_item_count=info.work_item_count,
                subagent_count=subagent_count,
                active_subagent_count=active_subagent_count,
                changed_files_count=changed_files_count,
                lines_added=lines_added,
                lines_removed=lines_removed,
                created_at=row["created_at"],
                updated_at=info.updated_at,
            )
        )

    last_row = page_rows[-1]
    if has_more:
        last_pinned_at = to_utc(last_row["pinned_at"])
        last_created_at = to_utc(last_row["created_at"])
        next_cursor = encode_task_cursor(
            1 if last_pinned_at is not None else 0,
            last_pinned_at if last_pinned_at is not None else last_created_at,
            last_created_at,
            last_row["task_id"],
        )
    else:
        next_cursor = None
    return TaskPage(items=tuple(items), next_cursor=next_cursor, total_count=int(total_count))
