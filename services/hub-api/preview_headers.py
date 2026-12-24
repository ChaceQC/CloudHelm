"""预览流量的 HTTP/WebSocket 请求头、Cookie 边界与响应头过滤规则。"""

from __future__ import annotations

import re
from urllib.parse import urlsplit


COOKIE_HTTPS = b"__Host-ch-preview"
COOKIE_LOCAL_HTTP = b"ch_preview_session"
COOKIE = COOKIE_HTTPS
_ALL_PREVIEW_COOKIES = frozenset({COOKIE_HTTPS.lower(), COOKIE_LOCAL_HTTP.lower()})

_HOP = {
    b"connection", b"keep-alive", b"proxy-authenticate", b"proxy-authorization",
    b"te", b"trailer", b"transfer-encoding", b"upgrade", b"proxy-connection",
}
_WS_HANDSHAKE = {
    b"sec-websocket-key", b"sec-websocket-version", b"sec-websocket-extensions",
    b"sec-websocket-protocol", b"origin",
}
# 透传业务 Authorization，仅剥离代理认证信息头。
_PRIVATE = {b"authentication-info", b"proxy-authentication-info"}

_PLATFORM = (
    (b"cache-control", b"no-store"),
    (b"referrer-policy", b"no-referrer"),
    (b"x-content-type-options", b"nosniff"),
    (b"x-frame-options", b"DENY"),
    (
        b"content-security-policy",
        b"default-src 'self'; object-src 'none'; "
        b"worker-src 'none'; child-src 'none'; frame-ancestors 'none'; "
        b"base-uri 'none'; form-action 'self'",
    ),
    (b"connection", b"close"),
)
_FINISH_CSP = (
    b"content-security-policy",
    b"default-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
)
_HOST_RE = re.compile(r"(?=.{1,253}$)[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?")
_SCHEME_MAP = {"https": "https", "wss": "https", "http": "http", "ws": "http"}


def values(scope, name: bytes) -> list[bytes]:
    return [value for key, value in scope.get("headers", ()) if key.lower() == name]


def normalize_http_scheme(scheme: str | None) -> str:
    lowered = (scheme or "https").lower()
    mapped = _SCHEME_MAP.get(lowered)
    if mapped is None:
        raise ValueError("invalid_scheme")
    return mapped


def cookie_name_for_scheme(scheme: str | None) -> bytes:
    return COOKIE_LOCAL_HTTP if normalize_http_scheme(scheme) == "http" else COOKIE_HTTPS


def set_cookie_header(cookie_value: bytes, scheme: str | None) -> tuple[bytes, bytes]:
    normalized = normalize_http_scheme(scheme)
    if normalized == "https":
        return (
            b"set-cookie",
            COOKIE_HTTPS + b"=" + cookie_value + b"; Path=/; Secure; HttpOnly; SameSite=Lax",
        )
    return (
        b"set-cookie",
        COOKIE_LOCAL_HTTP + b"=" + cookie_value + b"; Path=/; HttpOnly; SameSite=Lax",
    )


