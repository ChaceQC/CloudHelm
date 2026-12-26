"""Resource intents and observations; no public process, receipt or host-path input."""

from typing import Annotated

from fastapi import APIRouter, Depends, Header, Request

from modules.identity.actors import AuthenticatedActor
from packages.contracts.common.primitives import Identifier
from packages.contracts.execution.protocol import (
    ReservationResult,
    ReserveResourcesRequest,
    ResourceReservationView,
)
from packages.contracts.execution.resources import ResourceAllocation
from .auth import control_actor, get_runtime, normal_actor
from .errors import ApiRequestError
from .requests import strict_body

router = APIRouter(tags=["resources"])
NormalActor = Annotated[AuthenticatedActor, Depends(normal_actor)]
ControlActor = Annotated[AuthenticatedActor, Depends(control_actor)]
IdempotencyKey = Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=160)]


@router.post("/api/operations/{operation_id}/resource-reservations", response_model=ReservationResult,
             status_code=202, name="resources.reserve")
def reserve(request: Request, operation_id: Identifier, actor: NormalActor, idempotency_key: IdempotencyKey,
            body: ReserveResourcesRequest = Depends(strict_body(ReserveResourcesRequest))):
    if body.resources.identity.operation_id != operation_id:
        raise ApiRequestError("resource_operation_id_mismatch")
    return get_runtime(request).resources.reserve(actor, body, idempotency_key=idempotency_key)


@router.get("/api/tasks/{task_id}/resource-reservations", response_model=tuple[ResourceReservationView, ...],
            name="resources.list")
def list_reservations(request: Request, task_id: Identifier, actor: ControlActor):
    return get_runtime(request).resources.list(actor, task_id)


@router.get("/api/operations/{operation_id}/resource-reservations", response_model=ResourceAllocation,
            name="resources.query")
def query(request: Request, operation_id: Identifier, actor: ControlActor):
    return get_runtime(request).resources.query(actor, operation_id)
