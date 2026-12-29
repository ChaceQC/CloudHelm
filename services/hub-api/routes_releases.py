"""项目级独立发布、直接提交验收、发布验证与直接交付 HTTP 路由。"""

from typing import Annotated

from fastapi import APIRouter, Depends, Header, Query, Request
from starlette.responses import JSONResponse

from modules.identity.actors import AuthenticatedActor
from modules.queries.application import QueryApplication
from packages.contracts.common.primitives import Identifier
from packages.contracts.deployments.records import ReleaseView
from packages.contracts.deployments.requests import CreateReleaseRequest, DeliveryCommandResult
from packages.contracts.queries.pages import ReleasePage
from packages.contracts.queries.sync import CursorToken
from packages.contracts.releases.source_verifications import (
    SourceVerificationListView,
    SourceVerificationView,
    StartSourceVerificationRequest,
)
from packages.contracts.releases.validations import (
    ProjectDeliveryCommandResult,
    RecordSourceAcceptanceRequest,
    ReleaseValidationListView,
    ReleaseValidationRecord,
    ReleaseValidityView,
    RevokeEvidenceRequest,
    SourceAcceptanceListView,
    SourceAcceptanceRecord,
    StartProjectDeliveryRequest,
    StartReleaseValidationRequest,
)
from .auth import control_actor, get_runtime, normal_actor
from .contracts import ApiErrorResponse
from .requests import strict_body

router = APIRouter(prefix="/api/projects/{project_id}", tags=["releases"])
NormalActor = Annotated[AuthenticatedActor, Depends(normal_actor)]
ControlActor = Annotated[AuthenticatedActor, Depends(control_actor)]
IdempotencyKey = Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=160)]


def _queries(request: Request) -> QueryApplication:
    runtime = get_runtime(request)
    queries = getattr(runtime, "queries", None)
    return queries if queries is not None else QueryApplication(runtime.pools.normal, runtime.sync_epoch)


def _response(result):
    return JSONResponse(status_code=result.status_code, content=result.body.model_dump(mode="json"))


def _command_errors(model):
    return {status: {"model": model | ApiErrorResponse} for status in (409, 422)}


@router.post(
    "/source-acceptances",
    response_model=SourceAcceptanceRecord,
    status_code=201,
    name="releases.source_acceptance.create",
)
def record_source_acceptance(
    request: Request,
    project_id: Identifier,
    actor: NormalActor,
    idempotency_key: IdempotencyKey,
    body: RecordSourceAcceptanceRequest = Depends(strict_body(RecordSourceAcceptanceRequest)),
):
    return get_runtime(request).releases.record_source_acceptance(
        actor, project_id, body, idempotency_key=idempotency_key,
    )


@router.get(
    "/source-acceptances",
    response_model=SourceAcceptanceListView,
    name="releases.source_acceptance.list",
)
def list_source_acceptances(
    request: Request,
    project_id: Identifier,
    actor: ControlActor,
    source_revision_id: Annotated[Identifier | None, Query()] = None,
    build_operation_id: Annotated[Identifier | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=128)] = 50,
):
    return get_runtime(request).releases.list_source_acceptances(
        actor,
        project_id,
        source_revision_id=source_revision_id,
        build_operation_id=build_operation_id,
        limit=limit,
    )


@router.get(
    "/source-acceptances/{acceptance_id}",
    response_model=SourceAcceptanceRecord,
    name="releases.source_acceptance.query",
)
def query_source_acceptance(
    request: Request,
    project_id: Identifier,
    acceptance_id: Identifier,
    actor: ControlActor,
):
    return get_runtime(request).releases.read_source_acceptance(actor, project_id, acceptance_id)


@router.post(
    "/source-acceptances/{acceptance_id}/revoke",
    response_model=SourceAcceptanceRecord,
    name="releases.source_acceptance.revoke",
)
def revoke_source_acceptance(
    request: Request,
    project_id: Identifier,
    acceptance_id: Identifier,
    actor: NormalActor,
    idempotency_key: IdempotencyKey,
    body: RevokeEvidenceRequest = Depends(strict_body(RevokeEvidenceRequest)),
):
    return get_runtime(request).releases.revoke_source_acceptance(
        actor, project_id, acceptance_id, body, idempotency_key=idempotency_key,
    )


@router.post(
    "/source-verifications",
    response_model=SourceVerificationView,
    status_code=202,
    name="releases.source_verification.start",
)
def start_source_verification(
    request: Request,
    project_id: Identifier,
    actor: NormalActor,
    idempotency_key: IdempotencyKey,
    body: StartSourceVerificationRequest = Depends(strict_body(StartSourceVerificationRequest)),
):
    return get_runtime(request).releases.start_source_verification(
        actor, project_id, body, idempotency_key=idempotency_key,
    )


@router.get(
    "/source-verifications",
    response_model=SourceVerificationListView,
    name="releases.source_verification.list",
)
def list_source_verifications(
    request: Request,
    project_id: Identifier,
    actor: ControlActor,
    source_revision_id: Annotated[Identifier | None, Query()] = None,
    delivery_id: Annotated[Identifier | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=128)] = 50,
):
    return get_runtime(request).releases.list_source_verifications(
        actor,
        project_id,
        source_revision_id=source_revision_id,
        delivery_id=delivery_id,
        limit=limit,
    )


