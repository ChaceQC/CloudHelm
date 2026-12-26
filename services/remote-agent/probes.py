"""独立后台异步探测与日志采证工作器：有界并发、环境隔离、过期跳过，不阻塞主控制通道。"""

from __future__ import annotations

from collections import deque
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime
import http.client
import json
import socket
import threading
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
_DEFAULT_MAX_WORKERS = 4
_MAX_INTRA_BINDING_WORKERS = 2


def is_probe_job_expired(job: ProbeJob, now: datetime) -> bool:
    """检查探针作业是否已超过 Hub 指定的有效期（基于同步后的 Hub UTC 时间）。"""
    if job.expires_at is None:
        return False
    current = now if now.tzinfo is not None else now.replace(tzinfo=UTC)
    expires = job.expires_at if job.expires_at.tzinfo is not None else job.expires_at.replace(tzinfo=UTC)
    return current >= expires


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
    """后台有界并发探测与采证工作器：按环境轮转隔离并发执行，不阻塞主控制循环。"""

    def __init__(
        self,
        *,
        docker,
        registration,
        utc_now,
        channel_factory,
        max_queue: int = 32,
        max_workers: int = _DEFAULT_MAX_WORKERS,
    ):
        self._docker = docker
        self._registration = registration
        self._utc_now = utc_now
        self._channel_factory = channel_factory
        self._collector = Collector()
        self._max_queue = max(4, int(max_queue))
        self._max_workers = max(1, min(8, int(max_workers)))
        self._per_binding_limit = max(2, min(8, self._max_queue // 4 or 2))

        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._pending_by_binding: dict[str, deque[ProbeEvidenceSnapshot]] = {}
        self._binding_order: deque[str] = deque()
        self._running_bindings: set[str] = set()
        self._active_tasks = 0
        self._total_queued = 0

        self._stop = threading.Event()
        self._channel_lock = threading.Lock()
        self._collector_lock = threading.Lock()
        self._channel = None
        self._owns_channel = False
        self._thread: threading.Thread | None = None
        self._executor: ThreadPoolExecutor | None = None

    def start(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop.clear()
            if self._executor is None:
                self._executor = ThreadPoolExecutor(
                    max_workers=self._max_workers,
                    thread_name_prefix="cloudhelm-probe-exec",
                )
            self._thread = threading.Thread(
                target=self._run,
                name="cloudhelm-probe-worker",
                daemon=True,
            )
            self._thread.start()

    def submit(self, snapshot: ProbeEvidenceSnapshot) -> bool:
        if self._stop.is_set():
            return False
        if not snapshot.jobs and not (snapshot.collect_evidence and snapshot.containers_map):
            return False
        if self._thread is None or not self._thread.is_alive():
            self.start()

        binding_id = snapshot.binding.binding_id
        with self._cond:
            if self._stop.is_set():
                return False
            bucket = self._pending_by_binding.setdefault(binding_id, deque())
            if len(bucket) >= self._per_binding_limit:
                bucket.popleft()
                self._total_queued = max(0, self._total_queued - 1)
            elif self._total_queued >= self._max_queue:
                # 全局队列满时丢弃最旧的一项，优先保留最新快照，绝不阻塞主循环。
                for victim_id in list(self._binding_order):
                    victim_bucket = self._pending_by_binding.get(victim_id)
                    if victim_bucket:
                        victim_bucket.popleft()
                        self._total_queued = max(0, self._total_queued - 1)
                        if not victim_bucket:
                            self._pending_by_binding.pop(victim_id, None)
                            try:
                                self._binding_order.remove(victim_id)
                            except ValueError:
                                pass
                        break
            bucket.append(snapshot)
            self._total_queued += 1
            if binding_id not in self._binding_order:
                self._binding_order.append(binding_id)
            self._cond.notify_all()
            return True

    def _ensure_channel(self):
        with self._channel_lock:
            if self._channel is None and self._channel_factory is not None:
                channel, owns = self._channel_factory()
                self._channel = channel
                self._owns_channel = owns
            return self._channel

    def _execute_one_job(self, snapshot: ProbeEvidenceSnapshot, job: ProbeJob) -> ProbeReport | None:
        if self._stop.is_set():
            return None
        if is_probe_job_expired(job, self._utc_now()):
            return None
        outcome = run_probe_job(self._docker, snapshot, job)
        observed_at = self._utc_now()
        if self._stop.is_set():
            return None
        return ProbeReport(job=job, observed_at=observed_at, result=outcome)

    def _run_jobs(self, snapshot: ProbeEvidenceSnapshot) -> list[ProbeReport]:
        now = self._utc_now()
        active_jobs = tuple(job for job in snapshot.jobs if not is_probe_job_expired(job, now))
        if not active_jobs:
            return []
        if len(active_jobs) == 1:
            report = self._execute_one_job(snapshot, active_jobs[0])
            return [report] if report is not None else []

        reports: list[ProbeReport] = []
        intra_workers = min(_MAX_INTRA_BINDING_WORKERS, len(active_jobs))
        with ThreadPoolExecutor(max_workers=intra_workers, thread_name_prefix="cloudhelm-probe-job") as pool:
            futures = [pool.submit(self._execute_one_job, snapshot, job) for job in active_jobs]
            for future in as_completed(futures):
                if self._stop.is_set():
                    break
                try:
                    report = future.result()
                except Exception:
                    continue
                if report is not None:
                    reports.append(report)
        return reports

    def _process(self, snapshot: ProbeEvidenceSnapshot) -> None:
        channel = self._ensure_channel()
        if channel is None:
            return
        binding_id = snapshot.binding.binding_id
        target = self._registration

        if snapshot.jobs and hasattr(channel, "report_probes"):
            reports = self._run_jobs(snapshot)
            if reports and not self._stop.is_set():
                latest_observed = max(item.observed_at for item in reports)
                request = RemoteProbeReportRequest(
                    binding_id=binding_id,
                    executor_instance=target.executor_instance,
                    generation=target.generation,
                    observed_at=latest_observed,
                    probes=tuple(reports),
                )
                try:
                    with self._channel_lock:
                        channel.report_probes(request)
                except Exception:
                    pass

        if snapshot.collect_evidence and snapshot.containers_map and hasattr(channel, "report_evidence"):
            if self._stop.is_set():
                return
            with self._collector_lock:
                samples = self._collector.collect_snapshot(
                    self._docker,
                    binding_id=binding_id,
                    observed_at=snapshot.observed_at,
                    service_states=snapshot.service_states,
                    containers_map=snapshot.containers_map,
                    secret_values=snapshot.secret_values,
                )
            if samples and not self._stop.is_set():
                request = RemoteEvidenceReportRequest(
                    binding_id=binding_id,
                    executor_instance=target.executor_instance,
                    generation=target.generation,
                    observed_at=snapshot.observed_at,
                    evidence=EvidenceBatch(samples=samples),
                )
                try:
                    with self._channel_lock:
                        channel.report_evidence(request)
                except Exception:
                    pass

    def _execute_binding_task(self, binding_id: str, snapshot: ProbeEvidenceSnapshot) -> None:
        try:
            self._process(snapshot)
        except Exception:
            pass
        finally:
            with self._cond:
                self._running_bindings.discard(binding_id)
                self._active_tasks = max(0, self._active_tasks - 1)
                self._cond.notify_all()

    def _pop_ready_snapshot_locked(self) -> tuple[str, ProbeEvidenceSnapshot] | None:
        if self._active_tasks >= self._max_workers or not self._binding_order:
            return None
        checked = len(self._binding_order)
        for _ in range(checked):
            binding_id = self._binding_order.popleft()
            bucket = self._pending_by_binding.get(binding_id)
            if not bucket:
                self._pending_by_binding.pop(binding_id, None)
                continue
            if binding_id in self._running_bindings:
                self._binding_order.append(binding_id)
                continue
            snapshot = bucket.popleft()
            self._total_queued = max(0, self._total_queued - 1)
            if bucket:
                self._binding_order.append(binding_id)
            else:
                self._pending_by_binding.pop(binding_id, None)
            self._running_bindings.add(binding_id)
            self._active_tasks += 1
            return binding_id, snapshot
        return None

    def _run(self) -> None:
        while not self._stop.is_set():
            ready: tuple[str, ProbeEvidenceSnapshot] | None = None
            with self._cond:
                ready = self._pop_ready_snapshot_locked()
                if ready is None and not self._stop.is_set():
                    self._cond.wait(timeout=0.5)
                    continue
            if ready is None:
                continue
            binding_id, snapshot = ready
            executor = self._executor
            if executor is None or self._stop.is_set():
                with self._cond:
                    self._running_bindings.discard(binding_id)
                    self._active_tasks = max(0, self._active_tasks - 1)
                    self._cond.notify_all()
                break
            try:
                executor.submit(self._execute_binding_task, binding_id, snapshot)
            except RuntimeError:
                with self._cond:
                    self._running_bindings.discard(binding_id)
                    self._active_tasks = max(0, self._active_tasks - 1)
                    self._cond.notify_all()
                break

    def close(self, *, timeout: float = 2.0) -> None:
        self._stop.set()
        with self._cond:
            self._pending_by_binding.clear()
            self._binding_order.clear()
            self._total_queued = 0
            self._cond.notify_all()
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=timeout)
        executor = self._executor
        self._executor = None
        if executor is not None:
            executor.shutdown(wait=False, cancel_futures=True)
        with self._channel_lock:
            if self._channel is not None and self._owns_channel and hasattr(self._channel, "close"):
                try:
                    self._channel.close()
                except Exception:
                    pass
            self._channel = None
            self._owns_channel = False
