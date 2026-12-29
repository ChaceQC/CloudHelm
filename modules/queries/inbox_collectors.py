"""项目待办聚合批量数据采集器：负责任务、交付计划、缺配置与故障待办的批量预加载。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from sqlalchemy import DateTime, and_, func, select

from database.json_access import json_bool, json_int, json_path, json_text
from modules.common.text_safety import safe_context_text, secret_context_path
from modules.agent_runtime.tables import agent_runs, agent_sessions
from modules.common.errors import TaskBoundaryError
from modules.tasks.tables import task_declarations, tasks, work_items
from modules.delivery.deployment_store import binding_target_id, plan_binding_id
from modules.delivery.deployment_tables import (
    delivery_config_todos, delivery_targets, deployment_approvals,
    deployment_plans, environment_bindings, target_observations,
)
from modules.delivery.target_facts import current_executor_observation
from modules.operations.investigation_tables import incident_investigation_runs, incident_investigations
from modules.operations.response_tables import incident_remediation_states
from modules.operations.tables import incidents
from modules.queries._helpers import resolve_plan_delivery_ids_batch, scoped_agent_task_id
from modules.queries._task_stage_batch import TaskBatchState, batch_derive_task_states
from modules.releases.tables import releases
from modules.compose.validation_recipe import delivery_digest
from modules.repositories.tables import source_revisions
from modules.sync.tables import event_log
from modules.workspaces.handoff_tables import workspace_handoffs
from modules.workspaces.tables import current_workspaces as workspaces
from packages.contracts.deployments.readiness import DeploymentReadiness
from packages.contracts.deployments.records import DeploymentPlan, ReleaseManifest, TargetObservation
from packages.contracts.operations.incidents import Incident
from packages.contracts.operations.investigation import DiagnosisReport

MAX_INBOX_TASKS = 100
MAX_INBOX_SECTION = 64


@dataclass(frozen=True, slots=True)
class TaskInboxBundle:
    task_rows: Sequence[Mapping[str, Any]]
    batch_states: Mapping[str, TaskBatchState]
    truncated: bool


@dataclass(frozen=True, slots=True)
class PendingPlanBundle:
    parsed_plans: list[tuple[Mapping[str, Any], DeploymentPlan]]
    releases_by_id: dict[str, ReleaseManifest]
    readiness_by_plan: dict[str, DeploymentReadiness]
    task_contexts: dict[str, tuple[str, str | None, tuple[str, ...], tuple[str, ...]]]
    branches_by_srev: dict[str, str]
    truncated: bool


@dataclass(frozen=True, slots=True)
class ConfigTodoBundle:
    todo_rows: Sequence[Mapping[str, Any]]
    truncated: bool


@dataclass(frozen=True, slots=True)
class IncidentInboxBundle:
    parsed_items: list[Incident]
    reports: list[DiagnosisReport | None]
    resolved_release_ids: list[str | None]
    latest_run_by_incident: dict[str, Mapping[str, Any]]
    remediation_by_incident: dict[str, Mapping[str, Any]]
    releases_by_id: dict[str, ReleaseManifest]
    obs_by_binding: dict[str, TargetObservation]
    resolved_deliveries: Sequence[str | None]
    truncated: bool


def trim_text(text: str | None, limit: int) -> str:
    cleaned = " ".join((text or "").split())
    if not cleaned:
        return "待查看详情"
    return cleaned if len(cleaned) <= limit else cleaned[: limit - 1] + "…"


def load_releases_batch(connection, project_id: str, release_ids: Sequence[str]) -> dict[str, ReleaseManifest]:
    unique_ids = tuple(dict.fromkeys(rid for rid in release_ids if rid))
    if not unique_ids:
        return {}
    loaded: dict[str, ReleaseManifest] = {}
    for row in connection.execute(
        select(releases.c.release_id, releases.c.digest, releases.c.value_json)
        .where(releases.c.project_id == project_id, releases.c.release_id.in_(unique_ids))
    ).mappings():
        try:
            manifest = ReleaseManifest.model_validate(row["value_json"])
            if manifest.release_id != row["release_id"] or delivery_digest(manifest) != row["digest"]:
                raise ValueError
        except ValueError:
            raise TaskBoundaryError("delivery_object_invalid") from None
        loaded[row["release_id"]] = manifest
    if any(rid not in loaded for rid in unique_ids):
        raise TaskBoundaryError("delivery_object_not_found", status_code=404)
    return loaded


def load_plan_readiness_batch(connection, project_id: str, plan_ids: Sequence[str]) -> dict[str, DeploymentReadiness]:
    unique_ids = tuple(dict.fromkeys(pid for pid in plan_ids if pid))
    if not unique_ids:
        return {}
    ev = event_log.c
    loaded: dict[str, DeploymentReadiness] = {}
    for row in connection.execute(
        select(ev.aggregate_id, ev.payload)
        .where(
            ev.project_id == project_id, ev.aggregate_kind == "deployment_plan",
            ev.aggregate_id.in_(unique_ids), ev.event_type == "deployment.readiness_checked",
        )
        .distinct(ev.aggregate_id)
        .order_by(ev.aggregate_id, ev.aggregate_version.desc(), ev.created_at.desc())
    ).mappings():
        if row["payload"] is not None:
            loaded[row["aggregate_id"]] = DeploymentReadiness.model_validate(row["payload"])
    return loaded


def load_task_titles_batch(connection, project_id: str, task_ids: Sequence[str], title_cache: dict[str, str]) -> None:
    missing = tuple(dict.fromkeys(tid for tid in task_ids if tid and tid not in title_cache))
    if not missing:
        return
    t, td = tasks.c, task_declarations.c
    for row in connection.execute(
        select(t.task_id, func.coalesce(t.display_title, json_text(td.declaration_json, "title")).label("title"))
        .select_from(tasks.join(task_declarations, td.declaration_id == t.declaration_id))
        .where(t.project_id == project_id, t.task_id.in_(missing))
    ).mappings():
        tid = row["task_id"]
        title_cache[tid] = trim_text(safe_context_text(row["title"]), 160) if row["title"] else tid
    for tid in missing:
        title_cache.setdefault(tid, tid)


def load_current_observations_batch(connection, project_id: str, binding_ids: Sequence[str]) -> dict[str, TargetObservation]:
    unique_ids = tuple(dict.fromkeys(bid for bid in binding_ids if bid))
    if not unique_ids:
        return {}
    obs, dt = target_observations.c, delivery_targets.c
    loaded: dict[str, TargetObservation] = {}
    for row in connection.execute(
        select(target_observations)
        .select_from(target_observations.join(delivery_targets, current_executor_observation(project_id)))
        .where(obs.binding_id.in_(unique_ids), json_text(dt.executor_reconciliation, "pending").is_(None))
        .distinct(obs.binding_id)
        .order_by(obs.binding_id, obs.observed_at.desc(), obs.observation_id.desc())
    ).mappings():
        bid = row["binding_id"]
        value = TargetObservation.model_validate(row["value_json"])
        if delivery_digest(value) != row["digest"] or value.binding_id != bid:
            raise TaskBoundaryError("target_observation_invalid")
        loaded[bid] = value.model_copy(update={"observed_at": row["observed_at"]})
    return loaded


def _load_task_declarations_and_assignments(
    connection, project_id: str, unique_ids: tuple[str, ...], title_cache: dict[str, str],
) -> tuple[dict[str, str | None], dict[str, dict[str, dict[str, Any]]], tuple[str, ...]]:
    t, td = tasks.c, task_declarations.c
    decl_by_task: dict[str, str] = {}
    goals_by_task: dict[str, str | None] = {}
    for row in connection.execute(
        select(
            t.task_id, t.declaration_id,
            func.coalesce(t.display_title, json_text(td.declaration_json, "title")).label("title"),
            json_text(td.declaration_json, "goal").label("goal"),
        )
        .select_from(tasks.join(task_declarations, td.declaration_id == t.declaration_id))
        .where(t.project_id == project_id, t.task_id.in_(unique_ids))
    ).mappings():
        tid = row["task_id"]
        decl_by_task[tid] = row["declaration_id"]
        title_cache[tid] = trim_text(safe_context_text(row["title"]), 160) if row["title"] else tid
        goals_by_task[tid] = trim_text(safe_context_text(row["goal"]), 256) if row["goal"] else None

    items = work_items.c
    assignments_by_task: dict[str, dict[str, dict[str, Any]]] = {tid: {} for tid in unique_ids}
    all_assignment_item_ids: list[str] = []
    for row in connection.execute(
        select(
            items.task_id, items.declaration_id, items.work_item_id,
            json_path(items.run_requirements_json, "assignment").label("assignment"),
        )
        .where(items.task_id.in_(unique_ids), items.state.in_(("submitted", "accepted")))
        .order_by(items.task_id, items.work_item_id)
    ).mappings():
        tid = row["task_id"]
        if row["declaration_id"] != decl_by_task.get(tid):
            continue
        assignment = row["assignment"] or {}
        if assignment and (assignment.get("transferred_to") or assignment.get("key") == "integration"):
            continue
        assignments_by_task[tid][row["work_item_id"]] = assignment
        all_assignment_item_ids.append(row["work_item_id"])
    return goals_by_task, assignments_by_task, tuple(dict.fromkeys(all_assignment_item_ids))


def _load_developer_highlights(
    connection, unique_ids: tuple[str, ...], unique_item_ids: tuple[str, ...],
    assignments_by_task: Mapping[str, Mapping[str, dict[str, Any]]],
) -> dict[str, list[str]]:
    highlights: dict[str, list[str]] = {tid: [] for tid in unique_ids}
    if not unique_item_ids:
        return highlights
    runs, sessions = agent_runs.c, agent_sessions.c
    item_id_expr = json_text(runs.start_json, "context", "work_item_id")
    for row in connection.execute(
        select(sessions.task_id, item_id_expr.label("work_item_id"), json_text(runs.result_json, "handoff", "summary").label("summary"))
        .select_from(agent_runs.join(agent_sessions, sessions.session_id == runs.session_id))
        .where(
            sessions.task_id.in_(unique_ids), sessions.deleted_at.is_(None), item_id_expr.in_(unique_item_ids),
            runs.state == "succeeded", json_text(runs.start_json, "policy", "role") == "developer",
            json_text(runs.result_json, "turn", "reason_code") == "agent_candidate_ready",
        )
        .distinct(sessions.task_id, item_id_expr)
        .order_by(sessions.task_id, item_id_expr, runs.created_at.desc(), runs.run_id.desc())
    ).mappings():
        tid, wid, summary = row["task_id"], row["work_item_id"], row["summary"]
        task_assignments = assignments_by_task.get(tid, {})
        if not summary or wid not in task_assignments or len(highlights[tid]) >= 6:
            continue
        key = task_assignments[wid].get("key")
        text = f"[{key}] {summary}" if key and len(task_assignments) > 1 else summary
        highlights[tid].append(trim_text(safe_context_text(text), 220))
    return highlights


def _load_workspace_edit_paths(
    connection, project_id: str, unique_ids: tuple[str, ...], unique_item_ids: tuple[str, ...],
    assignments_by_task: Mapping[str, Mapping[str, dict[str, Any]]],
) -> tuple[dict[str, list[tuple[str, str]]], dict[str, list[tuple[str, str]]]]:
    edits_by_task: dict[str, list[tuple[str, str]]] = {tid: [] for tid in unique_ids}
    returned_by_task: dict[str, list[tuple[str, str]]] = {tid: [] for tid in unique_ids}
    if not unique_item_ids:
        return edits_by_task, returned_by_task
    ws, ev, handoffs = workspaces.c, event_log.c, workspace_handoffs.c
    receipt = json_path(ev.payload, "receipt")
    for row in connection.execute(
        select(ws.task_id, ws.work_item_id, json_text(receipt, "path").label("path"))
        .select_from(workspaces.join(event_log, ev.aggregate_id == ws.workspace_id))
        .where(
            ws.task_id.in_(unique_ids), ws.work_item_id.in_(unique_item_ids),
            ev.project_id == project_id, ev.aggregate_kind == "workspace",
            ev.event_type == "workspace.operation_registered",
            json_bool(ev.payload, "applicable"), json_text(receipt, "outcome") == "applied",
        )
        .order_by(ws.task_id, ev.created_at.desc(), ev.aggregate_version.desc())
    ).mappings():
        tid = row["task_id"]
        if row["work_item_id"] in assignments_by_task.get(tid, {}) and len(edits_by_task[tid]) < 128:
            edits_by_task[tid].append((row["work_item_id"], row["path"]))
    for row in connection.execute(
        select(
            ws.task_id, ws.work_item_id,
            func.jsonb_array_elements(json_path(handoffs.record_json, "changes")).op("->>")("path").label("path"),
        )
        .select_from(workspaces.join(workspace_handoffs, handoffs.workspace_id == ws.workspace_id))
        .where(ws.task_id.in_(unique_ids), ws.work_item_id.in_(unique_item_ids), handoffs.state == "agent_owned")
        .order_by(ws.task_id, handoffs.created_at.desc())
    ).mappings():
        tid = row["task_id"]
        if row["work_item_id"] in assignments_by_task.get(tid, {}) and len(returned_by_task[tid]) < 128:
            returned_by_task[tid].append((row["work_item_id"], row["path"]))
    return edits_by_task, returned_by_task


def load_task_change_contexts_batch(
    connection, project_id: str, task_ids: Sequence[str], title_cache: dict[str, str],
) -> dict[str, tuple[str, str | None, tuple[str, ...], tuple[str, ...]]]:
    """批量加载多个待审批计划关联任务的标题、目标摘要、开发亮点与变更路径。"""
    unique_ids = tuple(dict.fromkeys(tid for tid in task_ids if tid))
    if not unique_ids:
        return {}
    goals_by_task, assignments_by_task, unique_item_ids = _load_task_declarations_and_assignments(
        connection, project_id, unique_ids, title_cache,
    )
    highlights_by_task = _load_developer_highlights(connection, unique_ids, unique_item_ids, assignments_by_task)
    edits_by_task, returned_by_task = _load_workspace_edit_paths(
        connection, project_id, unique_ids, unique_item_ids, assignments_by_task,
    )
    contexts: dict[str, tuple[str, str | None, tuple[str, ...], tuple[str, ...]]] = {}
    for tid in unique_ids:
        assignments = assignments_by_task.get(tid, {})
        recorded = [*edits_by_task.get(tid, ()), *returned_by_task.get(tid, ())]
        edited_items = {wid for wid, _ in recorded}
        paths = [path for _, path in recorded]
        for wid, assignment in assignments.items():
            if wid not in edited_items:
                paths.extend(assignment.get("writable_globs", ()))
        cleaned_paths = tuple(
            path for path in dict.fromkeys(paths)
            if path and path != "." and len(path) <= 240 and not secret_context_path(path) and safe_context_text(path) == path
        )[:32]
        contexts[tid] = (title_cache.get(tid, tid), goals_by_task.get(tid), tuple(highlights_by_task.get(tid, ())), cleaned_paths)
    return contexts


def collect_task_bundle(uow, actor, project_id: str) -> TaskInboxBundle:
    """批量采集活跃任务并推导每个任务的运行进度与待处理状态。"""
    connection = uow.connection
    t, td, ev = tasks.c, task_declarations.c, event_log.c
    filters = [t.project_id == project_id, t.deleted_at.is_(None), t.state.notin_(("completed", "cancelled"))]
    if (scoped_task := scoped_agent_task_id(uow, actor)) is not None:
        filters.append(t.task_id == scoped_task)

    # 先限定活跃任务 ID 再聚合事件时间，避免扫描历史已完成任务事件。
    last_ev = (
        select(ev.aggregate_id.label("task_id"), func.max(ev.created_at).label("last_event_at"))
        .where(ev.project_id == project_id, ev.aggregate_kind == "task", ev.aggregate_id.in_(select(t.task_id).where(*filters)))
        .group_by(ev.aggregate_id).subquery()
    )
    fetched_rows = connection.execute(
        select(
            tasks,
            td.declaration_json.label("declaration_json"),
            func.coalesce(t.display_title, json_text(td.declaration_json, "title")).label("title"),
        )
        .select_from(
            tasks.join(task_declarations, (td.project_id == t.project_id) & (td.declaration_id == t.declaration_id))
            .outerjoin(last_ev, last_ev.c.task_id == t.task_id)
        )
        .where(*filters)
        .order_by(func.coalesce(last_ev.c.last_event_at, t.created_at).desc(), t.task_id.desc())
        .limit(MAX_INBOX_TASKS + 1)
    ).mappings().all()
    if not fetched_rows:
        return TaskInboxBundle(task_rows=(), batch_states={}, truncated=False)
    task_rows = fetched_rows[:MAX_INBOX_TASKS]
    return TaskInboxBundle(
        task_rows=task_rows,
        batch_states=batch_derive_task_states(connection, project_id, task_rows),
        truncated=len(fetched_rows) > MAX_INBOX_TASKS,
    )


def _fetch_pending_plans(connection, project_id: str, now) -> tuple[list[tuple[Mapping[str, Any], DeploymentPlan]], bool]:
    dp, da, eb = deployment_plans.c, deployment_approvals.c, environment_bindings.c
    p_binding = plan_binding_id()
    latest_per_binding = (
        select(
            dp.plan_id, dp.digest, dp.value_json, dp.created_at, dp.delivery_id,
            p_binding.label("binding_id"), eb.confirmed_release_id.label("confirmed_release_id"),
        )
        .select_from(
            deployment_plans.outerjoin(deployment_approvals, and_(da.project_id == dp.project_id, da.plan_id == dp.plan_id))
            .join(environment_bindings, and_(eb.project_id == dp.project_id, eb.binding_id == p_binding))
        )
        .where(
            dp.project_id == project_id, da.plan_id.is_(None),
            json_text(dp.value_json, "start_before").cast(DateTime(timezone=True)) > now,
            json_int(dp.value_json, "expected_state", "environment_revision") == eb.environment_revision,
            eb.active_operation_id.is_not_distinct_from(json_text(dp.value_json, "recovery_of")),
        )
        .distinct(p_binding).order_by(p_binding, dp.created_at.desc(), dp.plan_id.desc()).subquery()
    )
    fetched = connection.execute(
        select(latest_per_binding)
        .order_by(latest_per_binding.c.created_at.desc(), latest_per_binding.c.plan_id.desc())
        .limit(MAX_INBOX_SECTION + 1)
    ).mappings().all()
    parsed: list[tuple[Mapping[str, Any], DeploymentPlan]] = []
    for row in fetched[:MAX_INBOX_SECTION]:
        try:
            plan = DeploymentPlan.model_validate(row["value_json"])
            if plan.plan_id != row["plan_id"] or delivery_digest(plan) != row["digest"]:
                raise ValueError
        except ValueError:
            raise TaskBoundaryError("delivery_object_invalid") from None
        parsed.append((row, plan))
    return parsed, len(fetched) > MAX_INBOX_SECTION


def collect_pending_plan_bundle(connection, project_id: str, now, title_cache: dict[str, str]) -> PendingPlanBundle:
    """按环境去重查询最新有效待审批计划，并批量预加载关联发布、就绪检查与任务变更上下文。"""
    parsed_plans, truncated = _fetch_pending_plans(connection, project_id, now)
    releases_by_id = load_releases_batch(connection, project_id, [plan.release_id for _, plan in parsed_plans])
    readiness_by_plan = load_plan_readiness_batch(connection, project_id, [plan.plan_id for _, plan in parsed_plans])
    plan_task_ids = [
        releases_by_id[plan.release_id].task_id for _, plan in parsed_plans
        if releases_by_id[plan.release_id].task_id is not None
    ]
    task_contexts = load_task_change_contexts_batch(connection, project_id, plan_task_ids, title_cache)

    srev_ids = tuple(dict.fromkeys(
        releases_by_id[plan.release_id].source_revision_id for _, plan in parsed_plans
        if releases_by_id[plan.release_id].task_id is None and releases_by_id[plan.release_id].source_revision_id
    ))
    branches_by_srev: dict[str, str] = {}
    if srev_ids:
        for rev_id, branch in connection.execute(
            select(source_revisions.c.source_revision_id, source_revisions.c.branch)
            .where(source_revisions.c.project_id == project_id, source_revisions.c.source_revision_id.in_(srev_ids))
        ):
            branches_by_srev[rev_id] = branch
    return PendingPlanBundle(parsed_plans, releases_by_id, readiness_by_plan, task_contexts, branches_by_srev, truncated)


def collect_config_todo_bundle(connection, project_id: str, title_cache: dict[str, str]) -> ConfigTodoBundle:
    """查询未完成的缺配置待办并批量补全关联任务标题。"""
    todos, rels, envs, tgts = delivery_config_todos.c, releases.c, environment_bindings.c, delivery_targets.c
    fetched = connection.execute(
        select(
            todos.todo_id, todos.delivery_id, todos.binding_id, todos.release_id, todos.missing_json,
            rels.source_revision_id, rels.task_id, envs.value_json.label("binding_json"),
            tgts.target_id.label("registered_target_id"),
        )
        .select_from(
            delivery_config_todos
            .join(releases, (rels.release_id == todos.release_id) & (rels.project_id == todos.project_id))
            .join(environment_bindings, (envs.binding_id == todos.binding_id) & (envs.project_id == todos.project_id))
            .outerjoin(delivery_targets, (tgts.project_id == todos.project_id) & (tgts.target_id == binding_target_id()))
        )
        .where(todos.project_id == project_id, todos.state == "open")
        .order_by(todos.updated_at.desc(), todos.todo_id.desc()).limit(MAX_INBOX_SECTION + 1)
    ).mappings().all()
    todo_rows = fetched[:MAX_INBOX_SECTION]
    load_task_titles_batch(connection, project_id, [r["task_id"] for r in todo_rows if r["task_id"] is not None], title_cache)
    return ConfigTodoBundle(todo_rows=todo_rows, truncated=len(fetched) > MAX_INBOX_SECTION)


def resolve_incident_release_id(item: Incident, report: DiagnosisReport | None) -> str | None:
    live = item.live_source
    if live is not None:
        if live.confirmed_release_id:
            return live.confirmed_release_id
        if live.version_status == "mixed" and live.services:
            by_name = {svc.service: svc for svc in live.services}
            selected = item.affected_services or tuple(svc.service for svc in live.services)
            matched: set[str] = set()
            valid = bool(selected)
            for name in selected:
                origin = by_name.get(name)
                if origin is None or origin.status != "confirmed" or not origin.origin_release_id:
                    valid = False
                    break
                matched.add(origin.origin_release_id)
            if valid and len(matched) == 1:
                return next(iter(matched))
    if item.confirmed_release_id:
        return item.confirmed_release_id
    return report.release_id if (report is not None and report.release_id is not None) else None


def collect_incident_bundle(connection, project_id: str, actions: set[str]) -> IncidentInboxBundle | None:
    """批量查询进行中或待关闭故障及关联的调查报告、处置状态、发布和观测记录。"""
    investigation = incident_investigations.c
    fetched = connection.execute(
        select(incidents.c.incident_id, incidents.c.value_json, investigation.report_json)
        .select_from(incidents.outerjoin(incident_investigations, investigation.incident_id == incidents.c.incident_id))
        .where(incidents.c.project_id == project_id, incidents.c.status.in_(("investigating", "observing", "resolved")))
        .order_by(incidents.c.opened_at.desc()).limit(MAX_INBOX_SECTION + 1)
    ).mappings().all()
    if not fetched:
        return None

    rows = fetched[:MAX_INBOX_SECTION]
    incident_ids = [row["incident_id"] for row in rows]
    parsed_items = [Incident.model_validate(row["value_json"]) for row in rows]
    reports = [DiagnosisReport.model_validate(row["report_json"]) if row["report_json"] else None for row in rows]
    resolved_release_ids = [resolve_incident_release_id(item, report) for item, report in zip(parsed_items, reports, strict=True)]

    latest_run_by_incident: dict[str, Mapping[str, Any]] = {}
    if "incident.respond" in actions:
        rt, runs = incident_investigation_runs.c, agent_runs.c
        for rrow in connection.execute(
            select(rt.incident_id, runs.state, runs.result_json)
            .select_from(incident_investigation_runs.join(agent_runs, runs.run_id == rt.run_id))
            .where(rt.project_id == project_id, rt.incident_id.in_(incident_ids))
            .distinct(rt.incident_id)
            .order_by(rt.incident_id.asc(), rt.created_at.desc(), rt.response_id.desc())
        ).mappings():
            latest_run_by_incident[rrow["incident_id"]] = rrow

    rem_rows = connection.execute(
        select(incident_remediation_states).where(
            incident_remediation_states.c.project_id == project_id,
            incident_remediation_states.c.incident_id.in_(incident_ids),
        )
    ).mappings().all()
    releases_by_id = load_releases_batch(connection, project_id, [rid for rid in resolved_release_ids if rid is not None])
    obs_by_binding = load_current_observations_batch(
        connection, project_id, tuple(dict.fromkeys(item.binding_id for item in parsed_items if item.binding_id)),
    )
    delivery_queries = [
        (
            item.confirmed_plan_id or (item.live_source.confirmed_plan_id if item.live_source else None),
            item.confirmed_operation_id or (item.live_source.confirmed_operation_id if item.live_source else None),
            rel_id,
        )
        for item, rel_id in zip(parsed_items, resolved_release_ids, strict=True)
    ]
    return IncidentInboxBundle(
        parsed_items=parsed_items, reports=reports, resolved_release_ids=resolved_release_ids,
        latest_run_by_incident=latest_run_by_incident,
        remediation_by_incident={row["incident_id"]: row for row in rem_rows},
        releases_by_id=releases_by_id, obs_by_binding=obs_by_binding,
        resolved_deliveries=resolve_plan_delivery_ids_batch(connection, project_id, delivery_queries),
        truncated=len(fetched) > MAX_INBOX_SECTION,
    )
