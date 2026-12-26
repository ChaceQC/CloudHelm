"""通用容器日志取证与按需拉取：支持 TTY/多路复用自动识别、脱敏截断与日志级别提取。"""

from __future__ import annotations

import http.client
import json
import re
from collections.abc import Iterable
from contextlib import closing
from datetime import UTC, datetime
from time import monotonic_ns
from urllib.parse import quote

from packages.contracts.operations.evidence import (
    EvidenceLine,
    LOG_INTERVAL,
    LogLevel,
    LogStream,
    MAX_EVIDENCE_LINE_CHARS,
    Service,
    ServiceSample,
    log_end,
)
from .docker_io import _Connection
from .ledger import RemoteError

_LIMIT = 1024**2
_SAMPLE_LINE_LIMIT = 128
_SAMPLE_BYTES_BUDGET = 64 * 1024
_TAIL_MAX_LINES = 1000
_REDACTED = "[REDACTED]"

# 敏感内容脱敏规则：保留可读排障上下文与堆栈，仅替换凭据与高熵密钥。
_PEM_BLOCK_RE = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z0-9 ]*PRIVATE KEY-----|$)"
)
_URL_CRED_RE = re.compile(r"(://[^/\s:@]+:)([^/\s@]+)(@)")
_AUTH_HEADER_RE = re.compile(r"(?i)\b((?:Bearer|Basic|Token)\s+)([A-Za-z0-9._~+/=-]{8,})")
_JWT_RE = re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b")
_KNOWN_TOKEN_RE = re.compile(
    r"\b(?:"
    r"sk-(?:proj-|ant-|live-|test-)?[A-Za-z0-9_-]{16,}"
    r"|gh[pousr]_[A-Za-z0-9]{16,}"
    r"|github_pat_[A-Za-z0-9_]{20,}"
    r"|A(?:KIA|SIA)[0-9A-Z]{16}"
    r"|xox[baprs]-[A-Za-z0-9-]{10,}"
    r"|AIza[0-9A-Za-z_-]{35}"
    r")\b"
)
_KV_SECRET_RE = re.compile(
    r"(?i)\b("
    r"(?:password|passwd|pwd|secret|api[_-]?key|access[_-]?token|refresh[_-]?token|"
    r"private[_-]?key|client[_-]?secret|auth[_-]?token|session[_-]?secret)"
    r"\s*[:=]\s*['\"]?)"
    r"([^\s'\",;}{]{4,})"
)

_LEVEL_MAP: dict[str, LogLevel] = {
    "DEBUG": "DEBUG",
    "TRACE": "DEBUG",
    "FINE": "DEBUG",
    "INFO": "INFO",
    "NOTICE": "INFO",
    "LOG": "INFO",
    "WARN": "WARN",
    "WARNING": "WARN",
    "ERROR": "ERROR",
    "ERR": "ERROR",
    "SEVERE": "ERROR",
    "FATAL": "FATAL",
    "CRITICAL": "FATAL",
    "CRIT": "FATAL",
    "PANIC": "FATAL",
    "EMERG": "FATAL",
    "ALERT": "FATAL",
}
_EXPLICIT_LEVEL_RE = re.compile(
    r"(?i)(?:^|\s)(?:\[(?P<bracket>DEBUG|TRACE|INFO|NOTICE|LOG|WARN|WARNING|ERROR|ERR|FATAL|CRITICAL|CRIT|PANIC)\]"
    r"|(?P<prefix>DEBUG|TRACE|INFO|NOTICE|LOG|WARN|WARNING|ERROR|ERR|FATAL|CRITICAL|CRIT|PANIC)\s*:"
    r"|(?:level|severity|lvl)\s*=\s*['\"]?(?P<kv>DEBUG|TRACE|INFO|NOTICE|LOG|WARN|WARNING|ERROR|ERR|FATAL|CRITICAL|CRIT|PANIC)['\"]?)"
)
_FALLBACK_FATAL_RE = re.compile(r"(?i)\b(?:FATAL|CRITICAL|PANIC|EMERG)\b")
_FALLBACK_ERROR_RE = re.compile(
    r"(?i)(?:\bERROR\b|Traceback \(most recent call last\):|\b[A-Za-z]+(?:Error|Exception):)"
)
_FALLBACK_WARN_RE = re.compile(r"(?i)\b(?:WARN|WARNING)\b")
_FALLBACK_INFO_RE = re.compile(r"(?i)\b(?:INFO|NOTICE)\b")
_FALLBACK_DEBUG_RE = re.compile(r"(?i)\b(?:DEBUG|TRACE)\b")
_DOCKER_TS_RE = re.compile(
    r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.(\d+))?(Z|[+-]\d{2}:\d{2})$"
)


