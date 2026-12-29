"""工程、源码与 GitHub Actions 类项目级操作的单 ID 详情加载，复用领域视图构造函数。"""

from __future__ import annotations

from sqlalchemy import or_, select

from modules.builds.queries import build_view, read_build_intent
from modules.integration.actions_tables import github_actions_operations
from modules.integration.product_checks import last_check
from modules.queries.project_operation_collectors import check_summary, release_validation_summary
from modules.queries.project_operation_support import (
    clean_identifier,
    clean_text,
    fetch_project_name,
    fetch_task_titles,
    format_development_operation_presentation,
    latest_utc,
    load_release_validation_diagnostics,
    operation_fields,
    to_utc,
)
from modules.releases.tables import release_validations
from modules.repositories.operations import import_view, read_import_intent
from modules.repositories.push import read_push_views
from modules.repositories.receipts import read_source_registration
from modules.sandboxes.development_queries import (
    PREFLIGHT_EVENT_TYPE,
    parse_development_diagnostic,
    parse_development_observation,
    read_development_operation_record,
)
from modules.sandboxes.development_tables import (
    workspace_development_environment_operations as dev_ops,
    workspace_development_environments as dev_envs,
)
from modules.sync.tables import event_log
from modules.workspaces.operations import read_workspace_operation
from modules.workspaces.queries import WorkspaceOperationView
from modules.workspaces.receipts import read_workspace_registration
from packages.contracts.integration.actions import ActionsOperation
from packages.contracts.queries.project_operations import ProjectOperationDetailView, ProjectOperationSummary
from packages.contracts.releases.validations import ReleaseValidationRecord
from packages.contracts.sandboxes.development_requests import WorkspaceDevelopmentOperationView


def detail_build(db, operation) -> ProjectOperationDetailView:
    project_id = operation["project_id"]
    _, record = read_build_intent(db, operation["operation_id"])
    view = build_view(db, record)
    obs = view.execution.observation if view.execution else None
    code = clean_text(obs.closure, 128) if obs else ("build_awaiting_executor" if view.state == "accepted" else None)
    updated = latest_utc(obs.observed_at if obs else None, view.content.observed_at if view.content else None)
    platform = record.fixed_inputs.definition.platform
    if record.source_kind == "source_revision":
        owner_name = fetch_project_name(db, project_id)
        obj_name = clean_text(record.source_revision_id, 160)
        summary_text = f"源码版本 {record.source_revision_id}（{record.source_commit[:12]}）镜像构建（{platform}）"
    else:
        titles = fetch_task_titles(db, project_id, (record.task_id,))
        owner_name = titles.get(record.task_id)
        candidate_id = record.fixed_inputs.candidate.candidate_id
        obj_name = clean_text(candidate_id, 160)
        summary_text = f"候选 {candidate_id} 镜像构建（{platform}）"
    summary = ProjectOperationSummary(
        **operation_fields(operation),
        owner_name=owner_name,
        object_id=record.build_run_id,
        object_name=obj_name,
        action="build",
        state=view.state,
        code=code,
        summary=clean_text(summary_text, 512),
        created_at=to_utc(record.accepted_at),
        updated_at=updated,
    )
    return ProjectOperationDetailView(summary=summary, detail=view.model_dump(mode="json"))


def detail_workspace(db, operation) -> ProjectOperationDetailView:
    project_id, command_id = operation["project_id"], operation["command_id"]
    intent, accepted_at = read_workspace_operation(db, operation["operation_id"])
    registration = read_workspace_registration(db, intent)
    receipt_ts = (
        db.scalar(select(event_log.c.created_at).where(event_log.c.event_id == f"workspace-receipt-{command_id}"))
        if registration is not None
        else None
    )
    view = WorkspaceOperationView(
        result=intent.result,
        accepted_at=to_utc(accepted_at),
        state="registered" if registration else "accepted",
        registration=registration,
    )
    titles = fetch_task_titles(db, project_id, (intent.result.task_id,))
    ws_kind, code = intent.result.kind, None
    if ws_kind == "mutate":
        summary_text = f"工作区文件操作 {intent.request.action}: {intent.request.path}"
        obj_id, obj_name = intent.result.workspace_id, clean_text(intent.request.path, 160)
        if registration is not None:
            code = clean_text(getattr(registration.receipt, "outcome", None), 128)
    elif ws_kind == "candidate":
        cand_id = (
            registration.receipt.snapshot.candidate_id
            if registration is not None and hasattr(registration.receipt, "snapshot")
            else f"candidate-{command_id}"
        )
        summary_text = f"提交工作区候选 {cand_id}"
        obj_id, obj_name = clean_identifier(cand_id) or intent.result.workspace_id, clean_text(cand_id, 160)
    else:
        summary_text = f"准备并检出工作区 {intent.result.workspace_id}"
        obj_id, obj_name = intent.result.workspace_id, clean_text(intent.result.workspace_id, 160)
    summary = ProjectOperationSummary(
        **operation_fields(operation),
        owner_name=titles.get(intent.result.task_id),
        object_id=obj_id,
        object_name=obj_name,
        action=clean_text(ws_kind, 64),
        state=view.state,
        code=code,
        summary=clean_text(summary_text, 512),
        created_at=to_utc(accepted_at),
        updated_at=to_utc(receipt_ts),
    )
    return ProjectOperationDetailView(summary=summary, detail=view.model_dump(mode="json"))


