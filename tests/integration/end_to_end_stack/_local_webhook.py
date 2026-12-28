"""轻量真实本地 HTTP Webhook 接收与送达状态回查服务，及动态端口分配辅助。"""

from __future__ import annotations

from datetime import UTC, datetime
import hashlib
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import socket
import threading
import time
from typing import Any
from urllib.parse import parse_qs, urlsplit

FORBIDDEN_PORTS = frozenset({55433})


def alloc_free_port(*, avoid: frozenset[int] = FORBIDDEN_PORTS) -> int:
    """动态分配一个本机空闲端口，确保避开指定端口。"""
    for _ in range(64):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.bind(("127.0.0.1", 0))
            port = int(probe.getsockname()[1])
        if port not in avoid:
            return port
    raise RuntimeError("未能分配到可用的动态测试端口")


def alloc_free_ports(count: int, *, avoid: frozenset[int] = FORBIDDEN_PORTS) -> list[int]:
    """同时占用并分配多个互不冲突的本机空闲端口。"""
    sockets, ports = [], []
    try:
        while len(ports) < count:
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.bind(("127.0.0.1", 0))
            port = int(sock.getsockname()[1])
            if port in avoid or port in ports:
                sock.close()
                continue
            ports.append(port)
            sockets.append(sock)
        return ports
    finally:
        for sock in sockets:
            sock.close()


def scenario_envelope(
    group: str, title: str, started_at: str, started_mono: float,
    operation_ids: list[str], details: dict[str, Any],
) -> dict[str, Any]:
    """生成统一脱敏验收返回结构。"""
    return {
        "group": group, "title": title, "status": "passed",
        "started_at": started_at, "finished_at": datetime.now(UTC).isoformat(),
        "duration_seconds": round(time.monotonic() - started_mono, 3),
        "operation_ids": list(dict.fromkeys(op for op in operation_ids if op)),
        "details": details,
    }


class LocalWebhookServer:
    """本机真实 HTTP Webhook 接收与 GET 状态回查服务，仅记录脱敏元数据。"""

    def __init__(self, *, secret: str | None = None, path: str = "/hooks") -> None:
        self._secret = secret
        self.path = path if path.startswith("/") else "/" + path
        self._lock = threading.Lock()
        self._deliveries: list[dict[str, Any]] = []
        self._by_id: dict[str, dict[str, Any]] = {}
        self._queries: list[dict[str, Any]] = []
        self.port = alloc_free_port()
        self._server = ThreadingHTTPServer(("127.0.0.1", self.port), self._make_handler())
        self._thread = threading.Thread(target=self._server.serve_forever, args=(0.05,), daemon=True)
        self._thread.start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}{self.path}"

    @property
    def records(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(item) for item in self._deliveries]

    @property
    def queries(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(item) for item in self._queries]

    def for_incident(self, incident_id: str) -> list[dict[str, Any]]:
        return [item for item in self.records if item.get("incident_id") == incident_id]

    def _verify_signature(self, header_value: str | None, raw_body: bytes) -> bool:
        if not self._secret:
            return True
        if not header_value:
            return False
        expected = "sha256=" + hmac.new(self._secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
        return hmac.compare_digest(header_value, expected)

    def _record_post(self, headers, raw_body: bytes) -> dict[str, Any]:
        delivery_id = headers.get("X-CloudHelm-Delivery-Id") or headers.get("Idempotency-Key") or ""
        sig = headers.get("X-CloudHelm-Signature-256")
        try:
            parsed = json.loads(raw_body.decode("utf-8"))
        except ValueError:
            parsed = {}
        with self._lock:
            receipt_id = f"rcpt-{len(self._deliveries) + 1}"
            record = {
                "delivery_id": delivery_id or receipt_id, "receipt_id": receipt_id,
                "incident_id": parsed.get("incident_id"), "change": parsed.get("change"),
                "severity": parsed.get("severity"), "environment_id": parsed.get("environment_id"),
                "signature_present": bool(sig), "signature_valid": self._verify_signature(sig, raw_body),
                "body_bytes": len(raw_body), "received_at": datetime.now(UTC).isoformat(),
            }
            self._deliveries.append(record)
            self._by_id[record["delivery_id"]] = record
            return record

    def _lookup_query(self, delivery_id: str) -> dict[str, Any] | None:
        with self._lock:
            hit = self._by_id.get(delivery_id)
            self._queries.append({"delivery_id": delivery_id, "found": hit is not None})
            return dict(hit) if hit is not None else None

    def _make_handler(self):
        parent = self

        class _Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def _send(self, code: int, payload: dict[str, Any], receipt_id: str | None = None) -> None:
                body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Connection", "close")
                if receipt_id:
                    self.send_header("X-CloudHelm-Receipt-Id", receipt_id)
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self) -> None:
                if urlsplit(self.path).path != parent.path:
                    return self._send(404, {"error": "not_found"})
                raw = self.rfile.read(int(self.headers.get("Content-Length", "0") or "0"))
                rec = parent._record_post(self.headers, raw)
                self._send(200, {"status": "delivered", "receipt_id": rec["receipt_id"]}, rec["receipt_id"])

            def do_GET(self) -> None:
                parsed = urlsplit(self.path)
                if parsed.path != parent.path:
                    return self._send(404, {"error": "not_found"})
                did = (parse_qs(parsed.query).get("delivery_id") or [self.headers.get("X-CloudHelm-Delivery-Id") or ""])[0]
                found = parent._lookup_query(did)
                if found is None:
                    return self._send(404, {"status": "not_found"})
                self._send(200, {"status": "delivered", "receipt_id": found["receipt_id"]}, found["receipt_id"])

            def log_message(self, *_args) -> None:
                return

        return _Handler

    def close(self) -> None:
        self._server.shutdown()
        self._thread.join(timeout=5.0)
        self._server.server_close()

    def __enter__(self) -> "LocalWebhookServer":
        return self

    def __exit__(self, *_exc) -> None:
        self.close()
