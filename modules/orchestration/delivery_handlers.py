"""发布后衔接、环境顺序部署推进、过关检查与部署失败分流处理器。"""

from __future__ import annotations

from types import SimpleNamespace

from sqlalchemy import func, select

from database.uow import UnitOfWork
from modules.tasks.autopilot import admit_task
from modules.common.errors import TaskBoundaryError
from modules.tasks.tables import tasks
from modules.delivery.autopilot import admit_delivery, admit_release
from modules.common.outcomes import make_bounded_dedupe_key
from modules.delivery.cancel_application import cancellation_status
from modules.delivery.closeout_application import operation_closed
from modules.orchestration.delivery_source_advance import (
    _build_definition_for_source,
    _find_valid_release_for_build,
    _invoke_accept_release_validation,
    _invoke_create_release,
    _recorded_build_operation_for_delivery,
    _resolve_completed_merged_report,
    _resolve_completed_release_subject,
    _short_hash,
    _target_platform_for_bindings,
    _task_completed_and_current,
    advance_delivery_source,
    handle_after_completed,
)
from modules.delivery.deployment_application import approve_prepared_plan
from modules.delivery.deployment_prepare import prepare_deployment
from modules.delivery.deployment_store import approval_operation_id, plan_binding_id, plan_release_id, read_object
from modules.delivery.deployment_tables import deployment_approvals, deployment_plans, environment_bindings
from modules.delivery.remote_store import step_results
from modules.delivery.target_facts import fresh_target, target_reconciliation_pending
from modules.orchestration.integration_handlers import resolve_project_actor_in_uow
from modules.maintenance.conflicts import environment_operation_conflict, maintenance_unconfirmed
from modules.operations.monitoring_activation import latest_monitoring_observation, resolve_monitoring_policy
from modules.projects.deliveries import delivery_targets
from modules.projects.tables import project_deliveries
from modules.releases.requests import read_delivery_start_options
from modules.releases.tables import release_validations, releases
from modules.releases.validation import latest_release_validation_for_delivery, read_release_validation
from modules.releases.validity import check_release_validity
from modules.workflow.autopilot import AutopilotContext, register_autopilot_handler
from modules.common.outcomes import AutopilotOutcome
from packages.contracts.deployments.prepare import PrepareDeploymentRequest
from packages.contracts.deployments.records import EnvironmentBinding
from packages.contracts.deployments.requests import CreateDeploymentReworkRequest, CreateReleaseRequest
from packages.contracts.releases.validations import ReleaseValidationRecord


def _validation_row_to_record(row) -> ReleaseValidationRecord:
    data = dict(row["value_json"])
    data.update({
        "state": row["state"], "stage": row["stage"],
        "revoked_at": row["revoked_at"], "revoked_reason": row["revoked_reason"],
        "updated_at": row["updated_at"], "finished_at": row["finished_at"],
    })
    return ReleaseValidationRecord.model_validate(data)


def _lookup_validation_for_after_check(
    connection, project_id: str, ctx: AutopilotContext, *, delivery_id: str | None, task_id: str | None,
) -> ReleaseValidationRecord | None:
    if ctx.related_object_kind == "release_validation" and ctx.related_object_id:
        found = read_release_validation(connection, project_id, ctx.related_object_id)
        if found is not None:
            return found
    if delivery_id is not None:
        found = latest_release_validation_for_delivery(connection, project_id, delivery_id)
        if found is not None:
            return found
    if task_id is not None:
        row = connection.execute(
            select(release_validations)
            .where(release_validations.c.project_id == project_id, release_validations.c.task_id == task_id)
            .order_by(release_validations.c.created_at.desc(), release_validations.c.operation_id.desc())
            .limit(1)
        ).mappings().one_or_none()
        if row is not None:
            return _validation_row_to_record(row)
    return None


def handle_delivery_advance_source(ctx: AutopilotContext) -> AutopilotOutcome:
    """推进直接源码交付链路，并在 Release 就绪时转入顺序部署准备。"""
    return advance_delivery_source(ctx, prepare_deployments=_prepare_deployments_in_order)


