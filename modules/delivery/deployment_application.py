"""One UoW for current access, command identity, immutable delivery data and enqueue."""

from dataclasses import dataclass
from datetime import timedelta
from uuid import uuid4

from sqlalchemy import func, select

from database.commands import lock_and_get, save_result
from database.readiness import assert_schema_ready
from database.uow import UnitOfWork
from modules.collaboration.errors import TaskBoundaryError
from modules.delivery.closeout_application import close_deployment
from modules.delivery.compose import ComposeParseError
from modules.delivery.deployment_control import approve_plan, approved_preflight
from modules.delivery.deployment_planning import create_plan
from modules.delivery.deployment_store import lock_binding, read_object
from modules.delivery.deployment_tables import (
    delivery_targets, deployment_approvals, deployment_closeouts, deployment_plans, environment_bindings,
    releases, target_observations,
)
from modules.delivery.environment_commands import create_config, create_environment
from modules.delivery.release_commands import create_release
from modules.delivery.remote_tables import remote_closeouts
from modules.identity.actors import AuthenticatedActor, AuthoritativeResource, validate_actor
from modules.identity.authorization import authorize_current
from modules.identity.locking import lock_current_subject
from modules.sync.events import append_event
from modules.sync.tables import event_log
from packages.contracts.p0.identity_contracts import CommandEnvelope, CommandIntent, request_digest
from packages.contracts.p1.delivery_records import (
    DeliveryObjectListView, DeploymentListView, DeploymentView, EnvironmentBinding, EnvironmentListView,
    EnvironmentView, TargetRegistration,
)
from packages.contracts.p1.remote_bootstrap import TargetListItemView, TargetListView
from packages.contracts.p1.delivery_requests import (
    ApproveDeploymentPlanRequest, CloseDeploymentRequest, CreateDeploymentPlanRequest, CreateEnvironmentConfigRequest,
    CreateEnvironmentRequest, CreateReleaseRequest, DeliveryCommandBody, DeliveryCommandResult, DeliveryHttpResult,
)


@dataclass
class DeliveryContext:
    uow: UnitOfWork
    actor: object
    project_id: str
    authorization: object
    envelope: CommandEnvelope | None = None
    enqueue_deployment: object = None


def delivery_context(uow, actor, project_id, action, *, additional_user_ids=()):
    validate_actor(actor)
    if additional_user_ids:
        lock_current_subject(uow, actor, additional_user_ids=additional_user_ids)
    decision = authorize_current(uow, actor, AuthoritativeResource(project_id, "project", project_id), action)
    assert_schema_ready(uow.connection)
    return DeliveryContext(uow, actor, project_id, decision)


_REQUESTS = {
    CreateReleaseRequest: ("p1-release-create-r1", create_release),
    CreateEnvironmentRequest: ("p1-environment-create-r1", create_environment),
    CreateEnvironmentConfigRequest: ("p1-environment-config-create-r1", create_config),
    CreateDeploymentPlanRequest: ("p1-deployment-plan-create-r1", create_plan),
    ApproveDeploymentPlanRequest: ("p1-deployment-approve-r1", approve_plan),
    CloseDeploymentRequest: ("p1-deployment-closeout-r1", close_deployment),
}


def execute_delivery(uow, actor, project_id, request, *, idempotency_key, target_id=None, enqueue_deployment=None):
    if type(request) not in _REQUESTS:
        raise TaskBoundaryError("delivery_request_invalid", status_code=422)
    approving = isinstance(request, ApproveDeploymentPlanRequest)
    closing = isinstance(request, CloseDeploymentRequest)
    context = delivery_context(uow, actor, project_id, "deployment.approve" if approving or closing else "project.manage")
    if closing and not isinstance(actor, AuthenticatedActor):
        raise TaskBoundaryError("deployment_closeout_requires_human", status_code=403)
    return _execute_delivery(context, request, idempotency_key=idempotency_key, target_id=target_id,
        enqueue_deployment=enqueue_deployment)


