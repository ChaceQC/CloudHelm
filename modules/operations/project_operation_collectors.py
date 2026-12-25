"""工程、源码与 GitHub Actions 类项目级操作的轻量列表投影。"""

from __future__ import annotations

from typing import Any

from sqlalchemy import DateTime, and_, select

from modules.delivery.tables import build_runs
from modules.integration.actions_tables import github_actions_operations
from modules.operations.project_operation_support import (
    CollectorContext,
    build_artifacts_match,
    build_cancellation_state,
    build_head_observation,
    clean_identifier,
    clean_text,
    latest_utc,
    to_utc,
)
from modules.projects.source_import_tables import project_source_imports
from modules.projects.source_push import PUSH_ACCEPTED_EVENT, PUSH_AGGREGATE_KIND, PUSH_FINISHED_EVENT
from modules.sync.tables import event_log
from modules.workspaces.development_tables import (
    workspace_development_environment_operations as dev_ops,
    workspace_development_environments as dev_envs,
)
from modules.workspaces.operations import OPERATION_SCHEMA as WORKSPACE_OPERATION_SCHEMA
from modules.workspaces.tables import workspaces
from packages.contracts.p1.project_operations import ProjectOperationSummary


def collect_build_operations(db, ctx: CollectorContext, limit: int) -> list[ProjectOperationSummary]:
    br = build_runs.c
    rows = db.execute(
        select(
            br.build_run_id, br.operation_id, br.command_id, br.task_id,
            br.candidate_id, br.control_revision, br.accepted_at,
            br.fixed_inputs_json["definition"]["platform"].astext.label("platform"),
        )
        .where(br.project_id == ctx.project_id)
        .order_by(br.accepted_at.desc(), br.operation_id.desc())
        .limit(limit)
    ).mappings().all()
    if not rows:
        return []
    ev = event_log.c
    contents = {
        r["command_id"]: r
        for r in db.execute(
            select(ev.command_id, ev.payload, ev.created_at)
            .where(ev.event_id.in_([f"build-content-{r['command_id']}" for r in rows]))
        ).mappings().all()
    }
    obs_by_run: dict[str, list[dict[str, Any]]] = {}
    for item in db.execute(
        select(ev.aggregate_id, ev.payload).where(
            ev.aggregate_kind == "build",
            ev.aggregate_id.in_([r["build_run_id"] for r in rows]),
            ev.event_type == "build.execution_observed",
        )
    ).mappings().all():
        obs = (item["payload"] or {}).get("observation")
        if isinstance(obs, dict):
            obs_by_run.setdefault(item["aggregate_id"], []).append(obs)
    unstarted = [r for r in rows if r["command_id"] not in contents and r["build_run_id"] not in obs_by_run]
    cancelled_tasks, reserved_ops = build_cancellation_state(db, unstarted)

    items: list[ProjectOperationSummary] = []
    for row in rows:
        content_row = contents.get(row["command_id"])
        head = build_head_observation(obs_by_run.get(row["build_run_id"], []))
        state, code = "accepted", "build_awaiting_executor"
        if content_row is None and head is None:
            cancel_rev = cancelled_tasks.get(row["task_id"])
            if cancel_rev is not None and cancel_rev > row["control_revision"] and row["operation_id"] not in reserved_ops:
                state, code = "failed", "task_cancelled_before_submit"
        if head is not None:
            closure = head.get("closure")
            code = clean_text(closure, 128)
            state = "running" if closure == "running" else "unknown"
            if closure in {"closed_unstarted", "safely_stopped"}:
                state = "failed"
            elif closure == "ended_reconciled":
                if head.get("exit_code") != 0:
                    state = "failed"
                elif content_row is not None and build_artifacts_match(
                    head.get("artifacts"), (content_row["payload"] or {}).get("artifacts"),
                ):
                    state = "succeeded"
        updated = latest_utc(
            head.get("observed_at") if head else None,
            (content_row["payload"] or {}).get("observed_at") if content_row else None,
        )
        platform = row["platform"] or "linux/amd64"
        items.append(ProjectOperationSummary(
            operation_id=row["operation_id"], kind="build", owner_kind="task", owner_id=row["task_id"],
            object_id=row["build_run_id"], object_name=clean_text(row["candidate_id"], 160),
            task_id=row["task_id"], action="build", state=state, code=code,
            summary=clean_text(f"候选 {row['candidate_id']} 镜像构建（{platform}）", 512),
            created_at=to_utc(row["accepted_at"]), updated_at=updated,
        ))
    return items