@router.get(
    "/source-verifications/{verification_id}",
    response_model=SourceVerificationView,
    name="releases.source_verification.query",
)
def query_source_verification(
    request: Request,
    project_id: Identifier,
    verification_id: Identifier,
    actor: ControlActor,
):
    return get_runtime(request).releases.read_source_verification(actor, project_id, verification_id)


@router.post(
    "/release-validations",
    response_model=ReleaseValidationRecord,
    status_code=202,
    name="releases.validation.start",
)
def start_release_validation(
    request: Request,
    project_id: Identifier,
    actor: NormalActor,
    idempotency_key: IdempotencyKey,
    body: StartReleaseValidationRequest = Depends(strict_body(StartReleaseValidationRequest)),
):
    return get_runtime(request).releases.start_validation(
        actor, project_id, body, idempotency_key=idempotency_key,
    )


@router.get(
    "/release-validations",
    response_model=ReleaseValidationListView,
    name="releases.validation.list",
)
def list_release_validations(
    request: Request,
    project_id: Identifier,
    actor: ControlActor,
    build_operation_id: Annotated[Identifier | None, Query()] = None,
    source_revision_id: Annotated[Identifier | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=128)] = 50,
):
    return get_runtime(request).releases.list_validations(
        actor,
        project_id,
        build_operation_id=build_operation_id,
        source_revision_id=source_revision_id,
        limit=limit,
    )


@router.get(
    "/release-validations/{operation_id}",
    response_model=ReleaseValidationRecord,
    name="releases.validation.query",
)
def query_release_validation(
    request: Request,
    project_id: Identifier,
    operation_id: Identifier,
    actor: ControlActor,
):
    return get_runtime(request).releases.query_validation(actor, project_id, operation_id)


@router.post(
    "/release-validations/{operation_id}/revoke",
    response_model=ReleaseValidationRecord,
    name="releases.validation.revoke",
)
def revoke_release_validation(
    request: Request,
    project_id: Identifier,
    operation_id: Identifier,
    actor: NormalActor,
    idempotency_key: IdempotencyKey,
    body: RevokeEvidenceRequest = Depends(strict_body(RevokeEvidenceRequest)),
):
    return get_runtime(request).releases.revoke_validation(
        actor, project_id, operation_id, body, idempotency_key=idempotency_key,
    )


@router.get("/releases", response_model=ReleasePage, name="releases.list")
def list_releases(
    request: Request,
    project_id: Identifier,
    actor: NormalActor,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    after: CursorToken | None = None,
):
    return _queries(request).list_releases(actor, project_id, limit=limit, after=after)


@router.post(
    "/releases",
    response_model=DeliveryCommandResult,
    status_code=201,
    responses=_command_errors(DeliveryCommandResult),
    name="releases.create",
)
def create_release(
    request: Request,
    project_id: Identifier,
    actor: NormalActor,
    idempotency_key: IdempotencyKey,
    body: CreateReleaseRequest = Depends(strict_body(CreateReleaseRequest)),
):
    return _response(
        get_runtime(request).releases.create_release(
            actor, project_id, body, idempotency_key=idempotency_key,
        )
    )


@router.get("/releases/{release_id}", response_model=ReleaseView, name="releases.query")
def get_release(request: Request, project_id: Identifier, release_id: Identifier, actor: ControlActor):
    return get_runtime(request).releases.get_release(actor, project_id, release_id)


@router.get(
    "/releases/{release_id}/validity",
    response_model=ReleaseValidityView,
    name="releases.validity",
)
def release_validity(
    request: Request,
    project_id: Identifier,
    release_id: Identifier,
    actor: ControlActor,
):
    return get_runtime(request).releases.check_validity(actor, project_id, release_id)


@router.post(
    "/releases/{release_id}/revoke",
    response_model=DeliveryCommandResult,
    responses=_command_errors(DeliveryCommandResult),
    name="releases.revoke",
)
def revoke_release(
    request: Request,
    project_id: Identifier,
    release_id: Identifier,
    actor: NormalActor,
    idempotency_key: IdempotencyKey,
    body: RevokeEvidenceRequest = Depends(strict_body(RevokeEvidenceRequest)),
):
    return _response(
        get_runtime(request).releases.revoke_release(
            actor, project_id, release_id, body, idempotency_key=idempotency_key,
        )
    )


@router.post(
    "/deliveries",
    response_model=ProjectDeliveryCommandResult,
    status_code=202,
    name="releases.delivery.start",
)
def start_project_delivery(
    request: Request,
    project_id: Identifier,
    actor: NormalActor,
    idempotency_key: IdempotencyKey,
    body: StartProjectDeliveryRequest = Depends(strict_body(StartProjectDeliveryRequest)),
):
    return get_runtime(request).releases.start_delivery(
        actor, project_id, body, idempotency_key=idempotency_key,
    )
