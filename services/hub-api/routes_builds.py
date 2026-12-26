"""项目级构建提交与查询 HTTP 路由。"""

from typing import Annotated

from fastapi import APIRouter, Depends, Header, Query, Request
from starlette.responses import JSONResponse

from modules.agent_runtime.deployment import safe_deployment_text
from modules.delivery.compose import is_secret_env_name
from modules.delivery.deployment_requirements import inspect_compose
from modules.identity.actors import AuthenticatedActor
from packages.contracts.common.primitives import Identifier
from packages.contracts.releases.build_records import BuildListView, BuildView
from packages.contracts.releases.build_requests import BuildCommandResult, RequestBuildRequest
from .auth import control_actor, get_runtime, normal_actor
from .contracts import ApiErrorResponse
from .errors import ApiRequestError
from .requests import strict_body

router = APIRouter(prefix="/api", tags=["builds"])
NormalActor = Annotated[AuthenticatedActor, Depends(normal_actor)]
ControlActor = Annotated[AuthenticatedActor, Depends(control_actor)]
IdempotencyKey = Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=160)]


def _response(result):
    return JSONResponse(status_code=result.status_code, content=result.body.model_dump(mode="json"))


def _command_errors(model):
    return {status: {"model": model | ApiErrorResponse} for status in (409, 422)}


def _validate_build_request_text(body: RequestBuildRequest) -> None:
    definition = body.definition
    source = definition.compose_source
    if source is not None:
        if safe_deployment_text(source) != source:
            raise ApiRequestError("build_candidate_compose_sensitive_value")
        known_paths = {item.path for item in definition.context_files} | {item.path for item in definition.recipes}
        # 仅当请求附带了上下文文件清单时核对文件存在性，未附带时由构建受理与执行阶段按真实源码树核对。
        check_paths = known_paths if definition.context_files else None
        _, issues = inspect_compose(definition.compose.path, source.encode("utf-8"), check_paths)
        if issues:
            raise ApiRequestError(issues[0].code)
    merged_args = {**definition.build_args, **body.build_args}
    for key, value in merged_args.items():
        if is_secret_env_name(key) or "secret://" in value or safe_deployment_text(f"{key}={value}") != f"{key}={value}":
            raise ApiRequestError("build_arg_sensitive_value")


@router.post(
    "/projects/{project_id}/builds",
    response_model=BuildCommandResult,
    status_code=202,
    responses=_command_errors(BuildCommandResult),
    name="builds.request",
)
def request_build(
    request: Request,
    project_id: Identifier,
    actor: NormalActor,
    idempotency_key: IdempotencyKey,
    body: RequestBuildRequest = Depends(strict_body(RequestBuildRequest)),
):
    _validate_build_request_text(body)
    return _response(
        get_runtime(request).builds.request(actor, project_id, body, idempotency_key=idempotency_key)
    )


@router.get(
    "/projects/{project_id}/builds",
    response_model=BuildListView,
    name="builds.list",
)
def list_builds(
    request: Request,
    project_id: Identifier,
    actor: ControlActor,
    source_revision_id: Annotated[Identifier | None, Query()] = None,
    task_id: Annotated[Identifier | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
):
    return get_runtime(request).builds.list(
        actor,
        project_id,
        source_revision_id=source_revision_id,
        task_id=task_id,
        limit=limit,
    )


@router.get(
    "/projects/{project_id}/builds/{operation_id}",
    response_model=BuildView,
    name="builds.query",
)
def build_status(
    request: Request,
    project_id: Identifier,
    operation_id: Identifier,
    actor: ControlActor,
):
    return get_runtime(request).builds.query(actor, project_id, operation_id)
