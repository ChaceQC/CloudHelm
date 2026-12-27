"""部署计划的逐次审批、环境预授权和执行前复核。"""

from datetime import UTC, datetime, timedelta

from sqlalchemy import func, insert, select, update

from database.readiness import assert_schema_ready
from modules.artifacts.locations import (
    check_planned_artifact_routes,
    verify_registry_artifacts_registered,
)
from modules.common.errors import TaskBoundaryError
from modules.delivery.closeout_application import require_open_operation
from modules.compose.compose import bind_environment_config
from modules.delivery.deployment_planning import (
    check_database_secret_rotation_allowed,
    deployment_baseline,
    validate_registry_credentials,
)
from modules.compose.step_planning import plan_steps
from modules.delivery.deployment_store import lock_binding, read_object, write_object
from modules.delivery.deployment_tables import (
    deployment_approvals,
    deployment_plans,
    environment_bindings,
    environment_revisions,
)
from modules.delivery.environment_commands import check_resources
from modules.delivery.environment_secrets import validate_binding_references
from modules.delivery.preauthorization import covers_plan, current_authorization
from modules.compose.validation_recipe import delivery_digest
from modules.workflow.hooks import require_hook
from modules.delivery.remote_capacity import check_target_hard_limits, remaining_target_capacity
from modules.delivery.target_facts import fresh_target, target_reconciliation_pending
from modules.identity.actors import AuthenticatedActor, AuthoritativeResource, actor_for_command
from modules.identity.authorization import authorize_current
from modules.common.errors import IdentityError
from modules.identity.tables import device_sessions
from modules.projects.tables import project_deliveries
from modules.releases.validity import check_release_validity, require_release_valid
from modules.sync.events import append_event
from packages.contracts.deployments.preauthorization import PreauthorizationSummary
from packages.contracts.deployments.records import (
    DeploymentApproval,
    DeploymentPlan,
    DeploymentPreflight,
    DeploymentRegisteredEvent,
)
from packages.contracts.execution.resources import ResourceVector


def current_plan_target(context, plan):
    connection = context.uow.connection
    row, binding = lock_binding(connection, context.project_id, plan.binding.binding_id)
    if target_reconciliation_pending(connection, binding.installation_id):
        raise TaskBoundaryError("target_executor_reconciliation_pending")
    target, observation, now = fresh_target(connection, binding)
    if require_hook("maintenance.active_maintenance_operation")(connection, binding.binding_id, now=now) is not None:
        raise TaskBoundaryError("environment_execution_pending")
    check_target_binding(plan, row, binding, target)
    return row, target, observation, now


def check_target_binding(plan, row, binding, target):
    if (
        binding != plan.binding
        or row["config_revision"] != plan.configuration.revision
        or plan.executor_instance != target.executor_instance
        or plan.generation != target.generation
        or plan.platform != target.platform
        or plan.docker_identity_kind != target.docker_identity_kind
    ):
        raise TaskBoundaryError("replan_required")


def check_entry_ports(plan, observation):
    for service in plan.normalized_spec.services.values():
        for port in service.ports:
            if port.published in observation.conflicting_loopback_ports:
                raise TaskBoundaryError("deployment_entry_port_conflict", object_ids=(str(port.published),))


def _check_observed_service_states(plan, observation):
    if plan.recovery_of is not None:
        return
    init_services = set(plan.step_inputs.get("health_verify", {}).get("init_services") or ())
    for role, service in observation.state.services.items():
        if role in init_services:
            if service.state not in {"completed", "running", "stopped"}:
                raise TaskBoundaryError("replan_required")
        elif service.state not in {"running", "stopped", "completed"}:
            raise TaskBoundaryError("replan_required")


def _check_plan_artifacts(connection, project_id, plan, manifest):
    if plan.registry_sources:
        ok_registry, unverified = verify_registry_artifacts_registered(
            connection,
            project_id,
            plan.registry_sources,
            artifacts=manifest.artifacts,
        )
        if not ok_registry:
            raise TaskBoundaryError("registry_artifact_unverified", object_ids=unverified)
    if "artifact_prepare" not in plan.step_inputs:
        return
    registry_roles = {item.role for item in plan.registry_sources}
    archive_artifacts = tuple(item for item in manifest.artifacts if item.role not in registry_roles)
    if not archive_artifacts:
        return
    ok_routes, reason = check_planned_artifact_routes(
        connection,
        project_id,
        plan.artifact_routes,
        installation_id=plan.binding.installation_id,
        target_platform=plan.platform,
        expected_artifacts=archive_artifacts,
    )
    if not ok_routes:
        raise TaskBoundaryError(reason or "artifact_route_replan_required")


