"""项目首页概览、待办聚合与基于 PostgreSQL LISTEN/NOTIFY 唤醒的有限期同步事件流。"""

import asyncio
import json
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from starlette.concurrency import run_in_threadpool
from starlette.responses import StreamingResponse

from database.notifications import SYNC_EVENTS_CHANNEL
from database.uow import DatabaseFailure
from modules.collaboration.errors import TaskBoundaryError
from modules.identity.actors import AuthenticatedActor
from modules.identity.errors import IdentityError
from modules.queries.application import QueryApplication
from modules.sync.application import SyncApplication
from modules.sync.errors import SyncBoundaryError
from packages.contracts.common.primitives import Identifier
from packages.contracts.queries.inbox import ProjectInbox
from packages.contracts.queries.overview import ProjectOverview
from .auth import get_runtime, normal_actor

router = APIRouter(prefix="/api/projects/{project_id}", tags=["sync"])
NormalActor = Annotated[AuthenticatedActor, Depends(normal_actor)]

_NOTIFY_IDLE_BACKOFFS = (4.0, 8.0, 12.0)
_FALLBACK_POLL_INTERVAL = 2.0
_STREAM_MAX_DURATION_SECONDS = 25.0


def _queries(request: Request) -> QueryApplication:
    runtime = get_runtime(request)
    queries = getattr(runtime, "queries", None)
    if queries is not None:
        return queries
    return QueryApplication(runtime.pools.normal, runtime.sync_epoch)


def _sync_application(request: Request) -> SyncApplication:
    runtime = get_runtime(request)
    return SyncApplication(runtime.pools.normal, runtime.sync_epoch)


@router.get("/overview", response_model=ProjectOverview, name="queries.overview")
def overview(request: Request, project_id: Identifier, actor: NormalActor):
    return _queries(request).overview(actor, project_id)


@router.get("/inbox", response_model=ProjectInbox, name="queries.inbox")
def inbox(request: Request, project_id: Identifier, actor: NormalActor):
    return _queries(request).inbox(actor, project_id)


def _frame(event: str, value: dict) -> str:
    return "event: " + event + "\ndata: " + json.dumps(value, separators=(",", ":")) + "\n\n"


async def _wait_idle(subscription, seen_version: int, idle_step: int, remaining: float) -> bool:
    if subscription is not None:
        timeout = min(_NOTIFY_IDLE_BACKOFFS[min(idle_step, len(_NOTIFY_IDLE_BACKOFFS) - 1)], remaining)
        if timeout <= 0:
            return False
        return await subscription.wait_since(seen_version, timeout)
    delay = min(_FALLBACK_POLL_INTERVAL, remaining)
    if delay > 0:
        await asyncio.sleep(delay)
    return False


@router.get(
    "/events",
    name="sync.events",
    response_class=StreamingResponse,
    responses={200: {"content": {"text/event-stream": {}}, "description": "sync-r1 invalidation batches"}},
)
async def events(
    request: Request,
    project_id: Identifier,
    actor: NormalActor,
    stream_id: Identifier,
    after: Annotated[int, Query(ge=0, le=9007199254740991)],
    permission_revision: Annotated[int, Query(ge=0, le=9007199254740991)],
):
    runtime = get_runtime(request)
    application = _sync_application(request)
    notifier = getattr(runtime, "notifier", None)
    subscription = (
        notifier.subscribe(SYNC_EVENTS_CHANNEL, (project_id, "*"))
        if notifier is not None
        else None
    )
    seen_version = subscription.version if subscription is not None else 0
    # 发送 SSE 响应头前先完成鉴权与游标校验，异常时返回标准 HTTP 状态码。
    try:
        first = await run_in_threadpool(application.poll, actor, project_id, stream_id, after, permission_revision)
    except BaseException:
        if subscription is not None:
            subscription.close()
        raise

    async def generate():
        nonlocal seen_version
        batch = first
        loop = asyncio.get_running_loop()
        deadline = loop.time() + _STREAM_MAX_DURATION_SECONDS
        idle_step = 0
        try:
            yield _frame("batch", batch.model_dump(mode="json"))
            while True:
                now = loop.time()
                if now >= deadline or await request.is_disconnected():
                    return
                notified = await _wait_idle(subscription, seen_version, idle_step, deadline - now)
                if loop.time() >= deadline or await request.is_disconnected():
                    return
                if subscription is not None:
                    seen_version = subscription.version
                try:
                    # 收到项目通知后先由进程级单飞协调器搬运一次，再让各在线连接并行只读 poll。
                    if notified:
                        await run_in_threadpool(application.drain_project, project_id)
                    batch = await run_in_threadpool(
                        application.poll, actor, project_id, stream_id, batch.cursor, permission_revision,
                    )
                except IdentityError:
                    yield _frame("access_revoked", {"code": "authorization_changed"})
                    return
                except (SyncBoundaryError, TaskBoundaryError) as error:
                    yield _frame("reset", {"code": error.code})
                    return
                except DatabaseFailure:
                    yield _frame("unavailable", {"code": "sync_unavailable"})
                    return
                if batch.events:
                    idle_step = 0
                else:
                    idle_step += 1
                yield _frame("batch", batch.model_dump(mode="json"))
        finally:
            if subscription is not None:
                subscription.close()

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={"X-Accel-Buffering": "no"},
    )
