"""通知渠道的密钥加解密、签名、URL/SMTP 安全校验及 HTTP 传输控制。"""

from __future__ import annotations

import asyncio
import base64
from datetime import datetime
import hashlib
import hmac
import inspect
import ipaddress
import json
import os
import socket
import time
from urllib.parse import quote_plus, urlsplit, urlunsplit

import httpx

from modules.common.errors import TaskBoundaryError
from modules.operations.webhook_channels import (
    NotificationChannelRuntime,
    NotificationMessage,
    build_channel_payload,
)
from modules.secret_box import open_envelope, read_master_key, seal_envelope
from modules.common.url_safety import (
    UrlSafetyError,
    ValidatedOutboundUrl,
    build_host_header,
    build_pinned_request_target,
    validate_outbound_url,
)
from packages.contracts.agent.model_configs import is_forbidden_endpoint_ip, is_private_or_loopback_ip
from packages.contracts.operations.incidents import MAX_NOTIFICATION_SECRET_BYTES

NOTIFICATION_SECRET_KEY_ENVS = (
    "CLOUDHELM_NOTIFICATION_SECRET_KEY_FILE",
    "CLOUDHELM_DELIVERY_SECRET_KEY_FILE",
    "CLOUDHELM_MODEL_SECRET_KEY_FILE",
)
_KEK_DOMAIN = b"cloudhelm-notification-channel-kek-v1"
_TAG_PREFIX = b"cloudhelm-notification-channel-v1|"
_MAX_RESPONSE_BYTES = 16 * 1024
_FORBIDDEN_SMTP_HOSTS = frozenset({
    "metadata.google.internal",
    "metadata.goog",
    "metadata.azure.internal",
    "instance-data",
})

HttpTransport = httpx.BaseTransport | httpx.AsyncBaseTransport | None


def _read_notification_master_key() -> bytes:
    for env_var in NOTIFICATION_SECRET_KEY_ENVS:
        if os.environ.get(env_var):
            return read_master_key(
                env_var,
                kek_domain=_KEK_DOMAIN,
                unconfigured_code="notification_secret_key_unconfigured",
                invalid_code="notification_secret_key_invalid",
            )
    raise TaskBoundaryError("notification_secret_key_unconfigured", status_code=503)


def _channel_aad(project_id: str, channel_id: str, channel_type: str) -> bytes:
    return f"notification-channel:{project_id}:{channel_id}:{channel_type}".encode("utf-8")


def encrypt_channel_secret(
    project_id: str,
    channel_id: str,
    channel_type: str,
    plaintext: str,
) -> tuple[bytes, str]:
    raw = plaintext.encode("utf-8")
    if not raw or len(raw) > MAX_NOTIFICATION_SECRET_BYTES:
        raise TaskBoundaryError("notification_channel_secret_invalid", status_code=422)
    kek = _read_notification_master_key()
    ciphertext = seal_envelope(
        raw,
        kek=kek,
        aad=_channel_aad(project_id, channel_id, channel_type),
        tag_prefix=_TAG_PREFIX,
        max_bytes=MAX_NOTIFICATION_SECRET_BYTES,
        invalid_code="notification_channel_secret_invalid",
    )
    digest = "sha256:" + hashlib.sha256(raw).hexdigest()
    return ciphertext, digest


def decrypt_channel_secret(
    project_id: str,
    channel_id: str,
    channel_type: str,
    ciphertext: bytes,
) -> str:
    kek = _read_notification_master_key()
    raw = open_envelope(
        bytes(ciphertext),
        kek=kek,
        aad=_channel_aad(project_id, channel_id, channel_type),
        tag_prefix=_TAG_PREFIX,
        failed_code="notification_channel_secret_decrypt_failed",
    )
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        raise TaskBoundaryError("notification_channel_secret_decrypt_failed") from None


def validate_channel_url(
    target_url: str,
    *,
    allow_private_network: bool,
    resolve_dns: bool = True,
) -> ValidatedOutboundUrl:
    """复用通用 URL 安全校验：允许按渠道开关放行私有内网/回环，但始终拦截云元数据段和内嵌凭据。"""
    return validate_outbound_url(
        target_url,
        allow_private=allow_private_network,
        resolve_dns=resolve_dns,
        fail_on_dns_error=resolve_dns,
    )


def _check_smtp_ip(
    addr: ipaddress.IPv4Address | ipaddress.IPv6Address,
    *,
    allow_private_network: bool,
) -> None:
    if is_forbidden_endpoint_ip(addr):
        raise UrlSafetyError("url_host_forbidden", "目标 SMTP 地址属于云元数据、链路本地或保留网段，已拒绝连接。")
    if not allow_private_network and is_private_or_loopback_ip(addr):
        raise UrlSafetyError("url_private_network_forbidden", "禁止连接本机回环或内网 SMTP 地址。")


