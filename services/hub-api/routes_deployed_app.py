"""已部署应用的通用透明 HTTP 隧道代理：按绑定入口经复用 SSH 隧道转发任意业务请求。"""

from __future__ import annotations

import atexit
from dataclasses import dataclass
import os
import socket
import subprocess
import threading
import time
from urllib.parse import quote

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse
import httpx
from starlette.concurrency import run_in_threadpool

from database.uow import UnitOfWork
from modules.collaboration.errors import TaskBoundaryError
from modules.delivery.deployment_application import delivery_context
from modules.delivery.deployment_planning import check_baseline
from modules.delivery.deployment_queries import project_deployment_status
from modules.delivery.deployment_store import lock_binding, read_object
from modules.delivery.ssh_tunnel import start_application_forward
from modules.delivery.target_facts import fresh_target, target_reconciliation_pending
from packages.contracts.p0.decision_common import Identifier
from packages.contracts.p1.delivery_records import EnvironmentBinding
from .auth import get_runtime
from .routes_resources import NormalActor

router = APIRouter(tags=["delivery"])

_PROXY_METHODS = ["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]
_MAX_REQUEST_BODY = 32 * 1024 * 1024
_MAX_RESPONSE_BODY = 64 * 1024 * 1024
_TUNNEL_IDLE_TTL = 60.0
_TUNNEL_READY_TIMEOUT = 10.0
_HOP_BY_HOP_HEADERS = frozenset({
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "proxy-connection",
    "te",
    "trailer",
    "transfer-encoding",
    "upgrade",
})


@dataclass
class _TunnelEntry:
    project_id: str
    target_id: str
    installation_id: str
    remote_port: int
    local_port: int
    process: subprocess.Popen[bytes]
    last_used: float
    in_use: int = 0


def _terminate_process(process: subprocess.Popen[bytes]) -> None:
    try:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=2.0)
    except OSError:
        pass


def _reserve_loopback_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as reservation:
        reservation.bind(("127.0.0.1", 0))
        return int(reservation.getsockname()[1])


def _wait_tunnel_ready(process: subprocess.Popen[bytes], local_port: int, timeout: float) -> bool:
    deadline = time.monotonic() + timeout
    while process.poll() is None and time.monotonic() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", local_port), timeout=0.5):
                return True
        except OSError:
            time.sleep(0.05)
    return False


