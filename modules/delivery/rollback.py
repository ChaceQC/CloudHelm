"""应用版本回滚控制面：复用标准部署计划、配置解析与预检链路，不改动业务数据库数据。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, timedelta
from types import SimpleNamespace
from typing import Literal
from uuid import uuid4

from sqlalchemy import func, select

from database.commands import lock_and_get, save_result
from database.uow import UnitOfWork
from modules.artifacts.locations import resolve_artifact_delivery_routes
from modules.common.errors import TaskBoundaryError
from modules.compose.compose import ComposeParseError
from modules.delivery.deployment_config_preview import (
    append_config_needed_event,
    format_missing_config_summary,
    resolve_config_todos_in_uow,
    upsert_config_todo_in_uow,
)
from modules.delivery.deployment_planning import create_plan
from modules.delivery.deployment_prepare import _ensure_config_revision, record_plan_readiness
from modules.delivery.deployment_readiness import inspect_delivery, review_readiness
from modules.delivery.deployment_store import lock_binding, read_object
from modules.delivery.deployment_tables import environment_bindings
from modules.delivery.remote_capacity import remaining_target_capacity
from modules.delivery.rollback_validation import (
    RollbackProgressState,
    RollbackTargetContext,
    SafeRollbackTarget,
    _evaluate_database_compatibility,
    _extract_suggested_parameters,
    _latest_successful_deployment_for_release,
    _merge_suggested_parameters,
    _normalize_requested_config_files,
    _normalize_requested_parameters,
    _resolve_historical_deployment,
    analyze_rollback_configuration,
    select_safe_rollback_target,
    validate_rollback_target,
)
from modules.delivery.target_facts import read_target
from modules.compose.validation_recipe import delivery_digest
from modules.sync.events import append_event
from modules.workflow.hooks import require_hook
from packages.contracts.deployments.prepare import PrepareDeploymentResult
from packages.contracts.deployments.records import EnvironmentBinding
from packages.contracts.deployments.requests import (
    CreateDeploymentPlanRequest,
    DeliveryCommandBody,
    DeliveryCommandResult,
)
from packages.contracts.deployments.rollback import CreateRollbackPlanRequest, RollbackPlanResult
from packages.contracts.identity.auth import CommandEnvelope, CommandIntent, request_digest

_ROLLBACK_SCHEMA = "rollback-plan-r2"


@dataclass(frozen=True, slots=True)
class AutoRollbackExecutionResult:
    approved: bool
    outcome: str
    code: str
    release_id: str | None = None
    plan_id: str | None = None
    operation_id: str | None = None
    response_id: str | None = None
    todo_id: str | None = None
    risk_summary: str | None = None


def _rollback_envelope(context, binding_id: str, request: CreateRollbackPlanRequest, idempotency_key: str):
    auth = context.authorization.envelope
    intent = CommandIntent(
        request_schema_revision=_ROLLBACK_SCHEMA, caller=context.actor.principal,
        scope=auth.scope, target=auth.target, action=auth.action, expected_resource_revision=0,
    )
    body = DeliveryCommandBody(target_id=binding_id, request=request.model_dump(mode="json"))
    context.envelope = CommandEnvelope(
        **intent.model_dump(), command_id=uuid4().hex,
        idempotency_key=idempotency_key, request_digest=request_digest(intent, body),
    )
    existing = lock_and_get(context.uow.connection, context.envelope)
    return RollbackPlanResult.model_validate(existing.result) if existing is not None else None


def _load_rollback_inspection_inputs(
    control_engine, actor, project_id: str, binding_id: str,
    request: CreateRollbackPlanRequest, idempotency_key: str,
):
    from modules.delivery.deployment_application import delivery_context

    with UnitOfWork(control_engine) as uow:
        preview_ctx = delivery_context(uow, actor, project_id, "project.manage")
        if replay := _rollback_envelope(preview_ctx, binding_id, request, idempotency_key):
            return replay, None, None, ()
        binding_json = uow.connection.scalar(select(environment_bindings.c.value_json).where(
            environment_bindings.c.binding_id == binding_id, environment_bindings.c.project_id == project_id,
        ))
        if binding_json is None:
            raise TaskBoundaryError("environment_binding_not_found", status_code=404)
        binding_preview = EnvironmentBinding.model_validate(binding_json)
        preview_release_id = request.target_release_id
        if request.target_deployment_id is not None:
            _, preview_hist_plan, _ = _resolve_historical_deployment(
                uow.connection, project_id, binding_id, request.target_deployment_id,
            )
            if preview_release_id is not None and preview_release_id != preview_hist_plan.release_id:
                raise TaskBoundaryError("rollback_target_mismatch", status_code=422)
            preview_release_id = preview_hist_plan.release_id
        manifest_preview = read_object(uow.connection, project_id, "release", preview_release_id).value
        target_preview = read_target(
            uow.connection, project_id, binding_preview.target_id, binding_preview.installation_id,
        )
        resolution = resolve_artifact_delivery_routes(
            uow.connection, project_id, manifest_preview.artifacts,
            installation_id=binding_preview.installation_id, target_platform=target_preview.platform,
        )
        return None, manifest_preview, target_preview, (resolution.routes if resolution.ok else ())


def _record_rollback_config_needed(
    uow: UnitOfWork, context, project_id: str, binding_id: str,
    ctx: RollbackTargetContext, adopted_cfg, analysis, resources,
) -> RollbackPlanResult:
    db = uow.connection
    summary = format_missing_config_summary(
        ctx.binding.environment_id, ctx.target_release_id, missing_resources=resources is None,
        missing_parameters=analysis.missing_parameters, missing_secret_slots=analysis.missing_secret_slots,
        missing_config_files=analysis.missing_config_files,
    )
    todo_id = upsert_config_todo_in_uow(
        db, project_id=project_id, delivery_id=None, binding_id=binding_id, release_id=ctx.target_release_id,
        config_revision_id=(
            adopted_cfg.configuration.config_revision_id
            if adopted_cfg is not None
            else ctx.runtime.effective_config_revision_id
        ),
        source_command_id=context.envelope.command_id, missing_resources=resources is None,
        missing_parameters=analysis.missing_parameters, missing_secret_slots=analysis.missing_secret_slots,
        missing_config_files=analysis.missing_config_files, summary=summary,
    )
    available_cap = remaining_target_capacity(db, target=ctx.target, exclude_binding_id=binding_id)
    append_config_needed_event(
        uow, project_id, binding_id,
        PrepareDeploymentResult(
            command_id=context.envelope.command_id, project_id=project_id, binding_id=binding_id,
            release_id=ctx.target_release_id, delivery_id=None, todo_id=todo_id,
            outcome="config_needed", code="deployment_configuration_required",
            resources=resources, missing_resources=resources is None, available_capacity=available_cap,
            missing_parameters=analysis.missing_parameters, missing_secret_slots=analysis.missing_secret_slots,
            missing_config_files=analysis.missing_config_files,
        ),
    )
    return RollbackPlanResult(
        command_id=context.envelope.command_id, project_id=project_id, binding_id=binding_id,
        outcome="config_needed", code="deployment_configuration_required",
        target_release_id=ctx.target_release_id, source_deployment_id=ctx.source_deployment_id,
        suggested_config_revision_id=ctx.suggested_cfg_id, suggested_parameters=ctx.suggested_params,
        resources=resources, available_capacity=available_cap, missing_resources=resources is None,
        missing_parameters=analysis.missing_parameters, missing_secret_slots=analysis.missing_secret_slots,
        missing_config_files=analysis.missing_config_files,
        current_database_revision=ctx.current_db_rev, target_database_revision=ctx.target_db_rev,
        risk_summary=ctx.risk_summary if ctx.needs_risk_ack else None, todo_id=todo_id,
    )


def _record_rollback_incident_link(
    db, project_id: str, binding_id: str, incident_id: str,
    origin: Literal["manual", "automatic"], plan_id: str, effective_config_id: str,
    row, ctx: RollbackTargetContext, caller_subject_id: str, command_id: str,
) -> None:
    require_hook("operations.record_incident_response")(
        db, incident_id=incident_id, project_id=project_id, binding_id=binding_id,
        kind="rollback", origin=origin, target_kind="deployment_plan", target_id=plan_id,
        observation_id=ctx.observed.observation_id, observed_at=ctx.observed.observed_at,
        environment_revision=int(row["environment_revision"]), release_id=ctx.target_release_id,
        created_by=caller_subject_id, command_id=command_id,
        metadata={
            "source_deployment_id": ctx.source_deployment_id,
            "config_revision_id": effective_config_id,
            "rollback_skip_migrations": bool(ctx.needs_risk_ack),
        },
        created_at=ctx.now,
    )


def _create_planned_rollback(
    uow: UnitOfWork, context, project_id: str, binding_id: str, request: CreateRollbackPlanRequest,
    ctx: RollbackTargetContext, adopted_cfg, analysis, resources, checks,
    origin: Literal["manual", "automatic"],
) -> RollbackPlanResult:
    from modules.delivery.deployment_application import DELIVERY_EVENT_SCHEMA

    db = uow.connection
    effective_config_id = _ensure_config_revision(
        context, ctx.row, binding_id, ctx.target_release, adopted_cfg, analysis, resources,
        clear_config_files=request.clear_config_files,
    )
    row, _ = lock_binding(db, project_id, binding_id)
    plan_obj = create_plan(
        context, binding_id,
        CreateDeploymentPlanRequest(
            release_id=ctx.target_release_id,
            delivery_id=getattr(request, "delivery_id", None),
            config_revision_id=effective_config_id,
            expected_environment_revision=row["environment_revision"],
            expected_state_digest=delivery_digest(ctx.observed.state),
            start_before=request.start_before or (ctx.now + timedelta(hours=4)).astimezone(UTC),
            rollback_skip_migrations=ctx.needs_risk_ack,
            rollback_source_deployment_id=ctx.source_deployment_id,
            rollback_risk_summary=ctx.risk_summary if ctx.needs_risk_ack else None,
        ),
    )
    append_event(
        db, command_id=context.envelope.command_id, project_id=project_id,
        aggregate_kind="delivery", aggregate_id=plan_obj.object_id, aggregate_version=1,
        event_type="delivery.created", schema_version=DELIVERY_EVENT_SCHEMA,
        payload=DeliveryCommandResult(
            command_id=context.envelope.command_id, project_id=project_id,
            outcome="created", code="delivery_object_created",
            object_id=plan_obj.object_id, digest=plan_obj.digest,
        ),
    )
    resolve_config_todos_in_uow(
        db, project_id=project_id, delivery_id=None, binding_id=binding_id,
        release_id=ctx.target_release_id, resolved_config_revision_id=effective_config_id,
    )
    readiness = review_readiness(context, plan_obj, checks)
    record_plan_readiness(uow, project_id, plan_obj.object_id, context.envelope.command_id, readiness)
    if request.incident_id is not None:
        _record_rollback_incident_link(
            db, project_id, binding_id, request.incident_id, origin, plan_obj.object_id, effective_config_id,
            row, ctx, context.authorization.envelope.caller.subject_id, context.envelope.command_id,
        )
    return RollbackPlanResult(
        command_id=context.envelope.command_id, project_id=project_id, binding_id=binding_id,
        outcome="planned", code="rollback_plan_created",
        target_release_id=ctx.target_release_id, source_deployment_id=ctx.source_deployment_id,
        config_revision_id=effective_config_id, suggested_config_revision_id=ctx.suggested_cfg_id,
        suggested_parameters=ctx.suggested_params, plan_id=plan_obj.object_id, plan_digest=plan_obj.digest,
        readiness=readiness, resources=resources, current_database_revision=ctx.current_db_rev,
        target_database_revision=ctx.target_db_rev,
        risk_summary=ctx.risk_summary if ctx.needs_risk_ack else None,
    )


def create_rollback_plan(
    delivery_app, actor, project_id: str, binding_id: str, request: CreateRollbackPlanRequest,
    *, idempotency_key: str, origin: Literal["manual", "automatic"] = "manual",
) -> RollbackPlanResult:
    """按历史成功部署或指定 Release 创建应用回滚计划，复用标准计划与预检链路。"""
    from modules.delivery.deployment_application import delivery_context

    if type(request) is not CreateRollbackPlanRequest:
        raise TaskBoundaryError("delivery_request_invalid", status_code=422)

    control_engine = getattr(delivery_app, "control_engine", delivery_app.engine)
    replay, manifest_preview, target_preview, resolved_routes = _load_rollback_inspection_inputs(
        control_engine, actor, project_id, binding_id, request, idempotency_key,
    )
    if replay is not None:
        return replay

    checks = inspect_delivery(
        manifest_preview, (), artifact_routes=resolved_routes, target_platform=target_preview.platform,
    )

    with UnitOfWork(delivery_app.engine) as uow:
        db = uow.connection
        context = delivery_context(uow, actor, project_id, "project.manage")
        if replay := _rollback_envelope(context, binding_id, request, idempotency_key):
            return replay
        progress = RollbackProgressState(request.target_release_id, request.target_deployment_id)
        try:
            with db.begin_nested():
                ctx = validate_rollback_target(db, project_id, binding_id, request, progress)
                if ctx.needs_risk_ack and not request.acknowledge_migration_risk:
                    result = RollbackPlanResult(
                        command_id=context.envelope.command_id, project_id=project_id, binding_id=binding_id,
                        outcome="migration_risk_confirmation_required",
                        code="rollback_migration_risk_confirmation_required",
                        target_release_id=ctx.target_release_id, source_deployment_id=ctx.source_deployment_id,
                        suggested_config_revision_id=ctx.suggested_cfg_id, suggested_parameters=ctx.suggested_params,
                        current_database_revision=ctx.current_db_rev, target_database_revision=ctx.target_db_rev,
                        risk_summary=ctx.risk_summary,
                    )
                    status = 200
                else:
                    adopted_cfg, analysis, resources = analyze_rollback_configuration(
                        db, project_id, binding_id, request, ctx,
                    )
                    if not analysis.compatible or resources is None:
                        result = _record_rollback_config_needed(
                            uow, context, project_id, binding_id, ctx, adopted_cfg, analysis, resources,
                        )
                        status = 200
                    else:
                        result = _create_planned_rollback(
                            uow, context, project_id, binding_id, request, ctx,
                            adopted_cfg, analysis, resources, checks, origin,
                        )
                        status = 201
        except ComposeParseError:
            result = RollbackPlanResult(
                command_id=context.envelope.command_id, project_id=project_id, binding_id=binding_id,
                outcome="rejected", code="deployment_configuration_invalid",
                target_release_id=progress.target_release_id, source_deployment_id=progress.source_deployment_id,
                current_database_revision=progress.current_db_rev, target_database_revision=progress.target_db_rev,
            )
            status = 422
        except TaskBoundaryError as error:
            if error.status_code not in {409, 422}:
                raise
            result = RollbackPlanResult(
                command_id=context.envelope.command_id, project_id=project_id, binding_id=binding_id,
                outcome="rejected", code=error.code,
                target_release_id=progress.target_release_id, source_deployment_id=progress.source_deployment_id,
                current_database_revision=progress.current_db_rev, target_database_revision=progress.target_db_rev,
            )
            status = error.status_code

        save_result(db, context.envelope, result, status_code=status, authorization=context.authorization.envelope)
        return result


def _prepare_preauthorized_rollback_target(runtime, project_id: str, binding_id: str):
    from modules.delivery.preauthorization import current_authorization
    from modules.identity.actors import AuthoritativeResource, actor_for_command
    from modules.identity.authorization import authorize_current
    from modules.common.errors import IdentityError

    with UnitOfWork(runtime.control_engine) as uow:
        db = uow.connection
        now = db.scalar(select(func.clock_timestamp()))
        grant = current_authorization(db, project_id, binding_id)
        if (
            grant.scope is None
            or grant.command_id is None
            or grant.updated_by is None
            or now >= grant.scope.expires_at
            or "rollback" not in grant.scope.actions
        ):
            return None, None, AutoRollbackExecutionResult(
                False, "manual_approval_required", "deployment_manual_approval_required",
            )
        try:
            grantor = actor_for_command(uow, grant.command_id)
            resource = AuthoritativeResource(project_id, "project", project_id)
            authorize_current(uow, grantor, resource, "project.manage")
            authorize_current(uow, grantor, resource, "deployment.approve")
        except IdentityError:
            return None, None, AutoRollbackExecutionResult(
                False, "manual_approval_required", "deployment_manual_approval_required",
            )
        target = select_safe_rollback_target(db, project_id, binding_id)
        if target is None:
            return None, None, AutoRollbackExecutionResult(False, "no_safe_rollback_target", "no_safe_rollback_target")
        return grantor, target, None


def _approve_rollback_plan(
    runtime, project_id: str, binding_id: str, incident_id: str, plan_result: RollbackPlanResult,
) -> AutoRollbackExecutionResult:
    from modules.delivery.deployment_application import approve_prepared_plan

    if plan_result.readiness is None or not plan_result.readiness.ready:
        failed_code = (
            next((chk.code for chk in plan_result.readiness.checks if not chk.passed), "deployment_readiness_failed")
            if plan_result.readiness is not None
            else "deployment_readiness_required"
        )
        return AutoRollbackExecutionResult(
            False, "rejected", failed_code, release_id=plan_result.target_release_id, plan_id=plan_result.plan_id,
        )
    prepared_proxy = SimpleNamespace(
        project_id=project_id, binding_id=binding_id, plan_id=plan_result.plan_id,
        plan_digest=plan_result.plan_digest, readiness=plan_result.readiness, delivery_id=None,
    )
    approved = approve_prepared_plan(runtime, prepared_proxy)
    if approved is None or approved.body.code == "deployment_manual_approval_required":
        return AutoRollbackExecutionResult(
            False, "manual_approval_required", "deployment_manual_approval_required",
            release_id=plan_result.target_release_id, plan_id=plan_result.plan_id,
        )
    if approved.body.outcome != "approved":
        return AutoRollbackExecutionResult(
            False, "rejected", approved.body.code,
            release_id=plan_result.target_release_id, plan_id=plan_result.plan_id,
        )
    with UnitOfWork(runtime.control_engine) as uow:
        response_id = require_hook("operations.find_rollback_incident_response_id")(
            uow.connection, incident_id, plan_result.plan_id,
        )
    return AutoRollbackExecutionResult(
        True, "approved", "deployment_approved",
        release_id=plan_result.target_release_id, plan_id=plan_result.plan_id,
        operation_id=approved.body.operation_id, response_id=str(response_id) if response_id is not None else None,
    )


def execute_preauthorized_rollback(
    runtime, project_id: str, binding_id: str, *, incident_id: str, idempotency_key: str,
    reason: str = "故障自动处置预授权回滚",
) -> AutoRollbackExecutionResult:
    """供故障处置按预授权执行回滚：筛选安全版本、生成回滚计划并批准入队。"""
    grantor, target, rejected = _prepare_preauthorized_rollback_target(runtime, project_id, binding_id)
    if rejected is not None:
        return rejected
    delivery_app = SimpleNamespace(engine=runtime.engine, control_engine=runtime.control_engine)
    plan_result = create_rollback_plan(
        delivery_app, grantor, project_id, binding_id,
        CreateRollbackPlanRequest(
            target_deployment_id=target.deployment_id, target_release_id=target.release_id,
            acknowledge_migration_risk=False, reason=reason, incident_id=incident_id,
        ),
        idempotency_key=f"{idempotency_key}:plan", origin="automatic",
    )
    if plan_result.outcome != "planned":
        return AutoRollbackExecutionResult(
            False, plan_result.outcome, plan_result.code,
            release_id=plan_result.target_release_id, todo_id=plan_result.todo_id,
            risk_summary=plan_result.risk_summary,
        )
    return _approve_rollback_plan(runtime, project_id, binding_id, incident_id, plan_result)


__all__ = [
    "AutoRollbackExecutionResult", "SafeRollbackTarget",
    "_evaluate_database_compatibility", "_extract_suggested_parameters",
    "_latest_successful_deployment_for_release", "_merge_suggested_parameters",
    "_normalize_requested_config_files", "_normalize_requested_parameters",
    "_resolve_historical_deployment", "create_rollback_plan",
    "execute_preauthorized_rollback", "inspect_delivery", "select_safe_rollback_target",
]
