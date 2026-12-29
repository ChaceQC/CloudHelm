"""工程、源码与 GitHub Actions 类项目级操作的轻量列表投影。"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from sqlalchemy import or_, select

from modules.builds.tables import build_runs
from modules.integration.actions_tables import github_actions_operations
from modules.queries.project_operation_support import (
    CollectorContext,
    OperationRecords,
    build_artifacts_match,
    build_cancellation_state,
    build_head_observation,
    clean_identifier,
    clean_text,
    format_development_operation_presentation,
    format_release_validation_reason,
    latest_utc,
    load_release_validation_diagnostics,
    operation_fields,
    to_utc,
)
from modules.releases.tables import release_validations
from modules.repositories.push import read_push_views
from modules.repositories.tables import repository_operations
from modules.sandboxes.development_queries import PREFLIGHT_EVENT_TYPE, parse_development_diagnostic
from modules.sandboxes.development_tables import (
    workspace_development_environment_operations as dev_ops,
    workspace_development_environments as dev_envs,
)
from modules.sync.tables import event_log
from modules.workspaces.operations import OPERATION_SCHEMA as WORKSPACE_OPERATION_SCHEMA
from packages.contracts.integration.product_checks import ProductCheck
from packages.contracts.queries.project_operations import ProjectOperationSummary
from packages.contracts.releases.validations import ReleaseValidationRecord


def collect_build_operations(db, ctx: CollectorContext, records: OperationRecords) -> list[ProjectOperationSummary]:
    br = build_runs.c
    rows = db.execute(
        select(
            br.build_run_id,
            br.operation_id,
            br.command_id,
            br.source_kind,
            br.source_revision_id,
            br.source_commit,
            br.task_id,
            br.candidate_id,
            br.control_revision,
            br.accepted_at,
            br.fixed_inputs_json["definition"]["platform"].astext.label("platform"),
        ).where(br.project_id == ctx.project_id, br.build_run_id.in_(records.keys()))
    ).mappings().all()
    if not rows:
        return []
    ev = event_log.c
    contents = {
        r["command_id"]: r
        for r in db.execute(
            select(ev.command_id, ev.payload, ev.created_at).where(
                ev.event_id.in_([f"build-content-{r['command_id']}" for r in rows])
            )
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
        if content_row is None and head is None and row["task_id"] is not None and row["control_revision"] is not None:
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
        if row["source_kind"] == "source_revision":
            obj_name = clean_text(row["source_revision_id"], 160)
            summary_text = f"源码版本 {row['source_revision_id']}（{row['source_commit'][:12]}）镜像构建（{platform}）"
            extra = {"owner_name": ctx.project_name}
        else:
            obj_name = clean_text(row["candidate_id"], 160)
            summary_text = f"候选 {row['candidate_id']} 镜像构建（{platform}）"
            extra = {}
        items.append(
            ProjectOperationSummary(
                **operation_fields(records[row["build_run_id"]]),
                **extra,
                object_id=row["build_run_id"],
                object_name=obj_name,
                action="build",
                state=state,
                code=code,
                summary=clean_text(summary_text, 512),
                created_at=to_utc(row["accepted_at"]),
                updated_at=updated,
            )
        )
    return items


def collect_workspace_operations(db, ctx: CollectorContext, records: OperationRecords) -> list[ProjectOperationSummary]:
    ev = event_log.c
    rows = db.execute(
        select(ev.event_id, ev.command_id, ev.aggregate_id.label("workspace_id"), ev.payload, ev.created_at).where(
            ev.project_id == ctx.project_id,
            ev.event_id.in_(records.keys()),
            ev.schema_version == WORKSPACE_OPERATION_SCHEMA,
            ev.event_type == "workspace.operation_accepted",
        )
    ).mappings().all()
    if not rows:
        return []
    receipts = {
        r["command_id"]: r
        for r in db.execute(
            select(ev.command_id, ev.payload, ev.created_at).where(
                ev.event_id.in_([f"workspace-receipt-{r['command_id']}" for r in rows])
            )
        ).mappings().all()
    }
    items: list[ProjectOperationSummary] = []
    for row in rows:
        payload = row["payload"] or {}
        result, req = payload.get("result") or {}, payload.get("request") or {}
        ws_kind = str(result.get("kind") or "mutate")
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
        items.append(
            ProjectOperationSummary(
                **operation_fields(records[row["event_id"]]),
                object_id=obj_id,
                object_name=obj_name,
                action=clean_text(ws_kind, 64),
                state="registered" if rec_row is not None else "accepted",
                code=code,
                summary=clean_text(summary_text, 512),
                created_at=to_utc(row["created_at"]),
                updated_at=to_utc(rec_row["created_at"]) if rec_row else None,
            )
        )
    return items


def collect_development_operations(db, ctx: CollectorContext, records: OperationRecords) -> list[ProjectOperationSummary]:
    op, env = dev_ops.c, dev_envs.c
    rows = db.execute(
        select(
            op.operation_id,
            op.environment_id,
            op.workspace_id,
            op.action,
            op.operation_state,
            op.accepted_at,
            op.closed_at,
            op.observation_json,
            env.profile_revision,
            env.state.label("environment_state"),
        )
        .select_from(dev_ops.join(dev_envs, env.environment_id == op.environment_id))
        .where(op.project_id == ctx.project_id, op.operation_id.in_(records.keys()))
    ).mappings().all()
    if not rows:
        return []
    ev = event_log.c
    env_ids = tuple(dict.fromkeys(row["environment_id"] for row in rows))
    diag_by_op: dict[str, dict[str, Any]] = {}
    for ev_row in db.execute(
        select(ev.payload).where(
            ev.project_id == ctx.project_id,
            ev.aggregate_kind == "workspace_development_environment",
            ev.aggregate_id.in_(env_ids),
            ev.event_type == PREFLIGHT_EVENT_TYPE,
        ).order_by(ev.created_at.desc())
    ).mappings().all():
        diag = parse_development_diagnostic(ev_row["payload"])
        if diag is not None and isinstance(diag.get("operation_id"), str):
            diag_by_op.setdefault(diag["operation_id"], diag)

    items: list[ProjectOperationSummary] = []
    for row in rows:
        obs_json = row["observation_json"]
        inline_diag = parse_development_diagnostic(obs_json)
        diagnostic = inline_diag or diag_by_op.get(row["operation_id"])
        failure_code = (
            obs_json.get("failure_code")
            if isinstance(obs_json, dict) and isinstance(obs_json.get("failure_code"), str)
            else None
        )
        presentation = format_development_operation_presentation(
            action=row["action"],
            profile_revision=row["profile_revision"],
            operation_state=row["operation_state"],
            environment_state=row["environment_state"],
            failure_code=failure_code,
            diagnostic=diagnostic,
        )
        items.append(
            ProjectOperationSummary(
                **operation_fields(records[row["operation_id"]]),
                object_id=row["workspace_id"],
                object_name=clean_text(row["environment_id"], 160),
                action=clean_text(row["action"], 64),
                state=row["operation_state"],
                code=presentation["code"],
                summary=presentation["summary"],
                created_at=to_utc(row["accepted_at"]),
                updated_at=latest_utc(
                    row["closed_at"],
                    diagnostic.get("recorded_at") if diagnostic else None,
                ),
            )
        )
    return items


def collect_source_operations(db, ctx: CollectorContext, records: OperationRecords) -> list[ProjectOperationSummary]:
    si = repository_operations.c
    rows = db.execute(
        select(
            si.operation_id,
            si.repository_id,
            si.spec_json["kind"].astext.label("source_kind"),
            si.spec_json["repository_url"].astext.label("repository_url"),
            si.spec_json["git_ref"].astext.label("git_ref"),
            si.accepted_at,
            si.registered_at,
            si.failure_code,
            si.failed_at,
        ).where(si.project_id == ctx.project_id, si.operation_id.in_(records.keys()))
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
        items.append(
            ProjectOperationSummary(
                **operation_fields(records[row["operation_id"]]),
                owner_name=ctx.project_name,
                object_id=row["repository_id"],
                object_name=clean_text(repo or source_kind, 160),
                action=clean_text(source_kind, 64),
                state=state,
                code=clean_text(code, 128),
                summary=clean_text(summary, 512),
                created_at=to_utc(row["accepted_at"]),
                updated_at=to_utc(updated),
            )
        )
    return items


def collect_source_push_operations(db, ctx: CollectorContext, records: OperationRecords) -> list[ProjectOperationSummary]:
    items: list[ProjectOperationSummary] = []
    for view in read_push_views(db, ctx.project_id, limit=len(records), operation_ids=tuple(records)):
        summary = f"推送 {view.source_branch} -> {view.remote_branch}" + (f"：{view.detail}" if view.detail else "")
        items.append(
            ProjectOperationSummary(
                **operation_fields(records[view.operation_id]),
                owner_name=ctx.project_name,
                object_id=view.source_id,
                object_name=clean_text(view.repository_url, 160),
                action=view.trigger,
                state=view.state,
                code=view.code,
                summary=clean_text(summary, 512),
                created_at=to_utc(view.accepted_at),
                updated_at=to_utc(view.finished_at),
            )
        )
    return items


def collect_github_actions_operations(db, ctx: CollectorContext, records: OperationRecords) -> list[ProjectOperationSummary]:
    op = github_actions_operations.c
    rows = db.execute(
        select(op.operation_id, op.record_json).where(
            op.project_id == ctx.project_id,
            op.operation_id.in_(records.keys()),
        )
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
        items.append(
            ProjectOperationSummary(
                **operation_fields(records[row["operation_id"]]),
                owner_name=ctx.project_name,
                object_id=clean_identifier(str(run_id)) if run_id is not None else None,
                object_name=clean_text(repo, 160),
                action=clean_text(rec.get("action"), 64),
                state=clean_text(state, 64) or "requested",
                code=code,
                summary=clean_text(summary, 512),
                created_at=to_utc(rec.get("created_at")) or ctx.now,
                updated_at=to_utc(rec.get("updated_at")),
            )
        )
    return items


def check_summary(operation, run: ProductCheck, owner_name=None) -> ProjectOperationSummary:
    return ProjectOperationSummary(
        **operation_fields(operation),
        owner_name=owner_name,
        object_id=run.subject_id,
        action=run.stage,
        state=run.state,
        code=clean_text(run.reason_code, 128),
        summary=f"集成验收 · {run.subject_id}",
        created_at=to_utc(operation["created_at"]),
    )


def collect_check_operations(db, ctx: CollectorContext, records: OperationRecords) -> list[ProjectOperationSummary]:
    ev = event_log.c
    checks = db.execute(
        select(ev.command_id, ev.payload)
        .where(
            ev.project_id == ctx.project_id,
            ev.aggregate_kind == "product_check",
            ev.command_id.in_(records.keys()),
        )
        .distinct(ev.command_id)
        .order_by(ev.command_id, ev.created_at.desc(), ev.aggregate_version.desc())
    )
    return [
        check_summary(records[row.command_id], ProductCheck.model_validate(row.payload), ctx.project_name)
        for row in checks
    ]


def release_validation_summary(
    operation,
    record: ReleaseValidationRecord,
    owner_name=None,
    *,
    diagnostic: Mapping[str, Any] | None = None,
) -> ProjectOperationSummary:
    if record.state == "failed":
        reason_text = format_release_validation_reason(record.reason_code, diagnostic)
        summary_text = f"发布验证失败 · {record.source_revision_id}：{reason_text}"
    elif record.state == "running" and record.stage == "cleanup":
        reason_text = format_release_validation_reason(
            record.reason_code or "release_validation_cleanup_unconfirmed", diagnostic,
        )
        summary_text = f"发布验证清理待核对 · {record.source_revision_id}：{reason_text}"
    elif record.state == "revoked":
        reason_text = format_release_validation_reason(
            record.revoked_reason or "release_validation_revoked", diagnostic,
        )
        summary_text = f"发布验证已撤销 · {record.source_revision_id}：{reason_text}"
    else:
        summary_text = f"发布验证 · {record.source_revision_id}（{record.build_operation_id}）"
    return ProjectOperationSummary(
        **operation_fields(operation),
        owner_name=owner_name,
        object_id=record.build_operation_id,
        object_name=clean_text(record.source_revision_id, 160),
        delivery_id=record.delivery_id,
        action=record.stage,
        state=record.state,
        code=clean_text(record.revoked_reason or record.reason_code, 128),
        summary=clean_text(summary_text, 512),
        created_at=to_utc(record.created_at),
        updated_at=to_utc(record.finished_at or record.updated_at),
    )


def collect_release_validation_operations(
    db, ctx: CollectorContext, records: OperationRecords,
) -> list[ProjectOperationSummary]:
    rv = release_validations.c
    keys = tuple(records.keys())
    if not keys:
        return []
    rows = db.execute(
        select(release_validations).where(
            rv.project_id == ctx.project_id,
            or_(rv.operation_id.in_(keys), rv.command_id.in_(keys)),
        )
    ).mappings().all()
    parsed: list[tuple[Any, ReleaseValidationRecord]] = []
    for row in rows:
        operation = records.get(row["operation_id"]) or records.get(row["command_id"])
        if operation is None:
            continue
        payload = dict(row["value_json"])
        payload.update({
            "state": row["state"],
            "stage": row["stage"],
            "revoked_at": row["revoked_at"],
            "revoked_reason": row["revoked_reason"],
            "updated_at": row["updated_at"],
            "finished_at": row["finished_at"],
        })
        parsed.append((operation, ReleaseValidationRecord.model_validate(payload)))
    diag_op_ids = tuple(
        rec.operation_id
        for _, rec in parsed
        if rec.state == "failed" or (rec.state == "running" and rec.stage == "cleanup")
    )
    diagnostics = load_release_validation_diagnostics(db, ctx.project_id, diag_op_ids) if diag_op_ids else {}
    return [
        release_validation_summary(
            operation,
            record,
            ctx.project_name,
            diagnostic=diagnostics.get(record.operation_id),
        )
        for operation, record in parsed
    ]