def _normalize_secret_values(secret_values: Iterable[str]) -> tuple[str, ...]:
    tokens: set[str] = set()
    for raw in secret_values:
        if not isinstance(raw, str) or len(raw) < 4:
            continue
        tokens.add(raw)
        if "\n" in raw:
            for part in raw.splitlines():
                stripped = part.strip()
                if len(stripped) >= 16 and not stripped.startswith("-----"):
                    tokens.add(stripped)
    return tuple(sorted(tokens, key=len, reverse=True))


def redact_message(text: str, secret_values: Iterable[str] = ()) -> str:
    """对日志文本执行已知环境变量密钥与常见凭据脱敏，并截断至契约上限。"""
    cleaned = text.replace("\x00", "").rstrip("\r\n")
    for secret in _normalize_secret_values(secret_values):
        if secret in cleaned:
            cleaned = cleaned.replace(secret, _REDACTED)
    cleaned = _PEM_BLOCK_RE.sub(_REDACTED, cleaned)
    cleaned = _URL_CRED_RE.sub(rf"\1{_REDACTED}\3", cleaned)
    cleaned = _AUTH_HEADER_RE.sub(rf"\1{_REDACTED}", cleaned)
    cleaned = _JWT_RE.sub(_REDACTED, cleaned)
    cleaned = _KNOWN_TOKEN_RE.sub(_REDACTED, cleaned)

    def _replace_kv(match: re.Match[str]) -> str:
        value = match.group(2)
        if _REDACTED in value:
            return match.group(0)
        return match.group(1) + _REDACTED

    cleaned = _KV_SECRET_RE.sub(_replace_kv, cleaned)
    if len(cleaned) > MAX_EVIDENCE_LINE_CHARS:
        cleaned = cleaned[: MAX_EVIDENCE_LINE_CHARS - 3] + "..."
    return cleaned


def detect_level(text: str) -> LogLevel:
    """自动识别常见结构化或文本日志级别。"""
    stripped = text.strip()
    if not stripped:
        return "OTHER"
    if stripped.startswith("{") and stripped.endswith("}"):
        try:
            payload = json.loads(stripped)
            if isinstance(payload, dict):
                for key in ("level", "severity", "lvl", "log.level"):
                    raw = payload.get(key)
                    if isinstance(raw, str) and raw.upper() in _LEVEL_MAP:
                        return _LEVEL_MAP[raw.upper()]
        except ValueError:
            pass
    if match := _EXPLICIT_LEVEL_RE.search(stripped):
        token = (match.group("bracket") or match.group("prefix") or match.group("kv") or "").upper()
        if token in _LEVEL_MAP:
            return _LEVEL_MAP[token]
    first = stripped.split(None, 1)[0].strip("[]():,").upper()
    if first in _LEVEL_MAP:
        return _LEVEL_MAP[first]
    if _FALLBACK_FATAL_RE.search(stripped):
        return "FATAL"
    if _FALLBACK_ERROR_RE.search(stripped):
        return "ERROR"
    if _FALLBACK_WARN_RE.search(stripped):
        return "WARN"
    if _FALLBACK_INFO_RE.search(stripped):
        return "INFO"
    if _FALLBACK_DEBUG_RE.search(stripped):
        return "DEBUG"
    return "OTHER"


