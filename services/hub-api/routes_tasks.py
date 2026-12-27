"""Task HTTP adapter; the domain application owns every command and control rule."""

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Header, Query, Request
from starlette.responses import JSONResponse

from modules.identity.actors import AuthenticatedActor
from modules.queries.application import QueryApplication
from packages.contracts.common.primitives import Identifier
from packages.contracts.integration.composition import ComposeCandidatesRequest
from packages.contracts.queries.pages import TaskPage
from packages.contracts.queries.sync import CursorToken
from packages.contracts.tasks.control import TaskCompletionReport
from packages.contracts.tasks.proposals import InterfaceProposalListView, ResolveInterfaceProposalRequest
from packages.contracts.tasks.requests import (
    AcceptWorkItemResultRequest,
    CancelTaskRequest,
    CompleteTaskRequest,
    CreateTaskRequest,
    DeleteTaskRequest,
    PauseTaskRequest,
    ReconcileTaskRequest,
    ResumeTaskRequest,
    StartTaskRequest,
)
from packages.contracts.tasks.results import TaskCommandResult, TaskCreateRejection, TaskView
from packages.contracts.tasks.work_plan import (
    ConsolidatePlanRequest,
    ExpandPlanRequest,
    ReviseWorkPlanRequest,
    SetWorkPlanRequest,
    TransferPathRequest,
)
from .auth import control_actor, get_runtime, normal_actor
from .contracts import ApiErrorResponse
from .requests import strict_body

router = APIRouter(tags=["tasks"])
NormalActor = Annotated[AuthenticatedActor, Depends(normal_actor)]
ControlActor = Annotated[AuthenticatedActor, Depends(control_actor)]
IdempotencyKey = Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=160)]
_COMMAND_RESPONSES = {
    **{code: {"model": TaskCommandResult} for code in (200, 201, 202)},
    **{code: {"model": TaskCommandResult | ApiErrorResponse} for code in (403, 404, 409, 422)},
}
_CREATE_RESPONSES = {
    **_COMMAND_RESPONSES,
    **{code: {"model": TaskCreateRejection | ApiErrorResponse} for code in (403, 404, 409, 422)},
}


def _queries(request: Request) -> QueryApplication:
    runtime = get_runtime(request)
    queries = getattr(runtime, "queries", None)
    return queries if queries is not None else QueryApplication(runtime.pools.normal, runtime.sync_epoch)


def _result(result):
    return JSONResponse(status_code=result.status_code, content=result.body.model_dump(mode="json"))


@router.get("/api/projects/{project_id}/tasks", response_model=TaskPage, name="tasks.list")
def task_list(
    request: Request,
    project_id: Identifier,
    actor: NormalActor,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    after: CursorToken | None = None,
    state: Annotated[str | None, Query(max_length=32)] = None,
    search: Annotated[str | None, Query(max_length=80)] = None,
):
    return _queries(request).list_tasks(
        actor,
        project_id,
        limit=limit,
        after=after,
        state=state,
        search=search,
    )


@router.post("/api/projects/{project_id}/tasks", response_model=TaskCommandResult, status_code=201,
             responses=_CREATE_RESPONSES, name="tasks.create")
def task_create(request: Request, project_id: Identifier, actor: NormalActor, idempotency_key: IdempotencyKey,
                body: CreateTaskRequest = Depends(strict_body(CreateTaskRequest))):
    return _result(get_runtime(request).tasks.create(actor, project_id, body, idempotency_key=idempotency_key))


@router.get("/api/tasks/{task_id}", response_model=TaskView, name="tasks.query")
def task_query(request: Request, task_id: Identifier, actor: ControlActor):
    return get_runtime(request).tasks.query(actor, task_id)


@router.get("/api/tasks/{task_id}/completion-report", response_model=TaskCompletionReport, name="tasks.report")
def task_report(request: Request, task_id: Identifier, actor: ControlActor):
    return get_runtime(request).tasks.report(actor, task_id)


@router.post("/api/tasks/{task_id}/start", response_model=TaskCommandResult, status_code=202,
             responses=_COMMAND_RESPONSES, name="tasks.start")
