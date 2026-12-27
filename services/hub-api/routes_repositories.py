"""项目仓库、只读源码版本、推送与加密 Git 凭据 HTTP 路由。"""

from typing import Annotated

from fastapi import APIRouter, Depends, Header, Query, Request
from starlette.responses import JSONResponse

from modules.identity.actors import AuthenticatedActor
from modules.orchestration.deployment_requirements import read_deployment_requirements
from packages.contracts.common.primitives import Identifier
from packages.contracts.projects.deployment_requirements import (
    DeploymentRequirements,
    DeploymentRequirementsRequest,
)
from packages.contracts.projects.sources import (
    CreateGitCredentialRequest,
    FetchGitSourceRequest,
    GitCredentialListView,
    GitCredentialView,
    GitPushConfigView,
    ImportGitSourceRequest,
    PushGitSourceRequest,
    RepositoryListView,
    RepositoryView,
    SourceImportCommandResult,
    SourceImportView,
    SourcePushCommandResult,
    SourcePushListView,
    SourceRevisionListView,
    SourceRevisionView,
    UpdateGitPushConfigRequest,
)
from .auth import control_actor, get_runtime, normal_actor
from .contracts import ApiErrorResponse
from .requests import strict_body

router = APIRouter(prefix="/api", tags=["repositories"])
NormalActor = Annotated[AuthenticatedActor, Depends(normal_actor)]
ControlActor = Annotated[AuthenticatedActor, Depends(control_actor)]
IdempotencyKey = Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=160)]


def _response(result):
    return JSONResponse(status_code=result.status_code, content=result.body.model_dump(mode="json"))


def _command_errors(model):
    return {status: {"model": model | ApiErrorResponse} for status in (409, 422)}


@router.get(
    "/projects/{project_id}/repositories",
    response_model=RepositoryListView,
    name="repositories.list",
)
def list_repositories(request: Request, project_id: Identifier, actor: ControlActor):
    return get_runtime(request).repositories.list_repositories(actor, project_id)


@router.post(
    "/projects/{project_id}/repositories",
    response_model=SourceImportCommandResult,
    status_code=202,
    responses=_command_errors(SourceImportCommandResult),
    name="repositories.import",
)
def import_repository(
    request: Request,
    project_id: Identifier,
    actor: NormalActor,
    idempotency_key: IdempotencyKey,
    body: ImportGitSourceRequest = Depends(strict_body(ImportGitSourceRequest)),
):
    return _response(
        get_runtime(request).repositories.import_git_repository(
            actor, project_id, body, idempotency_key=idempotency_key,
        )
    )


@router.get(
    "/projects/{project_id}/repositories/{repository_id}",
    response_model=RepositoryView,
    name="repositories.get",
)
def get_repository(request: Request, project_id: Identifier, repository_id: Identifier, actor: ControlActor):
    return get_runtime(request).repositories.get_repository(actor, project_id, repository_id)


@router.post(
    "/projects/{project_id}/repositories/{repository_id}/fetches",
    response_model=SourceImportCommandResult,
    status_code=202,
    responses=_command_errors(SourceImportCommandResult),
    name="repositories.fetch",
)
def fetch_repository(
    request: Request,
    project_id: Identifier,
    repository_id: Identifier,
    actor: NormalActor,
    idempotency_key: IdempotencyKey,
    body: FetchGitSourceRequest = Depends(strict_body(FetchGitSourceRequest)),
):
    return _response(
        get_runtime(request).repositories.fetch_git_repository(
            actor, project_id, repository_id, body, idempotency_key=idempotency_key,
        )
    )


@router.get(
    "/projects/{project_id}/repositories/{repository_id}/operations/{operation_id}",
    response_model=SourceImportView,
    name="repositories.operation",
)
def repository_operation(
    request: Request,
    project_id: Identifier,
    repository_id: Identifier,
    operation_id: Identifier,
    actor: ControlActor,
):
    return get_runtime(request).repositories.query_operation(actor, project_id, repository_id, operation_id)


@router.get(
    "/projects/{project_id}/repositories/{repository_id}/pushes",
    response_model=SourcePushListView,
    name="repositories.pushes.list",
)
def list_repository_pushes(
    request: Request, project_id: Identifier, repository_id: Identifier, actor: ControlActor,
):
    return get_runtime(request).repositories.list_pushes(actor, project_id, repository_id)