def handle_after_release_check(ctx: AutopilotContext) -> AutopilotOutcome:
    """任务合入路径发布验证通过后，统一调用 releases.commands.create_release 生成 Release。"""
    runtime = ctx.runtime
    if runtime is None:
        raise RuntimeError("autopilot_runtime_missing")

    with UnitOfWork(runtime.control_engine) as uow:
        task = uow.connection.execute(select(tasks).where(tasks.c.task_id == ctx.subject_id)).mappings().one_or_none()
        if not _task_completed_and_current(task, ctx):
            return AutopilotOutcome("completed", "task_not_completed")
        delivery_id = uow.connection.scalar(select(project_deliveries.c.delivery_id).where(
            project_deliveries.c.project_id == ctx.project_id, project_deliveries.c.task_id == ctx.subject_id,
        ))
        validation = _lookup_validation_for_after_check(
            uow.connection, ctx.project_id, ctx, delivery_id=delivery_id, task_id=ctx.subject_id,
        )
        if validation is None:
            return AutopilotOutcome("failed", "release_validation_not_found")
        if validation.state != "succeeded" or validation.revoked_at is not None:
            return AutopilotOutcome("failed", validation.revoked_reason or validation.reason_code or "release_validation_not_succeeded")
        actor = (
            ctx.actor if ctx.actor.source_scope.resource_kind == "project"
            else resolve_project_actor_in_uow(uow, task, ctx.actor)
        )
        if actor is None:
            return AutopilotOutcome("failed", "project_actor_unavailable")

    ok, _, code = _invoke_create_release(
        runtime, actor, ctx.project_id,
        CreateReleaseRequest(validation_operation_id=validation.operation_id, delivery_id=validation.delivery_id or delivery_id),
        idempotency_key=f"auto-release-{_short_hash(validation.operation_id)}",
    )
    return AutopilotOutcome("ready", "release_created") if ok else AutopilotOutcome("failed", code)


def handle_after_release_validation(ctx: AutopilotContext) -> AutopilotOutcome:
    """项目交付路径发布验证通过后，统一调用 releases.commands.create_release 生成 Release。"""
    runtime = ctx.runtime
    if runtime is None:
        raise RuntimeError("autopilot_runtime_missing")
    delivery_id = ctx.subject_id

    with UnitOfWork(runtime.control_engine) as uow:
        row = uow.connection.execute(select(
            project_deliveries.c.delivery_id, project_deliveries.c.task_id,
        ).where(
            project_deliveries.c.project_id == ctx.project_id, project_deliveries.c.delivery_id == delivery_id,
        )).one_or_none()
        if row is None:
            return AutopilotOutcome("failed", "delivery_not_found")
        stop_after, _ = read_delivery_start_options(uow.connection, ctx.project_id, delivery_id)
        validation = _lookup_validation_for_after_check(
            uow.connection, ctx.project_id, ctx, delivery_id=delivery_id, task_id=row.task_id,
        )
        if validation is None:
            return AutopilotOutcome("failed", "release_validation_not_found")
        if validation.state != "succeeded" or validation.revoked_at is not None:
            return AutopilotOutcome("failed", validation.revoked_reason or validation.reason_code or "release_validation_not_succeeded")

    is_release_only = stop_after == "release"
    ok, _, code = _invoke_create_release(
        runtime, ctx.actor, ctx.project_id,
        CreateReleaseRequest(validation_operation_id=validation.operation_id, delivery_id=delivery_id),
        idempotency_key=f"auto-release-{_short_hash(validation.operation_id)}",
        skip_prepare_deployments=is_release_only,
    )
    if not ok:
        return AutopilotOutcome("failed", code)
    return AutopilotOutcome("completed" if is_release_only else "ready", "release_created")