def task_start(request: Request, task_id: Identifier, actor: NormalActor, idempotency_key: IdempotencyKey,
               body: StartTaskRequest = Depends(strict_body(StartTaskRequest))):
    return _result(get_runtime(request).tasks.start(actor, task_id, body, idempotency_key=idempotency_key))


@router.post("/api/tasks/{task_id}/pause", response_model=TaskCommandResult, status_code=202,
             responses=_COMMAND_RESPONSES, name="tasks.pause")
def task_pause(request: Request, task_id: Identifier, actor: ControlActor, idempotency_key: IdempotencyKey,
               body: PauseTaskRequest = Depends(strict_body(PauseTaskRequest))):
    return _result(get_runtime(request).tasks.pause(actor, task_id, body, idempotency_key=idempotency_key))


@router.post("/api/tasks/{task_id}/resume", response_model=TaskCommandResult,
             responses=_COMMAND_RESPONSES, name="tasks.resume")
def task_resume(request: Request, task_id: Identifier, actor: ControlActor, idempotency_key: IdempotencyKey,
                body: ResumeTaskRequest = Depends(strict_body(ResumeTaskRequest))):
    return _result(get_runtime(request).tasks.resume(actor, task_id, body, idempotency_key=idempotency_key))


@router.post("/api/tasks/{task_id}/work-plan", response_model=TaskCommandResult,
             responses=_COMMAND_RESPONSES, name="tasks.set_work_plan")
def task_set_work_plan(request: Request, task_id: Identifier, actor: NormalActor, idempotency_key: IdempotencyKey,
                       body: SetWorkPlanRequest = Depends(strict_body(SetWorkPlanRequest))):
    return _result(get_runtime(request).tasks.set_work_plan(actor, task_id, body, idempotency_key=idempotency_key))


@router.post("/api/tasks/{task_id}/work-plan/revise", response_model=TaskCommandResult,
             responses=_COMMAND_RESPONSES, name="tasks.revise_work_plan")
def revise_work_plan(request: Request, task_id: Identifier, actor: NormalActor, idempotency_key: IdempotencyKey,
                     body: ReviseWorkPlanRequest = Depends(strict_body(ReviseWorkPlanRequest))):
    return _result(get_runtime(request).tasks.revise_work_plan(actor, task_id, body, idempotency_key=idempotency_key))


@router.post("/api/tasks/{task_id}/work-plan/expand", response_model=TaskCommandResult,
             responses=_COMMAND_RESPONSES, name="tasks.expand_plan")
def expand_plan(request: Request, task_id: Identifier, actor: NormalActor, idempotency_key: IdempotencyKey,
                body: ExpandPlanRequest = Depends(strict_body(ExpandPlanRequest))):
    return _result(get_runtime(request).tasks.expand_plan(actor, task_id, body, idempotency_key=idempotency_key))


@router.post("/api/tasks/{task_id}/work-plan/consolidate", response_model=TaskCommandResult,
             responses=_COMMAND_RESPONSES, name="tasks.consolidate_plan")
def consolidate_plan(request: Request, task_id: Identifier, actor: NormalActor, idempotency_key: IdempotencyKey,
                     body: ConsolidatePlanRequest = Depends(strict_body(ConsolidatePlanRequest))):
    return _result(get_runtime(request).tasks.consolidate_plan(actor, task_id, body, idempotency_key=idempotency_key))


@router.post("/api/tasks/{task_id}/work-plan/compose", response_model=TaskCommandResult, status_code=202,
             responses=_COMMAND_RESPONSES, name="tasks.compose_candidates")
def compose_candidates(request: Request, task_id: Identifier, actor: NormalActor, idempotency_key: IdempotencyKey,
                       body: ComposeCandidatesRequest = Depends(strict_body(ComposeCandidatesRequest))):
    return _result(get_runtime(request).tasks.compose_candidates(actor, task_id, body, idempotency_key=idempotency_key))


@router.post("/api/tasks/{task_id}/work-plan/transfer", response_model=TaskCommandResult,
             responses=_COMMAND_RESPONSES, name="tasks.transfer_path")
