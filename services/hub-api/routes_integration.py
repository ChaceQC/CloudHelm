"""按项目分支分队列集成与审查 HTTP 路由，仅暴露固定标识，不暴露原始 Git 操作。"""

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Header, Query, Request

from modules.identity.actors import AuthenticatedActor
from packages.contracts.common.primitives import Identifier
from packages.contracts.integration.merge_queue import (
    AdvanceMergeRequest,
    EnqueueMergeRequest,
    IntegrationReview,
    MergeQueueEntry,
    MergeQueuePage,
    MergeQueueView,
    ReviewMergeRequest,
    TaskMergeQueueView,
)
from .auth import control_actor, get_runtime, normal_actor
from .requests import strict_body

router = APIRouter(prefix="/api", tags=["integration"])
NormalActor = Annotated[AuthenticatedActor, Depends(normal_actor)]
ControlActor = Annotated[AuthenticatedActor, Depends(control_actor)]
IdempotencyKey = Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=160)]
QueueStateFilter = Literal[
    "queued", "preparing", "awaiting_evidence", "applying", "merged", "conflict", "withdrawn", "all",
]


@router.post("/tasks/{task_id}/merge-queue", response_model=MergeQueueEntry, status_code=202)
def enqueue(request: Request, task_id: Identifier, actor: NormalActor, idempotency_key: IdempotencyKey,
            body: EnqueueMergeRequest = Depends(strict_body(EnqueueMergeRequest))):
    return get_runtime(request).merges.enqueue(actor, task_id, body, idempotency_key=idempotency_key)


@router.get("/projects/{project_id}/merge-queue", response_model=MergeQueuePage)
def queue(
    request: Request,
    project_id: Identifier,
    actor: ControlActor,
    source_id: Identifier | None = Query(default=None),
    target_branch: str | None = Query(default=None, min_length=1, max_length=200),
    state: QueueStateFilter | None = Query(default=None),
    cursor: int | None = Query(default=None, ge=0),
    limit: int = Query(default=50, ge=1, le=128),
):
    return get_runtime(request).merges.list(
        actor,
        project_id,
        source_id=source_id,
        target_branch=target_branch,
        state=state,
        cursor=cursor,
        limit=limit,
    )


@router.get("/tasks/{task_id}/merge-queue", response_model=TaskMergeQueueView)
def task_queue(request: Request, task_id: Identifier, actor: ControlActor):
    return get_runtime(request).merges.for_task(actor, task_id)


@router.get("/merge-queue/{entry_id}", response_model=MergeQueueView)
def status(request: Request, entry_id: Identifier, actor: ControlActor):
    return get_runtime(request).merges.query(actor, entry_id)


@router.post("/merge-queue/{entry_id}/review", response_model=IntegrationReview, status_code=201)
def review(request: Request, entry_id: Identifier, actor: NormalActor, idempotency_key: IdempotencyKey,
           body: ReviewMergeRequest = Depends(strict_body(ReviewMergeRequest))):
    return get_runtime(request).merges.review(actor, entry_id, body, idempotency_key=idempotency_key)


@router.post("/merge-queue/{entry_id}/advance", response_model=MergeQueueEntry, status_code=202)
def advance(request: Request, entry_id: Identifier, actor: NormalActor, idempotency_key: IdempotencyKey,
            body: AdvanceMergeRequest = Depends(strict_body(AdvanceMergeRequest))):
    return get_runtime(request).merges.advance(actor, entry_id, body, idempotency_key=idempotency_key)
