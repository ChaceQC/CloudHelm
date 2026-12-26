"""查看指定项目和服务的历史运行证据窗口、近期日志尾部与实时日志 SSE 流。"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
import json
from typing import Annotated

from fastapi import APIRouter, Path, Query, Request
from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse, StreamingResponse

from database.uow import DatabaseFailure, UnitOfWork
from modules.collaboration.errors import TaskBoundaryError
from modules.delivery.deployment_application import delivery_context
from modules.identity.errors import IdentityError
from modules.operations.evidence import read_service_logs_batch, read_window, tail_service_logs
from packages.contracts.common.primitives import Identifier
from packages.contracts.operations.evidence import (
    EvidenceWindow,
    LogLevel,
    LogStream,
    Service,
    ServiceLogTailResponse,
)
from .auth import get_runtime
from .routes_resources import ControlActor

router = APIRouter(prefix="/api/projects/{project_id}", tags=["operations"])

_SSE_POLL_SECONDS = 1.0
_SSE_HEARTBEAT_SECONDS = 10.0
_SSE_MAX_DURATION_SECONDS = 300.0


def _sse_frame(event: str, payload: dict[str, object]) -> str:
    return "event: " + event + "\ndata: " + json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n\n"


@router.get(
    "/environments/{binding_id}/evidence/{service}/{minutes}/{end_epoch}",
    response_model=EvidenceWindow,
    name="operations.evidence",
)
def evidence(
    request: Request,
    project_id: Identifier,
    binding_id: Identifier,
    service: Service,
    minutes: Annotated[int, Path(ge=1, le=120)],
    end_epoch: Annotated[int, Path(ge=0, le=253402300799)],
    actor: ControlActor,
):
    with UnitOfWork(get_runtime(request).pools.control) as uow:
        delivery_context(uow, actor, project_id, "resource.read")
        return read_window(uow.connection, project_id, binding_id, service, minutes, end_epoch)


def _fetch_tail(
    engine,
    actor,
    project_id: str,
    binding_id: str,
    service: Service,
    *,
    tail: int,
    level: LogLevel | None,
    stream: LogStream | None,
) -> ServiceLogTailResponse:
    with UnitOfWork(engine) as uow:
        delivery_context(uow, actor, project_id, "resource.read")
        return tail_service_logs(
            uow.connection,
            project_id,
            binding_id,
            service,
            tail=tail,
            level=level,
            stream=stream,
        )


def _fetch_stream_batch(
    engine,
    actor,
    project_id: str,
    binding_id: str,
    service: Service,
    *,
    tail: int,
    after_batch_at: datetime | None,
    seen_batches: set[datetime],
    level: LogLevel | None,
    stream: LogStream | None,
) -> tuple[ServiceLogTailResponse, datetime | None, tuple[datetime, ...]]:
    with UnitOfWork(engine) as uow:
        delivery_context(uow, actor, project_id, "resource.read")
        return read_service_logs_batch(
            uow.connection,
            project_id,
            binding_id,
            service,
            tail=tail,
            after_batch_at=after_batch_at,
            seen_batches=seen_batches,
            level=level,
            stream=stream,
        )


@router.get(
    "/environments/{binding_id}/services/{service}/logs",
    name="operations.service_logs",
    response_model=None,
    responses={
        200: {
            "model": ServiceLogTailResponse,
            "content": {
                "application/json": {},
                "text/event-stream": {},
            },
            "description": "服务脱敏日志尾部查询或实时 SSE 日志流",
        },
    },
)
async def service_logs(
    request: Request,
    project_id: Identifier,
    binding_id: Identifier,
    service: Service,
    actor: ControlActor,
    tail: Annotated[int, Query(ge=1, le=1000)] = 200,
    follow: bool = False,
    level: LogLevel | None = Query(default=None),
    stream: LogStream | None = Query(default=None),
):
    engine = get_runtime(request).pools.control
    if not follow:
        result = await run_in_threadpool(
            _fetch_tail,
            engine,
            actor,
            project_id,
            binding_id,
            service,
            tail=tail,
            level=level,
            stream=stream,
        )
        return JSONResponse(content=result.model_dump(mode="json"))

    # 先在发送 SSE 响应头前完成权限与归属校验，确保无权或绑定不存在时正常返回 401/403/404。
    seen_batches: set[datetime] = set()
    first_batch, cursor, batch_times = await run_in_threadpool(
        _fetch_stream_batch,
        engine,
        actor,
        project_id,
        binding_id,
        service,
        tail=tail,
        after_batch_at=None,
        seen_batches=seen_batches,
        level=level,
        stream=stream,
    )
    seen_batches.update(batch_times)

    async def generate():
        nonlocal cursor
        loop = asyncio.get_running_loop()
        deadline = loop.time() + _SSE_MAX_DURATION_SECONDS
        last_heartbeat = loop.time()

        for line in first_batch.lines:
            yield _sse_frame("log", line.model_dump(mode="json"))

        while True:
            now_mono = loop.time()
            if now_mono >= deadline:
                yield _sse_frame("end", {"reason": "timeout", "at": datetime.now(UTC).isoformat()})
                return
            if await request.is_disconnected():
                return

            await asyncio.sleep(_SSE_POLL_SECONDS)
            if await request.is_disconnected():
                return

            try:
                batch, next_cursor, next_batches = await run_in_threadpool(
                    _fetch_stream_batch,
                    engine,
                    actor,
                    project_id,
                    binding_id,
                    service,
                    tail=tail,
                    after_batch_at=cursor,
                    seen_batches=seen_batches,
                    level=level,
                    stream=stream,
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

            seen_batches.update(next_batches)
            cursor = next_cursor
            for line in batch.lines:
                yield _sse_frame("log", line.model_dump(mode="json"))

            now_mono = loop.time()
            if now_mono - last_heartbeat >= _SSE_HEARTBEAT_SECONDS:
                yield _sse_frame("heartbeat", {"at": datetime.now(UTC).isoformat()})
                last_heartbeat = now_mono

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={"X-Accel-Buffering": "no"},
    )
