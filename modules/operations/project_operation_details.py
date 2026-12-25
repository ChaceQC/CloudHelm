"""工程、源码与 GitHub Actions 类项目级操作的单 ID 详情加载，复用领域视图构造函数。"""

from __future__ import annotations

import re

from sqlalchemy import select

from modules.delivery.queries import build_view, read_build_intent
from modules.delivery.tables import build_runs
from modules.identity.actors import AuthoritativeResource
from modules.identity.authorization import authorize_current
from modules.integration.actions_tables import github_actions_operations
from modules.operations.project_operation_support import (
    clean_identifier,
    clean_text,
    fetch_project_name,
    fetch_task_titles,
    latest_utc,
    to_utc,
)
from modules.projects.source_import_tables import project_source_imports
from modules.projects.source_operations import import_view, read_import_intent
from modules.projects.source_push import (
    PUSH_ACCEPTED_EVENT,
    PUSH_AGGREGATE_KIND,
    PUSH_FINISHED_EVENT,
    _PushFinishedPayload,
    _PushIntentPayload,
)
from modules.projects.source_receipts import read_source_registration
from modules.sync.tables import event_log
from modules.workspaces.development_queries import read_development_operation_record
from modules.workspaces.development_tables import (
    workspace_development_environment_operations as dev_ops,
    workspace_development_environments as dev_envs,
)
from modules.workspaces.operations import read_workspace_operation
from modules.workspaces.queries import WorkspaceOperationView
from modules.workspaces.receipts import read_workspace_registration
from packages.contracts.p1.actions_operations import ActionsOperation
from packages.contracts.p1.development_environment import WorkspaceDevelopmentEnvironmentObservation
from packages.contracts.p1.project_operations import ProjectOperationDetailView, ProjectOperationSummary
from packages.contracts.p1.source_requests import SourcePushView
from packages.contracts.p1.workspace_development_requests import WorkspaceDevelopmentOperationView

_WORKSPACE_OP_RE = re.compile(r"^workspace-(materialize|mutate|candidate)-([0-9a-f]{32})$")


def _authorize_operation_query(uow, actor, project_id: str, operation_id: str, task_id: str) -> None:
    authorize_current(
        uow,
        actor,
        AuthoritativeResource(project_id, "operation", operation_id, task_id=task_id),
        "operation.query",
    )


def detail_build(uow, actor, project_id: str, operation_id: str) -> ProjectOperationDetailView | None:
    db = uow.connection
    row = db.execute(
        select(build_runs.c.task_id)
        .where(build_runs.c.project_id == project_id, build_runs.c.operation_id == operation_id)
    ).mappings().one_or_none()
    if row is None:
        return None
    _authorize_operation_query(uow, actor, project_id, operation_id, row["task_id"])
    _, record = read_build_intent(db, operation_id)
    view = build_view(db, record)
    titles = fetch_task_titles(db, project_id, (record.task_id,))
    obs = view.execution.observation if view.execution else None
    code = clean_text(obs.closure, 128) if obs else ("build_awaiting_executor" if view.state == "accepted" else None)
    updated = latest_utc(obs.observed_at if obs else None, view.content.observed_at if view.content else None)
    candidate_id = record.fixed_inputs.candidate.candidate_id
    summary = ProjectOperationSummary(
        operation_id=record.operation_id, kind="build", owner_kind="task", owner_id=record.task_id,
        owner_name=titles.get(record.task_id), object_id=record.build_run_id,
        object_name=clean_text(candidate_id, 160), task_id=record.task_id, action="build",
        state=view.state, code=code,
        summary=clean_text(f"候选 {candidate_id} 镜像构建（{record.fixed_inputs.definition.platform}）", 512),
        created_at=to_utc(record.accepted_at), updated_at=updated,
    )
    return ProjectOperationDetailView(summary=summary, detail=view.model_dump(mode="json"))