def check_plan_inputs(context, plan, row, target, observation, now):
    connection = context.uow.connection
    check_entry_ports(plan, observation)
    if observation.state != plan.expected_state or plan.expected_state_digest != delivery_digest(observation.state):
        raise TaskBoundaryError("replan_required")
    _check_observed_service_states(plan, observation)
    current = context.authorization.envelope
    if current.policy_revision != plan.policy_revision or current.permission_revision != plan.authorization_revision:
        raise TaskBoundaryError("deployment_policy_changed")
    validate_registry_credentials(connection, context.project_id, plan.registry_sources)
    if now >= plan.start_before:
        raise TaskBoundaryError("deployment_plan_expired")
    release = read_object(connection, context.project_id, "release", plan.release_id)
    require_release_valid(connection, context.project_id, plan.release_id)
    if release.value.definition.platform != plan.platform:
        raise TaskBoundaryError("deployment_platform_mismatch", status_code=422)
    configuration = read_object(
        connection, context.project_id, "configuration",
        plan.configuration.configuration.config_revision_id,
    ).value
    if (
        release.digest != plan.manifest_digest
        or release.value.variant_digest != plan.variant_digest
        or configuration != plan.configuration
        or bind_environment_config(release.value.runtime, configuration.configuration) != plan.normalized_spec
    ):
        raise TaskBoundaryError("deployment_plan_binding_invalid")
    rotated_secret_slots = check_database_secret_rotation_allowed(
        connection,
        context.project_id,
        release.value,
        configuration,
        observation.state,
        allow_database_restart=plan.allow_database_restart,
        normalized=plan.normalized_spec,
    )
    applied_migrations = deployment_baseline(
        connection, context.project_id, row, observation, plan.recovery_of,
        release.value, configuration,
    )
    rollback_skip_migrations = bool(
        plan.rollback_skip_migrations
        or (plan.step_inputs.get("service_update") or {}).get("rollback_skip_migrations", False)
    )
    steps, inputs = plan_steps(
        release.value,
        plan.binding,
        configuration,
        plan.normalized_spec,
        observation.state,
        target,
        applied_migrations=applied_migrations,
        recovery_of=plan.recovery_of,
        registry_sources=plan.registry_sources,
        allow_database_restart=plan.allow_database_restart,
        rollback_skip_migrations=rollback_skip_migrations,
        rotated_secret_slots=rotated_secret_slots,
    )
    if steps != plan.steps or inputs != plan.step_inputs:
        raise TaskBoundaryError("deployment_plan_binding_invalid")
    if any(step.kind not in target.supported_steps for step in steps):
        raise TaskBoundaryError("deployment_step_unsupported")
    _check_plan_artifacts(connection, context.project_id, plan, release.value)
    return release.value


def check_plan_references(connection, project_id, binding_id, runtime, config_revision):
    validate_binding_references(
        connection,
        project_id,
        binding_id,
        runtime,
        config_revision.configuration,
        expected_secret_digests=config_revision.secret_digests,
    )


def check_plan_resources(resources, target, *, connection=None, exclude_binding_id: str | None = None):
    check_resources(resources, target)
    check_target_hard_limits(connection, resources, target)
    if connection is not None:
        remaining = remaining_target_capacity(
            connection,
            target=target,
            exclude_binding_id=exclude_binding_id,
        )
        if any(getattr(resources, key) > getattr(remaining, key) for key in ResourceVector.model_fields):
            raise TaskBoundaryError("deployment_target_capacity_exceeded")


def validate_preflight(context, plan_object):
    plan = plan_object.value
    row, target, observation, now = current_plan_target(context, plan)
    manifest = check_plan_inputs(context, plan, row, target, observation, now)
    check_plan_references(
        context.uow.connection,
        context.project_id,
        plan.binding.binding_id,
        manifest.runtime,
        plan.configuration,
    )
    check_plan_resources(
        plan.configuration.resources,
        target,
        connection=context.uow.connection,
        exclude_binding_id=plan.binding.binding_id,
    )
    return manifest, now


