"""常规版本回滚控制面：定位历史成功部署或指定 Release，检测数据库迁移风险并生成标准部署计划。"""

from __future__ import annotations

from datetime import UTC, timedelta
from uuid import uuid4

from sqlalchemy import func, or_, select

from database.commands import lock_and_get, save_result
from database.uow import UnitOfWork
from modules.collaboration.errors import TaskBoundaryError
from modules.delivery.compose import ComposeParseError, bind_environment_config
from modules.delivery.deployment_application import delivery_context
from modules.delivery.deployment_control import check_plan_resources
from modules.delivery.deployment_planning import (
    _release_migrations,
    check_baseline,
    check_database_secret_rotation_allowed,
    create_plan,
    plan_steps,
)
from modules.delivery.deployment_prepare import (
    _ensure_config_revision,
    analyze_config_compatibility,
    latest_binding_config,
)
from modules.delivery.deployment_store import lock_binding, read_object, write_object
from modules.delivery.deployment_tables import environment_revisions
from modules.delivery.environment_commands import check_resources
from modules.delivery.environment_secrets import (
    active_binding_secrets,
    binding_config_files,
    validate_binding_references,
)
from modules.delivery.release_recipe import delivery_digest, parameter_contract_digest
from modules.delivery.remote_capacity import remaining_target_capacity
from modules.delivery.remote_store import step_results
from modules.delivery.target_facts import fresh_target, target_reconciliation_pending
from modules.operations.backup_tables import environment_backups
from modules.operations.restart_tables import restart_unconfirmed
from modules.sync.events import append_event
from packages.contracts.p0.identity_contracts import CommandEnvelope, CommandIntent, request_digest
from packages.contracts.p0.resource_contracts import ResourceVector
from packages.contracts.p1.backups import CreateRollbackPlanRequest, RollbackPlanResult
from packages.contracts.p1.delivery_records import DeploymentPlan
from packages.contracts.p1.delivery_requests import (
    CreateDeploymentPlanRequest,
    DeliveryCommandBody,
    DeliveryCommandResult,
)

_ROLLBACK_SCHEMA = "p4-rollback-plan-r1"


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
    plan_obj = read_object(db, project_id, "plan", rev.plan_id)
    hist_plan = plan_obj.value
    if hist_plan.binding.binding_id != binding_id:
        raise TaskBoundaryError("rollback_deployment_not_found", status_code=404)
    results = step_results(db, rev.operation_id)
    if not all(step.step_id in results and results[step.step_id].status == "succeeded" for step in hist_plan.steps):
        raise TaskBoundaryError("rollback_deployment_not_succeeded", status_code=409)
    health_res = results.get("health_verify")
    hist_db_rev = (
        health_res.state.database_revision
        if health_res is not None
        else hist_plan.step_inputs.get("health_verify", {}).get("database_revision")
    )
    return hist_plan, hist_db_rev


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
                else plan.step_inputs.get("health_verify", {}).get("database_revision")
            )
            return plan, db_rev
    return None, None


def _check_backup_if_provided(db, project_id: str, binding_id: str, backup_id: str | None) -> None:
    if backup_id is None:
        return
    backups = environment_backups.c
    status = db.scalar(select(backups.status).where(
        backups.project_id == project_id,
        backups.binding_id == binding_id,
        backups.backup_id == backup_id,
    ))
    if status is None:
        raise TaskBoundaryError("backup_not_found", status_code=404)
    if status != "succeeded":
        raise TaskBoundaryError("rollback_backup_not_ready", status_code=409)


