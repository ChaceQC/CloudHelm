"""按刚核实的容器 ID 取样。原始 Docker 输出只在本机解析一次。"""

import http.client
import json
import re
from contextlib import closing
from datetime import datetime
from time import monotonic_ns

from packages.contracts.p1.evidence import LOG_INTERVAL, EvidenceLine, Service, ServiceSample, log_end
from .docker_io import _Connection

_LIMIT = 1024**2
_REQUEST = re.compile(r'"(GET|HEAD|POST|PUT|PATCH|DELETE|OPTIONS) (\S+) HTTP/[0-9.]+" ([1-5][0-9]{2})\b')
_LEVEL = re.compile(r"\b(INFO|WARN|WARNING|ERROR|FATAL|PANIC|LOG):")


def _message(text):
    if request := _REQUEST.search(text):
        method, target, code = request.groups()
        path = target.partition("?")[0]
        if re.fullmatch(r"/api/notes/[0-9]+", path):
            path = "/api/notes/:id"
        elif path not in {"/", "/api/notes", "/health", "/ready"}:
            path = "other"
        return f"HTTP {method} {path} {code}"
    if "Application startup complete" in text or "database system is ready to accept connections" in text:
        return "STARTUP"
    if "Application shutdown complete" in text or "database system is shut down" in text:
        return "SHUTDOWN"
    if level := _LEVEL.search(text):
        return {"WARNING": "WARN", "LOG": "INFO"}.get(level[1], level[1])
    return "OTHER"


def _read(endpoint, container_id, path):
    with closing(_Connection(endpoint)) as connection:
        connection.timeout = 1
        connection.request("GET", f"/containers/{container_id}/{path}")
        response = connection.getresponse()
        if response.status != 200:
            raise OSError("docker_evidence_unavailable")
        return response.read(_LIMIT + 1)


def _logs(endpoint, container_id, end):
    start = end - LOG_INTERVAL
    path = ("logs?stdout=1&stderr=1&timestamps=1&tail=129"
            f"&since={int(start.timestamp())}&until={int(end.timestamp())}")
    lines, offset = [], 0
    try:
        data = _read(endpoint, container_id, path)
        # 非 TTY 的 Docker 日志按 8 字节帧头区分标准输出和错误输出。
        while offset < len(data):
            stream = data[offset]
            size = int.from_bytes(data[offset + 4:offset + 8], "big")
            offset += 8
            if offset + size > _LIMIT:
                return tuple(lines), True, False
            if stream not in (1, 2) or offset + size > len(data):
                return tuple(lines), False, True
            stamp, _, body = data[offset:offset + size].partition(b" ")
            offset += size
            at = datetime.fromisoformat(stamp.decode("ascii"))
            if start <= at < end:
                lines.append(EvidenceLine(at=at, stream="stdout" if stream == 1 else "stderr",
                                          message=_message(body.decode("utf-8", "replace"))))
    except (OSError, http.client.HTTPException, ValueError, TypeError):
        return tuple(lines), False, True
    return tuple(lines[-128:]), len(lines) > 128, False


class Collector:
    def __init__(self):
        self.containers: dict[Service, str] = {}
        self._last = {}
        self._cpu = {}

    def collect(self, docker, observation):
        binding = observation.binding_id
        end = log_end(observation.observed_at)
        if self._last.get(binding) == end:
            return ()
        self._last[binding] = end
        samples = []
        for name, container_id in self.containers.items():
            logs, truncated, gap = _logs(docker.endpoint, container_id, end)
            cpu = memory = None
            key = (binding, name)
            previous = self._cpu.pop(key, None)
            if observation.state.services[name].state == "running":
                try:
                    raw = _read(docker.endpoint, container_id, "stats?stream=false&one-shot=true")
                    stats = json.loads(raw)
                    total = stats["cpu_stats"]["cpu_usage"]["total_usage"]
                    memory = stats["memory_stats"]["usage"]
                    now = monotonic_ns()
                    self._cpu[key] = (container_id, now, total)
                    # Docker 累计 CPU 时间与单调时钟均以纳秒计。新容器需要两次读数。
                    if previous and previous[0] == container_id and total >= previous[2]:
                        cpu = (total - previous[2]) * 1000 // (now - previous[1])
                except (OSError, http.client.HTTPException, ValueError, TypeError, KeyError):
                    memory = None
            samples.append(ServiceSample(service=name, logs=logs, truncated=truncated, log_gap=gap,
                                         cpu_millicores=cpu, memory_bytes=memory))
        return tuple(samples)