def _execute_archive_closeout(uow, actor, operation_id, request, *, idempotency_key):
    from database.archive_maintenance import assert_archive_maintenance

    if type(request) is not CloseDeploymentRequest:
        raise TaskBoundaryError("archive_maintenance_scope_invalid", status_code=403)
    scope = assert_archive_maintenance(uow.connection, operation_id)
    if not isinstance(actor, AuthenticatedActor):
        raise TaskBoundaryError("deployment_closeout_requires_human", status_code=403)
    validate_actor(actor)
    decision = authorize_current(uow, actor, AuthoritativeResource(scope.project_id, "project", scope.project_id),
        "deployment.approve")
    plan = read_object(uow.connection, scope.project_id, "plan", scope.plan_id)
    approval = read_object(uow.connection, scope.project_id, "approval", scope.plan_id).value
    if (approval.operation_id != scope.operation_id or approval.plan_id != scope.plan_id
            or plan.value.binding.binding_id != scope.binding_id):
        raise TaskBoundaryError("archive_maintenance_scope_invalid", status_code=403)
    context = DeliveryContext(uow, actor, scope.project_id, decision)
    return _execute_delivery(context, request, idempotency_key=idempotency_key, target_id=scope.plan_id)


def _execute_delivery(context, request, *, idempotency_key, target_id=None, enqueue_deployment=None):
    uow, actor, project_id = context.uow, context.actor, context.project_id
    schema, apply = _REQUESTS[type(request)]
    approving = isinstance(request, ApproveDeploymentPlanRequest)
    closing = isinstance(request, CloseDeploymentRequest)
    resource = AuthoritativeResource(project_id, "project", project_id)
    intent = CommandIntent(request_schema_revision=schema, caller=actor.principal,
        scope=resource.scope, target=resource.target_scope, action=context.authorization.envelope.action,
        expected_resource_revision=0)
    context.envelope = CommandEnvelope(**intent.model_dump(), command_id=uuid4().hex, idempotency_key=idempotency_key,
        request_digest=request_digest(intent, DeliveryCommandBody(target_id=target_id, request=request.model_dump(mode="json"))))
    context.enqueue_deployment = enqueue_deployment
    existing = lock_and_get(uow.connection, context.envelope)
    if existing is not None:
        return DeliveryHttpResult(status_code=existing.status_code, body=DeliveryCommandResult.model_validate(existing.result))
    try:
        with uow.connection.begin_nested():
            value = apply(context, request) if target_id is None else apply(context, target_id, request)
            operation_id = value.value.operation_id if approving or closing else None
            result = DeliveryCommandResult(command_id=context.envelope.command_id, project_id=project_id,
                outcome="closed" if closing else "approved" if approving else "created",
                code="deployment_closed_retained" if closing else "deployment_approved" if approving else "delivery_object_created",
                object_id=value.object_id, digest=value.digest, operation_id=operation_id)
            event_id = "delivery-closeout-" + value.digest[7:] if closing else None
            if not closing or uow.connection.scalar(select(event_log.c.event_id).where(event_log.c.event_id == event_id)) is None:
                append_event(uow.connection, command_id=context.envelope.command_id, project_id=project_id,
                    aggregate_kind="delivery", aggregate_id=value.object_id, aggregate_version=1,
                    event_type="delivery." + result.outcome, schema_version="p1-delivery-event-r1", payload=result,
                    event_id=event_id)
            status = 200 if approving or closing else 201
    except ComposeParseError:
        result = DeliveryCommandResult(command_id=context.envelope.command_id, project_id=project_id,
            outcome="rejected", code="deployment_configuration_invalid")
        status = 422
    except TaskBoundaryError as error:
        if error.status_code not in {409, 422}:
            raise
        result = DeliveryCommandResult(command_id=context.envelope.command_id, project_id=project_id,
            outcome="rejected", code=error.code)
        status = error.status_code
    save_result(uow.connection, context.envelope, result, status_code=status, authorization=context.authorization.envelope)
    return DeliveryHttpResult(status_code=status, body=result)


def project_deployment_status(connection, project_id, plan_value, binding_row, approval):
    status = "approval_pending" if approval is None else "awaiting_remote_agent"
    if approval is not None and binding_row is not None and binding_row["active_operation_id"] == approval.operation_id:
        status = "execution_registered"
    if approval is not None:
        closed = connection.scalar(select(deployment_closeouts.c.operation_id).where(
            deployment_closeouts.c.operation_id == approval.operation_id,
            deployment_closeouts.c.project_id == project_id))
        receipt = connection.scalar(select(remote_closeouts.c.id).where(
            remote_closeouts.c.id == approval.operation_id))
        if closed is not None:
            status = "closed_retained"
        elif receipt is not None:
            status = "closeout_pending"
        else:
            from modules.delivery.remote_store import step_results

            results = step_results(connection, approval.operation_id)
            if any(value.status == "unknown" for value in results.values()):
                status = "needs_reconciliation"
            elif any(value.status == "failed_known" for value in results.values()):
                status = "failed_known"
            elif all(step.step_id in results and results[step.step_id].status == "succeeded" for step in plan_value.steps):
                status = "succeeded"
    return status


