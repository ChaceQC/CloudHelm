"""项目待办聚合查询：按活跃范围批量预加载、无循环单查并显式上报各分区截断标记。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from sqlalchemy import DateTime, and_, func, select

from database.json_access import json_bool, json_int, json_path, json_text
from modules.agent_runtime.source_context import safe_context_text, secret_context_path
from modules.agent_runtime.tables import agent_runs, agent_sessions
from modules.collaboration.errors import TaskBoundaryError
from modules.collaboration.tables import task_declarations, tasks, work_items
from modules.delivery.deployment_store import (
    binding_target_id,
    plan_binding_id,
)
from modules.delivery.deployment_tables import (
    delivery_config_todos,
    delivery_targets,
    deployment_approvals,
    deployment_plans,
    environment_bindings,
    target_observations,
)
from modules.delivery.target_facts import current_executor_observation
from modules.operations.investigation_tables import incident_investigation_runs, incident_investigations
from modules.operations.remediation import REMEDIATION_REASON_LABELS
from modules.operations.response_tables import incident_remediation_states
from modules.operations.tables import incidents
from modules.queries._helpers import (
    resolve_plan_delivery_ids_batch,
    scoped_agent_task_id,
    user_project_actions,
)
from modules.queries._task_stage_batch import batch_derive_task_states
from modules.releases.tables import releases
from modules.releases.validation_recipe import delivery_digest
from modules.repositories.tables import source_revisions
from modules.sync.tables import event_log
from modules.workspaces.handoff_tables import workspace_handoffs
from modules.workspaces.tables import current_workspaces as workspaces
from packages.contracts.deployments.prepare import (
    MissingConfigFileSlot,
    MissingParameterSlot,
    MissingSecretSlot,
)
from packages.contracts.deployments.readiness import DeploymentReadiness
from packages.contracts.deployments.records import (
    DeploymentPlan,
    EnvironmentBinding,
    ReleaseManifest,
    TargetObservation,
)
from packages.contracts.operations.incidents import Incident
from packages.contracts.operations.investigation import DiagnosisReport
from packages.contracts.queries.inbox import (
    InboxConfigNeeded,
    InboxHumanTest,
    InboxIncidentAction,
    InboxPendingApproval,
    InboxPipelineItem,
    InboxTaskAttention,
    InboxTruncation,
    ProjectInbox,
)

_MAX_INBOX_TASKS = 100
_MAX_INBOX_SECTION = 64

_RUNNING_STAGE_META: dict[str, tuple[int, str]] = {
    "starting": (1, "正在初始化任务与工作区"),
    "planning": (1, "正在由协调 Agent 拆解任务分工"),
    "developing": (2, "正在自动编写代码并提交候选"),
    "composing": (2, "正在组合多工作项候选版本"),
    "verifying": (3, "正在构建镜像并执行四阶段正式验收"),
    "merging": (4, "正在合并队列中集成并合入目标分支"),
    "completing": (4, "正在接受工作项并生成完成报告"),
    "preparing_release": (5, "正在执行发布运行验证并打包 Release"),
}


def _trim(text: str | None, limit: int) -> str:
    cleaned = " ".join((text or "").split())
    if not cleaned:
        return "待查看详情"
    return cleaned if len(cleaned) <= limit else cleaned[: limit - 1] + "…"


def _load_releases_batch(
    connection, project_id: str, release_ids: Sequence[str],
) -> dict[str, ReleaseManifest]:
    unique_ids = tuple(dict.fromkeys(rid for rid in release_ids if rid))
    if not unique_ids:
        return {}
    loaded: dict[str, ReleaseManifest] = {}
    for row in connection.execute(
        select(releases.c.release_id, releases.c.digest, releases.c.value_json).where(
            releases.c.project_id == project_id,
            releases.c.release_id.in_(unique_ids),
        )
    ).mappings():
        try:
            manifest = ReleaseManifest.model_validate(row["value_json"])
            if manifest.release_id != row["release_id"] or delivery_digest(manifest) != row["digest"]:
                raise ValueError
        except ValueError:
            raise TaskBoundaryError("delivery_object_invalid") from None
        loaded[row["release_id"]] = manifest
    missing = [rid for rid in unique_ids if rid not in loaded]
    if missing:
        raise TaskBoundaryError("delivery_object_not_found", status_code=404)
    return loaded


def _load_plan_readiness_batch(
    connection, project_id: str, plan_ids: Sequence[str],
) -> dict[str, DeploymentReadiness]:
    unique_ids = tuple(dict.fromkeys(pid for pid in plan_ids if pid))
    if not unique_ids:
        return {}
    ev = event_log.c
    loaded: dict[str, DeploymentReadiness] = {}
    for row in connection.execute(
        select(ev.aggregate_id, ev.payload)
        .where(
            ev.project_id == project_id,
            ev.aggregate_kind == "deployment_plan",
            ev.aggregate_id.in_(unique_ids),
            ev.event_type == "deployment.readiness_checked",
        )
        .distinct(ev.aggregate_id)
        .order_by(ev.aggregate_id, ev.aggregate_version.desc(), ev.created_at.desc())
    ).mappings():
        if row["payload"] is not None:
            loaded[row["aggregate_id"]] = DeploymentReadiness.model_validate(row["payload"])
    return loaded


def _load_task_titles_batch(
    connection, project_id: str, task_ids: Sequence[str], title_cache: dict[str, str],
) -> None:
    missing = tuple(dict.fromkeys(tid for tid in task_ids if tid and tid not in title_cache))
    if not missing:
        return
    t, td = tasks.c, task_declarations.c
    for row in connection.execute(
        select(t.task_id, json_text(td.declaration_json, "title").label("title"))
        .select_from(tasks.join(task_declarations, td.declaration_id == t.declaration_id))
        .where(t.project_id == project_id, t.task_id.in_(missing))
    ).mappings():
        tid = row["task_id"]
        title_cache[tid] = _trim(safe_context_text(row["title"]), 160) if row["title"] else tid
    for tid in missing:
        title_cache.setdefault(tid, tid)


def _load_task_change_contexts_batch(
    connection,
    project_id: str,
    task_ids: Sequence[str],
    title_cache: dict[str, str],
) -> dict[str, tuple[str, str | None, tuple[str, ...], tuple[str, ...]]]:
    """批量加载多个待审批计划关联任务的标题、目标摘要、开发亮点与变更路径。"""
    unique_ids = tuple(dict.fromkeys(tid for tid in task_ids if tid))
    if not unique_ids:
        return {}

    t, td = tasks.c, task_declarations.c
    decl_by_task: dict[str, str] = {}
    goals_by_task: dict[str, str | None] = {}
    for row in connection.execute(
        select(
            t.task_id,
            t.declaration_id,
            json_text(td.declaration_json, "title").label("title"),
            json_text(td.declaration_json, "goal").label("goal"),
        )
        .select_from(tasks.join(task_declarations, td.declaration_id == t.declaration_id))
        .where(t.project_id == project_id, t.task_id.in_(unique_ids))
    ).mappings():
        tid = row["task_id"]
        decl_by_task[tid] = row["declaration_id"]
        title_cache[tid] = _trim(safe_context_text(row["title"]), 160) if row["title"] else tid
        goals_by_task[tid] = _trim(safe_context_text(row["goal"]), 256) if row["goal"] else None

    items = work_items.c
    assignments_by_task: dict[str, dict[str, dict[str, Any]]] = {tid: {} for tid in unique_ids}
    all_assignment_item_ids: list[str] = []
    for row in connection.execute(
        select(
            items.task_id,
            items.declaration_id,
            items.work_item_id,
            json_path(items.run_requirements_json, "assignment").label("assignment"),
        )
        .where(
            items.task_id.in_(unique_ids),
            items.state.in_(("submitted", "accepted")),
        )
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

    unique_item_ids = tuple(dict.fromkeys(all_assignment_item_ids))
    highlights_by_task: dict[str, list[str]] = {tid: [] for tid in unique_ids}
    edits_by_task: dict[str, list[tuple[str, str]]] = {tid: [] for tid in unique_ids}
    returned_by_task: dict[str, list[tuple[str, str]]] = {tid: [] for tid in unique_ids}

    if unique_item_ids:
        runs, sessions = agent_runs.c, agent_sessions.c
        item_id_expr = json_text(runs.start_json, "context", "work_item_id")
        for row in connection.execute(
            select(
                sessions.task_id,
                item_id_expr.label("work_item_id"),
                json_text(runs.result_json, "handoff", "summary").label("summary"),
            )
            .select_from(agent_runs.join(agent_sessions, sessions.session_id == runs.session_id))
            .where(
                sessions.task_id.in_(unique_ids),
                sessions.deleted_at.is_(None),
                item_id_expr.in_(unique_item_ids),
                runs.state == "succeeded",
                json_text(runs.start_json, "policy", "role") == "developer",
                json_text(runs.result_json, "turn", "reason_code") == "agent_candidate_ready",
            )
            .distinct(sessions.task_id, item_id_expr)
            .order_by(sessions.task_id, item_id_expr, runs.created_at.desc(), runs.run_id.desc())
        ).mappings():
            tid = row["task_id"]
            wid = row["work_item_id"]
            summary = row["summary"]
            task_assignments = assignments_by_task.get(tid, {})
            if not summary or wid not in task_assignments or len(highlights_by_task[tid]) >= 6:
                continue
            key = task_assignments[wid].get("key")
            text = f"[{key}] {summary}" if key and len(task_assignments) > 1 else summary
            highlights_by_task[tid].append(_trim(safe_context_text(text), 220))

        ws = workspaces.c
        ev = event_log.c
        receipt = json_path(ev.payload, "receipt")
        for row in connection.execute(
            select(
                ws.task_id,
                ws.work_item_id,
                json_text(receipt, "path").label("path"),
            )
            .select_from(workspaces.join(event_log, ev.aggregate_id == ws.workspace_id))
            .where(
                ws.task_id.in_(unique_ids),
                ws.work_item_id.in_(unique_item_ids),
                ev.project_id == project_id,
                ev.aggregate_kind == "workspace",
                ev.event_type == "workspace.operation_registered",
                json_bool(ev.payload, "applicable"),
                json_text(receipt, "outcome") == "applied",
            )
            .order_by(ws.task_id, ev.created_at.desc(), ev.aggregate_version.desc())
        ).mappings():
            tid = row["task_id"]
            if row["work_item_id"] in assignments_by_task.get(tid, {}) and len(edits_by_task[tid]) < 128:
                edits_by_task[tid].append((row["work_item_id"], row["path"]))

        handoffs = workspace_handoffs.c
        for row in connection.execute(
            select(
                ws.task_id,
                ws.work_item_id,
                func.jsonb_array_elements(json_path(handoffs.record_json, "changes")).op("->>")("path").label("path"),
            )
            .select_from(workspaces.join(workspace_handoffs, handoffs.workspace_id == ws.workspace_id))
            .where(
                ws.task_id.in_(unique_ids),
                ws.work_item_id.in_(unique_item_ids),
                handoffs.state == "agent_owned",
            )
            .order_by(ws.task_id, handoffs.created_at.desc())
        ).mappings():
            tid = row["task_id"]
            if row["work_item_id"] in assignments_by_task.get(tid, {}) and len(returned_by_task[tid]) < 128:
                returned_by_task[tid].append((row["work_item_id"], row["path"]))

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
            path
            for path in dict.fromkeys(paths)
            if path and path != "." and len(path) <= 240 and not secret_context_path(path) and safe_context_text(path) == path
        )[:32]
        contexts[tid] = (
            title_cache.get(tid, tid),
            goals_by_task.get(tid),
            tuple(highlights_by_task.get(tid, ())),
            cleaned_paths,
        )
    return contexts


def _collect_task_sections(
    uow, actor, project_id: str, actions: set[str],
) -> tuple[list[InboxPipelineItem], list[InboxTaskAttention], list[InboxHumanTest], bool, bool]:
    connection = uow.connection
    t, td = tasks.c, task_declarations.c
    ev = event_log.c

    filters = [
        t.project_id == project_id,
        t.deleted_at.is_(None),
        t.state.notin_(("completed", "cancelled")),
    ]
    scoped_task = scoped_agent_task_id(uow, actor)
    if scoped_task is not None:
        filters.append(t.task_id == scoped_task)

    # 先限定活跃任务 ID 再聚合事件时间，避免扫描历史已完成任务事件。
    active_task_ids_sq = select(t.task_id).where(*filters)
    last_ev = (
        select(ev.aggregate_id.label("task_id"), func.max(ev.created_at).label("last_event_at"))
        .where(
            ev.project_id == project_id,
            ev.aggregate_kind == "task",
            ev.aggregate_id.in_(active_task_ids_sq),
        )
        .group_by(ev.aggregate_id)
        .subquery()
    )
    updated_expr = func.coalesce(last_ev.c.last_event_at, t.created_at)

    fetched_rows = connection.execute(
        select(
            tasks,
            td.declaration_json.label("declaration_json"),
            json_text(td.declaration_json, "title").label("title"),
        )
        .select_from(
            tasks
            .join(task_declarations, (td.project_id == t.project_id) & (td.declaration_id == t.declaration_id))
            .outerjoin(last_ev, last_ev.c.task_id == t.task_id)
        )
        .where(*filters)
        .order_by(updated_expr.desc(), t.task_id.desc())
        .limit(_MAX_INBOX_TASKS + 1)
    ).mappings().all()
    if not fetched_rows:
        return [], [], [], False, False

    tasks_truncated = len(fetched_rows) > _MAX_INBOX_TASKS
    task_rows = fetched_rows[:_MAX_INBOX_TASKS]

    batch_states = batch_derive_task_states(connection, project_id, task_rows)
    can_conclude = bool({"human_test.pass", "human_test.skip"} & actions)
    pipelines: list[InboxPipelineItem] = []
    attentions: list[InboxTaskAttention] = []
    human_tests: list[InboxHumanTest] = []
    human_tests_truncated = False
    seen_ht_tasks: set[str] = set()

    for row in task_rows:
        tid = row["task_id"]
        info = batch_states[tid]
        title = _trim(safe_context_text(row["title"] or tid), 160)
        if info.stage in _RUNNING_STAGE_META:
            step_index, summary = _RUNNING_STAGE_META[info.stage]
            if info.stage == "developing" and info.required_total > 1:
                summary = f"{summary}（已完成 {info.required_done}/{info.required_total} 项）"
            pipelines.append(
                InboxPipelineItem(
                    task_id=tid,
                    delivery_id=info.delivery_id,
                    title=title,
                    collaboration_mode=row["collaboration_mode"],
                    state=row["state"],
                    stage=info.stage,
                    step_index=step_index,
                    progress_summary=summary,
                    work_item_total=min(info.required_total, 128),
                    work_item_done=min(info.required_done, 128),
                )
            )
        elif info.stage == "needs_attention" and info.attention is not None:
            if info.attention.kind == "human_test":
                ht = info.active_human_test
                seen_ht_tasks.add(tid)
                if len(human_tests) < _MAX_INBOX_SECTION:
                    human_tests.append(
                        InboxHumanTest(
                            task_id=tid,
                            delivery_id=info.delivery_id,
                            title=title,
                            session_id=ht["session_id"] if ht else None,
                            session_state=ht["state"] if ht else None,
                            summary=info.attention.summary,
                            next_action=info.attention.next_action,
                            can_conclude=can_conclude,
                        )
                    )
                else:
                    human_tests_truncated = True
            else:
                attentions.append(
                    InboxTaskAttention(
                        task_id=tid,
                        delivery_id=info.delivery_id,
                        title=title,
                        state=row["state"],
                        version=int(row["version"]),
                        control_revision=int(row["control_revision"]),
                        input_validity_revision=int(row["input_validity_revision"]),
                        input_status=row["input_status"],
                        collaboration_mode=row["collaboration_mode"],
                        attention=info.attention,
                    )
                )
        if row["state"] == "active" and info.active_human_test is not None and tid not in seen_ht_tasks:
            ht = info.active_human_test
            seen_ht_tasks.add(tid)
            if len(human_tests) < _MAX_INBOX_SECTION:
                human_tests.append(
                    InboxHumanTest(
                        task_id=tid,
                        delivery_id=info.delivery_id,
                        title=title,
                        session_id=ht["session_id"],
                        session_state=ht["state"],
                        summary="正在进行人工测试，请完成后提交测试结论。",
                        next_action="打开隔离预览核对功能并提交通过或跳过结论。",
                        can_conclude=can_conclude,
                    )
                )
            else:
                human_tests_truncated = True

    return pipelines, attentions, human_tests, tasks_truncated, human_tests_truncated


def _collect_delivery_sections(
    connection, project, actions: set[str], now,
) -> tuple[list[InboxPendingApproval], list[InboxConfigNeeded], bool, bool]:
    project_id = project.project_id
    title_cache: dict[str, str] = {}
    can_approve = "deployment.approve" in actions
    can_manage = "project.manage" in actions

    # 1. 待审批计划：直接按环境去重取最新一条有效待审批计划，并用 limit(64 + 1) 探测截断
    dp, da, eb = deployment_plans.c, deployment_approvals.c, environment_bindings.c
    p_binding = plan_binding_id()
    latest_per_binding = (
        select(
            dp.plan_id,
            dp.digest,
            dp.value_json,
            dp.created_at,
            dp.delivery_id,
            p_binding.label("binding_id"),
            eb.confirmed_release_id.label("confirmed_release_id"),
        )
        .select_from(
            deployment_plans
            .outerjoin(deployment_approvals, and_(da.project_id == dp.project_id, da.plan_id == dp.plan_id))
            .join(environment_bindings, and_(eb.project_id == dp.project_id, eb.binding_id == p_binding))
        )
        .where(
            dp.project_id == project_id,
            da.plan_id.is_(None),
            json_text(dp.value_json, "start_before").cast(DateTime(timezone=True)) > now,
            json_int(dp.value_json, "expected_state", "environment_revision") == eb.environment_revision,
            eb.active_operation_id.is_not_distinct_from(json_text(dp.value_json, "recovery_of")),
        )
        .distinct(p_binding)
        .order_by(p_binding, dp.created_at.desc(), dp.plan_id.desc())
        .subquery()
    )
    fetched_plans = connection.execute(
        select(latest_per_binding)
        .order_by(latest_per_binding.c.created_at.desc(), latest_per_binding.c.plan_id.desc())
        .limit(_MAX_INBOX_SECTION + 1)
    ).mappings().all()
    pending_approvals_truncated = len(fetched_plans) > _MAX_INBOX_SECTION
    plan_rows = fetched_plans[:_MAX_INBOX_SECTION]

    parsed_plans: list[tuple[Mapping[str, Any], DeploymentPlan]] = []
    for row in plan_rows:
        try:
            plan = DeploymentPlan.model_validate(row["value_json"])
            if plan.plan_id != row["plan_id"] or delivery_digest(plan) != row["digest"]:
                raise ValueError
        except ValueError:
            raise TaskBoundaryError("delivery_object_invalid") from None
        parsed_plans.append((row, plan))

    releases_by_id = _load_releases_batch(
        connection, project_id, [plan.release_id for _, plan in parsed_plans],
    )
    readiness_by_plan = _load_plan_readiness_batch(
        connection, project_id, [plan.plan_id for _, plan in parsed_plans],
    )

    plan_task_ids = [
        releases_by_id[plan.release_id].task_id
        for _, plan in parsed_plans
        if releases_by_id[plan.release_id].task_id is not None
    ]
    task_contexts = _load_task_change_contexts_batch(connection, project_id, plan_task_ids, title_cache)

    srev_ids = tuple(
        dict.fromkeys(
            releases_by_id[plan.release_id].source_revision_id
            for _, plan in parsed_plans
            if releases_by_id[plan.release_id].task_id is None
            and releases_by_id[plan.release_id].source_revision_id
        )
    )
    branches_by_srev: dict[str, str] = {}
    if srev_ids:
        for rev_id, branch in connection.execute(
            select(source_revisions.c.source_revision_id, source_revisions.c.branch).where(
                source_revisions.c.project_id == project_id,
                source_revisions.c.source_revision_id.in_(srev_ids),
            )
        ):
            branches_by_srev[rev_id] = branch

    pending_approvals: list[InboxPendingApproval] = []
    for row, plan in parsed_plans:
        binding_id = row["binding_id"]
        manifest = releases_by_id[plan.release_id]
        services = tuple(
            plan.step_inputs.get("service_update", {}).get("order") or sorted(plan.normalized_spec.services)
        )
        mig = plan.step_inputs.get("database_migrate") or {}
        from_rev = mig.get("expected_database_revision")
        target_rev = mig.get("target_database_revision")
        has_migration = bool(target_rev is not None and target_rev != from_rev)
        action_label = "首次部署" if not row["confirmed_release_id"] else "版本升级"
        mig_label = "，包含数据库迁移" if has_migration else "，无数据库迁移"

        if manifest.task_id is not None:
            task_title, task_goal_summary, change_highlights, changed_paths = task_contexts[manifest.task_id]
            summary = _trim(
                f"需求《{task_title}》（提交 {manifest.source_commit[:8]}）：{action_label}，涉及 {len(services)} 个服务{mig_label}。",
                512,
            )
        else:
            task_title = None
            task_goal_summary = None
            change_highlights = ()
            changed_paths = ()
            branch = branches_by_srev.get(manifest.source_revision_id)
            branch_label = f"分支 {branch} · " if branch else ""
            summary = _trim(
                f"{branch_label}源码版本 {manifest.source_revision_id}（提交 {manifest.source_commit[:8]}）：{action_label}，涉及 {len(services)} 个服务{mig_label}。",
                512,
            )
        readiness = readiness_by_plan.get(plan.plan_id)
        pending_approvals.append(
            InboxPendingApproval(
                plan_id=plan.plan_id,
                plan_digest=row["digest"],
                binding_id=binding_id,
                environment_id=plan.binding.environment_id,
                target_id=plan.binding.target_id,
                release_id=plan.release_id,
                current_release_id=row["confirmed_release_id"],
                delivery_id=row["delivery_id"] or manifest.delivery_id,
                source_revision_id=manifest.source_revision_id,
                task_id=manifest.task_id,
                task_title=task_title,
                task_goal_summary=task_goal_summary,
                change_summary=summary,
                change_highlights=change_highlights,
                changed_paths=changed_paths,
                source_commit=manifest.source_commit,
                services=services,
                has_database_migration=has_migration,
                from_database_revision=from_rev,
                target_database_revision=target_rev,
                start_before=plan.start_before,
                created_at=row["created_at"],
                readiness=readiness,
                readiness_ready=bool(readiness is not None and readiness.ready),
                can_approve=can_approve,
            )
        )

    # 2. 缺配置待办：使用 limit(64 + 1) 探测截断并批量加载任务标题
    todos, rels, envs, tgts = (
        delivery_config_todos.c,
        releases.c,
        environment_bindings.c,
        delivery_targets.c,
    )
    fetched_todos = connection.execute(
        select(
            todos.todo_id,
            todos.delivery_id,
            todos.binding_id,
            todos.release_id,
            todos.missing_json,
            rels.source_revision_id,
            rels.task_id,
            envs.value_json.label("binding_json"),
            tgts.target_id.label("registered_target_id"),
        )
        .select_from(
            delivery_config_todos
            .join(releases, (rels.release_id == todos.release_id) & (rels.project_id == todos.project_id))
            .join(environment_bindings, (envs.binding_id == todos.binding_id) & (envs.project_id == todos.project_id))
            .outerjoin(
                delivery_targets,
                (tgts.project_id == todos.project_id) & (tgts.target_id == binding_target_id()),
            )
        )
        .where(todos.project_id == project_id, todos.state == "open")
        .order_by(todos.updated_at.desc(), todos.todo_id.desc())
        .limit(_MAX_INBOX_SECTION + 1)
    ).mappings().all()
    config_needed_truncated = len(fetched_todos) > _MAX_INBOX_SECTION
    todo_rows = fetched_todos[:_MAX_INBOX_SECTION]

    _load_task_titles_batch(
        connection,
        project_id,
        [r["task_id"] for r in todo_rows if r["task_id"] is not None],
        title_cache,
    )

    config_needed: list[InboxConfigNeeded] = []
    for todo_row in todo_rows:
        binding = EnvironmentBinding.model_validate(todo_row["binding_json"])
        missing = todo_row["missing_json"] if isinstance(todo_row["missing_json"], Mapping) else {}
        missing_resources = bool(missing.get("missing_resources", False))
        missing_params = tuple(
            MissingParameterSlot.model_validate(item) for item in (missing.get("missing_parameters") or ())
        )
        missing_secrets = tuple(
            MissingSecretSlot.model_validate(item) for item in (missing.get("missing_secret_slots") or ())
        )
        missing_configs = tuple(
            MissingConfigFileSlot.model_validate(item) for item in (missing.get("missing_config_files") or ())
        )
        task_id = todo_row["task_id"]
        task_title = title_cache.get(task_id) if task_id is not None else None
        raw_summary = missing.get("summary")
        if not raw_summary:
            parts: list[str] = []
            if missing_resources:
                parts.append("资源配额")
            if missing_params:
                parts.append(f"{len(missing_params)} 个必填参数")
            if missing_secrets:
                parts.append(f"{len(missing_secrets)} 个密钥槽位")
            if missing_configs:
                parts.append(f"{len(missing_configs)} 个环境配置文件")
            detail = "、".join(parts) if parts else "运行配置"
            raw_summary = (
                f"环境 {binding.environment_id} 准备版本 {todo_row['release_id']} 还缺少或需确认{detail}，补齐并采用后将继续部署。"
            )
        config_needed.append(
            InboxConfigNeeded(
                todo_id=todo_row["todo_id"],
                delivery_id=todo_row["delivery_id"],
                binding_id=todo_row["binding_id"],
                environment_id=binding.environment_id,
                target_id=todo_row["registered_target_id"] or binding.target_id,
                release_id=todo_row["release_id"],
                source_revision_id=todo_row["source_revision_id"],
                task_id=task_id,
                task_title=task_title,
                missing_resources=missing_resources,
                missing_parameters=missing_params,
                missing_secret_slots=missing_secrets,
                missing_config_files=missing_configs,
                summary=_trim(str(raw_summary), 512),
                can_manage=can_manage,
            )
        )

    return pending_approvals, config_needed, pending_approvals_truncated, config_needed_truncated


def _resolve_incident_release_id(item: Incident, report: DiagnosisReport | None) -> str | None:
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


def _remediation_note(remediation_row: Mapping[str, Any] | None) -> str | None:
    if remediation_row is None:
        return None
    status = remediation_row.get("status")
    stop_reason = remediation_row.get("stop_reason")
    todo_kind = remediation_row.get("pending_todo_kind")
    if status == "stopped":
        label = REMEDIATION_REASON_LABELS.get(
            stop_reason or todo_kind or "",
            f"自动处置已停止（{stop_reason or '请人工接手'}）",
        )
        return f"【自动处置已停止】{label}"
    if status == "waiting_human":
        label = REMEDIATION_REASON_LABELS.get(
            todo_kind or stop_reason or "",
            f"等待人工处理（{todo_kind or stop_reason or '请核对现场'}）",
        )
        return f"【待人工处理】{label}"
    if status == "waiting_observation" and todo_kind:
        label = REMEDIATION_REASON_LABELS.get(todo_kind, f"自动处置等待观察（{todo_kind}）")
        return f"【暂停等待观测】{label}"
    return None


def _incident_services_in_memory(
    manifest: ReleaseManifest | None,
    observation: TargetObservation | None,
    item: Incident,
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    init_services: set[str] = set()
    ordered_services: list[str] = []
    if manifest is not None:
        for svc in manifest.runtime.services.values():
            for dep_role, dep in (svc.depends_on or {}).items():
                if dep.condition == "service_completed_successfully":
                    init_services.add(dep_role)
        for role in manifest.definition.output_roles:
            if role not in init_services and role not in ordered_services:
                ordered_services.append(role)

    if item.live_source is not None:
        for origin in item.live_source.services:
            if origin.service not in init_services and origin.service not in ordered_services:
                ordered_services.append(origin.service)
    for role in item.confirmed_services:
        if role not in init_services and role not in ordered_services:
            ordered_services.append(role)

    if observation is not None and (not ordered_services or not item.affected_services):
        for role in sorted(observation.state.services):
            if role not in init_services and role not in ordered_services:
                ordered_services.append(role)

    affected: list[str] = [svc for svc in item.affected_services if svc not in init_services]
    if not affected and item.live_source is not None:
        for origin in item.live_source.services:
            if origin.service not in init_services and origin.running_state and origin.running_state != "running":
                affected.append(origin.service)
    if not affected and observation is not None:
        for role, live in sorted(observation.state.services.items()):
            if role in init_services:
                if live.state == "stopped":
                    affected.append(role)
            elif live.state != "running":
                affected.append(role)
    return tuple(ordered_services)[:16], tuple(dict.fromkeys(affected))[:16]


def _load_current_observations_batch(
    connection, project_id: str, binding_ids: Sequence[str],
) -> dict[str, TargetObservation]:
    unique_ids = tuple(dict.fromkeys(bid for bid in binding_ids if bid))
    if not unique_ids:
        return {}
    obs, dt = target_observations.c, delivery_targets.c
    loaded: dict[str, TargetObservation] = {}
    for row in connection.execute(
        select(target_observations)
        .select_from(target_observations.join(delivery_targets, current_executor_observation(project_id)))
        .where(
            obs.binding_id.in_(unique_ids),
            json_text(dt.executor_reconciliation, "pending").is_(None),
        )
        .distinct(obs.binding_id)
        .order_by(obs.binding_id, obs.observed_at.desc(), obs.observation_id.desc())
    ).mappings():
        bid = row["binding_id"]
        value = TargetObservation.model_validate(row["value_json"])
        if delivery_digest(value) != row["digest"] or value.binding_id != bid:
            raise TaskBoundaryError("target_observation_invalid")
        loaded[bid] = value.model_copy(update={"observed_at": row["observed_at"]})
    return loaded


def _collect_incident_actions(
    connection, project_id: str, actions: set[str],
) -> tuple[list[InboxIncidentAction], bool]:
    investigation = incident_investigations.c
    fetched_rows = connection.execute(
        select(
            incidents.c.incident_id,
            incidents.c.value_json,
            investigation.report_json,
        )
        .select_from(
            incidents.outerjoin(
                incident_investigations, investigation.incident_id == incidents.c.incident_id,
            )
        )
        .where(
            incidents.c.project_id == project_id,
            incidents.c.status.in_(("investigating", "observing", "resolved")),
        )
        .order_by(incidents.c.opened_at.desc())
        .limit(_MAX_INBOX_SECTION + 1)
    ).mappings().all()
    if not fetched_rows:
        return [], False

    incident_actions_truncated = len(fetched_rows) > _MAX_INBOX_SECTION
    rows = fetched_rows[:_MAX_INBOX_SECTION]

    incident_ids = [row["incident_id"] for row in rows]
    parsed_items = [Incident.model_validate(row["value_json"]) for row in rows]
    reports = [DiagnosisReport.model_validate(row["report_json"]) if row["report_json"] else None for row in rows]
    resolved_release_ids = [
        _resolve_incident_release_id(item, report)
        for item, report in zip(parsed_items, reports, strict=True)
    ]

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
    remediation_by_incident = {row["incident_id"]: row for row in rem_rows}

    releases_by_id = _load_releases_batch(
        connection, project_id, [rid for rid in resolved_release_ids if rid is not None],
    )
    inc_binding_ids = tuple(dict.fromkeys(item.binding_id for item in parsed_items if item.binding_id))
    obs_by_binding = _load_current_observations_batch(connection, project_id, inc_binding_ids)

    delivery_queries = [
        (
            item.confirmed_plan_id or (item.live_source.confirmed_plan_id if item.live_source else None),
            item.confirmed_operation_id or (item.live_source.confirmed_operation_id if item.live_source else None),
            rel_id,
        )
        for item, rel_id in zip(parsed_items, resolved_release_ids, strict=True)
    ]
    resolved_deliveries = resolve_plan_delivery_ids_batch(connection, project_id, delivery_queries)

    can_restart_perm = {"incident.respond", "maintenance.approve"} <= actions
    can_repair_perm = {
        "incident.respond", "incident.request", "task.command", "project.manage", "fact.archive",
    } <= actions
    items: list[InboxIncidentAction] = []

    for idx, (item, report, release_id) in enumerate(zip(parsed_items, reports, resolved_release_ids, strict=True)):
        manifest = releases_by_id.get(release_id) if release_id is not None else None
        observation = obs_by_binding.get(item.binding_id)
        services, affected_services = _incident_services_in_memory(manifest, observation, item)
        base_summary = (
            report.inferences[0]
            if report and report.inferences
            else report.suggestions[0]
            if report and report.suggestions
            else item.impact
        )
        remediation_note = _remediation_note(remediation_by_incident.get(item.incident_id))
        diag_summary = _trim(
            f"{remediation_note}；{base_summary}" if remediation_note else base_summary,
            512,
        )

        run_row = latest_run_by_incident.get(item.incident_id)
        inv_state = run_row["state"] if run_row is not None else None
        result_json = run_row["result_json"] if run_row is not None else None
        agent_summary = None
        agent_req = None
        if (
            inv_state == "succeeded"
            and isinstance(result_json, Mapping)
            and (result_json.get("turn") or {}).get("reason_code") == "agent_diagnosis_ready"
        ):
            handoff = result_json.get("handoff") or {}
            agent_summary = _trim(f"{handoff['summary']}\n建议：{handoff['next_action']}", 1200)
            agent_req = handoff.get("requested_action")

        if item.status == "resolved":
            suggested = "close"
        elif item.status == "observing" and (agent_req or (report and report.recommendation)) == "request_restart":
            suggested = "inspect"
        elif agent_req in {"request_restart", "request_rollback", "request_repair"}:
            suggested = agent_req
        elif report is not None and report.recommendation in {"request_restart", "request_rollback", "request_repair"}:
            suggested = report.recommendation
        else:
            suggested = "inspect"

        diag_rec = None
        if report is not None:
            diag_rec = (
                report.recommendation
                if report.recommendation
                in {"inspect_entry", "request_restart", "request_rollback", "request_repair", "inspect"}
                else "inspect"
            )

        is_open = item.status in {"investigating", "observing"}
        items.append(
            InboxIncidentAction(
                incident_id=item.incident_id,
                delivery_id=item.delivery_id or resolved_deliveries[idx],
                binding_id=item.binding_id,
                environment_id=item.environment_id,
                severity=item.severity,
                status=item.status,
                impact=_trim(item.impact, 512),
                opened_at=item.opened_at,
                owner_id=item.owner_id,
                release_id=release_id,
                services=services,
                affected_services=affected_services,
                diagnosis_recommendation=diag_rec,
                diagnosis_summary=diag_summary,
                investigation_state=inv_state,
                agent_summary=agent_summary,
                suggested_action=suggested,
                can_quick_restart=bool(item.status == "investigating" and can_restart_perm and release_id and services),
                can_quick_repair=bool(is_open and can_repair_perm and release_id),
            )
        )
    return items, incident_actions_truncated


def build_project_inbox(uow, actor, project) -> ProjectInbox:
    """在单次只读事务中聚合项目待办、活跃流水线与缺配置/审批/故障事项。"""
    connection = uow.connection
    now = connection.scalar(select(func.clock_timestamp()))
    actions = user_project_actions(uow, actor, project)
    pipelines, attentions, human_tests, tasks_truncated, human_tests_truncated = _collect_task_sections(
        uow, actor, project.project_id, actions,
    )
    pending_approvals, config_needed, approvals_truncated, config_truncated = _collect_delivery_sections(
        connection, project, actions, now,
    )
    incident_actions, incidents_truncated = _collect_incident_actions(
        connection, project.project_id, actions,
    )
    truncated_sections = InboxTruncation(
        tasks=tasks_truncated,
        pending_approvals=approvals_truncated,
        config_needed=config_truncated,
        incident_actions=incidents_truncated,
        human_tests=human_tests_truncated,
    )
    truncated = any((
        tasks_truncated,
        approvals_truncated,
        config_truncated,
        incidents_truncated,
        human_tests_truncated,
    ))
    action_required_count = (
        len(pending_approvals)
        + len(config_needed)
        + len(incident_actions)
        + len(attentions)
        + len(human_tests)
    )
    return ProjectInbox(
        project_id=project.project_id,
        captured_at=now,
        action_required_count=action_required_count,
        truncated=truncated,
        truncated_sections=truncated_sections,
        running_pipelines=tuple(pipelines),
        pending_approvals=tuple(pending_approvals),
        config_needed=tuple(config_needed),
        incident_actions=tuple(incident_actions),
        task_attentions=tuple(attentions),
        human_tests=tuple(human_tests),
    )
