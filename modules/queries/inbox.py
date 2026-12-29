"""项目待办收件箱装配入口：将批量采集结果组装为统一待办视图并上报各分区截断标记。"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from sqlalchemy import func, select

from modules.common.text_safety import safe_context_text
from modules.operations.remediation import REMEDIATION_REASON_LABELS
from modules.projects.tables import project_deliveries
from modules.queries._helpers import parse_task_workflow, user_project_actions
from modules.queries.inbox_collectors import (
    MAX_INBOX_SECTION, PendingPlanBundle, collect_config_todo_bundle,
    collect_incident_bundle, collect_pending_plan_bundle, collect_task_bundle, trim_text,
)
from packages.contracts.tasks.requests import TaskWorkflowStage, resolve_workflow_stages
from packages.contracts.deployments.prepare import (
    MissingConfigFileSlot, MissingParameterSlot, MissingSecretSlot,
)
from packages.contracts.deployments.records import (
    DeploymentPlan, EnvironmentBinding, ReleaseManifest, TargetObservation,
)
from packages.contracts.operations.incidents import Incident
from packages.contracts.operations.investigation import DiagnosisReport
from packages.contracts.queries.inbox import (
    InboxConfigNeeded, InboxHumanTest, InboxIncidentAction, InboxPendingApproval,
    InboxPipelineItem, InboxTaskAttention, InboxTruncation, ProjectInbox,
)

# waiting_input 对应的 awaiting_reply 阶段不在后台自动运行，也不产生待处理警报，故不收入进行中流水线。
_RUNNING_STAGE_META: dict[str, tuple[TaskWorkflowStage, str]] = {
    "starting": ("start", "正在初始化任务与工作区"),
    "planning": ("start", "正在由协调 Agent 拆解任务分工"),
    "developing": ("develop", "正在自动编写代码并提交候选"),
    "composing": ("develop", "正在组合多工作项候选版本"),
    "verifying": ("verify", "正在构建镜像并执行四阶段正式验收"),
    "merging": ("merge", "正在合并队列中集成并合入目标分支"),
    "completing": ("merge", "正在接受工作项并生成完成报告"),
    "preparing_release": ("release", "正在执行发布运行验证并打包 Release"),
}


def _pipeline_step_position(
    stage_key: TaskWorkflowStage, workflow_stages: tuple[TaskWorkflowStage, ...],
) -> tuple[int, int]:
    if not workflow_stages:
        return 1, 1
    if stage_key in workflow_stages:
        return workflow_stages.index(stage_key) + 1, len(workflow_stages)
    return len(workflow_stages), len(workflow_stages)


def _append_human_test(
    human_tests: list[InboxHumanTest],
    seen_ht_tasks: set[str],
    *,
    task_id: str,
    delivery_id: str | None,
    title: str,
    session: Mapping[str, Any] | None,
    summary: str,
    next_action: str,
    can_conclude: bool,
) -> bool:
    seen_ht_tasks.add(task_id)
    if len(human_tests) >= MAX_INBOX_SECTION:
        return True
    human_tests.append(InboxHumanTest(
        task_id=task_id, delivery_id=delivery_id, title=title,
        session_id=session["session_id"] if session else None,
        session_state=session["state"] if session else None,
        summary=summary, next_action=next_action, can_conclude=can_conclude,
    ))
    return False


def _collect_task_sections(
    uow, actor, project, actions: set[str],
) -> tuple[list[InboxPipelineItem], list[InboxTaskAttention], list[InboxHumanTest], bool, bool]:
    project_id = project.project_id
    bundle = collect_task_bundle(uow, actor, project_id)
    if not bundle.task_rows:
        return [], [], [], False, False

    task_ids = tuple(row["task_id"] for row in bundle.task_rows)
    delivery_policies: dict[str, str | None] = {}
    for tid, policy_json in uow.connection.execute(
        select(project_deliveries.c.task_id, project_deliveries.c.policy_json).where(
            project_deliveries.c.project_id == project_id,
            project_deliveries.c.task_id.in_(task_ids),
        )
    ):
        if tid:
            delivery_policies[tid] = policy_json.get("release") if isinstance(policy_json, Mapping) else None
    default_release = project.automation.delivery_policy.release

    can_conclude = bool({"human_test.pass", "human_test.skip"} & actions)
    pipelines: list[InboxPipelineItem] = []
    attentions: list[InboxTaskAttention] = []
    human_tests: list[InboxHumanTest] = []
    human_tests_truncated = False
    seen_ht_tasks: set[str] = set()

    for row in bundle.task_rows:
        tid = row["task_id"]
        info = bundle.batch_states[tid]
        title = trim_text(safe_context_text(row["title"] or tid), 160)
        if info.stage in _RUNNING_STAGE_META:
            stage_key, summary = _RUNNING_STAGE_META[info.stage]
            workflow = parse_task_workflow(row.get("declaration_json"))
            policy_release = delivery_policies.get(tid, default_release)
            workflow_stages = resolve_workflow_stages(
                workflow, policy_release=policy_release, include_deploy=False,
            )
            step_index, step_total = _pipeline_step_position(stage_key, workflow_stages)
            if info.stage == "developing" and info.required_total > 1:
                summary = f"{summary}（已完成 {info.required_done}/{info.required_total} 项）"
            elif info.stage == "merging" and workflow.skips_build:
                summary = "正在合并队列中跳过镜像构建并直接合入目标分支"
            pipelines.append(InboxPipelineItem(
                task_id=tid, delivery_id=info.delivery_id, title=title,
                state=row["state"],
                stage=info.stage,
                step_index=step_index,
                step_total=step_total,
                workflow=workflow,
                workflow_stages=workflow_stages,
                progress_summary=summary,
                work_item_total=min(info.required_total, 128), work_item_done=min(info.required_done, 128),
            ))
        elif info.stage == "needs_attention" and info.attention is not None:
            if info.attention.kind == "human_test":
                human_tests_truncated = _append_human_test(
                    human_tests, seen_ht_tasks, task_id=tid, delivery_id=info.delivery_id,
                    title=title, session=info.active_human_test, summary=info.attention.summary,
                    next_action=info.attention.next_action, can_conclude=can_conclude,
                ) or human_tests_truncated
            else:
                attentions.append(InboxTaskAttention(
                    task_id=tid, delivery_id=info.delivery_id, title=title, state=row["state"],
                    version=int(row["version"]), control_revision=int(row["control_revision"]),
                    input_validity_revision=int(row["input_validity_revision"]),
                    input_status=row["input_status"],
                    attention=info.attention,
                ))
        if row["state"] == "active" and info.active_human_test is not None and tid not in seen_ht_tasks:
            human_tests_truncated = _append_human_test(
                human_tests, seen_ht_tasks, task_id=tid, delivery_id=info.delivery_id,
                title=title, session=info.active_human_test,
                summary="正在进行人工测试，请完成后提交测试结论。",
                next_action="打开隔离预览核对功能并提交通过或跳过结论。",
                can_conclude=can_conclude,
            ) or human_tests_truncated

    return pipelines, attentions, human_tests, bundle.truncated, human_tests_truncated


def _build_pending_approval_item(
    row: Mapping[str, Any], plan: DeploymentPlan, bundle: PendingPlanBundle, *, can_approve: bool,
) -> InboxPendingApproval:
    manifest = bundle.releases_by_id[plan.release_id]
    services = tuple(plan.step_inputs.get("service_update", {}).get("order") or sorted(plan.normalized_spec.services))
    mig = plan.step_inputs.get("database_migrate") or {}
    from_rev, target_rev = mig.get("expected_database_revision"), mig.get("target_database_revision")
    has_migration = bool(target_rev is not None and target_rev != from_rev)
    action_label = "首次部署" if not row["confirmed_release_id"] else "版本升级"
    mig_label = "，包含数据库迁移" if has_migration else "，无数据库迁移"

    if manifest.task_id is not None:
        task_title, task_goal_summary, change_highlights, changed_paths = bundle.task_contexts[manifest.task_id]
        summary = trim_text(
            f"需求《{task_title}》（提交 {manifest.source_commit[:8]}）：{action_label}，涉及 {len(services)} 个服务{mig_label}。",
            512,
        )
    else:
        task_title = task_goal_summary = None
        change_highlights = changed_paths = ()
        branch = bundle.branches_by_srev.get(manifest.source_revision_id)
        branch_label = f"分支 {branch} · " if branch else ""
        summary = trim_text(
            f"{branch_label}源码版本 {manifest.source_revision_id}（提交 {manifest.source_commit[:8]}）：{action_label}，涉及 {len(services)} 个服务{mig_label}。",
            512,
        )
    readiness = bundle.readiness_by_plan.get(plan.plan_id)
    return InboxPendingApproval(
        plan_id=plan.plan_id, plan_digest=row["digest"], binding_id=row["binding_id"],
        environment_id=plan.binding.environment_id, target_id=plan.binding.target_id,
        release_id=plan.release_id, current_release_id=row["confirmed_release_id"],
        delivery_id=row["delivery_id"] or manifest.delivery_id,
        source_revision_id=manifest.source_revision_id, task_id=manifest.task_id,
        task_title=task_title, task_goal_summary=task_goal_summary, change_summary=summary,
        change_highlights=change_highlights, changed_paths=changed_paths,
        source_commit=manifest.source_commit, services=services,
        has_database_migration=has_migration, from_database_revision=from_rev,
        target_database_revision=target_rev, start_before=plan.start_before,
        created_at=row["created_at"], readiness=readiness,
        readiness_ready=bool(readiness is not None and readiness.ready), can_approve=can_approve,
    )


def _build_config_needed_item(
    todo_row: Mapping[str, Any], title_cache: Mapping[str, str], *, can_manage: bool,
) -> InboxConfigNeeded:
    binding = EnvironmentBinding.model_validate(todo_row["binding_json"])
    missing = todo_row["missing_json"] if isinstance(todo_row["missing_json"], Mapping) else {}
    missing_resources = bool(missing.get("missing_resources", False))
    missing_params = tuple(MissingParameterSlot.model_validate(i) for i in (missing.get("missing_parameters") or ()))
    missing_secrets = tuple(MissingSecretSlot.model_validate(i) for i in (missing.get("missing_secret_slots") or ()))
    missing_configs = tuple(MissingConfigFileSlot.model_validate(i) for i in (missing.get("missing_config_files") or ()))
    task_id = todo_row["task_id"]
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
        raw_summary = f"环境 {binding.environment_id} 准备版本 {todo_row['release_id']} 还缺少或需确认{detail}，补齐并采用后将继续部署。"
    return InboxConfigNeeded(
        todo_id=todo_row["todo_id"], delivery_id=todo_row["delivery_id"], binding_id=todo_row["binding_id"],
        environment_id=binding.environment_id, target_id=todo_row["registered_target_id"] or binding.target_id,
        release_id=todo_row["release_id"], source_revision_id=todo_row["source_revision_id"],
        task_id=task_id, task_title=title_cache.get(task_id) if task_id is not None else None,
        missing_resources=missing_resources, missing_parameters=missing_params,
        missing_secret_slots=missing_secrets, missing_config_files=missing_configs,
        summary=trim_text(str(raw_summary), 512), can_manage=can_manage,
    )


def _collect_delivery_sections(
    connection, project, actions: set[str], now,
) -> tuple[list[InboxPendingApproval], list[InboxConfigNeeded], bool, bool]:
    project_id = project.project_id
    title_cache: dict[str, str] = {}
    can_approve, can_manage = "deployment.approve" in actions, "project.manage" in actions

    plan_bundle = collect_pending_plan_bundle(connection, project_id, now, title_cache)
    pending_approvals = [
        _build_pending_approval_item(row, plan, plan_bundle, can_approve=can_approve)
        for row, plan in plan_bundle.parsed_plans
    ]
    todo_bundle = collect_config_todo_bundle(connection, project_id, title_cache)
    config_needed = [
        _build_config_needed_item(todo_row, title_cache, can_manage=can_manage)
        for todo_row in todo_bundle.todo_rows
    ]
    return pending_approvals, config_needed, plan_bundle.truncated, todo_bundle.truncated


def _remediation_note(remediation_row: Mapping[str, Any] | None) -> str | None:
    if remediation_row is None:
        return None
    status, stop_reason, todo_kind = remediation_row.get("status"), remediation_row.get("stop_reason"), remediation_row.get("pending_todo_kind")
    if status == "stopped":
        label = REMEDIATION_REASON_LABELS.get(stop_reason or todo_kind or "", f"自动处置已停止（{stop_reason or '请人工接手'}）")
        return f"【自动处置已停止】{label}"
    if status == "waiting_human":
        label = REMEDIATION_REASON_LABELS.get(todo_kind or stop_reason or "", f"等待人工处理（{todo_kind or stop_reason or '请核对现场'}）")
        return f"【待人工处理】{label}"
    if status == "waiting_observation" and todo_kind:
        return f"【暂停等待观测】{REMEDIATION_REASON_LABELS.get(todo_kind, f'自动处置等待观察（{todo_kind}）')}"
    return None


def _incident_services_in_memory(
    manifest: ReleaseManifest | None, observation: TargetObservation | None, item: Incident,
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

    affected = [svc for svc in item.affected_services if svc not in init_services]
    if not affected and item.live_source is not None:
        affected.extend(
            origin.service for origin in item.live_source.services
            if origin.service not in init_services and origin.running_state and origin.running_state != "running"
        )
    if not affected and observation is not None:
        for role, live in sorted(observation.state.services.items()):
            if (role in init_services and live.state == "stopped") or (role not in init_services and live.state != "running"):
                affected.append(role)
    return tuple(ordered_services)[:16], tuple(dict.fromkeys(affected))[:16]


def _build_incident_action_item(
    item: Incident, report: DiagnosisReport | None, release_id: str | None, delivery_id: str | None,
    manifest: ReleaseManifest | None, observation: TargetObservation | None,
    remediation_row: Mapping[str, Any] | None, run_row: Mapping[str, Any] | None, *,
    can_restart_perm: bool, can_repair_perm: bool,
) -> InboxIncidentAction:
    services, affected_services = _incident_services_in_memory(manifest, observation, item)
    base_summary = (
        report.inferences[0] if report and report.inferences
        else report.suggestions[0] if report and report.suggestions
        else item.impact
    )
    remediation_note = _remediation_note(remediation_row)
    diag_summary = trim_text(f"{remediation_note}；{base_summary}" if remediation_note else base_summary, 512)

    inv_state = run_row["state"] if run_row is not None else None
    result_json = run_row["result_json"] if run_row is not None else None
    agent_summary = agent_req = None
    if (
        inv_state == "succeeded" and isinstance(result_json, Mapping)
        and (result_json.get("turn") or {}).get("reason_code") == "agent_diagnosis_ready"
    ):
        handoff = result_json.get("handoff") or {}
        agent_summary = trim_text(f"{handoff['summary']}\n建议：{handoff['next_action']}", 1200)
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
        diag_rec = report.recommendation if report.recommendation in {"inspect_entry", "request_restart", "request_rollback", "request_repair", "inspect"} else "inspect"

    return InboxIncidentAction(
        incident_id=item.incident_id, delivery_id=item.delivery_id or delivery_id,
        binding_id=item.binding_id, environment_id=item.environment_id,
        severity=item.severity, status=item.status, impact=trim_text(item.impact, 512),
        opened_at=item.opened_at, owner_id=item.owner_id, release_id=release_id,
        services=services, affected_services=affected_services,
        diagnosis_recommendation=diag_rec, diagnosis_summary=diag_summary,
        investigation_state=inv_state, agent_summary=agent_summary, suggested_action=suggested,
        can_quick_restart=bool(item.status == "investigating" and can_restart_perm and release_id and services),
        can_quick_repair=bool(item.status in {"investigating", "observing"} and can_repair_perm and release_id),
    )


def _collect_incident_actions(connection, project_id: str, actions: set[str]) -> tuple[list[InboxIncidentAction], bool]:
    bundle = collect_incident_bundle(connection, project_id, actions)
    if bundle is None:
        return [], False
    can_restart_perm = {"incident.respond", "maintenance.approve"} <= actions
    can_repair_perm = {"incident.respond", "incident.request", "task.command", "project.manage", "fact.archive"} <= actions
    items = [
        _build_incident_action_item(
            item, report, release_id, bundle.resolved_deliveries[idx],
            bundle.releases_by_id.get(release_id) if release_id is not None else None,
            bundle.obs_by_binding.get(item.binding_id),
            bundle.remediation_by_incident.get(item.incident_id),
            bundle.latest_run_by_incident.get(item.incident_id),
            can_restart_perm=can_restart_perm, can_repair_perm=can_repair_perm,
        )
        for idx, (item, report, release_id) in enumerate(
            zip(bundle.parsed_items, bundle.reports, bundle.resolved_release_ids, strict=True)
        )
    ]
    return items, bundle.truncated


def build_project_inbox(uow, actor, project) -> ProjectInbox:
    """在单次只读事务中聚合项目待办、活跃流水线与缺配置、审批和故障事项。"""
    connection = uow.connection
    now = connection.scalar(select(func.clock_timestamp()))
    actions = user_project_actions(uow, actor, project)
    pipelines, attentions, human_tests, tasks_truncated, human_tests_truncated = _collect_task_sections(
        uow, actor, project, actions,
    )
    pending_approvals, config_needed, approvals_truncated, config_truncated = _collect_delivery_sections(
        connection, project, actions, now,
    )
    incident_actions, incidents_truncated = _collect_incident_actions(connection, project.project_id, actions)
    truncated_sections = InboxTruncation(
        tasks=tasks_truncated, pending_approvals=approvals_truncated, config_needed=config_truncated,
        incident_actions=incidents_truncated, human_tests=human_tests_truncated,
    )
    truncated = any((tasks_truncated, approvals_truncated, config_truncated, incidents_truncated, human_tests_truncated))
    return ProjectInbox(
        project_id=project.project_id, captured_at=now,
        action_required_count=len(pending_approvals) + len(config_needed) + len(incident_actions) + len(attentions) + len(human_tests),
        truncated=truncated, truncated_sections=truncated_sections,
        running_pipelines=tuple(pipelines), pending_approvals=tuple(pending_approvals),
        config_needed=tuple(config_needed), incident_actions=tuple(incident_actions),
        task_attentions=tuple(attentions), human_tests=tuple(human_tests),
    )


__all__ = ["build_project_inbox"]