def collect_workspace_operations(db, ctx: CollectorContext, limit: int) -> list[ProjectOperationSummary]:
    ev, ws = event_log.c, workspaces.c
    rows = db.execute(
        select(ev.command_id, ev.aggregate_id.label("workspace_id"), ev.payload, ev.created_at, ws.task_id)
        .select_from(event_log.join(workspaces, and_(ws.workspace_id == ev.aggregate_id, ws.project_id == ev.project_id)))
        .where(
            ev.project_id == ctx.project_id,
            ev.schema_version == WORKSPACE_OPERATION_SCHEMA,
            ev.event_type == "workspace.operation_accepted",
        )
        .order_by(ev.created_at.desc(), ev.event_id.desc())
        .limit(limit)
    ).mappings().all()
    if not rows:
        return []
    receipts = {
        r["command_id"]: r
        for r in db.execute(
            select(ev.command_id, ev.payload, ev.created_at)
            .where(ev.event_id.in_([f"workspace-receipt-{r['command_id']}" for r in rows]))
        ).mappings().all()
    }
    items: list[ProjectOperationSummary] = []
    for row in rows:
        payload = row["payload"] or {}
        result, req = payload.get("result") or {}, payload.get("request") or {}
        ws_kind = str(result.get("kind") or "mutate")
        op_id = result.get("operation_id") or f"workspace-{ws_kind}-{row['command_id']}"
        rec_row = receipts.get(row["command_id"])
        rec_body = ((rec_row["payload"] or {}).get("receipt") or {}) if rec_row else {}
        code = clean_text(rec_body.get("outcome"), 128) if ws_kind == "mutate" and rec_row else None
        if ws_kind == "mutate":
            path = req.get("path") or ""
            summary_text = f"工作区文件操作 {req.get('action') or 'mutate'}: {path}"
            obj_id, obj_name = row["workspace_id"], clean_text(path, 160)
        elif ws_kind == "candidate":
            cand_id = ((rec_body.get("snapshot") or {}).get("candidate_id")) or f"candidate-{row['command_id']}"
            summary_text = f"提交工作区候选 {cand_id}"
            obj_id, obj_name = clean_identifier(cand_id) or row["workspace_id"], clean_text(cand_id, 160)
        else:
            summary_text = f"准备并检出工作区 {row['workspace_id']}"
            obj_id, obj_name = row["workspace_id"], clean_text(row["workspace_id"], 160)
        items.append(ProjectOperationSummary(
            operation_id=op_id, kind="workspace", owner_kind="workspace", owner_id=row["workspace_id"],
            object_id=obj_id, object_name=obj_name, task_id=row["task_id"], action=clean_text(ws_kind, 64),
            state="registered" if rec_row is not None else "accepted", code=code,
            summary=clean_text(summary_text, 512),
            created_at=to_utc(row["created_at"]), updated_at=to_utc(rec_row["created_at"]) if rec_row else None,
        ))
    return items


def collect_development_operations(db, ctx: CollectorContext, limit: int) -> list[ProjectOperationSummary]:
    op, env = dev_ops.c, dev_envs.c
    rows = db.execute(
        select(
            op.operation_id, op.environment_id, op.task_id, op.workspace_id, op.action,
            op.operation_state, op.accepted_at, op.closed_at,
            op.observation_json["failure_code"].astext.label("failure_code"), env.profile_revision,
        )
        .select_from(dev_ops.join(dev_envs, env.environment_id == op.environment_id))
        .where(op.project_id == ctx.project_id)
        .order_by(op.accepted_at.desc(), op.operation_id.desc())
        .limit(limit)
    ).mappings().all()
    return [
        ProjectOperationSummary(
            operation_id=row["operation_id"], kind="development", owner_kind="development_environment",
            owner_id=row["environment_id"], object_id=row["workspace_id"],
            object_name=clean_text(row["environment_id"], 160), task_id=row["task_id"],
            action=clean_text(row["action"], 64), state=row["operation_state"],
            code=clean_text(row["failure_code"], 128),
            summary=clean_text(f"开发环境 {row['action']}（{row['profile_revision']}）", 512),
            created_at=to_utc(row["accepted_at"]), updated_at=to_utc(row["closed_at"]),
        )
        for row in rows
    ]


def collect_source_operations(db, ctx: CollectorContext, limit: int) -> list[ProjectOperationSummary]:
    si = project_source_imports.c
    rows = db.execute(
        select(
            si.operation_id, si.source_id, si.spec_json["kind"].astext.label("source_kind"),
            si.spec_json["repository_url"].astext.label("repository_url"),
            si.spec_json["git_ref"].astext.label("git_ref"),
            si.accepted_at, si.registered_at, si.failure_code, si.failed_at,
        )
        .where(si.project_id == ctx.project_id)
        .order_by(si.accepted_at.desc(), si.operation_id.desc())
        .limit(limit)
    ).mappings().all()
    items: list[ProjectOperationSummary] = []
    for row in rows:
        if row["registered_at"] is not None:
            state, code, updated = "registered", "source_import_registered", row["registered_at"]
        elif row["failure_code"] is not None:
            state, code, updated = "failed", row["failure_code"], row["failed_at"]
        else:
            state, code, updated = "accepted", "source_import_awaiting_executor", None
        repo, ref, source_kind = row["repository_url"], row["git_ref"], row["source_kind"] or "git_url"
        summary = "初始化空代码仓库" if source_kind == "empty_repo" else f"{source_kind}: {repo or ''} ({ref or ''})"
        items.append(ProjectOperationSummary(
            operation_id=row["operation_id"], kind="source", owner_kind="project",
            owner_id=ctx.project_id, owner_name=ctx.project_name, object_id=row["source_id"],
            object_name=clean_text(repo or source_kind, 160), action=clean_text(source_kind, 64),
            state=state, code=clean_text(code, 128), summary=clean_text(summary, 512),
            created_at=to_utc(row["accepted_at"]), updated_at=to_utc(updated),
        ))
    return items


