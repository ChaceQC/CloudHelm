"""Issue one named-step grant after current authorization and preceding physical facts."""

from sqlalchemy import func, select

from modules.artifacts.locations import (
    check_planned_artifact_routes,
    verify_registry_artifacts_registered,
)
from modules.collaboration.errors import TaskBoundaryError
from modules.delivery.closeout_application import require_open_operation
from modules.delivery.deployment_control import begin_deployment, check_approval_current, check_entry_ports, check_target_binding
from modules.delivery.deployment_planning import validate_registry_credentials
from modules.delivery.deployment_store import lock_binding, read_object
from modules.delivery.environment_secrets import validate_binding_references
from modules.releases.validation_recipe import delivery_digest
from modules.delivery.remote_store import approved_operation, save_projection, step_results
from modules.delivery.remote_capacity import reserve_target_capacity
from modules.delivery.remote_tables import remote_grants, remote_samples
from modules.delivery.target_facts import fresh_target, lock_target_execution, target_reconciliation_pending
from modules.maintenance.conflicts import environment_operation_conflict
from modules.releases.validity import check_release_validity
from packages.contracts.deployments.permits import (
    GRANT_LIFETIME_US,
    MAX_SAMPLE_AGE_US,
    ONLINE_RATE_MARGIN_PPM,
    ONLINE_READ_ERROR_US,
    ONLINE_SAMPLE_ERROR_US,
    ONLINE_TIME_DOMAIN,
    PermitBinding,
    StepPermit,
)
from packages.contracts.nodes.remote_channel import RemotePermit, RemoteTimeSample


def verify_mapping(connection, credential, request, clock):
    mapping = request.mapping
    row = connection.execute(select(remote_samples.c.value_json).where(
        remote_samples.c.id == "sample-" + delivery_digest({"credential": credential["credential_id"], "nonce": mapping.sample_nonce})[7:])).scalar_one_or_none()
    if row is None:
        raise TaskBoundaryError("remote_time_sample_missing")
    sample = RemoteTimeSample.model_validate(row)
    current = clock.now()
    if (mapping.time_epoch != clock.epoch or mapping.hub_incarnation != clock.incarnation
            or sample.hub_incarnation != mapping.hub_incarnation
            or sample.hub_sample_us != mapping.hub_sample_us or sample.hello.executor_instance != mapping.executor_instance
            or sample.hello.mapping_epoch != mapping.mapping_epoch
            or sample.hello.clock_continuity_id != mapping.clock_continuity_id
            or sample.time_epoch != mapping.time_epoch or sample.channel_binding_id != mapping.channel_binding_id
            or mapping.hub_sample_error_us != ONLINE_SAMPLE_ERROR_US
            or mapping.local_read_error_us != ONLINE_READ_ERROR_US
            or mapping.relative_rate_ppm != ONLINE_RATE_MARGIN_PPM
            or not 0 <= current - sample.hub_sample_us < MAX_SAMPLE_AGE_US):
        raise TaskBoundaryError("remote_time_mapping_invalid")
    return current