def approve_plan(context, plan_id, request):
    revision = context.preauthorization_revision
    if context.actor.principal.kind != "human" or (revision is None and not isinstance(context.actor, AuthenticatedActor)):
        raise TaskBoundaryError("deployment_approval_requires_human", status_code=403)
    plan = read_object(context.uow.connection, context.project_id, "plan", plan_id)
    if request.plan_digest != plan.digest:
        raise TaskBoundaryError("deployment_approval_digest_mismatch", status_code=422)
    manifest, now = validate_preflight(context, plan)
    preauthorization_command_id = None
    preauthorization_summary = None
    db = context.uow.connection
    plan_delivery_id = db.scalar(
        select(deployment_plans.c.delivery_id).where(
            deployment_plans.c.project_id == context.project_id,
            deployment_plans.c.plan_id == plan_id,
        )
    )
    requested_delivery_id = request.delivery_id or getattr(context, "delivery_id", None)
    if requested_delivery_id is not None:
        delivery_exists = db.scalar(
            select(project_deliveries.c.delivery_id).where(
                project_deliveries.c.project_id == context.project_id,
                project_deliveries.c.delivery_id == requested_delivery_id,
            )
        )
        if delivery_exists is None:
            raise TaskBoundaryError("delivery_not_found", status_code=404)
    effective_delivery_id = requested_delivery_id or plan_delivery_id or manifest.delivery_id
    if revision is not None:
        grant = current_authorization(db, context.project_id, plan.value.binding.binding_id)
        if (grant.revision != revision or grant.command_id != context.actor.command_id
                or grant.scope is None
                or not covers_plan(db, grant, plan.value, manifest, now,
                                   delivery_id=effective_delivery_id)):
            raise TaskBoundaryError("deployment_manual_approval_required")
        expires_at = min(plan.value.start_before, grant.scope.expires_at)
        preauthorization_command_id = grant.command_id
        preauthorization_summary = PreauthorizationSummary(
            revision=grant.revision,
            command_id=grant.command_id,
            granted_by=grant.updated_by,
            source_id=grant.scope.source_id,
            target_branch=grant.scope.target_branch,
            actions=grant.scope.actions,
            configuration_plan_id=grant.scope.configuration_plan_id,
            migration=grant.scope.migration,
            resources=grant.scope.resources,
            expires_at=grant.scope.expires_at,
        )
    elif request.expires_at is None:
        session_expires_at = context.uow.connection.scalar(select(device_sessions.c.expires_at).where(
            device_sessions.c.session_id == context.actor.audit_session_id,
            device_sessions.c.user_id == context.actor.principal.subject_id,
            device_sessions.c.revoked_at.is_(None),
        ))
        if session_expires_at is None:
            raise TaskBoundaryError("deployment_approval_credential_not_current")
        expires_at = min(
            plan.value.start_before,
            now + timedelta(minutes=30),
            session_expires_at - timedelta(minutes=1),
        ).astimezone(UTC)
    else:
        expires_at = request.expires_at
    if not now < expires_at <= plan.value.start_before:
        raise TaskBoundaryError("deployment_approval_expiry_invalid", status_code=422)
    exists = context.uow.connection.scalar(select(deployment_approvals.c.plan_id).where(
        deployment_approvals.c.plan_id == plan_id,
    ))
    if exists is not None:
        previous = read_object(context.uow.connection, context.project_id, "approval", plan_id)
        # 原审批和操作不可改写。改用人工审批或新版预授权时，需要先重新准备计划。
        if previous.value.preauthorization_revision != revision:
            raise TaskBoundaryError("replan_required")
        if request.expires_at is not None and previous.value.expires_at != expires_at:
            raise TaskBoundaryError("deployment_approval_immutable")
        return previous
    _check_plan_artifacts(context.uow.connection, context.project_id, plan.value, manifest)
    if not context.delivery_checks:
        raise TaskBoundaryError("deployment_readiness_required")
    for check in context.delivery_checks:
        if not check.passed:
            raise TaskBoundaryError(check.code)
    if context.enqueue_deployment is None:
        raise TaskBoundaryError("deployment_handoff_unavailable")
    value = DeploymentApproval(
        approval_id="approval-" + plan.digest[7:],
        delivery_id=effective_delivery_id,
        preauthorization_revision=revision,
        preauthorization_command_id=preauthorization_command_id,
        preauthorization_summary=preauthorization_summary,
        plan_id=plan_id,
        plan_digest=plan.digest,
        binding_id=plan.value.binding.binding_id,
        config_revision_id=plan.value.configuration.configuration.config_revision_id,
        approver_user_id=context.actor.principal.subject_id,
        authorization_revision=context.authorization.envelope.permission_revision,
        policy_revision=context.authorization.envelope.policy_revision,
        approved_at=now,
        expires_at=expires_at,
        operation_id="deployment-" + plan.digest[7:],
    )
    result = write_object(context, "approval", plan_id, value, task_id=manifest.task_id)
    context.enqueue_deployment(
        context.uow,
        operation_id=value.operation_id,
        command_id=context.envelope.command_id,
        business_id=plan_id,
        advance_revision=1,
        request_digest=context.envelope.request_digest,
    )
    return result