def detail_development(db, operation) -> ProjectOperationDetailView | None:
    project_id, operation_id = operation["project_id"], operation["record_id"]
    target = db.execute(
        select(
            dev_envs.c.profile_revision,
            dev_envs.c.state.label("environment_state"),
        )
        .select_from(dev_ops.join(dev_envs, dev_envs.c.environment_id == dev_ops.c.environment_id))
        .where(dev_ops.c.project_id == project_id, dev_ops.c.operation_id == operation_id)
    ).mappings().one_or_none()
    if target is None:
        return None
    intent, _, row, result, accepted_at = read_development_operation_record(db, operation_id)
    observation = parse_development_observation(row["observation_json"])
    diagnostic = parse_development_diagnostic(row["observation_json"])
    if diagnostic is None:
        ev = event_log.c
        for ev_payload in db.scalars(
            select(ev.payload).where(
                ev.project_id == project_id,
                ev.aggregate_kind == "workspace_development_environment",
                ev.aggregate_id == row["environment_id"],
                ev.aggregate_version == intent.accepted_environment_revision,
                ev.event_type == PREFLIGHT_EVENT_TYPE,
            ).order_by(ev.created_at.desc()).limit(4)
        ).all():
            parsed = parse_development_diagnostic(ev_payload)
            if parsed is not None and parsed.get("operation_id") == operation_id:
                diagnostic = parsed
                break
    view = WorkspaceDevelopmentOperationView(
        result=result,
        accepted_environment_revision=intent.accepted_environment_revision,
        operation_state=row["operation_state"],
        accepted_at=to_utc(accepted_at),
        closed_at=to_utc(row["closed_at"]),
        observation=observation,
    )
    presentation = format_development_operation_presentation(
        action=row["action"],
        profile_revision=target["profile_revision"],
        operation_state=row["operation_state"],
        environment_state=target["environment_state"],
        failure_code=observation.failure_code if observation else None,
        diagnostic=diagnostic,
    )
    titles = fetch_task_titles(db, project_id, (row["task_id"],))
    summary = ProjectOperationSummary(
        **operation_fields(operation),
        owner_name=titles.get(row["task_id"]),
        object_id=row["workspace_id"],
        object_name=clean_text(row["environment_id"], 160),
        action=clean_text(row["action"], 64),
        state=row["operation_state"],
        code=presentation["code"],
        summary=presentation["summary"],
        created_at=to_utc(accepted_at),
        updated_at=latest_utc(
            row["closed_at"],
            diagnostic.get("recorded_at") if diagnostic else None,
        ),
    )
    detail_payload = view.model_dump(mode="json")
    detail_payload.update({
        "environment_state": target["environment_state"],
        "phase": presentation["phase"],
        "phase_label": presentation["phase_label"],
        "error_code": presentation["error_code"],
        "error_summary": presentation["error_summary"],
    })
    if diagnostic is not None:
        detail_payload["diagnostic"] = diagnostic
    return ProjectOperationDetailView(summary=summary, detail=detail_payload)


def detail_source(db, operation) -> ProjectOperationDetailView:
    project_id = operation["project_id"]
    row, spec = read_import_intent(db, operation["record_id"])
    view = import_view(row, spec, read_source_registration(db, row))
    summary_text = (
        "初始化空代码仓库"
        if view.source_kind == "empty_repo"
        else f"{view.source_kind}: {view.repository_url or ''} ({view.git_ref or ''})"
    )
    summary = ProjectOperationSummary(
        **operation_fields(operation),
        owner_name=fetch_project_name(db, project_id),
        object_id=view.source.source_id,
        object_name=clean_text(view.repository_url or view.source_kind, 160),
        action=clean_text(view.source_kind, 64),
        state=view.state,
        code=clean_text(view.code, 128),
        summary=clean_text(summary_text, 512),
        created_at=to_utc(view.accepted_at),
        updated_at=to_utc(row["registered_at"] or row["failed_at"]),
    )
    return ProjectOperationDetailView(summary=summary, detail=view.model_dump(mode="json"))