class _SshTunnelPool:
    """线程安全的轻量 SSH 本地转发隧道复用池，按 (target_id, remote_port) 缓存。"""

    def __init__(self, *, idle_ttl: float = _TUNNEL_IDLE_TTL) -> None:
        self._idle_ttl = idle_ttl
        self._lock = threading.Lock()
        self._entries: dict[tuple[str, int], _TunnelEntry] = {}

    def _reap_locked(self, now: float) -> list[subprocess.Popen[bytes]]:
        stale: list[subprocess.Popen[bytes]] = []
        for key, entry in list(self._entries.items()):
            dead = entry.process.poll() is not None
            expired = entry.in_use == 0 and (now - entry.last_used >= self._idle_ttl)
            if dead or expired:
                self._entries.pop(key, None)
                stale.append(entry.process)
        return stale

    def acquire(self, binding: EnvironmentBinding, remote_port: int) -> tuple[int, _TunnelEntry | None]:
        key = (binding.target_id, remote_port)
        now = time.monotonic()
        stale_to_kill: list[subprocess.Popen[bytes]] = []
        with self._lock:
            stale_to_kill.extend(self._reap_locked(now))
            existing = self._entries.get(key)
            if existing is not None:
                if (
                    existing.project_id == binding.project_id
                    and existing.installation_id == binding.installation_id
                    and existing.process.poll() is None
                ):
                    existing.in_use += 1
                    existing.last_used = now
                    chosen = existing
                else:
                    self._entries.pop(key, None)
                    stale_to_kill.append(existing.process)
                    chosen = None
            else:
                chosen = None

        for proc in stale_to_kill:
            _terminate_process(proc)

        if chosen is not None:
            return chosen.local_port, chosen

        local_port = _reserve_loopback_port()
        try:
            process = start_application_forward(
                project_id=binding.project_id,
                target_id=binding.target_id,
                installation_id=binding.installation_id,
                local_port=local_port,
                application_port=remote_port,
            )
        except TaskBoundaryError as error:
            if (
                error.code == "ssh_tunnel_not_configured"
                and os.environ.get("CLOUDHELM_DEPLOYED_APP_ALLOW_LOCAL_LOOPBACK") == "1"
            ):
                return remote_port, None
            raise

        if not _wait_tunnel_ready(process, local_port, _TUNNEL_READY_TIMEOUT):
            _terminate_process(process)
            raise TaskBoundaryError("deployed_app_tunnel_unavailable", status_code=503)

        now = time.monotonic()
        new_entry = _TunnelEntry(
            project_id=binding.project_id,
            target_id=binding.target_id,
            installation_id=binding.installation_id,
            remote_port=remote_port,
            local_port=local_port,
            process=process,
            last_used=now,
            in_use=1,
        )
        duplicate_proc: subprocess.Popen[bytes] | None = None
        with self._lock:
            current = self._entries.get(key)
            if (
                current is not None
                and current.project_id == binding.project_id
                and current.installation_id == binding.installation_id
                and current.process.poll() is None
            ):
                current.in_use += 1
                current.last_used = now
                duplicate_proc = process
                selected = current
            else:
                if current is not None:
                    duplicate_proc = current.process
                self._entries[key] = new_entry
                selected = new_entry

        if duplicate_proc is not None:
            _terminate_process(duplicate_proc)
        return selected.local_port, selected

    def release(self, entry: _TunnelEntry | None, *, failed: bool = False) -> None:
        if entry is None:
            return
        to_kill: subprocess.Popen[bytes] | None = None
        key = (entry.target_id, entry.remote_port)
        now = time.monotonic()
        with self._lock:
            entry.in_use = max(0, entry.in_use - 1)
            entry.last_used = now
            if failed or entry.process.poll() is not None:
                if self._entries.get(key) is entry:
                    self._entries.pop(key, None)
                if entry.in_use == 0:
                    to_kill = entry.process
        if to_kill is not None:
            _terminate_process(to_kill)

    def close_all(self) -> None:
        with self._lock:
            entries = list(self._entries.values())
            self._entries.clear()
        for entry in entries:
            _terminate_process(entry.process)


_TUNNEL_POOL = _SshTunnelPool()
atexit.register(_TUNNEL_POOL.close_all)


def _parse_requested_entry(request: Request) -> tuple[str | None, int | None]:
    raw_service = (request.headers.get("x-cloudhelm-app-service") or "").strip() or None
    raw_port = (request.headers.get("x-cloudhelm-app-port") or "").strip()
    if not raw_port:
        return raw_service, None
    if not raw_port.isdecimal():
        raise TaskBoundaryError("deployed_app_route_unavailable", status_code=409)
    port = int(raw_port)
    if not 1 <= port <= 65535:
        raise TaskBoundaryError("deployed_app_route_unavailable", status_code=409)
    return raw_service, port


def _resolve_deployed_target(
    engine,
    actor,
    project_id: str,
    plan_id: str,
    requested_service: str | None,
    requested_port: int | None,
) -> tuple[EnvironmentBinding, str, int]:
    with UnitOfWork(engine) as uow:
        delivery_context(uow, actor, project_id, "deployment.approve")
        connection = uow.connection
        plan = read_object(connection, project_id, "plan", plan_id).value
        row, binding = lock_binding(connection, project_id, plan.binding.binding_id)
        approval = read_object(connection, project_id, "approval", plan_id).value
        if (
            binding != plan.binding
            or row["environment_revision"] != plan.expected_state.environment_revision + 1
            or row["release_id"] != plan.release_id
            or row["config_revision_id"] != plan.normalized_spec.config_revision_id
            or project_deployment_status(connection, project_id, plan, row, approval) != "succeeded"
        ):
            raise TaskBoundaryError("deployed_app_not_current")

        health = plan.step_inputs.get("health_verify") or {}
        raw_endpoints = health.get("entry_endpoints")
        endpoints: list[dict] = []
        if isinstance(raw_endpoints, list):
            for item in raw_endpoints:
                if isinstance(item, dict) and item.get("service") and item.get("published_port"):
                    endpoints.append({
                        "service": str(item["service"]),
                        "target_port": int(item.get("target_port", item["published_port"])),
                        "published_port": int(item["published_port"]),
                    })
        if not endpoints:
            for role, service in plan.normalized_spec.services.items():
                for port in service.ports:
                    endpoints.append({
                        "service": role,
                        "target_port": port.target,
                        "published_port": port.published,
                    })
        if not endpoints:
            raise TaskBoundaryError("deployed_app_route_unavailable", status_code=409)

        matched = endpoints
        if requested_service is not None:
            matched = [item for item in matched if item["service"] == requested_service]
        if requested_port is not None:
            by_published = [item for item in matched if item["published_port"] == requested_port]
            matched = by_published or [item for item in matched if item["target_port"] == requested_port]
        if not matched:
            raise TaskBoundaryError("deployed_app_route_unavailable", status_code=409)
        chosen = matched[0]

        if target_reconciliation_pending(connection, binding.installation_id):
            raise TaskBoundaryError("target_executor_reconciliation_pending")
        _, observation, _ = fresh_target(connection, binding)
        check_baseline(connection, project_id, row, observation)
        init_services = set(health.get("init_services") or ())
        for role, service in observation.state.services.items():
            if role in init_services:
                if service.state not in {"completed", "running"}:
                    raise TaskBoundaryError("deployed_app_not_running")
            elif service.state != "running":
                raise TaskBoundaryError("deployed_app_not_running")
        return binding, chosen["service"], int(chosen["published_port"])