def _detect_migration_risk(
    current_release,
    target_release,
    current_db_rev: str | None,
    historical_target_db_rev: str | None,
) -> tuple[bool, str | None, str | None]:
    target_chain = _release_migrations(target_release)
    current_chain = _release_migrations(current_release) if current_release is not None else ()
    target_db_rev = target_chain[-1].revision if target_chain else historical_target_db_rev

    if current_db_rev is None:
        return False, target_db_rev, None

    conflict = False
    if target_chain:
        if target_db_rev != current_db_rev:
            conflict = True
        elif current_chain and target_chain[: len(current_chain)] != current_chain:
            conflict = True
    elif target_release.definition.has_migrations:
        if target_db_rev is None or target_db_rev != current_db_rev:
            conflict = True
    else:
        conflict = True

    if not conflict:
        return False, target_db_rev, None

    if target_db_rev is not None:
        summary = (
            f"当前线上数据库迁移版本为 {current_db_rev}，目标版本对应迁移版本为 {target_db_rev}，"
            "回滚应用版本时不会自动撤销已执行的数据库结构变更，可能存在数据或表结构不兼容风险。"
            "建议先创建在线备份，再勾选迁移风险确认后生成回滚计划。"
        )
    else:
        summary = (
            f"当前线上数据库迁移版本为 {current_db_rev}，目标版本未声明一致的迁移版本，"
            "回滚后应用代码可能与当前数据库结构不兼容。"
            "建议先创建在线备份，再勾选迁移风险确认后生成回滚计划。"
        )
    return True, target_db_rev, summary


def _pick_resources(db, target, binding_id: str, preferred_config, latest_cfg):
    for candidate in (preferred_config, latest_cfg):
        if candidate is None:
            continue
        try:
            check_plan_resources(candidate.resources, target, connection=db, exclude_binding_id=binding_id)
            return candidate.resources
        except TaskBoundaryError:
            continue
    remaining = remaining_target_capacity(db, target=target, exclude_binding_id=binding_id)
    if any(getattr(remaining, key) <= 0 for key in ("memory_mib", "cpu_millicores", "disk_bytes", "pids")):
        raise TaskBoundaryError("deployment_target_capacity_exceeded")
    return remaining


def _resolve_rollback_config(context, row, binding_id: str, target, target_release, preferred_config, latest_cfg) -> str:
    db = context.uow.connection
    contract_digest = parameter_contract_digest(target_release.runtime)
    if (
        preferred_config is not None
        and preferred_config.revision == row["config_revision"]
        and preferred_config.parameter_contract_digest == contract_digest
    ):
        validate_binding_references(
            db, context.project_id, binding_id, target_release.runtime,
            preferred_config.configuration, expected_secret_digests=preferred_config.secret_digests,
        )
        return preferred_config.configuration.config_revision_id
    hub_secrets = active_binding_secrets(db, context.project_id, binding_id)
    hub_config_files = binding_config_files(db, context.project_id, binding_id)
    analysis = analyze_config_compatibility(
        target_release, preferred_config or latest_cfg, hub_secrets, hub_config_files,
    )
    if not analysis.compatible:
        raise TaskBoundaryError("deployment_configuration_mismatch", status_code=422)
    resources = _pick_resources(db, target, binding_id, preferred_config, latest_cfg)
    return _ensure_config_revision(context, row, binding_id, target_release, latest_cfg, analysis, resources)


