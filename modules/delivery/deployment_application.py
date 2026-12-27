"""在单个工作单元内完成权限校验、命令幂等、不可变交付记录写入与入队。"""

from dataclasses import dataclass, field
from datetime import timedelta
from uuid import uuid4

from sqlalchemy import func, select, update

from database.commands import lock_and_get, save_result
from database.json_access import json_text
from database.readiness import assert_schema_ready
from database.uow import UnitOfWork
from modules.collaboration.errors import TaskBoundaryError
from modules.delivery.autopilot import enqueue_autopilot, make_bounded_dedupe_key
from modules.delivery.closeout_application import close_deployment
from modules.delivery.compose import ComposeParseError
from modules.delivery.deployment_control import approve_plan, approved_preflight
from modules.delivery.deployment_planning import create_plan
from modules.delivery.deployment_prepare import (
    adopted_binding_config, deployment_resources, live_binding_config,
    prepare_deployment as prepare_deployment_plan, preview_environment_config,
)
from modules.delivery.deployment_queries import (
    deployment_view, deployment_views, list_release_views, project_deployment_status, release_view,
)
from modules.delivery.deployment_readiness import inspect_delivery, pending_manifest, review_readiness
from modules.delivery.deployment_store import approval_operation_id, lock_binding, read_object
from modules.delivery.deployment_tables import (
    delivery_targets, deployment_approvals, deployment_plans, environment_bindings,
    target_observations,
)
from modules.delivery.environment_commands import create_config, create_environment
from modules.delivery.environment_state import resolve_environment_runtime
from modules.delivery.preauthorization import current_authorization
from modules.delivery.environment_secrets import (
    create_environment_config_file, create_environment_secret,
    create_registry_credential, list_environment_config_files, list_environment_secrets,
    list_registry_credentials, revoke_environment_secret, revoke_registry_credential,
)
from modules.releases.validation_recipe import delivery_digest
from modules.delivery.remote_capacity import target_capacity
from modules.delivery.ssh_tunnel import read_tunnel_endpoint
from modules.delivery.target_facts import binding_stop_confirmed, current_executor_observation, latest_observation, read_target
from modules.delivery.waking import WakeRequest, run_post_commit_wakes
from modules.identity.actors import AuthenticatedActor, AuthoritativeResource, actor_for_command, validate_actor
from modules.identity.authorization import authorize_current
from modules.identity.errors import IdentityError
from modules.identity.locking import lock_current_subject
from modules.projects.tables import project_deliveries
from modules.sync.events import append_event
from modules.sync.tables import event_log
from packages.contracts.deployments.prepare import EnvironmentConfigPreview
from packages.contracts.deployments.readiness import DeploymentCheck, DeploymentReadiness
from packages.contracts.deployments.records import (
    DeploymentListView,
    DeploymentView,
    EnvironmentBinding,
    EnvironmentListView,
    EnvironmentView,
    ProbeCoverage,
    ReleaseListView,
    TargetRegistration,
)
from packages.contracts.deployments.requests import (
    ApproveDeploymentPlanRequest,
    CloseDeploymentRequest,
    CreateDeploymentPlanRequest,
    CreateEnvironmentConfigRequest,
    CreateEnvironmentRequest,
    CreateReleaseRequest,
    DeliveryCommandBody,
    DeliveryCommandResult,
    DeliveryHttpResult,
)
from packages.contracts.identity.auth import CommandEnvelope, CommandIntent, request_digest
from packages.contracts.nodes.remote_bootstrap import TargetListItemView, TargetListView
from packages.contracts.releases.registry import (
    CreateRegistryCredentialRequest,
    RegistryCredentialListView,
    RegistryCredentialView,
)


@dataclass
class DeliveryContext:
    uow: UnitOfWork
    actor: object
    project_id: str
    authorization: object
    envelope: CommandEnvelope | None = None
    enqueue_deployment: object = None
    delivery_checks: tuple[DeploymentCheck, ...] = ()
    preauthorization_revision: int | None = None
    autopilot_client: object = None
    delivery_id: str | None = None
    post_save_callbacks: list = field(default_factory=list)
    post_commit_wakes: list[WakeRequest] = field(default_factory=list)


