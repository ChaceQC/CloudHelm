"""环境级服务重启申请、人工审批、快捷审批与记录查询路由。"""

from fastapi import APIRouter, Depends, Request

from modules.maintenance.restarts import (
    approve_restart,
    create_restart,
    get_restart,
    list_restarts,
    quick_approve_restart,
)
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

router = APIRouter(
    prefix="/api/projects/{project_id}/environments/{binding_id}/restarts",
    tags=["maintenance"],
)


@router.get("", response_model=RestartList, name="maintenance.restarts.list")
def get_restarts(
    request: Request,
    project_id: Identifier,
    binding_id: Identifier,
    actor: ControlActor,
    incident_id: Identifier | None = None,
):
    return list_restarts(
        get_runtime(request).pools.control,
        actor,
        project_id,
        binding_id,
        incident_id=incident_id,
    )


@router.get("/{operation_id}", response_model=RestartOperation, name="maintenance.restarts.get")
def get_restart_detail(
    request: Request,
    project_id: Identifier,
    binding_id: Identifier,
    operation_id: Identifier,
    actor: ControlActor,
):
    return get_restart(get_runtime(request).pools.control, actor, project_id, binding_id, operation_id)


@router.post("", response_model=RestartOperation, status_code=201, name="maintenance.restarts.create")
def post_create_restart(
    request: Request,
    project_id: Identifier,
    binding_id: Identifier,
    actor: NormalActor,
    idempotency_key: IdempotencyKey,
    body: RestartRequest = Depends(strict_body(RestartRequest)),
):
    return create_restart(
        get_runtime(request).pools.normal,
        actor,
        project_id,
        binding_id,
        body,
        idempotency_key=idempotency_key,
    )


@router.post(
    "/quick-approve",
    response_model=RestartOperation,
    status_code=201,
    name="maintenance.restarts.quick_approve",
)
def post_quick_approve_restart(
    request: Request,
    project_id: Identifier,
    binding_id: Identifier,
    actor: NormalActor,
    idempotency_key: IdempotencyKey,
    body: QuickApproveRestartRequest = Depends(strict_body(QuickApproveRestartRequest)),
):
    return quick_approve_restart(
        get_runtime(request).pools.normal,
        actor,
        project_id,
        binding_id,
        body,
        idempotency_key=idempotency_key,
    )


@router.post("/{operation_id}/approve", response_model=RestartOperation, name="maintenance.restarts.approve")
def post_approve_restart(
    request: Request,
    project_id: Identifier,
    binding_id: Identifier,
    operation_id: Identifier,
    actor: NormalActor,
    idempotency_key: IdempotencyKey,
    body: RestartApproval = Depends(strict_body(RestartApproval)),
):
    return approve_restart(
        get_runtime(request).pools.normal,
        actor,
        project_id,
        binding_id,
        operation_id,
        body,
        idempotency_key=idempotency_key,
    )