def approved_preflight(context, plan_id, digest):
    plan = read_object(context.uow.connection, context.project_id, "plan", plan_id)
    approval = read_object(context.uow.connection, context.project_id, "approval", plan_id).value
    if digest != plan.digest or approval.plan_digest != plan.digest:
        raise TaskBoundaryError("deployment_approval_digest_mismatch", status_code=422)
    lock_binding(context.uow.connection, context.project_id, plan.value.binding.binding_id)
    require_open_operation(context.uow.connection, approval.operation_id)
    _, now = validate_preflight(context, plan)
    check_approval_current(context, plan, approval, now)
    return DeploymentPreflight(
        plan_id=plan_id,
        operation_id=approval.operation_id,
        plan_digest=plan.digest,
        checked_at=now,
    )


def check_approval_current(context, plan, approval, now, *, for_repair=False):
    """同样用于执行登记后的复核，不重复校验初始运行状态。"""
    if approval.plan_digest != plan.digest or now >= plan.value.start_before:
        raise TaskBoundaryError("deployment_plan_expired_or_changed")
    if not approval.approved_at <= now < approval.expires_at:
        raise TaskBoundaryError("deployment_approval_expired")
    # 运维人员权限不能替代原审批人的当前有效权限。
    row = context.uow.connection.execute(select(deployment_approvals.c.command_id).where(
        deployment_approvals.c.plan_id == plan.object_id,
    )).one()
    resource = AuthoritativeResource(context.project_id, "project", context.project_id)
    try:
        actor = actor_for_command(context.uow, row.command_id)
        decision = authorize_current(context.uow, actor, resource, "deployment.approve")
        if approval.preauthorization_revision is not None:
            authorize_current(context.uow, actor, resource, "project.manage")
    except IdentityError:
        raise TaskBoundaryError("deployment_approval_credential_not_current") from None
    if (
        decision.envelope.policy_revision != approval.policy_revision
        or decision.envelope.permission_revision != approval.authorization_revision
    ):
        raise TaskBoundaryError("deployment_policy_changed")
    validity = check_release_validity(context.uow.connection, context.project_id, plan.value.release_id)
    if not validity.valid:
        raise TaskBoundaryError(validity.reasons[0] if validity.reasons else "release_invalid")
    validate_registry_credentials(context.uow.connection, context.project_id, plan.value.registry_sources)
    if approval.preauthorization_revision is not None:
        db = context.uow.connection
        grant = current_authorization(db, context.project_id, approval.binding_id)
        manifest = read_object(db, context.project_id, "release", plan.value.release_id).value
        if grant.scope is None:
            raise TaskBoundaryError("deployment_policy_changed")
        if now >= grant.scope.expires_at:
            raise TaskBoundaryError("deployment_approval_expired")
        if (
            grant.revision != approval.preauthorization_revision
            or grant.updated_by != approval.approver_user_id
            or (approval.preauthorization_command_id and grant.command_id != approval.preauthorization_command_id)
            or not covers_plan(
                db,
                grant,
                plan.value,
                manifest,
                now,
                for_repair=for_repair,
                delivery_id=approval.delivery_id,
            )
        ):
            raise TaskBoundaryError("deployment_policy_changed")
        return
    if for_repair:
        raise TaskBoundaryError("deployment_auto_rework_disabled")
    session = context.uow.connection.execute(select(device_sessions).where(
        device_sessions.c.session_id == actor.audit_session_id,
    )).mappings().one_or_none()
    if (
        session is None
        or session["user_id"] != approval.approver_user_id
        or session["revoked_at"] is not None
        or not session["issued_at"] <= now < session["expires_at"]
    ):
        raise TaskBoundaryError("deployment_approval_credential_not_current")


