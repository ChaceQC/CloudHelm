"""部署预检未通过或远端执行失败时的三路诊断分流（环境配置、节点/容量维护、仓库代码返工）。"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
import os
from typing import Literal
from uuid import uuid4

from sqlalchemy import func, select

from database.commands import lock_and_get, save_result
from database.request_trace import record_command_id
from database.uow import UnitOfWork
from modules.common.text_safety import safe_context_text
from modules.orchestration.development_rework import accept_deployment_code_rework_in_uow
from modules.common.errors import TaskBoundaryError
from modules.tasks.guards import read_declaration
from modules.tasks.guards import read_task
from modules.collaboration.project_inputs import project_checks
from modules.tasks.tables import tasks
from modules.delivery.cancel_application import cancellation_status
from modules.delivery.deployment_application import delivery_context
from modules.delivery.deployment_control import check_approval_current
from modules.delivery.deployment_prepare import (
    resolve_manifest_for_config,
    adopted_binding_config,
    analyze_config_compatibility,
    deployment_resources,
    format_missing_config_summary,
    live_binding_config,
    upsert_config_todo_in_uow,
)
from modules.delivery.deployment_readiness import inspect_delivery, review_readiness
from modules.delivery.deployment_store import lock_binding, read_object
from modules.delivery.deployment_tables import deployment_approvals
from modules.delivery.environment_secrets import active_binding_secrets, binding_config_files
from modules.delivery.remote_store import step_results
from modules.delivery.target_facts import fresh_target
from modules.identity.actors import AuthoritativeResource, RecordedCommandActor
from modules.identity.authorization import authorize_current
from modules.common.errors import IdentityError
from modules.orchestration.deployment_adoption import verify_repository_head
from modules.projects.tables import project_deliveries, projects
from modules.repositories.revisions import read_source_revision
from modules.sync.events import append_event
from modules.sync.tables import event_log
from packages.contracts.deployments.requests import (
    CreateDeploymentReworkRequest,
    DeliveryCommandBody,
    DeploymentFailureCategory,
    DeploymentReworkResult,
)
from packages.contracts.identity.auth import CommandEnvelope, CommandIntent, request_digest
from packages.contracts.tasks.requests import TaskBudget

REWORK_EVENT_SCHEMA = "deployment-rework-r1"
REWORK_EVENT_TYPE = "deployment.rework_created"
TRIAGE_EVENT_TYPE = "deployment.rework_triaged"
_AUTO_REWORK_WINDOW_HOURS = 6
_MAX_AUTO_REWORK_CHAIN = 3

# 属于目标环境配置缺失、失效或需确认的错误码：转入原环境缺配置待办，绝不创建开发任务。
_ENVIRONMENT_CONFIG_CODES = frozenset({
    "config_needed",
    "deployment_configuration_required",
    "deployment_configuration_invalid",
    "deployment_configuration_mismatch",
    "missing_secret",
    "secret_revoked",
    "secret_reference_revoked",
    "secret_reference_unavailable",
    "secret_slot_required",
    "secret_recipient_confirmation_required",
    "secret_slot_changed_confirmation_required",
    "secret_confirmation_required",
    "deployment_secret_reference_unavailable",
    "deployment_secret_kind_mismatch",
    "config_file_missing",
    "config_file_required",
    "config_file_unavailable",
    "config_file_mode_invalid",
    "config_file_confirmation_required",
    "deployment_config_file_unavailable",
    "environment_parameter_invalid",
    "parameter_required",
    "runtime_input_check_failed",
    "remote_secret_mode_failed",
    "remote_secret_chown_failed",
    "remote_secret_permission_denied",
    "remote_config_file_invalid",
    "remote_bundle_inputs_missing",
})

# 属于目标节点、宿主容量、端口占用、网络通道、制品副本或权限/发布失效的错误码：交维护入口处理，绝不创建开发任务。
_NODE_OR_CAPACITY_CODES = frozenset({
    "host_capacity_insufficient",
    "deployment_target_capacity_exceeded",
    "deployment_resources_out_of_bounds",
    "remote_disk_hard_limit_exceeds_reservation",
    "remote_kernel_limit_exceeds_reservation",
    "resource_pool_not_registered",
    "disk_space_insufficient",
    "deployment_archive_space_insufficient",
    "port_conflict",
    "deployment_entry_port_conflict",
    "target_offline",
    "target_observation_missing",
    "target_observation_stale",
    "target_observation_binding_mismatch",
    "target_executor_reconciliation_pending",
    "target_state_unknown",
    "remote_unreachable",
    "deployment_https_unavailable",
    "permit_expired",
    "deployment_approval_expired",
    "deployment_plan_expired",
    "deployment_plan_expired_or_changed",
    "deployment_approval_credential_not_current",
    "deployment_policy_changed",
    "preauthorization_revoked",
    "release_invalid",
    "release_revoked",
    "release_validation_revoked",
    "release_validation_not_succeeded",
    "release_validation_missing",
    "source_acceptance_revoked",
    "human_test_revoked",
    "verification_not_applicable",
    "artifact_location_missing",
    "artifact_location_corrupted",
    "artifact_location_disabled",
    "artifact_location_unavailable",
    "artifact_not_registered",
    "artifact_content_mismatch",
    "artifact_platform_mismatch",
    "artifact_route_replan_required",
    "registry_artifact_unverified",
    "deployment_registry_credential_invalid",
    "deployment_platform_mismatch",
    "remote_registry_access_denied",
    "remote_archive_store_mismatch",
    "remote_artifact_not_in_plan",
    "remote_artifact_store_unavailable",
    "remote_artifact_node_only",
    "remote_executor_stale",
    "environment_execution_pending",
    "replan_required",
    "deployment_database_restart_required",
})

# 属于停止、取消或授权过期的非诊断信号，远端回报时不再无脑入队返工诊断。
_SKIP_AUTO_TRIAGE_CODES = frozenset({
    "deployment_cancel_requested",
    "deployment_stopped",
    "deployment_approval_expired",
    "deployment_plan_expired",
    "deployment_plan_expired_or_changed",
    "deployment_approval_credential_not_current",
    "deployment_policy_changed",
    "preauthorization_revoked",
    "permit_expired",
    "remote_executor_stale",
    "release_invalid",
    "release_revoked",
    "release_validation_revoked",
})


def should_enqueue_deployment_triage(step_id: str, reason_code: str | None) -> bool:
    """判断远端步骤失败是否需要入队自动诊断分流。"""
    if reason_code in _SKIP_AUTO_TRIAGE_CODES:
        return False
    if step_id == "artifact_prepare" and reason_code in _NODE_OR_CAPACITY_CODES:
        return False
    return True


def _is_node_or_capacity_code(code: str) -> bool:
    if code in _NODE_OR_CAPACITY_CODES:
        return True
    return code.startswith((
        "artifact_",
        "registry_",
        "release_",
        "source_acceptance_",
        "human_test_",
        "target_",
        "remote_artifact",
        "remote_registry",
        "remote_executor",
        "remote_archive",
        "deployment_target_",
        "deployment_https_",
        "deployment_approval_",
        "deployment_plan_",
        "deployment_policy_",
        "deployment_registry_",
        "deployment_platform_",
    ))


def _is_environment_config_code(code: str) -> bool:
    if code in _ENVIRONMENT_CONFIG_CODES:
        return True
    return code.startswith((
        "secret_",
        "config_file_",
        "parameter_",
        "environment_parameter_",
        "deployment_secret_",
        "deployment_config_file_",
        "deployment_configuration_",
        "remote_secret_",
        "remote_config_file_",
    ))


def classify_deployment_failure(
    reason_codes: Sequence[str],
    *,
    failed_step: str | None = None,
) -> tuple[DeploymentFailureCategory, str]:
    """将部署失败原因码和失败步骤明确分流为环境配置、节点/容量维护或仓库代码三类。"""
    codes = tuple(dict.fromkeys(code for code in reason_codes if code))
    if any(_is_environment_config_code(code) for code in codes):
        return (
            "environment_config",
            "请前往目标环境的运行配置页面补齐或修正缺失、失效的参数、密钥或配置文件并保存采用。",
        )
    if any(_is_node_or_capacity_code(code) for code in codes):
        if any(code in {"port_conflict", "deployment_entry_port_conflict"} for code in codes):
            return (
                "node_or_capacity",
                "请检查目标宿主机端口占用并释放冲突端口，或调整宿主机环境绑定后重新准备部署计划。",
            )
        if any("capacity" in code or "disk" in code or "space" in code or "resources" in code for code in codes):
            return (
                "node_or_capacity",
                "请前往宿主资源与节点维护页面核对剩余内存、CPU 与磁盘容量，调整配额或清理空间后重试。",
            )
        if any(code.startswith(("release_", "source_acceptance_", "human_test_")) for code in codes):
            return (
                "node_or_capacity",
                "当前 Release 或其验证依据已失效，请重新完成验收验证并发布有效版本后再部署。",
            )
        if any(code.startswith(("artifact_", "registry_", "remote_artifact", "remote_registry")) for code in codes):
            return (
                "node_or_capacity",
                "请核对目标节点制品副本位置或镜像仓库凭据，修复坏副本后重新生成计划。",
            )
        return (
            "node_or_capacity",
            "请前往节点与环境维护入口排查节点在线状态、执行器通道或预授权权限后重新发起部署。",
        )
    if failed_step == "runtime_input_check":
        return (
            "environment_config",
            "运行时输入核对未通过，请检查目标环境的普通参数、密钥与配置文件设置并保存采用。",
        )
    if failed_step == "artifact_prepare":
        return (
            "node_or_capacity",
            "制品准备阶段失败，请前往节点维护入口检查目标机归档库、磁盘空间和镜像加载状态。",
        )
    return (
        "repository_code",
        "已定位为应用代码、容器启动、健康检查或迁移脚本问题，可创建修复开发任务改代码后重新发布。",
    )


@dataclass(frozen=True, slots=True)
class DeploymentDiagnosis:
    plan_id: str
    binding_id: str
    environment_id: str
    target_id: str
    release_id: str
    repository_id: str
    source_revision_id: str
    source_commit: str
    original_task_id: str | None
    delivery_id: str | None
    approval_operation_id: str | None
    failed_step: str | None
    category: DeploymentFailureCategory
    recommended_action: str
    reason_codes: tuple[str, ...]
    problem_lines: tuple[str, ...]
    occupied_ports: tuple[int, ...]


def existing_rework_for_plan(connection, project_id: str, plan_id: str) -> DeploymentReworkResult | None:
    """同一部署计划若已有未取消的代码返工任务，直接返回原任务结果。"""
    payloads = connection.scalars(select(event_log.c.payload).where(
        event_log.c.project_id == project_id,
        event_log.c.aggregate_kind == "deployment",
        event_log.c.aggregate_id == plan_id,
        event_log.c.event_type == REWORK_EVENT_TYPE,
    ).order_by(event_log.c.created_at.desc(), event_log.c.aggregate_version.desc()).limit(8)).all()
    for payload in payloads:
        result = DeploymentReworkResult.model_validate(payload)
        if result.category != "repository_code" or not result.task_id:
            continue
        row = connection.execute(select(tasks.c.state, tasks.c.deleted_at).where(
            tasks.c.task_id == result.task_id,
        )).mappings().one_or_none()
        if row is not None and row["deleted_at"] is None and row["state"] != "cancelled":
            return result.model_copy(update={"already_exists": True})
    return None


def _resolve_delivery_id_for_release(connection, project_id: str, release) -> str | None:
    if release.delivery_id:
        return release.delivery_id
    if release.task_id:
        found = connection.scalar(select(project_deliveries.c.delivery_id).where(
            project_deliveries.c.project_id == project_id,
            project_deliveries.c.task_id == release.task_id,
        ))
        if found:
            return found
    return connection.scalar(
        select(project_deliveries.c.delivery_id)
        .where(
            project_deliveries.c.project_id == project_id,
            project_deliveries.c.release_id == release.release_id,
        )
        .order_by(project_deliveries.c.created_at.desc(), project_deliveries.c.delivery_id.desc())
        .limit(1)
    )


def _diagnose_plan_in_uow(
    uow,
    actor,
    project_id: str,
    plan_id: str,
    *,
    delivery_checks=(),
) -> DeploymentDiagnosis:
    connection = uow.connection
    context = delivery_context(uow, actor, project_id, "resource.read")
    plan_obj = read_object(connection, project_id, "plan", plan_id)
    plan = plan_obj.value
    release_obj = read_object(connection, project_id, "release", plan.release_id)
    release = release_obj.value

    occupied_ports: tuple[int, ...] = ()
    try:
        _, binding = lock_binding(connection, project_id, plan.binding.binding_id)
        _, observation, _ = fresh_target(connection, binding)
        occupied_ports = tuple(sorted(set(observation.conflicting_loopback_ports)))
    except TaskBoundaryError:
        occupied_ports = ()

    operation_id = connection.scalar(select(deployment_approvals.c.value_json["operation_id"].astext).where(
        deployment_approvals.c.project_id == project_id,
        deployment_approvals.c.plan_id == plan_id,
    ))

    reason_codes: list[str] = []
    problem_lines: list[str] = []
    failed_step: str | None = None

    if operation_id is not None:
        results = step_results(connection, operation_id)
        for step in plan.steps:
            res = results.get(step.step_id)
            if res is None or res.status == "succeeded":
                continue
            failed_step = step.step_id
            code = getattr(res, "reason_code", None) or f"deployment_step_{res.status}"
            reason_codes.append(code)
            detail = getattr(res, "detail", None) or getattr(res, "message", None) or ""
            line = f"执行步骤 {step.step_id} 状态为 {res.status}（原因码：{code}）"
            if detail:
                line += f"：{safe_context_text(str(detail))}"
            problem_lines.append(line)
        cancel_state = cancellation_status(connection, operation_id)
        if cancel_state and not problem_lines:
            reason_codes.append(f"deployment_{cancel_state}")
            problem_lines.append(f"部署操作 {operation_id} 当前状态为 {cancel_state}。")
    else:
        readiness = review_readiness(context, plan_obj, delivery_checks)
        for chk in readiness.checks:
            if chk.passed:
                continue
            reason_codes.append(chk.code)
            role_part = f"（服务 {chk.role}）" if chk.role else ""
            problem_lines.append(f"预检项 {chk.kind}{role_part} 未通过（{chk.code}）：{chk.detail}")

    deduped_codes = tuple(dict.fromkeys(reason_codes))
    category, recommended_action = classify_deployment_failure(deduped_codes, failed_step=failed_step)
    delivery_id = _resolve_delivery_id_for_release(connection, project_id, release)

    return DeploymentDiagnosis(
        plan_id=plan_id,
        binding_id=plan.binding.binding_id,
        environment_id=plan.binding.environment_id,
        target_id=plan.binding.target_id,
        release_id=plan.release_id,
        repository_id=release.repository_id,
        source_revision_id=release.source_revision_id,
        source_commit=release.source_commit,
        original_task_id=release.task_id,
        delivery_id=delivery_id,
        approval_operation_id=operation_id,
        failed_step=failed_step,
        category=category,
        recommended_action=recommended_action,
        reason_codes=deduped_codes,
        problem_lines=tuple(problem_lines),
        occupied_ports=occupied_ports,
    )


def _recent_auto_rework_count(connection, project_id: str, binding_id: str, since: datetime) -> int:
    rows = connection.execute(select(event_log.c.payload).where(
        event_log.c.project_id == project_id,
        event_log.c.event_type == REWORK_EVENT_TYPE,
        event_log.c.created_at >= since,
    ).order_by(event_log.c.created_at.desc()).limit(32)).scalars().all()
    return sum(
        1 for item in rows
        if isinstance(item, dict)
        and item.get("binding_id") == binding_id
        and item.get("trigger") == "auto"
        and item.get("category", "repository_code") == "repository_code"
    )


def _build_rework_task_text(
    diag: DeploymentDiagnosis,
    user_reason: str | None,
) -> tuple[str, str, str]:
    primary = diag.reason_codes[0] if diag.reason_codes else "deployment_issue"
    if diag.approval_operation_id is not None:
        title = f"修复部署执行失败（{diag.environment_id}）"
        summary = f"已为环境 {diag.environment_id} 的部署失败（{primary}）创建代码修复任务。"
    else:
        title = f"修复部署预检问题（{diag.environment_id}）"
        summary = f"已为环境 {diag.environment_id} 的预检问题（{primary}）创建代码修复任务。"

    lines = [
        f"环境 {diag.environment_id}（节点 {diag.target_id}）部署 Release {diag.release_id}（计划 {diag.plan_id}，源码版本 {diag.source_revision_id}，提交 {diag.source_commit[:12]}）遇到以下问题，请修改代码或运行声明后重新提交：",
    ]
    lines.extend(f"- {line}" for line in diag.problem_lines)
    if user_reason and user_reason.strip():
        lines.append(f"- 人工补充说明：{safe_context_text(user_reason.strip())}")
    lines.append(
        "修复要求：根据上述失败原因检查应用代码、Dockerfile、compose.yaml、cloudhelm.project.json 或健康探针/迁移脚本，"
        "完成必要自检和 compose.validate（allow_build=true）后冻结并提交有效候选。"
    )

    goal = "\n".join(lines).replace("\x00", "")
    if len(goal) > 3800:
        goal = goal[:3799] + "…"
    return title[:160], goal, summary[:1024]


def _inherit_task_policy(
    connection, project_id: str, original_task_id: str | None,
) -> tuple[TaskBudget, Literal["required", "disabled"], bool]:
    proj = connection.execute(select(
        projects.c.default_budget_amount,
        projects.c.default_budget_currency,
        projects.c.default_human_test,
        projects.c.default_human_test_skip_allowed,
    ).where(projects.c.project_id == project_id)).mappings().one_or_none()
    budget = TaskBudget(
        amount=(proj["default_budget_amount"] if proj else "20"),
        currency=(proj["default_budget_currency"] if proj else "USD"),
    )
    human_mode: Literal["required", "disabled"] = (
        "required" if (proj and proj["default_human_test"] == "required") else "disabled"
    )
    skip_allowed = bool(proj["default_human_test_skip_allowed"]) if proj else False
    if original_task_id:
        try:
            orig_task = read_task(connection, original_task_id, include_deleted=True)
            decl = read_declaration(connection, orig_task)
            budget = decl.budget
            from modules.tasks.records import read_registered_reference
            from packages.contracts.tasks.facts import HumanPolicyMetadata

            ref = read_registered_reference(connection, orig_task["project_id"], decl.human_test_policy_ref)
            if isinstance(ref.metadata, HumanPolicyMetadata):
                human_mode = "required" if ref.metadata.is_completion_gate else "disabled"
                skip_allowed = bool(ref.metadata.skip_allowed)
        except TaskBoundaryError:
            pass
    try:
        from modules.agent_runtime.model_config_store import resolve_selection_in_uow

        binding = resolve_selection_in_uow(connection, project_id)
        pricing = binding.model.pricing
        if (
            pricing.basis in {"custom", "official_snapshot"}
            and pricing.currency in {"USD", "CNY"}
            and pricing.currency != budget.currency
        ):
            budget = TaskBudget(amount=budget.amount, currency=pricing.currency)
    except TaskBoundaryError:
        pass
    return budget, human_mode, skip_allowed


def _authorize_rework_manage(uow, actor, project_id: str):
    resource = AuthoritativeResource(project_id, "project", project_id)
    decision = authorize_current(uow, actor, resource, "project.manage")
    authorize_current(uow, actor, resource, "resource.read")
    return resource, decision


def _authorize_rework_code(uow, actor, project_id: str):
    """确认需创建代码返工任务时再核对任务、工作区与归档权限。"""
    resource, decision = _authorize_rework_manage(uow, actor, project_id)
    authorize_current(uow, actor, resource, "operation.query")
    authorize_current(uow, actor, resource, "task.command")
    authorize_current(uow, actor, resource, "workspace.write")
    authorize_current(uow, actor, resource, "fact.archive")
    return resource, decision


def _record_triage_event(connection, project_id: str, plan_id: str, command_id: str, event_type: str, result: DeploymentReworkResult) -> None:
    prev_ver = int(connection.scalar(select(func.coalesce(func.max(event_log.c.aggregate_version), 0)).where(
        event_log.c.project_id == project_id,
        event_log.c.aggregate_kind == "deployment",
        event_log.c.aggregate_id == plan_id,
    )) or 0)
    append_event(
        connection,
        command_id=command_id,
        project_id=project_id,
        aggregate_kind="deployment",
        aggregate_id=plan_id,
        aggregate_version=prev_ver + 1,
        event_id=f"deployment-rework-{command_id}",
        event_type=event_type,
        schema_version=REWORK_EVENT_SCHEMA,
        payload=result,
    )


def _handle_environment_config_failure(
    engine,
    actor,
    project_id: str,
    command: CommandEnvelope,
    diag: DeploymentDiagnosis,
    trigger: Literal["manual", "auto"],
) -> DeploymentReworkResult:
    """环境配置类失败：写入或刷新原环境缺配置待办，绝不创建开发任务。"""
    with UnitOfWork(engine) as uow:
        _, decision = _authorize_rework_manage(uow, actor, project_id)
        if previous := lock_and_get(uow.connection, command):
            return DeploymentReworkResult.model_validate(previous.result)
        row, binding = lock_binding(uow.connection, project_id, diag.binding_id)
        manifest = read_object(uow.connection, project_id, "release", diag.release_id).value
        adopted_cfg = adopted_binding_config(
            uow.connection, project_id, diag.binding_id, int(row["config_revision"]),
        )
        live_cfg = live_binding_config(uow.connection, project_id, row["confirmed_config_revision_id"])
        live_manifest = (
            read_object(uow.connection, project_id, "release", row["confirmed_release_id"]).value
            if row["confirmed_release_id"] else None
        )
        adopted_manifest = resolve_manifest_for_config(
            uow.connection,
            project_id,
            adopted_cfg,
            target_manifest=manifest,
            live_release_id=row["confirmed_release_id"],
            live_config_id=row["confirmed_config_revision_id"],
        )
        hub_secrets = active_binding_secrets(uow.connection, project_id, diag.binding_id)
        hub_config_files = binding_config_files(uow.connection, project_id, diag.binding_id)
        analysis = analyze_config_compatibility(
            manifest,
            adopted_cfg,
            hub_secrets,
            hub_config_files,
            live_config=live_cfg,
            adopted_manifest=adopted_manifest,
            live_manifest=live_manifest,
        )
        resources = deployment_resources(uow.connection, project_id, adopted_cfg or live_cfg)
        primary = diag.reason_codes[0] if diag.reason_codes else "deployment_configuration_invalid"
        if not analysis.compatible or resources is None:
            todo_summary = format_missing_config_summary(
                binding.environment_id,
                diag.release_id,
                missing_resources=resources is None,
                missing_parameters=analysis.missing_parameters,
                missing_secret_slots=analysis.missing_secret_slots,
                missing_config_files=analysis.missing_config_files,
            )
        else:
            todo_summary = (
                f"环境 {binding.environment_id} 部署版本 {diag.release_id} 在配置校验阶段失败（{primary}），"
                "请核对参数、密钥或配置文件并重新保存采用。"
            )[:512]
        todo_id = upsert_config_todo_in_uow(
            uow.connection,
            project_id=project_id,
            delivery_id=diag.delivery_id,
            binding_id=diag.binding_id,
            release_id=diag.release_id,
            config_revision_id=(
                adopted_cfg.configuration.config_revision_id
                if adopted_cfg is not None
                else row["confirmed_config_revision_id"]
            ),
            source_command_id=command.command_id,
            missing_resources=resources is None,
            missing_parameters=analysis.missing_parameters,
            missing_secret_slots=analysis.missing_secret_slots,
            missing_config_files=analysis.missing_config_files,
            summary=todo_summary,
        )
        summary = (
            f"环境 {diag.environment_id} 的部署失败属于运行配置问题（{primary}），"
            f"已写入原环境配置待办 {todo_id}，未创建开发返工任务。"
        )[:1024]
        result = DeploymentReworkResult(
            command_id=command.command_id,
            plan_id=diag.plan_id,
            binding_id=diag.binding_id,
            release_id=diag.release_id,
            category="environment_config",
            task_id=None,
            todo_id=todo_id,
            approval_operation_id=diag.approval_operation_id,
            failed_step=diag.failed_step,
            recommended_action=diag.recommended_action[:256],
            already_exists=False,
            trigger=trigger,
            reason_codes=diag.reason_codes,
            summary=summary,
        )
        save_result(uow.connection, command, result, status_code=200, authorization=decision.envelope)
        _record_triage_event(uow.connection, project_id, diag.plan_id, command.command_id, TRIAGE_EVENT_TYPE, result)
        return result


def _handle_node_or_capacity_failure(
    engine,
    actor,
    project_id: str,
    command: CommandEnvelope,
    diag: DeploymentDiagnosis,
    trigger: Literal["manual", "auto"],
) -> DeploymentReworkResult:
    """节点/宿主容量/通道/权限类失败：直接返回维护指引，绝不创建开发任务或配置待办。"""
    with UnitOfWork(engine) as uow:
        _, decision = _authorize_rework_manage(uow, actor, project_id)
        if previous := lock_and_get(uow.connection, command):
            return DeploymentReworkResult.model_validate(previous.result)
        primary = diag.reason_codes[0] if diag.reason_codes else "node_or_capacity_issue"
        summary = (
            f"环境 {diag.environment_id}（节点 {diag.target_id}）的部署失败属于节点、容量或权限问题（{primary}），"
            "已交给维护入口处理，未创建开发返工任务。"
        )[:1024]
        result = DeploymentReworkResult(
            command_id=command.command_id,
            plan_id=diag.plan_id,
            binding_id=diag.binding_id,
            release_id=diag.release_id,
            category="node_or_capacity",
            task_id=None,
            todo_id=None,
            approval_operation_id=diag.approval_operation_id,
            failed_step=diag.failed_step,
            recommended_action=diag.recommended_action[:256],
            already_exists=False,
            trigger=trigger,
            reason_codes=diag.reason_codes,
            summary=summary,
        )
        save_result(uow.connection, command, result, status_code=200, authorization=decision.envelope)
        _record_triage_event(uow.connection, project_id, diag.plan_id, command.command_id, TRIAGE_EVENT_TYPE, result)
        return result


def create_deployment_rework(
    agents,
    actor,
    project_id: str,
    plan_id: str,
    request: CreateDeploymentReworkRequest,
    *,
    idempotency_key: str,
    trigger: Literal["manual", "auto"] = "manual",
) -> DeploymentReworkResult:
    """诊断部署失败原因并执行三路分流：环境配置入待办、节点容量交维护、代码问题建返工任务。"""
    with UnitOfWork(agents.control_engine) as uow:
        resource, _ = _authorize_rework_manage(uow, actor, project_id)
        approval_command = uow.connection.scalar(select(deployment_approvals.c.command_id).where(
            deployment_approvals.c.project_id == project_id,
            deployment_approvals.c.plan_id == plan_id,
        ))
        if trigger == "auto" and (not isinstance(actor, RecordedCommandActor) or actor.command_id != approval_command):
            raise IdentityError("authorization_binding_mismatch")
        intent = CommandIntent(
            request_schema_revision=REWORK_EVENT_SCHEMA, caller=actor.principal,
            scope=resource.scope, target=resource.target_scope, action="project.manage",
            expected_resource_revision=0,
        )
        body = DeliveryCommandBody(target_id=plan_id, request={"trigger": trigger, **request.model_dump(mode="json")})
        command = CommandEnvelope(
            **intent.model_dump(), command_id=uuid4().hex, idempotency_key=idempotency_key,
            request_digest=request_digest(intent, body),
        )
        if previous := lock_and_get(uow.connection, command):
            return DeploymentReworkResult.model_validate(previous.result)
        if existing := existing_rework_for_plan(uow.connection, project_id, plan_id):
            record_command_id(existing.command_id)
            return existing
        plan_obj = read_object(uow.connection, project_id, "plan", plan_id)
        release_obj = read_object(uow.connection, project_id, "release", plan_obj.value.release_id)

    delivery_checks = ()
    if approval_command is None and trigger == "manual" and os.environ.get("CLOUDHELM_REMOTE_PORT"):
        with UnitOfWork(agents.control_engine) as uow:
            delivery_checks = inspect_delivery(
                release_obj.value,
                plan_obj.value.registry_sources,
                connection=uow.connection,
                installation_id=plan_obj.value.binding.installation_id,
                artifact_routes=plan_obj.value.artifact_routes,
                target_platform=plan_obj.value.platform,
            )

    with UnitOfWork(agents.control_engine) as uow:
        if existing := existing_rework_for_plan(uow.connection, project_id, plan_id):
            record_command_id(existing.command_id)
            return existing
        diag = _diagnose_plan_in_uow(uow, actor, project_id, plan_id, delivery_checks=delivery_checks)
        if trigger == "manual" and not diag.problem_lines and not (request.reason and request.reason.strip()):
            raise TaskBoundaryError("deployment_rework_reason_required", status_code=422)

    if diag.category == "environment_config":
        return _handle_environment_config_failure(agents.engine, actor, project_id, command, diag, trigger)
    if diag.category == "node_or_capacity":
        return _handle_node_or_capacity_failure(agents.engine, actor, project_id, command, diag, trigger)

    # 确认属于仓库代码问题：核对返工护栏并基于 Release 的 source_revision_id 确定原分支与源码起点。
    with UnitOfWork(agents.control_engine) as uow:
        _authorize_rework_code(uow, actor, project_id)
        if existing := existing_rework_for_plan(uow.connection, project_id, plan_id):
            record_command_id(existing.command_id)
            return existing
        if trigger == "auto":
            proj_row = uow.connection.execute(select(
                projects.c.max_auto_rework_attempts,
            ).where(projects.c.project_id == project_id)).mappings().one_or_none()
            max_attempts = min(int((proj_row or {}).get("max_auto_rework_attempts") or 0), _MAX_AUTO_REWORK_CHAIN)
            if max_attempts <= 0:
                raise TaskBoundaryError("deployment_auto_rework_disabled")
            has_active_task = uow.connection.scalar(select(tasks.c.task_id).where(
                tasks.c.project_id == project_id,
                tasks.c.deleted_at.is_(None),
                tasks.c.state.in_(("draft", "active", "paused")),
            ).limit(1)) is not None
            if has_active_task:
                raise TaskBoundaryError("deployment_rework_task_already_active")
            since = datetime.now(UTC) - timedelta(hours=_AUTO_REWORK_WINDOW_HOURS)
            if _recent_auto_rework_count(uow.connection, project_id, diag.binding_id, since) >= max_attempts:
                raise TaskBoundaryError("deployment_auto_rework_limit_reached")

        resolved_source = read_source_revision(uow.connection, project_id, diag.source_revision_id)
        source = resolved_source.source
        if source.source_id != diag.repository_id:
            raise TaskBoundaryError("repair_repository_mismatch")

        original_delivery = None
        if diag.delivery_id is not None:
            original_delivery = uow.connection.execute(select(
                project_deliveries.c.source_id, project_deliveries.c.target_branch,
            ).where(
                project_deliveries.c.project_id == project_id,
                project_deliveries.c.delivery_id == diag.delivery_id,
            )).one_or_none()
        elif diag.original_task_id is not None:
            original_delivery = uow.connection.execute(select(
                project_deliveries.c.source_id, project_deliveries.c.target_branch,
            ).where(
                project_deliveries.c.project_id == project_id,
                project_deliveries.c.task_id == diag.original_task_id,
            )).one_or_none()
        if original_delivery is not None and original_delivery.source_id == source.source_id:
            source = source.model_copy(update={"target_branch": original_delivery.target_branch})

        budget, human_mode, skip_allowed = _inherit_task_policy(uow.connection, project_id, diag.original_task_id)

    commit, writable_globs, protected_globs, descriptor = verify_repository_head(
        agents.engineering_registration,
        source,
        diag.source_commit,
        (),
        source_revision_id=diag.source_revision_id,
    )
    checks = project_checks(descriptor)
    title, goal, summary = _build_rework_task_text(diag, request.reason)

    with UnitOfWork(agents.engine) as uow:
        _, decision = _authorize_rework_code(uow, actor, project_id)
        if previous := lock_and_get(uow.connection, command):
            return DeploymentReworkResult.model_validate(previous.result)
        if existing := existing_rework_for_plan(uow.connection, project_id, plan_id):
            record_command_id(existing.command_id)
            return existing
        if trigger == "auto":
            context = delivery_context(uow, actor, project_id, "resource.read")
            lock_binding(uow.connection, project_id, diag.binding_id)
            approval = read_object(uow.connection, project_id, "approval", plan_id).value
            check_approval_current(
                context, plan_obj, approval, uow.connection.scalar(select(func.clock_timestamp())), for_repair=True,
            )
        created = accept_deployment_code_rework_in_uow(
            uow,
            actor,
            project_id=project_id,
            command_id=command.command_id,
            authorization=decision,
            source_id=source.source_id,
            commit=commit,
            target_branch=source.target_branch,
            binding_id=diag.binding_id,
            title=title,
            goal=goal,
            budget=budget,
            writable_globs=writable_globs,
            protected_globs=protected_globs,
            checks=checks,
            human_mode=human_mode,
            skip_allowed=skip_allowed,
            collaboration_mode=request.collaboration_mode,
            client=agents.client,
        )
        rework_result = DeploymentReworkResult(
            command_id=command.command_id,
            plan_id=plan_id,
            binding_id=diag.binding_id,
            release_id=diag.release_id,
            category="repository_code",
            task_id=created.task.task_id,
            todo_id=None,
            approval_operation_id=diag.approval_operation_id,
            failed_step=diag.failed_step,
            recommended_action=diag.recommended_action[:256],
            already_exists=False,
            trigger=trigger,
            reason_codes=diag.reason_codes,
            summary=summary,
        )
        save_result(uow.connection, command, rework_result, status_code=201, authorization=decision.envelope)
        _record_triage_event(uow.connection, project_id, plan_id, command.command_id, REWORK_EVENT_TYPE, rework_result)
        return rework_result