def _parse_docker_timestamp(token: str) -> datetime | None:
    match = _DOCKER_TS_RE.fullmatch(token)
    if not match:
        return None
    base, frac, tz = match.groups()
    if tz == "Z":
        tz = "+00:00"
    if frac:
        frac = "." + frac[:6].ljust(6, "0")
    else:
        frac = ""
    try:
        parsed = datetime.fromisoformat(base + frac + tz)
    except ValueError:
        return None
    return parsed.astimezone(UTC)


def _is_multiplexed_stream(data: bytes) -> bool:
    """探测 Docker 8 字节多路复用帧头；不匹配时回退为纯文本 TTY 流。"""
    if not data:
        return False
    offset = 0
    frames = 0
    while offset < len(data):
        if offset + 8 > len(data):
            return False
        stream = data[offset]
        if stream not in (0, 1, 2) or data[offset + 1 : offset + 4] != b"\x00\x00\x00":
            return False
        size = int.from_bytes(data[offset + 4 : offset + 8], "big")
        offset += 8
        if size == 0 and offset == len(data):
            return frames > 0
        if offset + size > len(data):
            # 被 _LIMIT 截断的最后一个合法帧仍视作多路复用流。
            return len(data) >= _LIMIT and frames >= 0 and stream in (1, 2)
        offset += size
        frames += 1
        if frames >= 8:
            return True
    return frames > 0


def _decode_chunks(data: bytes, *, is_tty: bool | None) -> tuple[list[tuple[LogStream, bytes]], bool]:
    """将原始 Docker 日志字节解包为 (stream, raw_chunk) 列表，并返回是否发生缓冲区截断。"""
    buffer_truncated = len(data) > _LIMIT
    payload = data[:_LIMIT] if buffer_truncated else data
    if not payload:
        return [], False
    use_plain = is_tty is True or (is_tty is None and not _is_multiplexed_stream(payload))
    if use_plain:
        return [("tty", payload)], buffer_truncated
    if not _is_multiplexed_stream(payload):
        return [("tty", payload)], buffer_truncated

    chunks: list[tuple[LogStream, bytes]] = []
    offset = 0
    while offset + 8 <= len(payload):
        stream_id = payload[offset]
        if stream_id not in (0, 1, 2) or payload[offset + 1 : offset + 4] != b"\x00\x00\x00":
            # 意外非帧头时降级保留剩余文本，不丢弃日志。
            chunks.append(("tty", payload[offset:]))
            break
        size = int.from_bytes(payload[offset + 4 : offset + 8], "big")
        offset += 8
        stream_name: LogStream = "stderr" if stream_id == 2 else "stdout"
        if offset + size > len(payload):
            chunks.append((stream_name, payload[offset:]))
            buffer_truncated = True
            break
        chunks.append((stream_name, payload[offset : offset + size]))
        offset += size
    return chunks, buffer_truncated


def _parse_evidence_lines(
    data: bytes,
    *,
    is_tty: bool | None,
    secret_values: Iterable[str] = (),
    start: datetime | None = None,
    end: datetime | None = None,
    fallback_at: datetime | None = None,
) -> tuple[list[EvidenceLine], bool]:
    chunks, buffer_truncated = _decode_chunks(data, is_tty=is_tty)
    normalized_secrets = _normalize_secret_values(secret_values)
    lines: list[EvidenceLine] = []
    last_at = fallback_at or start or datetime.now(UTC)

    # 合并同流分片，避免单个日志行被多路复用帧拆分。
    merged: list[tuple[LogStream, bytearray]] = []
    for stream_name, chunk in chunks:
        if merged and merged[-1][0] == stream_name:
            merged[-1][1].extend(chunk)
        else:
            merged.append((stream_name, bytearray(chunk)))

    for stream_name, buf in merged:
        text = bytes(buf).decode("utf-8", "replace")
        for raw_line in text.splitlines():
            line_text = raw_line.rstrip("\r")
            if not line_text:
                continue
            stamp, sep, body = line_text.partition(" ")
            parsed_at = _parse_docker_timestamp(stamp) if sep else None
            if parsed_at is not None:
                at = parsed_at
                last_at = parsed_at
                content = body
            else:
                at = last_at
                content = line_text
            if start is not None and at < start:
                continue
            if end is not None and at >= end:
                continue
            redacted = redact_message(content, normalized_secrets)
            level = detect_level(redacted)
            lines.append(EvidenceLine(at=at, stream=stream_name, level=level, message=redacted))
    return lines, buffer_truncated


