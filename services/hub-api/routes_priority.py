"""批准故障修复任务优先入队，按可选修复任务查看优先排队与共享主机占用。"""

from fastapi import APIRouter, Depends, Query, Request

from modules.operations.priority import approve_priority, priority_overview
from packages.contracts.common.primitives import Identifier
from packages.contracts.operations.controls import EmergencyPriority, PriorityApproval, PriorityOverview
from .auth import get_runtime
from .requests import strict_body
from .routes_resources import ControlActor, IdempotencyKey, NormalActor

router = APIRouter(prefix="/api/projects/{project_id}/incidents/{incident_id}", tags=["operations"])


@router.get("/priority", response_model=PriorityOverview, name="operations.priority")
def overview(
    request: Request,
    project_id: Identifier,
    incident_id: Identifier,
    actor: ControlActor,
    task_id: Identifier | None = Query(default=None),
):
    return priority_overview(get_runtime(request).pools.control, actor, project_id, incident_id, task_id=task_id)


@router.post("/priority", response_model=EmergencyPriority, status_code=201, name="operations.approve_priority")
def approve(
    request: Request,
    project_id: Identifier,
    incident_id: Identifier,
    actor: NormalActor,
    idempotency_key: IdempotencyKey,
    body: PriorityApproval = Depends(strict_body(PriorityApproval)),
):
    return approve_priority(get_runtime(request).pools.normal, actor, project_id, incident_id, body, idempotency_key)