def validate_smtp_target(
    smtp_host: str,
    smtp_port: int,
    *,
    allow_private_network: bool,
    resolve_dns: bool = True,
) -> tuple[str, int, tuple[str, ...]]:
    host = (smtp_host or "").strip().rstrip(".").casefold()
    if not host or not 1 <= smtp_port <= 65535:
        raise UrlSafetyError("url_invalid", "SMTP 主机名或端口无效。")
    if host in _FORBIDDEN_SMTP_HOSTS:
        raise UrlSafetyError("url_host_forbidden", "SMTP 主机属于受禁止的云元数据地址。")
    if not allow_private_network and (host == "localhost" or host.endswith(".localhost") or host.endswith(".local")):
        raise UrlSafetyError("url_private_network_forbidden", "禁止连接本机或局域网 SMTP 地址。")

    resolved: list[str] = []
    literal_ip: ipaddress.IPv4Address | ipaddress.IPv6Address | None = None
    try:
        literal_ip = ipaddress.ip_address(host)
    except ValueError:
        literal_ip = None

    if literal_ip is not None:
        _check_smtp_ip(literal_ip, allow_private_network=allow_private_network)
        resolved.append(str(literal_ip))
    elif resolve_dns:
        try:
            infos = socket.getaddrinfo(host, smtp_port, type=socket.SOCK_STREAM)
        except OSError:
            raise UrlSafetyError("url_dns_resolution_failed", f"无法解析 SMTP 主机名 {host}。") from None
        for info in infos:
            candidate = str(info[4][0]).split("%", 1)[0].strip()
            if not candidate:
                continue
            parsed = ipaddress.ip_address(candidate)
            _check_smtp_ip(parsed, allow_private_network=allow_private_network)
            canonical = str(parsed)
            if canonical not in resolved:
                resolved.append(canonical)
        if not resolved:
            raise UrlSafetyError("url_dns_resolution_failed", f"SMTP 主机名 {host} 未返回可用 IP 地址。")
    return host, smtp_port, tuple(resolved)


def probe_smtp_connectivity(
    smtp_host: str,
    smtp_port: int,
    *,
    allow_private_network: bool,
    timeout_seconds: int,
) -> tuple[bool, str]:
    """仅做 DNS 安全校验与 TCP 连通性检查，不涉及密钥解密。"""
    try:
        host, port, resolved = validate_smtp_target(
            smtp_host,
            smtp_port,
            allow_private_network=allow_private_network,
            resolve_dns=True,
        )
    except UrlSafetyError as error:
        return False, f"SMTP 地址校验未通过：{error.message}"
    target_ip = resolved[0] if resolved else host
    try:
        with socket.create_connection((target_ip, port), timeout=timeout_seconds):
            return True, "SMTP 服务器端口连通性正常"
    except ConnectionRefusedError:
        return False, "SMTP 服务器拒绝连接"
    except (TimeoutError, socket.timeout):
        return False, "连接 SMTP 服务器超时"
    except OSError:
        return False, "无法连接到 SMTP 服务器"


def _append_query_params(url: str, extra: str) -> str:
    parts = urlsplit(url)
    query = f"{parts.query}&{extra}" if parts.query else extra
    return urlunsplit((parts.scheme, parts.netloc, parts.path, query, ""))


