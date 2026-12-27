"""Outbound URL validation and SSRF-safe HTTP GET helper shared across Hub services."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
import ipaddress
import re
import socket
from typing import Literal
from urllib.parse import urljoin, urlsplit, urlunsplit

import httpx

from packages.contracts.agent.model_configs import is_forbidden_endpoint_ip, is_private_or_loopback_ip

MAX_URL_LENGTH = 2048
DEFAULT_TIMEOUT_SECONDS = 10.0
DEFAULT_MAX_BYTES = 524_288
DEFAULT_MAX_REDIRECTS = 3

_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
_FAKE_IP_BENCHMARK_NET = ipaddress.ip_network("198.18.0.0/15")
_FORBIDDEN_HOSTS = frozenset({
    "metadata.google.internal",
    "metadata.goog",
    "metadata.azure.internal",
    "instance-data",
})

DnsResolver = Callable[[str, int], Sequence[str]]


class UrlSafetyError(ValueError):
    """Structured URL validation or SSRF rejection."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True, slots=True)
class ValidatedOutboundUrl:
    url: str
    scheme: Literal["http", "https"]
    host: str
    port: int
    resolved_ips: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class SafeHttpResponse:
    url: str
    final_url: str
    status_code: int
    content_type: str
    body: bytes
    truncated: bool
    redirects: int


def normalize_domain_pattern(raw: str) -> str:
    value = raw.strip().casefold()
    if value.startswith("*."):
        value = value[2:]
    return value.strip(".")


def domain_matches(host: str, pattern: str) -> bool:
    normalized = normalize_domain_pattern(pattern)
    if not normalized:
        return False
    return host == normalized or host.endswith("." + normalized)


def _resolve_host_ips(host: str, port: int, resolver: DnsResolver | None) -> tuple[str, ...]:
    if resolver is not None:
        raw_ips = resolver(host, port)
    else:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        raw_ips = [info[4][0] for info in infos]
    seen: list[str] = []
    for item in raw_ips:
        candidate = str(item).split("%", 1)[0].strip()
        if not candidate:
            continue
        parsed = ipaddress.ip_address(candidate)
        canonical = str(parsed)
        if canonical not in seen:
            seen.append(canonical)
    return tuple(seen)


def _check_ip(
    ip: ipaddress.IPv4Address | ipaddress.IPv6Address,
    *,
    allow_private: bool,
    allow_fake_ip_dns: bool = False,
) -> None:
    if is_forbidden_endpoint_ip(ip):
        raise UrlSafetyError("url_host_forbidden", "目标地址属于云元数据、链路本地或保留网段，已拒绝访问。")
    if not allow_private and is_private_or_loopback_ip(ip):
        if allow_fake_ip_dns and isinstance(ip, ipaddress.IPv4Address) and ip in _FAKE_IP_BENCHMARK_NET:
            return
        raise UrlSafetyError("url_private_network_forbidden", "禁止访问本机回环或内网地址。")


def validate_outbound_url(
    url: str,
    *,
    allow_private: bool = False,
    allow_fake_ip_dns: bool = False,
    allowed_domains: Sequence[str] = (),
    blocked_domains: Sequence[str] = (),
    resolve_dns: bool = True,
    fail_on_dns_error: bool = True,
    resolver: DnsResolver | None = None,
) -> ValidatedOutboundUrl:
    """Validate URL syntax, domain rules, and all resolved IP addresses against SSRF."""
    raw = (url or "").strip()
    if not raw or len(raw) > MAX_URL_LENGTH or _CONTROL_RE.search(raw) or any(ch.isspace() for ch in raw):
        raise UrlSafetyError("url_invalid", "URL 格式无效或包含非法字符。")

    parts = urlsplit(raw)
    scheme = parts.scheme.casefold()
    if scheme not in {"http", "https"}:
        raise UrlSafetyError("url_invalid", "只支持 http 和 https 协议。")
    if parts.username is not None or parts.password is not None:
        raise UrlSafetyError("url_credentials_forbidden", "URL 中禁止携带用户名或密码。")
    try:
        explicit_port = parts.port
    except ValueError:
        raise UrlSafetyError("url_invalid", "URL 端口号无效。") from None

    host = (parts.hostname or "").strip().rstrip(".").casefold()
    if not host:
        raise UrlSafetyError("url_invalid", "URL 缺少主机名。")
    port = explicit_port or (443 if scheme == "https" else 80)
    if not 1 <= port <= 65535:
        raise UrlSafetyError("url_invalid", "URL 端口号超出有效范围。")

    if host in _FORBIDDEN_HOSTS:
        raise UrlSafetyError("url_host_forbidden", "目标主机名属于受禁止的云元数据地址。")
    if not allow_private and (host == "localhost" or host.endswith(".localhost") or host.endswith(".local")):
        raise UrlSafetyError("url_private_network_forbidden", "禁止访问本机或局域网主机名。")

    resolved: list[str] = []
    literal_ip: ipaddress.IPv4Address | ipaddress.IPv6Address | None = None
    try:
        literal_ip = ipaddress.ip_address(host)
    except ValueError:
        literal_ip = None

    if literal_ip is not None:
        _check_ip(literal_ip, allow_private=allow_private)
        resolved.append(str(literal_ip))

    if blocked_domains and any(domain_matches(host, pattern) for pattern in blocked_domains):
        raise UrlSafetyError("url_domain_not_allowed", f"域名 {host} 在禁止访问列表中。")
    if allowed_domains and not any(domain_matches(host, pattern) for pattern in allowed_domains):
        raise UrlSafetyError("url_domain_not_allowed", f"域名 {host} 不在项目允许访问的域名列表中。")

    if literal_ip is None and resolve_dns:
        try:
            ips = _resolve_host_ips(host, port, resolver)
        except (OSError, ValueError):
            if fail_on_dns_error:
                raise UrlSafetyError("url_dns_resolution_failed", f"无法解析主机名 {host}。") from None
            ips = ()
        if not ips and fail_on_dns_error:
            raise UrlSafetyError("url_dns_resolution_failed", f"主机名 {host} 未返回可用 IP 地址。")
        for ip_text in ips:
            _check_ip(
                ipaddress.ip_address(ip_text),
                allow_private=allow_private,
                allow_fake_ip_dns=allow_fake_ip_dns,
            )
            resolved.append(ip_text)

    normalized = urlunsplit((scheme, parts.netloc, parts.path or "/", parts.query, ""))
    return ValidatedOutboundUrl(
        url=normalized,
        scheme=scheme,  # type: ignore[arg-type]
        host=host,
        port=port,
        resolved_ips=tuple(resolved),
    )


