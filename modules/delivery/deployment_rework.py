"""部署预检未通过或部署执行失败时，创建并自动启动关联的修复研发任务。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
import os
from typing import Literal
from uuid import uuid4

from sqlalchemy import func, select

from database.commands import lock_and_get, save_result
from database.uow import UnitOfWork
from modules.agent_runtime.source_context import safe_context_text
from modules.collaboration.errors import TaskBoundaryError
from modules.collaboration.facts import read_declaration
from modules.collaboration.guards import read_task
from modules.collaboration.project_inputs import create_bound_task, project_checks
from modules.collaboration.tables import tasks
from modules.delivery.cancel_application import cancellation_status
from modules.delivery.deployment_application import delivery_context
from modules.delivery.deployment_control import check_approval_current
from modules.delivery.deployment_readiness import inspect_delivery, review_readiness
from modules.delivery.deployment_store import lock_binding, read_object
from modules.delivery.deployment_tables import deployment_approvals
from modules.delivery.remote_store import step_results
from modules.delivery.target_facts import fresh_target
from modules.identity.actors import AuthoritativeResource, RecordedCommandActor
from modules.identity.authorization import authorize_current
from modules.identity.errors import IdentityError
from modules.operations.repair_source import register_task_commit
from modules.projects.deployment_adoption import _check_head
from modules.projects.deployment_analysis import registered_source
from modules.projects.deliveries import record_delivery
from modules.projects.tables import project_deliveries, projects
from modules.sync.events import append_event
from modules.sync.tables import event_log
from packages.contracts.p0.identity_contracts import CommandEnvelope, CommandIntent, request_digest
from packages.contracts.p1.delivery_requests import (
    CreateDeploymentReworkRequest,
    DeliveryCommandBody,
    DeploymentReworkResult,
)
from packages.contracts.p1.task_requests import TaskBudget

REWORK_EVENT_SCHEMA = "p1-deployment-rework-r1"
REWORK_EVENT_TYPE = "deployment.rework_created"
_AUTO_REWORK_WINDOW_HOURS = 6
_MAX_AUTO_REWORK_CHAIN = 3

# 预检阶段可由 Agent 改代码/Compose 修复的错误码（排除节点离线、HTTPS 通道、配额、凭据等基础设施问题）。
_AUTO_FIXABLE_READINESS_CODES = frozenset({
    "deployment_entry_port_conflict",
    "deployment_configuration_invalid",
})

# 部署执行阶段属于纯基础设施/配额/远端通道问题，不自动触发代码返工。
_NON_CODE_STEP_FAILURE_CODES = frozenset({
    "remote_registry_access_denied",
    "remote_archive_store_mismatch",
    "deployment_target_capacity_exceeded",
    "remote_artifact_not_in_plan",
    "remote_artifact_store_unavailable",
    "remote_artifact_node_only",
    "remote_executor_stale",
    "target_observation_stale",
    "target_observation_missing",
    "target_state_unknown",
})


@dataclass(frozen=True, slots=True)
class DeploymentDiagnosis:
    plan_id: str
    binding_id: str
    environment_id: str
    target_id: str
    release_id: str
    source_commit: str
    original_task_id: str | None
    approved: bool
    reason_codes: tuple[str, ...]
    problem_lines: tuple[str, ...]
    occupied_ports: tuple[int, ...]
    auto_fixable: bool


def existing_rework_for_plan(connection, project_id: str, plan_id: str) -> DeploymentReworkResult | None:
    payloads = connection.scalars(select(event_log.c.payload).where(
        event_log.c.project_id == project_id,
        event_log.c.aggregate_kind == "deployment",
        event_log.c.aggregate_id == plan_id,
        event_log.c.event_type == REWORK_EVENT_TYPE,
    ).order_by(event_log.c.created_at.desc(), event_log.c.aggregate_version.desc()).limit(8)).all()
    for payload in payloads:
        result = DeploymentReworkResult.model_validate(payload)
        row = connection.execute(select(tasks.c.state, tasks.c.deleted_at).where(
            tasks.c.task_id == result.task_id,
        )).mappings().one_or_none()
        if row is not None and row["deleted_at"] is None and row["state"] != "cancelled":
            return result.model_copy(update={"already_exists": True})
    return None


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
    auto_fixable = False

    if operation_id is not None:
        results = step_results(connection, operation_id)
        for step in plan.steps:
            res = results.get(step.step_id)
            if res is None or res.status == "succeeded":
                continue
            code = getattr(res, "reason_code", None) or f"deployment_step_{res.status}"
            reason_codes.append(code)
            detail = getattr(res, "detail", None) or getattr(res, "message", None) or ""
            line = f"执行步骤 {step.step_id} 状态为 {res.status}（原因码：{code}）"
            if detail:
                line += f"：{safe_context_text(str(detail))}"
            problem_lines.append(line)
            if res.status == "failed_known" and code not in _NON_CODE_STEP_FAILURE_CODES:
                auto_fixable = True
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
            if chk.code in _AUTO_FIXABLE_READINESS_CODES:
                auto_fixable = True

    return DeploymentDiagnosis(
        plan_id=plan_id,
        binding_id=plan.binding.binding_id,
        environment_id=plan.binding.environment_id,
        target_id=plan.binding.target_id,
        release_id=plan.release_id,
        source_commit=release.source_commit,
        original_task_id=release.task_id,
        approved=operation_id is not None,
        reason_codes=tuple(dict.fromkeys(reason_codes)),
        problem_lines=tuple(problem_lines),
        occupied_ports=occupied_ports,
        auto_fixable=auto_fixable,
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
    )


def _build_rework_task_text(
    diag: DeploymentDiagnosis,
    user_reason: str | None,
) -> tuple[str, str, str]:
    primary = diag.reason_codes[0] if diag.reason_codes else "deployment_issue"
    if primary == "deployment_entry_port_conflict":
        title = f"修复部署端口冲突（{diag.environment_id}）"
        summary = f"已为环境 {diag.environment_id} 的入口端口冲突自动创建修复任务。"
    elif diag.approved:
        title = f"修复部署执行失败（{diag.environment_id}）"
        summary = f"已为环境 {diag.environment_id} 的部署失败（{primary}）创建修复任务。"
    else:
        title = f"修复部署预检问题（{diag.environment_id}）"
        summary = f"已为环境 {diag.environment_id} 的预检问题（{primary}）创建修复任务。"

    lines = [
        f"环境 {diag.environment_id}（节点 {diag.target_id}）部署 Release {diag.release_id}（计划 {diag.plan_id}，原提交 {diag.source_commit[:12]}）遇到以下问题，请直接修改代码或交付配置后重新提交：",
    ]
    lines.extend(f"- {line}" for line in diag.problem_lines)
    if user_reason and user_reason.strip():
        lines.append(f"- 人工补充说明：{safe_context_text(user_reason.strip())}")

    if "deployment_entry_port_conflict" in diag.reason_codes:
        occupied_text = (
            "、".join(str(p) for p in diag.occupied_ports[:32])
            if diag.occupied_ports else "8080"
        )
        lines.append(
            f"修复要求：目标机以下宿主机端口已被占用（{occupied_text}）。请修改 compose.yaml 中暴露到 127.0.0.1 的宿主机发布端口，"
            "改用一个未被占用的高位端口（建议 18080～28080 之间，不要使用上述已占用端口），保持容器内监听端口与 cloudhelm.project.json 的 preview/healthcheck 配置一致，"
            "调用 compose.validate（allow_build=true）验证通过后冻结并提交候选。"
        )
    else:
        lines.append(
            "修复要求：根据上述失败原因检查代码、Dockerfile、compose.yaml、cloudhelm.project.json 或健康探针/迁移配置，"
            "完成必要自检和 compose.validate（allow_build=true）后冻结并提交有效候选。"
        )

    goal = "\n".join(lines).replace("\x00", "")
    if len(goal) > 3800:
        goal = goal[:3799] + "…"
    return title[:160], goal, summary[:1024]


def _inherit_task_policy(
    connection, project_id: str, original_task_id: str | None,
) -> tuple[TaskBudget, Literal["required", "disabled"], bool]:
    default_budget = TaskBudget(amount="20", currency="USD")
    budget = default_budget
    human_mode: Literal["required", "disabled"] = "disabled"
    skip_allowed = False
    if original_task_id:
        try:
            orig_task = read_task(connection, original_task_id, include_deleted=True)
            decl = read_declaration(connection, orig_task)
            budget = decl.budget
            from modules.collaboration.records import read_registered_reference
            from packages.contracts.p1.task_facts import HumanPolicyMetadata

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


def _authorize_rework_project(uow, actor, project_id: str):
    """返工先核对项目权限，创建任务后再按新任务授权绑定输入和启动。"""
    resource = AuthoritativeResource(project_id, "project", project_id)
    decision = authorize_current(uow, actor, resource, "project.manage")
    authorize_current(uow, actor, resource, "resource.read")
    authorize_current(uow, actor, resource, "operation.query")
    authorize_current(uow, actor, resource, "task.command")
    authorize_current(uow, actor, resource, "workspace.write")
    authorize_current(uow, actor, resource, "fact.archive")
    return resource, decision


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
    """检查部署失败原因，从本次部署的源码提交启动修复。"""
    # 1. 核对来源命令和本次请求，再查同一计划是否已有修复任务。
    with UnitOfWork(agents.control_engine) as uow:
        resource, _ = _authorize_rework_project(uow, actor, project_id)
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
        previous = lock_and_get(uow.connection, command)
        if previous is not None:
            return DeploymentReworkResult.model_validate(previous.result)
        existing = existing_rework_for_plan(uow.connection, project_id, plan_id)
        if existing is not None:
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
            )

    # 2. 在只读事务内诊断计划问题并校验自动返工护栏。
    with UnitOfWork(agents.control_engine) as uow:
        existing = existing_rework_for_plan(uow.connection, project_id, plan_id)
        if existing is not None:
            return existing
        diag = _diagnose_plan_in_uow(uow, actor, project_id, plan_id, delivery_checks=delivery_checks)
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
            if not diag.auto_fixable:
                raise TaskBoundaryError("deployment_failure_not_auto_fixable")
        elif not diag.problem_lines and not (request.reason and request.reason.strip()):
            raise TaskBoundaryError("deployment_rework_reason_required", status_code=422)

        source, _ = registered_source(uow.connection, project_id)
        original = uow.connection.execute(select(
            project_deliveries.c.source_id, project_deliveries.c.target_branch,
        ).where(project_deliveries.c.task_id == diag.original_task_id)).one_or_none()
        if original:
            if original.source_id != source.source_id:
                raise TaskBoundaryError("repair_repository_mismatch")
            source = source.model_copy(update={"target_branch": original.target_branch})
        budget, human_mode, skip_allowed = _inherit_task_policy(uow.connection, project_id, diag.original_task_id)

    commit, writable_globs, protected_globs, descriptor = _check_head(
        agents.engineering_registration, source, diag.source_commit, (),
    )
    checks = project_checks(descriptor)
    title, goal, summary = _build_rework_task_text(diag, request.reason)

    # 3. 在单一事务内登记提交引用、创建并启动修复任务、保存命令与事件。
    with UnitOfWork(agents.engine) as uow:
        _, decision = _authorize_rework_project(uow, actor, project_id)
        previous = lock_and_get(uow.connection, command)
        if previous is not None:
            return DeploymentReworkResult.model_validate(previous.result)
        existing = existing_rework_for_plan(uow.connection, project_id, plan_id)
        if existing is not None:
            return existing
        if trigger == "auto":
            context = delivery_context(uow, actor, project_id, "resource.read")
            lock_binding(uow.connection, project_id, diag.binding_id)
            approval = read_object(uow.connection, project_id, "approval", plan_id).value
            check_approval_current(context, plan_obj, approval, uow.connection.scalar(select(func.clock_timestamp())),
                                   for_repair=True)
        now = uow.connection.scalar(select(func.clock_timestamp()))
        source_ref = register_task_commit(
            uow.connection, project_id, source.source_id, commit, now, decision.envelope,
        )
        project_rev = int(uow.connection.scalar(select(projects.c.revision).where(
            projects.c.project_id == project_id,
        )))
        created = create_bound_task(
            uow, actor, project_id, project_rev, command.command_id, source_ref, checks,
            title=title, goal=goal, budget=budget,
            paths=writable_globs, protected_globs=protected_globs, target_branch=source.target_branch,
            human_test=human_mode, skip_allowed=skip_allowed,
            mode=request.collaboration_mode, client=agents.client,
        )
        record_delivery(uow.connection, project_id, command.command_id, created.task.task_id,
                        "deployment_rework", source_ref, source.target_branch, binding_id=diag.binding_id)
        rework_result = DeploymentReworkResult(
            command_id=command.command_id,
            plan_id=plan_id,
            binding_id=diag.binding_id,
            release_id=diag.release_id,
            task_id=created.task.task_id,
            already_exists=False,
            trigger=trigger,
            reason_codes=diag.reason_codes,
            summary=summary,
        )
        save_result(uow.connection, command, rework_result, status_code=201, authorization=decision.envelope)
        prev_ver = int(uow.connection.scalar(select(func.coalesce(func.max(event_log.c.aggregate_version), 0)).where(
            event_log.c.project_id == project_id,
            event_log.c.aggregate_kind == "deployment",
            event_log.c.aggregate_id == plan_id,
            event_log.c.event_type == REWORK_EVENT_TYPE,
        )) or 0)
        append_event(
            uow.connection,
            command_id=command.command_id,
            project_id=project_id,
            aggregate_kind="deployment",
            aggregate_id=plan_id,
            aggregate_version=prev_ver + 1,
            event_id=f"deployment-rework-{command.command_id}",
            event_type=REWORK_EVENT_TYPE,
            schema_version=REWORK_EVENT_SCHEMA,
            payload=rework_result,
        )
        return rework_result