def origin(scope) -> str | None:
    scheme = normalize_http_scheme(scope.get("scheme"))
    hosts = values(scope, b"host")
    if len(hosts) != 1:
        raise ValueError("invalid_host")
    raw = hosts[0].decode("ascii").lower()
    if not raw or any(ord(ch) <= 32 or ord(ch) == 127 for ch in raw) or raw.endswith(":"):
        raise ValueError("invalid_host")
    if raw.startswith("[") or "]" in raw:
        return None
    parsed = urlsplit(f"{scheme}://{raw}")
    if (
        not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("invalid_host")
    port = parsed.port
    host = parsed.hostname.removesuffix(".")
    if ":" in host:
        return None
    if not _HOST_RE.fullmatch(host):
        raise ValueError("invalid_host")
    expected_raw = host if port is None else f"{host}:{port}"
    if raw.removesuffix(".") != expected_raw and raw != expected_raw:
        raise ValueError("invalid_host")
    default_port = 443 if scheme == "https" else 80
    if port is None or port == default_port:
        return f"{scheme}://{host}"
    return f"{scheme}://{host}:{port}"


def forwarded_headers(scope, target_origin: str) -> list[tuple[bytes, bytes]]:
    parsed = urlsplit(target_origin)
    result: list[tuple[bytes, bytes]] = [
        (b"x-forwarded-proto", parsed.scheme.encode("ascii")),
        (b"x-forwarded-host", parsed.netloc.encode("ascii")),
    ]
    client = scope.get("client")
    if isinstance(client, (tuple, list)) and client and isinstance(client[0], str):
        client_ip = client[0].strip()
        if client_ip and client_ip.isascii() and not any(ord(ch) < 32 or ch in ",\r\n" for ch in client_ip):
            result.append((b"x-forwarded-for", client_ip.encode("ascii")))
    return result


def cookie_and_headers(
    scope,
    *,
    scheme: str | None = None,
    target_origin: str | None = None,
    websocket: bool = False,
) -> tuple[str, list[tuple[bytes, bytes]]]:
    effective_scheme = normalize_http_scheme(scheme if scheme is not None else scope.get("scheme"))
    expected_cookie = cookie_name_for_scheme(effective_scheme).lower()
    connections = b",".join(values(scope, b"connection")).lower().split(b",")
    blocked = _HOP | _PRIVATE | {part.strip() for part in connections} | {b"host", b"content-length"}
    if websocket:
        blocked |= _WS_HANDSHAKE
    selected: list[tuple[bytes, bytes]] = []
    cookies: list[bytes] = []
    credentials: list[bytes] = []
    for name, value in scope.get("headers", ()):
        key = name.lower()
        if key == b"cookie":
            for part in value.split(b";"):
                part = part.strip()
                if not part:
                    continue
                cookie_name, separator, cookie_value = part.partition(b"=")
                lowered_name = cookie_name.strip().lower()
                if separator and lowered_name == expected_cookie:
                    credentials.append(cookie_value)
                elif separator and lowered_name in _ALL_PREVIEW_COOKIES:
                    # 绝不将另一种协议模式下的平台预览 Cookie 透传给上游容器。
                    continue
                else:
                    cookies.append(part)
        elif (
            key not in blocked
            and not key.startswith((b"x-cloudhelm-", b"x-internal-", b"x-forwarded-"))
            and key != b"forwarded"
        ):
            selected.append((name, value))
    if len(credentials) != 1 or not re.fullmatch(rb"[A-Za-z0-9_-]{1,256}", credentials[0]):
        raise ValueError("preview_cookie_required")
    if cookies:
        selected.append((b"cookie", b"; ".join(cookies)))
    if target_origin is not None:
        selected.extend(forwarded_headers(scope, target_origin))
    return credentials[0].decode("ascii"), selected


def _has_control_chars(raw: bytes) -> bool:
    return any(byte < 32 or byte == 127 for byte in raw)


def request_allowed(scope, target_origin: str) -> bool:
    _ = target_origin
    path = scope.get("path", "")
    if any(part in {".", ".."} for part in path.split("/")) or "\\" in path:
        return False
    for origin_header in values(scope, b"origin"):
        if _has_control_chars(origin_header):
            return False
    if scope.get("type") == "websocket":
        return True
    if scope.get("method") not in {"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"}:
        return False
    upgrades = [value.strip().lower() for value in values(scope, b"upgrade")]
    if upgrades and any(item != b"websocket" for item in upgrades):
        return False
    return True


def response_headers(headers, target_origin: str) -> list[tuple[bytes, bytes]]:
    _ = target_origin
    connections = b",".join(value for name, value in headers if name.lower() == b"connection").lower().split(b",")
    blocked = _HOP | _PRIVATE | {part.strip() for part in connections} | {
        b"content-length", b"clear-site-data",
    }
    selected: list[tuple[bytes, bytes]] = []
    for name, value in headers:
        key = name.lower()
        if (
            key in blocked
            or key.startswith((b"x-cloudhelm-", b"x-internal-", b"x-forwarded-"))
            or key == b"forwarded"
        ):
            continue
        if key == b"set-cookie":
            cookie_name = value.split(b"=", 1)[0].strip().lower()
            if cookie_name in _ALL_PREVIEW_COOKIES or re.search(rb"(?:^|;)\s*domain\s*=", value, re.I):
                continue
        if key == b"location":
            location = value.decode("latin-1")
            if "\\" in location or any(ord(char) < 32 or ord(char) == 127 for char in location):
                raise ValueError("preview_redirect_denied")
            parsed = urlsplit(location)
            if parsed.scheme and parsed.scheme.lower() not in {"http", "https"}:
                raise ValueError("preview_redirect_denied")
        selected.append((name, value))
    return selected


def platform_headers(*, finish: bool = False) -> list[tuple[bytes, bytes]]:
    if not finish:
        return list(_PLATFORM)
    return [header for header in _PLATFORM if header[0] != b"content-security-policy"] + [_FINISH_CSP]
