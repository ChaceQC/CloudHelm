"""Task-facing commands keep model execution in the existing worker queue."""

import asyncio
import json
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse, StreamingResponse

from database.notifications import AGENT_STREAM_CHANNEL
from database.uow import DatabaseFailure
from modules.agent_runtime.stream_store import AgentRunStreamBatch, MAX_STREAM_CHUNKS, STREAM_READ_BATCH_LIMIT
from modules.collaboration.errors import TaskBoundaryError
from modules.identity.errors import IdentityError
from packages.contracts.agent.sessions import (
    CancelAgentRunRequest,
    CancelAgentRunResult,
    DeleteAgentSessionRequest,
    DeleteAgentSessionResult,
    StartReviewAgentRequest,
    StartTaskAgentRequest,
    StartVerificationAgentRequest,
    TaskAgentCommandResult,
    TaskAgentDiff,
    TaskAgentRunDetail,
    TaskAgentSummary,
)
from packages.contracts.common.primitives import Identifier
from packages.contracts.tasks.rework import (
    ReceiveReworkRequest,
    ResolveReworkRequest,
    ReworkIssueView,
    ReworkReceipt,
    ReworkResolutionReceipt,
    TaskReworkView,
)
from .auth import get_runtime
from .contracts import ApiErrorResponse
from .requests import strict_body
from .routes_tasks import ControlActor, IdempotencyKey, NormalActor

router = APIRouter(prefix="/api/tasks", tags=["task-agent"])

_AGENT_CMD_RESPONSES = {code: {"model": TaskAgentCommandResult | ApiErrorResponse} for code in (403, 404, 409, 422)}
_CANCEL_CMD_RESPONSES = {code: {"model": CancelAgentRunResult | ApiErrorResponse} for code in (403, 404, 409, 422)}
_DELETE_SESSION_RESPONSES = {
    code: {"model": DeleteAgentSessionResult | ApiErrorResponse} for code in (403, 404, 409, 422)
}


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


@router.post("/{task_id}/agent-sessions/{session_id}/delete", response_model=DeleteAgentSessionResult,
             responses=_DELETE_SESSION_RESPONSES)
