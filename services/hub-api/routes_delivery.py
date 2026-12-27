"""Archive delivery commands/queries and controlled one-shot SSH target onboarding."""

from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse

from modules.delivery.cancel_application import cancel_deployment
from modules.delivery.emergency_application import approve_handback
from modules.delivery.emergency_store import query_maintenance
from modules.delivery.preauthorization import environment_authorization
from modules.delivery.rollback import create_rollback_plan
from modules.queries.application import QueryApplication
from packages.contracts.common.primitives import Identifier
from packages.contracts.deployments.cancellation import CancelDeploymentRequest, DeploymentCancellation
from packages.contracts.deployments.preauthorization import EnvironmentAuthorization, SetEnvironmentAuthorization
from packages.contracts.deployments.prepare import (
    EnvironmentConfigPreview,
    PrepareDeploymentRequest,
    PrepareDeploymentResult,
)
from packages.contracts.deployments.readiness import DeploymentReadiness
from packages.contracts.deployments.rollback import CreateRollbackPlanRequest, RollbackPlanResult
from packages.contracts.deployments.records import (
    DeliveryObject,
    DeploymentPreflight,
    DeploymentView,
    EnvironmentListView,
    EnvironmentView,
)
from packages.contracts.deployments.requests import (
    ApproveDeploymentPlanRequest,
    CheckDeploymentPlanRequest,
    CloseDeploymentRequest,
    CreateDeploymentPlanRequest,
    CreateDeploymentReworkRequest,
    CreateEnvironmentConfigRequest,
    CreateEnvironmentRequest,
    DeliveryCommandResult,
    DeploymentReworkResult,
)
from packages.contracts.deployments.secrets import (
    CreateEnvironmentConfigFileRequest,
    CreateEnvironmentSecretRequest,
    EnvironmentConfigFileListView,
    EnvironmentConfigFileView,
    EnvironmentSecretListView,
    EnvironmentSecretView,
)
from packages.contracts.maintenance.emergency import (
    ApproveEmergencyHandback,
    EmergencyDecision,
    EmergencyMaintenanceList,
    EmergencyMaintenanceView,
)
from packages.contracts.nodes.remote_bootstrap import (
    RemoteBootstrapRequest,
    RemoteBootstrapResult,
    RemoteReconcileExecutorRequest,
    RemoteReconcileExecutorResult,
    SshProbeRequest,
    SshProbeResult,
    TargetListView,
)
from packages.contracts.queries.delivery_progress import DeliveryProgress
from packages.contracts.queries.pages import DeliveryPage, DeploymentPlanPage
from packages.contracts.queries.sync import CursorToken
from packages.contracts.releases.registry import (
    CreateRegistryCredentialRequest,
    RegistryCredentialListView,
    RegistryCredentialView,
)
from .auth import get_runtime
from .requests import MAX_CONFIG_FILE_BODY_BYTES, MAX_SECRET_BODY_BYTES, strict_body
from .routes_resources import ControlActor, IdempotencyKey, NormalActor

router = APIRouter(prefix="/api/projects/{project_id}", tags=["delivery"])


def _queries(request: Request) -> QueryApplication:
    runtime = get_runtime(request)
    queries = getattr(runtime, "queries", None)
    return queries if queries is not None else QueryApplication(runtime.pools.normal, runtime.sync_epoch)


@router.get("/deliveries", response_model=DeliveryPage, name="delivery.list")
def list_deliveries(
    request: Request,
    project_id: Identifier,
    actor: NormalActor,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    after: CursorToken | None = None,
    task_id: Identifier | None = None,
    release_id: Identifier | None = None,
    binding_id: Identifier | None = None,
    incident_id: Identifier | None = None,
):
    return _queries(request).list_deliveries(
        actor,
        project_id,
        limit=limit,
        after=after,
        task_id=task_id,
        release_id=release_id,
        binding_id=binding_id,
        incident_id=incident_id,
    )