def apply_channel_auth_headers(
    channel: NotificationChannelRuntime,
    headers: dict[str, str],
    raw_body: bytes,
) -> None:
    if channel.auth_header_name and channel.secret:
        headers[channel.auth_header_name] = channel.secret
    if channel.signing_mode == "hmac_sha256" and channel.secret:
        signature = hmac.new(channel.secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
        headers["X-CloudHelm-Signature-256"] = f"sha256={signature}"


def build_signed_http_request(
    channel: NotificationChannelRuntime,
    message: NotificationMessage,
    now: datetime,
) -> tuple[str, dict[str, str], bytes]:
    """组装 HTTP 通知请求并附加渠道签名与认证头。"""
    if not channel.target_url:
        raise UrlSafetyError("url_invalid", "渠道未配置目标地址。")
    url = channel.target_url
    headers: dict[str, str] = {
        "Content-Type": "application/json; charset=utf-8",
        "Accept-Encoding": "identity",
        "Idempotency-Key": message.notification_id,
        "X-CloudHelm-Delivery-Id": message.notification_id,
    }
    payload = build_channel_payload(channel, message, now)

    if channel.channel_type == "feishu" and channel.signing_mode == "feishu_v2" and channel.secret:
        timestamp = str(int(now.timestamp()))
        string_to_sign = f"{timestamp}\n{channel.secret}"
        digest = hmac.new(string_to_sign.encode("utf-8"), b"", digestmod=hashlib.sha256).digest()
        payload["timestamp"] = timestamp
        payload["sign"] = base64.b64encode(digest).decode("utf-8")
    elif channel.channel_type == "dingtalk" and channel.signing_mode == "dingtalk_v2" and channel.secret:
        timestamp = str(int(now.timestamp() * 1000))
        string_to_sign = f"{timestamp}\n{channel.secret}"
        digest = hmac.new(
            channel.secret.encode("utf-8"),
            string_to_sign.encode("utf-8"),
            digestmod=hashlib.sha256,
        ).digest()
        sign = quote_plus(base64.b64encode(digest).decode("utf-8"))
        url = _append_query_params(url, f"timestamp={timestamp}&sign={sign}")

    raw_body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    apply_channel_auth_headers(channel, headers, raw_body)
    return url, headers, raw_body


def build_signed_query_request(
    channel: NotificationChannelRuntime,
    *,
    notification_id: str,
    external_ref: str | None,
) -> tuple[str, dict[str, str]]:
    """组装 webhook 送达回查请求并附加认证与签名头。"""
    if not channel.target_url:
        raise UrlSafetyError("url_invalid", "渠道未配置目标地址。")
    url = _append_query_params(channel.target_url, f"delivery_id={quote_plus(notification_id)}")
    headers: dict[str, str] = {
        "Accept": "application/json",
        "Accept-Encoding": "identity",
        "X-CloudHelm-Delivery-Id": notification_id,
        "X-CloudHelm-Query": "status",
    }
    if external_ref:
        headers["X-CloudHelm-Receipt-Id"] = external_ref
    apply_channel_auth_headers(channel, headers, b"")
    return url, headers


def prepare_pinned_request(
    url: str,
    headers: dict[str, str],
    *,
    allow_private_network: bool,
    transport: HttpTransport,
) -> tuple[str, dict[str, str], dict[str, object]]:
    validated = validate_channel_url(
        url,
        allow_private_network=allow_private_network,
        resolve_dns=(transport is None),
    )
    req_headers = dict(headers)
    extensions: dict[str, object] = {}
    if transport is None and validated.resolved_ips:
        target_url, extensions = build_pinned_request_target(validated)
        if not any(key.lower() == "host" for key in req_headers):
            req_headers["Host"] = build_host_header(validated)
    else:
        target_url = validated.url
    return target_url, req_headers, extensions


def _execute_http_sync(
    method: str,
    target_url: str,
    headers: dict[str, str],
    extensions: dict[str, object],
    *,
    content: bytes | None,
    timeout_seconds: int,
    transport: httpx.BaseTransport | None,
) -> tuple[int, dict[str, str], bytes]:
    deadline = time.monotonic() + float(timeout_seconds)
    timeout = httpx.Timeout(float(timeout_seconds))
    with httpx.Client(
        trust_env=False,
        follow_redirects=False,
        timeout=timeout,
        transport=transport,
    ) as client:
        with client.stream(
            method,
            target_url,
            content=content,
            headers=headers,
            extensions=extensions,
        ) as response:
            status_code = response.status_code
            resp_headers = dict(response.headers)
            body = bytearray()
            for chunk in response.iter_bytes():
                if time.monotonic() > deadline:
                    raise httpx.ReadTimeout("response_read_timeout")
                if not chunk:
                    continue
                if len(body) >= _MAX_RESPONSE_BYTES:
                    break
                remaining = _MAX_RESPONSE_BYTES - len(body)
                body.extend(chunk[:remaining])
            return status_code, resp_headers, bytes(body)


async def _execute_http_async(
    method: str,
    target_url: str,
    headers: dict[str, str],
    extensions: dict[str, object],
    *,
    content: bytes | None,
    timeout_seconds: int,
    transport: httpx.AsyncBaseTransport,
) -> tuple[int, dict[str, str], bytes]:
    async with (
        asyncio.timeout(timeout_seconds),
        httpx.AsyncClient(
            trust_env=False,
            follow_redirects=False,
            timeout=None,
            transport=transport,
        ) as client,
        client.stream(
            method,
            target_url,
            content=content,
            headers=headers,
            extensions=extensions,
        ) as response,
    ):
        status_code = response.status_code
        resp_headers = dict(response.headers)
        body = bytearray()
        async for chunk in response.aiter_bytes():
            if not chunk:
                continue
            if len(body) >= _MAX_RESPONSE_BYTES:
                break
            remaining = _MAX_RESPONSE_BYTES - len(body)
            body.extend(chunk[:remaining])
        return status_code, resp_headers, bytes(body)


def _should_use_async_transport(transport: HttpTransport) -> bool:
    if transport is None:
        return False
    if isinstance(transport, httpx.MockTransport):
        return inspect.iscoroutinefunction(transport.handler)
    return isinstance(transport, httpx.AsyncBaseTransport) and not isinstance(transport, httpx.BaseTransport)


def perform_http_request(
    method: str,
    target_url: str,
    headers: dict[str, str],
    extensions: dict[str, object],
    *,
    content: bytes | None,
    timeout_seconds: int,
    transport: HttpTransport,
) -> tuple[int, dict[str, str], bytes]:
    """执行单次禁止重定向、限长且带总超时的 HTTP 请求。"""
    if _should_use_async_transport(transport):
        assert isinstance(transport, httpx.AsyncBaseTransport)
        return asyncio.run(
            _execute_http_async(
                method,
                target_url,
                headers,
                extensions,
                content=content,
                timeout_seconds=timeout_seconds,
                transport=transport,
            )
        )
    assert transport is None or isinstance(transport, httpx.BaseTransport)
    return _execute_http_sync(
        method,
        target_url,
        headers,
        extensions,
        content=content,
        timeout_seconds=timeout_seconds,
        transport=transport,
    )
