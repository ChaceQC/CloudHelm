"""在目标机核对已部署前端，内部网桥未发布端口时由 Agent 提供本机转发。"""

from contextlib import closing, suppress
from http.client import HTTPConnection, HTTPException
from select import select
from socket import create_connection
from socketserver import BaseRequestHandler, TCPServer
from threading import Thread
from typing import NamedTuple

from . import containers
from .ledger import RemoteError


_LOOPBACK = ("127.0.0.1", 58080)
_PORTS = {"80/tcp": [{"HostIp": _LOOPBACK[0], "HostPort": str(_LOOPBACK[1])}]}


class _Target(NamedTuple):
    container_id: str
    network_id: str
    address: tuple[str, int]
    published: bool


def _frontend(docker, deployment):
    plan = deployment.plan
    namespace = plan.binding.namespace
    actual = docker.inspect(namespace + "-frontend")
    labels = containers.labels(deployment, plan.expected_state.environment_revision + 1)
    ports = containers.port_bindings(plan.normalized_spec.services["frontend"])
    networks = actual["NetworkSettings"]["Networks"]
    published = {key: value for key, value in (actual["NetworkSettings"].get("Ports") or {}).items() if value}
    if (not actual["State"]["Running"]
            or not labels.items() <= (actual["Config"].get("Labels") or {}).items()
            or actual["Image"] != plan.step_inputs["service_update"]["expected_loaded_image_ids"]["frontend"]
            or ports != _PORTS or actual["HostConfig"].get("PortBindings") != ports
            or (published and published != ports) or set(networks) != {namespace + "-application"}):
        raise RemoteError("remote_actual_state_drift")

    endpoint = networks[namespace + "-application"]
    network = docker.api("GET", "/networks/" + endpoint["NetworkID"])
    owner = network.get("Labels") or {}
    member = (network.get("Containers") or {}).get(actual["Id"], {})
    address = endpoint["IPAddress"]
    if (network["Name"] != namespace + "-application" or network["Driver"] != "bridge" or not network["Internal"]
            or owner.get("cloudhelm.namespace") != namespace
            or owner.get("cloudhelm.installation") != plan.binding.installation_id
            or not address or member.get("IPv4Address", "").partition("/")[0] != address):
        raise RemoteError("remote_network_ownership_conflict")
    return _Target(actual["Id"], endpoint["NetworkID"], (address, 80), bool(published))


def _get(address, path="/", status=200):
    with closing(HTTPConnection(*address, timeout=2)) as connection:
        connection.request("GET", path, headers={"Host": "127.0.0.1:58080", "Connection": "close"})
        response = connection.getresponse()
        media = "text/html" if path == "/" else "application/json"
        if response.status != status or response.headers.get_content_type() != media:
            raise RemoteError("remote_health_failed")
        body = response.read(1024 * 1024 + 1)
        if not body or len(body) > 1024 * 1024:
            raise RemoteError("remote_health_failed")
        return body


class _Forward(BaseRequestHandler):
    def handle(self):
        server = self.server
        # 每次连接都重新查容器，不能把旧 IP 上的新服务交给原部署。
        if _frontend(server.docker, server.deployment) != server.target:
            return
        self.request.settimeout(10)
        with create_connection(server.target.address, timeout=10) as upstream:
            peers = {self.request: upstream, upstream: self.request}
            while ready := select(list(peers), [], [], 10)[0]:
                for source in ready:
                    data = source.recv(65536)
                    if not data:
                        return
                    peers[source].sendall(data)


class _Relay(TCPServer):
    allow_reuse_address = True

    def __init__(self, docker, deployment, target):
        self.docker, self.deployment, self.target = docker, deployment, target
        try:
            super().__init__(_LOOPBACK, _Forward)
        except OSError:
            raise RemoteError("remote_network_ownership_conflict") from None

    def handle_error(self, *_):
        # 关闭失败的连接，不记录请求内容和 Docker 异常。
        pass


class FrontendLoopback:
    def __init__(self):
        self.binding = self.server = None

    def require_owner(self, binding):
        if self.binding is not None and self.binding != binding:
            raise RemoteError("remote_network_ownership_conflict")

    def close(self):
        if self.server is not None:
            self.server.shutdown()
            self.server.server_close()
        self.binding = self.server = None

    def verify(self, docker, deployment, *, probes=()):
        self.require_owner(deployment.plan.binding)
        target = _frontend(docker, deployment)
        if self.server is not None and self.server.target != target:
            self.close()
        try:
            expected = _get(target.address)
            actual = None
            if target.published and self.server is None:
                with suppress(ConnectionRefusedError):
                    actual = _get(_LOOPBACK)
            if actual is None and self.server is None:
                self.server = _Relay(docker, deployment, target)
                Thread(target=self.server.serve_forever, daemon=True).start()
            self.binding = deployment.plan.binding
            if (actual or _get(_LOOPBACK)) != expected:
                raise RemoteError("remote_health_failed")
            for probe in probes:
                if probe["service"] == "frontend" and probe["path"] != "/":
                    _get(_LOOPBACK, probe["path"], probe["expected_status"])
        except (HTTPException, OSError):
            raise RemoteError("remote_health_failed") from None