def environment_release_gate(
    connection, project_id: str, binding_row, release_id: str, *, monitoring_policy: str,
) -> tuple[bool, AutopilotOutcome | None]:
    """核对目标环境是否已确认生效该 Release，并在策略要求时确认部署后监测已通过首轮样本。"""
    if binding_row["confirmed_release_id"] != release_id or binding_row["active_operation_id"] is not None:
        return False, None
    binding_id = binding_row["binding_id"]
    if maintenance_unconfirmed(connection, binding_id):
        return False, None
    confirmed_op, confirmed_plan_id = binding_row["confirmed_operation_id"], binding_row["confirmed_plan_id"]
    if not confirmed_op or not confirmed_plan_id:
        return False, None
    if operation_closed(connection, confirmed_op) or cancellation_status(connection, confirmed_op, project_id=project_id):
        return False, None
    plan = read_object(connection, project_id, "plan", confirmed_plan_id).value
    if plan.release_id != release_id:
        return False, None
    results = step_results(connection, confirmed_op)
    if any(res.status in {"failed_known", "unknown"} for res in results.values()):
        return False, None
    if not all(step.step_id in results and results[step.step_id].status == "succeeded" for step in plan.steps):
        return False, None
    health = results.get("health_verify")
    if health is None or health.status != "succeeded" or health.state.release_id != release_id:
        return False, None

    if monitoring_policy != "environment":
        return True, None
    obs = latest_monitoring_observation(connection, binding_id, operation_id=confirmed_op)
    if obs is None or obs.status == "pending_first_sample":
        return False, AutopilotOutcome("waiting_external", "monitoring_observation_pending")
    if obs.status in {"gap", "failed"}:
        return False, AutopilotOutcome("waiting_user", obs.reason_code or f"monitoring_{obs.status}")
    return obs.status == "passed", None


def _environment_passed_release(
    connection, project_id: str, binding_row, release_id: str, *, monitoring_policy: str = "environment",
) -> bool:
    passed, _ = environment_release_gate(
        connection, project_id, binding_row, release_id, monitoring_policy=monitoring_policy,
    )
    return passed


def has_approved_unstarted_plan(connection, project_id: str, binding_row, release_id: str, now) -> bool:
    plans, approvals = deployment_plans.c, deployment_approvals.c
    rows = connection.execute(
        select(plans.plan_id, approval_operation_id().label("operation_id"))
        .select_from(deployment_plans.join(
            deployment_approvals,
            (approvals.plan_id == plans.plan_id) & (approvals.project_id == plans.project_id),
        ))
        .where(
            plans.project_id == project_id,
            plan_binding_id() == binding_row["binding_id"],
            plan_release_id() == release_id,
        )
        .order_by(approvals.created_at.desc())
        .limit(4)
    ).mappings().all()
    for row in rows:
        op_id = row["operation_id"]
        if operation_closed(connection, op_id) or cancellation_status(connection, op_id, project_id=project_id):
            continue
        plan = read_object(connection, project_id, "plan", row["plan_id"]).value
        approval = read_object(connection, project_id, "approval", row["plan_id"]).value
        if (
            plan.expected_state.environment_revision == binding_row["environment_revision"]
            and plan.start_before > now
            and approval.expires_at > now
        ):
            return True
    return False