def delivery_context(uow, actor, project_id, action, *, additional_user_ids=()):
    validate_actor(actor)
    if additional_user_ids:
        lock_current_subject(uow, actor, additional_user_ids=additional_user_ids)
    decision = authorize_current(uow, actor, AuthoritativeResource(project_id, "project", project_id), action)
    assert_schema_ready(uow.connection)
    return DeliveryContext(uow, actor, project_id, decision)


DELIVERY_EVENT_SCHEMA = "delivery-event-r1"

def _create_plan_record(context, binding_id, request):
    if request.delivery_id is not None:
        exists = context.uow.connection.scalar(
            select(project_deliveries.c.delivery_id).where(
                project_deliveries.c.project_id == context.project_id,
                project_deliveries.c.delivery_id == request.delivery_id,
            )
        )
        if exists is None:
            raise TaskBoundaryError("delivery_not_found", status_code=404)
    return create_plan(context, binding_id, request)


_REQUESTS = {
    CreateEnvironmentRequest: ("environment-create-r1", create_environment),
    CreateEnvironmentConfigRequest: ("environment-config-create-r1", create_config),
    CreateDeploymentPlanRequest: ("deployment-plan-create-r1", _create_plan_record),
    ApproveDeploymentPlanRequest: ("deployment-approve-r1", approve_plan),
    CloseDeploymentRequest: ("deployment-closeout-r1", close_deployment),
}


def execute_delivery(uow, actor, project_id, request, *, idempotency_key, target_id=None, enqueue_deployment=None,
                     delivery_checks=(), autopilot_client=None, post_commit_wakes=None):
    if isinstance(request, CreateReleaseRequest):
        from modules.releases.commands import create_release
        from modules.releases.requests import enqueue_delivery_advance_in_uow

        def _enqueue_prepare(
            inner_uow,
            *,
            project_id: str,
            release_id: str,
            delivery_id: str | None,
            source_command_id: str,
            permission_revision: int,
        ):
            if autopilot_client is None:
                return None
            subject_kind = "delivery" if delivery_id is not None else "release"
            subject_id = delivery_id if delivery_id is not None else release_id
            dedupe_target = delivery_id or release_id
            return enqueue_delivery_advance_in_uow(
                inner_uow,
                autopilot_client,
                project_id=project_id,
                delivery_id=dedupe_target,
                source_command_id=source_command_id,
                permission_revision=permission_revision,
                action="release.prepare_deployments",
                dedupe_key=make_bounded_dedupe_key("auto-prepare-deployments", dedupe_target),
                subject_kind=subject_kind,
                subject_id=subject_id,
                trigger_kind="release_created",
                related_object_kind="release",
                related_object_id=release_id,
            )

        return create_release(
            uow,
            actor,
            project_id,
            request,
            idempotency_key=idempotency_key,
            enqueue_prepare=_enqueue_prepare if autopilot_client is not None else None,
        )
    if type(request) not in _REQUESTS:
        raise TaskBoundaryError("delivery_request_invalid", status_code=422)
    approving = isinstance(request, ApproveDeploymentPlanRequest)
    closing = isinstance(request, CloseDeploymentRequest)
    context = delivery_context(uow, actor, project_id, "deployment.approve" if approving or closing else "project.manage")
    context.delivery_checks = delivery_checks
    if closing and not isinstance(actor, AuthenticatedActor):
        raise TaskBoundaryError("deployment_closeout_requires_human", status_code=403)
    return _execute_delivery(context, request, idempotency_key=idempotency_key, target_id=target_id,
        enqueue_deployment=enqueue_deployment, autopilot_client=autopilot_client,
        post_commit_wakes=post_commit_wakes)


def _delivery_replay(context, request, idempotency_key, target_id):
    uow, actor, project_id = context.uow, context.actor, context.project_id
    schema, _ = _REQUESTS[type(request)]
    resource = AuthoritativeResource(project_id, "project", project_id)
    intent = CommandIntent(request_schema_revision=schema, caller=actor.principal,
        scope=resource.scope, target=resource.target_scope, action=context.authorization.envelope.action,
        expected_resource_revision=0)
    context.envelope = CommandEnvelope(**intent.model_dump(), command_id=uuid4().hex, idempotency_key=idempotency_key,
        request_digest=request_digest(intent, DeliveryCommandBody(target_id=target_id, request=request.model_dump(mode="json"))))
    existing = lock_and_get(uow.connection, context.envelope)
    if existing is not None:
        return DeliveryHttpResult(status_code=existing.status_code, body=DeliveryCommandResult.model_validate(existing.result))


