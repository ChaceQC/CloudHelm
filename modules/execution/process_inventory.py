"""通过本机 Docker 套接字只读盘点容器挂载与运行进程信息。"""

from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import time

from modules.common.errors import WorkspaceFileError
from modules.common.git_process import collect_process_output
from modules.execution.docker_endpoint import socket_path

_INSPECT = (
    '{"id":{{json .Id}},"status":{{json .State.Status}},"pid":{{json .State.Pid}},'
    '"mounts":{{json .Mounts}},"privileged":{{json .HostConfig.Privileged}},'
    '"cap_add":{{json .HostConfig.CapAdd}},"devices":{{json .HostConfig.Devices}},'
    '"pid_mode":{{json .HostConfig.PidMode}},'
    '"operation":{{json (index .Config.Labels "cloudhelm.operation_id")}},'
    '"scope":{{json (index .Config.Labels "cloudhelm.scope")}},'
    '"method":{{json (index .Config.Labels "cloudhelm.method")}}}'
)
_ENVIRONMENT = {
    "PATH": "/usr/bin:/bin",
    "LANG": "C.UTF-8",
    "LC_ALL": "C.UTF-8",
    "HOME": "/nonexistent",
    "DOCKER_CONFIG": "/nonexistent",
}


def _docker(arguments):
    """仅执行只读检查命令，绝不采集容器环境变量、启动参数或诊断日志。"""
    process = None
    try:
        process = subprocess.Popen(
            ["/usr/bin/docker", "--host", "unix://" + socket_path(), *arguments],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=_ENVIRONMENT,
            cwd="/",
            start_new_session=True,
        )
        output = collect_process_output(process, 2 * 1024 * 1024, time.monotonic() + 10)
        if process.wait(timeout=1) != 0:
            raise WorkspaceFileError("workspace_docker_inventory_unavailable")
        return output.decode("utf-8")
    except (OSError, ValueError, subprocess.TimeoutExpired):
        raise WorkspaceFileError("workspace_docker_inventory_unavailable") from None
    finally:
        if process is not None:
            if process.poll() is None:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                try:
                    process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    raise WorkspaceFileError("workspace_inventory_process_stop_unconfirmed") from None
            process.stdout.close()


def _container_ids():
    ids = tuple(sorted(_docker(("ps", "--all", "--quiet", "--no-trunc")).split()))
    if len(ids) > 256 or len(ids) != len(set(ids)) or any(re.fullmatch(r"[0-9a-f]{64}", item) is None for item in ids):
        raise WorkspaceFileError("workspace_docker_inventory_invalid")
    return ids


def collect_process_inventory():
    """收集本机全部容器的挂载点与运行状态摘要。"""
    ids = _container_ids()
    try:
        observations = {}

        def inspect(container_id):
            try:
                value = json.loads(_docker(("inspect", "--format", _INSPECT, container_id)))
            except WorkspaceFileError:
                if container_id not in _container_ids():
                    return
                raise
            if value["id"] != container_id:
                raise WorkspaceFileError("workspace_docker_inventory_invalid")
            value["mounts"] = sorted(
                value["mounts"],
                key=lambda mount: (mount["Destination"], mount["Source"], mount["Type"]),
            )
            observations[container_id] = value

        for item in ids:
            inspect(item)
        for item in set(_container_ids()) - set(ids):
            inspect(item)
        return tuple(observations[key] for key in sorted(observations))
    except (ValueError, TypeError, KeyError):
        raise WorkspaceFileError("workspace_docker_inventory_invalid") from None
