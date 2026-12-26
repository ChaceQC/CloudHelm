"""项目待办聚合查询：只扫描活跃任务与待处理事项，不依赖全量快照或 100 条硬限。"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from sqlalchemy import func, select

from modules.agent_runtime.source_context import safe_context_text, secret_context_path
from modules.agent_runtime.tables import agent_runs, agent_sessions
from modules.collaboration.tables import task_declarations, tasks, work_items
from modules.delivery.deployment_prepare import latest_plan_readiness
from modules.delivery.deployment_store import read_object
from modules.delivery.deployment_tables import (
    delivery_config_todos,
    delivery_targets,
    deployment_approvals,
    deployment_plans,
    environment_bindings,
)
from modules.delivery.target_facts import latest_observation
from modules.operations.investigation_tables import incident_investigation_runs, incident_investigations
from modules.operations.response_tables import incident_remediation_states
from modules.operations.tables import incidents
from modules.queries._helpers import (
    resolve_plan_delivery_ids_batch,
    scoped_agent_task_id,
    user_project_actions,
)
from modules.queries._task_stage_batch import batch_derive_task_states
from modules.releases.tables import releases
from modules.repositories.tables import source_revisions
from modules.sync.tables import event_log
from modules.workspaces.handoff_tables import workspace_handoffs
from modules.workspaces.tables import current_workspaces as workspaces
from packages.contracts.deployments.prepare import (
    MissingConfigFileSlot,
    MissingParameterSlot,
    MissingSecretSlot,
)
from packages.contracts.deployments.records import EnvironmentBinding, ReleaseManifest
from packages.contracts.operations.incidents import Incident
from packages.contracts.operations.investigation import DiagnosisReport
from packages.contracts.queries.inbox import (
    InboxConfigNeeded,
    InboxHumanTest,
    InboxIncidentAction,
    InboxPendingApproval,
    InboxPipelineItem,
    InboxTaskAttention,
    ProjectInbox,
)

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

_INBOX_REMEDIATION_REASONS: dict[str, str] = {
    "remediation_budget_exhausted": "自动修复预算已用尽，已停止自动处置",
    "remediation_cost_unknown": "存在未结算模型费用，自动处置已暂停等待费用核对",
    "remediation_limit_reached": "已达自动处置次数或返工上限，请人工接手",
    "remediation_not_authorized": "策略或环境预授权未开启对应自动动作，需人工决定",
    "manual_inspection_required": "诊断建议人工排查现场",
    "manual_intervention_required": "需要人工介入处理",
    "emergency_maintenance_active": "目标机处于本机应急模式，自动处置已暂停",
    "restore_result_unknown": "数据恢复结果不明，自动处置已暂停",
    "monitoring_disconnected": "监测通道暂未连接，自动处置等待新观测",
    "rollback_migration_risk_confirmation_required": "回滚涉及未确认的数据库迁移风险，需人工拍板",
    "rollback_approval_required": "回滚计划等待人工审批",
    "rollback_target_unavailable": "无可用历史稳定版本可回滚，需人工处置",
    "no_safe_rollback_target": "无可用历史稳定版本可回滚，需人工处置",
    "deployment_configuration_required": "回滚目标版本缺少环境配置，需补齐后继续",
    "source_unverified": "线上版本来源未核实或处于混合多版本，需人工指定范围",
    "database_or_init_service_restart_forbidden": "故障涉及数据库或初始化服务，禁止自动重启",
    "monitoring_gap": "部署后监测探针存在缺口，需人工核对",
    "monitoring_failed": "部署后首轮监测未通过，需人工核对",
}


def _trim(text: str | None, limit: int) -> str:
    cleaned = " ".join((text or "").split())
    if not cleaned:
        return "待查看详情"
    return cleaned if len(cleaned) <= limit else cleaned[: limit - 1] + "…"


def _change_paths(connection, project_id: str, task_id: str, assignments: dict) -> tuple[str, ...]:
    ws = workspaces.c
    events = event_log.c
    receipt = events.payload["receipt"]
    edits = connection.execute(
        select(ws.work_item_id, receipt["path"].astext)
        .select_from(workspaces.join(event_log, events.aggregate_id == ws.workspace_id))
        .where(
            ws.task_id == task_id,
            ws.work_item_id.in_(assignments),
            events.project_id == project_id,
            events.aggregate_kind == "workspace",
            events.event_type == "workspace.operation_registered",
            events.payload["applicable"].as_boolean(),
            receipt["outcome"].astext == "applied",
        )
        .order_by(events.created_at.desc(), events.aggregate_version.desc())
        .limit(128)
    )
    handoffs = workspace_handoffs.c
    returned = connection.execute(
        select(ws.work_item_id, func.jsonb_array_elements(handoffs.record_json["changes"]).op("->>")("path"))
        .select_from(workspaces.join(workspace_handoffs, handoffs.workspace_id == ws.workspace_id))
        .where(ws.task_id == task_id, ws.work_item_id.in_(assignments), handoffs.state == "agent_owned")
        .order_by(handoffs.created_at.desc())
        .limit(128)
    )
    recorded = [*edits, *returned]
    edited_items = {item_id for item_id, _ in recorded}
    paths = [path for _, path in recorded]
    for item_id, assignment in assignments.items():
        if item_id not in edited_items:
            paths.extend(assignment.get("writable_globs", ()))
    return tuple(
        path
        for path in dict.fromkeys(paths)
        if path and path != "." and len(path) <= 240 and not secret_context_path(path) and safe_context_text(path) == path
    )[:32]


def _task_change_context(
    connection,
    project_id: str,
    task_id: str,
    title_cache: dict[str, str],
    detail_cache: dict[str, tuple[str, str | None, tuple[str, ...], tuple[str, ...]]],
) -> tuple[str, str | None, tuple[str, ...], tuple[str, ...]]:
    if task_id in detail_cache:
        return detail_cache[task_id]

    declaration = task_declarations.c.declaration_json
    title, goal, declaration_id = connection.execute(
        select(declaration["title"].astext, declaration["goal"].astext, tasks.c.declaration_id)
        .select_from(tasks.join(task_declarations, task_declarations.c.declaration_id == tasks.c.declaration_id))
        .where(tasks.c.task_id == task_id, tasks.c.project_id == project_id)
    ).one()
    task_title = title_cache[task_id] = _trim(safe_context_text(title), 160)
    goal_summary = _trim(safe_context_text(goal), 256) if goal else None

    items = work_items.c
    rows = connection.execute(
        select(items.work_item_id, items.run_requirements_json["assignment"])
        .where(
            items.task_id == task_id,
            items.declaration_id == declaration_id,
            items.state.in_(("submitted", "accepted")),
        )
        .order_by(items.work_item_id)
    )
    assignments = {
        item_id: assignment or {}
        for item_id, assignment in rows
        if not assignment or (not assignment.get("transferred_to") and assignment["key"] != "integration")
    }

    runs = agent_runs.c
    item_id = runs.start_json["context"]["work_item_id"].astext
    summaries = connection.execute(
        select(item_id, runs.result_json["handoff"]["summary"].astext)
        .join(agent_sessions, agent_sessions.c.session_id == runs.session_id)
        .where(
            agent_sessions.c.task_id == task_id,
            agent_sessions.c.deleted_at.is_(None),
            item_id.in_(assignments),
            runs.state == "succeeded",
            runs.start_json["policy"]["role"].astext == "developer",
            runs.result_json["turn"]["reason_code"].astext == "agent_candidate_ready",
        )
        .distinct(item_id)
        .order_by(item_id, runs.created_at.desc(), runs.run_id.desc())
        .limit(6)
    )
    highlights = []
    for work_item_id, summary in summaries:
        if summary:
            key = assignments[work_item_id].get("key")
            text = f"[{key}] {summary}" if key and len(assignments) > 1 else summary
            highlights.append(_trim(safe_context_text(text), 220))
    paths = _change_paths(connection, project_id, task_id, assignments)
    result = (task_title, goal_summary, tuple(highlights), paths)
    detail_cache[task_id] = result
    return result


def _task_title(connection, task_id: str, cache: dict[str, str]) -> str:
    if task_id in cache:
        return cache[task_id]
    title = connection.scalar(
        select(task_declarations.c.declaration_json["title"].astext)
        .select_from(tasks.join(task_declarations, task_declarations.c.declaration_id == tasks.c.declaration_id))
        .where(tasks.c.task_id == task_id)
    )
    resolved = _trim(safe_context_text(title), 160) if title else task_id
    cache[task_id] = resolved
    return resolved


def _read_release_cached(connection, project_id: str, release_id: str, cache: dict[str, ReleaseManifest]) -> ReleaseManifest:
    if release_id not in cache:
        cache[release_id] = read_object(connection, project_id, "release", release_id).value
    return cache[release_id]


def _collect_task_sections(
    uow, actor, project_id: str, actions: set[str],
) -> tuple[list[InboxPipelineItem], list[InboxTaskAttention], list[InboxHumanTest]]:
    connection = uow.connection
    t, td = tasks.c, task_declarations.c
    ev = event_log.c
    last_ev = (
        select(ev.aggregate_id.label("task_id"), func.max(ev.created_at).label("last_event_at"))
        .where(ev.project_id == project_id, ev.aggregate_kind == "task")
        .group_by(ev.aggregate_id)
        .subquery()
    )
    updated_expr = func.coalesce(last_ev.c.last_event_at, t.created_at)

    filters = [
        t.project_id == project_id,
        t.deleted_at.is_(None),
        t.state.notin_(("completed", "cancelled")),
    ]
    scoped_task = scoped_agent_task_id(uow, actor)
    if scoped_task is not None:
        filters.append(t.task_id == scoped_task)

    task_rows = connection.execute(
        select(
            tasks,
            td.declaration_json.label("declaration_json"),
            td.declaration_json["title"].astext.label("title"),
        )
        .select_from(
            tasks
            .join(task_declarations, (td.project_id == t.project_id) & (td.declaration_id == t.declaration_id))
            .outerjoin(last_ev, last_ev.c.task_id == t.task_id)
        )
        .where(*filters)
        .order_by(updated_expr.desc(), t.task_id.desc())
        .limit(100)
    ).mappings().all()
    if not task_rows:
        return [], [], []

    batch_states = batch_derive_task_states(connection, project_id, task_rows)
    can_conclude = bool({"human_test.pass", "human_test.skip"} & actions)
    pipelines: list[InboxPipelineItem] = []
    attentions: list[InboxTaskAttention] = []
    human_tests: list[InboxHumanTest] = []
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
                if len(human_tests) < 64:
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
        if (
            row["state"] == "active"
            and info.active_human_test is not None
            and tid not in seen_ht_tasks
            and len(human_tests) < 64
        ):
            ht = info.active_human_test
            seen_ht_tasks.add(tid)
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
    return pipelines, attentions, human_tests


def _collect_delivery_sections(
    connection, project, actions: set[str], now,
) -> tuple[list[InboxPendingApproval], list[InboxConfigNeeded]]:
    env_rows = connection.execute(
        select(environment_bindings)
        .where(environment_bindings.c.project_id == project.project_id)
        .order_by(environment_bindings.c.environment_id.asc())
        .limit(128)
    ).mappings().all()
    bindings_by_id = {row["binding_id"]: row for row in env_rows}
    title_cache: dict[str, str] = {}
    detail_cache: dict[str, tuple[str, str | None, tuple[str, ...], tuple[str, ...]]] = {}
    release_cache: dict[str, ReleaseManifest] = {}

    plans, approvals = deployment_plans.c, deployment_approvals.c
    plan_rows = connection.execute(
        select(plans.plan_id, plans.created_at, plans.delivery_id)
        .outerjoin(deployment_approvals, approvals.plan_id == plans.plan_id)
        .where(plans.project_id == project.project_id, approvals.plan_id.is_(None))
        .order_by(plans.created_at.desc(), plans.plan_id.desc())
        .limit(64)
    ).mappings().all()

    can_approve = "deployment.approve" in actions
    can_manage = "project.manage" in actions
    pending_approvals: list[InboxPendingApproval] = []
    seen_bindings: set[str] = set()

    for row in plan_rows:
        plan_obj = read_object(connection, project.project_id, "plan", row["plan_id"])
        plan = plan_obj.value
        binding_id = plan.binding.binding_id
        binding_row = bindings_by_id.get(binding_id)
        if (
            binding_row is None
            or binding_id in seen_bindings
            or plan.start_before <= now
            or plan.expected_state.environment_revision != binding_row["environment_revision"]
            or binding_row["active_operation_id"] != plan.recovery_of
        ):
            continue
        seen_bindings.add(binding_id)
        manifest = _read_release_cached(connection, project.project_id, plan.release_id, release_cache)
        services = tuple(
            plan.step_inputs.get("service_update", {}).get("order") or sorted(plan.normalized_spec.services)
        )
        mig = plan.step_inputs.get("database_migrate") or {}
        from_rev = mig.get("expected_database_revision")
        target_rev = mig.get("target_database_revision")
        has_migration = bool(target_rev is not None and target_rev != from_rev)
        action_label = "首次部署" if not binding_row["confirmed_release_id"] else "版本升级"
        mig_label = "，包含数据库迁移" if has_migration else "，无数据库迁移"
        if manifest.task_id is not None:
            task_title, task_goal_summary, change_highlights, changed_paths = _task_change_context(
                connection, project.project_id, manifest.task_id, title_cache, detail_cache,
            )
            summary = _trim(
                f"需求《{task_title}》（提交 {manifest.source_commit[:8]}）：{action_label}，涉及 {len(services)} 个服务{mig_label}。",
                512,
            )
        else:
            task_title = None
            task_goal_summary = None
            change_highlights = ()
            changed_paths = ()
            branch = connection.scalar(
                select(source_revisions.c.branch).where(
                    source_revisions.c.project_id == project.project_id,
                    source_revisions.c.source_revision_id == manifest.source_revision_id,
                )
            )
            branch_label = f"分支 {branch} · " if branch else ""
            summary = _trim(
                f"{branch_label}源码版本 {manifest.source_revision_id}（提交 {manifest.source_commit[:8]}）：{action_label}，涉及 {len(services)} 个服务{mig_label}。",
                512,
            )
        readiness = latest_plan_readiness(connection, project.project_id, plan.plan_id)
        pending_approvals.append(
            InboxPendingApproval(
                plan_id=plan.plan_id,
                plan_digest=plan_obj.digest,
                binding_id=binding_id,
                environment_id=plan.binding.environment_id,
                target_id=plan.binding.target_id,
                release_id=plan.release_id,
                current_release_id=binding_row["confirmed_release_id"],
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

    config_needed: list[InboxConfigNeeded] = []
    todos, rels, envs, tgts = (
        delivery_config_todos.c,
        releases.c,
        environment_bindings.c,
        delivery_targets.c,
    )
    todo_rows = connection.execute(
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
                (tgts.project_id == todos.project_id)
                & (tgts.target_id == envs.value_json["target_id"].astext),
            )
        )
        .where(todos.project_id == project.project_id, todos.state == "open")
        .order_by(todos.updated_at.desc(), todos.todo_id.desc())
        .limit(64)
    ).mappings().all()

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
        task_title = _task_title(connection, task_id, title_cache) if task_id is not None else None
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

    return pending_approvals, config_needed


def _resolve_incident_release_id(item: Incident, report: DiagnosisReport | None, binding_row) -> str | None:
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

    return (
        item.confirmed_release_id
        or (report.release_id if (report is not None and report.release_id is not None) else None)
        or (binding_row["confirmed_release_id"] if binding_row is not None else None)
    )


def _remediation_note(remediation_row: Mapping[str, Any] | None) -> str | None:
    if remediation_row is None:
        return None
    status = remediation_row.get("status")
    stop_reason = remediation_row.get("stop_reason")
    todo_kind = remediation_row.get("pending_todo_kind")
    if status == "stopped":
        label = _INBOX_REMEDIATION_REASONS.get(
            stop_reason or todo_kind or "",
            f"自动处置已停止（{stop_reason or '请人工接手'}）",
        )
        return f"【自动处置已停止】{label}"
    if status == "waiting_human":
        label = _INBOX_REMEDIATION_REASONS.get(
            todo_kind or stop_reason or "",
            f"等待人工处理（{todo_kind or stop_reason or '请核对现场'}）",
        )
        return f"【待人工处理】{label}"
    if status == "waiting_observation" and todo_kind:
        label = _INBOX_REMEDIATION_REASONS.get(todo_kind, f"自动处置等待观察（{todo_kind}）")
        return f"【暂停等待观测】{label}"
    return None


def _incident_services(
    connection,
    project_id: str,
    binding_row,
    release_id: str | None,
    item: Incident,
    release_cache: dict[str, ReleaseManifest],
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    init_services: set[str] = set()
    ordered_services: list[str] = []
    if release_id is not None:
        manifest = _read_release_cached(connection, project_id, release_id, release_cache)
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

    observation = None
    if binding_row is not None and (not ordered_services or not item.affected_services):
        binding = EnvironmentBinding.model_validate(binding_row["value_json"])
        observation = latest_observation(connection, binding, current_only=True)
        if observation is not None:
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


def _collect_incident_actions(connection, project_id: str, actions: set[str]) -> list[InboxIncidentAction]:
    investigation = incident_investigations.c
    rows = connection.execute(
        select(
            incidents.c.incident_id,
            incidents.c.value_json,
            investigation.report_json,
            investigation.command_id.label("legacy_inv_command_id"),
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
        .limit(64)
    ).mappings().all()
    if not rows:
        return []

    incident_ids = [row["incident_id"] for row in rows]
    parsed_items = [Incident.model_validate(row["value_json"]) for row in rows]
    reports = [DiagnosisReport.model_validate(row["report_json"]) if row["report_json"] else None for row in rows]

    latest_run_by_incident: dict[str, Mapping[str, Any]] = {}
    if "incident.respond" in actions:
        rt, runs = incident_investigation_runs.c, agent_runs.c
        run_rows = connection.execute(
            select(rt.incident_id, runs.state, runs.result_json)
            .select_from(incident_investigation_runs.join(agent_runs, runs.run_id == rt.run_id))
            .where(rt.project_id == project_id, rt.incident_id.in_(incident_ids))
            .order_by(rt.incident_id.asc(), rt.created_at.desc(), rt.response_id.desc())
        ).mappings().all()
        for rrow in run_rows:
            latest_run_by_incident.setdefault(rrow["incident_id"], rrow)

        legacy_cmds = {
            row["incident_id"]: row["legacy_inv_command_id"]
            for row in rows
            if row["incident_id"] not in latest_run_by_incident and row["legacy_inv_command_id"]
        }
        if legacy_cmds:
            legacy_rows = connection.execute(
                select(agent_sessions.c.incident_id, runs.state, runs.result_json)
                .select_from(agent_sessions.join(agent_runs, runs.session_id == agent_sessions.c.session_id))
                .where(
                    agent_sessions.c.incident_id.in_(tuple(legacy_cmds.keys())),
                    runs.source_command_id.in_(tuple(legacy_cmds.values())),
                )
                .order_by(runs.created_at.desc(), runs.run_id.desc())
            ).mappings().all()
            for lrow in legacy_rows:
                latest_run_by_incident.setdefault(lrow["incident_id"], lrow)

    rem_rows = connection.execute(
        select(incident_remediation_states).where(
            incident_remediation_states.c.project_id == project_id,
            incident_remediation_states.c.incident_id.in_(incident_ids),
        )
    ).mappings().all()
    remediation_by_incident = {row["incident_id"]: row for row in rem_rows}

    env_rows = connection.execute(
        select(environment_bindings).where(environment_bindings.c.project_id == project_id)
    ).mappings().all()
    bindings_by_id = {row["binding_id"]: row for row in env_rows}
    release_cache: dict[str, ReleaseManifest] = {}

    delivery_queries = [
        (
            item.confirmed_plan_id or (item.live_source.confirmed_plan_id if item.live_source else None),
            item.confirmed_operation_id or (item.live_source.confirmed_operation_id if item.live_source else None),
            _resolve_incident_release_id(item, report, bindings_by_id.get(item.binding_id)),
        )
        for item, report in zip(parsed_items, reports, strict=True)
    ]
    resolved_deliveries = resolve_plan_delivery_ids_batch(connection, project_id, delivery_queries)

    can_restart_perm = {"incident.respond", "maintenance.approve"} <= actions
    can_repair_perm = {
        "incident.respond", "incident.request", "task.command", "project.manage", "fact.archive",
    } <= actions
    items: list[InboxIncidentAction] = []

    for idx, (item, report) in enumerate(zip(parsed_items, reports, strict=True)):
        binding_row = bindings_by_id.get(item.binding_id)
        release_id = _resolve_incident_release_id(item, report, binding_row)
        services, affected_services = _incident_services(
            connection, project_id, binding_row, release_id, item, release_cache,
        )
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
    return items


def build_project_inbox(uow, actor, project) -> ProjectInbox:
    """在单次只读事务中聚合项目待办、活跃流水线与缺配置/审批/故障事项。"""
    connection = uow.connection
    now = connection.scalar(select(func.clock_timestamp()))
    actions = user_project_actions(uow, actor, project)
    pipelines, attentions, human_tests = _collect_task_sections(uow, actor, project.project_id, actions)
    pending_approvals, config_needed = _collect_delivery_sections(connection, project, actions, now)
    incident_actions = _collect_incident_actions(connection, project.project_id, actions)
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
        running_pipelines=tuple(pipelines),
        pending_approvals=tuple(pending_approvals),
        config_needed=tuple(config_needed),
        incident_actions=tuple(incident_actions),
        task_attentions=tuple(attentions),
        human_tests=tuple(human_tests),
    )