def _connection_header_tokens(headers) -> set[str]:
    tokens: set[str] = set()
    getter = getattr(headers, "getlist", None) or getattr(headers, "get_list", None)
    values = getter("connection") if getter is not None else []
    for value in values:
        for part in value.split(","):
            name = part.strip().lower()
            if name:
                tokens.add(name)
    return tokens


def _build_upstream_headers(request: Request, published_port: int) -> list[tuple[str, str]]:
    hop_by_hop = _HOP_BY_HOP_HEADERS | _connection_header_tokens(request.headers)
    forwarded: list[tuple[str, str]] = [("Host", f"127.0.0.1:{published_port}")]
    app_authorization = request.headers.get("x-cloudhelm-app-authorization")
    for name, value in request.headers.raw:
        key = name.decode("latin-1")
        lowered = key.lower()
        if (
            lowered in hop_by_hop
            or lowered in {"host", "authorization", "content-length"}
            or lowered.startswith("x-cloudhelm-")
        ):
            continue
        forwarded.append((key, value.decode("latin-1")))
    if app_authorization:
        forwarded.append(("Authorization", app_authorization))
    if "x-forwarded-proto" not in {k.lower() for k, _ in forwarded}:
        forwarded.append(("X-Forwarded-Proto", request.url.scheme))
    original_host = request.headers.get("host")
    if original_host and "x-forwarded-host" not in {k.lower() for k, _ in forwarded}:
        forwarded.append(("X-Forwarded-Host", original_host))
    return forwarded


def _build_upstream_url(request: Request, proxy_path: str, local_port: int) -> httpx.URL:
    raw_path = request.scope.get("raw_path")
    path_bytes: bytes | None = None
    if isinstance(raw_path, (bytes, bytearray)) and raw_path:
        marker = b"/application"
        index = raw_path.find(marker)
        if index != -1:
            suffix = bytes(raw_path[index + len(marker):])
            if not suffix:
                path_bytes = b"/"
            elif suffix.startswith(b"/"):
                path_bytes = suffix
    if path_bytes is None:
        normalized = "/" + proxy_path.lstrip("/") if proxy_path else "/"
        path_bytes = quote(normalized, safe="/:@!$&'()*+,;=-._~").encode("ascii")
    query_bytes = bytes(request.scope.get("query_string", b""))
    raw_target = path_bytes + (b"?" + query_bytes if query_bytes else b"")
    return httpx.URL(scheme="http", host="127.0.0.1", port=local_port, raw_path=raw_target)


async def _read_request_body(request: Request) -> bytes:
    declared = request.headers.get("content-length")
    if declared is not None:
        if not declared.strip().isdecimal():
            raise TaskBoundaryError("deployed_app_request_invalid", status_code=400)
        if int(declared.strip()) > _MAX_REQUEST_BODY:
            raise TaskBoundaryError("deployed_app_request_too_large", status_code=413)
    body = bytearray()
    async for chunk in request.stream():
        if not chunk:
            continue
        body.extend(chunk)
        if len(body) > _MAX_REQUEST_BODY:
            raise TaskBoundaryError("deployed_app_request_too_large", status_code=413)
    return bytes(body)