class DeliveryApplication:
    def __init__(self, engine, control_engine, *, enqueue_deployment):
        self.engine, self.control_engine, self.enqueue_deployment = engine, control_engine, enqueue_deployment

    def command(self, actor, project_id, request, *, idempotency_key, target_id=None):
        engine = self.control_engine if isinstance(request, CloseDeploymentRequest) else self.engine
        with UnitOfWork(engine) as uow:
            return execute_delivery(uow, actor, project_id, request, idempotency_key=idempotency_key,
                target_id=target_id, enqueue_deployment=self.enqueue_deployment)

    def query(self, actor, project_id, kind, object_id):
        with UnitOfWork(self.control_engine) as uow:
            delivery_context(uow, actor, project_id, "resource.read")
            if kind == "environment":
                row, value = lock_binding(uow.connection, project_id, object_id)
                from modules.delivery.release_recipe import delivery_digest
                from modules.delivery.target_facts import latest_observation

                observation = latest_observation(uow.connection, value)
                now = uow.connection.scalar(select(func.clock_timestamp()))
                state = "missing"
                if observation is not None:
                    state = "current" if observation.observed_at <= now < observation.observed_at + timedelta(seconds=60) else "stale"
                    if not observation.reconciled:
                        state = "unknown"
                return EnvironmentView(object_id=object_id, digest=delivery_digest(value), value=value,
                    environment_revision=row["environment_revision"], config_revision=row["config_revision"],
                    active_operation_id=row["active_operation_id"], observation=observation,
                    observation_state_digest=delivery_digest(observation.state) if observation else None,
                    observation_status=state)
            return read_object(uow.connection, project_id, kind, object_id)

    def deployment(self, actor, project_id, plan_id):
        with UnitOfWork(self.control_engine) as uow:
            delivery_context(uow, actor, project_id, "resource.read")
            plan = read_object(uow.connection, project_id, "plan", plan_id)
            row, _ = lock_binding(uow.connection, project_id, plan.value.binding.binding_id)
            exists = uow.connection.scalar(select(deployment_approvals.c.plan_id).where(deployment_approvals.c.plan_id == plan_id))
            approval = None if exists is None else read_object(uow.connection, project_id, "approval", plan_id).value
            status = project_deployment_status(uow.connection, project_id, plan.value, row, approval)
            return DeploymentView(plan=plan, approval=approval, operation_id=approval.operation_id if approval else None,
                status=status, environment_revision=row["environment_revision"])

    def preflight(self, actor, project_id, plan_id, request):
        with UnitOfWork(self.control_engine) as uow:
            # Read locking metadata only; expose no object before current access.
            owner = uow.connection.scalar(select(deployment_approvals.c.value_json["approver_user_id"].astext).where(
                deployment_approvals.c.plan_id == plan_id, deployment_approvals.c.project_id == project_id))
            context = delivery_context(uow, actor, project_id, "deployment.approve",
                additional_user_ids=(owner,) if owner else ())
            return approved_preflight(context, plan_id, request.plan_digest)

    def list_targets(self, actor, project_id: str) -> TargetListView:
        with UnitOfWork(self.control_engine) as uow:
            delivery_context(uow, actor, project_id, "resource.read")
            now = uow.connection.scalar(select(func.clock_timestamp()))
            target_rows = uow.connection.execute(
                select(delivery_targets)
                .where(delivery_targets.c.project_id == project_id)
                .order_by(delivery_targets.c.target_id.asc())
                .limit(128)
            ).mappings().all()
            binding_rows = uow.connection.execute(
                select(environment_bindings)
                .where(environment_bindings.c.project_id == project_id)
            ).mappings().all()
            bindings_by_target: dict[tuple[str, str], list[dict]] = {}
            for row in binding_rows:
                val = EnvironmentBinding.model_validate(row["value_json"])
                bindings_by_target.setdefault((val.target_id, val.installation_id), []).append(dict(row))

            items: list[TargetListItemView] = []
            for row in target_rows:
                reg = TargetRegistration.model_validate(row["registration_json"])
                matched = bindings_by_target.get((reg.target_id, reg.installation_id), [])
                binding_ids = [b["binding_id"] for b in matched]
                active_ops = sum(1 for b in matched if b["active_operation_id"] is not None)
                last_obs = None
                if binding_ids:
                    last_obs = uow.connection.scalar(
                        select(func.max(target_observations.c.observed_at))
                        .where(target_observations.c.binding_id.in_(binding_ids))
                    )
                if last_obs is None:
                    hb = "never_observed"
                elif last_obs <= now < last_obs + timedelta(seconds=60):
                    hb = "online"
                else:
                    hb = "stale"
                items.append(TargetListItemView(
                    target_id=reg.target_id,
                    installation_id=reg.installation_id,
                    executor_instance=reg.executor_instance,
                    generation=reg.generation,
                    platform=reg.platform,
                    docker_identity_kind=reg.docker_identity_kind,
                    supported_steps=reg.supported_steps,
                    capacity=reg.capacity,
                    binding_count=len(matched),
                    active_operation_count=active_ops,
                    heartbeat_status=hb,
                    last_observed_at=last_obs,
                ))
            return TargetListView(items=tuple(items))

    def list_releases(self, actor, project_id: str) -> DeliveryObjectListView:
        with UnitOfWork(self.control_engine) as uow:
            delivery_context(uow, actor, project_id, "resource.read")
            ids = uow.connection.execute(
                select(releases.c.release_id)
                .where(releases.c.project_id == project_id)
                .order_by(releases.c.created_at.desc(), releases.c.release_id.desc())
                .limit(128)
            ).scalars().all()
            return DeliveryObjectListView(items=tuple(
                read_object(uow.connection, project_id, "release", item_id) for item_id in ids
            ))

    def list_environments(self, actor, project_id: str) -> EnvironmentListView:
        from modules.delivery.release_recipe import delivery_digest
        from modules.delivery.target_facts import latest_observation

        with UnitOfWork(self.control_engine) as uow:
            delivery_context(uow, actor, project_id, "resource.read")
            rows = uow.connection.execute(
                select(environment_bindings)
                .where(environment_bindings.c.project_id == project_id)
                .order_by(environment_bindings.c.environment_id.asc())
                .limit(128)
            ).mappings().all()
            now = uow.connection.scalar(select(func.clock_timestamp()))
            items: list[EnvironmentView] = []
            for row in rows:
                value = EnvironmentBinding.model_validate(row["value_json"])
                observation = latest_observation(uow.connection, value)
                state = "missing"
                if observation is not None:
                    state = "current" if observation.observed_at <= now < observation.observed_at + timedelta(seconds=60) else "stale"
                    if not observation.reconciled:
                        state = "unknown"
                items.append(EnvironmentView(
                    object_id=row["binding_id"], digest=delivery_digest(value), value=value,
                    environment_revision=row["environment_revision"], config_revision=row["config_revision"],
                    active_operation_id=row["active_operation_id"], observation=observation,
                    observation_state_digest=delivery_digest(observation.state) if observation else None,
                    observation_status=state,
                ))
            return EnvironmentListView(items=tuple(items))

    def list_deployments(self, actor, project_id: str) -> DeploymentListView:
        with UnitOfWork(self.control_engine) as uow:
            delivery_context(uow, actor, project_id, "resource.read")
            plan_ids = uow.connection.execute(
                select(deployment_plans.c.plan_id)
                .where(deployment_plans.c.project_id == project_id)
                .order_by(deployment_plans.c.created_at.desc(), deployment_plans.c.plan_id.desc())
                .limit(128)
            ).scalars().all()
            items: list[DeploymentView] = []
            for plan_id in plan_ids:
                plan = read_object(uow.connection, project_id, "plan", plan_id)
                row, _ = lock_binding(uow.connection, project_id, plan.value.binding.binding_id)
                exists = uow.connection.scalar(select(deployment_approvals.c.plan_id).where(
                    deployment_approvals.c.plan_id == plan_id
                ))
                approval = None if exists is None else read_object(uow.connection, project_id, "approval", plan_id).value
                status = project_deployment_status(uow.connection, project_id, plan.value, row, approval)
                items.append(DeploymentView(
                    plan=plan, approval=approval,
                    operation_id=approval.operation_id if approval else None,
                    status=status, environment_revision=row["environment_revision"],
                ))
            return DeploymentListView(items=tuple(items))
