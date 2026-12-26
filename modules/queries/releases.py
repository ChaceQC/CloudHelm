"""项目发布分页列表查询：仅提取摘要字段与批量有效性核对，不反序列化整份 ReleaseManifest。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from sqlalchemy import func, select

from database.uow import UnitOfWork
from modules.agent_runtime.tables import agent_runs, agent_sessions
from modules.builds.tables import build_runs
from modules.collaboration.tables import task_declarations, tasks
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
from modules.releases.tables import release_validations, releases, source_acceptances
from modules.repositories.tables import source_revisions
from modules.sync.tables import event_log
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
            decl["title"].astext.label("title"),
            decl["goal"].astext.label("goal"),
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
    summary_expr = runs.result_json["handoff"]["summary"].astext
    for row in connection.execute(
        select(sessions.task_id, summary_expr.label("summary"))
        .select_from(agent_runs.join(agent_sessions, sessions.session_id == runs.session_id))
        .where(
            sessions.task_id.in_(unique_ids),
            sessions.deleted_at.is_(None),
            runs.state == "succeeded",
            runs.start_json["policy"]["role"].astext == "developer",
            runs.result_json["turn"]["reason_code"].astext == "agent_candidate_ready",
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


def _batch_check_release_validity(
    connection, project_id: str, rows: Sequence[Mapping[str, Any]],
) -> dict[str, tuple[bool, tuple[str, ...]]]:
    """针对当前页发布批量核对撤销状态、发布验证、构建证据与来源验收。"""
    val_ids = tuple(dict.fromkeys(r["validation_operation_id"] for r in rows if r["validation_operation_id"]))
    build_ids = tuple(dict.fromkeys(r["build_operation_id"] for r in rows if r["build_operation_id"]))

    val_map: dict[str, Mapping[str, Any]] = {}
    if val_ids:
        rv = release_validations.c
        for vrow in connection.execute(
            select(
                rv.operation_id,
                rv.state,
                rv.source_kind,
                rv.source_revision_id,
                rv.build_operation_id,
                rv.task_id,
                rv.revoked_at,
                rv.acceptance_ref_json,
                rv.value_json["variant_digest"].astext.label("variant_digest"),
            ).where(rv.project_id == project_id, rv.operation_id.in_(val_ids))
        ).mappings():
            val_map[vrow["operation_id"]] = vrow

    build_map: dict[str, Mapping[str, Any]] = {}
    if build_ids:
        br = build_runs.c
        for brow in connection.execute(
            select(
                br.operation_id,
                br.build_run_id,
                br.command_id,
                br.variant_digest,
                br.build_input_digest,
            ).where(br.project_id == project_id, br.operation_id.in_(build_ids))
        ).mappings():
            build_map[brow["operation_id"]] = brow

    content_cmd_ids = tuple(f"build-content-{b['command_id']}" for b in build_map.values())
    build_run_ids = tuple(b["build_run_id"] for b in build_map.values())
    verified_content_cmds: set[str] = set()
    if content_cmd_ids:
        ev = event_log.c
        for crow in connection.execute(
            select(ev.command_id, ev.payload["applicable"].as_boolean().label("applicable")).where(
                ev.event_id.in_(content_cmd_ids),
            )
        ).mappings():
            if crow["applicable"]:
                verified_content_cmds.add(crow["command_id"])

    obs_by_run: dict[str, list[Mapping[str, Any]]] = {}
    if build_run_ids:
        ev = event_log.c
        for orow in connection.execute(
            select(ev.aggregate_id, ev.payload).where(
                ev.project_id == project_id,
                ev.aggregate_kind == "build",
                ev.aggregate_id.in_(build_run_ids),
                ev.event_type == "build.execution_observed",
            )
        ).mappings():
            if isinstance(orow["payload"], Mapping):
                obs_by_run.setdefault(orow["aggregate_id"], []).append(orow["payload"])

    acc_ids = tuple(
        dict.fromkeys(
            ref.get("object_id")
            for v in val_map.values()
            if isinstance((ref := v.get("acceptance_ref_json")), Mapping)
            and ref.get("authority") == "releases"
            and isinstance(ref.get("object_id"), str)
        )
    )
    acc_map: dict[str, Mapping[str, Any]] = {}
    if acc_ids:
        sa = source_acceptances.c
        for arow in connection.execute(
            select(sa.acceptance_id, sa.status, sa.revoked_at).where(
                sa.project_id == project_id,
                sa.acceptance_id.in_(acc_ids),
            )
        ).mappings():
            acc_map[arow["acceptance_id"]] = arow

    validity: dict[str, tuple[bool, tuple[str, ...]]] = {}
    for row in rows:
        reasons: list[str] = []

        def _add(code: str) -> None:
            if code and code not in reasons and len(reasons) < 32:
                reasons.append(code)

        if row["revoked_at"] is not None:
            _add("release_revoked")

        val = val_map.get(row["validation_operation_id"])
        if val is None:
            _add("release_validation_missing")
        else:
            if val["revoked_at"] is not None or val["state"] == "revoked":
                _add("release_validation_revoked")
            elif val["state"] != "succeeded":
                _add("release_validation_not_succeeded")
            if (
                val["source_kind"] != row["source_kind"]
                or val["source_revision_id"] != row["source_revision_id"]
                or val["build_operation_id"] != row["build_operation_id"]
                or val["task_id"] != row["task_id"]
                or (val["variant_digest"] and val["variant_digest"] != row["variant_digest"])
            ):
                _add("release_validation_binding_mismatch")
            acc_ref = val.get("acceptance_ref_json")
            if row["source_kind"] == "source_revision" and isinstance(acc_ref, Mapping) and acc_ref.get("authority") == "releases":
                acc_id = acc_ref.get("object_id")
                acc = acc_map.get(acc_id) if isinstance(acc_id, str) else None
                if acc is None:
                    _add("source_acceptance_not_found")
                elif acc["revoked_at"] is not None or acc["status"] == "revoked":
                    _add("source_acceptance_revoked")
                elif acc["status"] != "passed":
                    _add("source_acceptance_not_passed")

        build = build_map.get(row["build_operation_id"])
        if build is None:
            _add("build_not_found")
        else:
            obs_entries = obs_by_run.get(build["build_run_id"], [])
            superseded = {
                (e.get("observation") or {}).get("previous_observation_id")
                for e in obs_entries
                if isinstance(e.get("observation"), Mapping) and (e.get("observation") or {}).get("previous_observation_id")
            }
            heads = [
                e for e in obs_entries
                if isinstance(e.get("observation"), Mapping)
                and (e["observation"].get("observation_id") not in superseded)
            ]
            head_entry = max(
                heads or obs_entries,
                key=lambda e: str((e.get("observation") or {}).get("observed_at") or ""),
                default=None,
            )
            obs = head_entry.get("observation") if isinstance(head_entry, Mapping) else None
            build_ok = (
                build["command_id"] in verified_content_cmds
                and isinstance(head_entry, Mapping)
                and bool(head_entry.get("applicable"))
                and isinstance(obs, Mapping)
                and obs.get("closure") == "ended_reconciled"
                and obs.get("exit_code") == 0
            )
            if not build_ok:
                _add("release_build_not_verified")
            if build["variant_digest"] != row["variant_digest"]:
                _add("release_build_binding_mismatch")

        validity[row["release_id"]] = (not reasons, tuple(reasons))
    return validity


def list_releases(
    uow: UnitOfWork,
    actor: Actor,
    project_id: str,
    *,
    limit: int = 20,
    after: str | None = None,
) -> ReleasePage:
    """按创建时间降序游标分页返回项目发布摘要，批量关联任务标题、交付 ID 与有效性。"""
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
            r.digest,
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
            r.value_json["source_commit"].astext.label("commit_sha"),
            r.value_json["definition"]["output_roles"].label("output_roles"),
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

    validity_map = _batch_check_release_validity(connection, project_id, page_rows)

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
        is_valid, invalid_reasons = validity_map.get(rid, (True, ()))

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
                valid=is_valid,
                invalid_reasons=invalid_reasons,
                revoked_at=row["revoked_at"],
                revoked_reason=row["revoked_reason"],
            )
        )

    last_row = page_rows[-1]
    next_cursor = encode_cursor(last_row["created_at"], last_row["release_id"]) if has_more else None
    return ReleasePage(items=tuple(items), next_cursor=next_cursor, total_count=int(total_count))