def _resolve_prepare_subject(connection, ctx: AutopilotContext) -> tuple[str | None, str | None, str | None]:
    """解析本次部署推进对应的 (release_id, delivery_id, task_id)。"""
    if ctx.subject_kind == "delivery":
        d_row = connection.execute(select(
            project_deliveries.c.delivery_id, project_deliveries.c.release_id,
            project_deliveries.c.task_id, project_deliveries.c.source_revision_id,
        ).where(
            project_deliveries.c.project_id == ctx.project_id, project_deliveries.c.delivery_id == ctx.subject_id,
        )).one_or_none()
        if d_row is None:
            return None, ctx.subject_id, None
        release_id = d_row.release_id
        if release_id is None:
            release_id = connection.scalar(
                select(releases.c.release_id)
                .where(releases.c.project_id == ctx.project_id, releases.c.delivery_id == d_row.delivery_id)
                .order_by(releases.c.created_at.desc(), releases.c.release_id.desc()).limit(1)
            )
        if release_id is None and d_row.task_id is not None:
            release_id = connection.scalar(
                select(releases.c.release_id)
                .where(
                    releases.c.project_id == ctx.project_id, releases.c.task_id == d_row.task_id,
                    releases.c.revoked_at.is_(None),
                )
                .order_by(releases.c.created_at.desc(), releases.c.release_id.desc()).limit(1)
            )
        if release_id is None and d_row.source_revision_id is not None:
            release_id = connection.scalar(
                select(releases.c.release_id)
                .where(
                    releases.c.project_id == ctx.project_id,
                    releases.c.source_revision_id == d_row.source_revision_id,
                    releases.c.revoked_at.is_(None),
                )
                .order_by(releases.c.created_at.desc(), releases.c.release_id.desc()).limit(1)
            )
        return release_id, d_row.delivery_id, d_row.task_id

    release_id = ctx.subject_id
    rel_row = connection.execute(select(releases.c.delivery_id, releases.c.task_id).where(
        releases.c.project_id == ctx.project_id, releases.c.release_id == release_id,
    )).one_or_none()
    if rel_row is None:
        return None, None, None

    delivery_id = rel_row.delivery_id
    if delivery_id is None and rel_row.task_id is not None:
        delivery_id = connection.scalar(select(project_deliveries.c.delivery_id).where(
            project_deliveries.c.project_id == ctx.project_id, project_deliveries.c.task_id == rel_row.task_id,
        ))
    if delivery_id is None:
        delivery_id = connection.scalar(
            select(project_deliveries.c.delivery_id)
            .where(project_deliveries.c.project_id == ctx.project_id, project_deliveries.c.release_id == release_id)
            .order_by(project_deliveries.c.created_at.desc(), project_deliveries.c.delivery_id.desc()).limit(1)
        )
    return release_id, delivery_id, rel_row.task_id


def _select_next_pending_binding(
    runtime, ctx: AutopilotContext, *, release_id: str, delivery_id: str | None, task_id: str | None,
) -> tuple[str | None, int, AutopilotOutcome | None]:
    """按目标环境顺序查找首个尚未通过上线观察的环境，遇到阻塞则停在当前环境。"""
    with UnitOfWork(runtime.control_engine) as uow:
        db = uow.connection
        validity = check_release_validity(db, ctx.project_id, release_id)
        if not validity.valid:
            return None, 0, AutopilotOutcome("completed", validity.reasons[0] if validity.reasons else "release_invalid")

        if delivery_id is not None:
            stop_after, _ = read_delivery_start_options(db, ctx.project_id, delivery_id)
            if stop_after == "release":
                return None, 0, AutopilotOutcome("completed", "release_without_deployment_targets")

        targets = delivery_targets(db, task_id=task_id, delivery_id=delivery_id, release_id=release_id)
        if not targets:
            return None, 0, AutopilotOutcome("completed", "release_without_deployment_targets")

        rows = db.execute(select(environment_bindings).where(
            environment_bindings.c.project_id == ctx.project_id, environment_bindings.c.binding_id.in_(targets),
        )).mappings().all()
        bindings = {row["binding_id"]: row for row in rows}
        now = db.scalar(select(func.clock_timestamp()))
        monitoring_policy = resolve_monitoring_policy(db, ctx.project_id, delivery_id=delivery_id, release_id=release_id)

        for binding_id in targets:
            row = bindings.get(binding_id)
            if row is None:
                return None, 0, AutopilotOutcome("failed", "environment_binding_not_found")
            passed, monitoring_hold = environment_release_gate(
                db, ctx.project_id, row, release_id, monitoring_policy=monitoring_policy,
            )
            if passed:
                continue
            if monitoring_hold is not None:
                return None, 0, monitoring_hold

            active_op = row["active_operation_id"]
            if active_op is not None:
                results = step_results(db, active_op)
                if any(res.status in {"failed_known", "unknown"} for res in results.values()):
                    return None, 0, AutopilotOutcome("waiting_user", "environment_execution_pending")
                return None, 0, AutopilotOutcome("waiting_external", "environment_execution_pending")
            if environment_operation_conflict(db, binding_id, now=now) is not None:
                return None, 0, AutopilotOutcome("waiting_external", "environment_execution_pending")
            binding = EnvironmentBinding.model_validate(row["value_json"])
            if target_reconciliation_pending(db, binding.installation_id):
                return None, 0, AutopilotOutcome("waiting_external", "target_executor_reconciliation_pending")
            if has_approved_unstarted_plan(db, ctx.project_id, row, release_id, now):
                return None, 0, AutopilotOutcome("waiting_external", "deployment_awaiting_remote_agent")
            try:
                fresh_target(db, binding)
            except TaskBoundaryError as error:
                return None, 0, AutopilotOutcome("waiting_external", error.code)
            return binding_id, int(row["config_revision"]), None

    return None, 0, AutopilotOutcome("completed", "all_target_environments_deployed")


