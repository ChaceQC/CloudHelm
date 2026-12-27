"""通用开发容器进程标识与宿主机侧 HTTP/TCP/Exec 探针。"""

from __future__ import annotations

import http.client
import socket
from pathlib import Path

from modules.workspaces.candidate_writers import process_start_ticks
from packages.contracts.workspaces.git import content_digest

from modules.builds.toolchain import DockerClient, ProbeFailure
from .workspace_development_inputs import ResolvedDevService

MAX_PROBE_RESPONSE_BYTES = 8192
_BLOCKED_RESPONSE_HEADERS = frozenset({"set-cookie", "authorization", "www-authenticate"})


def container_process_id(container_id: str, inspect_data: dict, cgroup_path: Path | None = None) -> str:
    """从容器 inspect 的主进程 PID 与启动 ticks 生成稳定进程标识，不依赖特定语言运行时。"""
    pid = inspect_data.get("State", {}).get("Pid")
    if type(pid) is not int or pid <= 1:
        raise ProbeFailure("workspace_development_server_process_identity_unconfirmed")
    try:
        if cgroup_path is not None:
            cgroup_file = Path(f"/proc/{pid}/cgroup")
            if cgroup_file.is_file():
                lines = cgroup_file.read_text(encoding="utf-8").splitlines()
                selected = next(
                    (Path("/sys/fs/cgroup") / line[3:].lstrip("/") for line in lines if line.startswith("0::/")),
                    None,
                )
                if selected is not None and not selected.is_relative_to(cgroup_path):
                    raise ProbeFailure("workspace_development_server_process_outside_parent")
        ticks = process_start_ticks(pid)
    except ProbeFailure:
        raise
    except (OSError, ValueError, IndexError):
        raise ProbeFailure("workspace_development_server_process_identity_unconfirmed") from None
    return f"{container_id[:16]}:{pid}:{ticks}"


def probe_service_http(
    host: str,
    port: int,
    path: str,
    *,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    body: bytes | None = None,
    timeout: float = 5.0,
    status_min: int = 200,
    status_max: int = 399,
) -> dict:
    """由 Runner 进程直连目标服务容器 IP + 端口发起有界 HTTP 探测，不要求容器内装 Python。"""
    connection = http.client.HTTPConnection(host, port, timeout=timeout)
    try:
        req_headers = dict(headers or {})
        connection.request(method, path, body=body, headers=req_headers)
        response = connection.getresponse()
        raw = response.read(MAX_PROBE_RESPONSE_BYTES + 1)
        truncated = len(raw) > MAX_PROBE_RESPONSE_BYTES
        bounded = raw[:MAX_PROBE_RESPONSE_BYTES]
        filtered_headers = {
            key: value[:256]
            for key, value in response.getheaders()
            if key.lower() not in _BLOCKED_RESPONSE_HEADERS
        }
        return {
            "status_code": response.status,
            "headers": filtered_headers,
            "body": bounded.decode("utf-8", errors="replace"),
            "truncated": truncated,
            "response_digest": content_digest(bounded),
            "passed": status_min <= response.status <= status_max,
        }
    except (OSError, http.client.HTTPException, TimeoutError):
        raise ProbeFailure("workspace_development_http_probe_not_ready") from None
    finally:
        try:
            connection.close()
        except Exception:
            pass


def probe_service_tcp(host: str, port: int, *, timeout: float = 3.0) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def probe_service_exec(
    client: DockerClient,
    container_id: str,
    command: tuple[str, ...],
    *,
    timeout: int = 10,
) -> dict:
    if not command:
        raise ProbeFailure("workspace_development_exec_probe_command_empty")
    result = client.run("exec", container_id, *command, timeout=timeout, required=False)
    output = (result.stdout or "")[:MAX_PROBE_RESPONSE_BYTES].encode("utf-8", errors="replace")
    return {
        "exit_code": result.returncode,
        "passed": result.returncode == 0,
        "response_digest": content_digest(output),
    }


def probe_service_health(
    client: DockerClient,
    container_id: str,
    service: ResolvedDevService,
    container_ip: str | None,
) -> dict | None:
    """按服务声明的健康检查类型执行探测；未声明健康检查时返回 None。"""
    if service.healthcheck_kind == "none":
        return None
    if service.healthcheck_kind == "http":
        port = service.healthcheck_port or (service.ports[0] if service.ports else None)
        if not container_ip or port is None or not service.healthcheck_path:
            raise ProbeFailure("workspace_development_http_probe_not_ready")
        report = probe_service_http(
            container_ip,
            port,
            service.healthcheck_path,
            status_min=service.healthcheck_status_min,
            status_max=service.healthcheck_status_max,
        )
        if not report["passed"]:
            raise ProbeFailure("workspace_development_http_probe_not_ready")
        return {
            "kind": "http",
            "service": service.name,
            "path": service.healthcheck_path,
            "response_digest": report["response_digest"],
        }
    if service.healthcheck_kind == "tcp":
        port = service.healthcheck_port or (service.ports[0] if service.ports else None)
        if not container_ip or port is None or not probe_service_tcp(container_ip, port):
            raise ProbeFailure("workspace_development_tcp_probe_not_ready")
        return {
            "kind": "tcp",
            "service": service.name,
            "path": "",
            "response_digest": content_digest(f"tcp:{service.name}:{port}:open".encode("utf-8")),
        }
    if service.healthcheck_kind == "exec":
        report = probe_service_exec(client, container_id, service.healthcheck_command)
        if not report["passed"]:
            raise ProbeFailure("workspace_development_exec_probe_not_ready")
        return {
            "kind": "exec",
            "service": service.name,
            "path": "",
            "response_digest": report["response_digest"],
        }
    return None