def begin_deployment(context, plan_id, digest):
    """内部交接：在目标执行锁下登记期望修订，不清除未知操作，也不发放步级许可。"""
    connection = context.uow.connection
    approval = read_object(connection, context.project_id, "approval", plan_id).value
    plan = read_object(connection, context.project_id, "plan", plan_id)
    row, _ = lock_binding(connection, context.project_id, plan.value.binding.binding_id)
    require_open_operation(connection, approval.operation_id)
    existing = connection.execute(select(environment_revisions).where(
        environment_revisions.c.operation_id == approval.operation_id,
    )).mappings().one_or_none()
    if existing is not None:
        if (
            plan.digest != digest
            or existing["plan_id"] != plan_id
            or row["active_operation_id"] != approval.operation_id
        ):
            raise TaskBoundaryError("deployment_operation_conflict")
        assert_schema_ready(connection)
        return existing["environment_revision"]
    approved_preflight(context, plan_id, digest)
    if row["environment_revision"] == 9007199254740991:
        raise TaskBoundaryError("environment_revision_exhausted")
    revision = row["environment_revision"] + 1
    changed = connection.execute(update(environment_bindings).where(
        environment_bindings.c.binding_id == plan.value.binding.binding_id,
        environment_bindings.c.environment_revision == plan.value.expected_state.environment_revision,
        environment_bindings.c.active_operation_id == plan.value.recovery_of,
    ).values(
        environment_revision=revision,
        active_operation_id=approval.operation_id,
        target_plan_id=plan_id,
        target_release_id=plan.value.release_id,
        target_config_revision_id=approval.config_revision_id,
    ))
    if changed.rowcount != 1:
        raise TaskBoundaryError("replan_required")
    connection.execute(insert(environment_revisions).values(
        binding_id=plan.value.binding.binding_id,
        environment_revision=revision,
        plan_id=plan_id,
        operation_id=approval.operation_id,
    ))
    append_event(
        connection,
        command_id=context.envelope.command_id,
        project_id=context.project_id,
        aggregate_kind="deployment",
        aggregate_id=approval.operation_id,
        aggregate_version=revision,
        event_type="deployment.execution_registered",
        schema_version="deployment-event-r1",
        payload=DeploymentRegisteredEvent(plan_id=plan_id, plan_digest=digest, environment_revision=revision),
    )
    return revision


def confirm_deployment_in_uow(
    connection,
    binding_id: str,
    plan: DeploymentPlan,
    approval: DeploymentApproval,
    confirmed_at: datetime | None = None,
) -> None:
    """部署全部步骤与健康核对通过后，在环境行锁内更新上次确认生效状态并清空进行中目标。"""
    plan_val = plan.value if hasattr(plan, "value") else plan
    approval_val = approval.value if hasattr(approval, "value") else approval
    effective_time = confirmed_at or connection.scalar(select(func.clock_timestamp()))
    connection.execute(
        update(environment_bindings)
        .where(
            environment_bindings.c.binding_id == binding_id,
            environment_bindings.c.active_operation_id == approval_val.operation_id,
        )
        .values(
            confirmed_plan_id=plan_val.plan_id,
            confirmed_operation_id=approval_val.operation_id,
            confirmed_release_id=plan_val.release_id,
            confirmed_config_revision_id=approval_val.config_revision_id,
            confirmed_at=effective_time,
            confirmed_state_source="deployment",
            active_operation_id=None,
            target_plan_id=None,
            target_release_id=None,
            target_config_revision_id=None,
        )
    )
