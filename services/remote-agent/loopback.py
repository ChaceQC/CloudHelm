"""按部署入口核对容器与本机端口，内部网桥未发布端口时由 Agent 提供转发。"""

import json
from contextlib import closing, suppress
from html.parser import HTMLParser
from http.client import HTTPConnection, HTTPException
from pathlib import Path
from select import select
from socket import create_connection
from socketserver import BaseRequestHandler, TCPServer
from threading import Thread
from time import monotonic
from typing import NamedTuple
from urllib.parse import urljoin

from . import containers
from .ledger import RemoteError


# 便签本机演练脚本使用的默认地址。部署按批准规格读取。
_LOOPBACK = ("127.0.0.1", 58080)
_MEDIA = {"/": {"text/html"}, "/help": {"text/html"}, "/status": {"application/json"}, "/api/status": {"application/json"},
    "/app.js": {"text/javascript", "application/javascript"},
    "/edition.js": {"text/javascript", "application/javascript"}, "/api/notes": {"application/json"}}


def entry(plan):
    ports = [(role, port) for role, service in plan.normalized_spec.services.items() for port in service.ports]
    if len(ports) != 1 or plan.step_inputs["health_verify"].get("entry_service", ports[0][0]) != ports[0][0]:
        raise RemoteError("remote_recipe_unsupported")
    return ports[0]


def listening_ports():
    # 只读当前网络命名空间的 TCP LISTEN 记录，不连接其他进程，也不试占端口。
    ports = set()
    for name, addresses in (("tcp", {"00000000", "0100007F"}),
                            ("tcp6", {"0" * 32, "0000000000000000FFFF00000100007F"})):
        path = Path("/proc/thread-self/net") / name
        if name == "tcp6" and not path.exists():
            continue
        for line in path.read_text(encoding="utf-8").splitlines()[1:]:
            fields = line.split()
            address, port = fields[1].split(":")
            if fields[3] == "0A" and address in addresses:
                ports.add(int(port, 16))
    return ports


class _Target(NamedTuple):
    role: str
    container_id: str
    network_id: str
    address: tuple[str, int]
    loopback: tuple[str, int]
    published: bool


def _target(docker, deployment):
    plan = deployment.plan
    namespace = plan.binding.namespace
    role, port = entry(plan)
    actual = docker.inspect(namespace + "-" + role)
    labels = containers.labels(deployment, plan.expected_state.environment_revision + 1)
    ports = containers.port_bindings(plan.normalized_spec.services[role])
    published = {key: value for key, value in (actual["NetworkSettings"].get("Ports") or {}).items() if value}
    if (not actual["State"]["Running"]
            or not labels.items() <= (actual["Config"].get("Labels") or {}).items()
            or actual["Image"] != plan.step_inputs["service_update"]["expected_loaded_image_ids"][role]
            or actual["HostConfig"].get("PortBindings") != ports or (published and published != ports)):
        raise RemoteError("remote_actual_state_drift")

    endpoint = _endpoint(docker, plan, actual)
    return _Target(role, actual["Id"], endpoint["NetworkID"], (endpoint["IPAddress"], port.target),
        (port.host_ip, port.published), bool(published))


def _endpoint(docker, plan, actual):
    namespace = plan.binding.namespace
    networks = actual["NetworkSettings"]["Networks"]
    if set(networks) != {namespace + "-application"}:
        raise RemoteError("remote_network_ownership_conflict")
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
    return endpoint


class _Home(HTMLParser):
    def __init__(self):
        super().__init__()
        self.modules = []

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag == "script" and values.get("type") == "module" and "src" in values:
            self.modules.append(urljoin("/", values["src"]))


class ProbeFailure(RemoteError):
    def __init__(self, reason, status=None):
        super().__init__("remote_health_failed")
        self.reason, self.status = reason, status


def _get(address, loopback, deadline, path="/", status=200, *, plain_home=False):
    remaining = deadline - monotonic() if deadline else 2
    if remaining <= 0:
        raise ProbeFailure("timeout")
    with closing(HTTPConnection(*address, timeout=remaining)) as connection:
        connection.request("GET", path, headers={"Host": f"{loopback[0]}:{loopback[1]}", "Connection": "close"})
        response = connection.getresponse()
        if not 100 <= response.status <= 599:
            raise ProbeFailure("invalid_response")
        if response.status != status:
            raise ProbeFailure("http_status", response.status)
        media = {"text/plain"} if plain_home else _MEDIA[path]
        if response.headers.get_content_type() not in media:
            raise ProbeFailure("assertion_failed", response.status)
        body = response.read(1024 * 1024 + 1)
        if deadline and monotonic() > deadline:
            raise ProbeFailure("timeout")
        if not body or len(body) > 1024 * 1024:
            raise ProbeFailure("too_large" if body else "invalid_response", response.status)
        if path.endswith(".js") and (not body.strip() or body.lstrip().startswith(b"<")):
            raise ProbeFailure("assertion_failed", response.status)
        if path in {"/status", "/api/status"} and json.loads(body) != {"status": "ok"}:
            raise ProbeFailure("assertion_failed", response.status)
        return body


