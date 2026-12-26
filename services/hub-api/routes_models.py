"""Global and project-scoped custom model provider, model catalog, and pricing routes."""

from fastapi import APIRouter, Depends, Request
from starlette.responses import JSONResponse

from packages.contracts.agent.model_configs import (
    ConfigId,
    CreateModelSecretRequest,
    DeleteModelConfigRequest,
    ModelConfigCatalogView,
    ModelConfigCommandResult,
    ModelConfigTestResult,
    ModelSecretReceipt,
    SetDefaultModelConfigRequest,
    TestModelConfigRequest,
    UpsertModelConfigRequest,
)
from packages.contracts.common.primitives import Identifier
from .auth import get_runtime
from .contracts import ApiErrorResponse
from .requests import strict_body
from .routes_tasks import ControlActor, IdempotencyKey, NormalActor

router = APIRouter(tags=["model-configs"])

_COMMAND_RESPONSES = {
    code: {"model": ModelConfigCommandResult | ApiErrorResponse}
    for code in (403, 404, 409, 422)
}
_SECRET_RESPONSES = {
    code: {"model": ApiErrorResponse}
    for code in (403, 404, 409, 422)
}


@router.get("/api/model-configs", response_model=ModelConfigCatalogView, name="model_configs.global_catalog")
def get_global_model_configs(request: Request, actor: ControlActor):
    return get_runtime(request).model_configs.get_global_catalog(actor)


@router.post("/api/model-configs/secrets", response_model=ModelSecretReceipt, status_code=201,
             responses=_SECRET_RESPONSES, name="model_configs.global_store_secret")
def store_global_model_secret(
    request: Request, actor: NormalActor,
    body: CreateModelSecretRequest = Depends(strict_body(CreateModelSecretRequest)),
):
    return get_runtime(request).model_configs.store_secret(actor, body, project_id=None)


@router.post("/api/model-configs", response_model=ModelConfigCommandResult, status_code=201,
             responses=_COMMAND_RESPONSES, name="model_configs.global_upsert")
def upsert_global_model_config(
    request: Request, actor: NormalActor, idempotency_key: IdempotencyKey,
    body: UpsertModelConfigRequest = Depends(strict_body(UpsertModelConfigRequest)),
):
    status, result = get_runtime(request).model_configs.upsert_config(
        actor, body, idempotency_key=idempotency_key, project_id=None,
    )
    return JSONResponse(status_code=status, content=result.model_dump(mode="json"))


@router.post("/api/model-configs/default", response_model=ModelConfigCommandResult,
             responses=_COMMAND_RESPONSES, name="model_configs.global_set_default")
def set_global_default_model_config(
    request: Request, actor: NormalActor, idempotency_key: IdempotencyKey,
    body: SetDefaultModelConfigRequest = Depends(strict_body(SetDefaultModelConfigRequest)),
):
    status, result = get_runtime(request).model_configs.set_default(
        actor, body, idempotency_key=idempotency_key, project_id=None,
    )
    return JSONResponse(status_code=status, content=result.model_dump(mode="json"))


@router.post("/api/model-configs/{config_id}/delete", response_model=ModelConfigCommandResult,
             responses=_COMMAND_RESPONSES, name="model_configs.global_delete")
def delete_global_model_config(
    request: Request, config_id: ConfigId, actor: NormalActor, idempotency_key: IdempotencyKey,
    body: DeleteModelConfigRequest = Depends(strict_body(DeleteModelConfigRequest)),
):
    status, result = get_runtime(request).model_configs.delete_config(
        actor, config_id, body, idempotency_key=idempotency_key, project_id=None,
    )
    return JSONResponse(status_code=status, content=result.model_dump(mode="json"))


@router.get("/api/projects/{project_id}/model-configs", response_model=ModelConfigCatalogView,
            name="model_configs.project_catalog")
def get_project_model_configs(request: Request, project_id: Identifier, actor: ControlActor):
    return get_runtime(request).model_configs.get_project_catalog(actor, project_id)


@router.post("/api/projects/{project_id}/model-configs/secrets", response_model=ModelSecretReceipt, status_code=201,
             responses=_SECRET_RESPONSES, name="model_configs.project_store_secret")
def store_project_model_secret(
    request: Request, project_id: Identifier, actor: NormalActor,
    body: CreateModelSecretRequest = Depends(strict_body(CreateModelSecretRequest)),
):
    return get_runtime(request).model_configs.store_secret(actor, body, project_id=project_id)


@router.post("/api/projects/{project_id}/model-configs", response_model=ModelConfigCommandResult, status_code=201,
             responses=_COMMAND_RESPONSES, name="model_configs.project_upsert")
def upsert_project_model_config(
    request: Request, project_id: Identifier, actor: NormalActor, idempotency_key: IdempotencyKey,
    body: UpsertModelConfigRequest = Depends(strict_body(UpsertModelConfigRequest)),
):
    status, result = get_runtime(request).model_configs.upsert_config(
        actor, body, idempotency_key=idempotency_key, project_id=project_id,
    )
    return JSONResponse(status_code=status, content=result.model_dump(mode="json"))


@router.post("/api/model-configs/test", response_model=ModelConfigTestResult,
             responses=_SECRET_RESPONSES, name="model_configs.global_test")
def test_global_model_config(
    request: Request, actor: ControlActor,
    body: TestModelConfigRequest = Depends(strict_body(TestModelConfigRequest)),
):
    return get_runtime(request).model_configs.test_connectivity(actor, body, project_id=None)


@router.post("/api/projects/{project_id}/model-configs/test", response_model=ModelConfigTestResult,
             responses=_SECRET_RESPONSES, name="model_configs.project_test")
def test_project_model_config(
    request: Request, project_id: Identifier, actor: ControlActor,
    body: TestModelConfigRequest = Depends(strict_body(TestModelConfigRequest)),
):
    return get_runtime(request).model_configs.test_connectivity(actor, body, project_id=project_id)


@router.post("/api/projects/{project_id}/model-configs/default", response_model=ModelConfigCommandResult,
             responses=_COMMAND_RESPONSES, name="model_configs.project_set_default")
def set_project_default_model_config(
    request: Request, project_id: Identifier, actor: NormalActor, idempotency_key: IdempotencyKey,
    body: SetDefaultModelConfigRequest = Depends(strict_body(SetDefaultModelConfigRequest)),
):
    status, result = get_runtime(request).model_configs.set_default(
        actor, body, idempotency_key=idempotency_key, project_id=project_id,
    )
    return JSONResponse(status_code=status, content=result.model_dump(mode="json"))


@router.post("/api/projects/{project_id}/model-configs/{config_id}/delete", response_model=ModelConfigCommandResult,
             responses=_COMMAND_RESPONSES, name="model_configs.project_delete")
def delete_project_model_config(
    request: Request, project_id: Identifier, config_id: ConfigId, actor: NormalActor,
    idempotency_key: IdempotencyKey,
    body: DeleteModelConfigRequest = Depends(strict_body(DeleteModelConfigRequest)),
):
    status, result = get_runtime(request).model_configs.delete_config(
        actor, config_id, body, idempotency_key=idempotency_key, project_id=project_id,
    )
    return JSONResponse(status_code=status, content=result.model_dump(mode="json"))