def task_transfer_path(request: Request, task_id: Identifier, actor: NormalActor, idempotency_key: IdempotencyKey,
                       body: TransferPathRequest = Depends(strict_body(TransferPathRequest))):
    return _result(get_runtime(request).tasks.transfer_path(actor, task_id, body, idempotency_key=idempotency_key))


@router.get("/api/tasks/{task_id}/interface-proposals", response_model=InterfaceProposalListView,
            name="tasks.list_interface_proposals")
def task_list_interface_proposals(
    request: Request,
    task_id: Identifier,
    actor: ControlActor,
    state: Annotated[Literal["all", "open", "decided"], Query()] = "all",
    limit: Annotated[int, Query(ge=1, le=64)] = 32,
):
    return get_runtime(request).tasks.list_interface_proposals(actor, task_id, state=state, limit=limit)


@router.post("/api/tasks/{task_id}/interface-proposals/{proposal_id}/resolve", response_model=TaskCommandResult,
             responses=_COMMAND_RESPONSES, name="tasks.resolve_interface_proposal")
def task_resolve_interface_proposal(
    request: Request,
    task_id: Identifier,
    proposal_id: Identifier,
    actor: NormalActor,
    idempotency_key: IdempotencyKey,
    body: ResolveInterfaceProposalRequest = Depends(strict_body(ResolveInterfaceProposalRequest)),
):
    return _result(get_runtime(request).tasks.resolve_interface_proposal(
        actor, task_id, proposal_id, body, idempotency_key=idempotency_key,
    ))


@router.post("/api/tasks/{task_id}/complete", response_model=TaskCommandResult,
             responses=_COMMAND_RESPONSES, name="tasks.complete")
def task_complete(request: Request, task_id: Identifier, actor: ControlActor, idempotency_key: IdempotencyKey,
                  body: CompleteTaskRequest = Depends(strict_body(CompleteTaskRequest))):
    return _result(get_runtime(request).tasks.complete(actor, task_id, body, idempotency_key=idempotency_key))


@router.post("/api/tasks/{task_id}/work-items/accept", response_model=TaskCommandResult,
             responses=_COMMAND_RESPONSES, name="tasks.accept_work_item")
def task_accept_work_item(request: Request, task_id: Identifier, actor: ControlActor, idempotency_key: IdempotencyKey,
                          body: AcceptWorkItemResultRequest = Depends(strict_body(AcceptWorkItemResultRequest))):
    return _result(get_runtime(request).tasks.accept_work_item(actor, task_id, body, idempotency_key=idempotency_key))


@router.post("/api/tasks/{task_id}/cancel", response_model=TaskCommandResult, status_code=202,
             responses=_COMMAND_RESPONSES, name="tasks.cancel")
def task_cancel(request: Request, task_id: Identifier, actor: ControlActor, idempotency_key: IdempotencyKey,
                body: CancelTaskRequest = Depends(strict_body(CancelTaskRequest))):
    return _result(get_runtime(request).tasks.cancel(actor, task_id, body, idempotency_key=idempotency_key))


@router.post("/api/tasks/{task_id}/reconcile", response_model=TaskCommandResult,
             responses=_COMMAND_RESPONSES, name="tasks.reconcile")
def task_reconcile(request: Request, task_id: Identifier, actor: ControlActor, idempotency_key: IdempotencyKey,
                   body: ReconcileTaskRequest = Depends(strict_body(ReconcileTaskRequest))):
    return _result(get_runtime(request).tasks.reconcile(actor, task_id, body, idempotency_key=idempotency_key))


@router.post("/api/tasks/{task_id}/delete", response_model=TaskCommandResult,
             responses=_COMMAND_RESPONSES, name="tasks.delete")
def task_delete(request: Request, task_id: Identifier, actor: ControlActor, idempotency_key: IdempotencyKey,
                body: DeleteTaskRequest = Depends(strict_body(DeleteTaskRequest))):
    return _result(get_runtime(request).tasks.delete(actor, task_id, body, idempotency_key=idempotency_key))
