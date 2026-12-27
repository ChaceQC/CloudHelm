"""部署健康检查窗口与 HTTP/TCP/exec/process/heartbeat 探针执行。"""

from __future__ import annotations

from contextlib import closing
from http.client import HTTPConnection, HTTPException
from pathlib import PurePosixPath
import socket
import time

from . import containers
from .ledger import RemoteError
from .loopback import ProbeFailure, container_ip, entry_endpoints

_HEARTBEAT_CHECK_SCRIPT = (
    'p="$1"; '
    '[ -f "$p" ] && [ ! -d "$p" ] || exit 11; '
    'now=$(date +%s) || exit 12; '
    'mtime=$(stat -c %Y "$p" 2>/dev/null) || exit 13; '
    'printf "%s %s\\n" "$now" "$mtime"'
)


def run_http_probe(
    host: str,
    port: int,
    host_header: str,
    path: str,
    status_min: int,
    status_max: int,
    timeout: float,
) -> None:
    try:
        with closing(HTTPConnection(host, port, timeout=timeout)) as conn:
            conn.request("GET", path, headers={"Host": host_header, "Connection": "close"})
            resp = conn.getresponse()
            status = resp.status
            resp.read(65_536)
    except TimeoutError:
        raise ProbeFailure("timeout") from None
    except HTTPException:
        raise ProbeFailure("invalid_response") from None
    except OSError:
        raise ProbeFailure("unreachable") from None
    if not (status_min <= status <= status_max):
        raise ProbeFailure("http_status", status)


def run_tcp_probe(ip: str, port: int, timeout: float) -> None:
    try:
        with socket.create_connection((ip, port), timeout=timeout):
            pass
    except TimeoutError:
        raise ProbeFailure("timeout") from None
    except OSError:
        raise ProbeFailure("unreachable") from None


def run_exec_probe(docker, container_name: str, command: list[str] | None, timeout: float) -> None:
    if not command:
        raise RemoteError("remote_health_failed")
    try:
        docker.command("exec", container_name, *command, timeout=max(1, int(timeout)))
    except RemoteError:
        raise RemoteError("remote_health_failed") from None


def _check_container_alive(service: str, actual: dict, restart_baseline: dict[str, int] | None) -> None:
    state = actual.get("State") or {}
    if not state.get("Running") or state.get("OOMKilled"):
        raise RemoteError("remote_health_failed")
    if restart_baseline is not None:
        restarts = int(actual.get("RestartCount", 0))
        if service in restart_baseline:
            if restarts > restart_baseline[service]:
                raise RemoteError("remote_health_failed")
        else:
            restart_baseline[service] = restarts


def run_heartbeat_probe(
    docker,
    container_name: str,
    service: str,
    path: str | None,
    max_age_seconds: int | None,
    timeout: float,
    actual: dict,
    *,
    restart_baseline: dict[str, int] | None = None,
) -> None:
    """核验容器存活无重启，并通过 docker exec 确认心跳文件存在、非目录且修改时间在允许秒数内。"""
    _check_container_alive(service, actual, restart_baseline)
    if (
        not isinstance(path, str)
        or not path.startswith("/")
        or path == "/"
        or "\x00" in path
        or ".." in PurePosixPath(path).parts
    ):
        raise RemoteError("remote_health_failed")
    if type(max_age_seconds) is not int or not 5 <= max_age_seconds <= 600:
        raise RemoteError("remote_health_failed")
    try:
        raw = docker.command(
            "exec", container_name, "sh", "-c", _HEARTBEAT_CHECK_SCRIPT, "_", path,
            timeout=max(1, int(timeout)),
        )
    except RemoteError:
        raise RemoteError("remote_health_failed") from None
    parts = raw.decode("utf-8", errors="ignore").strip().split()
    if len(parts) != 2:
        raise RemoteError("remote_health_failed")
    try:
        container_now = int(parts[0])
        file_mtime = int(parts[1])
    except ValueError:
        raise RemoteError("remote_health_failed") from None
    age = container_now - file_mtime
    if age < -2 or age > max_age_seconds:
        raise RemoteError("remote_health_failed")