def _create_acknowledged_rollback_plan(
    context,
    row,
    binding,
    target,
    observed,
    now,
    target_release_obj,
    config_revision_id: str,
    start_before,
):
    """在用户确认数据库迁移风险后，跳过前向 database_migrate 步骤并保持当前数据库版本，生成标准部署计划。"""
    db = context.uow.connection
    manifest = target_release_obj.value
    config = read_object(db, context.project_id, "configuration", config_revision_id).value
    if config.revision != row["config_revision"]:
        raise TaskBoundaryError("replan_required")
    if config.binding_id != binding.binding_id or config.parameter_contract_digest != parameter_contract_digest(manifest.runtime):
        raise TaskBoundaryError("deployment_configuration_mismatch", status_code=422)
    if manifest.definition.platform != target.platform:
        raise TaskBoundaryError("deployment_platform_mismatch", status_code=422)
    if not now < start_before <= now + timedelta(hours=24):
        raise TaskBoundaryError("deployment_start_deadline_invalid", status_code=422)
    applied_migrations = check_baseline(db, context.project_id, row, observed)
    check_resources(config.resources, target)
    remaining = remaining_target_capacity(db, target=target, exclude_binding_id=binding.binding_id)
    if any(getattr(config.resources, key) > getattr(remaining, key) for key in ResourceVector.model_fields):
        raise TaskBoundaryError("deployment_target_capacity_exceeded")
    validate_binding_references(
        db, context.project_id, binding.binding_id, manifest.runtime, config.configuration,
        expected_secret_digests=config.secret_digests,
    )
    check_database_secret_rotation_allowed(
        db, context.project_id, manifest, config, observed.state, allow_database_restart=False,
    )
    normalized = bind_environment_config(manifest.runtime, config.configuration)
    state = observed.state
    archive_bytes = sum({item.storage_id: item.archive_bytes for item in manifest.artifacts}.values())
    if archive_bytes > config.resources.disk_bytes:
        raise TaskBoundaryError("deployment_archive_space_insufficient")
    steps, inputs = plan_steps(
        manifest,
        binding,
        config,
        normalized,
        state,
        target,
        applied_migrations=applied_migrations,
        rollback_skip_migrations=True,
    )
    if any(step.kind not in target.supported_steps for step in steps):
        raise TaskBoundaryError("deployment_step_unsupported")

    identity = delivery_digest({
        "project": context.project_id,
        "binding": binding.binding_id,
        "rollback": True,
        "release_id": manifest.release_id,
        "config_revision_id": config_revision_id,
        "expected_environment_revision": row["environment_revision"],
        "expected_state_digest": delivery_digest(state),
        "start_before": start_before.isoformat(),
        "manifest": target_release_obj.digest,
        "configuration": delivery_digest(config),
        "executor": target.model_dump(mode="json"),
        "policy": context.authorization.envelope.policy_revision,
        "authorization": context.authorization.envelope.permission_revision,
    })
    plan = DeploymentPlan(
        plan_id="plan-" + identity[7:],
        project_id=context.project_id,
        release_id=manifest.release_id,
        manifest_digest=target_release_obj.digest,
        variant_digest=manifest.variant_digest,
        binding=binding,
        executor_instance=target.executor_instance,
        generation=target.generation,
        platform=target.platform,
        docker_identity_kind=target.docker_identity_kind,
        registry_sources=(),
        allow_database_restart=False,
        expected_state=state,
        expected_state_digest=delivery_digest(state),
        configuration=config,
        normalized_spec=normalized,
        steps=steps,
        step_inputs=inputs,
        start_before=start_before,
        recovery_of=None,
        compensation="stop_and_reconcile",
        max_runtime_seconds=sum(step.max_runtime_seconds for step in steps),
        policy_revision=context.authorization.envelope.policy_revision,
        authorization_revision=context.authorization.envelope.permission_revision,
    )
    return write_object(context, "plan", plan.plan_id, plan)