async def _proxy_deployed_application(
    request: Request,
    project_id: Identifier,
    plan_id: Identifier,
    actor: NormalActor,
    proxy_path: str = "",
) -> StreamingResponse:
    if actor.principal.kind != "human":
        raise TaskBoundaryError("deployed_app_access_denied", status_code=403)
    requested_service, requested_port = _parse_requested_entry(request)
    binding, _, published_port = await run_in_threadpool(
        _resolve_deployed_target,
        get_runtime(request).pools.normal,
        actor,
        project_id,
        plan_id,
        requested_service,
        requested_port,
    )
    body = await _read_request_body(request)
    local_port, tunnel_entry = await run_in_threadpool(_TUNNEL_POOL.acquire, binding, published_port)

    client = httpx.AsyncClient(
        follow_redirects=False,
        trust_env=False,
        timeout=httpx.Timeout(connect=10.0, read=None, write=30.0, pool=10.0),
    )
    upstream_response: httpx.Response | None = None
    try:
        upstream_url = _build_upstream_url(request, proxy_path, local_port)
        upstream_headers = _build_upstream_headers(request, published_port)
        upstream_request = client.build_request(
            method=request.method,
            url=upstream_url,
            headers=upstream_headers,
            content=body if body else None,
        )
        upstream_response = await client.send(upstream_request, stream=True)
    except httpx.HTTPError:
        if upstream_response is not None:
            await upstream_response.aclose()
        await client.aclose()
        _TUNNEL_POOL.release(tunnel_entry, failed=True)
        raise TaskBoundaryError("deployed_app_unreachable", status_code=503) from None
    except BaseException:
        if upstream_response is not None:
            await upstream_response.aclose()
        await client.aclose()
        _TUNNEL_POOL.release(tunnel_entry, failed=True)
        raise

    declared_response_length = upstream_response.headers.get("content-length")
    if (
        declared_response_length is not None
        and declared_response_length.strip().isdecimal()
        and int(declared_response_length.strip()) > _MAX_RESPONSE_BODY
    ):
        await upstream_response.aclose()
        await client.aclose()
        _TUNNEL_POOL.release(tunnel_entry, failed=False)
        raise TaskBoundaryError("deployed_app_response_too_large", status_code=503)

    resp_hop_by_hop = _HOP_BY_HOP_HEADERS | _connection_header_tokens(upstream_response.headers)
    no_body = request.method == "HEAD" or upstream_response.status_code in {204, 304}

    async def _stream_body():
        total = 0
        failed = False
        try:
            if not no_body:
                async for chunk in upstream_response.aiter_raw():
                    if not chunk:
                        continue
                    remaining = _MAX_RESPONSE_BODY - total
                    if remaining <= 0:
                        break
                    if len(chunk) > remaining:
                        yield chunk[:remaining]
                        break
                    total += len(chunk)
                    yield chunk
        except httpx.HTTPError:
            failed = True
        finally:
            await upstream_response.aclose()
            await client.aclose()
            _TUNNEL_POOL.release(tunnel_entry, failed=failed)

    response = StreamingResponse(
        _stream_body(),
        status_code=upstream_response.status_code,
    )
    for raw_name, raw_value in upstream_response.headers.raw:
        key = raw_name.decode("latin-1")
        if key.lower() in resp_hop_by_hop:
            continue
        response.headers.append(key, raw_value.decode("latin-1"))
    return response


async def application_root(
    request: Request,
    project_id: Identifier,
    plan_id: Identifier,
    actor: NormalActor,
):
    return await _proxy_deployed_application(request, project_id, plan_id, actor, "")


async def application_proxy(
    request: Request,
    project_id: Identifier,
    plan_id: Identifier,
    proxy_path: str,
    actor: NormalActor,
):
    return await _proxy_deployed_application(request, project_id, plan_id, actor, proxy_path)


for _method in _PROXY_METHODS:
    _lower = _method.lower()
    router.add_api_route(
        "/api/projects/{project_id}/deployment-plans/{plan_id}/application",
        application_root,
        methods=[_method],
        name=f"delivery.plan.application.{_lower}",
        operation_id=f"delivery_plan_application_{_lower}",
    )
    router.add_api_route(
        "/api/projects/{project_id}/deployment-plans/{plan_id}/application/{proxy_path:path}",
        application_proxy,
        methods=[_method],
        name=f"delivery.plan.application.path.{_lower}",
        operation_id=f"delivery_plan_application_path_{_lower}",
    )
