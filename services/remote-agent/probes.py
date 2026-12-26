"""独立后台异步探测与日志采证工作器：使用独立通道，不阻塞主控制通道也不触碰主线程账本。"""

from __future__ import annotations

import http.client
import json
import queue
import socket
import threading
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime
from time import monotonic

from packages.contracts.nodes.remote_channel import (
    RemoteEvidenceReportRequest,
    RemoteProbeReportRequest,
)
from packages.contracts.operations.evidence import EvidenceBatch
from packages.contracts.operations.probes import ProbeJob, ProbeReport, ProbeResult, ProbeSettings
from .evidence import Collector
from .ledger import RemoteError
from .loopback import container_ip, entry_endpoints

_MAX_PROBE_BYTES = 64 * 1024


def _resolve_json_path(data: object, dotted_path: str) -> tuple[bool, object]:
    current = data
    for segment in dotted_path.split("."):
        if isinstance(current, dict) and segment in current:
            current = current[segment]
        elif isinstance(current, list) and segment.isdecimal():
            index = int(segment)
            if 0 <= index < len(current):
                current = current[index]
            else:
                return False, None
        else:
            return False, None
    return True, current


def _json_value_matches(actual: object, expected: object) -> bool:
    if isinstance(actual, bool) or isinstance(expected, bool):
        return type(actual) is type(expected) and actual == expected
    if expected is None:
        return actual is None
    if isinstance(expected, (int, float)) and isinstance(actual, (int, float)):
        return actual == expected
    return type(actual) is type(expected) and actual == expected


def execute_http_probe(host: str, port: int, host_header: str, settings: ProbeSettings) -> ProbeResult:
    started = monotonic()
    deadline = started + settings.timeout_seconds
    status: int | None = None

    def make(reason: str) -> ProbeResult:
        return ProbeResult(
            status_code=status,
            duration_ms=int((monotonic() - started) * 1000),
            passed=reason == "ok",
            reason=reason,
        )

    headers = {"Host": host_header, "Accept-Encoding": "identity", "Connection": "close"}
    headers.update(settings.headers)
    try:
        remaining = deadline - monotonic()
        if remaining <= 0:
            return make("timeout")
        with closing(http.client.HTTPConnection(host, port, timeout=remaining)) as conn:
            conn.request(settings.method, settings.path or "/", headers=headers)
            remaining = deadline - monotonic()
            if remaining <= 0:
                return make("timeout")
            if conn.sock is not None:
                conn.sock.settimeout(remaining)
            response = conn.getresponse()
            if not (100 <= response.status <= 599):
                return make("invalid_response")
            status = response.status
            if status not in settings.expected_statuses:
                return make("http_status")
            content_length = response.getheader("Content-Length")
            if content_length is not None and content_length.strip().isdecimal():
                if int(content_length.strip()) > _MAX_PROBE_BYTES:
                    return make("too_large")
            body = bytearray()
            if settings.method != "HEAD":
                while True:
                    remaining = deadline - monotonic()
                    if remaining <= 0:
                        return make("timeout")
                    if conn.sock is not None:
                        conn.sock.settimeout(remaining)
                    chunk = response.read(8192)
                    if not chunk:
                        break
                    if len(body) + len(chunk) > _MAX_PROBE_BYTES:
                        return make("too_large")
                    body.extend(chunk)
    except TimeoutError:
        return make("timeout")
    except http.client.HTTPException:
        return make("invalid_response")
    except OSError:
        return make("unreachable")

    if settings.body_contains is not None:
        text = body.decode("utf-8", errors="replace")
        if settings.body_contains not in text:
            return make("assertion_failed")

    if settings.json_assertions:
        try:
            parsed = json.loads(body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError, RecursionError):
            return make("invalid_response")
        for path, expected in settings.json_assertions.items():
            found, actual = _resolve_json_path(parsed, path)
            if not found or not _json_value_matches(actual, expected):
                return make("assertion_failed")

    return make("ok")


def execute_tcp_probe(host: str, port: int, timeout_seconds: int) -> ProbeResult:
    started = monotonic()

    def make(reason: str) -> ProbeResult:
        return ProbeResult(
            status_code=None,
            duration_ms=int((monotonic() - started) * 1000),
            passed=reason == "ok",
            reason=reason,
        )

    try:
        with socket.create_connection((host, port), timeout=timeout_seconds):
            return make("ok")
    except TimeoutError:
        return make("timeout")
    except ConnectionRefusedError:
        return make("tcp_refused")
    except OSError:
        return make("unreachable")


@dataclass(frozen=True)
class ProbeEvidenceSnapshot:
    """主线程构造后投递给后台线程的只读快照，完全与 SQLite 账本解耦。"""

    binding: object
    plan: object | None
    service_states: dict[str, str]
    containers_map: dict[str, str]
    secret_values: tuple[str, ...]
    has_loopback: bool
    observed_at: datetime
    jobs: tuple[ProbeJob, ...]
    collect_evidence: bool