def probe_internal(docker, deployment, role, actual, *, deadline=None):
    plan = deployment.plan
    update = plan.step_inputs["service_update"]
    operation = (deployment.operation_id if role in update["downtime_services"]
                 else plan.expected_state.services[role].operation_id)
    if (actual["Image"] != update["expected_loaded_image_ids"][role]
            or actual["Config"]["Labels"].get("cloudhelm.operation") != operation):
        raise RemoteError("remote_actual_state_drift")
    address = _endpoint(docker, plan, actual)["IPAddress"]
    try:
        for probe in plan.step_inputs["health_verify"]["http_probes"]:
            if probe["service"] == role:
                port = probe["port"]
                _get((address, port), (role, port), deadline, probe["path"], probe["expected_status"])
    except TimeoutError:
        raise ProbeFailure("timeout") from None
    except (HTTPException, ValueError):
        raise ProbeFailure("invalid_response") from None
    except OSError:
        raise ProbeFailure("unreachable") from None


class _Forward(BaseRequestHandler):
    def handle(self):
        server = self.server
        # 每次连接都重新查容器，不能把旧 IP 上的新服务交给原部署。
        if _target(server.docker, server.deployment) != server.target:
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
            super().__init__(target.loopback, _Forward)
        except OSError:
            raise RemoteError("remote_network_ownership_conflict") from None

    def handle_error(self, *_):
        # 关闭失败的连接，不记录请求内容和 Docker 异常。
        pass


class FrontendLoopback:
    def __init__(self):
        self.binding = self.server = None
        self.published = {}

    def conflicting_ports(self, binding):
        ports = listening_ports()
        ports.difference_update(self.published.get(binding.binding_id, ()))
        if self.binding == binding and self.server is not None:
            ports.discard(self.server.server_address[1])
        return tuple(sorted(ports))

    def require_available(self, plan):
        _, port = entry(plan)
        if ((self.binding is not None and self.binding != plan.binding)
                or port.published in self.conflicting_ports(plan.binding)):
            raise RemoteError("remote_network_ownership_conflict")

    def close(self):
        if self.server is not None:
            self.server.shutdown()
            self.server.server_close()
        self.binding = self.server = None

    def verify(self, docker, deployment, *, probes=(), deadline=None):
        if self.binding is not None and self.binding != deployment.plan.binding:
            raise RemoteError("remote_network_ownership_conflict")
        target = _target(docker, deployment)
        address = target.loopback
        plan = deployment.plan
        plain = plan.step_inputs["health_verify"]["database_revision"] is None and len(plan.normalized_spec.services) > 1
        if self.server is not None and self.server.target != target:
            self.close()
        try:
            expected = _get(target.address, address, deadline, plain_home=plain)
            actual = None
            if target.published and self.server is None:
                with suppress(ConnectionRefusedError):
                    actual = _get(address, address, deadline, plain_home=plain)
            if actual is None and self.server is None:
                self.server = _Relay(docker, deployment, target)
                Thread(target=self.server.serve_forever, daemon=True).start()
            self.binding = deployment.plan.binding
            if (actual or _get(address, address, deadline, plain_home=plain)) != expected:
                raise ProbeFailure("assertion_failed", 200)
            for probe in probes:
                if probe["service"] != target.role or probe["path"] == "/":
                    continue
                if probe["path"] == "/app.js":
                    home = _Home()
                    home.feed(expected.decode("utf-8", errors="replace"))
                    if home.modules != ["/app.js"]:
                        raise ProbeFailure("assertion_failed", 200)
                _get(address, address, deadline, probe["path"], probe["expected_status"])
        except TimeoutError:
            raise ProbeFailure("timeout") from None
        except (HTTPException, ValueError):
            raise ProbeFailure("invalid_response") from None
        except OSError:
            raise ProbeFailure("unreachable") from None
