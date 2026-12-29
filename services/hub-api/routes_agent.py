"""任务级 Agent 会话对话、工具 IO、跨 Run 实时流与专员命令路由。"""

import asyncio
import json
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse, StreamingResponse

from database.uow import DatabaseFailure
from modules.agent_runtime.session_timeline import (
    SESSION_STREAM_MAX_CURSOR,
    SessionStreamSubscription,
)
from modules.agent_runtime.stream_store import STREAM_READ_BATCH_LIMIT
from modules.common.errors import IdentityError, TaskBoundaryError
from packages.contracts.agent.sessions import (
    AgentSessionMessageResult,
    AgentSessionStreamStatus,
    AgentSessionTimelinePage,
    AgentToolIoView,
    DeleteAgentSessionRequest,
    DeleteAgentSessionResult,
    DeleteSessionMessageRequest,
    SendSessionMessageRequest,
    StartReviewAgentRequest,
    StartVerificationAgentRequest,
    StopAgentSessionRequest,
    StopAgentSessionResult,
    TaskAgentCommandResult,
    TaskAgentDiff,
    TaskAgentRunDetail,
    TaskAgentSummary,
    UpdateSessionMessageRequest,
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
_MESSAGE_CMD_RESPONSES = {
    code: {"model": AgentSessionMessageResult | ApiErrorResponse} for code in (403, 404, 409, 422)
}
_STOP_SESSION_RESPONSES = {
    202: {"model": StopAgentSessionResult},
    **{code: {"model": StopAgentSessionResult | ApiErrorResponse} for code in (403, 404, 409, 422)},
}
_DELETE_SESSION_RESPONSES = {
    code: {"model": DeleteAgentSessionResult | ApiErrorResponse} for code in (403, 404, 409, 422)
}

_NOTIFY_IDLE_BACKOFFS = (5.0, 8.0, 12.0)
_FALLBACK_IDLE_BACKOFFS = (1.0, 2.0, 4.0, 8.0)
_STREAM_MAX_DURATION_SECONDS = 25.0


def _sse_frame(event: str, value: dict) -> str:
    return "event: " + event + "\ndata: " + json.dumps(value, ensure_ascii=False, separators=(",", ":")) + "\n\n"


def _status_signature(status: AgentSessionStreamStatus):
    pending_signature = tuple(
        (
            item.input_id,
            item.mode,
            item.interrupt_streaming,
            item.state,
            item.content,
            item.updated_at.isoformat(),
        )
        for item in status.pending_inputs
    )
    metrics = status.metrics
    usage = metrics.session_usage if metrics is not None else None
    metrics_signature = (
        (
            metrics.context_tokens,
            metrics.context_window_tokens,
            metrics.context_usage_ratio,
            metrics.input_tokens,
            metrics.cached_input_tokens,
            metrics.cache_write_tokens,
            metrics.output_tokens,
            metrics.ttft_ms,
            metrics.generation_ms,
            metrics.output_tps,
            (
                usage.request_count,
                usage.known_usage_request_count,
                usage.unknown_usage_request_count,
                usage.input_tokens,
                usage.cached_input_tokens,
                usage.cache_write_tokens,
                usage.output_tokens,
                usage.total_tokens,
            )
            if usage is not None
            else None,
        )
        if metrics is not None
        else None
    )
    return (
        status.state,
        status.run_id,
        status.request_count,
        status.cursor,
        pending_signature,
        metrics_signature,
    )


async def _wait_session_idle(
    subscription: SessionStreamSubscription | None,
    seen_versions: tuple[int, int],
    idle_step: int,
    remaining: float,
) -> None:
    backoffs = _NOTIFY_IDLE_BACKOFFS if subscription is not None else _FALLBACK_IDLE_BACKOFFS
    wait_seconds = min(backoffs[min(idle_step, len(backoffs) - 1)], remaining)
    if wait_seconds <= 0:
        return
    if subscription is not None:
        await subscription.wait_since(seen_versions, wait_seconds)
    else:
        await asyncio.sleep(wait_seconds)


async def _stream_session_frames(
    request: Request,
    agents,
    actor: ControlActor,
    task_id: str,
    session_id: str,
    *,
    first_batch,
    subscription: SessionStreamSubscription | None,
    initial_versions: tuple[int, int],
):
    status = first_batch.status
    chunks = first_batch.chunks
    seen_versions = initial_versions
    cursor = status.cursor
    loop = asyncio.get_running_loop()
    deadline = loop.time() + _STREAM_MAX_DURATION_SECONDS
    last_status_at = loop.time()
    last_signature = _status_signature(status)
    idle_step = 0
    try:
        if getattr(first_batch, "reset_required", False):
            yield _sse_frame("reset", {
                "code": "stream_cursor_expired",
                "session_id": session_id,
                "cursor": status.cursor,
            })
            return
        for chunk in chunks:
            yield _sse_frame("chunk", chunk.model_dump(mode="json"))
        yield _sse_frame("status", status.model_dump(mode="json"))
        if first_batch.session_terminal:
            yield _sse_frame("done", status.model_dump(mode="json"))
            return
        while True:
            now = loop.time()
            if now >= deadline or await request.is_disconnected():
                return
            if len(chunks) < STREAM_READ_BATCH_LIMIT:
                await _wait_session_idle(subscription, seen_versions, idle_step, deadline - now)
                if await request.is_disconnected() or loop.time() >= deadline:
                    return
            if subscription is not None:
                seen_versions = subscription.version()
            try:
                batch = await run_in_threadpool(
                    agents.session_stream_batch, actor, task_id, session_id, after=cursor,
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
            if getattr(batch, "reset_required", False):
                yield _sse_frame("reset", {
                    "code": "stream_cursor_expired",
                    "session_id": session_id,
                    "cursor": batch.status.cursor,
                })
                return
            status, chunks = batch.status, batch.chunks
            cursor = status.cursor
            if chunks:
                idle_step = 0
                for chunk in chunks:
                    yield _sse_frame("chunk", chunk.model_dump(mode="json"))
            else:
                idle_step += 1
            sig = _status_signature(status)
            now = loop.time()
            if sig != last_signature or (now - last_status_at) >= 5.0:
                if sig != last_signature:
                    idle_step = 0
                yield _sse_frame("status", status.model_dump(mode="json"))
                last_signature = sig
                last_status_at = now
            if batch.session_terminal:
                yield _sse_frame("done", status.model_dump(mode="json"))
                return
    finally:
        if subscription is not None:
            subscription.close()


@router.get("/{task_id}/agent-sessions/{session_id}/timeline", response_model=AgentSessionTimelinePage)
def query_agent_session_timeline(
    request: Request,
    task_id: Identifier,
    session_id: Identifier,
    actor: ControlActor,
    after: Annotated[int | None, Query(ge=0, le=SESSION_STREAM_MAX_CURSOR)] = None,
    before: Annotated[int | None, Query(ge=1, le=SESSION_STREAM_MAX_CURSOR)] = None,
    tail: bool = False,
    limit: Annotated[int, Query(ge=1, le=256)] = 100,
):
    if after is not None and before is not None:
        raise TaskBoundaryError("request_schema_invalid", status_code=422)
    if tail and (after is not None or before is not None):
        raise TaskBoundaryError("request_schema_invalid", status_code=422)
    return get_runtime(request).agents.session_timeline(
        actor, task_id, session_id, after=after, before=before, tail=tail, limit=limit,
    )


@router.get(
    "/{task_id}/agent-sessions/{session_id}/stream",
    name="agent.session_stream",
    response_class=StreamingResponse,
    responses={
        200: {
            "content": {"text/event-stream": {}},
            "description": "agent-session-stream-r1 会话级实时事件流",
        },
    },
)
async def stream_agent_session(
    request: Request,
    task_id: Identifier,
    session_id: Identifier,
    actor: ControlActor,
    after: Annotated[int, Query(ge=0, le=SESSION_STREAM_MAX_CURSOR)] = 0,
):
    runtime = get_runtime(request)
    agents = runtime.agents
    notifier = getattr(runtime, "notifier", None)
    subscription = SessionStreamSubscription(notifier, session_id) if notifier is not None else None
    initial_versions = subscription.version() if subscription is not None else (0, 0)
    # 发送 SSE 响应头前先读取首批校验权限与会话归属，无权返回 403、找不到返回 404。
    try:
        first_batch = await run_in_threadpool(
            agents.session_stream_batch, actor, task_id, session_id, after=after,
        )
    except BaseException:
        if subscription is not None:
            subscription.close()
        raise
    if first_batch.session_terminal or getattr(first_batch, "reset_required", False):
        if subscription is not None:
            subscription.close()
            subscription = None
    elif subscription is not None and first_batch.project_id:
        subscription.add_keys((f"auth:{first_batch.project_id}",))

    return StreamingResponse(
        _stream_session_frames(
            request,
            agents,
            actor,
            task_id,
            session_id,
            first_batch=first_batch,
            subscription=subscription,
            initial_versions=initial_versions,
        ),
        media_type="text/event-stream",
        headers={"X-Accel-Buffering": "no"},
    )


@router.post(
    "/{task_id}/agent-sessions/{session_id}/messages",
    response_model=AgentSessionMessageResult,
    status_code=202,
    responses=_MESSAGE_CMD_RESPONSES,
)
def send_session_message(
    request: Request,
    task_id: Identifier,
    session_id: Identifier,
    actor: NormalActor,
    idempotency_key: IdempotencyKey,
    body: SendSessionMessageRequest = Depends(strict_body(SendSessionMessageRequest)),
):
    status, result = get_runtime(request).agents.send_message(
        actor, task_id, session_id, body, idempotency_key=idempotency_key,
    )
    return JSONResponse(status_code=status, content=result.model_dump(mode="json"))


@router.patch(
    "/{task_id}/agent-sessions/{session_id}/messages/{input_id}",
    response_model=AgentSessionMessageResult,
    responses=_MESSAGE_CMD_RESPONSES,
)
def update_session_message(
    request: Request,
    task_id: Identifier,
    session_id: Identifier,
    input_id: Identifier,
    actor: NormalActor,
    idempotency_key: IdempotencyKey,
    body: UpdateSessionMessageRequest = Depends(strict_body(UpdateSessionMessageRequest)),
):
    status, result = get_runtime(request).agents.update_message(
        actor, task_id, session_id, input_id, body, idempotency_key=idempotency_key,
    )
    return JSONResponse(status_code=status, content=result.model_dump(mode="json"))


@router.delete(
    "/{task_id}/agent-sessions/{session_id}/messages/{input_id}",
    response_model=AgentSessionMessageResult,
    responses=_MESSAGE_CMD_RESPONSES,
)
def delete_session_message(
    request: Request,
    task_id: Identifier,
    session_id: Identifier,
    input_id: Identifier,
    actor: NormalActor,
    idempotency_key: IdempotencyKey,
    body: DeleteSessionMessageRequest = Depends(strict_body(DeleteSessionMessageRequest)),
):
    status, result = get_runtime(request).agents.delete_message(
        actor, task_id, session_id, input_id, body, idempotency_key=idempotency_key,
    )
    return JSONResponse(status_code=status, content=result.model_dump(mode="json"))


@router.get("/{task_id}/agent-sessions/{session_id}/tools/{tool_call_id}", response_model=AgentToolIoView)
def query_agent_session_tool_io(
    request: Request,
    task_id: Identifier,
    session_id: Identifier,
    tool_call_id: Identifier,
    actor: ControlActor,
):
    return get_runtime(request).agents.session_tool_io(actor, task_id, session_id, tool_call_id)


@router.post(
    "/{task_id}/agent-sessions/{session_id}/stop",
    response_model=StopAgentSessionResult,
    responses=_STOP_SESSION_RESPONSES,
)
def stop_agent_session(
    request: Request,
    task_id: Identifier,
    session_id: Identifier,
    actor: ControlActor,
    idempotency_key: IdempotencyKey,
    body: StopAgentSessionRequest = Depends(strict_body(StopAgentSessionRequest)),
):
    status, result = get_runtime(request).agents.stop_session(
        actor, task_id, session_id, body, idempotency_key=idempotency_key,
    )
    return JSONResponse(status_code=status, content=result.model_dump(mode="json"))


@router.post(
    "/{task_id}/agent-sessions/{session_id}/delete",
    response_model=DeleteAgentSessionResult,
    responses=_DELETE_SESSION_RESPONSES,
)
def delete_agent_session(
    request: Request,
    task_id: Identifier,
    session_id: Identifier,
    actor: ControlActor,
    idempotency_key: IdempotencyKey,
    body: DeleteAgentSessionRequest = Depends(strict_body(DeleteAgentSessionRequest)),
):
    status, result = get_runtime(request).agents.delete_session(
        actor, task_id, session_id, body, idempotency_key=idempotency_key,
    )
    return JSONResponse(status_code=status, content=result.model_dump(mode="json"))


@router.post(
    "/{task_id}/review-runs",
    response_model=TaskAgentCommandResult,
    status_code=202,
    responses=_AGENT_CMD_RESPONSES,
)
def start_review_agent(
    request: Request,
    task_id: Identifier,
    actor: NormalActor,
    idempotency_key: IdempotencyKey,
    body: StartReviewAgentRequest = Depends(strict_body(StartReviewAgentRequest)),
):
    status, result = get_runtime(request).agents.start_review(actor, task_id, body, idempotency_key=idempotency_key)
    return JSONResponse(status_code=status, content=result.model_dump(mode="json"))


@router.post(
    "/{task_id}/verification-runs",
    response_model=TaskAgentCommandResult,
    status_code=202,
    responses=_AGENT_CMD_RESPONSES,
)
def start_verification_agent(
    request: Request,
    task_id: Identifier,
    actor: NormalActor,
    idempotency_key: IdempotencyKey,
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
def receive_rework(
    request: Request,
    task_id: Identifier,
    actor: NormalActor,
    idempotency_key: IdempotencyKey,
    body: ReceiveReworkRequest = Depends(strict_body(ReceiveReworkRequest)),
):
    return get_runtime(request).rework.receive(actor, task_id, body, idempotency_key=idempotency_key)


@router.post("/{task_id}/rework/resolve", response_model=ReworkResolutionReceipt)
def resolve_rework(
    request: Request,
    task_id: Identifier,
    actor: NormalActor,
    idempotency_key: IdempotencyKey,
    body: ResolveReworkRequest = Depends(strict_body(ResolveReworkRequest)),
):
    return get_runtime(request).rework.resolve(actor, task_id, body, idempotency_key=idempotency_key)