def run_probe_job(docker, snapshot: ProbeEvidenceSnapshot, job: ProbeJob) -> ProbeResult:
    settings = job.settings
    unavailable = ProbeResult(status_code=None, duration_ms=0, passed=False, reason="unreachable")
    plan = snapshot.plan
    if plan is None or plan.binding != snapshot.binding:
        return unavailable
    if job.plan_id is not None and job.plan_id != plan.plan_id:
        return unavailable
    service = settings.service
    if snapshot.service_states.get(service) != "running":
        return unavailable

    if settings.source == "internal_http":
        if snapshot.has_loopback:
            for role, port in entry_endpoints(plan):
                if role == service and port.target == settings.port:
                    return execute_http_probe(
                        port.host_ip,
                        port.published,
                        f"{port.host_ip}:{port.published}",
                        settings,
                    )
        try:
            actual = docker.inspect(plan.binding.namespace + "-" + service)
            ip = container_ip(docker, plan, service, actual)
        except RemoteError:
            return unavailable
        return execute_http_probe(ip, settings.port, f"{service}:{settings.port}", settings)

    if settings.source == "internal_tcp":
        try:
            actual = docker.inspect(plan.binding.namespace + "-" + service)
            ip = container_ip(docker, plan, service, actual)
        except RemoteError:
            return unavailable
        return execute_tcp_probe(ip, settings.port, settings.timeout_seconds)

    return unavailable


class AsyncProbeWorker:
    """后台守护线程：串行消费探测与采证快照，经独立 Channel 异步上报，不阻塞主循环。"""

    def __init__(self, *, docker, registration, utc_now, channel_factory, max_queue: int = 32):
        self._docker = docker
        self._registration = registration
        self._utc_now = utc_now
        self._channel_factory = channel_factory
        self._collector = Collector()
        self._queue: queue.Queue[ProbeEvidenceSnapshot | None] = queue.Queue(maxsize=max_queue)
        self._stop = threading.Event()
        self._channel = None
        self._owns_channel = False
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="cloudhelm-probe-worker", daemon=True)
        self._thread.start()

    def submit(self, snapshot: ProbeEvidenceSnapshot) -> bool:
        if self._stop.is_set():
            return False
        if not snapshot.jobs and not (snapshot.collect_evidence and snapshot.containers_map):
            return False
        if self._thread is None or not self._thread.is_alive():
            self.start()
        try:
            self._queue.put_nowait(snapshot)
            return True
        except queue.Full:
            # 队列满时丢弃最旧的一项以优先保留最新探测与证据，绝不阻塞主循环。
            try:
                self._queue.get_nowait()
                self._queue.task_done()
            except queue.Empty:
                pass
            try:
                self._queue.put_nowait(snapshot)
                return True
            except queue.Full:
                return False

    def _ensure_channel(self):
        if self._channel is None and self._channel_factory is not None:
            channel, owns = self._channel_factory()
            self._channel = channel
            self._owns_channel = owns
        return self._channel

    def _process(self, snapshot: ProbeEvidenceSnapshot) -> None:
        channel = self._ensure_channel()
        if channel is None:
            return
        binding_id = snapshot.binding.binding_id
        target = self._registration

        if snapshot.jobs and hasattr(channel, "report_probes"):
            reports: list[ProbeReport] = []
            for job in snapshot.jobs:
                if self._stop.is_set():
                    return
                outcome = run_probe_job(self._docker, snapshot, job)
                reports.append(ProbeReport(job=job, observed_at=self._utc_now(), result=outcome))
            if reports:
                request = RemoteProbeReportRequest(
                    binding_id=binding_id,
                    executor_instance=target.executor_instance,
                    generation=target.generation,
                    observed_at=reports[-1].observed_at,
                    probes=tuple(reports),
                )
                try:
                    channel.report_probes(request)
                except Exception:
                    pass

        if snapshot.collect_evidence and snapshot.containers_map and hasattr(channel, "report_evidence"):
            if self._stop.is_set():
                return
            samples = self._collector.collect_snapshot(
                self._docker,
                binding_id=binding_id,
                observed_at=snapshot.observed_at,
                service_states=snapshot.service_states,
                containers_map=snapshot.containers_map,
                secret_values=snapshot.secret_values,
            )
            if samples:
                request = RemoteEvidenceReportRequest(
                    binding_id=binding_id,
                    executor_instance=target.executor_instance,
                    generation=target.generation,
                    observed_at=snapshot.observed_at,
                    evidence=EvidenceBatch(samples=samples),
                )
                try:
                    channel.report_evidence(request)
                except Exception:
                    pass

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                item = self._queue.get(timeout=0.5)
            except queue.Empty:
                continue
            try:
                if item is None:
                    return
                self._process(item)
            except Exception:
                pass
            finally:
                self._queue.task_done()

    def close(self, *, timeout: float = 2.0) -> None:
        self._stop.set()
        if self._thread is not None and self._thread.is_alive():
            try:
                self._queue.put_nowait(None)
            except queue.Full:
                pass
            self._thread.join(timeout=timeout)
        if self._channel is not None and self._owns_channel and hasattr(self._channel, "close"):
            try:
                self._channel.close()
            except Exception:
                pass
        self._channel = None
        self._owns_channel = False
