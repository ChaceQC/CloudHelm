"""用已验收的制品和最新节点状态生成通用部署计划。"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import timedelta

from sqlalchemy import select

from modules.artifacts.locations import (
    resolve_artifact_delivery_routes,
    verify_registry_artifacts_registered,
)
from modules.common.errors import TaskBoundaryError
from modules.compose.compose import bind_environment_config
from modules.delivery.deployment_store import lock_binding, read_object, write_object
from modules.delivery.deployment_tables import deployment_closeouts, environment_revisions
from modules.delivery.environment_commands import check_resources
from modules.delivery.environment_secrets import get_active_registry_credential, validate_binding_references
from modules.delivery.remote_capacity import check_target_hard_limits, remaining_target_capacity
from modules.compose.step_planning import (
    STEP_KINDS,
    SUPPORTED_STEPS,
    database_related_secret_slots as _database_related_secret_slots,
    database_service_role,
    release_migrations as _release_migrations,
    service_config_digest as _service_config_digest,
    make_steps,
    plan_steps,
    service_config_digest,
)
from modules.delivery.target_facts import fresh_target, target_reconciliation_pending
from modules.compose.validation_recipe import delivery_digest, parameter_contract_digest
from modules.releases.validity import require_release_valid
from modules.workflow.hooks import require_hook
from packages.contracts.deployments.records import DeploymentPlan
from packages.contracts.execution.resources import ResourceVector
from packages.contracts.releases.registry import RegistryImageSource


def detect_database_secret_rotation(
    connection,
    project_id: str,
    manifest,
    config,
    state,
    *,
    normalized=None,
) -> tuple[str, ...]:
    """比对现网与目标配置，精确识别数据库服务及其 DATABASE_URL 的真实密钥变更槽位。"""
    norm_obj = normalized if normalized is not None else manifest.runtime
    database_role = database_service_role(manifest.definition, norm_obj.services)
    if database_role is None:
        return ()
    live_db = state.services.get(database_role)
    if live_db is None:
        return ()
    candidate_slots = _database_related_secret_slots(manifest, norm_obj, database_role)
    if not candidate_slots:
        return ()

    prev_cache: dict[str, object | None] = {}

    def _load_prev(config_id: str | None):
        if not config_id or config_id == config.configuration.config_revision_id:
            return None
        if config_id not in prev_cache:
            try:
                prev_cache[config_id] = read_object(connection, project_id, "configuration", config_id).value
            except TaskBoundaryError:
                prev_cache[config_id] = None
        return prev_cache[config_id]

    rotated: set[str] = set()
    for slot_name in candidate_slots:
        slot = manifest.runtime.secret_reference_contract[slot_name]
        check_roles = (database_role,) if database_role in slot.services else slot.services
        for role in check_roles:
            live_svc = state.services.get(role)
            if live_svc is None or not live_svc.config_revision_id:
                continue
            prev_cfg = _load_prev(live_svc.config_revision_id)
            if prev_cfg is None:
                continue
            if (
                prev_cfg.configuration.secret_refs.get(slot_name) != config.configuration.secret_refs.get(slot_name)
                or prev_cfg.secret_digests.get(slot_name) != config.secret_digests.get(slot_name)
            ):
                rotated.add(slot_name)
                break
    return tuple(sorted(rotated))


def validate_registry_credentials(
    connection,
    project_id: str,
    registry_sources: tuple[RegistryImageSource, ...],
) -> None:
    """校验计划中引用的项目级镜像仓库凭据存在、未吊销且仓库主机一致。"""
    for source in registry_sources:
        if source.credential_id is None:
            continue
        try:
            credential = get_active_registry_credential(
                connection,
                project_id=project_id,
                credential_id=source.credential_id,
                registry_host=source.registry_host,
            )
        except TaskBoundaryError as error:
            status = 422 if error.status_code in {404, 422} else 409
            raise TaskBoundaryError("deployment_registry_credential_invalid", status_code=status) from None
        if credential is None:
            raise TaskBoundaryError("deployment_registry_credential_invalid", status_code=409)
        status = credential["status"] if isinstance(credential, Mapping) else getattr(credential, "status", "active")
        host = (
            credential["registry_host"]
            if isinstance(credential, Mapping)
            else getattr(credential, "registry_host", source.registry_host)
        )
        if status != "active" or host.lower() != source.registry_host.lower():
            raise TaskBoundaryError("deployment_registry_credential_invalid", status_code=409)


def check_database_secret_rotation_allowed(
    connection,
    project_id: str,
    manifest,
    config,
    state,
    *,
    allow_database_restart: bool,
    normalized=None,
) -> tuple[str, ...]:
    """检测数据库关联密钥槽位是否发生真实变更，未授权重启数据库时阻止执行。"""
    rotated = detect_database_secret_rotation(
        connection,
        project_id,
        manifest,
        config,
        state,
        normalized=normalized,
    )
    if rotated and not allow_database_restart:
        raise TaskBoundaryError("deployment_database_restart_required")
    return rotated


def check_baseline(connection, project_id, row, observation):
    state = observation.state
    applied_migrations = ()
    confirmed_release_id = row["confirmed_release_id"]
    confirmed_config_id = row["confirmed_config_revision_id"]
    confirmed_plan_id = row["confirmed_plan_id"]
    confirmed_source = row["confirmed_state_source"] or "none"
    mixed = confirmed_source == "emergency_handback" and confirmed_release_id is None
    if (
        state.environment_revision != row["environment_revision"]
        or state.release_id != confirmed_release_id
        or (not mixed and state.config_revision_id != confirmed_config_id)
        or state.unregistered_resources
    ):
        raise TaskBoundaryError("replan_required")
    if row["environment_revision"] == 0:
        if (
            state.services
            or state.database_revision is not None
            or state.release_id is not None
            or state.config_revision_id is not None
        ):
            raise TaskBoundaryError("first_installation_not_empty")
    elif mixed:
        from modules.delivery.emergency_reconciliation import mixed_release

        applied_migrations = _release_migrations(mixed_release(connection, project_id, row, observation))
    elif confirmed_release_id is None and confirmed_config_id is None and confirmed_source == "none":
        revision = connection.execute(select(environment_revisions.c.operation_id, environment_revisions.c.plan_id).where(
            environment_revisions.c.binding_id == row["binding_id"],
            environment_revisions.c.environment_revision == row["environment_revision"],
        )).one_or_none()
        if revision is None:
            raise TaskBoundaryError("replan_required")
        exists = connection.scalar(select(deployment_closeouts.c.operation_id).where(
            deployment_closeouts.c.operation_id == revision.operation_id,
            deployment_closeouts.c.project_id == project_id,
        ))
        if exists is None:
            raise TaskBoundaryError("replan_required")
        closeout = read_object(connection, project_id, "closeout", exists).value
        if (
            closeout.plan_id != revision.plan_id
            or closeout.binding_id != row["binding_id"]
            or closeout.environment_revision != row["environment_revision"]
            or closeout.target_id != observation.target_id
            or closeout.installation_id != observation.installation_id
            or state.services
            or state.database_revision is not None
        ):
            raise TaskBoundaryError("replan_required")
    else:
        if confirmed_release_id is None or confirmed_config_id is None:
            raise TaskBoundaryError("replan_required")
        current = read_object(connection, project_id, "release", confirmed_release_id).value
        confirmed_plan = (
            read_object(connection, project_id, "plan", confirmed_plan_id).value
            if confirmed_plan_id is not None
            else None
        )
        applied_migrations = _release_migrations(current)
        if set(state.services) != {item.role for item in current.artifacts}:
            raise TaskBoundaryError("replan_required")
        if confirmed_plan is not None and confirmed_plan.rollback_skip_migrations:
            expected_db_rev = (confirmed_plan.step_inputs.get("health_verify") or {}).get("database_revision")
            if state.database_revision != expected_db_rev:
                raise TaskBoundaryError("replan_required")
            if state.database_revision is not None and all(
                item.revision != state.database_revision for item in applied_migrations
            ):
                applied_migrations = ()
        elif applied_migrations:
            if state.database_revision != applied_migrations[-1].revision:
                raise TaskBoundaryError("replan_required")
        elif not current.definition.has_migrations and state.database_revision is not None:
            raise TaskBoundaryError("replan_required")
        for item in current.artifacts:
            service = state.services[item.role]
            expected = item.manifest_digest if service.docker_identity_kind == "oci_manifest" else item.config_digest
            if (
                service.manifest_digest != item.manifest_digest
                or service.config_digest != item.config_digest
                or service.loaded_image_id != expected
            ):
                raise TaskBoundaryError("replan_required")
    if row["active_operation_id"] is not None:
        raise TaskBoundaryError("environment_execution_pending")
    return applied_migrations


def create_plan(context, binding_id, request):
    connection = context.uow.connection
    if request.rollback_skip_migrations and request.recovery_of is not None:
        raise TaskBoundaryError("deployment_plan_input_binding_invalid", status_code=422)
    validate_registry_credentials(connection, context.project_id, request.registry_sources)
    release = read_object(connection, context.project_id, "release", request.release_id)
    require_release_valid(connection, context.project_id, request.release_id)
    config = read_object(connection, context.project_id, "configuration", request.config_revision_id).value
    row, binding = lock_binding(connection, context.project_id, binding_id)
    if config.revision != row["config_revision"]:
        raise TaskBoundaryError("replan_required")
    if config.binding_id != binding_id or config.parameter_contract_digest != parameter_contract_digest(release.value.runtime):
        raise TaskBoundaryError("deployment_configuration_mismatch", status_code=422)
    if request.recovery_of and target_reconciliation_pending(connection, binding.installation_id):
        raise TaskBoundaryError("target_executor_reconciliation_pending")
    target, observed, now = fresh_target(connection, binding)
    if require_hook("maintenance.environment_operation_conflict")(
        connection,
        binding_id,
        active_deployment_operation_id=None if request.recovery_of else row["active_operation_id"],
        now=now,
    ) is not None:
        raise TaskBoundaryError("environment_execution_pending")
    if release.value.definition.platform != target.platform:
        raise TaskBoundaryError("deployment_platform_mismatch", status_code=422)
    applied_migrations = deployment_baseline(
        connection, context.project_id, row, observed, request.recovery_of, release.value, config,
    )
    if (
        request.expected_environment_revision != row["environment_revision"]
        or request.expected_state_digest != delivery_digest(observed.state)
    ):
        raise TaskBoundaryError("replan_required")
    if not now < request.start_before <= now + timedelta(hours=24):
        raise TaskBoundaryError("deployment_start_deadline_invalid", status_code=422)
    check_resources(config.resources, target)
    check_target_hard_limits(connection, config.resources, target)
    remaining = remaining_target_capacity(connection, target=target, exclude_binding_id=binding_id)
    if any(getattr(config.resources, key) > getattr(remaining, key) for key in ResourceVector.model_fields):
        raise TaskBoundaryError("deployment_target_capacity_exceeded")
    validate_binding_references(
        connection, context.project_id, binding_id, release.value.runtime, config.configuration,
        expected_secret_digests=config.secret_digests,
    )
    normalized = bind_environment_config(release.value.runtime, config.configuration)
    rotated_secret_slots = check_database_secret_rotation_allowed(
        connection,
        context.project_id,
        release.value,
        config,
        observed.state,
        allow_database_restart=request.allow_database_restart,
        normalized=normalized,
    )
    steps, inputs = plan_steps(
        release.value,
        binding,
        config,
        normalized,
        observed.state,
        target,
        applied_migrations=applied_migrations,
        recovery_of=request.recovery_of,
        registry_sources=request.registry_sources,
        allow_database_restart=request.allow_database_restart,
        rollback_skip_migrations=request.rollback_skip_migrations,
        rotated_secret_slots=rotated_secret_slots,
    )
    if any(step.kind not in target.supported_steps for step in steps):
        raise TaskBoundaryError("deployment_step_unsupported")
    if request.registry_sources:
        ok_registry, unverified = verify_registry_artifacts_registered(
            connection,
            context.project_id,
            request.registry_sources,
            artifacts=release.value.artifacts,
        )
        if not ok_registry:
            raise TaskBoundaryError("registry_artifact_unverified", object_ids=unverified)
    artifact_routes = ()
    if "artifact_prepare" in inputs:
        registry_roles = {item.role for item in request.registry_sources}
        archive_artifacts = tuple(
            item for item in release.value.artifacts if item.role not in registry_roles
        )
        if archive_artifacts:
            resolution = resolve_artifact_delivery_routes(
                connection,
                context.project_id,
                archive_artifacts,
                installation_id=binding.installation_id,
                target_platform=target.platform,
            )
            if not resolution.ok:
                missing_ids = tuple(f"{item.role}:{item.archive_digest}" for item in resolution.missing)
                reasons = {item.reason for item in resolution.missing}
                if "artifact_platform_mismatch" in reasons:
                    raise TaskBoundaryError(
                        "deployment_platform_mismatch", status_code=422, object_ids=missing_ids,
                    )
                if "artifact_not_registered" in reasons:
                    raise TaskBoundaryError("artifact_not_registered", object_ids=missing_ids)
                if "artifact_content_mismatch" in reasons:
                    raise TaskBoundaryError("artifact_content_mismatch", object_ids=missing_ids)
                if "artifact_location_corrupted" in reasons:
                    raise TaskBoundaryError("artifact_location_corrupted", object_ids=missing_ids)
                if "artifact_location_disabled" in reasons:
                    raise TaskBoundaryError("artifact_location_disabled", object_ids=missing_ids)
                raise TaskBoundaryError("artifact_location_unavailable", object_ids=missing_ids)
            artifact_routes = resolution.routes
    if "artifact_prepare" in inputs and inputs["artifact_prepare"]["archive_bytes"] > config.resources.disk_bytes:
        raise TaskBoundaryError("deployment_archive_space_insufficient")
    identity_body = {
        "project": context.project_id,
        "binding": binding_id,
        **request.model_dump(mode="json"),
        "manifest": release.digest,
        "configuration": delivery_digest(config),
        "executor": target.model_dump(mode="json"),
        "policy": context.authorization.envelope.policy_revision,
        "authorization": context.authorization.envelope.permission_revision,
    }
    if artifact_routes:
        identity_body["artifact_routes"] = [route.model_dump(mode="json") for route in artifact_routes]
    identity = delivery_digest(identity_body)
    plan = DeploymentPlan(
        plan_id="plan-" + identity[7:],
        project_id=context.project_id,
        release_id=request.release_id,
        manifest_digest=release.digest,
        variant_digest=release.value.variant_digest,
        binding=binding,
        executor_instance=target.executor_instance,
        generation=target.generation,
        platform=target.platform,
        docker_identity_kind=target.docker_identity_kind,
        registry_sources=request.registry_sources,
        artifact_routes=artifact_routes,
        allow_database_restart=request.allow_database_restart,
        expected_state=observed.state,
        expected_state_digest=delivery_digest(observed.state),
        configuration=config,
        normalized_spec=normalized,
        steps=steps,
        step_inputs=inputs,
        start_before=request.start_before,
        recovery_of=request.recovery_of,
        rollback_skip_migrations=request.rollback_skip_migrations,
        rollback_source_deployment_id=request.rollback_source_deployment_id,
        rollback_risk_summary=request.rollback_risk_summary,
        compensation="approved_compensation" if request.recovery_of else "stop_and_reconcile",
        max_runtime_seconds=sum(step.max_runtime_seconds for step in steps),
        policy_revision=context.authorization.envelope.policy_revision,
        authorization_revision=context.authorization.envelope.permission_revision,
    )
    return write_object(
        context,
        "plan",
        plan.plan_id,
        plan,
        task_id=release.value.task_id,
        delivery_id=request.delivery_id,
    )


def deployment_baseline(connection, project_id, row, observed, recovery_of, manifest, config):
    if not recovery_of:
        return check_baseline(connection, project_id, row, observed)
    from modules.delivery.cancel_application import stop_receipt
    from modules.delivery.remote_store import step_results

    if row["active_operation_id"] != recovery_of or row["environment_revision"] != observed.state.environment_revision:
        raise TaskBoundaryError("replan_required")
    original_id = connection.scalar(select(environment_revisions.c.plan_id).where(
        environment_revisions.c.operation_id == recovery_of,
        environment_revisions.c.binding_id == row["binding_id"],
        environment_revisions.c.environment_revision == row["environment_revision"],
    ))
    plan = read_object(connection, project_id, "plan", original_id)
    original = plan.value
    stopped = stop_receipt(connection, recovery_of, project_id=project_id)
    same_executor = observed.executor_instance == original.executor_instance and observed.generation == original.generation
    replacement = observed.executor_instance != original.executor_instance and observed.generation > original.generation
    if (
        not stopped
        or stopped.operation_id != recovery_of
        or stopped.plan_digest != plan.digest
        or stopped.executor_instance != original.executor_instance
        or stopped.generation != original.generation
        or stopped.control_revision != row["environment_revision"] + 1
        or stopped.state != observed.state
        or (observed.binding_id, observed.target_id, observed.installation_id) != (
            original.binding.binding_id, original.binding.target_id, original.binding.installation_id
        )
        or not (same_executor or replacement)
        or original.configuration != config
        or manifest.release_id not in (original.release_id, original.expected_state.release_id)
    ):
        raise TaskBoundaryError("deployment_recovery_unconfirmed")
    if not original.recovery_of:
        required = "database_migrate" if "database_migrate" in original.step_inputs else "runtime_input_check"
        result = step_results(connection, recovery_of).get(required)
        if result is None or result.status != "succeeded":
            raise TaskBoundaryError(
                "deployment_recovery_migration_unconfirmed"
                if required == "database_migrate"
                else "deployment_recovery_unconfirmed"
            )
    current = read_object(connection, project_id, "release", original.release_id).value
    chain = _release_migrations(current)
    target_chain = _release_migrations(manifest)
    if chain and target_chain and chain != target_chain:
        raise TaskBoundaryError("deployment_recovery_incompatible")
    role = database_service_role(manifest.definition, manifest.runtime.services)
    if role is not None and role in observed.state.services:
        database = observed.state.services[role]
        db_artifact = next((item for item in manifest.artifacts if item.role == role), None)
        if (
            db_artifact is None
            or database.state != "running"
            or database.config_digest != db_artifact.config_digest
            or database.manifest_digest != db_artifact.manifest_digest
        ):
            raise TaskBoundaryError("deployment_recovery_incompatible")
    if target_chain and observed.state.database_revision != target_chain[-1].revision:
        raise TaskBoundaryError("deployment_recovery_incompatible")
    return target_chain or chain