@router.get("/deliveries/{delivery_id}", response_model=DeliveryProgress, name="delivery.progress")
def progress(request: Request, project_id: Identifier, delivery_id: Identifier, actor: NormalActor):
    return _queries(request).delivery_progress(actor, project_id, delivery_id)


@router.get("/environments/{binding_id}/preauthorization", response_model=EnvironmentAuthorization,
            name="delivery.preauthorization.get")
def authorization(request: Request, project_id: Identifier, binding_id: Identifier, actor: ControlActor):
    return environment_authorization(get_runtime(request).delivery.control_engine, actor, project_id, binding_id)


@router.post("/environments/{binding_id}/preauthorization", response_model=EnvironmentAuthorization,
             name="delivery.preauthorization.set")
def set_authorization(request: Request, project_id: Identifier, binding_id: Identifier, actor: NormalActor,
                      idempotency_key: IdempotencyKey,
                      body: SetEnvironmentAuthorization = Depends(strict_body(SetEnvironmentAuthorization))):
    return environment_authorization(get_runtime(request).delivery.engine, actor, project_id, binding_id,
                                     body, idempotency_key)


def _command(request, actor, project_id, body, idempotency_key, target_id=None):
    result = get_runtime(request).delivery.command(actor, project_id, body,
        idempotency_key=idempotency_key, target_id=target_id)
    return JSONResponse(status_code=result.status_code, content=result.body.model_dump(mode="json"))


@router.get("/registry-credentials", response_model=RegistryCredentialListView,
            name="delivery.registry_credentials.list")
def list_registry_credentials(request: Request, project_id: Identifier, actor: ControlActor):
    return get_runtime(request).delivery.list_registry_credentials(actor, project_id)


@router.post("/registry-credentials", response_model=RegistryCredentialView, status_code=201,
             name="delivery.registry_credentials.create")
def create_registry_credential(
    request: Request,
    project_id: Identifier,
    actor: NormalActor,
    body: CreateRegistryCredentialRequest = Depends(strict_body(CreateRegistryCredentialRequest)),
):
    return get_runtime(request).delivery.create_registry_credential(actor, project_id, body)


@router.post("/registry-credentials/{credential_id}/revoke", response_model=RegistryCredentialView,
             name="delivery.registry_credentials.revoke")
def revoke_registry_credential(
    request: Request,
    project_id: Identifier,
    credential_id: Identifier,
    actor: NormalActor,
):
    return get_runtime(request).delivery.revoke_registry_credential(actor, project_id, credential_id)


@router.get("/targets", response_model=TargetListView, name="delivery.targets.list")
def list_targets(request: Request, project_id: Identifier, actor: ControlActor):
    return get_runtime(request).delivery.list_targets(actor, project_id)


@router.get("/emergency-maintenance", response_model=EmergencyMaintenanceList, name="delivery.maintenance.list")
def list_maintenance(request: Request, project_id: Identifier, actor: ControlActor):
    return query_maintenance(get_runtime(request).delivery.control_engine, actor, project_id)


@router.get("/emergency-maintenance/{maintenance_id}", response_model=EmergencyMaintenanceView,
            name="delivery.maintenance.query")
def maintenance(request: Request, project_id: Identifier, maintenance_id: Identifier, actor: ControlActor):
    return query_maintenance(get_runtime(request).delivery.control_engine, actor, project_id, maintenance_id)


@router.post("/emergency-maintenance/{maintenance_id}/approvals", response_model=EmergencyDecision,
             name="delivery.maintenance.approve")
def approve_maintenance(request: Request, project_id: Identifier, maintenance_id: Identifier, actor: NormalActor,
                        idempotency_key: IdempotencyKey,
                        body: ApproveEmergencyHandback = Depends(strict_body(ApproveEmergencyHandback))):
    return approve_handback(get_runtime(request).delivery.control_engine, actor, project_id, maintenance_id,
        body, idempotency_key=idempotency_key)


