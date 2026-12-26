"""从故障页读取初诊与多轮调查记录，或发起新一轮单独计费的只读运维调查。"""

from fastapi import APIRouter, Depends, Request

from modules.operations.investigation import investigation_view, start_investigation
from packages.contracts.common.primitives import Identifier
from packages.contracts.operations.investigation import (
    InvestigationRequest,
    InvestigationStarted,
    InvestigationView,
)
from .auth import get_runtime
from .requests import strict_body
from .routes_resources import ControlActor, IdempotencyKey, NormalActor

router = APIRouter(prefix="/api/projects/{project_id}/incidents/{incident_id}", tags=["operations"])


@router.get("/investigation", response_model=InvestigationView, name="operations.investigation")
def investigation(request: Request, project_id: Identifier, incident_id: Identifier, actor: ControlActor):
    return investigation_view(get_runtime(request).pools.control, actor, project_id, incident_id)


@router.post(
    "/investigation",
    response_model=InvestigationStarted,
    name="operations.start_investigation",
    status_code=202,
)
def start(
    request: Request,
    project_id: Identifier,
    incident_id: Identifier,
    actor: NormalActor,
    idempotency_key: IdempotencyKey,
    body: InvestigationRequest = Depends(strict_body(InvestigationRequest)),
):
    return start_investigation(get_runtime(request).agents, actor, project_id, incident_id, body, idempotency_key)
