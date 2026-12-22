"""只向桌面转发当前成功部署的应用资源。"""

import json
import re
import socket
import time
from http.client import HTTPConnection, HTTPException
from typing import Literal

from fastapi import APIRouter, Depends, Request
from pydantic import Field

from database.uow import UnitOfWork
from modules.collaboration.errors import TaskBoundaryError
from modules.delivery.deployment_application import delivery_context
from modules.delivery.deployment_planning import check_baseline
from modules.delivery.deployment_queries import project_deployment_status
from modules.delivery.deployment_store import lock_binding, read_object
from modules.delivery.ssh_tunnel import start_application_forward
from modules.delivery.target_facts import fresh_target, target_reconciliation_pending
from packages.contracts.p0.decision_common import Contract, Identifier
from .auth import get_runtime
from .requests import strict_body
from .routes_resources import NormalActor

router = APIRouter(tags=["delivery"])
_MAX_RESPONSE = 1024 * 1024


class DeployedAppRequest(Contract):
    method: Literal["GET", "POST", "PATCH", "DELETE"]
    path: str = Field(max_length=200)
    payload: dict[Literal["title", "body"], str] | None = None

    def response_type(self, *, site=False, node_pair=False):
        if node_pair:
            if self.method == "GET" and self.payload is None and self.path in {"/", "/api/status"}:
                return "text/plain" if self.path == "/" else "application/json"
            raise TaskBoundaryError("deployed_app_route_denied", status_code=403)
        if site:
            if self.method == "GET" and self.payload is None and self.path in {"/", "/help", "/app.js", "/edition.js"}:
                return "text/javascript" if self.path.endswith(".js") else "text/html"
            raise TaskBoundaryError("deployed_app_route_denied", status_code=403)
        if (self.method in {"POST", "PATCH"}) != (self.payload is not None):
            raise TaskBoundaryError("deployed_app_payload_invalid", status_code=422)
        if self.method == "GET":
            if self.path == "/":
                return "text/html"
            if re.fullmatch(r"/assets/[A-Za-z0-9_-]+\.(js|css)", self.path):
                return "text/css" if self.path.endswith(".css") else "text/javascript"
        if self.path == "/api/notes" and self.method in {"GET", "POST"}:
            return "application/json"
        if re.fullmatch(r"/api/notes/[1-9][0-9]{0,18}", self.path) and self.method in {"GET", "PATCH", "DELETE"}:
            return "application/json"
        raise TaskBoundaryError("deployed_app_route_denied", status_code=403)


class DeployedAppResponse(Contract):
    status: Literal[200, 201, 204, 404, 422]
    media_type: Literal["text/html", "text/plain", "text/javascript", "text/css", "application/json"]
    content: str


def _current_binding(engine, actor, project_id, plan_id):
    with UnitOfWork(engine) as uow:
        delivery_context(uow, actor, project_id, "deployment.approve")
        connection = uow.connection
        plan = read_object(connection, project_id, "plan", plan_id).value
        row, binding = lock_binding(connection, project_id, plan.binding.binding_id)
        approval = read_object(connection, project_id, "approval", plan_id).value
        if (binding != plan.binding or row["environment_revision"] != plan.expected_state.environment_revision + 1
                or row["release_id"] != plan.release_id or row["config_revision_id"] != plan.normalized_spec.config_revision_id
                or project_deployment_status(connection, project_id, plan, row, approval) != "succeeded"):
            raise TaskBoundaryError("deployed_app_not_current")
        services = plan.normalized_spec.services
        health = plan.step_inputs["health_verify"]
        entry = next((p["service"] for p in health["http_probes"] if p["path"] == "/"), None)
        if entry not in services or len(services[entry].ports) != 1:
            raise TaskBoundaryError("deployed_app_route_unavailable")
        if target_reconciliation_pending(connection, binding.installation_id):
            raise TaskBoundaryError("target_executor_reconciliation_pending")
        _, observation, _ = fresh_target(connection, binding)
        check_baseline(connection, project_id, row, observation)
        if any(service.state != "running" for service in observation.state.services.values()):
            raise TaskBoundaryError("deployed_app_not_running")
        return binding, services[entry].ports[0].published, len(services)


def _forward(binding, application_port, body, media_type):
    with socket.socket() as reservation:
        reservation.bind(("127.0.0.1", 0))
        port = reservation.getsockname()[1]
    process = start_application_forward(project_id=binding.project_id, target_id=binding.target_id,
        installation_id=binding.installation_id, local_port=port, application_port=application_port)
    connection = HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        deadline = time.monotonic() + 10
        # Wait for SSH's listener only. A notes write is sent exactly once.
        while process.poll() is None and time.monotonic() < deadline:
            try:
                connection.connect()
                break
            except ConnectionRefusedError:
                time.sleep(0.05)
        else:
            raise TaskBoundaryError("deployed_app_tunnel_unavailable", status_code=503)
        headers = {"Host": f"127.0.0.1:{application_port}", "Connection": "close"}
        payload = None
        if body.payload is not None:
            payload = json.dumps(body.payload, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        connection.request(body.method, body.path, body=payload, headers=headers)
        response = connection.getresponse()
        if media_type == "application/json" and response.status in {404, 422}:
            return DeployedAppResponse(status=response.status, media_type=media_type, content="")
        expected = {"POST": 201, "DELETE": 204}.get(body.method, 200)
        if response.status != expected:
            raise TaskBoundaryError("deployed_app_response_invalid", status_code=503)
        actual = response.headers.get_content_type()
        if actual == "application/javascript":
            actual = "text/javascript"
        if expected != 204 and actual != media_type:
            raise TaskBoundaryError("deployed_app_response_invalid", status_code=503)
        content = response.read(_MAX_RESPONSE + 1)
        if len(content) > _MAX_RESPONSE:
            raise TaskBoundaryError("deployed_app_response_too_large", status_code=503)
        return DeployedAppResponse(status=expected, media_type=media_type, content=content.decode("utf-8"))
    finally:
        connection.close()
        process.kill()
        process.wait()


@router.post("/api/projects/{project_id}/deployment-plans/{plan_id}/application",
             name="delivery.plan.application", response_model=DeployedAppResponse)
def application(request: Request, project_id: Identifier, plan_id: Identifier, actor: NormalActor,
                body: DeployedAppRequest = Depends(strict_body(DeployedAppRequest))):
    if actor.principal.kind != "human" or "origin" in request.headers or request.query_params:
        raise TaskBoundaryError("deployed_app_access_denied", status_code=403)
    binding, port, count = _current_binding(get_runtime(request).pools.normal, actor, project_id, plan_id)
    media_type = body.response_type(site=count == 1, node_pair=count == 2)
    # The authorization transaction is complete before we wait for SSH or the application.
    try:
        return _forward(binding, port, body, media_type)
    except (HTTPException, OSError, UnicodeError):
        raise TaskBoundaryError("deployed_app_unreachable", status_code=503) from None
