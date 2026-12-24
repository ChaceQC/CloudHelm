"""按环境绑定管理多端口本地回环转发，支持单机多环境共存与 0/1/多端口服务。"""

from __future__ import annotations

from contextlib import suppress
from pathlib import Path
from select import select
from socket import create_connection
from socketserver import BaseRequestHandler, TCPServer
from threading import Thread
from time import monotonic
from typing import NamedTuple

from . import containers
from .ledger import RemoteError


class ProbeFailure(RemoteError):
    def __init__(self, reason: str, status: int | None = None):
        super().__init__("remote_health_failed")
        self.reason, self.status = reason, status


def entry_endpoints(plan) -> list[tuple[str, object]]:
    """返回计划中所有服务暴露的 (role, ComposePort) 列表，支持 0、1 或多个端口。"""
    return [
        (role, port)
        for role, service in plan.normalized_spec.services.items()
        for port in service.ports
    ]


def listening_ports() -> set[int]:
    """只读当前网络命名空间的 TCP LISTEN 记录，不连接其他进程，也不试占端口。"""
    ports: set[int] = set()
    v4_addrs = {"00000000", "0100007F"}
    v6_addrs = {
        "0" * 32,
        "00000000000000000000000001000000",
        "0000000000000000FFFF00000100007F",
    }
    for name, addresses in (("tcp", v4_addrs), ("tcp6", v6_addrs)):
        path = Path("/proc/thread-self/net") / name
        if not path.exists():
            continue
        for line in path.read_text(encoding="utf-8").splitlines()[1:]:
            fields = line.split()
            if len(fields) < 4:
                continue
            address, _, port_hex = fields[1].partition(":")
            if fields[3] == "0A" and address in addresses and port_hex:
                ports.add(int(port_hex, 16))
    return ports


class _Target(NamedTuple):
    role: str
    container_id: str
    network_id: str
    address: tuple[str, int]
    loopback: tuple[str, int]
    published: bool


def _endpoint(docker, plan, role: str, actual: dict) -> dict:
    """遍历服务所连的任意声明网络并核对归属与 egress/internal 策略。"""
    namespace = plan.binding.namespace
    networks = (actual.get("NetworkSettings") or {}).get("Networks") or {}
    declared = containers.service_networks(plan, role)
    expected_names = [f"{namespace}-{net_name}" for net_name in declared]
    if set(networks) != set(expected_names):
        raise RemoteError("remote_network_ownership_conflict")
    for net_name, docker_name in zip(declared, expected_names):
        endpoint = networks.get(docker_name)
        if not endpoint:
            continue
        net_spec = plan.normalized_spec.networks[net_name]
        expected_internal = net_spec.egress == "restricted"
        network = docker.api("GET", "/networks/" + endpoint["NetworkID"])
        owner = network.get("Labels") or {}
        member = (network.get("Containers") or {}).get(actual["Id"], {})
        address = endpoint.get("IPAddress") or ""
        if (
            network.get("Name") != docker_name
            or network.get("Driver") != net_spec.driver
            or bool(network.get("Internal")) != expected_internal
            or owner.get("cloudhelm.namespace") != namespace
            or owner.get("cloudhelm.installation") != plan.binding.installation_id
            or not address
            or member.get("IPv4Address", "").partition("/")[0] != address
        ):
            raise RemoteError("remote_network_ownership_conflict")
        return endpoint
    raise RemoteError("remote_network_ownership_conflict")


def container_ip(docker, plan, role: str, actual: dict) -> str:
    return _endpoint(docker, plan, role, actual)["IPAddress"]


def _target(docker, deployment, role: str, port) -> _Target:
    plan = deployment.plan
    namespace = plan.binding.namespace
    actual = docker.inspect(namespace + "-" + role)
    expected_labels = containers.labels(deployment, plan.expected_state.environment_revision + 1)
    ports = containers.port_bindings(plan.normalized_spec.services[role])
    published = {key: value for key, value in ((actual.get("NetworkSettings") or {}).get("Ports") or {}).items() if value}
    if (
        not actual["State"]["Running"]
        or not expected_labels.items() <= (actual["Config"].get("Labels") or {}).items()
        or actual["Image"] != plan.step_inputs["service_update"]["expected_loaded_image_ids"][role]
        or (actual["HostConfig"].get("PortBindings") or {}) != ports
        or (published and published != ports)
    ):
        raise RemoteError("remote_actual_state_drift")

    endpoint = _endpoint(docker, plan, role, actual)
    return _Target(
        role,
        actual["Id"],
        endpoint["NetworkID"],
        (endpoint["IPAddress"], port.target),
        (port.host_ip, port.published),
        bool(published),
    )