def _read(endpoint: str, container_ref: str, path: str, *, timeout: float = 2.0) -> bytes:
    encoded = quote(str(container_ref), safe="")
    with closing(_Connection(endpoint)) as connection:
        connection.timeout = timeout
        connection.request("GET", f"/containers/{encoded}/{path}")
        response = connection.getresponse()
        if response.status != 200:
            raise OSError("docker_evidence_unavailable")
        return response.read(_LIMIT + 1)


def _container_is_tty(docker, container_ref: str) -> bool | None:
    try:
        info = docker.inspect(container_ref)
        if isinstance(info, dict):
            return bool((info.get("Config") or {}).get("Tty"))
    except (OSError, RemoteError, http.client.HTTPException, ValueError, TypeError, KeyError, AttributeError):
        return None
    return None


def _coerce_since(since: datetime | int | float | str | None) -> tuple[int | None, datetime | None]:
    if since is None:
        return None, None
    if isinstance(since, datetime):
        dt = since.astimezone(UTC) if since.tzinfo else since.replace(tzinfo=UTC)
        return int(dt.timestamp()), dt
    if isinstance(since, (int, float)) and not isinstance(since, bool):
        ts = max(0, int(since))
        return ts, datetime.fromtimestamp(ts, tz=UTC)
    if isinstance(since, str):
        parsed = _parse_docker_timestamp(since.strip())
        if parsed is None:
            parsed = datetime.fromisoformat(since.strip())
            parsed = parsed.astimezone(UTC) if parsed.tzinfo else parsed.replace(tzinfo=UTC)
        return int(parsed.timestamp()), parsed
    raise ValueError("invalid_since")


def tail_service_logs(
    docker,
    container_name: str,
    *,
    tail: int = 200,
    since: datetime | int | float | str | None = None,
    secret_values: Iterable[str] = (),
) -> tuple[list[EvidenceLine], bool, bool]:
    """按需拉取指定容器的近期日志，自动兼容 TTY 与多路复用流并完成脱敏。"""
    limit = max(1, min(int(tail), _TAIL_MAX_LINES))
    try:
        since_epoch, since_dt = _coerce_since(since)
    except ValueError:
        return [], False, True
    query = f"logs?stdout=1&stderr=1&timestamps=1&tail={limit + 1}"
    if since_epoch is not None:
        query += f"&since={since_epoch}"
    is_tty = _container_is_tty(docker, container_name)
    try:
        data = _read(docker.endpoint, container_name, query, timeout=5.0)
        lines, buf_truncated = _parse_evidence_lines(
            data,
            is_tty=is_tty,
            secret_values=secret_values,
            start=since_dt,
            fallback_at=since_dt or datetime.now(UTC),
        )
    except (OSError, http.client.HTTPException, ValueError, TypeError, AttributeError):
        return [], False, True
    truncated = buf_truncated or len(lines) > limit
    return lines[-limit:], truncated, False