def detail_workspace(uow, actor, project_id: str, operation_id: str) -> ProjectOperationDetailView | None:
    match = _WORKSPACE_OP_RE.fullmatch(operation_id)
    if match is None:
        return None
    db, command_id, ev = uow.connection, match.group(2), event_log.c
    exists = db.scalar(
        select(ev.event_id).where(
            ev.event_id == f"workspace-intent-{command_id}",
            ev.project_id == project_id,
            ev.payload["result"]["operation_id"].astext == operation_id,
        )
    )
    if exists is None:
        return None
    intent, accepted_at = read_workspace_operation(db, operation_id)
    if intent.result.binding.project_id != project_id:
        return None
    _authorize_operation_query(uow, actor, project_id, operation_id, intent.result.task_id)
    registration = read_workspace_registration(db, intent)
    receipt_ts = (
        db.scalar(select(ev.created_at).where(ev.event_id == f"workspace-receipt-{command_id}"))
        if registration is not None else None
    )
    view = WorkspaceOperationView(
        result=intent.result, accepted_at=to_utc(accepted_at),
        state="registered" if registration else "accepted", registration=registration,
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
        operation_id=intent.result.operation_id, kind="workspace", owner_kind="workspace",
        owner_id=intent.result.workspace_id, owner_name=titles.get(intent.result.task_id),
        object_id=obj_id, object_name=obj_name, task_id=intent.result.task_id,
        action=clean_text(ws_kind, 64), state=view.state, code=code,
        summary=clean_text(summary_text, 512), created_at=to_utc(accepted_at), updated_at=to_utc(receipt_ts),
    )
    return ProjectOperationDetailView(summary=summary, detail=view.model_dump(mode="json"))


def detail_development(uow, actor, project_id: str, operation_id: str) -> ProjectOperationDetailView | None:
    db = uow.connection
    target = db.execute(
        select(dev_ops.c.task_id, dev_envs.c.profile_revision)
        .select_from(dev_ops.join(dev_envs, dev_envs.c.environment_id == dev_ops.c.environment_id))
        .where(dev_ops.c.project_id == project_id, dev_ops.c.operation_id == operation_id)
    ).mappings().one_or_none()
    if target is None:
        return None
    _authorize_operation_query(uow, actor, project_id, operation_id, target["task_id"])
    intent, _, row, result, accepted_at = read_development_operation_record(db, operation_id)
    observation = (
        None if row["observation_json"] is None
        else WorkspaceDevelopmentEnvironmentObservation.model_validate(row["observation_json"])
    )
    view = WorkspaceDevelopmentOperationView(
        result=result, accepted_environment_revision=intent.accepted_environment_revision,
        operation_state=row["operation_state"], accepted_at=to_utc(accepted_at),
        closed_at=to_utc(row["closed_at"]), observation=observation,
    )
    titles = fetch_task_titles(db, project_id, (row["task_id"],))
    summary = ProjectOperationSummary(
        operation_id=row["operation_id"], kind="development", owner_kind="development_environment",
        owner_id=row["environment_id"], owner_name=titles.get(row["task_id"]),
        object_id=row["workspace_id"], object_name=clean_text(row["environment_id"], 160),
        task_id=row["task_id"], action=clean_text(row["action"], 64), state=row["operation_state"],
        code=clean_text(observation.failure_code, 128) if observation else None,
        summary=clean_text(f"开发环境 {row['action']}（{target['profile_revision']}）", 512),
        created_at=to_utc(accepted_at), updated_at=to_utc(row["closed_at"]),
    )
    return ProjectOperationDetailView(summary=summary, detail=view.model_dump(mode="json"))