def collect_source_push_operations(db, ctx: CollectorContext, limit: int) -> list[ProjectOperationSummary]:
    ev = event_log.c
    accepted_rows = db.execute(
        select(ev.aggregate_id.label("operation_id"), ev.payload, ev.created_at)
        .where(
            ev.project_id == ctx.project_id,
            ev.aggregate_kind == PUSH_AGGREGATE_KIND,
            ev.event_type == PUSH_ACCEPTED_EVENT,
        )
        .order_by(ev.created_at.desc(), ev.aggregate_id.desc())
        .limit(limit)
    ).mappings().all()
    if not accepted_rows:
        return []
    finished_rows = {
        r["operation_id"]: r
        for r in db.execute(
            select(ev.aggregate_id.label("operation_id"), ev.payload, ev.created_at).where(
                ev.project_id == ctx.project_id,
                ev.aggregate_kind == PUSH_AGGREGATE_KIND,
                ev.event_type == PUSH_FINISHED_EVENT,
                ev.aggregate_id.in_([r["operation_id"] for r in accepted_rows]),
            )
        ).mappings().all()
    }
    items: list[ProjectOperationSummary] = []
    for row in accepted_rows:
        payload = row["payload"] or {}
        fin_row = finished_rows.get(row["operation_id"])
        fin = (fin_row["payload"] or {}) if fin_row else None
        source_obj = payload.get("source") or {}
        detail = fin.get("detail") if fin else None
        summary = f"推送 {payload.get('source_branch') or ''} -> {payload.get('remote_branch') or ''}" + (
            f"：{detail}" if detail else ""
        )
        items.append(ProjectOperationSummary(
            operation_id=row["operation_id"], kind="source_push", owner_kind="project",
            owner_id=ctx.project_id, owner_name=ctx.project_name,
            object_id=clean_identifier(source_obj.get("source_id")),
            object_name=clean_text(payload.get("repository_url"), 160),
            action=clean_text(payload.get("trigger") or "manual", 64),
            state=clean_text(fin.get("state"), 64) if fin and fin.get("state") else "accepted",
            code=clean_text(fin.get("code"), 128) if fin else "source_push_awaiting_executor",
            summary=clean_text(summary, 512),
            created_at=to_utc(payload.get("accepted_at")) or to_utc(row["created_at"]),
            updated_at=to_utc(fin.get("finished_at") or fin_row["created_at"]) if fin_row else None,
        ))
    return items


def collect_github_actions_operations(db, ctx: CollectorContext, limit: int) -> list[ProjectOperationSummary]:
    op = github_actions_operations.c
    rows = db.execute(
        select(op.operation_id, op.record_json)
        .where(op.project_id == ctx.project_id)
        .order_by(op.record_json["created_at"].astext.cast(DateTime(timezone=True)).desc(), op.operation_id.desc())
        .limit(limit)
    ).mappings().all()
    items: list[ProjectOperationSummary] = []
    for row in rows:
        rec = row["record_json"] or {}
        target, res = rec.get("target") or {}, rec.get("result")
        state, code = "requested", None
        if isinstance(res, dict):
            r_state, r_status, r_conclusion = res.get("state"), res.get("status"), res.get("conclusion")
            code = clean_text(res.get("reason"), 128)
            if r_state == "matched":
                state = (r_conclusion if r_status == "completed" and r_conclusion else r_status) or "matched"
            elif r_state:
                state = str(r_state)
        run_id, repo = rec.get("run_id"), target.get("repository") or ""
        summary = f"GitHub Actions {repo} #{target.get('workflow_id')}" + (f" (run {run_id})" if run_id else "")
        items.append(ProjectOperationSummary(
            operation_id=row["operation_id"], kind="github_actions", owner_kind="project",
            owner_id=ctx.project_id, owner_name=ctx.project_name,
            object_id=clean_identifier(str(run_id)) if run_id is not None else None,
            object_name=clean_text(repo, 160), action=clean_text(rec.get("action"), 64),
            state=clean_text(state, 64) or "requested", code=code, summary=clean_text(summary, 512),
            created_at=to_utc(rec.get("created_at")) or ctx.now, updated_at=to_utc(rec.get("updated_at")),
        ))
    return items