@router.post("/targets/ssh-probe", response_model=SshProbeResult, name="delivery.targets.ssh_probe")
def ssh_probe(request: Request, project_id: Identifier, actor: ControlActor,
              body: SshProbeRequest = Depends(strict_body(SshProbeRequest))):
    return get_runtime(request).remote_bootstrap.probe(actor, project_id, body)


@router.post("/targets/bootstrap-ssh", response_model=RemoteBootstrapResult, status_code=201,
             name="delivery.targets.bootstrap_ssh")
def bootstrap_ssh(request: Request, project_id: Identifier, actor: NormalActor,
                  body: RemoteBootstrapRequest = Depends(strict_body(RemoteBootstrapRequest))):
    return get_runtime(request).remote_bootstrap.bootstrap(actor, project_id, body)


@router.post("/targets/{target_id}/reconcile-executor", response_model=RemoteReconcileExecutorResult,
             name="delivery.targets.reconcile_executor")
def reconcile_executor(request: Request, project_id: Identifier, target_id: Identifier, actor: NormalActor,
                       body: RemoteReconcileExecutorRequest = Depends(strict_body(RemoteReconcileExecutorRequest))):
    return get_runtime(request).remote_bootstrap.reconcile_executor(actor, project_id, target_id, body)


@router.get("/environments", response_model=EnvironmentListView, name="delivery.environments.list")
def list_environments(request: Request, project_id: Identifier, actor: ControlActor):
    return get_runtime(request).delivery.list_environments(actor, project_id)


@router.post("/environments", response_model=DeliveryCommandResult, status_code=201, name="delivery.environment.create")
def create_environment(request: Request, project_id: Identifier, actor: NormalActor, idempotency_key: IdempotencyKey,
                       body: CreateEnvironmentRequest = Depends(strict_body(CreateEnvironmentRequest))):
    return _command(request, actor, project_id, body, idempotency_key)


@router.get("/environments/{binding_id}", response_model=EnvironmentView, name="delivery.environment.query")
def environment(request: Request, project_id: Identifier, binding_id: Identifier, actor: ControlActor):
    return get_runtime(request).delivery.query(actor, project_id, "environment", binding_id)


@router.get(
    "/environments/{binding_id}/config-preview",
    response_model=EnvironmentConfigPreview,
    name="delivery.environment.config_preview",
)
def preview_environment_config(
    request: Request,
    project_id: Identifier,
    binding_id: Identifier,
    release_id: Identifier,
    actor: ControlActor,
    delivery_id: Identifier | None = None,
    config_revision_id: Identifier | None = None,
):
    return get_runtime(request).delivery.preview_config(
        actor,
        project_id,
        binding_id,
        release_id,
        delivery_id=delivery_id,
        config_revision_id=config_revision_id,
    )


@router.post("/environments/{binding_id}/secrets", response_model=EnvironmentSecretView, status_code=201,
             name="delivery.environment.secret.create")
def create_environment_secret(
    request: Request,
    project_id: Identifier,
    binding_id: Identifier,
    actor: NormalActor,
    body: CreateEnvironmentSecretRequest = Depends(strict_body(CreateEnvironmentSecretRequest, max_bytes=MAX_SECRET_BODY_BYTES)),
):
    return get_runtime(request).delivery.create_secret(actor, project_id, binding_id, body)


@router.get("/environments/{binding_id}/secrets", response_model=EnvironmentSecretListView,
            name="delivery.environment.secret.list")
def list_environment_secrets(request: Request, project_id: Identifier, binding_id: Identifier, actor: ControlActor):
    return get_runtime(request).delivery.list_secrets(actor, project_id, binding_id)


@router.post("/environments/{binding_id}/secrets/{secret_version_id}/revoke", response_model=EnvironmentSecretView,
             name="delivery.environment.secret.revoke")
def revoke_environment_secret(
    request: Request, project_id: Identifier, binding_id: Identifier, secret_version_id: Identifier, actor: NormalActor,
):
    return get_runtime(request).delivery.revoke_secret(actor, project_id, binding_id, secret_version_id)


