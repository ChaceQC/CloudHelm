"""Task-facing commands keep model execution in the existing worker queue."""

from fastapi import APIRouter, Depends, Request
from starlette.responses import JSONResponse

from packages.contracts.p0.decision_common import Identifier
from packages.contracts.p2.rework import (
    ReceiveReworkRequest, ResolveReworkRequest, ReworkIssueView,
    ReworkReceipt, ReworkResolutionReceipt, TaskReworkView,
)
from packages.contracts.p2.task_agent import (
    CancelAgentRunRequest, CancelAgentRunResult, StartReviewAgentRequest,
    StartTaskAgentRequest, StartVerificationAgentRequest, TaskAgentCommandResult,
    TaskAgentDiff, TaskAgentRunDetail, TaskAgentSummary,
)
from .auth import get_runtime
from .contracts import ApiErrorResponse
from .requests import strict_body
from .routes_tasks import ControlActor, IdempotencyKey, NormalActor

router = APIRouter(prefix="/api/tasks", tags=["task-agent"])

_AGENT_CMD_RESPONSES = {code: {"model": TaskAgentCommandResult | ApiErrorResponse} for code in (403, 404, 409, 422)}
_CANCEL_CMD_RESPONSES = {code: {"model": CancelAgentRunResult | ApiErrorResponse} for code in (403, 404, 409, 422)}


@router.post("/{task_id}/agent-runs", response_model=TaskAgentCommandResult, status_code=202,
             responses=_AGENT_CMD_RESPONSES)
def start_agent(request: Request, task_id: Identifier, actor: NormalActor, idempotency_key: IdempotencyKey,
                body: StartTaskAgentRequest = Depends(strict_body(StartTaskAgentRequest))):
    status, result = get_runtime(request).agents.start(actor, task_id, body, idempotency_key=idempotency_key)
    return JSONResponse(status_code=status, content=result.model_dump(mode="json"))


@router.post("/{task_id}/agent-runs/{run_id}/cancel", response_model=CancelAgentRunResult,
             responses=_CANCEL_CMD_RESPONSES)
def cancel_agent_run(
    request: Request, task_id: Identifier, run_id: Identifier, actor: ControlActor,
    idempotency_key: IdempotencyKey,
    body: CancelAgentRunRequest = Depends(strict_body(CancelAgentRunRequest)),
):
    status, result = get_runtime(request).agents.cancel_run(
        actor, task_id, run_id, body, idempotency_key=idempotency_key,
    )
    return JSONResponse(status_code=status, content=result.model_dump(mode="json"))


@router.post("/{task_id}/review-runs", response_model=TaskAgentCommandResult, status_code=202,
             responses=_AGENT_CMD_RESPONSES)
def start_review_agent(request: Request, task_id: Identifier, actor: NormalActor, idempotency_key: IdempotencyKey,
                       body: StartReviewAgentRequest = Depends(strict_body(StartReviewAgentRequest))):
    status, result = get_runtime(request).agents.start_review(actor, task_id, body, idempotency_key=idempotency_key)
    return JSONResponse(status_code=status, content=result.model_dump(mode="json"))


@router.post("/{task_id}/verification-runs", response_model=TaskAgentCommandResult, status_code=202,
             responses=_AGENT_CMD_RESPONSES)
def start_verification_agent(
    request: Request, task_id: Identifier, actor: NormalActor, idempotency_key: IdempotencyKey,
    body: StartVerificationAgentRequest = Depends(strict_body(StartVerificationAgentRequest)),
):
    status, result = get_runtime(request).agents.start_verification(
        actor, task_id, body, idempotency_key=idempotency_key,
    )
    return JSONResponse(status_code=status, content=result.model_dump(mode="json"))


@router.get("/{task_id}/agent-summary", response_model=TaskAgentSummary)
def query_agent_summary(request: Request, task_id: Identifier, actor: ControlActor):
    return get_runtime(request).agents.summary(actor, task_id)


@router.get("/{task_id}/agent-runs/{run_id}", response_model=TaskAgentRunDetail)
def query_agent_run(request: Request, task_id: Identifier, run_id: Identifier, actor: ControlActor):
    return get_runtime(request).agents.run_detail(actor, task_id, run_id)


@router.get("/{task_id}/agent-diff/{work_item_id}", response_model=TaskAgentDiff)
def query_diff(request: Request, task_id: Identifier, work_item_id: Identifier, actor: ControlActor):
    return get_runtime(request).agents.diff(actor, task_id, work_item_id)


@router.get("/{task_id}/rework", response_model=TaskReworkView)
def query_rework(request: Request, task_id: Identifier, actor: ControlActor):
    rows = get_runtime(request).rework.query(actor, task_id)
    return TaskReworkView(task_id=task_id, issues=tuple(ReworkIssueView.model_validate(item) for item in rows))


@router.post("/{task_id}/rework/receive", response_model=ReworkReceipt)
def receive_rework(request: Request, task_id: Identifier, actor: NormalActor, idempotency_key: IdempotencyKey,
                   body: ReceiveReworkRequest = Depends(strict_body(ReceiveReworkRequest))):
    return get_runtime(request).rework.receive(actor, task_id, body, idempotency_key=idempotency_key)


@router.post("/{task_id}/rework/resolve", response_model=ReworkResolutionReceipt)
def resolve_rework(request: Request, task_id: Identifier, actor: NormalActor, idempotency_key: IdempotencyKey,
                   body: ResolveReworkRequest = Depends(strict_body(ResolveReworkRequest))):
    return get_runtime(request).rework.resolve(actor, task_id, body, idempotency_key=idempotency_key)
