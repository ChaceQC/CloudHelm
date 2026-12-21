"""在项目授权范围内关联、触发和核对 GitHub Actions。"""

from fastapi import APIRouter, Depends, Request

from modules.integration.actions_application import actions_overview, run_actions
from packages.contracts.p0.decision_common import Identifier
from packages.contracts.p1.actions_operations import ActionsCommandResult, ActionsOverview, ActionsRequest, LinkActionsRun
from packages.contracts.p1.github_actions import ActionsTarget
from .auth import get_runtime
from .requests import strict_body
from .routes_resources import ControlActor, IdempotencyKey, NormalActor

router = APIRouter(prefix="/api/projects/{project_id}/github-actions", tags=["integration"])


@router.get("", response_model=ActionsOverview, name="actions.overview")
def overview(request: Request, project_id: Identifier, actor: ControlActor):
    return actions_overview(get_runtime(request).pools.control, actor, project_id)


@router.post("/link", response_model=ActionsCommandResult, name="actions.link")
def link(request: Request, project_id: Identifier, actor: NormalActor, idempotency_key: IdempotencyKey,
         body: LinkActionsRun = Depends(strict_body(LinkActionsRun))):
    return run_actions(get_runtime(request).pools.normal, actor, project_id, idempotency_key, "link", run_id=body.run_id)


@router.post("/dispatch", response_model=ActionsCommandResult, name="actions.dispatch")
def dispatch(request: Request, project_id: Identifier, actor: NormalActor, idempotency_key: IdempotencyKey,
             body: ActionsTarget = Depends(strict_body(ActionsTarget))):
    return run_actions(get_runtime(request).pools.normal, actor, project_id, idempotency_key, "dispatch",
                       expected_target=body)


@router.post("/{operation_id}/refresh", response_model=ActionsCommandResult, name="actions.refresh")
def refresh(request: Request, project_id: Identifier, operation_id: Identifier, actor: NormalActor,
            idempotency_key: IdempotencyKey, body: ActionsRequest = Depends(strict_body(ActionsRequest))):
    return run_actions(get_runtime(request).pools.normal, actor, project_id, idempotency_key, "refresh",
                       operation_id=operation_id)