def issue_permit(uow, credential, request, clock):
    context, plan, approval = approved_operation(uow, credential, request.operation_id)
    installation_id = credential["installation_id"]
    lock_target_execution(uow.connection, installation_id)
    if target_reconciliation_pending(uow.connection, installation_id):
        raise TaskBoundaryError("remote_execution_gate_closed")
    if request.plan_digest != plan.digest:
        raise TaskBoundaryError("remote_plan_digest_mismatch")
    steps = plan.value.steps
    matches = [index for index, step in enumerate(steps) if step.step_id == request.step_id]
    if len(matches) != 1:
        raise TaskBoundaryError("remote_step_unknown")
    index, step = matches[0], steps[matches[0]]
    row, binding = lock_binding(uow.connection, context.project_id, plan.value.binding.binding_id)
    require_open_operation(uow.connection, request.operation_id)
    results = step_results(uow.connection, request.operation_id)
    if step.step_id in results or any(s.step_id not in results or results[s.step_id].status != "succeeded" for s in steps[:index]):
        raise TaskBoundaryError("remote_previous_execution_unresolved")
    predecessors = [results[s.step_id].model_dump(mode="json") for s in steps[:index]]
    target, observed, now = fresh_target(uow.connection, binding)
    check_approval_current(context, plan, approval, now)
    check_target_binding(plan.value, row, binding, target)
    check_entry_ports(plan.value, observed)
    active_dep = (
        None
        if row["active_operation_id"] in (plan.value.recovery_of, request.operation_id)
        else row["active_operation_id"]
    )
    if environment_operation_conflict(
        uow.connection,
        binding.binding_id,
        active_deployment_operation_id=active_dep,
        now=now,
        exclude_operation_id=request.operation_id,
    ) is not None:
        raise TaskBoundaryError("remote_environment_execution_conflict")
    if (request.mapping.executor_instance != target.executor_instance or step.kind not in target.supported_steps
            or request.mapping.executor_instance != observed.executor_instance
            or observed.state.unregistered_resources):
        raise TaskBoundaryError("remote_execution_gate_closed")
    # 预留宿主容量之前即刻复核 Release 及其验证依据是否仍有效，失效时直接返回明确原因码。
    validity = check_release_validity(uow.connection, context.project_id, plan.value.release_id)
    if not validity.valid:
        raise TaskBoundaryError(validity.reasons[0] if validity.reasons else "release_invalid")
    release = read_object(uow.connection, context.project_id, "release", plan.value.release_id)
    if step.kind == "artifact_prepare":
        if plan.value.registry_sources:
            ok_registry, _ = verify_registry_artifacts_registered(
                uow.connection,
                context.project_id,
                plan.value.registry_sources,
                artifacts=release.value.artifacts,
            )
            if not ok_registry:
                raise TaskBoundaryError("registry_artifact_unverified")
        registry_roles = {item.role for item in plan.value.registry_sources}
        archive_artifacts = tuple(
            item for item in release.value.artifacts if item.role not in registry_roles
        )
        if archive_artifacts:
            ok_routes, reason = check_planned_artifact_routes(
                uow.connection,
                context.project_id,
                plan.value.artifact_routes,
                installation_id=installation_id,
                target_platform=plan.value.platform,
                expected_artifacts=archive_artifacts,
            )
            if not ok_routes:
                raise TaskBoundaryError(reason or "artifact_route_replan_required")
    validate_binding_references(
        uow.connection,
        context.project_id,
        binding.binding_id,
        release.value.runtime,
        plan.value.configuration.configuration,
        expected_secret_digests=plan.value.configuration.secret_digests,
    )
    validate_registry_credentials(
        uow.connection,
        context.project_id,
        plan.value.registry_sources,
    )
    expected = plan.value.expected_state if index == 0 else results[steps[index - 1].step_id].state
    if (observed.state != expected or request.actual_state_digest != delivery_digest(expected)
            or request.predecessor_results_digest != delivery_digest(predecessors)):
        raise TaskBoundaryError("remote_intermediate_state_drift")
    if step.kind == "database_migrate" and index > 0 and steps[index - 1].kind == "database_prepare":
        db_prep = plan.value.step_inputs.get("database_prepare") or {}
        db_role = db_prep.get("database_service")
        if db_role:
            db_service = observed.state.services.get(db_role)
            if db_service is None or db_service.state != "running":
                raise TaskBoundaryError("remote_intermediate_state_drift")
    reserve_target_capacity(uow.connection, plan.value, target)
    # 等宿主池行锁可能耗时，按取得锁后的时钟核对本步骤许可。
    current = verify_mapping(uow.connection, credential, request, clock)
    previous = uow.connection.execute(select(remote_grants).where(
        remote_grants.c.operation_id == request.operation_id, remote_grants.c.step_id == step.step_id)).mappings().all()
    if len(previous) > 64:
        raise TaskBoundaryError("remote_grant_limit")
    key = "grant-" + delivery_digest(request)[7:]
    for old in previous:
        if old["id"] == key:
            return RemotePermit.model_validate(old["value_json"]["permit"])
        if old["id"] not in request.closed_unstarted_grants:
            raise TaskBoundaryError("remote_old_start_path_not_closed")
    revision = begin_deployment(context, plan.object_id, plan.digest)
    if row["active_operation_id"] not in (plan.value.recovery_of, request.operation_id):
        raise TaskBoundaryError("remote_environment_execution_conflict")
    now = uow.connection.scalar(select(func.clock_timestamp()))
    remaining = int((min(plan.value.start_before, approval.expires_at) - now).total_seconds() * 1_000_000)
    lifetime = min(GRANT_LIFETIME_US, remaining)
    if lifetime <= 0:
        raise TaskBoundaryError("deployment_approval_expired")
    grant = StepPermit(grant_id=key, binding=PermitBinding(operation_id=request.operation_id,
        plan_digest=plan.digest, step_id=step.step_id, input_digest=step.input_digest,
        executor_instance=target.executor_instance, hub_incarnation=clock.incarnation, generation=target.generation,
        environment_execution_id=request.operation_id, environment_config_revision_id=approval.config_revision_id,
        expected_environment_revision_id="environment-" + str(revision), control_revision=revision,
        authorization_revision=approval.authorization_revision, predecessor_results_digest=request.predecessor_results_digest,
        actual_state_digest=request.actual_state_digest), time_domain=ONLINE_TIME_DOMAIN, time_epoch=clock.epoch,
        mapping_epoch=request.mapping.mapping_epoch, clock_continuity_id=request.mapping.clock_continuity_id,
        channel_binding_id=request.mapping.channel_binding_id, issued_at=current, expires_at=current + lifetime)
    result = RemotePermit(grant=grant, environment_revision=revision)
    save_projection(uow.connection, remote_grants, credential, key,
        {"permit": result.model_dump(mode="json"), "request": request.model_dump(mode="json")}, request.operation_id, step.step_id)
    return result