def detail_source_push(db, operation) -> ProjectOperationDetailView | None:
    project_id = operation["project_id"]
    views = read_push_views(db, project_id, operation_ids=(operation["record_id"],), limit=1)
    if not views:
        return None
    view = views[0]
    summary_text = f"推送 {view.source_branch} -> {view.remote_branch}" + (f"：{view.detail}" if view.detail else "")
    summary = ProjectOperationSummary(
        **operation_fields(operation),
        owner_name=fetch_project_name(db, project_id),
        object_id=view.source_id,
        object_name=clean_text(view.repository_url, 160),
        action=view.trigger,
        state=view.state,
        code=clean_text(view.code, 128),
        summary=clean_text(summary_text, 512),
        created_at=to_utc(view.accepted_at),
        updated_at=to_utc(view.finished_at),
    )
    return ProjectOperationDetailView(summary=summary, detail=view.model_dump(mode="json"))


def detail_github_actions(db, operation) -> ProjectOperationDetailView | None:
    project_id, operation_id = operation["project_id"], operation["record_id"]
    raw = db.scalar(
        select(github_actions_operations.c.record_json).where(
            github_actions_operations.c.project_id == project_id,
            github_actions_operations.c.operation_id == operation_id,
        )
    )
    if raw is None:
        return None
    view = ActionsOperation.model_validate(raw)
    state, code = "requested", None
    if view.result is not None:
        code = clean_text(view.result.reason, 128)
        if view.result.state == "matched":
            state = (
                view.result.conclusion
                if view.result.status == "completed" and view.result.conclusion
                else (view.result.status or "matched")
            )
        else:
            state = view.result.state
    summary_text = f"GitHub Actions {view.target.repository} #{view.target.workflow_id}"
    if view.run_id is not None:
        summary_text += f" (run {view.run_id})"
    summary = ProjectOperationSummary(
        **operation_fields(operation),
        owner_name=fetch_project_name(db, project_id),
        object_id=clean_identifier(str(view.run_id)) if view.run_id is not None else None,
        object_name=clean_text(view.target.repository, 160),
        action=view.action,
        state=state,
        code=code,
        summary=clean_text(summary_text, 512),
        created_at=to_utc(view.created_at),
        updated_at=to_utc(view.updated_at),
    )
    return ProjectOperationDetailView(summary=summary, detail=view.model_dump(mode="json"))


def detail_check(db, operation) -> ProjectOperationDetailView | None:
    run = last_check(
        db,
        event_log.c.project_id == operation["project_id"],
        event_log.c.command_id == operation["record_id"],
    )
    if run is None:
        return None
    if operation["owner_kind"] == "task":
        owner_name = fetch_task_titles(db, run.project_id, (run.task_id,)).get(run.task_id)
    else:
        owner_name = fetch_project_name(db, run.project_id)
    return ProjectOperationDetailView(
        summary=check_summary(operation, run, owner_name),
        detail=run.model_dump(mode="json", exclude={"configuration"}),
    )


def detail_release_validation(db, operation) -> ProjectOperationDetailView | None:
    rv = release_validations.c
    row = db.execute(
        select(release_validations)
        .where(
            rv.project_id == operation["project_id"],
            or_(
                rv.operation_id == operation["operation_id"],
                rv.operation_id == operation["record_id"],
                rv.command_id == operation["record_id"],
            ),
        )
        .limit(1)
    ).mappings().one_or_none()
    if row is None:
        return None
    payload = dict(row["value_json"])
    payload.update({
        "state": row["state"],
        "stage": row["stage"],
        "revoked_at": row["revoked_at"],
        "revoked_reason": row["revoked_reason"],
        "updated_at": row["updated_at"],
        "finished_at": row["finished_at"],
    })
    record = ReleaseValidationRecord.model_validate(payload)
    if operation["owner_kind"] == "task" and record.task_id is not None:
        owner_name = fetch_task_titles(db, record.project_id, (record.task_id,)).get(record.task_id)
    else:
        owner_name = fetch_project_name(db, record.project_id)
    diagnostic = load_release_validation_diagnostics(
        db, record.project_id, (record.operation_id,),
    ).get(record.operation_id)
    detail_payload = record.model_dump(mode="json", exclude={"verification_configuration"})
    if diagnostic is not None:
        detail_payload["diagnostic"] = diagnostic
    return ProjectOperationDetailView(
        summary=release_validation_summary(operation, record, owner_name, diagnostic=diagnostic),
        detail=detail_payload,
    )