def _execute_delivery(context, request, *, idempotency_key, target_id=None, enqueue_deployment=None,
                      autopilot_client=None, post_commit_wakes=None):
    if previous := _delivery_replay(context, request, idempotency_key, target_id):
        return previous
    uow, project_id = context.uow, context.project_id
    _, apply = _REQUESTS[type(request)]
    approving = isinstance(request, ApproveDeploymentPlanRequest)
    closing = isinstance(request, CloseDeploymentRequest)
    context.enqueue_deployment = enqueue_deployment
    context.autopilot_client = autopilot_client
    context.post_save_callbacks.clear()
    context.post_commit_wakes.clear()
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
                    event_type="delivery." + result.outcome, schema_version=DELIVERY_EVENT_SCHEMA, payload=result,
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
    if status in {200, 201}:
        for callback in context.post_save_callbacks:
            callback()
        if post_commit_wakes is not None and context.post_commit_wakes:
            post_commit_wakes.extend(context.post_commit_wakes)
    return DeliveryHttpResult(status_code=status, body=result)


def _summarize_probe_bucket(entries, sources: frozenset[str]) -> str:
    coverages = [entry.coverage for entry in entries if entry.source in sources]
    if not coverages or all(item == "missing" for item in coverages):
        return "missing"
    if any(item == "stale" for item in coverages):
        return "stale"
    return "current"


def _environment_view(connection, row, binding, now) -> EnvironmentView:
    from modules.operations.monitoring_activation import latest_monitoring_observation
    from modules.operations.sampling import probe_entries

    runtime = resolve_environment_runtime(connection, binding.project_id, row, now)
    monitoring_observation = latest_monitoring_observation(connection, binding.binding_id)
    observation = (
        None
        if runtime.observation_status == "executor_takeover_pending"
        else latest_observation(connection, binding, current_only=True)
    )
    reported_recently = bool(
        observation is not None
        and runtime.observation_status == "current"
        and observation.observed_at <= now < observation.observed_at + timedelta(seconds=60)
    )
    state = runtime.observation_status
    entries = probe_entries(connection, binding, now)
    config = (
        adopted_binding_config(
            connection,
            binding.project_id,
            binding.binding_id,
            int(row["config_revision"]),
            config_revision_id=row["adopted_config_revision_id"],
        )
        or live_binding_config(
            connection,
            binding.project_id,
            runtime.effective_config_revision_id or row["confirmed_config_revision_id"],
        )
    )
    target = read_target(connection, binding.project_id, binding.target_id, binding.installation_id)
    try:
        _, available = target_capacity(connection, target, exclude_binding_id=binding.binding_id)
    except TaskBoundaryError:
        available = None
    return EnvironmentView(
        object_id=row["binding_id"], digest=delivery_digest(binding), value=binding,
        resources=deployment_resources(connection, binding.project_id, config), available_capacity=available,
        environment_revision=row["environment_revision"], config_revision=row["config_revision"],
        active_operation_id=row["active_operation_id"],
        active_delivery_id=runtime.active_delivery_id,
        confirmed_delivery_id=runtime.confirmed_delivery_id,
        observation=observation,
        observation_state_digest=delivery_digest(observation.state) if observation else None,
        observation_status=state, reported_recently=reported_recently,
        probe_coverage=ProbeCoverage(
            containers=state,
            internal_http=_summarize_probe_bucket(entries, frozenset({"internal_http", "internal_tcp"})),
            external_http=_summarize_probe_bucket(entries, frozenset({"external_http", "external_tcp"})),
        ),
        runtime=runtime,
        monitoring_observation=monitoring_observation,
    )


