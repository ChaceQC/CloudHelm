"""项目内的环境探测、通知策略与故障处理。"""

from fastapi import APIRouter, Depends, Request

from modules.operations.application import respond, save_policy
from modules.operations.queries import environment_view, incident_detail, list_incidents
from packages.contracts.p0.decision_common import Identifier
from packages.contracts.p1.incidents import (
    IncidentAction, IncidentActionResult, IncidentDetail, IncidentList, NotificationOverview,
    NotificationPolicyRevision, NotificationSettings,
)
from packages.contracts.p1.probe_records import ProbeOverview, ProbePolicyRevision, ProbeTrial
from packages.contracts.p1.probes import ProbeSettings
from .auth import get_runtime
from .requests import strict_body
from .routes_resources import ControlActor, IdempotencyKey, NormalActor

router = APIRouter(prefix="/api/projects/{project_id}", tags=["operations"])


@router.get("/environments/{binding_id}/probes", response_model=ProbeOverview, name="operations.probes")
def probes(request: Request, project_id: Identifier, binding_id: Identifier, actor: ControlActor):
    return environment_view(get_runtime(request).pools.control, actor, project_id, binding_id)


@router.post("/environments/{binding_id}/probes", response_model=ProbePolicyRevision,
             status_code=201, name="operations.save_probe")
def save_probe(request: Request, project_id: Identifier, binding_id: Identifier, actor: NormalActor,
               idempotency_key: IdempotencyKey, body: ProbeSettings = Depends(strict_body(ProbeSettings))):
    return save_policy(get_runtime(request).pools.normal, actor, project_id, binding_id, body, idempotency_key)


@router.post("/environments/{binding_id}/probes/trials", response_model=ProbeTrial,
             status_code=202, name="operations.trial")
def trial(request: Request, project_id: Identifier, binding_id: Identifier, actor: NormalActor,
          idempotency_key: IdempotencyKey, body: ProbeSettings = Depends(strict_body(ProbeSettings))):
    return save_policy(get_runtime(request).pools.normal, actor, project_id, binding_id, body, idempotency_key, trial=True)


@router.get("/environments/{binding_id}/notification-policy", response_model=NotificationOverview,
            name="operations.policy")
def policy(request: Request, project_id: Identifier, binding_id: Identifier, actor: ControlActor):
    return environment_view(get_runtime(request).pools.control, actor, project_id, binding_id, notifications=True)


@router.post("/environments/{binding_id}/notification-policy", response_model=NotificationPolicyRevision,
             status_code=201, name="operations.save_policy")
def save_notification_policy(request: Request, project_id: Identifier, binding_id: Identifier, actor: NormalActor,
                             idempotency_key: IdempotencyKey,
                             body: NotificationSettings = Depends(strict_body(NotificationSettings))):
    return save_policy(get_runtime(request).pools.normal, actor, project_id, binding_id, body, idempotency_key)


@router.get("/incidents", response_model=IncidentList, name="operations.incidents")
def incidents(request: Request, project_id: Identifier, actor: ControlActor):
    return list_incidents(get_runtime(request).pools.control, actor, project_id)


@router.get("/incidents/{incident_id}", response_model=IncidentDetail, name="operations.incident")
def detail(request: Request, project_id: Identifier, incident_id: Identifier, actor: ControlActor):
    return incident_detail(get_runtime(request).pools.control, actor, project_id, incident_id)


@router.post("/incidents/{incident_id}/actions", response_model=IncidentActionResult, name="operations.respond")
def action(request: Request, project_id: Identifier, incident_id: Identifier, actor: NormalActor,
           idempotency_key: IdempotencyKey, body: IncidentAction = Depends(strict_body(IncidentAction))):
    return respond(get_runtime(request).pools.normal, actor, project_id, incident_id, body, idempotency_key)