def _collect_window_logs(
    docker,
    container_id: str,
    end: datetime,
    *,
    is_tty: bool | None,
    secret_values: Iterable[str] = (),
) -> tuple[tuple[EvidenceLine, ...], bool, bool]:
    start = end - LOG_INTERVAL
    path = (
        f"logs?stdout=1&stderr=1&timestamps=1&tail={_SAMPLE_LINE_LIMIT + 1}"
        f"&since={int(start.timestamp())}&until={int(end.timestamp())}"
    )
    try:
        data = _read(docker.endpoint, container_id, path, timeout=1.5)
        lines, buf_truncated = _parse_evidence_lines(
            data,
            is_tty=is_tty,
            secret_values=secret_values,
            start=start,
            end=end,
            fallback_at=start,
        )
    except (OSError, http.client.HTTPException, ValueError, TypeError, AttributeError):
        return (), False, True

    truncated = buf_truncated or len(lines) > _SAMPLE_LINE_LIMIT
    selected = lines[-_SAMPLE_LINE_LIMIT:]
    # 控制单次观测上报体积，防止大批量超长日志触发 HTTP 报文上限。
    kept: list[EvidenceLine] = []
    used_bytes = 0
    for item in reversed(selected):
        line_bytes = len(item.message.encode("utf-8")) + 64
        if kept and used_bytes + line_bytes > _SAMPLE_BYTES_BUDGET:
            truncated = True
            break
        kept.append(item)
        used_bytes += line_bytes
    kept.reverse()
    return tuple(kept), truncated, False


class Collector:
    def __init__(self):
        self.containers: dict[Service, str] = {}
        self.secrets: dict[str, tuple[str, ...]] = {}
        self._tty_cache: dict[str, bool | None] = {}
        self._last: dict[str, datetime] = {}
        self._cpu: dict[tuple[str, str], tuple[str, int, int]] = {}

    def set_secrets(self, binding_id: str, values: Iterable[str]) -> None:
        self.secrets[binding_id] = _normalize_secret_values(values)

    def collect_snapshot(
        self,
        docker,
        *,
        binding_id: str,
        observed_at: datetime,
        service_states: dict[str, str],
        containers_map: dict[str, str],
        secret_values: Iterable[str] = (),
    ) -> tuple[ServiceSample, ...]:
        """基于不可变只读快照采集窗口日志与资源指标，供后台异步采证线程独立使用。"""
        end = log_end(observed_at)
        if self._last.get(binding_id) == end:
            return ()
        self._last[binding_id] = end
        combined_secrets = _normalize_secret_values((*self.secrets.get(binding_id, ()), *secret_values))
        samples: list[ServiceSample] = []
        for name, container_id in containers_map.items():
            if container_id not in self._tty_cache:
                self._tty_cache[container_id] = _container_is_tty(docker, container_id)
            logs, truncated, gap = _collect_window_logs(
                docker,
                container_id,
                end,
                is_tty=self._tty_cache[container_id],
                secret_values=combined_secrets,
            )
            cpu = memory = None
            key = (binding_id, name)
            previous = self._cpu.pop(key, None)
            if service_states.get(name) == "running":
                try:
                    raw = _read(docker.endpoint, container_id, "stats?stream=false&one-shot=true", timeout=1.5)
                    stats = json.loads(raw)
                    total = stats["cpu_stats"]["cpu_usage"]["total_usage"]
                    memory = stats["memory_stats"]["usage"]
                    now = monotonic_ns()
                    self._cpu[key] = (container_id, now, total)
                    if previous and previous[0] == container_id and total >= previous[2] and now > previous[1]:
                        cpu = (total - previous[2]) * 1000 // (now - previous[1])
                except (OSError, http.client.HTTPException, ValueError, TypeError, KeyError, AttributeError):
                    memory = None
            samples.append(
                ServiceSample(
                    service=name,
                    logs=logs,
                    truncated=truncated,
                    log_gap=gap,
                    cpu_millicores=cpu,
                    memory_bytes=memory,
                )
            )
        return tuple(samples)

    def collect(self, docker, observation, *, secret_values: Iterable[str] = ()):
        service_states = {name: svc.state for name, svc in observation.state.services.items()}
        return self.collect_snapshot(
            docker,
            binding_id=observation.binding_id,
            observed_at=observation.observed_at,
            service_states=service_states,
            containers_map=dict(self.containers),
            secret_values=secret_values,
        )