def detail_source(uow, actor, project_id: str, operation_id: str) -> ProjectOperationDetailView | None:
    db = uow.connection
    exists = db.scalar(
        select(project_source_imports.c.operation_id).where(
            project_source_imports.c.project_id == project_id,
            project_source_imports.c.operation_id == operation_id,
        )
    )
    if exists is None:
        return None
    row, spec = read_import_intent(db, operation_id)
    view = import_view(row, spec, read_source_registration(db, row))
    summary_text = (
        "初始化空代码仓库"
        if view.source_kind == "empty_repo"
        else f"{view.source_kind}: {view.repository_url or ''} ({view.git_ref or ''})"
    )
    summary = ProjectOperationSummary(
        operation_id=view.operation_id, kind="source", owner_kind="project", owner_id=project_id,
        owner_name=fetch_project_name(db, project_id), object_id=view.source.source_id,
        object_name=clean_text(view.repository_url or view.source_kind, 160),
        action=clean_text(view.source_kind, 64), state=view.state, code=clean_text(view.code, 128),
        summary=clean_text(summary_text, 512), created_at=to_utc(view.accepted_at),
        updated_at=to_utc(row["registered_at"] or row["failed_at"]),
    )
    return ProjectOperationDetailView(summary=summary, detail=view.model_dump(mode="json"))


def detail_source_push(uow, actor, project_id: str, operation_id: str) -> ProjectOperationDetailView | None:
    db, ev = uow.connection, event_log.c
    rows = db.execute(
        select(ev.event_type, ev.payload, ev.created_at)
        .where(
            ev.project_id == project_id,
            ev.aggregate_kind == PUSH_AGGREGATE_KIND,
            ev.aggregate_id == operation_id,
        )
        .order_by(ev.aggregate_version.asc())
    ).mappings().all()
    accepted_row = next((r for r in rows if r["event_type"] == PUSH_ACCEPTED_EVENT), None)
    if accepted_row is None:
        return None
    intent = _PushIntentPayload.model_validate(accepted_row["payload"])
    finished_row = next((r for r in rows if r["event_type"] == PUSH_FINISHED_EVENT), None)
    done = _PushFinishedPayload.model_validate(finished_row["payload"]) if finished_row else None
    view = SourcePushView(
        operation_id=intent.operation_id, command_id=intent.command_id, project_id=intent.project_id,
        source_id=intent.source.source_id,
        trigger="auto_merge" if intent.trigger == "auto_merge" else "manual",
        source_branch=intent.source_branch, remote_branch=intent.remote_branch,
        repository_url=intent.repository_url, credential_id=intent.credential_id,
        force_with_lease=intent.force_with_lease, state=done.state if done else "accepted",
        code=done.code if done else "source_push_awaiting_executor",
        pushed_commit=done.pushed_commit if done else None, detail=done.detail if done else None,
        accepted_at=to_utc(intent.accepted_at) or to_utc(accepted_row["created_at"]),
        finished_at=to_utc(done.finished_at) if done else None,
    )
    summary_text = f"推送 {view.source_branch} -> {view.remote_branch}" + (f"：{view.detail}" if view.detail else "")
    summary = ProjectOperationSummary(
        operation_id=view.operation_id, kind="source_push", owner_kind="project", owner_id=project_id,
        owner_name=fetch_project_name(db, project_id), object_id=view.source_id,
        object_name=clean_text(view.repository_url, 160), action=view.trigger, state=view.state,
        code=clean_text(view.code, 128), summary=clean_text(summary_text, 512),
        created_at=to_utc(view.accepted_at), updated_at=to_utc(view.finished_at),
    )
    return ProjectOperationDetailView(summary=summary, detail=view.model_dump(mode="json"))


def detail_github_actions(uow, actor, project_id: str, operation_id: str) -> ProjectOperationDetailView | None:
    db = uow.connection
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
        operation_id=view.operation_id, kind="github_actions", owner_kind="project", owner_id=project_id,
        owner_name=fetch_project_name(db, project_id),
        object_id=clean_identifier(str(view.run_id)) if view.run_id is not None else None,
        object_name=clean_text(view.target.repository, 160), action=view.action, state=state, code=code,
        summary=clean_text(summary_text, 512), created_at=to_utc(view.created_at), updated_at=to_utc(view.updated_at),
    )
    return ProjectOperationDetailView(summary=summary, detail=view.model_dump(mode="json"))
