"""故障修复的预算申请、审批和费用查询。"""

from fastapi import APIRouter, Depends, Request

from modules.operations.budget import change_budget, read_budgets
from packages.contracts.common.primitives import Identifier
from packages.contracts.operations.controls import (
    EmergencyBudget,
    EmergencyBudgetDecision,
    EmergencyBudgetList,
    EmergencyBudgetRequest,
)
from .auth import get_runtime
from .requests import strict_body
from .routes_resources import ControlActor, IdempotencyKey, NormalActor

router = APIRouter(prefix="/api/projects/{project_id}/incidents/{incident_id}/budgets", tags=["operations"])


@router.get("", response_model=EmergencyBudgetList, name="operations.budgets")
def budgets(request: Request, project_id: Identifier, incident_id: Identifier, actor: ControlActor):
    return read_budgets(get_runtime(request).pools.control, actor, project_id, incident_id)


@router.post("", response_model=EmergencyBudget, status_code=201, name="operations.request_budget")
def request_budget(request: Request, project_id: Identifier, incident_id: Identifier, actor: NormalActor,
                   idempotency_key: IdempotencyKey,
                   body: EmergencyBudgetRequest = Depends(strict_body(EmergencyBudgetRequest))):
    return change_budget(get_runtime(request).pools.normal, actor, project_id, incident_id, idempotency_key, body)


@router.post("/{budget_id}/decision", response_model=EmergencyBudget, name="operations.decide_budget")
def decide_budget(request: Request, project_id: Identifier, incident_id: Identifier, budget_id: Identifier,
                  actor: NormalActor, idempotency_key: IdempotencyKey,
                  body: EmergencyBudgetDecision = Depends(strict_body(EmergencyBudgetDecision))):
    return change_budget(get_runtime(request).pools.normal, actor, project_id, incident_id, idempotency_key,
                         body, budget_id=budget_id)
