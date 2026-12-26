"""故障中的通用多服务重启申请、审批和原操作查询。"""

from fastapi import APIRouter, Depends, Request

from modules.operations.restart import change_restart, quick_approve_restart, read_restarts
from packages.contracts.common.primitives import Identifier
from packages.contracts.maintenance.restart import (
    QuickApproveRestartRequest,
    RestartApproval,
    RestartList,
    RestartOperation,
    RestartRequest,
)
from .auth import get_runtime
from .requests import strict_body
from .routes_resources import ControlActor, IdempotencyKey, NormalActor

router = APIRouter(prefix="/api/projects/{project_id}/incidents/{incident_id}/restarts", tags=["operations"])


@router.get("", response_model=RestartList, name="operations.restarts")
def restarts(request: Request, project_id: Identifier, incident_id: Identifier, actor: ControlActor):
    return read_restarts(get_runtime(request).pools.control, actor, project_id, incident_id)


@router.get("/{operation_id}", response_model=RestartOperation, name="operations.restart")
def restart(request: Request, project_id: Identifier, incident_id: Identifier, operation_id: Identifier,
            actor: ControlActor):
    return read_restarts(get_runtime(request).pools.control, actor, project_id, incident_id, operation_id)


@router.post("", response_model=RestartOperation, status_code=201, name="operations.request_restart")
def request_restart(request: Request, project_id: Identifier, incident_id: Identifier, actor: NormalActor,
                    idempotency_key: IdempotencyKey, body: RestartRequest = Depends(strict_body(RestartRequest))):
    return change_restart(get_runtime(request).pools.normal, actor, project_id, incident_id, idempotency_key, body)


@router.post("/quick-approve", response_model=RestartOperation, status_code=201,
             name="operations.quick_approve_restart")
def quick_approve(request: Request, project_id: Identifier, incident_id: Identifier, actor: NormalActor,
                  idempotency_key: IdempotencyKey,
                  body: QuickApproveRestartRequest = Depends(strict_body(QuickApproveRestartRequest))):
    return quick_approve_restart(get_runtime(request).pools.normal, actor, project_id, incident_id,
                                 idempotency_key, body)


@router.post("/{operation_id}/approve", response_model=RestartOperation, name="operations.approve_restart")
def approve_restart(request: Request, project_id: Identifier, incident_id: Identifier, operation_id: Identifier,
                    actor: NormalActor, idempotency_key: IdempotencyKey,
                    body: RestartApproval = Depends(strict_body(RestartApproval))):
    return change_restart(get_runtime(request).pools.normal, actor, project_id, incident_id, idempotency_key, body,
                          operation_id=operation_id)
