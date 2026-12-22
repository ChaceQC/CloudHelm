"""Human approval and fresh preflight; neither is a physical execution receipt."""

from datetime import UTC, timedelta

from sqlalchemy import insert, select, update

from database.readiness import assert_schema_ready
from modules.collaboration.errors import TaskBoundaryError
from modules.delivery.closeout_application import require_open_operation
from modules.delivery.compose import bind_environment_config
from modules.delivery.deployment_planning import deployment_baseline, ghcr_authorized, plan_steps
from modules.delivery.deployment_store import lock_binding, read_object, write_object
from modules.delivery.deployment_tables import deployment_approvals, environment_bindings, environment_revisions
from modules.delivery.environment_commands import check_resources
from modules.delivery.release_recipe import delivery_digest
from modules.delivery.target_build import check_target_archive, check_target_installation
from modules.delivery.target_facts import fresh_target, target_reconciliation_pending
from modules.identity.actors import AuthenticatedActor, AuthoritativeResource, actor_for_command
from modules.identity.authorization import authorize_current
from modules.identity.tables import device_sessions
from modules.integration.validity import require_release_verification
from modules.operations.restart_tables import restart_unconfirmed
from modules.sync.events import append_event
from packages.contracts.p1.delivery_records import DeploymentApproval, DeploymentPreflight, DeploymentRegisteredEvent
from packages.contracts.p1.remote_bootstrap import REFERENCE_DATABASE_REFS


def current_plan_target(context, plan):
    connection = context.uow.connection
    row, binding = lock_binding(connection, context.project_id, plan.binding.binding_id)
    if restart_unconfirmed(connection, binding.binding_id):
        raise TaskBoundaryError("environment_execution_pending")
    if target_reconciliation_pending(connection, binding.installation_id):
        raise TaskBoundaryError("target_executor_reconciliation_pending")
    target, observation, now = fresh_target(connection, binding)
    check_target_binding(plan, row, binding, target)
    return row, target, observation, now


def check_target_binding(plan, row, binding, target):
    if (binding != plan.binding or row["config_revision"] != plan.configuration.revision
            or plan.executor_instance != target.executor_instance
            or plan.generation != target.generation or plan.docker_identity_kind != target.docker_identity_kind):
        raise TaskBoundaryError("replan_required")


def check_entry_ports(plan, observation):
    for service in plan.normalized_spec.services.values():
        for port in service.ports:
            if port.published in observation.conflicting_loopback_ports:
                raise TaskBoundaryError("deployment_entry_port_conflict", object_ids=(str(port.published),))


def check_plan_inputs(context, plan, row, target, observation, now):
    connection = context.uow.connection
    check_entry_ports(plan, observation)
    if observation.state != plan.expected_state or plan.expected_state_digest != delivery_digest(observation.state):
        raise TaskBoundaryError("replan_required")
    current = context.authorization.envelope
    if current.policy_revision != plan.policy_revision or current.permission_revision != plan.authorization_revision:
        raise TaskBoundaryError("deployment_policy_changed")
    if not ghcr_authorized(plan.ghcr_approval):
        raise TaskBoundaryError("deployment_ghcr_not_authorized")
    if now >= plan.start_before:
        raise TaskBoundaryError("deployment_plan_expired")
    release = read_object(connection, context.project_id, "release", plan.release_id)
    require_release_verification(connection, context.project_id, release.value)
    configuration = read_object(connection, context.project_id, "configuration",
        plan.configuration.configuration.config_revision_id).value
    if (release.digest != plan.manifest_digest or release.value.variant_digest != plan.variant_digest
            or configuration != plan.configuration
            or bind_environment_config(release.value.runtime, configuration.configuration) != plan.normalized_spec):
        raise TaskBoundaryError("deployment_plan_binding_invalid")
    applied_migrations = deployment_baseline(connection, context.project_id, row, observation, plan.recovery_of,
        release.value, configuration)
    steps, inputs = plan_steps(release.value, plan.binding, configuration, plan.normalized_spec, observation.state, target,
        applied_migrations=applied_migrations, recovery_of=plan.recovery_of, ghcr_approval=plan.ghcr_approval)
    if steps != plan.steps or inputs != plan.step_inputs:
        raise TaskBoundaryError("deployment_plan_binding_invalid")
    if any(step.kind not in target.supported_steps for step in steps):
        raise TaskBoundaryError("deployment_step_unsupported")
    return release.value


def check_plan_references(configuration, observation):
    refs = configuration.secret_refs
    if not set(refs.values()) <= set(observation.available_secret_refs):
        raise TaskBoundaryError("deployment_secret_reference_unavailable")
    if (len(set(refs.values())) != len(refs)
            or any(ref in REFERENCE_DATABASE_REFS.values() and REFERENCE_DATABASE_REFS.get(slot) != ref
                   for slot, ref in refs.items())):
        raise TaskBoundaryError("deployment_database_reference_mismatch")


def check_plan_resources(resources, target):
    check_resources(resources, target)
    # The dedicated filesystem and kernel group are provisioned before approval.
    if any(getattr(resources, key) < getattr(target.capacity, key)
           for key in ("memory_mib", "cpu_millicores", "disk_bytes", "pids")):
        raise TaskBoundaryError("deployment_resources_below_target_limits")