def build_host_header(validated: ValidatedOutboundUrl) -> str:
    default_port = 443 if validated.scheme == "https" else 80
    host_part = f"[{validated.host}]" if ":" in validated.host else validated.host
    return host_part if validated.port == default_port else f"{host_part}:{validated.port}"


def build_pinned_request_target(validated: ValidatedOutboundUrl) -> tuple[str, dict[str, object]]:
    parts = urlsplit(validated.url)
    target_ip = validated.resolved_ips[0]
    ip_host = f"[{target_ip}]" if ":" in target_ip else target_ip
    default_port = 443 if validated.scheme == "https" else 80
    netloc = ip_host if validated.port == default_port else f"{ip_host}:{validated.port}"
    target_url = urlunsplit((validated.scheme, netloc, parts.path or "/", parts.query, ""))
    extensions: dict[str, object] = {}
    if validated.scheme == "https":
        extensions["sni_hostname"] = validated.host
    return target_url, extensions


def sanitize_url_for_display(url: str) -> str:
    """Strip query/fragment and any userinfo so public timelines never leak query secrets."""
    raw = (url or "").strip()
    if not raw:
        return ""
    try:
        parts = urlsplit(raw)
    except ValueError:
        return ""
    if parts.scheme.casefold() not in {"http", "https"} or not parts.hostname:
        return ""
    host = parts.hostname.strip().rstrip(".").casefold()
    host_display = f"[{host}]" if ":" in host else host
    try:
        port = parts.port
    except ValueError:
        port = None
    default_port = 443 if parts.scheme.casefold() == "https" else 80
    netloc = host_display if (port is None or port == default_port) else f"{host_display}:{port}"
    path = parts.path or "/"
    return f"{parts.scheme.casefold()}://{netloc}{path}"[:256]


def safe_http_get(
    url: str,
    *,
    timeout_sec: float = DEFAULT_TIMEOUT_SECONDS,
    max_bytes: int = DEFAULT_MAX_BYTES,
    max_redirects: int = DEFAULT_MAX_REDIRECTS,
    allow_private: bool = False,
    allow_fake_ip_dns: bool = False,
    allowed_domains: Sequence[str] = (),
    blocked_domains: Sequence[str] = (),
    headers: Mapping[str, str] | None = None,
    transport: httpx.BaseTransport | None = None,
    resolver: DnsResolver | None = None,
) -> SafeHttpResponse:
    """Perform an SSRF-checked HTTP GET with manual per-hop redirect validation and DNS pinning."""
    current_url = url
    redirects = 0
    base_headers = {
        "User-Agent": "CloudHelm-WebTool/1.0",
        "Accept": "text/html, text/plain, text/markdown, application/json;q=0.9, */*;q=0.1",
    }
    if headers:
        base_headers.update(headers)

    timeout = httpx.Timeout(timeout_sec, connect=min(5.0, float(timeout_sec)))
    with httpx.Client(transport=transport, timeout=timeout, follow_redirects=False) as client:
        while True:
            validated = validate_outbound_url(
                current_url,
                allow_private=allow_private,
                allow_fake_ip_dns=allow_fake_ip_dns,
                allowed_domains=allowed_domains,
                blocked_domains=blocked_domains,
                resolve_dns=(transport is None or resolver is not None),
                fail_on_dns_error=True,
                resolver=resolver,
            )
            req_headers = dict(base_headers)
            extensions: dict[str, object] = {}
            if transport is None and validated.resolved_ips:
                target_url, extensions = build_pinned_request_target(validated)
                req_headers["Host"] = build_host_header(validated)
            else:
                target_url = validated.url

            with client.stream("GET", target_url, headers=req_headers, extensions=extensions) as resp:
                if resp.status_code in _REDIRECT_STATUSES:
                    location = (resp.headers.get("location") or "").strip()
                    if not location:
                        raise UrlSafetyError("url_redirect_invalid", "重定向响应缺少 Location 地址。")
                    if redirects >= max_redirects:
                        raise UrlSafetyError("url_too_many_redirects", f"重定向次数超过上限（{max_redirects} 次）。")
                    current_url = urljoin(validated.url, location)
                    redirects += 1
                    continue

                chunks: list[bytes] = []
                total = 0
                truncated = False
                for chunk in resp.iter_bytes():
                    if not chunk:
                        continue
                    remaining = max_bytes - total
                    if remaining <= 0:
                        truncated = True
                        break
                    if len(chunk) > remaining:
                        chunks.append(chunk[:remaining])
                        total += remaining
                        truncated = True
                        break
                    chunks.append(chunk)
                    total += len(chunk)

                return SafeHttpResponse(
                    url=url,
                    final_url=validated.url,
                    status_code=resp.status_code,
                    content_type=(resp.headers.get("content-type") or "").strip(),
                    body=b"".join(chunks),
                    truncated=truncated,
                    redirects=redirects,
                )