def approve_prepared_plan(runtime, prepared):
    """只由 Worker 为已通过预检的具体计划调用，沿用逐次审批的事务与队列。"""
    from modules.workflow.engineering_enqueuers import engineering_enqueuer

    with UnitOfWork(runtime.engine) as uow:
        grant = current_authorization(uow.connection, prepared.project_id, prepared.binding_id)
        if grant.scope is None or grant.scope.expires_at <= uow.connection.scalar(select(func.clock_timestamp())):
            return None
        try:
            actor = actor_for_command(uow, grant.command_id)
            context = delivery_context(uow, actor, prepared.project_id, "deployment.approve")
            authorize_current(uow, actor, AuthoritativeResource(
                prepared.project_id, "project", prepared.project_id,
            ), "project.manage")
        except IdentityError:
            # 授权人失去权限后，这个环境的计划仍可由其他审批人处理。
            return None
        context.preauthorization_revision = grant.revision
        context.delivery_checks = prepared.readiness.checks
        context.delivery_id = prepared.delivery_id
        return _execute_delivery(
            context,
            ApproveDeploymentPlanRequest(plan_digest=prepared.plan_digest, delivery_id=prepared.delivery_id),
            idempotency_key=f"auto-approve-{prepared.plan_digest[7:]}-{grant.revision}",
            target_id=prepared.plan_id, enqueue_deployment=engineering_enqueuer(runtime.client, "deployment"),
        )


