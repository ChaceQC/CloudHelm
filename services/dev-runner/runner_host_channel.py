"""Runner 守护进程向 Hub 核实启动和网络授权，独立控制器负责执行。"""

import json
import socket

from packages.contracts.p1.resource_protocol import ExecutorReceipt

from .resource_channel import MAX_MESSAGE, SOCKET


def _line(value):
    return json.dumps(value, separators=(",", ":")).encode("utf-8") + b"\n"


def _read(stream):
    raw = stream.readline(MAX_MESSAGE + 1)
    if len(raw) > MAX_MESSAGE or not raw.endswith(b"\n"):
        raise OSError("resource_channel_response_unavailable")
    try:
        value = json.loads(raw)
    except ValueError:
        raise OSError("resource_channel_response_unavailable") from None
    if not isinstance(value, dict):
        raise OSError("resource_channel_response_unavailable")
    return value


class HostChannel:
    """One registered executor on this host. Requests carry identities and the original request only."""

    def __init__(self, registration, *, socket_path=SOCKET, network_gate=None):
        self.registration, self._socket = registration, socket_path
        self._network_gate = network_gate

    def _call(self, action, reservation_id, *, gate=None, **fields):
        request = {"action": action, "executor_id": self.registration.executor_instance_id,
                   "reservation_id": reservation_id, **fields}
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
            connection.settimeout(45)
            connection.connect(self._socket)
            connection.sendall(_line(request))
            with connection.makefile("rb") as stream:
                response = _read(stream)
                if response == {"status": "gate"} and gate is not None:
                    # The controller holds its ledger lock while this side asks the Hub.
                    try:
                        answer = "closed" if gate() is False else "open"
                    except Exception:
                        answer = "closed"
                    connection.sendall(_line({"gate": answer}))
                    response = _read(stream)
        if response.get("status") != "ok" or "receipt" not in response:
            raise OSError("resource_channel_request_rejected")
        try:
            return None if response["receipt"] is None else ExecutorReceipt.model_validate(response["receipt"])
        except ValueError:
            raise OSError("resource_channel_response_unavailable") from None

    def accept(self, request, *, backend):
        if backend != self.registration.backend:
            raise ValueError("resource_channel_backend_mismatch")
        return self._call("accept", request.identity.reservation_id,
                          request=request.model_dump(mode="json"), backend=backend)

    def start(self, reservation_id, check_current_start):
        return self._call("start", reservation_id, gate=check_current_start)

    def query(self, reservation_id):
        return self._call("query", reservation_id)

    def stop(self, reservation_id):
        return self._call("stop", reservation_id)

    def authorize_network(self, reservation_id, network_id):
        if self._network_gate is None:
            raise OSError("resource_network_gate_required")
        return self._call("network", reservation_id, network_id=network_id,
                          gate=lambda: self._network_gate(reservation_id))


class HostDispatcher:
    """What the build journal uses on a bound group: local receipts, reported best-effort."""

    def __init__(self, channel, requests, report):
        self.runner, self._requests, self._report = channel, dict(requests), report

    def _reported(self, receipt):
        if receipt is not None:
            try:
                self._report(receipt)
            except Exception:
                pass  # The receipt is durable in the local ledger and is sent again later.
        return receipt

    def deliver(self, reservation_id):
        request = self._requests.get(reservation_id)
        if request is None:
            raise OSError("resource_channel_reservation_unknown")
        return self._reported(self.runner.accept(request.resources, backend=request.backend))

    def start(self, reservation_id, check_current_start):
        if reservation_id not in self._requests:
            raise OSError("resource_channel_reservation_unknown")
        return self._reported(self.runner.start(reservation_id, check_current_start))

    def stop(self, reservation_id):
        if reservation_id not in self._requests:
            raise OSError("resource_channel_reservation_unknown")
        return self._reported(self.runner.stop(reservation_id))

    def reconcile(self, reservation_id):
        return self._reported(self.runner.query(reservation_id))