def _prepare_and_approve_binding(
    runtime, ctx: AutopilotContext, *, release_id: str, delivery_id: str | None,
    binding_id: str, config_revision: int,
) -> AutopilotOutcome:
    """为指定环境准备部署计划、核对预检结果并按预授权批准入队。"""
    prep_key = make_bounded_dedupe_key(
        "auto-prepare-plan", delivery_id or "manual", release_id,
        binding_id, f"cfgrev{config_revision}", _short_hash(ctx.workflow_id),
    )
    prepared = prepare_deployment(
        runtime.engine, runtime.control_engine, ctx.actor, ctx.project_id, binding_id,
        PrepareDeploymentRequest(release_id=release_id, delivery_id=delivery_id),
        idempotency_key=prep_key,
    ).body
    if prepared.outcome == "rejected":
        if prepared.code in {"deployment_target_capacity_exceeded", "remote_target_capacity_unavailable"}:
            return AutopilotOutcome("waiting_external", "waiting_host_capacity")
        return AutopilotOutcome("failed", prepared.code)
    if prepared.outcome == "config_needed":
        return AutopilotOutcome("waiting_user", "deployment_configuration_required")
    if prepared.readiness is None or not prepared.readiness.ready:
        code = (
            next((check.code for check in prepared.readiness.checks if not check.passed), "deployment_readiness_failed")
            if prepared.readiness is not None
            else "deployment_readiness_required"
        )
        return AutopilotOutcome("waiting_user", code)

    approved = approve_prepared_plan(runtime, prepared)
    if approved is None or approved.body.code == "deployment_manual_approval_required":
        return AutopilotOutcome("waiting_user", "deployment_manual_approval_required")
    if approved.body.outcome != "approved":
        if approved.body.code in {"deployment_target_capacity_exceeded", "remote_target_capacity_unavailable"}:
            return AutopilotOutcome("waiting_external", "waiting_host_capacity")
        return AutopilotOutcome("failed", approved.body.code)
    return AutopilotOutcome("waiting_external", "deployment_queued")


def _prepare_deployments_in_order(
    ctx: AutopilotContext, *, release_id: str, delivery_id: str | None, task_id: str | None,
) -> AutopilotOutcome:
    """严格按目标环境顺序逐个推进：只处理第一个尚未通过上线观察的环境。"""
    runtime = ctx.runtime
    next_binding_id, next_config_revision, outcome = _select_next_pending_binding(
        runtime, ctx, release_id=release_id, delivery_id=delivery_id, task_id=task_id,
    )
    if outcome is not None:
        return outcome
    assert next_binding_id is not None
    return _prepare_and_approve_binding(
        runtime, ctx, release_id=release_id, delivery_id=delivery_id,
        binding_id=next_binding_id, config_revision=next_config_revision,
    )