def probe_deployment(
    backend,
    deployment,
    *,
    deadline: float | None = None,
    restart_baseline: dict[str, int] | None = None,
) -> None:
    plan = deployment.plan
    namespace = plan.binding.namespace
    health = plan.step_inputs["health_verify"]
    init_roles = containers.init_services(plan)
    inspected: dict[str, dict] = {}

    for service in health["required_services"]:
        actual = backend.docker.inspect(namespace + "-" + service)
        inspected[service] = actual
        state = actual.get("State") or {}
        if service in init_roles:
            if state.get("Status") != "exited" or state.get("ExitCode") != 0:
                raise RemoteError("remote_health_failed")
            continue
        _check_container_alive(service, actual, restart_baseline)

    exposed_map: dict[tuple[str, int], tuple[str, int]] = {}
    for role, port in entry_endpoints(plan):
        exposed_map[(role, port.target)] = (port.host_ip, port.published)
    for ep in (health.get("entry_endpoints") or ()):
        exposed_map[(ep["service"], int(ep["target_port"]))] = (
            ep.get("host_ip", "127.0.0.1"),
            int(ep["published_port"]),
        )

    if backend.loopback:
        update = plan.step_inputs["service_update"]
        downtime = set(update.get("downtime_services") if "downtime_services" in update else plan.normalized_spec.services)
        origins = {}
        for role, _ in entry_endpoints(plan):
            if role in downtime:
                origins[role] = deployment
            else:
                origins[role] = backend._service_origin(deployment, plan.expected_state, role)
        backend.loopback.verify(backend.docker, deployment, origins=origins, deadline=deadline)

    for probe in list(health.get("probes") or ()):
        service = probe["service"]
        kind = probe["kind"]
        timeout = float(probe.get("timeout_seconds") or 5)
        if deadline is not None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ProbeFailure("timeout")
            timeout = min(timeout, remaining)
        container_name = namespace + "-" + service
        actual = inspected.get(service) or backend.docker.inspect(container_name)
        if kind == "http":
            port = int(probe["port"])
            path = probe.get("path") or "/"
            status_min = int(probe.get("status_min", 200))
            status_max = int(probe.get("status_max", 399))
            if backend.loopback and (service, port) in exposed_map:
                host, target_port = exposed_map[(service, port)]
                run_http_probe(host, target_port, f"{host}:{target_port}", path, status_min, status_max, timeout)
            else:
                ip = container_ip(backend.docker, plan, service, actual)
                run_http_probe(ip, port, f"{service}:{port}", path, status_min, status_max, timeout)
        elif kind == "tcp":
            port = int(probe["port"])
            ip = container_ip(backend.docker, plan, service, actual)
            run_tcp_probe(ip, port, timeout)
        elif kind == "exec":
            run_exec_probe(backend.docker, container_name, probe.get("command"), timeout)
        elif kind == "heartbeat":
            run_heartbeat_probe(
                backend.docker,
                container_name,
                service,
                probe.get("path"),
                probe.get("max_age_seconds"),
                timeout,
                actual,
                restart_baseline=restart_baseline,
            )
        elif kind == "process":
            _check_container_alive(service, actual, restart_baseline)
        else:
            raise RemoteError("remote_health_failed")


def run_health_window(backend, deployment) -> dict:
    startup_deadline = time.monotonic() + 60
    while True:
        try:
            backend._probe(deployment)
            break
        except RemoteError as error:
            if (
                str(error) in {"remote_network_ownership_conflict", "remote_actual_state_drift"}
                or time.monotonic() >= startup_deadline
            ):
                raise
            time.sleep(1)
    window = deployment.plan.step_inputs["health_verify"]["window_seconds"]
    started, deadline, samples = backend.utc_now(), time.monotonic() + window, 0
    restart_baseline: dict[str, int] = {}
    while True:
        backend._probe(deployment, restart_baseline=restart_baseline)
        samples += 1
        if time.monotonic() >= deadline:
            break
        time.sleep(2)
    return {
        "status": "succeeded",
        "health_started_at": started.isoformat(),
        "health_finished_at": backend.utc_now().isoformat(),
        "health_samples": samples,
    }