def validate_preflight(context, plan_object):
    plan = plan_object.value
    row, target, observation, now = current_plan_target(context, plan)
    manifest = check_plan_inputs(context, plan, row, target, observation, now)
    check_plan_references(plan.configuration.configuration, observation)
    check_plan_resources(plan.configuration.resources, target)
    return manifest, now


def approve_plan(context, plan_id, request):
    if context.actor.principal.kind != "human" or not isinstance(context.actor, AuthenticatedActor):
        raise TaskBoundaryError("deployment_approval_requires_human", status_code=403)
    plan = read_object(context.uow.connection, context.project_id, "plan", plan_id)
    if request.plan_digest != plan.digest:
        raise TaskBoundaryError("deployment_approval_digest_mismatch", status_code=422)
    manifest, now = validate_preflight(context, plan)
    if request.expires_at is None:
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
        deployment_approvals.c.plan_id == plan_id))
    if exists is not None:
        previous = read_object(context.uow.connection, context.project_id, "approval", plan_id)
        if request.expires_at is not None and previous.value.expires_at != expires_at:
            raise TaskBoundaryError("deployment_approval_immutable")
        return previous
    check_target_archive(manifest)
    check_target_installation(plan.value.binding.installation_id)
    if not context.delivery_checks:
        raise TaskBoundaryError("deployment_readiness_required")
    for check in context.delivery_checks:
        if not check.passed:
            raise TaskBoundaryError(check.code)
    if context.enqueue_deployment is None:
        raise TaskBoundaryError("deployment_handoff_unavailable")
    value = DeploymentApproval(approval_id="approval-" + plan.digest[7:], plan_id=plan_id,
        plan_digest=plan.digest, binding_id=plan.value.binding.binding_id,
        config_revision_id=plan.value.configuration.configuration.config_revision_id,
        approver_user_id=context.actor.principal.subject_id,
        authorization_revision=context.authorization.envelope.permission_revision,
        policy_revision=context.authorization.envelope.policy_revision, approved_at=now,
        expires_at=expires_at, operation_id="deployment-" + plan.digest[7:])
    result = write_object(context, "approval", plan_id, value)
    context.enqueue_deployment(context.uow, operation_id=value.operation_id, command_id=context.envelope.command_id,
        business_id=plan_id, advance_revision=1, request_digest=context.envelope.request_digest)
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
    return DeploymentPreflight(plan_id=plan_id, operation_id=approval.operation_id,
        plan_digest=plan.digest, checked_at=now)


def check_approval_current(context, plan, approval, now):
    """Also used after execution registration; do not re-require the initial state."""
    if approval.plan_digest != plan.digest or now >= plan.value.start_before:
        raise TaskBoundaryError("deployment_plan_expired_or_changed")
    if not approval.approved_at <= now < approval.expires_at:
        raise TaskBoundaryError("deployment_approval_expired")
    # An operator's access cannot replace the original human approver's current access.
    row = context.uow.connection.execute(select(deployment_approvals.c.command_id).where(
        deployment_approvals.c.plan_id == plan.object_id)).one()
    actor = actor_for_command(context.uow, row.command_id)
    decision = authorize_current(context.uow, actor, AuthoritativeResource(
        context.project_id, "project", context.project_id), "deployment.approve")
    if (decision.envelope.policy_revision != approval.policy_revision
            or decision.envelope.permission_revision != approval.authorization_revision
            or not ghcr_authorized(plan.value.ghcr_approval)):
        raise TaskBoundaryError("deployment_policy_changed")
    session = context.uow.connection.execute(select(device_sessions).where(
        device_sessions.c.session_id == actor.audit_session_id,
    )).mappings().one_or_none()
    if (session is None or session["user_id"] != approval.approver_user_id or session["revoked_at"] is not None
            or not session["issued_at"] <= now < session["expires_at"]):
        raise TaskBoundaryError("deployment_approval_credential_not_current")


def begin_deployment(context, plan_id, digest):
    """Internal P1.4-02 handoff: call under target execution ownership before effects.

    An active unknown operation is never cleared here. Retrying its own claim
    cannot allocate another desired revision. This function grants no step permit.
    """
    connection = context.uow.connection
    approval = read_object(connection, context.project_id, "approval", plan_id).value
    plan = read_object(connection, context.project_id, "plan", plan_id)
    row, _ = lock_binding(connection, context.project_id, plan.value.binding.binding_id)
    require_open_operation(connection, approval.operation_id)
    existing = connection.execute(select(environment_revisions).where(
        environment_revisions.c.operation_id == approval.operation_id)).mappings().one_or_none()
    if existing is not None:
        if (plan.digest != digest or existing["plan_id"] != plan_id
                or row["active_operation_id"] != approval.operation_id):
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
    ).values(environment_revision=revision, active_operation_id=approval.operation_id,
        release_id=plan.value.release_id, config_revision_id=approval.config_revision_id))
    if changed.rowcount != 1:
        raise TaskBoundaryError("replan_required")
    connection.execute(insert(environment_revisions).values(binding_id=plan.value.binding.binding_id,
        environment_revision=revision, plan_id=plan_id, operation_id=approval.operation_id))
    append_event(connection, command_id=context.envelope.command_id, project_id=context.project_id,
        aggregate_kind="deployment", aggregate_id=approval.operation_id, aggregate_version=revision,
        event_type="deployment.execution_registered", schema_version="p1-deployment-event-r1",
        payload=DeploymentRegisteredEvent(plan_id=plan_id, plan_digest=digest, environment_revision=revision))
    return revision
