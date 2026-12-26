"""项目内的多探针配置、可配置通知渠道、通知策略与故障处理接口。"""

from __future__ import annotations

from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, Depends, Header, Query, Request

from modules.operations.application import (
    create_notification_channel,
    delete_notification_channel,
    list_notification_channels,
    remove_probe_policy,
    respond,
    save_policy,
    test_notification_channel,
)
from modules.operations.queries import (
    environment_view,
    incident_detail,
    incident_responses,
)
from modules.queries.application import QueryApplication
from packages.contracts.common.primitives import Identifier
from packages.contracts.operations.incidents import (
    CreateNotificationChannelRequest,
    IncidentAction,
    IncidentActionResult,
    IncidentDetail,
    NotificationChannelListView,
    NotificationChannelView,
    NotificationOverview,
    NotificationPolicyRevision,
    NotificationSettings,
    NotificationTestResult,
)
from packages.contracts.operations.probes import ProbeOverview, ProbePolicyRevision, ProbeSettings, ProbeTrial
from packages.contracts.operations.responses import IncidentResponseList
from packages.contracts.queries.pages import IncidentPage
from packages.contracts.queries.project_operations import (
    ProjectOperationDetailView,
    ProjectOperationKind,
    ProjectOperationListView,
)
from packages.contracts.queries.sync import CursorToken
from .auth import get_runtime
from .requests import MAX_NOTIFICATION_CHANNEL_BODY_BYTES, strict_body
from .routes_resources import ControlActor, IdempotencyKey, NormalActor

router = APIRouter(prefix="/api/projects/{project_id}", tags=["operations"])
OptionalIdempotencyKey = Annotated[str | None, Header(alias="Idempotency-Key", min_length=1, max_length=160)]


def _queries(request: Request) -> QueryApplication:
    runtime = get_runtime(request)
    queries = getattr(runtime, "queries", None)
    return queries if queries is not None else QueryApplication(runtime.pools.normal, runtime.sync_epoch)


@router.get("/environments/{binding_id}/probes", response_model=ProbeOverview, name="operations.probes")
def probes(request: Request, project_id: Identifier, binding_id: Identifier, actor: ControlActor):
    return environment_view(get_runtime(request).pools.control, actor, project_id, binding_id)


@router.post(
    "/environments/{binding_id}/probes",
    response_model=ProbePolicyRevision,
    status_code=201,
    name="operations.save_probe",
)
def save_probe(
    request: Request,
    project_id: Identifier,
    binding_id: Identifier,
    actor: NormalActor,
    idempotency_key: IdempotencyKey,
    body: ProbeSettings = Depends(strict_body(ProbeSettings)),
):
    return save_policy(get_runtime(request).pools.normal, actor, project_id, binding_id, body, idempotency_key)


@router.post(
    "/environments/{binding_id}/probes/{probe_key}/delete",
    response_model=ProbePolicyRevision,
    name="operations.delete_probe",
)
def delete_probe(
    request: Request,
    project_id: Identifier,
    binding_id: Identifier,
    probe_key: Identifier,
    actor: NormalActor,
    idempotency_key: OptionalIdempotencyKey = None,
):
    key = idempotency_key or f"probe-delete-{binding_id}-{probe_key}-{uuid4().hex}"
    return remove_probe_policy(
        get_runtime(request).pools.normal,
        actor,
        project_id,
        binding_id,
        probe_key,
        key,
    )


@router.post(
    "/environments/{binding_id}/probes/trials",
    response_model=ProbeTrial,
    status_code=202,
    name="operations.trial",
)
def trial(
    request: Request,
    project_id: Identifier,
    binding_id: Identifier,
    actor: NormalActor,
    idempotency_key: IdempotencyKey,
    body: ProbeSettings = Depends(strict_body(ProbeSettings)),
):
    return save_policy(
        get_runtime(request).pools.normal,
        actor,
        project_id,
        binding_id,
        body,
        idempotency_key,
        trial=True,
    )


@router.get(
    "/environments/{binding_id}/notification-channels",
    response_model=NotificationChannelListView,
    name="operations.notification_channels.list",
)
def get_notification_channels(
    request: Request,
    project_id: Identifier,
    binding_id: Identifier,
    actor: ControlActor,
):
    return list_notification_channels(get_runtime(request).pools.control, actor, project_id, binding_id)


