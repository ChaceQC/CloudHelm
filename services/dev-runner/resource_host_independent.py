"""Root resource controller of an independent Runner host; it holds no database connection.

The Hub's reservation arrives with the accept request. The current start gate is
asked back over the same connection, under the ledger lock, and answered by the
Runner daemon that alone talks to the Hub.
"""

import json
import os
import socket
import stat
import struct
from typing import Self

from pydantic import Field, model_validator

from modules.platform_paths import resource_control_socket, runtime_gid, runtime_uid
from packages.contracts.p0.decision_common import Contract, Identifier
from packages.contracts.p0.resource_contracts import ResourceRequest
from packages.contracts.p1.resource_protocol import Backend

from .resource_channel import MAX_MESSAGE, SOCKET
from .resource_host import _host_lock, boundary_for
from .resource_ledger import ResourceLedger
from .resource_runtime import ResourceRunner

GATE_REQUEST = b'{"status":"gate"}\n'


class IndependentRequest(Contract):
    action: str = Field(pattern="^(accept|start|query|stop)$")
    executor_id: Identifier
    reservation_id: Identifier
    request: ResourceRequest | None = None
    backend: Backend | None = None

    @model_validator(mode="after")
    def check_action(self) -> Self:
        carried = self.request is not None and self.backend is not None
        if self.action != "accept":
            if self.request is not None or self.backend is not None:
                raise ValueError("resource_host_request_unexpected")
        elif not carried or self.request.identity.reservation_id != self.reservation_id:
            raise ValueError("resource_host_request_required")
        return self


def local_runners(configuration):
    runners = {}
    for entry in configuration.registrations:
        identity = entry.runner.executor_instance_id
        if identity in runners:
            raise ValueError("resource_host_duplicate_runner")
        ledger = ResourceLedger(entry.pool, entry.runner)
        runners[identity] = ResourceRunner(ledger, boundary_for(entry, ledger))
    return runners


def _handle(runners, connection, stream):
    raw = stream.readline(MAX_MESSAGE + 1)
    if len(raw) > MAX_MESSAGE or not raw.endswith(b"\n"):
        raise ValueError("resource_host_request_bound_exceeded")
    request = IndependentRequest.model_validate_json(raw)
    runner = runners[request.executor_id]

    def current_start():
        # Called under the ledger lock. Anything but an explicit open answer closes the gate.
        connection.sendall(GATE_REQUEST)
        answer = stream.readline(256)
        if not answer.endswith(b"\n") or json.loads(answer) != {"gate": "open"}:
            raise ValueError("resource_start_gate_closed")

    if request.action == "accept":
        runner.accept(request.request, backend=request.backend)
    elif request.action == "start":
        runner.start(request.reservation_id, current_start)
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
    runners = local_runners(configuration)
    with _host_lock():
        serve_runners(runners)