class DeliveryApplication:
    def __init__(self, engine, control_engine, *, enqueue_deployment, autopilot_client=None):
        self.engine, self.control_engine = engine, control_engine
        self.enqueue_deployment = enqueue_deployment
        self.autopilot_client = autopilot_client

    def command(self, actor, project_id, request, *, idempotency_key, target_id=None):
        engine = self.control_engine if isinstance(request, CloseDeploymentRequest) else self.engine
        checks = ()
        if isinstance(request, ApproveDeploymentPlanRequest):
            with UnitOfWork(engine) as uow:
                context = delivery_context(uow, actor, project_id, "deployment.approve")
                if previous := _delivery_replay(context, request, idempotency_key, target_id):
                    return previous
                plan, manifest = pending_manifest(context, target_id)
            if manifest is not None and request.plan_digest == plan.digest:
                checks = inspect_delivery(
                    manifest,
                    plan.value.registry_sources,
                    artifact_routes=plan.value.artifact_routes,
                    target_platform=plan.value.platform,
                )
        # 在完成文件与网络检查后，重新在事务内校验权限、命令幂等与节点最新状态。
        wakes: list[WakeRequest] = []
        with UnitOfWork(engine) as uow:
            result = execute_delivery(uow, actor, project_id, request, idempotency_key=idempotency_key,
                target_id=target_id, enqueue_deployment=self.enqueue_deployment, delivery_checks=checks,
                autopilot_client=self.autopilot_client, post_commit_wakes=wakes)
        run_post_commit_wakes(engine, wakes, client=self.autopilot_client)
        return result

    def prepare_deployment(self, actor, project_id, binding_id, request, *, idempotency_key):
        return prepare_deployment_plan(
            self.engine, self.control_engine, actor, project_id, binding_id, request,
            idempotency_key=idempotency_key,
        )

    def create_rollback_plan(self, actor, project_id, binding_id, request, *, idempotency_key):
        from modules.delivery.rollback import create_rollback_plan

        return create_rollback_plan(
            self, actor, project_id, binding_id, request, idempotency_key=idempotency_key,
        )

    def preview_config(
        self,
        actor,
        project_id: str,
        binding_id: str,
        release_id: str,
        *,
        delivery_id: str | None = None,
        config_revision_id: str | None = None,
    ) -> EnvironmentConfigPreview:
        with UnitOfWork(self.control_engine) as uow:
            delivery_context(uow, actor, project_id, "resource.read")
            return preview_environment_config(
                uow.connection,
                project_id,
                binding_id,
                release_id,
                delivery_id=delivery_id,
                config_revision_id=config_revision_id,
            )

    def create_secret(self, actor, project_id, binding_id, request):
        return create_environment_secret(self.engine, actor, project_id, binding_id, request)

    def list_secrets(self, actor, project_id, binding_id):
        return list_environment_secrets(self.control_engine, actor, project_id, binding_id)

    def revoke_secret(self, actor, project_id, binding_id, secret_version_id):
        return revoke_environment_secret(self.engine, actor, project_id, binding_id, secret_version_id)

    def create_config_file(self, actor, project_id, binding_id, request):
        return create_environment_config_file(self.engine, actor, project_id, binding_id, request)

    def list_config_files(self, actor, project_id, binding_id):
        return list_environment_config_files(self.control_engine, actor, project_id, binding_id)

    def create_registry_credential(
        self, actor, project_id: str, request: CreateRegistryCredentialRequest,
    ) -> RegistryCredentialView:
        with UnitOfWork(self.engine) as uow:
            delivery_context(uow, actor, project_id, "project.manage")
            return create_registry_credential(
                uow.connection,
                project_id=project_id,
                user_id=actor.principal.subject_id,
                request=request,
            )

    def list_registry_credentials(self, actor, project_id: str) -> RegistryCredentialListView:
        with UnitOfWork(self.control_engine) as uow:
            delivery_context(uow, actor, project_id, "resource.read")
            return list_registry_credentials(uow.connection, project_id=project_id)

    def revoke_registry_credential(
        self, actor, project_id: str, credential_id: str,
    ) -> RegistryCredentialView:
        with UnitOfWork(self.engine) as uow:
            delivery_context(uow, actor, project_id, "project.manage")
            return revoke_registry_credential(
                uow.connection,
                project_id=project_id,
                credential_id=credential_id,
            )

    def readiness(self, actor, project_id, plan_id) -> DeploymentReadiness:
        with UnitOfWork(self.control_engine) as uow:
            context = delivery_context(uow, actor, project_id, "deployment.approve")
            plan, manifest = pending_manifest(context, plan_id)
            if manifest is None:
                raise TaskBoundaryError("deployment_already_approved")
        checks = inspect_delivery(
            manifest,
            plan.value.registry_sources,
            artifact_routes=plan.value.artifact_routes,
            target_platform=plan.value.platform,
        )
        with UnitOfWork(self.control_engine) as uow:
            context = delivery_context(uow, actor, project_id, "deployment.approve")
            return review_readiness(context, plan, checks)

    def query(self, actor, project_id, kind, object_id):
        with UnitOfWork(self.control_engine) as uow:
            delivery_context(uow, actor, project_id, "resource.read")
            if kind == "environment":
                row, binding = lock_binding(uow.connection, project_id, object_id)
                now = uow.connection.scalar(select(func.clock_timestamp()))
                return _environment_view(uow.connection, row, binding, now)
            if kind == "release":
                return release_view(uow.connection, project_id, object_id)
            return read_object(uow.connection, project_id, kind, object_id)

    def deployment(self, actor, project_id, plan_id) -> DeploymentView:
        with UnitOfWork(self.control_engine) as uow:
            delivery_context(uow, actor, project_id, "resource.read")
            return deployment_view(uow.connection, project_id, plan_id)

    def deployment_by_operation(self, actor, project_id, operation_id) -> DeploymentView:
        with UnitOfWork(self.control_engine) as uow:
            delivery_context(uow, actor, project_id, "resource.read")
            plan_id = uow.connection.scalar(select(deployment_approvals.c.plan_id).where(
                deployment_approvals.c.project_id == project_id,
                approval_operation_id() == operation_id))
            if plan_id is None:
                raise TaskBoundaryError("deployment_operation_not_found", status_code=404)
            return deployment_view(uow.connection, project_id, plan_id)

    def preflight(self, actor, project_id, plan_id, request):
        with UnitOfWork(self.control_engine) as uow:
            owner = uow.connection.scalar(select(json_text(deployment_approvals.c.value_json, "approver_user_id")).where(
                deployment_approvals.c.plan_id == plan_id, deployment_approvals.c.project_id == project_id))
            context = delivery_context(uow, actor, project_id, "deployment.approve",
                additional_user_ids=(owner,) if owner else ())
            return approved_preflight(context, plan_id, request.plan_digest)

    def list_targets(self, actor, project_id: str) -> TargetListView:
        snapshots = []
        with UnitOfWork(self.control_engine) as uow:
            delivery_context(uow, actor, project_id, "resource.read")
            now = uow.connection.scalar(select(func.clock_timestamp()))
            target_rows = uow.connection.execute(
                select(delivery_targets)
                .where(delivery_targets.c.project_id == project_id)
                .order_by(delivery_targets.c.target_id.asc())
                .limit(128)
            ).mappings().all()
            observations = target_observations.c
            last_seen = (
                select(observations.binding_id, func.max(observations.observed_at).label("last_observed_at"))
                .join(delivery_targets, current_executor_observation(project_id))
                .group_by(observations.binding_id)
                .subquery()
            )
            binding_rows = uow.connection.execute(
                select(environment_bindings, binding_stop_confirmed().label("stopped"), last_seen.c.last_observed_at)
                .outerjoin(last_seen, last_seen.c.binding_id == environment_bindings.c.binding_id)
                .where(environment_bindings.c.project_id == project_id)
            ).mappings().all()
            bindings_by_target: dict[tuple[str, str], list[dict]] = {}
            for row in binding_rows:
                val = EnvironmentBinding.model_validate(row["value_json"])
                bindings_by_target.setdefault((val.target_id, val.installation_id), []).append(dict(row))

            for row in target_rows:
                reg = TargetRegistration.model_validate(row["registration_json"])
                matched = bindings_by_target.get((reg.target_id, reg.installation_id), [])
                active_ops = sum(1 for b in matched if b["active_operation_id"] is not None and not b["stopped"])
                last_obs = max((b["last_observed_at"] for b in matched if b["last_observed_at"]), default=None)
                if last_obs is None:
                    hb = "never_observed"
                elif last_obs <= now < last_obs + timedelta(seconds=60):
                    hb = "online"
                else:
                    hb = "stale"
                try:
                    allocated, available = target_capacity(uow.connection, reg)
                except TaskBoundaryError:
                    allocated = None
                    available = None
                snapshots.append((reg, allocated, available, len(matched), active_ops, hb, last_obs))

        items: list[TargetListItemView] = []
        for reg, allocated, available, binding_count, active_ops, hb, last_obs in snapshots:
            endpoint = read_tunnel_endpoint(project_id, reg.target_id, reg.installation_id)
            display_host = None
            ssh_port = None
            if endpoint is not None:
                host, port = endpoint
                display_host = (host if port == 22 else f"{host}:{port}")[:255]
                ssh_port = port
            items.append(TargetListItemView(
                target_id=reg.target_id,
                installation_id=reg.installation_id,
                physical_host_id=reg.physical_host_id,
                executor_instance=reg.executor_instance,
                generation=reg.generation,
                platform=reg.platform,
                docker_identity_kind=reg.docker_identity_kind,
                supported_steps=reg.supported_steps,
                capacity=reg.capacity,
                allocated_capacity=allocated,
                available_capacity=available,
                display_host=display_host,
                ssh_port=ssh_port,
                binding_count=binding_count,
                active_operation_count=active_ops,
                heartbeat_status=hb,
                last_observed_at=last_obs,
            ))
        return TargetListView(items=tuple(items))

    def list_releases(self, actor, project_id: str) -> ReleaseListView:
        with UnitOfWork(self.control_engine) as uow:
            delivery_context(uow, actor, project_id, "resource.read")
            return list_release_views(uow.connection, project_id)

    def list_environments(self, actor, project_id: str) -> EnvironmentListView:
        with UnitOfWork(self.control_engine) as uow:
            delivery_context(uow, actor, project_id, "resource.read")
            rows = uow.connection.execute(
                select(environment_bindings)
                .where(environment_bindings.c.project_id == project_id)
                .order_by(environment_bindings.c.environment_id.asc())
                .limit(128)
            ).mappings().all()
            now = uow.connection.scalar(select(func.clock_timestamp()))
            return EnvironmentListView(items=tuple(
                _environment_view(uow.connection, row, EnvironmentBinding.model_validate(row["value_json"]), now)
                for row in rows
            ))

    def list_deployments(self, actor, project_id: str) -> DeploymentListView:
        with UnitOfWork(self.control_engine) as uow:
            delivery_context(uow, actor, project_id, "resource.read")
            plan_ids = uow.connection.execute(
                select(deployment_plans.c.plan_id)
                .where(deployment_plans.c.project_id == project_id)
                .order_by(deployment_plans.c.created_at.desc(), deployment_plans.c.plan_id.desc())
                .limit(128)
            ).scalars().all()
            return DeploymentListView(items=deployment_views(uow.connection, project_id, plan_ids))