def handle_release_prepare_deployments(ctx: AutopilotContext) -> AutopilotOutcome:
    """按目标环境顺序逐个推进 Release 部署，前序环境过关前不启动后续环境。"""
    runtime = ctx.runtime
    if runtime is None:
        raise RuntimeError("autopilot_runtime_missing")
    with UnitOfWork(runtime.control_engine) as uow:
        release_id, delivery_id, task_id = _resolve_prepare_subject(uow.connection, ctx)
    if release_id is None:
        return AutopilotOutcome("failed", "release_not_found")
    return _prepare_deployments_in_order(ctx, release_id=release_id, delivery_id=delivery_id, task_id=task_id)


def handle_deployment_rework(ctx: AutopilotContext) -> AutopilotOutcome:
    """部署失败时执行三路分流：环境配置入待办、节点容量交维护、仅代码问题创建返工任务。"""
    from modules.orchestration.deployment_rework import create_deployment_rework
    from modules.common.errors import IdentityError

    runtime = ctx.runtime
    if runtime is None or runtime.engineering is None:
        return AutopilotOutcome("failed", "deployment_rework_runtime_unavailable")
    if ctx.related_object_kind != "deployment_plan" or not ctx.related_object_id:
        return AutopilotOutcome("failed", "autopilot_deploy_rework_plan_missing")
    plan_id = ctx.related_object_id

    agents_proxy = SimpleNamespace(
        engine=runtime.engine, control_engine=runtime.control_engine,
        client=runtime.client, engineering_registration=runtime.engineering.registry.registration,
    )
    try:
        result = create_deployment_rework(
            agents_proxy, ctx.actor, ctx.project_id, plan_id, CreateDeploymentReworkRequest(),
            idempotency_key=f"auto-deploy-rework-task-{_short_hash(plan_id)}", trigger="auto",
        )
    except (TaskBoundaryError, IdentityError) as error:
        return AutopilotOutcome("waiting_user", error.code)

    primary = result.reason_codes[0] if result.reason_codes else None
    if result.category == "environment_config":
        return AutopilotOutcome("waiting_user", primary or "deployment_configuration_required")
    if result.category == "node_or_capacity":
        return AutopilotOutcome("waiting_user", primary or "deployment_node_or_capacity_issue")
    if result.already_exists:
        return AutopilotOutcome("completed", "deployment_rework_already_exists")
    return AutopilotOutcome("ready", "deployment_rework_queued")


def register_delivery_autopilot_handlers() -> None:
    """注册交付与部署阶段的全部工作流处理器。"""
    register_autopilot_handler("task.after_completed", handle_after_completed, admit_task)
    register_autopilot_handler("task.after_release_check", handle_after_release_check, admit_task)
    register_autopilot_handler("delivery.advance_source", handle_delivery_advance_source, admit_delivery)
    register_autopilot_handler("delivery.after_build", handle_delivery_advance_source, admit_delivery)
    register_autopilot_handler("delivery.after_release_validation", handle_after_release_validation, admit_delivery)
    register_autopilot_handler("release.prepare_deployments", handle_release_prepare_deployments, admit_release)
    register_autopilot_handler("release.deployment_rework", handle_deployment_rework, admit_release)


__all__ = [
    "_build_definition_for_source", "_environment_passed_release", "environment_release_gate",
    "_find_valid_release_for_build", "has_approved_unstarted_plan", "_invoke_accept_release_validation",
    "_invoke_create_release", "_lookup_validation_for_after_check", "_prepare_deployments_in_order",
    "_recorded_build_operation_for_delivery", "_resolve_completed_merged_report",
    "_resolve_completed_release_subject", "_resolve_prepare_subject", "_short_hash",
    "_target_platform_for_bindings", "_task_completed_and_current", "_validation_row_to_record",
    "handle_after_completed", "handle_after_release_check", "handle_after_release_validation",
    "handle_delivery_advance_source", "handle_deployment_rework", "handle_release_prepare_deployments",
    "register_delivery_autopilot_handlers",
]
