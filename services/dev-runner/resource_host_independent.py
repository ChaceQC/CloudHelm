"""独立 Runner 的资源控制器。启动和网络授权时，在账本锁内通过原连接请守护进程向 Hub 核实权限。"""

import json
import os
import socket
import stat
import struct
from typing import Self

from pydantic import model_validator

from modules.platform_paths import resource_control_socket, runtime_gid, runtime_uid
from packages.contracts.p0.resource_contracts import ResourceRequest
from packages.contracts.p1.resource_protocol import DEVELOPMENT_BACKEND, Backend

from .resource_channel import MAX_MESSAGE
from .resource_host import HostRequest, _host_lock, local_runners
from .resource_recovery import reconcile_host

GATE_REQUEST = b'{"status":"gate"}\n'


class IndependentRequest(HostRequest):
    request: ResourceRequest | None = None
    backend: Backend | None = None

    @model_validator(mode="after")
    def check_action(self) -> Self:
        if self.action == "network" and self.network_id is None:
            raise ValueError("resource_network_identity_required")
        if self.action != "network" and self.network_id is not None:
            raise ValueError("resource_network_identity_unexpected")
        carried = self.request is not None and self.backend is not None
        if self.action != "accept":
            if self.request is not None or self.backend is not None:
                raise ValueError("resource_host_request_unexpected")
        elif not carried or self.request.identity.reservation_id != self.reservation_id:
            raise ValueError("resource_host_request_required")
        return self


def _handle(runners, connection, stream):
    raw = stream.readline(MAX_MESSAGE + 1)
    if len(raw) > MAX_MESSAGE or not raw.endswith(b"\n"):
        raise ValueError("resource_host_request_bound_exceeded")
    request = IndependentRequest.model_validate_json(raw)
    runner = runners[request.executor_id]

    def check_gate():
        # Called under the ledger lock. Anything but an explicit open answer closes the gate.
        connection.sendall(GATE_REQUEST)
        answer = stream.readline(256)
        if not answer.endswith(b"\n") or json.loads(answer) != {"gate": "open"}:
            raise ValueError("resource_start_gate_closed")

    if request.action == "accept":
        runner.accept(request.request, backend=request.backend)
    elif request.action == "start":
        runner.start(request.reservation_id, check_gate)
    elif request.action == "network":
        from .resource_network import authorize

        with runner.ledger.locked() as db:
            resources, receipt = runner._read(db, request.reservation_id)
            if receipt.state != "running":
                raise ValueError("resource_network_requires_running_binding")
            # 只有节点验收和发布验证需要网络，Hub 再按原预留检查当前步骤的权限。
            if (runner.registration.backend != DEVELOPMENT_BACKEND or resources.hard_limits.preview_slots
                    or resources.identity.conflict_keys != (f"node-check-{request.reservation_id}",)):
                raise ValueError("resource_network_scope_mismatch")
            check_gate()
            authorize(runner.boundary, resources, request.network_id)
    elif request.action == "stop":
        runner.stop(request.reservation_id)
    receipt = runner.query(request.reservation_id)
    return {"status": "ok", "receipt": None if receipt is None else receipt.model_dump(mode="json")}


def serve_runners(runners, path=None, *, owner=0):
    """Serve the bounded line protocol to the socket owner and the service UID only."""
    socket_path = resource_control_socket() if path is None else path
    service_uid, service_gid = runtime_uid(), runtime_gid()
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
        listener.bind(socket_path)
        identity = os.lstat(socket_path)
        os.chown(socket_path, owner, service_gid)
        os.chmod(socket_path, 0o660)
        listener.listen(8)
        try:
            while True:
                connection, _ = listener.accept()
                with connection:
                    connection.settimeout(50)
                    try:
                        credentials = connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
                        if struct.unpack("3i", credentials)[1] not in {owner, service_uid}:
                            raise ValueError("resource_host_peer_rejected")
                        with connection.makefile("rb") as stream:
                            response = _handle(runners, connection, stream)
                    except Exception:
                        response = {"status": "rejected"}  # No ledger, boundary or daemon exception text.
                    try:
                        connection.sendall(json.dumps(response, separators=(",", ":")).encode("utf-8") + b"\n")
                    except OSError:
                        pass  # A lost reply does not stop the host or erase its durable receipt.
        finally:
            current = os.lstat(socket_path)
            if stat.S_ISSOCK(current.st_mode) and (current.st_dev, current.st_ino) == (
                    identity.st_dev, identity.st_ino):
                os.unlink(socket_path)


def serve_independent(configuration):
    with _host_lock():
        runners = local_runners(configuration)
        reconcile_host(runners)
        serve_runners(runners)
