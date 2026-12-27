"""一步式部署计划准备、预检记录落库与相关配置分析入口。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, timedelta
from typing import Any
from uuid import uuid4

from sqlalchemy import func, select

from database.commands import lock_and_get, save_result
from database.uow import UnitOfWork
from modules.artifacts.locations import resolve_artifact_delivery_routes
from modules.common.errors import TaskBoundaryError
from modules.compose.compose import ComposeParseError
from modules.delivery.deployment_compatibility import (
    CompatibilityAnalysis,
    PreviewSource,
    PreviewStatus,
    SlotResolution,
    _authorized_secret_services,
    _fail_compose,
    _matching_config_file_ids,
    _matching_secret_refs,
    _missing_parameter,
    _parameter_error,
    resolve_manifest_for_config,
    adopted_binding_config,
    analyze_config_compatibility,
    deployment_resources,
    live_binding_config,
)
from modules.delivery.deployment_config_preview import (
    DEPLOYMENT_PREPARE_SCHEMA,
    _preview_items,
    _service_live_sources_from_runtime,
    append_config_needed_event,
    format_missing_config_summary,
    make_config_todo_id,
    preview_environment_config,
    resolve_config_todos_in_uow,
    upsert_config_todo_in_uow,
)
from modules.delivery.deployment_planning import create_plan
from modules.delivery.deployment_readiness import inspect_delivery, review_readiness
from modules.delivery.deployment_store import lock_binding, plan_binding_id, plan_release_id, read_object
from modules.delivery.deployment_tables import deployment_approvals, deployment_plans, environment_bindings
from modules.delivery.environment_commands import create_config
from modules.delivery.environment_secrets import active_binding_secrets, binding_config_files
from modules.delivery.environment_state import resolve_environment_runtime
from modules.delivery.remote_capacity import (
    recommended_target_resources,
    remaining_target_capacity,
    target_hard_limits,
)
from modules.delivery.target_facts import fresh_target, read_target, target_reconciliation_pending
from modules.projects.tables import project_deliveries
from modules.compose.validation_recipe import delivery_digest, parameter_contract_digest
from modules.releases.validity import require_release_valid
from modules.sync.events import append_event
from modules.sync.tables import event_log
from modules.workflow.hooks import require_hook
from packages.contracts.deployments.prepare import (
    PrepareDeploymentHttpResult,
    PrepareDeploymentRequest,
    PrepareDeploymentResult,
)
from packages.contracts.deployments.readiness import DeploymentReadiness
from packages.contracts.deployments.records import EnvironmentBinding, EnvironmentConfigRevision, ReleaseManifest
from packages.contracts.deployments.requests import (
    CreateDeploymentPlanRequest,
    CreateEnvironmentConfigRequest,
    DeliveryCommandBody,
    DeliveryCommandResult,
)
from packages.contracts.execution.resources import ResourceVector
from packages.contracts.identity.auth import CommandEnvelope, CommandIntent, request_digest
from packages.contracts.releases.compose import ComposeEnvironmentConfig

_READINESS_EVENT = "deployment.readiness_checked"
_READINESS_SCHEMA = "deployment-readiness-r1"
_append_config_needed_event = append_config_needed_event


@dataclass(frozen=True, slots=True)
class _PreparedDeploymentContext:
    row: Any
    binding: EnvironmentBinding
    manifest: ReleaseManifest
    target: Any
    observed: Any
    now: Any
    adopted_cfg: EnvironmentConfigRevision | None
    confirmed_config_id: str | None
    analysis: CompatibilityAnalysis
    resources: ResourceVector | None


def latest_plan_readiness(connection, project_id: str, plan_id: str) -> DeploymentReadiness | None:
    """读取指定部署计划最近一次预检结论。"""
    payload = connection.scalar(select(event_log.c.payload).where(
        event_log.c.project_id == project_id,
        event_log.c.aggregate_kind == "deployment_plan",
        event_log.c.aggregate_id == plan_id,
        event_log.c.event_type == _READINESS_EVENT,
    ).order_by(event_log.c.aggregate_version.desc(), event_log.c.created_at.desc()).limit(1))
    return DeploymentReadiness.model_validate(payload) if payload is not None else None


def record_plan_readiness(
    uow: UnitOfWork, project_id: str, plan_id: str, command_id: str, readiness: DeploymentReadiness,
) -> None:
    """将部署计划的预检结果写入事件日志。"""
    current = uow.connection.scalar(select(func.max(event_log.c.aggregate_version)).where(
        event_log.c.project_id == project_id,
        event_log.c.aggregate_kind == "deployment_plan",
        event_log.c.aggregate_id == plan_id,
    ))
    append_event(
        uow.connection,
        event_id="readiness-" + uuid4().hex,
        command_id=command_id,
        project_id=project_id,
        aggregate_kind="deployment_plan",
        aggregate_id=plan_id,
        aggregate_version=(current or 0) + 1,
        event_type=_READINESS_EVENT,
        schema_version=_READINESS_SCHEMA,
        payload=readiness,
    )


def _find_reusable_plan(
    connection, project_id: str, binding_id: str, release_id: str, config_revision_id: str,
    expected_state_digest: str, target, authorization, now,
    *, delivery_id: str | None = None, recovery_of, registry_sources, allow_database_restart: bool,
):
    plans, approvals = deployment_plans.c, deployment_approvals.c
    delivery_filter = plans.delivery_id == delivery_id if delivery_id is not None else plans.delivery_id.is_(None)
    plan_ids = connection.scalars(
        select(plans.plan_id)
        .outerjoin(deployment_approvals, approvals.plan_id == plans.plan_id)
        .where(
            plans.project_id == project_id,
            approvals.plan_id.is_(None),
            delivery_filter,
            plan_binding_id() == binding_id,
            plan_release_id() == release_id,
        )
        .order_by(plans.created_at.desc(), plans.plan_id.desc())
        .limit(8)
    ).all()
    for plan_id in plan_ids:
        plan_obj = read_object(connection, project_id, "plan", plan_id)
        plan = plan_obj.value
        if (
            plan.configuration.configuration.config_revision_id == config_revision_id
            and plan.expected_state_digest == expected_state_digest
            and plan.executor_instance == target.executor_instance
            and plan.generation == target.generation
            and plan.platform == target.platform
            and plan.docker_identity_kind == target.docker_identity_kind
            and plan.policy_revision == authorization.policy_revision
            and plan.authorization_revision == authorization.permission_revision
            and plan.recovery_of == recovery_of
            and not plan.rollback_skip_migrations
            and plan.rollback_source_deployment_id is None
            and plan.registry_sources == registry_sources
            and plan.allow_database_restart == allow_database_restart
            and plan.start_before > now + timedelta(minutes=15)
        ):
            return plan_obj
    return None


def _prepare_envelope(context, binding_id: str, request: PrepareDeploymentRequest, idempotency_key: str):
    from modules.identity.actors import AuthoritativeResource

    resource = AuthoritativeResource(context.project_id, "project", context.project_id)
    intent = CommandIntent(
        request_schema_revision=DEPLOYMENT_PREPARE_SCHEMA,
        caller=context.actor.principal,
        scope=resource.scope,
        target=resource.target_scope,
        action=context.authorization.envelope.action,
        expected_resource_revision=0,
    )
    context.envelope = CommandEnvelope(
        **intent.model_dump(),
        command_id=uuid4().hex,
        idempotency_key=idempotency_key,
        request_digest=request_digest(
            intent, DeliveryCommandBody(target_id=binding_id, request=request.model_dump(mode="json")),
        ),
    )
    existing = lock_and_get(context.uow.connection, context.envelope)
    if existing is not None:
        return PrepareDeploymentHttpResult(
            status_code=existing.status_code, body=PrepareDeploymentResult.model_validate(existing.result),
        )
    return None


def _ensure_config_revision(
    context, row, binding_id: str, manifest: ReleaseManifest, adopted_config: EnvironmentConfigRevision | None,
    analysis: CompatibilityAnalysis, resources: ResourceVector, *, clear_config_files: tuple[str, ...] = (),
) -> str:
    contract_digest = parameter_contract_digest(manifest.runtime)
    if (
        adopted_config is not None
        and adopted_config.revision == row["config_revision"]
        and adopted_config.parameter_contract_digest == contract_digest
        and adopted_config.configuration.parameters == analysis.parameters
        and adopted_config.configuration.secret_refs == analysis.secret_refs
        and adopted_config.configuration.config_files == analysis.config_files
        and adopted_config.secret_digests == analysis.secret_digests
        and adopted_config.resources == resources
    ):
        return adopted_config.configuration.config_revision_id
    sig = delivery_digest({
        "binding_id": binding_id, "revision": row["config_revision"] + 1, "contract": contract_digest,
        "parameters": analysis.parameters, "secret_refs": analysis.secret_refs,
        "secret_digests": analysis.secret_digests,
        "config_files": {k: v.model_dump(mode="json") for k, v in analysis.config_files.items()},
        "resources": resources.model_dump(mode="json"),
    })
    created = create_config(
        context, binding_id,
        CreateEnvironmentConfigRequest(
            release_id=manifest.release_id,
            expected_config_revision=row["config_revision"],
            configuration=ComposeEnvironmentConfig(
                config_revision_id="cfg-" + sig[7:31],
                parameters=analysis.parameters,
                secret_refs=analysis.secret_refs,
                config_files=analysis.config_files,
            ),
            resources=resources,
            clear_config_files=clear_config_files,
        ),
        resume_todos=False,
    )
    return created.object_id


def _load_delivery_inspection_inputs(
    control_engine, actor, project_id: str, binding_id: str,
    request: PrepareDeploymentRequest, idempotency_key: str,
):
    from modules.delivery.deployment_application import delivery_context

    with UnitOfWork(control_engine) as uow:
        context = delivery_context(uow, actor, project_id, "project.manage")
        if replay := _prepare_envelope(context, binding_id, request, idempotency_key):
            return replay, None, None, ()
        manifest = read_object(uow.connection, project_id, "release", request.release_id).value
        binding_json = uow.connection.scalar(select(environment_bindings.c.value_json).where(
            environment_bindings.c.binding_id == binding_id, environment_bindings.c.project_id == project_id,
        ))
        if binding_json is None:
            raise TaskBoundaryError("environment_binding_not_found", status_code=404)
        binding_preview = EnvironmentBinding.model_validate(binding_json)
        target_preview = read_target(
            uow.connection, project_id, binding_preview.target_id, binding_preview.installation_id,
        )
        registry_roles = {item.role for item in request.registry_sources}
        archive_artifacts = tuple(item for item in manifest.artifacts if item.role not in registry_roles)
        resolved_routes = ()
        if archive_artifacts:
            resolution = resolve_artifact_delivery_routes(
                uow.connection, project_id, archive_artifacts,
                installation_id=binding_preview.installation_id, target_platform=target_preview.platform,
            )
            if resolution.ok:
                resolved_routes = resolution.routes
        return None, manifest, target_preview, resolved_routes


def _load_prepared_context(
    connection, project_id: str, binding_id: str, request: PrepareDeploymentRequest,
) -> _PreparedDeploymentContext:
    if request.delivery_id is not None:
        delivery_exists = connection.scalar(select(project_deliveries.c.delivery_id).where(
            project_deliveries.c.project_id == project_id, project_deliveries.c.delivery_id == request.delivery_id,
        ))
        if delivery_exists is None:
            raise TaskBoundaryError("delivery_not_found", status_code=404)
    manifest = read_object(connection, project_id, "release", request.release_id).value
    require_release_valid(connection, project_id, request.release_id)
    row, binding = lock_binding(connection, project_id, binding_id)
    if request.recovery_of and target_reconciliation_pending(connection, binding.installation_id):
        raise TaskBoundaryError("target_executor_reconciliation_pending")
    target, observed, now = fresh_target(connection, binding)
    if require_hook("maintenance.environment_operation_conflict")(
        connection, binding_id,
        active_deployment_operation_id=None if request.recovery_of else row["active_operation_id"], now=now,
    ) is not None:
        raise TaskBoundaryError("environment_execution_pending")

    runtime = resolve_environment_runtime(connection, project_id, row, now)
    if request.config_revision_id is not None:
        adopted_cfg = read_object(connection, project_id, "configuration", request.config_revision_id).value
        if adopted_cfg.binding_id != binding_id:
            raise TaskBoundaryError("deployment_configuration_mismatch", status_code=422)
    else:
        adopted_cfg = adopted_binding_config(
            connection, project_id, binding_id, int(row["config_revision"]),
            config_revision_id=row["adopted_config_revision_id"],
        )
    confirmed_release_id = runtime.effective_release_id or row["confirmed_release_id"]
    confirmed_config_id = runtime.effective_config_revision_id or row["confirmed_config_revision_id"]
    live_cfg = live_binding_config(connection, project_id, confirmed_config_id)
    live_manifest = read_object(connection, project_id, "release", confirmed_release_id).value if confirmed_release_id else None
    adopted_manifest = resolve_manifest_for_config(
        connection, project_id, adopted_cfg,
        target_manifest=manifest, live_release_id=confirmed_release_id, live_config_id=confirmed_config_id,
    )
    analysis = analyze_config_compatibility(
        manifest, adopted_cfg,
        active_binding_secrets(connection, project_id, binding_id),
        binding_config_files(connection, project_id, binding_id),
        live_config=live_cfg, adopted_manifest=adopted_manifest, live_manifest=live_manifest,
        requested_parameters=request.parameters, requested_secret_refs=request.secret_refs,
        requested_config_files=request.config_files, clear_config_files=request.clear_config_files,
    )
    resources = request.resources or deployment_resources(connection, project_id, adopted_cfg or live_cfg)
    return _PreparedDeploymentContext(
        row=row, binding=binding, manifest=manifest, target=target, observed=observed, now=now,
        adopted_cfg=adopted_cfg, confirmed_config_id=confirmed_config_id, analysis=analysis, resources=resources,
    )


def _record_prepare_config_needed(
    uow: UnitOfWork, context, project_id: str, binding_id: str,
    request: PrepareDeploymentRequest, prepared: _PreparedDeploymentContext,
) -> tuple[int, PrepareDeploymentResult]:
    analysis = prepared.analysis
    summary = format_missing_config_summary(
        prepared.binding.environment_id, request.release_id,
        missing_resources=prepared.resources is None,
        missing_parameters=analysis.missing_parameters,
        missing_secret_slots=analysis.missing_secret_slots,
        missing_config_files=analysis.missing_config_files,
    )
    todo_id = upsert_config_todo_in_uow(
        uow.connection,
        project_id=project_id, delivery_id=request.delivery_id, binding_id=binding_id, release_id=request.release_id,
        config_revision_id=(
            prepared.adopted_cfg.configuration.config_revision_id
            if prepared.adopted_cfg is not None
            else prepared.confirmed_config_id
        ),
        source_command_id=context.envelope.command_id,
        missing_resources=prepared.resources is None,
        missing_parameters=analysis.missing_parameters,
        missing_secret_slots=analysis.missing_secret_slots,
        missing_config_files=analysis.missing_config_files,
        summary=summary,
    )
    available_cap = remaining_target_capacity(uow.connection, target=prepared.target, exclude_binding_id=binding_id)
    minimum_res = target_hard_limits(uow.connection, prepared.target)
    recommended_res = recommended_target_resources(uow.connection, prepared.target, available=available_cap)
    result = PrepareDeploymentResult(
        command_id=context.envelope.command_id, project_id=project_id, binding_id=binding_id,
        release_id=request.release_id, delivery_id=request.delivery_id, todo_id=todo_id,
        outcome="config_needed", code="deployment_configuration_required",
        resources=prepared.resources, missing_resources=prepared.resources is None,
        available_capacity=available_cap,
        recommended_resources=recommended_res,
        minimum_resources=minimum_res,
        missing_parameters=analysis.missing_parameters,
        missing_secret_slots=analysis.missing_secret_slots,
        missing_config_files=analysis.missing_config_files,
    )
    _append_config_needed_event(uow, project_id, binding_id, result)
    return 200, result


def _create_new_deployment_plan(
    uow: UnitOfWork, context, project_id: str, binding_id: str,
    request: PrepareDeploymentRequest, prepared: _PreparedDeploymentContext,
    config_revision_id: str, state_digest: str,
):
    from modules.delivery.deployment_application import DELIVERY_EVENT_SCHEMA

    plan_obj = create_plan(context, binding_id, CreateDeploymentPlanRequest(
        release_id=request.release_id,
        delivery_id=request.delivery_id,
        registry_sources=request.registry_sources,
        allow_database_restart=request.allow_database_restart,
        recovery_of=request.recovery_of,
        config_revision_id=config_revision_id,
        expected_environment_revision=prepared.row["environment_revision"],
        expected_state_digest=state_digest,
        start_before=request.start_before or (prepared.now + timedelta(hours=4)).astimezone(UTC),
    ))
    append_event(
        uow.connection,
        command_id=context.envelope.command_id,
        project_id=project_id,
        aggregate_kind="delivery",
        aggregate_id=plan_obj.object_id,
        aggregate_version=1,
        event_type="delivery.created",
        schema_version=DELIVERY_EVENT_SCHEMA,
        payload=DeliveryCommandResult(
            command_id=context.envelope.command_id, project_id=project_id,
            outcome="created", code="delivery_object_created",
            object_id=plan_obj.object_id, digest=plan_obj.digest,
        ),
    )
    return plan_obj


def _finalize_prepared_plan(
    uow: UnitOfWork, context, project_id: str, binding_id: str,
    request: PrepareDeploymentRequest, prepared: _PreparedDeploymentContext, checks,
) -> tuple[int, PrepareDeploymentResult]:
    assert prepared.resources is not None
    config_revision_id = _ensure_config_revision(
        context, prepared.row, binding_id, prepared.manifest, prepared.adopted_cfg,
        prepared.analysis, prepared.resources, clear_config_files=request.clear_config_files,
    )
    state_digest = delivery_digest(prepared.observed.state)
    plan_obj = (
        _find_reusable_plan(
            uow.connection, project_id, binding_id, request.release_id, config_revision_id, state_digest,
            prepared.target, context.authorization.envelope, prepared.now,
            delivery_id=request.delivery_id, recovery_of=request.recovery_of,
            registry_sources=request.registry_sources, allow_database_restart=request.allow_database_restart,
        )
        if request.start_before is None
        else None
    )
    created_new = plan_obj is None
    if created_new:
        plan_obj = _create_new_deployment_plan(
            uow, context, project_id, binding_id, request, prepared, config_revision_id, state_digest,
        )
    resolve_config_todos_in_uow(
        uow.connection, project_id=project_id, delivery_id=request.delivery_id,
        binding_id=binding_id, release_id=request.release_id, resolved_config_revision_id=config_revision_id,
    )
    readiness = review_readiness(context, plan_obj, checks)
    record_plan_readiness(uow, project_id, plan_obj.object_id, context.envelope.command_id, readiness)
    result = PrepareDeploymentResult(
        command_id=context.envelope.command_id, project_id=project_id, binding_id=binding_id,
        release_id=request.release_id, delivery_id=request.delivery_id,
        outcome="planned", code="deployment_plan_prepared",
        resources=prepared.resources, config_revision_id=config_revision_id,
        plan_id=plan_obj.object_id, plan_digest=plan_obj.digest, readiness=readiness,
    )
    return (201 if created_new else 200), result


def prepare_deployment(
    engine, control_engine, actor, project_id: str, binding_id: str,
    request: PrepareDeploymentRequest, *, idempotency_key: str,
) -> PrepareDeploymentHttpResult:
    """按已采用与线上配置及环境凭据计算兼容配置，缺项时写入待办，齐全时生成部署计划。"""
    from modules.delivery.deployment_application import delivery_context

    if type(request) is not PrepareDeploymentRequest:
        raise TaskBoundaryError("delivery_request_invalid", status_code=422)

    replay, manifest_preview, target_preview, resolved_routes = _load_delivery_inspection_inputs(
        control_engine, actor, project_id, binding_id, request, idempotency_key,
    )
    if replay is not None:
        return replay

    checks = inspect_delivery(
        manifest_preview, request.registry_sources,
        artifact_routes=resolved_routes, target_platform=target_preview.platform,
    )

    with UnitOfWork(engine) as uow:
        context = delivery_context(uow, actor, project_id, "project.manage")
        if replay := _prepare_envelope(context, binding_id, request, idempotency_key):
            return replay
        prepared = None
        try:
            with uow.connection.begin_nested():
                prepared = _load_prepared_context(uow.connection, project_id, binding_id, request)
                if not prepared.analysis.compatible or prepared.resources is None:
                    status, result = _record_prepare_config_needed(
                        uow, context, project_id, binding_id, request, prepared,
                    )
                else:
                    status, result = _finalize_prepared_plan(
                        uow, context, project_id, binding_id, request, prepared, checks,
                    )
        except ComposeParseError:
            result = PrepareDeploymentResult(
                command_id=context.envelope.command_id, project_id=project_id, binding_id=binding_id,
                release_id=request.release_id, delivery_id=request.delivery_id,
                outcome="rejected", code="deployment_configuration_invalid",
            )
            status = 422
        except TaskBoundaryError as error:
            if error.status_code not in {409, 422}:
                raise
            minimum_res = target_hard_limits(uow.connection, prepared.target) if prepared is not None else None
            recommended_res = (
                recommended_target_resources(uow.connection, prepared.target)
                if prepared is not None
                else None
            )
            result = PrepareDeploymentResult(
                command_id=context.envelope.command_id, project_id=project_id, binding_id=binding_id,
                release_id=request.release_id, delivery_id=request.delivery_id,
                outcome="rejected", code=error.code,
                recommended_resources=recommended_res,
                minimum_resources=minimum_res,
            )
            status = error.status_code
        save_result(
            uow.connection, context.envelope, result, status_code=status,
            authorization=context.authorization.envelope,
        )
        return PrepareDeploymentHttpResult(status_code=status, body=result)


__all__ = [
    "DEPLOYMENT_PREPARE_SCHEMA", "CompatibilityAnalysis", "PreviewSource", "PreviewStatus", "SlotResolution",
    "_append_config_needed_event", "_authorized_secret_services", "_ensure_config_revision", "_fail_compose",
    "_matching_config_file_ids", "_matching_secret_refs", "_missing_parameter", "_parameter_error",
    "_preview_items", "resolve_manifest_for_config", "_service_live_sources_from_runtime",
    "adopted_binding_config", "analyze_config_compatibility", "append_config_needed_event",
    "deployment_resources", "format_missing_config_summary", "inspect_delivery", "latest_plan_readiness",
    "live_binding_config", "make_config_todo_id", "prepare_deployment", "preview_environment_config",
    "record_plan_readiness", "resolve_config_todos_in_uow", "upsert_config_todo_in_uow",
]
