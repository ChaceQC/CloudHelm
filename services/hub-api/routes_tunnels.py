"""Inspect a registered target's SSH tunnel or reconnect with its installation key."""

from fastapi import APIRouter, Depends, Request

from modules.delivery.ssh_tunnel import RemoteTunnelView, ReconnectTunnelRequest
from packages.contracts.p0.decision_common import Identifier
from .auth import get_runtime
from .requests import strict_body
from .routes_resources import ControlActor, NormalActor

router = APIRouter(prefix="/api/projects/{project_id}/targets/{target_id}", tags=["delivery"])


@router.get("/tunnel", response_model=RemoteTunnelView, name="delivery.targets.tunnel")
def tunnel(request: Request, project_id: Identifier, target_id: Identifier, actor: ControlActor):
    return get_runtime(request).remote_bootstrap.tunnel(actor, project_id, target_id)


@router.post("/tunnel/reconnect", response_model=RemoteTunnelView, name="delivery.targets.tunnel_reconnect")
def reconnect(request: Request, project_id: Identifier, target_id: Identifier, actor: NormalActor,
              body: ReconnectTunnelRequest = Depends(strict_body(ReconnectTunnelRequest))):
    return get_runtime(request).remote_bootstrap.tunnel(actor, project_id, target_id, body)
