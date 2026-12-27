"""通用只读 HTTP / TCP 探针执行器（支持多状态码、正文包含、点路径 JSON 断言与 SSRF 校验）。"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import socket
from time import monotonic
from urllib.parse import urlsplit, urlunsplit

import httpx

from modules.common.errors import TaskBoundaryError
from modules.common.url_safety import (
    UrlSafetyError,
    ValidatedOutboundUrl,
    build_host_header,
    build_pinned_request_target,
    validate_outbound_url,
)
from packages.contracts.agent.model_configs import is_forbidden_endpoint_ip, is_private_or_loopback_ip
from packages.contracts.operations.probes import ProbeResult, ProbeSettings

_MAX_BYTES = 64 * 1024
_FORBIDDEN_TCP_HOSTS = frozenset({
    "metadata.google.internal",
    "metadata.goog",
    "metadata.azure.internal",
    "instance-data",
})


class ProbeSamplerError(RuntimeError):
    """探针采样器自身错误（参数非法、SSRF 拦截或本地执行异常），不应记为目标服务探测失败。"""

    def __init__(self, code: str, message: str):
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


def _compose_external_http_url(external_url: str, path: str | None) -> str:
    parts = urlsplit(external_url)
    target_path = path or "/"
    probe_path, _, probe_query = target_path.partition("?")
    if not parts.path or parts.path == "/":
        final_path = probe_path or "/"
    elif probe_path == "/" or parts.path == probe_path:
        final_path = parts.path
    else:
        final_path = parts.path.rstrip("/") + probe_path
    final_query = probe_query or parts.query
    return urlunsplit((parts.scheme, parts.netloc, final_path, final_query, ""))


def _validate_tcp_target(
    external_url: str,
    default_port: int,
    *,
    allow_private: bool,
    resolve_dns: bool,
) -> tuple[str, int, tuple[str, ...]]:
    parts = urlsplit(external_url)
    if parts.scheme.casefold() != "tcp":
        raise UrlSafetyError("url_invalid", "TCP 外部探针仅支持 tcp:// 地址。")
    if parts.username is not None or parts.password is not None:
        raise UrlSafetyError("url_credentials_forbidden", "探测地址中禁止携带用户名或密码。")
    if parts.path not in ("", "/") or parts.query or parts.fragment:
        raise UrlSafetyError("url_invalid", "TCP 探测地址不支持路径、查询参数或片段。")
    host = (parts.hostname or "").strip().rstrip(".").casefold()
    if not host:
        raise UrlSafetyError("url_invalid", "TCP 探测地址缺少主机名。")
    try:
        explicit_port = parts.port
    except ValueError:
        raise UrlSafetyError("url_invalid", "TCP 探测地址端口号无效。") from None
    port = explicit_port or default_port
    if not 1 <= port <= 65535:
        raise UrlSafetyError("url_invalid", "TCP 探测地址端口号超出有效范围。")
    if host in _FORBIDDEN_TCP_HOSTS:
        raise UrlSafetyError("url_host_forbidden", "目标主机属于受禁止的云元数据地址。")
    if not allow_private and (host == "localhost" or host.endswith(".localhost") or host.endswith(".local")):
        raise UrlSafetyError("url_private_network_forbidden", "禁止探测本机或局域网主机名。")

    resolved: list[str] = []
    literal_ip: ipaddress.IPv4Address | ipaddress.IPv6Address | None = None
    try:
        literal_ip = ipaddress.ip_address(host)
    except ValueError:
        literal_ip = None

    def _check_ip(addr: ipaddress.IPv4Address | ipaddress.IPv6Address) -> None:
        if is_forbidden_endpoint_ip(addr):
            raise UrlSafetyError("url_host_forbidden", "目标地址属于云元数据、链路本地或保留网段，已拒绝访问。")
        if not allow_private and is_private_or_loopback_ip(addr):
            raise UrlSafetyError("url_private_network_forbidden", "禁止探测本机回环或内网地址。")

    if literal_ip is not None:
        _check_ip(literal_ip)
        resolved.append(str(literal_ip))
    elif resolve_dns:
        try:
            infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        except OSError:
            raise UrlSafetyError("url_dns_resolution_failed", f"无法解析主机名 {host}。") from None
        for info in infos:
            candidate = str(info[4][0]).split("%", 1)[0].strip()
            if not candidate:
                continue
            parsed = ipaddress.ip_address(candidate)
            _check_ip(parsed)
            canonical = str(parsed)
            if canonical not in resolved:
                resolved.append(canonical)
        if not resolved:
            raise UrlSafetyError("url_dns_resolution_failed", f"主机名 {host} 未返回可用 IP 地址。")
    return host, port, tuple(resolved)


def validate_probe_target(
    settings: ProbeSettings,
    *,
    allow_private: bool = True,
    resolve_dns: bool = False,
) -> None:
    """在保存或试跑外部探针前校验目标地址，拦截云元数据网段、内嵌凭据和非法协议。"""
    if not settings.source.startswith("external_") or not settings.external_url:
        return
    try:
        if settings.kind == "http":
            url = _compose_external_http_url(settings.external_url, settings.path)
            validate_outbound_url(
                url,
                allow_private=allow_private,
                resolve_dns=resolve_dns,
                fail_on_dns_error=resolve_dns,
            )
        else:
            _validate_tcp_target(
                settings.external_url,
                settings.port,
                allow_private=allow_private,
                resolve_dns=resolve_dns,
            )
    except UrlSafetyError as error:
        raise TaskBoundaryError(error.code, status_code=422) from None


def _resolve_json_path(data: object, dotted_path: str) -> tuple[bool, object]:
    current = data
    for segment in dotted_path.split("."):
        if isinstance(current, dict):
            if segment not in current:
                return False, None
            current = current[segment]
        elif isinstance(current, list):
            if not segment.isdigit():
                return False, None
            index = int(segment)
            if index < 0 or index >= len(current):
                return False, None
            current = current[index]
        else:
            return False, None
    return True, current


def _json_value_matches(actual: object, expected: str | int | float | bool | None) -> bool:
    if expected is None:
        return actual is None
    if isinstance(expected, bool):
        return type(actual) is bool and actual is expected
    if isinstance(expected, (int, float)):
        return isinstance(actual, (int, float)) and not isinstance(actual, bool) and actual == expected
    return isinstance(actual, str) and actual == expected


def run_probe(
    settings: ProbeSettings,
    *,
    host: str = "127.0.0.1",
    port: int | None = None,
    allow_private: bool = True,
) -> ProbeResult:
    """执行一次只读 HTTP 或 TCP 探针并返回状态、耗时和检查结果。"""
    if settings.kind == "tcp":
        return _run_tcp(settings, host=host, port=port, allow_private=allow_private)
    if settings.kind == "http":
        return asyncio.run(_run_http(settings, host=host, port=port, allow_private=allow_private))
    raise ProbeSamplerError("probe_kind_unsupported", f"不支持的探针类型：{settings.kind}")


def _run_tcp(
    settings: ProbeSettings,
    *,
    host: str,
    port: int | None,
    allow_private: bool,
) -> ProbeResult:
    started = monotonic()

    def _result(reason: str) -> ProbeResult:
        return ProbeResult(
            status_code=None,
            duration_ms=int((monotonic() - started) * 1000),
            passed=reason == "ok",
            reason=reason,  # type: ignore[arg-type]
        )

    if settings.source == "external_tcp":
        if not settings.external_url:
            raise ProbeSamplerError("url_invalid", "缺少外部 TCP 探针目标地址。")
        try:
            target_host, target_port, resolved_ips = _validate_tcp_target(
                settings.external_url,
                settings.port,
                allow_private=allow_private,
                resolve_dns=True,
            )
        except UrlSafetyError as error:
            if error.code == "url_dns_resolution_failed":
                return _result("unreachable")
            raise ProbeSamplerError(error.code, error.message) from None
        connect_host = resolved_ips[0] if resolved_ips else target_host
        connect_port = target_port
    else:
        connect_host = host
        connect_port = port if port is not None else settings.port

    try:
        with socket.create_connection((connect_host, connect_port), timeout=settings.timeout_seconds):
            return _result("ok")
    except ConnectionRefusedError:
        return _result("tcp_refused")
    except (TimeoutError, socket.timeout):
        return _result("timeout")
    except OSError:
        return _result("unreachable")


def _prepare_http_target(
    settings: ProbeSettings,
    *,
    host: str,
    port: int | None,
    allow_private: bool,
) -> tuple[str, dict[str, str], dict[str, object]]:
    req_headers: dict[str, str] = {"Accept-Encoding": "identity"}
    req_headers.update(settings.headers)
    extensions: dict[str, object] = {}

    if settings.source == "external_http":
        if not settings.external_url:
            raise UrlSafetyError("url_invalid", "缺少外部探针地址。")
        raw_url = _compose_external_http_url(settings.external_url, settings.path)
        validated: ValidatedOutboundUrl = validate_outbound_url(
            raw_url,
            allow_private=allow_private,
            resolve_dns=True,
            fail_on_dns_error=True,
        )
        if validated.resolved_ips:
            target_url, extensions = build_pinned_request_target(validated)
            if not any(key.lower() == "host" for key in req_headers):
                req_headers["Host"] = build_host_header(validated)
        else:
            target_url = validated.url
        return target_url, req_headers, extensions

    effective_port = port if port is not None else settings.port
    host_display = f"[{host}]" if ":" in host else host
    return f"http://{host_display}:{effective_port}{settings.path or '/'}", req_headers, extensions


async def _run_http(
    settings: ProbeSettings,
    *,
    host: str,
    port: int | None,
    allow_private: bool,
) -> ProbeResult:
    started = monotonic()
    status: int | None = None

    def _result(reason: str) -> ProbeResult:
        return ProbeResult(
            status_code=status,
            duration_ms=int((monotonic() - started) * 1000),
            passed=reason == "ok",
            reason=reason,  # type: ignore[arg-type]
        )

    try:
        target_url, req_headers, extensions = _prepare_http_target(
            settings,
            host=host,
            port=port,
            allow_private=allow_private,
        )
    except UrlSafetyError as error:
        if error.code == "url_dns_resolution_failed":
            return _result("unreachable")
        raise ProbeSamplerError(error.code, error.message) from None

    body = bytearray()
    try:
        # 连接、响应头和完整正文共用一次超时，避免慢速响应拖长探测耗时。
        async with (
            asyncio.timeout(settings.timeout_seconds),
            httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=None) as client,
            client.stream(settings.method, target_url, headers=req_headers, extensions=extensions) as response,
        ):
            if not 100 <= response.status_code <= 599:
                return _result("invalid_response")
            status = response.status_code
            if status not in settings.expected_statuses:
                return _result("http_status")
            if settings.method != "HEAD":
                raw_length = response.headers.get("content-length")
                if raw_length is not None:
                    try:
                        content_length = int(raw_length.strip())
                    except ValueError:
                        return _result("invalid_response")
                    if content_length < 0:
                        return _result("invalid_response")
                    if content_length > _MAX_BYTES:
                        return _result("too_large")
                async for block in response.aiter_raw():
                    if len(body) + len(block) > _MAX_BYTES:
                        return _result("too_large")
                    body.extend(block)
    except httpx.InvalidURL as error:
        raise ProbeSamplerError("url_invalid", f"外部 HTTP 探针地址格式无效：{error}") from None
    except (TimeoutError, httpx.TimeoutException):
        return _result("timeout")
    except (OSError, httpx.NetworkError):
        return _result("unreachable")
    except (httpx.HTTPError, RecursionError):
        return _result("invalid_response")

    if settings.body_contains is not None:
        text = body.decode("utf-8", errors="replace")
        if settings.body_contains not in text:
            return _result("assertion_failed")

    if settings.json_assertions:
        try:
            data = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError, RecursionError):
            return _result("invalid_response")
        for path_expr, expected in settings.json_assertions.items():
            found, actual = _resolve_json_path(data, path_expr)
            if not found or not _json_value_matches(actual, expected):
                return _result("assertion_failed")

    return _result("ok")