@router.post(
    "/environments/{binding_id}/notification-channels",
    response_model=NotificationChannelView,
    status_code=201,
    name="operations.notification_channels.create",
)
def post_notification_channel(
    request: Request,
    project_id: Identifier,
    binding_id: Identifier,
    actor: NormalActor,
    body: CreateNotificationChannelRequest = Depends(
        strict_body(CreateNotificationChannelRequest, max_bytes=MAX_NOTIFICATION_CHANNEL_BODY_BYTES),
    ),
):
    return create_notification_channel(get_runtime(request).pools.normal, actor, project_id, binding_id, body)


@router.post(
    "/environments/{binding_id}/notification-channels/{channel_id}/delete",
    response_model=NotificationChannelView,
    name="operations.notification_channels.delete",
)
def remove_notification_channel(
    request: Request,
    project_id: Identifier,
    binding_id: Identifier,
    channel_id: Identifier,
    actor: NormalActor,
):
    return delete_notification_channel(
        get_runtime(request).pools.normal,
        actor,
        project_id,
        binding_id,
        channel_id,
    )


@router.post(
    "/environments/{binding_id}/notification-channels/{channel_id}/test",
    response_model=NotificationTestResult,
    name="operations.notification_channels.test",
)
def run_notification_channel_test(
    request: Request,
    project_id: Identifier,
    binding_id: Identifier,
    channel_id: Identifier,
    actor: NormalActor,
):
    return test_notification_channel(
        get_runtime(request).pools.normal,
        actor,
        project_id,
        binding_id,
        channel_id,
    )


@router.get(
    "/environments/{binding_id}/notification-policy",
    response_model=NotificationOverview,
    name="operations.policy",
)
def policy(request: Request, project_id: Identifier, binding_id: Identifier, actor: ControlActor):
    return environment_view(get_runtime(request).pools.control, actor, project_id, binding_id, notifications=True)


@router.post(
    "/environments/{binding_id}/notification-policy",
    response_model=NotificationPolicyRevision,
    status_code=201,
    name="operations.save_policy",
)
def save_notification_policy(
    request: Request,
    project_id: Identifier,
    binding_id: Identifier,
    actor: NormalActor,
    idempotency_key: IdempotencyKey,
    body: NotificationSettings = Depends(strict_body(NotificationSettings)),
):
    return save_policy(get_runtime(request).pools.normal, actor, project_id, binding_id, body, idempotency_key)


@router.get("/incidents", response_model=IncidentPage, name="operations.incidents")
def incidents(
    request: Request,
    project_id: Identifier,
    actor: NormalActor,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    after: CursorToken | None = None,
    state: Annotated[str | None, Query(max_length=32)] = None,
    binding_id: Identifier | None = None,
):
    return _queries(request).list_incidents(
        actor,
        project_id,
        limit=limit,
        after=after,
        state=state,
        binding_id=binding_id,
    )


@router.get("/incidents/{incident_id}", response_model=IncidentDetail, name="operations.incident")
def detail(request: Request, project_id: Identifier, incident_id: Identifier, actor: ControlActor):
    return incident_detail(get_runtime(request).pools.control, actor, project_id, incident_id)


@router.get(
    "/incidents/{incident_id}/responses",
    response_model=IncidentResponseList,
    name="operations.incident_responses",
)
def list_responses(request: Request, project_id: Identifier, incident_id: Identifier, actor: ControlActor):
    return incident_responses(get_runtime(request).pools.control, actor, project_id, incident_id)


@router.post("/incidents/{incident_id}/actions", response_model=IncidentActionResult, name="operations.respond")
def action(
    request: Request,
    project_id: Identifier,
    incident_id: Identifier,
    actor: NormalActor,
    idempotency_key: IdempotencyKey,
    body: IncidentAction = Depends(strict_body(IncidentAction)),
):
    return respond(get_runtime(request).pools.normal, actor, project_id, incident_id, body, idempotency_key)


@router.get("/operations", response_model=ProjectOperationListView, name="operations.project.list")
def project_operations(
    request: Request,
    project_id: Identifier,
    actor: NormalActor,
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
    after: CursorToken | None = None,
    kind: ProjectOperationKind | None = None,
):
    return _queries(request).list_operations(
        actor,
        project_id,
        limit=limit,
        after=after,
        kind=kind,
    )


@router.get("/operations/{operation_id}", response_model=ProjectOperationDetailView, name="operations.project.query")
def project_operation(
    request: Request,
    project_id: Identifier,
    operation_id: Identifier,
    actor: NormalActor,
):
    return _queries(request).get_operation(actor, project_id, operation_id)