@router.post("/environments/{binding_id}/config-files", response_model=EnvironmentConfigFileView, status_code=201,
             name="delivery.environment.config_file.create")
def create_environment_config_file(
    request: Request,
    project_id: Identifier,
    binding_id: Identifier,
    actor: NormalActor,
    body: CreateEnvironmentConfigFileRequest = Depends(
        strict_body(CreateEnvironmentConfigFileRequest, max_bytes=MAX_CONFIG_FILE_BODY_BYTES),
    ),
):
    return get_runtime(request).delivery.create_config_file(actor, project_id, binding_id, body)


@router.get("/environments/{binding_id}/config-files", response_model=EnvironmentConfigFileListView,
            name="delivery.environment.config_file.list")
def list_environment_config_files(request: Request, project_id: Identifier, binding_id: Identifier, actor: ControlActor):
    return get_runtime(request).delivery.list_config_files(actor, project_id, binding_id)


@router.post("/environments/{binding_id}/configurations", response_model=DeliveryCommandResult, status_code=201,
             name="delivery.configuration.create")
def create_config(request: Request, project_id: Identifier, binding_id: Identifier, actor: NormalActor,
                  idempotency_key: IdempotencyKey,
                  body: CreateEnvironmentConfigRequest = Depends(strict_body(CreateEnvironmentConfigRequest))):
    return _command(request, actor, project_id, body, idempotency_key, binding_id)


@router.get("/environment-configurations/{config_id}", response_model=DeliveryObject, name="delivery.configuration.query")
def configuration(request: Request, project_id: Identifier, config_id: Identifier, actor: ControlActor):
    return get_runtime(request).delivery.query(actor, project_id, "configuration", config_id)


@router.get("/deployment-plans", response_model=DeploymentPlanPage, name="delivery.plans.list")
def list_plans(
    request: Request,
    project_id: Identifier,
    actor: NormalActor,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    after: CursorToken | None = None,
    binding_id: Identifier | None = None,
    status: Annotated[str | None, Query(max_length=40)] = None,
):
    return _queries(request).list_deployment_plans(
        actor,
        project_id,
        limit=limit,
        after=after,
        binding_id=binding_id,
        status=status,
    )


@router.post("/environments/{binding_id}/deployment-plans", response_model=DeliveryCommandResult, status_code=201,
             name="delivery.plan.create")
def create_plan(request: Request, project_id: Identifier, binding_id: Identifier, actor: NormalActor,
                idempotency_key: IdempotencyKey,
                body: CreateDeploymentPlanRequest = Depends(strict_body(CreateDeploymentPlanRequest))):
    return _command(request, actor, project_id, body, idempotency_key, binding_id)


@router.post("/environments/{binding_id}/prepare-deployment", response_model=PrepareDeploymentResult,
             name="delivery.plan.prepare")
def prepare_deployment(request: Request, project_id: Identifier, binding_id: Identifier, actor: NormalActor,
                       idempotency_key: IdempotencyKey,
                       body: PrepareDeploymentRequest = Depends(strict_body(PrepareDeploymentRequest))):
    result = get_runtime(request).delivery.prepare_deployment(
        actor, project_id, binding_id, body, idempotency_key=idempotency_key,
    )
    return JSONResponse(status_code=result.status_code, content=result.body.model_dump(mode="json"))


@router.post(
    "/environments/{binding_id}/rollbacks",
    response_model=RollbackPlanResult,
    name="delivery.plan.rollback",
)
def create_rollback(
    request: Request,
    project_id: Identifier,
    binding_id: Identifier,
    actor: NormalActor,
    idempotency_key: IdempotencyKey,
    body: CreateRollbackPlanRequest = Depends(strict_body(CreateRollbackPlanRequest)),
):
    result = create_rollback_plan(
        get_runtime(request).delivery, actor, project_id, binding_id, body, idempotency_key=idempotency_key,
    )
    if result.outcome == "planned":
        status_code = 201
    elif result.outcome in {"migration_risk_confirmation_required", "config_needed"}:
        status_code = 200
    elif result.code == "deployment_configuration_invalid":
        status_code = 422
    else:
        status_code = 409
    return JSONResponse(status_code=status_code, content=result.model_dump(mode="json"))