def delete_agent_session(
    request: Request, task_id: Identifier, session_id: Identifier, actor: ControlActor,
    idempotency_key: IdempotencyKey,
    body: DeleteAgentSessionRequest = Depends(strict_body(DeleteAgentSessionRequest)),
):
    status, result = get_runtime(request).agents.delete_session(
        actor, task_id, session_id, body, idempotency_key=idempotency_key,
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


_NOTIFY_IDLE_BACKOFFS = (5.0, 8.0, 12.0)
_FALLBACK_IDLE_BACKOFFS = (1.0, 2.0, 4.0, 8.0)
_TERMINAL_RUN_STATES = frozenset({"succeeded", "failed", "interrupted"})
_STREAM_MAX_DURATION_SECONDS = 25.0


def _sse_frame(event: str, value: dict) -> str:
    return "event: " + event + "\ndata: " + json.dumps(value, ensure_ascii=False, separators=(",", ":")) + "\n\n"


def _unpack_stream_batch(batch):
    if isinstance(batch, AgentRunStreamBatch):
        return batch.status, batch.chunks, batch.project_id
    status, chunks = batch
    return status, chunks, getattr(batch, "project_id", None)


def _is_terminal_drained(status, chunks) -> bool:
    return status.state in _TERMINAL_RUN_STATES and len(chunks) < STREAM_READ_BATCH_LIMIT


async def _wait_stream_idle(subscription, seen_version: int, idle_step: int, remaining: float) -> None:
    backoffs = _NOTIFY_IDLE_BACKOFFS if subscription is not None else _FALLBACK_IDLE_BACKOFFS
    wait_seconds = min(backoffs[min(idle_step, len(backoffs) - 1)], remaining)
    if wait_seconds <= 0:
        return
    if subscription is not None:
        await subscription.wait_since(seen_version, wait_seconds)
    else:
        await asyncio.sleep(wait_seconds)


@router.get("/{task_id}/agent-runs/{run_id}", response_model=TaskAgentRunDetail)
def query_agent_run(request: Request, task_id: Identifier, run_id: Identifier, actor: ControlActor):
    return get_runtime(request).agents.run_detail(actor, task_id, run_id)


async def _stream_run_frames(
    request: Request,
    agents,
    actor: ControlActor,
    task_id: str,
    run_id: str,
    *,
    first_status,
    first_chunks,
    subscription,
    initial_version: int,
):
    status, chunks = first_status, first_chunks
    seen_version = initial_version
    cursor = status.cursor
    loop = asyncio.get_running_loop()
    deadline = loop.time() + _STREAM_MAX_DURATION_SECONDS
    last_status_at = loop.time()
    last_signature = (status.state, status.request_count, cursor)
    idle_step = 0
    try:
        for chunk in chunks:
            yield _sse_frame("chunk", chunk.model_dump(mode="json"))
        yield _sse_frame("status", status.model_dump(mode="json"))
        if _is_terminal_drained(status, chunks):
            yield _sse_frame("done", status.model_dump(mode="json"))
            return
        while True:
            now = loop.time()
            if now >= deadline or await request.is_disconnected():
                return
            if len(chunks) < STREAM_READ_BATCH_LIMIT:
                await _wait_stream_idle(subscription, seen_version, idle_step, deadline - now)
                if await request.is_disconnected() or loop.time() >= deadline:
                    return
            if subscription is not None:
                seen_version = subscription.version
            try:
                batch = await run_in_threadpool(
                    agents.stream_batch, actor, task_id, run_id, after=cursor,
                )
            except IdentityError:
                yield _sse_frame("access_revoked", {"code": "authorization_changed"})
                return
            except TaskBoundaryError as error:
                yield _sse_frame("unavailable", {"code": error.code})
                return
            except DatabaseFailure:
                yield _sse_frame("unavailable", {"code": "stream_unavailable"})
                return
            status, chunks, _ = _unpack_stream_batch(batch)
            cursor = status.cursor
            if chunks:
                idle_step = 0
                for chunk in chunks:
                    yield _sse_frame("chunk", chunk.model_dump(mode="json"))
            else:
                idle_step += 1
            sig = (status.state, status.request_count, cursor)
            now = loop.time()
            if sig != last_signature or (now - last_status_at) >= 5.0:
                yield _sse_frame("status", status.model_dump(mode="json"))
                last_signature = sig
                last_status_at = now
            if _is_terminal_drained(status, chunks):
                yield _sse_frame("done", status.model_dump(mode="json"))
                return
    finally:
        if subscription is not None:
            subscription.close()


@router.get(
    "/{task_id}/agent-runs/{run_id}/stream",
    name="agent.run_stream",
    response_class=StreamingResponse,
    responses={
        200: {
            "content": {"text/event-stream": {}},
            "description": "agent-stream-r1 finite live display SSE stream (non-authoritative)",
        },
    },
)
async def stream_agent_run(
    request: Request,
    task_id: Identifier,
    run_id: Identifier,
    actor: ControlActor,
    after: Annotated[int, Query(ge=0, le=MAX_STREAM_CHUNKS)] = 0,
):
    runtime = get_runtime(request)
    agents = runtime.agents
    notifier = getattr(runtime, "notifier", None)
    subscription = notifier.subscribe(AGENT_STREAM_CHANNEL, (run_id, "auth:*")) if notifier is not None else None
    initial_version = subscription.version if subscription is not None else 0
    # 发送 SSE 响应头前先校验权限与归属，保证无权或不存在时返回标准 HTTP 状态码。
    try:
        first_batch = await run_in_threadpool(
            agents.stream_batch, actor, task_id, run_id, after=after,
        )
    except BaseException:
        if subscription is not None:
            subscription.close()
        raise
    first_status, first_chunks, project_id = _unpack_stream_batch(first_batch)
    if _is_terminal_drained(first_status, first_chunks):
        if subscription is not None:
            subscription.close()
            subscription = None
    elif subscription is not None and project_id:
        subscription.add_keys((f"auth:{project_id}",))

    return StreamingResponse(
        _stream_run_frames(
            request,
            agents,
            actor,
            task_id,
            run_id,
            first_status=first_status,
            first_chunks=first_chunks,
            subscription=subscription,
            initial_version=initial_version,
        ),
        media_type="text/event-stream",
        headers={"X-Accel-Buffering": "no"},
    )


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