@router.post(
    "/projects/{project_id}/repositories/{repository_id}/pushes",
    response_model=SourcePushCommandResult,
    status_code=202,
    responses=_command_errors(SourcePushCommandResult),
    name="repositories.pushes.create",
)
def push_repository(
    request: Request,
    project_id: Identifier,
    repository_id: Identifier,
    actor: NormalActor,
    idempotency_key: IdempotencyKey,
    body: PushGitSourceRequest = Depends(strict_body(PushGitSourceRequest)),
):
    return _response(
        get_runtime(request).repositories.push_git_repository(
            actor, project_id, repository_id, body, idempotency_key=idempotency_key,
        )
    )


@router.get(
    "/projects/{project_id}/repositories/{repository_id}/push-config",
    response_model=GitPushConfigView,
    name="repositories.push_config.get",
)
def get_repository_push_config(
    request: Request, project_id: Identifier, repository_id: Identifier, actor: ControlActor,
):
    return get_runtime(request).repositories.get_push_config(actor, project_id, repository_id)


@router.post(
    "/projects/{project_id}/repositories/{repository_id}/push-config",
    response_model=GitPushConfigView,
    name="repositories.push_config.update",
)
def update_repository_push_config(
    request: Request,
    project_id: Identifier,
    repository_id: Identifier,
    actor: NormalActor,
    idempotency_key: IdempotencyKey,
    body: UpdateGitPushConfigRequest = Depends(strict_body(UpdateGitPushConfigRequest)),
):
    return get_runtime(request).repositories.update_push_config(
        actor, project_id, repository_id, body, idempotency_key=idempotency_key,
    )


@router.get(
    "/projects/{project_id}/source-revisions",
    response_model=SourceRevisionListView,
    name="source_revisions.list",
)
def list_source_revisions(
    request: Request,
    project_id: Identifier,
    actor: ControlActor,
    repository_id: Annotated[Identifier | None, Query()] = None,
):
    return get_runtime(request).repositories.list_source_revisions(
        actor, project_id, repository_id=repository_id,
    )


@router.get(
    "/projects/{project_id}/source-revisions/{source_revision_id}",
    response_model=SourceRevisionView,
    name="source_revisions.get",
)
def get_source_revision(
    request: Request, project_id: Identifier, source_revision_id: Identifier, actor: ControlActor,
):
    return get_runtime(request).repositories.get_source_revision(actor, project_id, source_revision_id)


@router.post(
    "/projects/{project_id}/source-revisions/{source_revision_id}/deployment-requirements",
    response_model=DeploymentRequirements,
    name="projects.deployment_requirements",
)
def deployment_requirements(
    request: Request,
    project_id: Identifier,
    source_revision_id: Identifier,
    actor: ControlActor,
    body: DeploymentRequirementsRequest = Depends(strict_body(DeploymentRequirementsRequest)),
):
    """按确定的只读源码版本检查 Compose 部署要求与逐服务配置清单。"""
    runtime = get_runtime(request)
    return read_deployment_requirements(
        runtime.pools.control,
        runtime.agents.engineering_registration,
        actor,
        project_id,
        source_revision_id,
        body,
    )


@router.post(
    "/projects/{project_id}/git-credentials",
    response_model=GitCredentialView,
    status_code=201,
    name="git_credentials.create",
)
def create_git_credential(
    request: Request,
    project_id: Identifier,
    actor: NormalActor,
    body: CreateGitCredentialRequest = Depends(strict_body(CreateGitCredentialRequest)),
):
    return get_runtime(request).repositories.create_git_credential(actor, project_id, body)


@router.get(
    "/projects/{project_id}/git-credentials",
    response_model=GitCredentialListView,
    name="git_credentials.list",
)
def list_git_credentials(request: Request, project_id: Identifier, actor: ControlActor):
    return get_runtime(request).repositories.list_git_credentials(actor, project_id)


@router.post(
    "/projects/{project_id}/git-credentials/{credential_id}/revoke",
    response_model=GitCredentialView,
    name="git_credentials.revoke",
)
def revoke_git_credential(
    request: Request, project_id: Identifier, credential_id: Identifier, actor: NormalActor,
):
    return get_runtime(request).repositories.revoke_git_credential(actor, project_id, credential_id)