@router.get("/deployment-plans/{plan_id}", response_model=DeploymentView, name="delivery.plan.query")
def plan(request: Request, project_id: Identifier, plan_id: Identifier, actor: ControlActor):
    return get_runtime(request).delivery.deployment(actor, project_id, plan_id)


@router.get("/deployment-operations/{operation_id}", response_model=DeploymentView, name="delivery.operation.query")
def deployment_operation(request: Request, project_id: Identifier, operation_id: Identifier, actor: ControlActor):
    return get_runtime(request).delivery.deployment_by_operation(actor, project_id, operation_id)


@router.post("/deployment-operations/{operation_id}/cancel", response_model=DeploymentCancellation,
             status_code=202, name="delivery.operation.cancel")
def cancel(request: Request, project_id: Identifier, operation_id: Identifier, actor: ControlActor,
           idempotency_key: IdempotencyKey,
           body: CancelDeploymentRequest = Depends(strict_body(CancelDeploymentRequest))):
    runtime = get_runtime(request)
    return cancel_deployment(runtime.delivery.control_engine, actor, project_id, operation_id,
        body, idempotency_key=idempotency_key, autopilot_client=runtime.client)


@router.post("/deployment-plans/{plan_id}/approvals", response_model=DeliveryCommandResult, name="delivery.plan.approve")
def approve(request: Request, project_id: Identifier, plan_id: Identifier, actor: NormalActor,
            idempotency_key: IdempotencyKey,
            body: ApproveDeploymentPlanRequest = Depends(strict_body(ApproveDeploymentPlanRequest))):
    return _command(request, actor, project_id, body, idempotency_key, plan_id)


@router.get("/deployment-plans/{plan_id}/readiness", response_model=DeploymentReadiness, name="delivery.plan.readiness")
def readiness(request: Request, project_id: Identifier, plan_id: Identifier, actor: ControlActor):
    return get_runtime(request).delivery.readiness(actor, project_id, plan_id)


@router.post("/deployment-plans/{plan_id}/preflight", response_model=DeploymentPreflight, name="delivery.plan.preflight")
def preflight(request: Request, project_id: Identifier, plan_id: Identifier, actor: ControlActor,
              body: CheckDeploymentPlanRequest = Depends(strict_body(CheckDeploymentPlanRequest))):
    return get_runtime(request).delivery.preflight(actor, project_id, plan_id, body)


@router.post("/deployment-plans/{plan_id}/closeout", response_model=DeliveryCommandResult, name="delivery.plan.closeout")
def closeout(request: Request, project_id: Identifier, plan_id: Identifier, actor: ControlActor,
             idempotency_key: IdempotencyKey,
             body: CloseDeploymentRequest = Depends(strict_body(CloseDeploymentRequest))):
    return _command(request, actor, project_id, body, idempotency_key, plan_id)


@router.post("/deployment-plans/{plan_id}/rework", response_model=DeploymentReworkResult, status_code=201,
             name="delivery.plan.rework")
def rework_deployment(
    request: Request,
    project_id: Identifier,
    plan_id: Identifier,
    actor: NormalActor,
    idempotency_key: IdempotencyKey,
    body: CreateDeploymentReworkRequest = Depends(strict_body(CreateDeploymentReworkRequest)),
):
    from modules.orchestration.deployment_rework import create_deployment_rework

    return create_deployment_rework(
        get_runtime(request).agents,
        actor,
        project_id,
        plan_id,
        body,
        idempotency_key=idempotency_key,
        trigger="manual",
    )
