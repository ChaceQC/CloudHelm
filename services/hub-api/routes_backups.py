"""环境在线备份、还原与常规版本回滚控制面路由。"""

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from modules.operations.backups import (
    approve_backup,
    approve_restore,
    create_backup,
    create_restore,
    delete_backup,
    list_backups,
    list_restores,
)
from modules.operations.rollback import create_rollback_plan
from packages.contracts.common.primitives import Identifier
from packages.contracts.maintenance.backups import (
    ApproveBackupRequest,
    ApproveRestoreRequest,
    BackupListView,
    BackupOperationView,
    CreateBackupRequest,
    CreateRestoreRequest,
    CreateRollbackPlanRequest,
    DeleteBackupRequest,
    RestoreListView,
    RestoreOperationView,
    RollbackPlanResult,
)
from .auth import get_runtime
from .requests import strict_body
from .routes_resources import ControlActor, IdempotencyKey, NormalActor

router = APIRouter(prefix="/api/projects/{project_id}/environments/{binding_id}", tags=["operations"])


@router.get("/backups", response_model=BackupListView, name="operations.backups.list")
def get_backups(request: Request, project_id: Identifier, binding_id: Identifier, actor: ControlActor):
    return list_backups(get_runtime(request).pools.control, actor, project_id, binding_id)


@router.post("/backups", response_model=BackupOperationView, status_code=201, name="operations.backups.create")
def post_backup(
    request: Request,
    project_id: Identifier,
    binding_id: Identifier,
    actor: NormalActor,
    idempotency_key: IdempotencyKey,
    body: CreateBackupRequest = Depends(strict_body(CreateBackupRequest)),
):
    return create_backup(
        get_runtime(request).pools.normal, actor, project_id, binding_id, body, idempotency_key=idempotency_key,
    )


@router.post("/backups/{backup_id}/approve", response_model=BackupOperationView, name="operations.backups.approve")
def post_approve_backup(
    request: Request,
    project_id: Identifier,
    binding_id: Identifier,
    backup_id: Identifier,
    actor: NormalActor,
    idempotency_key: IdempotencyKey,
    body: ApproveBackupRequest = Depends(strict_body(ApproveBackupRequest)),
):
    return approve_backup(
        get_runtime(request).pools.normal, actor, project_id, binding_id, backup_id, body,
        idempotency_key=idempotency_key,
    )


@router.post("/backups/{backup_id}/delete", response_model=BackupOperationView, name="operations.backups.delete")
def post_delete_backup(
    request: Request,
    project_id: Identifier,
    binding_id: Identifier,
    backup_id: Identifier,
    actor: NormalActor,
    idempotency_key: IdempotencyKey,
    body: DeleteBackupRequest = Depends(strict_body(DeleteBackupRequest)),
):
    return delete_backup(
        get_runtime(request).pools.normal, actor, project_id, binding_id, backup_id, body,
        idempotency_key=idempotency_key,
    )


@router.post("/backups/{backup_id}/restore", response_model=RestoreOperationView, status_code=201,
             name="operations.restores.create")
def post_create_restore(
    request: Request,
    project_id: Identifier,
    binding_id: Identifier,
    backup_id: Identifier,
    actor: NormalActor,
    idempotency_key: IdempotencyKey,
    body: CreateRestoreRequest = Depends(strict_body(CreateRestoreRequest)),
):
    return create_restore(
        get_runtime(request).pools.normal, actor, project_id, binding_id, backup_id, body,
        idempotency_key=idempotency_key,
    )


@router.get("/restores", response_model=RestoreListView, name="operations.restores.list")
def get_restores(request: Request, project_id: Identifier, binding_id: Identifier, actor: ControlActor):
    return list_restores(get_runtime(request).pools.control, actor, project_id, binding_id)


@router.post("/restores/{restore_id}/approve", response_model=RestoreOperationView, name="operations.restores.approve")
def post_approve_restore(
    request: Request,
    project_id: Identifier,
    binding_id: Identifier,
    restore_id: Identifier,
    actor: NormalActor,
    idempotency_key: IdempotencyKey,
    body: ApproveRestoreRequest = Depends(strict_body(ApproveRestoreRequest)),
):
    return approve_restore(
        get_runtime(request).pools.normal, actor, project_id, binding_id, restore_id, body,
        idempotency_key=idempotency_key,
    )


@router.post("/rollbacks", response_model=RollbackPlanResult, name="operations.rollbacks.create")
def post_create_rollback(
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
    status_code = 201 if result.outcome == "planned" else 200 if result.outcome == "migration_risk_confirmation_required" else 409
    return JSONResponse(status_code=status_code, content=result.model_dump(mode="json"))