class _Forward(BaseRequestHandler):
    def handle(self):
        server = self.server
        # 每次连接都重新查容器，不能把旧 IP 上的新服务交给原部署。
        if _target(server.docker, server.deployment, server.target.role, server.port) != server.target:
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

    def __init__(self, docker, deployment, target: _Target, port):
        self.docker = docker
        self.deployment = deployment
        self.target = target
        self.port = port
        try:
            super().__init__(target.loopback, _Forward)
        except OSError:
            raise RemoteError("remote_network_ownership_conflict") from None

    def handle_error(self, *_):
        # 关闭失败的连接，不记录请求内容和 Docker 异常。
        pass


class FrontendLoopback:
    """按 binding_id 管理多个独立本地回环转发器，天然隔离同机多环境端口。"""

    def __init__(self):
        self._relays: dict[str, list[_Relay]] = {}
        self.published: dict[str, set[int]] = {}

    def active_binding_ids(self) -> set[str]:
        return set(self._relays)

    def active_ports(self, binding_id: str | None = None) -> tuple[int, ...]:
        if hasattr(binding_id, "binding_id"):
            binding_id = binding_id.binding_id
        ports: set[int] = set()
        if binding_id is None:
            for items in self.published.values():
                ports.update(items)
            for relays in self._relays.values():
                ports.update(relay.server_address[1] for relay in relays)
        else:
            ports.update(self.published.get(binding_id, ()))
            for relay in self._relays.get(binding_id, ()):
                ports.add(relay.server_address[1])
        return tuple(sorted(ports))

    def conflicting_ports(self, exclude_binding_id: str | None = None) -> tuple[int, ...]:
        if hasattr(exclude_binding_id, "binding_id"):
            exclude_binding_id = exclude_binding_id.binding_id
        ports = listening_ports()
        if exclude_binding_id is not None:
            ports.difference_update(self.published.get(exclude_binding_id, ()))
            for relay in self._relays.get(exclude_binding_id, ()):
                ports.discard(relay.server_address[1])
        return tuple(sorted(ports))

    def require_available(self, plan) -> None:
        endpoints = entry_endpoints(plan)
        if not endpoints:
            return
        conflicting = set(self.conflicting_ports(exclude_binding_id=plan.binding.binding_id))
        seen: set[int] = set()
        for _, port in endpoints:
            if port.published in seen or port.published in conflicting:
                raise RemoteError("remote_network_ownership_conflict")
            seen.add(port.published)

    def close(self, binding_id: str | None = None) -> None:
        if hasattr(binding_id, "binding_id"):
            binding_id = binding_id.binding_id
        if binding_id is None:
            for relays in self._relays.values():
                for relay in relays:
                    relay.shutdown()
                    relay.server_close()
            self._relays.clear()
            return
        for relay in self._relays.pop(binding_id, ()):
            relay.shutdown()
            relay.server_close()

    def ensure(self, docker, deployment, *, origins: dict[str, object] | None = None, deadline: float | None = None) -> list[_Target]:
        plan = deployment.plan
        binding_id = plan.binding.binding_id
        endpoints = entry_endpoints(plan)
        if not endpoints:
            self.close(binding_id)
            return []

        desired: list[tuple[object, object, _Target]] = []
        for role, port in endpoints:
            source = (origins or {}).get(role, deployment)
            desired.append((source, port, _target(docker, source, role, port)))

        existing = self._relays.get(binding_id, [])
        existing_by_port: dict[int, _Relay] = {relay.server_address[1]: relay for relay in existing}
        desired_ports = {target.loopback[1] for _, _, target in desired}
        kept: list[_Relay] = []

        for relay in existing:
            port_num = relay.server_address[1]
            matched = next((t for _, _, t in desired if t.loopback[1] == port_num), None)
            if matched is None or relay.target != matched:
                relay.shutdown()
                relay.server_close()
                existing_by_port.pop(port_num, None)
            else:
                kept.append(relay)

        targets: list[_Target] = []
        for source, port, target in desired:
            targets.append(target)
            port_num = target.loopback[1]
            remaining = max(0.2, deadline - monotonic()) if deadline is not None else 2.0
            if deadline is not None and monotonic() >= deadline:
                raise ProbeFailure("timeout")
            # 先确认容器目标端口可达。
            try:
                with create_connection(target.address, timeout=remaining):
                    pass
            except TimeoutError:
                raise ProbeFailure("timeout") from None
            except OSError:
                raise ProbeFailure("unreachable") from None

            if port_num in existing_by_port:
                continue

            # 若 Docker 本身已直接发布 127.0.0.1 端口并连通，则无需重复建立转发器。
            direct_ok = False
            if target.published:
                with suppress(OSError):
                    with create_connection(target.loopback, timeout=min(remaining, 2.0)):
                        direct_ok = True
            if not direct_ok:
                relay = _Relay(docker, source, target, port)
                Thread(target=relay.serve_forever, daemon=True).start()
                kept.append(relay)
                existing_by_port[port_num] = relay

        if kept:
            self._relays[binding_id] = kept
        else:
            self._relays.pop(binding_id, None)
        return targets

    def verify(self, docker, deployment, *, origins: dict[str, object] | None = None, deadline: float | None = None) -> list[_Target]:
        return self.ensure(docker, deployment, origins=origins, deadline=deadline)
