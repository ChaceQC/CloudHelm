"""应用版本回滚控制面：统一复用标准部署计划、配置解析与预检，不触碰业务数据库数据。"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, timedelta
from uuid import uuid4

from sqlalchemy import or_, select

from database.commands import lock_and_get, save_result
from database.uow import UnitOfWork
from modules.artifacts.locations import resolve_artifact_delivery_routes
from modules.collaboration.errors import TaskBoundaryError
from modules.delivery.compose import ComposeParseError
from modules.delivery.deployment_planning import _release_migrations, create_plan
from modules.delivery.deployment_prepare import (
    _ensure_config_revision,
    _parameter_error,
    _resolve_manifest_for_config,
    adopted_binding_config,
    analyze_config_compatibility,
    deployment_resources,
    format_missing_config_summary,
    live_binding_config,
    record_plan_readiness,
    resolve_config_todos_in_uow,
    upsert_config_todo_in_uow,
)
from modules.delivery.deployment_readiness import inspect_delivery, review_readiness
from modules.delivery.deployment_store import lock_binding, read_object
from modules.delivery.deployment_tables import environment_bindings, environment_revisions
from modules.delivery.environment_secrets import active_binding_secrets, binding_config_files
from modules.delivery.environment_state import require_live_source_ready, resolve_environment_runtime
from modules.delivery.remote_capacity import remaining_target_capacity
from modules.delivery.remote_store import step_results
from modules.delivery.target_facts import fresh_target, read_target, target_reconciliation_pending
from modules.maintenance.conflicts import environment_operation_conflict
from modules.releases.validation_recipe import delivery_digest
from modules.releases.validity import require_release_valid
from modules.sync.events import append_event
from packages.contracts.deployments.records import EnvironmentBinding
from packages.contracts.deployments.requests import (
    CreateDeploymentPlanRequest,
    DeliveryCommandBody,
    DeliveryCommandResult,
)
from packages.contracts.deployments.rollback import CreateRollbackPlanRequest, RollbackPlanResult
from packages.contracts.identity.auth import CommandEnvelope, CommandIntent, request_digest
from packages.contracts.releases.compose import EnvironmentConfigFileRef

_ROLLBACK_SCHEMA = "rollback-plan-r2"
_INVALID_SHA256 = "sha256:" + ("0" * 64)


def _resolve_historical_deployment(db, project_id: str, binding_id: str, deployment_id: str):
    revs = environment_revisions.c
    rev = db.execute(
        select(revs.operation_id, revs.plan_id, revs.environment_revision)
        .where(
            revs.binding_id == binding_id,
            or_(revs.operation_id == deployment_id, revs.plan_id == deployment_id),
        )
        .order_by(revs.environment_revision.desc())
        .limit(1)
    ).one_or_none()
    if rev is None:
        raise TaskBoundaryError("rollback_deployment_not_found", status_code=404)
    hist_plan = read_object(db, project_id, "plan", rev.plan_id).value
    if hist_plan.binding.binding_id != binding_id or hist_plan.project_id != project_id:
        raise TaskBoundaryError("rollback_deployment_not_found", status_code=404)
    results = step_results(db, rev.operation_id)
    if not all(step.step_id in results and results[step.step_id].status == "succeeded" for step in hist_plan.steps):
        raise TaskBoundaryError("rollback_deployment_not_succeeded", status_code=409)
    health_res = results.get("health_verify")
    hist_db_rev = (
        health_res.state.database_revision
        if health_res is not None
        else (hist_plan.step_inputs.get("health_verify") or {}).get("database_revision")
    )
    return rev.operation_id, hist_plan, hist_db_rev


def _latest_successful_deployment_for_release(db, project_id: str, binding_id: str, release_id: str):
    revs = environment_revisions.c
    rows = db.execute(
        select(revs.operation_id, revs.plan_id)
        .where(revs.binding_id == binding_id)
        .order_by(revs.environment_revision.desc())
        .limit(64)
    ).all()
    for rev in rows:
        plan = read_object(db, project_id, "plan", rev.plan_id).value
        if plan.release_id != release_id:
            continue
        results = step_results(db, rev.operation_id)
        if all(step.step_id in results and results[step.step_id].status == "succeeded" for step in plan.steps):
            health_res = results.get("health_verify")
            db_rev = (
                health_res.state.database_revision
                if health_res is not None
                else (plan.step_inputs.get("health_verify") or {}).get("database_revision")
            )
            return rev.operation_id, plan, db_rev
    return None, None, None


def _evaluate_database_compatibility(
    current_release,
    target_release,
    current_db_rev: str | None,
    historical_target_db_rev: str | None,
) -> tuple[bool, str | None, str | None]:
    """核对线上数据库版本与目标 Release 迁移链关系。

    - 无法核实数据库版本：抛 409 rollback_database_revision_unverified；
    - 目标链领先于线上版本或与线上迁移链分叉：抛 409 rollback_database_migration_incompatible；
    - 线上版本领先于目标链（目标链为线上链前缀）：返回 (True, target_db_rev, risk_summary) 等待用户确认；
    - 双方版本一致或均无迁移：返回 (False, target_db_rev, None)。
    """
    current_chain = _release_migrations(current_release)
    target_chain = _release_migrations(target_release)
    has_any_migrations = bool(
        current_chain
        or target_chain
        or current_release.definition.has_migrations
        or target_release.definition.has_migrations
    )
    target_db_rev = target_chain[-1].revision if target_chain else historical_target_db_rev

    if not has_any_migrations and current_db_rev is None:
        return False, None, None
    if has_any_migrations and current_db_rev is None:
        raise TaskBoundaryError("rollback_database_revision_unverified", status_code=409)

    current_revs = [item.revision for item in current_chain]
    target_revs = [item.revision for item in target_chain]

    if target_chain:
        if current_db_rev in target_revs:
            pos = target_revs.index(current_db_rev)
            if pos == len(target_revs) - 1:
                return False, target_db_rev, None
            # 目标版本迁移链比当前线上数据库更新，不能通过应用回滚跳过前向迁移。
            raise TaskBoundaryError("rollback_database_migration_incompatible", status_code=409)
        if current_chain and current_db_rev in current_revs:
            live_prefix = current_chain[: current_revs.index(current_db_rev) + 1]
            if len(target_chain) < len(live_prefix) and live_prefix[: len(target_chain)] == target_chain:
                summary = (
                    f"当前线上数据库迁移版本为 {current_db_rev}，领先于目标版本 {target_db_rev}。"
                    "应用版本回滚不会修改或回退业务数据库，旧版代码连接当前数据库结构可能存在不兼容风险；"
                    "如需还原业务数据，请使用环境的数据恢复入口。"
                )
                return True, target_db_rev, summary
        raise TaskBoundaryError("rollback_database_migration_incompatible", status_code=409)

    if target_release.definition.has_migrations:
        if target_db_rev is None:
            raise TaskBoundaryError("rollback_database_migration_incompatible", status_code=409)
        if target_db_rev == current_db_rev:
            return False, target_db_rev, None
        summary = (
            f"当前线上数据库迁移版本为 {current_db_rev}，目标版本对应数据库版本为 {target_db_rev}。"
            "应用版本回滚不会修改或回退业务数据库，如需还原业务数据请走数据恢复入口。"
        )
        return True, target_db_rev, summary

    # 目标版本无迁移，但线上数据库已存在迁移版本（线上领先）。
    if current_db_rev is not None:
        summary = (
            f"当前线上数据库迁移版本为 {current_db_rev}，目标版本不包含数据库迁移。"
            "应用版本回滚不会修改或回退业务数据库，如需还原业务数据请走数据恢复入口。"
        )
        return True, None, summary
    return False, None, None


def _normalize_requested_parameters(raw: Mapping[str, object] | None) -> dict[str, str]:
    if not raw:
        return {}
    normalized: dict[str, str] = {}
    for key, value in raw.items():
        if isinstance(value, bool):
            normalized[key] = "true" if value else "false"
        elif isinstance(value, (int, float)):
            normalized[key] = str(value)
        elif isinstance(value, str):
            normalized[key] = value
        else:
            raise TaskBoundaryError("deployment_configuration_invalid", status_code=422)
    return normalized


def _normalize_requested_config_files(
    raw: Mapping[str, str | EnvironmentConfigFileRef] | None,
    available_files: Mapping[str, object],
) -> dict[str, EnvironmentConfigFileRef]:
    if not raw:
        return {}
    normalized: dict[str, EnvironmentConfigFileRef] = {}
    for slot_name, value in raw.items():
        if isinstance(value, EnvironmentConfigFileRef):
            normalized[slot_name] = value
        elif isinstance(value, str):
            found = available_files.get(value)
            if found is not None:
                normalized[slot_name] = EnvironmentConfigFileRef(
                    file_version_id=found.file_version_id,
                    content_sha256=found.content_sha256,
                )
            else:
                normalized[slot_name] = EnvironmentConfigFileRef(
                    file_version_id=value,
                    content_sha256=_INVALID_SHA256,
                )
        else:
            raise TaskBoundaryError("deployment_configuration_invalid", status_code=422)
    return normalized


def _extract_suggested_parameters(target_release, hist_plan) -> dict[str, str]:
    """仅提取历史部署中的合法普通参数作为建议值，绝不提取或恢复旧密钥。"""
    if hist_plan is None:
        return {}
    contract = target_release.runtime.parameter_contract
    hist_params = hist_plan.configuration.configuration.parameters
    suggested: dict[str, str] = {}
    for name in sorted(contract):
        if name not in hist_params:
            continue
        val = hist_params[name]
        if _parameter_error(contract[name], val) is None:
            suggested[name] = val
    return suggested


def _merge_suggested_parameters(
    target_release,
    requested_params: dict[str, str],
    suggested_params: dict[str, str],
    adopted_cfg,
    live_cfg,
) -> dict[str, str]:
    """历史普通参数仅在用户未传且当前已采用/线上无合法值时作为低优先级建议填入。"""
    merged = dict(requested_params)
    contract = target_release.runtime.parameter_contract
    for name, suggested_val in suggested_params.items():
        if name in merged:
            continue
        slot = contract[name]
        if adopted_cfg is not None and name in adopted_cfg.configuration.parameters:
            if _parameter_error(slot, adopted_cfg.configuration.parameters[name]) is None:
                continue
        if live_cfg is not None and name in live_cfg.configuration.parameters:
            if _parameter_error(slot, live_cfg.configuration.parameters[name]) is None:
                continue
        merged[name] = suggested_val
    return merged


def _rollback_envelope(context, binding_id: str, request: CreateRollbackPlanRequest, idempotency_key: str):
    auth = context.authorization.envelope
    intent = CommandIntent(
        request_schema_revision=_ROLLBACK_SCHEMA,
        caller=context.actor.principal,
        scope=auth.scope,
        target=auth.target,
        action=auth.action,
        expected_resource_revision=0,
    )
    body = DeliveryCommandBody(target_id=binding_id, request=request.model_dump(mode="json"))
    context.envelope = CommandEnvelope(
        **intent.model_dump(),
        command_id=uuid4().hex,
        idempotency_key=idempotency_key,
        request_digest=request_digest(intent, body),
    )
    existing = lock_and_get(context.uow.connection, context.envelope)
    if existing is not None:
        return RollbackPlanResult.model_validate(existing.result)
    return None


def create_rollback_plan(
    delivery_app,
    actor,
    project_id: str,
    binding_id: str,
    request: CreateRollbackPlanRequest,
    *,
    idempotency_key: str,
) -> RollbackPlanResult:
    """按历史成功部署或指定 Release 创建应用回滚计划，全程复用标准计划与预检链路。"""
    from modules.delivery.deployment_application import DELIVERY_EVENT_SCHEMA, delivery_context

    if type(request) is not CreateRollbackPlanRequest:
        raise TaskBoundaryError("delivery_request_invalid", status_code=422)

    control_engine = getattr(delivery_app, "control_engine", delivery_app.engine)
    checks = ()
    with UnitOfWork(control_engine) as uow:
        preview_ctx = delivery_context(uow, actor, project_id, "project.manage")
        if replay := _rollback_envelope(preview_ctx, binding_id, request, idempotency_key):
            return replay
        binding_json = uow.connection.scalar(
            select(environment_bindings.c.value_json).where(
                environment_bindings.c.binding_id == binding_id,
                environment_bindings.c.project_id == project_id,
            )
        )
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
        resolved_routes = ()
        resolution = resolve_artifact_delivery_routes(
            uow.connection,
            project_id,
            manifest_preview.artifacts,
            installation_id=binding_preview.installation_id,
            target_platform=target_preview.platform,
        )
        if resolution.ok:
            resolved_routes = resolution.routes

    checks = inspect_delivery(
        manifest_preview,
        (),
        artifact_routes=resolved_routes,
        target_platform=target_preview.platform,
    )

    with UnitOfWork(delivery_app.engine) as uow:
        db = uow.connection
        context = delivery_context(uow, actor, project_id, "project.manage")
        if replay := _rollback_envelope(context, binding_id, request, idempotency_key):
            return replay
        auth = context.authorization.envelope

        target_release_id = request.target_release_id
        source_deployment_id = request.target_deployment_id
        current_db_rev = None
        target_db_rev = None
        try:
            with db.begin_nested():
                row, binding = lock_binding(db, project_id, binding_id)
                if target_reconciliation_pending(db, binding.installation_id):
                    raise TaskBoundaryError("target_executor_reconciliation_pending", status_code=409)
                target, observed, now = fresh_target(db, binding)
                if environment_operation_conflict(
                    db,
                    binding_id,
                    active_deployment_operation_id=row["active_operation_id"],
                    now=now,
                ) is not None:
                    raise TaskBoundaryError("environment_execution_pending", status_code=409)

                runtime = resolve_environment_runtime(db, project_id, row, now)
                require_live_source_ready(runtime)
                if runtime.version_status == "uninitialized":
                    raise TaskBoundaryError("rollback_environment_not_deployed", status_code=409)
                if runtime.version_status != "confirmed" or not runtime.effective_release_id:
                    raise TaskBoundaryError("rollback_environment_state_unverified", status_code=409)

                current_release = read_object(db, project_id, "release", runtime.effective_release_id).value
                current_db_rev = observed.state.database_revision

                hist_plan = None
                hist_db_rev = None
                if request.target_deployment_id is not None:
                    source_deployment_id, hist_plan, hist_db_rev = _resolve_historical_deployment(
                        db, project_id, binding_id, request.target_deployment_id,
                    )
                    if request.target_release_id is not None and request.target_release_id != hist_plan.release_id:
                        raise TaskBoundaryError("rollback_target_mismatch", status_code=422)
                    target_release_id = hist_plan.release_id
                else:
                    source_deployment_id, hist_plan, hist_db_rev = _latest_successful_deployment_for_release(
                        db, project_id, binding_id, target_release_id,
                    )

                target_release = read_object(db, project_id, "release", target_release_id).value
                require_release_valid(db, project_id, target_release_id)

                needs_risk_ack, target_db_rev, risk_summary = _evaluate_database_compatibility(
                    current_release, target_release, current_db_rev, hist_db_rev,
                )
                suggested_params = _extract_suggested_parameters(target_release, hist_plan)
                suggested_cfg_id = (
                    hist_plan.configuration.configuration.config_revision_id
                    if hist_plan is not None
                    else None
                )

                if needs_risk_ack and not request.acknowledge_migration_risk:
                    result = RollbackPlanResult(
                        command_id=context.envelope.command_id,
                        project_id=project_id,
                        binding_id=binding_id,
                        outcome="migration_risk_confirmation_required",
                        code="rollback_migration_risk_confirmation_required",
                        target_release_id=target_release_id,
                        source_deployment_id=source_deployment_id,
                        suggested_config_revision_id=suggested_cfg_id,
                        suggested_parameters=suggested_params,
                        current_database_revision=current_db_rev,
                        target_database_revision=target_db_rev,
                        risk_summary=risk_summary,
                    )
                    status = 200
                else:
                    if request.config_revision_id is not None:
                        adopted_cfg = read_object(db, project_id, "configuration", request.config_revision_id).value
                        if adopted_cfg.binding_id != binding_id:
                            raise TaskBoundaryError("deployment_configuration_mismatch", status_code=422)
                    else:
                        adopted_cfg = adopted_binding_config(
                            db,
                            project_id,
                            binding_id,
                            int(row["config_revision"]),
                            config_revision_id=row["adopted_config_revision_id"],
                        )
                    live_cfg = live_binding_config(db, project_id, runtime.effective_config_revision_id)
                    adopted_manifest = _resolve_manifest_for_config(
                        db,
                        project_id,
                        adopted_cfg,
                        target_manifest=target_release,
                        live_release_id=runtime.effective_release_id,
                        live_config_id=runtime.effective_config_revision_id,
                    )
                    hub_secrets = active_binding_secrets(db, project_id, binding_id)
                    hub_config_files = binding_config_files(db, project_id, binding_id)
                    req_params = _normalize_requested_parameters(request.parameters)
                    effective_req_params = _merge_suggested_parameters(
                        target_release, req_params, suggested_params, adopted_cfg, live_cfg,
                    )
                    req_config_files = _normalize_requested_config_files(request.config_files, hub_config_files)
                    analysis = analyze_config_compatibility(
                        target_release,
                        adopted_cfg,
                        hub_secrets,
                        hub_config_files,
                        live_config=live_cfg,
                        adopted_manifest=adopted_manifest,
                        live_manifest=current_release,
                        requested_parameters=effective_req_params,
                        requested_secret_refs=request.secret_refs,
                        requested_config_files=req_config_files,
                        clear_config_files=request.clear_config_files,
                    )
                    resources = request.resources or deployment_resources(db, project_id, adopted_cfg or live_cfg)
                    if not analysis.compatible or resources is None:
                        summary = format_missing_config_summary(
                            binding.environment_id,
                            target_release_id,
                            missing_resources=resources is None,
                            missing_parameters=analysis.missing_parameters,
                            missing_secret_slots=analysis.missing_secret_slots,
                            missing_config_files=analysis.missing_config_files,
                        )
                        todo_id = upsert_config_todo_in_uow(
                            db,
                            project_id=project_id,
                            delivery_id=None,
                            binding_id=binding_id,
                            release_id=target_release_id,
                            config_revision_id=(
                                adopted_cfg.configuration.config_revision_id
                                if adopted_cfg is not None
                                else runtime.effective_config_revision_id
                            ),
                            source_command_id=context.envelope.command_id,
                            missing_resources=resources is None,
                            missing_parameters=analysis.missing_parameters,
                            missing_secret_slots=analysis.missing_secret_slots,
                            missing_config_files=analysis.missing_config_files,
                            summary=summary,
                        )
                        result = RollbackPlanResult(
                            command_id=context.envelope.command_id,
                            project_id=project_id,
                            binding_id=binding_id,
                            outcome="config_needed",
                            code="deployment_configuration_required",
                            target_release_id=target_release_id,
                            source_deployment_id=source_deployment_id,
                            suggested_config_revision_id=suggested_cfg_id,
                            suggested_parameters=suggested_params,
                            resources=resources,
                            available_capacity=remaining_target_capacity(
                                db, target=target, exclude_binding_id=binding_id,
                            ),
                            missing_resources=resources is None,
                            missing_parameters=analysis.missing_parameters,
                            missing_secret_slots=analysis.missing_secret_slots,
                            missing_config_files=analysis.missing_config_files,
                            current_database_revision=current_db_rev,
                            target_database_revision=target_db_rev,
                            risk_summary=risk_summary if needs_risk_ack else None,
                            todo_id=todo_id,
                        )
                        status = 200
                    else:
                        effective_config_id = _ensure_config_revision(
                            context,
                            row,
                            binding_id,
                            target_release,
                            adopted_cfg,
                            analysis,
                            resources,
                            clear_config_files=request.clear_config_files,
                        )
                        row, binding = lock_binding(db, project_id, binding_id)
                        start_before = request.start_before or (now + timedelta(hours=4)).astimezone(UTC)
                        plan_obj = create_plan(
                            context,
                            binding_id,
                            CreateDeploymentPlanRequest(
                                release_id=target_release_id,
                                config_revision_id=effective_config_id,
                                expected_environment_revision=row["environment_revision"],
                                expected_state_digest=delivery_digest(observed.state),
                                start_before=start_before,
                                rollback_skip_migrations=needs_risk_ack,
                                rollback_source_deployment_id=source_deployment_id,
                                rollback_risk_summary=risk_summary if needs_risk_ack else None,
                            ),
                        )
                        event_payload = DeliveryCommandResult(
                            command_id=context.envelope.command_id,
                            project_id=project_id,
                            outcome="created",
                            code="delivery_object_created",
                            object_id=plan_obj.object_id,
                            digest=plan_obj.digest,
                        )
                        append_event(
                            db,
                            command_id=context.envelope.command_id,
                            project_id=project_id,
                            aggregate_kind="delivery",
                            aggregate_id=plan_obj.object_id,
                            aggregate_version=1,
                            event_type="delivery.created",
                            schema_version=DELIVERY_EVENT_SCHEMA,
                            payload=event_payload,
                        )
                        resolve_config_todos_in_uow(
                            db,
                            project_id=project_id,
                            delivery_id=None,
                            binding_id=binding_id,
                            release_id=target_release_id,
                            resolved_config_revision_id=effective_config_id,
                        )
                        readiness = review_readiness(context, plan_obj, checks)
                        record_plan_readiness(uow, project_id, plan_obj.object_id, context.envelope.command_id, readiness)
                        result = RollbackPlanResult(
                            command_id=context.envelope.command_id,
                            project_id=project_id,
                            binding_id=binding_id,
                            outcome="planned",
                            code="rollback_plan_created",
                            target_release_id=target_release_id,
                            source_deployment_id=source_deployment_id,
                            config_revision_id=effective_config_id,
                            suggested_config_revision_id=suggested_cfg_id,
                            suggested_parameters=suggested_params,
                            plan_id=plan_obj.object_id,
                            plan_digest=plan_obj.digest,
                            readiness=readiness,
                            resources=resources,
                            current_database_revision=current_db_rev,
                            target_database_revision=target_db_rev,
                            risk_summary=risk_summary if needs_risk_ack else None,
                        )
                        status = 201
        except ComposeParseError:
            result = RollbackPlanResult(
                command_id=context.envelope.command_id,
                project_id=project_id,
                binding_id=binding_id,
                outcome="rejected",
                code="deployment_configuration_invalid",
                target_release_id=target_release_id,
                source_deployment_id=source_deployment_id,
                current_database_revision=current_db_rev,
                target_database_revision=target_db_rev,
            )
            status = 422
        except TaskBoundaryError as error:
            if error.status_code not in {409, 422}:
                raise
            result = RollbackPlanResult(
                command_id=context.envelope.command_id,
                project_id=project_id,
                binding_id=binding_id,
                outcome="rejected",
                code=error.code,
                target_release_id=target_release_id,
                source_deployment_id=source_deployment_id,
                current_database_revision=current_db_rev,
                target_database_revision=target_db_rev,
            )
            status = error.status_code

        save_result(db, context.envelope, result, status_code=status, authorization=auth)
        return result