def create_rollback_plan(
    delivery_app,
    actor,
    project_id: str,
    binding_id: str,
    request: CreateRollbackPlanRequest,
    *,
    idempotency_key: str,
) -> RollbackPlanResult:
    """按历史部署或目标 Release 创建常规回滚计划，必要时提示数据库迁移风险。"""
    if type(request) is not CreateRollbackPlanRequest:
        raise TaskBoundaryError("delivery_request_invalid", status_code=422)

    with UnitOfWork(delivery_app.engine) as uow:
        db = uow.connection
        context = delivery_context(uow, actor, project_id, "project.manage")
        auth = context.authorization.envelope
        intent = CommandIntent(
            request_schema_revision=_ROLLBACK_SCHEMA,
            caller=actor.principal,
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
        if replay := lock_and_get(db, context.envelope):
            return RollbackPlanResult.model_validate(replay.result)

        target_release_id = request.target_release_id
        current_db_rev = None
        target_db_rev = None
        try:
            with db.begin_nested():
                row, binding = lock_binding(db, project_id, binding_id)
                if (
                    row["active_operation_id"]
                    or target_reconciliation_pending(db, binding.installation_id)
                    or restart_unconfirmed(db, binding_id)
                ):
                    raise TaskBoundaryError("environment_execution_pending", status_code=409)
                if not row["release_id"]:
                    raise TaskBoundaryError("rollback_environment_not_deployed", status_code=409)

                _check_backup_if_provided(db, project_id, binding_id, request.backup_id)
                target, observed, now = fresh_target(db, binding)
                current_release = read_object(db, project_id, "release", row["release_id"]).value
                current_db_rev = observed.state.database_revision

                hist_plan = None
                hist_db_rev = None
                if request.target_deployment_id is not None:
                    hist_plan, hist_db_rev = _resolve_historical_deployment(
                        db, project_id, binding_id, request.target_deployment_id,
                    )
                    if request.target_release_id is not None and request.target_release_id != hist_plan.release_id:
                        raise TaskBoundaryError("rollback_target_mismatch", status_code=422)
                    target_release_id = hist_plan.release_id
                else:
                    hist_plan, hist_db_rev = _latest_successful_deployment_for_release(
                        db, project_id, binding_id, target_release_id,
                    )

                target_release_obj = read_object(db, project_id, "release", target_release_id)
                target_release = target_release_obj.value
                preferred_config = None
                if request.config_revision_id is not None:
                    preferred_config = read_object(db, project_id, "configuration", request.config_revision_id).value
                    if preferred_config.binding_id != binding_id:
                        raise TaskBoundaryError("deployment_configuration_mismatch", status_code=422)
                elif hist_plan is not None:
                    preferred_config = hist_plan.configuration

                has_risk, target_db_rev, risk_summary = _detect_migration_risk(
                    current_release, target_release, current_db_rev, hist_db_rev,
                )
                if has_risk and not request.acknowledge_migration_risk:
                    result = RollbackPlanResult(
                        command_id=context.envelope.command_id,
                        project_id=project_id,
                        binding_id=binding_id,
                        outcome="migration_risk_confirmation_required",
                        code="rollback_migration_risk_confirmation_required",
                        target_release_id=target_release_id,
                        config_revision_id=(
                            preferred_config.configuration.config_revision_id
                            if preferred_config is not None else None
                        ),
                        current_database_revision=current_db_rev,
                        target_database_revision=target_db_rev,
                        risk_summary=risk_summary,
                    )
                    status = 200
                else:
                    latest_cfg = latest_binding_config(db, project_id, binding_id, row["config_revision_id"])
                    effective_config_id = _resolve_rollback_config(
                        context, row, binding_id, target, target_release, preferred_config, latest_cfg,
                    )
                    row, binding = lock_binding(db, project_id, binding_id)
                    start_before = request.start_before or (now + timedelta(hours=4)).astimezone(UTC)
                    if not has_risk:
                        plan_obj = create_plan(
                            context,
                            binding_id,
                            CreateDeploymentPlanRequest(
                                release_id=target_release_id,
                                config_revision_id=effective_config_id,
                                expected_environment_revision=row["environment_revision"],
                                expected_state_digest=delivery_digest(observed.state),
                                start_before=start_before,
                            ),
                        )
                    else:
                        plan_obj = _create_acknowledged_rollback_plan(
                            context, row, binding, target, observed, now,
                            target_release_obj, effective_config_id, start_before,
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
                        schema_version="p1-delivery-event-r1",
                        payload=event_payload,
                    )
                    result = RollbackPlanResult(
                        command_id=context.envelope.command_id,
                        project_id=project_id,
                        binding_id=binding_id,
                        outcome="planned",
                        code="rollback_plan_created",
                        target_release_id=target_release_id,
                        config_revision_id=effective_config_id,
                        plan_id=plan_obj.object_id,
                        plan_digest=plan_obj.digest,
                        current_database_revision=current_db_rev,
                        target_database_revision=target_db_rev,
                        risk_summary=risk_summary if has_risk else None,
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
                current_database_revision=current_db_rev,
                target_database_revision=target_db_rev,
            )
            status = error.status_code

        save_result(db, context.envelope, result, status_code=status, authorization=auth)
        return result
