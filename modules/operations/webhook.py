"""可配置多渠道告警通知适配器（Webhook / Slack / 飞书 / 钉钉 / 企业微信 / SMTP 邮件）、送达回查与加密密钥工具。"""

from __future__ import annotations

import asyncio
import base64
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.message import EmailMessage
from email.utils import format_datetime
import hashlib
import hmac
import inspect
import ipaddress
import json
import os
import re
import smtplib
import socket
import ssl
import time
from typing import Literal
from urllib.parse import quote, quote_plus, urlsplit, urlunsplit

import httpx
from sqlalchemy import or_, select

from modules.collaboration.errors import TaskBoundaryError
from modules.operations.tables import notification_channels
from modules.secret_box import open_envelope, read_master_key, seal_envelope
from modules.tool_gateway.url_safety import (
    UrlSafetyError,
    ValidatedOutboundUrl,
    _host_header,
    _pinned_request_target,
    sanitize_url_for_display,
    validate_outbound_url,
)
from packages.contracts.agent.model_configs import is_forbidden_endpoint_ip, is_private_or_loopback_ip
from packages.contracts.operations.incidents import (
    MAX_NOTIFICATION_SECRET_BYTES,
    NotificationChange,
    NotificationChannelType,
    NotificationChannelView,
    NotificationSigningMode,
)

NOTIFICATION_SECRET_KEY_ENVS = (
    "CLOUDHELM_NOTIFICATION_SECRET_KEY_FILE",
    "CLOUDHELM_DELIVERY_SECRET_KEY_FILE",
    "CLOUDHELM_MODEL_SECRET_KEY_FILE",
)
_KEK_DOMAIN = b"cloudhelm-notification-channel-kek-v1"
_TAG_PREFIX = b"cloudhelm-notification-channel-v1|"
_MAX_RESPONSE_BYTES = 16 * 1024
_MAX_DETAIL_LENGTH = 512
_MAX_EXTERNAL_REF_LENGTH = 256
_FORBIDDEN_SMTP_HOSTS = frozenset({
    "metadata.google.internal",
    "metadata.goog",
    "metadata.azure.internal",
    "instance-data",
})

_CHANGE_LABEL: dict[str, str] = {
    "opened": "新故障告警",
    "escalated": "故障升级告警",
    "resolved": "故障已恢复",
    "closed": "故障已关闭",
    "remediation_stopped": "自动处置已停止",
}
_SEVERITY_LABEL: dict[str, str] = {
    "critical": "严重",
    "warning": "警告",
}
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_WHITESPACE_RE = re.compile(r"\s+")
_AUTH_SCHEME_RE = re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]{4,}")
_AUTH_HEADER_RE = re.compile(r"(?i)\b(authorization\s*[:=]\s*)([^\s,;\"']+)")
_SECRET_KV_RE = re.compile(
    r"(?i)\b((?:access[_-]?token|api[_-]?key|secret|password|passwd|token|sign|signature)\s*[:=]\s*)([^\s&;,\"']+)"
)
_URL_USERINFO_RE = re.compile(r"(https?://)([^/\s:@]+:[^/\s@]+)@")

DeliveryState = Literal["delivered", "failed", "unknown"]
DeliveryQueryState = Literal["delivered", "not_found", "unknown", "unsupported"]
HttpTransport = httpx.BaseTransport | httpx.AsyncBaseTransport | None


@dataclass(frozen=True, slots=True)
class NotificationMessage:
    notification_id: str
    project_id: str
    binding_id: str
    environment_id: str
    incident_id: str
    recipient_id: str
    severity: Literal["critical", "warning"]
    change: NotificationChange
    impact: str
    source: str
    reason: str
    affected_services: tuple[str, ...] = ()
    is_test: bool = False
    detail: str | None = None


@dataclass(frozen=True, slots=True)
class NotificationChannelRuntime:
    channel_id: str
    project_id: str
    binding_id: str | None
    name: str
    channel_type: NotificationChannelType
    target_url: str | None = None
    allow_private_network: bool = False
    auth_header_name: str | None = None
    signing_mode: NotificationSigningMode = "none"
    smtp_host: str | None = None
    smtp_port: int | None = None
    smtp_username: str | None = None
    smtp_from: str | None = None
    smtp_to: tuple[str, ...] = ()
    smtp_use_tls: bool = True
    timeout_seconds: int = 10
    max_retries: int = 3
    secret: str | None = field(default=None, repr=False)


@dataclass(frozen=True, slots=True)
class DeliveryOutcome:
    delivered: bool
    retryable: bool = False
    state: DeliveryState = "failed"
    status_code: int | None = None
    detail: str = ""
    delivered_at: datetime | None = None
    external_ref: str | None = None
    supports_query: bool = False

    def __post_init__(self) -> None:
        if self.delivered and self.state != "delivered":
            object.__setattr__(self, "state", "delivered")
        safe_detail = sanitize_notification_detail(self.detail)
        if safe_detail != self.detail:
            object.__setattr__(self, "detail", safe_detail)
        if self.external_ref is not None:
            safe_ref = _sanitize_external_ref(self.external_ref)
            if safe_ref != self.external_ref:
                object.__setattr__(self, "external_ref", safe_ref)


@dataclass(frozen=True, slots=True)
class DeliveryQueryOutcome:
    state: DeliveryQueryState
    status_code: int | None = None
    detail: str = ""
    external_ref: str | None = None

    def __post_init__(self) -> None:
        safe_detail = sanitize_notification_detail(self.detail)
        if safe_detail != self.detail:
            object.__setattr__(self, "detail", safe_detail)
        if self.external_ref is not None:
            safe_ref = _sanitize_external_ref(self.external_ref)
            if safe_ref != self.external_ref:
                object.__setattr__(self, "external_ref", safe_ref)


def sanitize_notification_detail(
    text: str | None,
    *,
    secrets: tuple[str | None, ...] = (),
    max_len: int = _MAX_DETAIL_LENGTH,
) -> str:
    """对通知详情与错误文本做密钥脱敏、控制字符清理并截断到安全长度。"""
    if not text:
        return ""
    cleaned = _CONTROL_CHARS_RE.sub("", str(text))
    cleaned = _WHITESPACE_RE.sub(" ", cleaned).strip()
    for secret in secrets:
        if not secret:
            continue
        variants = {secret, quote(secret, safe=""), quote_plus(secret)}
        for token in variants:
            if token and token in cleaned:
                cleaned = cleaned.replace(token, "[REDACTED]")
    cleaned = _URL_USERINFO_RE.sub(r"\1[REDACTED]@", cleaned)
    cleaned = _AUTH_HEADER_RE.sub(r"\1[REDACTED]", cleaned)
    cleaned = _AUTH_SCHEME_RE.sub(r"\1 [REDACTED]", cleaned)
    cleaned = _SECRET_KV_RE.sub(r"\1[REDACTED]", cleaned)
    return cleaned[:max_len]


def _sanitize_external_ref(
    value: object,
    *,
    secrets: tuple[str | None, ...] = (),
) -> str | None:
    if value is None or isinstance(value, bool):
        return None
    if not isinstance(value, (str, int)):
        return None
    cleaned = sanitize_notification_detail(str(value), secrets=secrets, max_len=_MAX_EXTERNAL_REF_LENGTH)
    if not cleaned or "[REDACTED]" in cleaned:
        return None
    return cleaned


def _extract_external_ref(
    headers: Mapping[str, str] | None,
    body: bytes,
    *,
    secrets: tuple[str | None, ...] = (),
) -> str | None:
    if headers:
        lowered = {str(key).lower(): val for key, val in headers.items()}
        for header_name in ("x-cloudhelm-receipt-id", "x-request-id"):
            raw = lowered.get(header_name)
            ref = _sanitize_external_ref(raw, secrets=secrets)
            if ref:
                return ref
    if body.strip():
        try:
            parsed = json.loads(body.decode("utf-8", errors="replace"))
        except ValueError:
            parsed = None
        if isinstance(parsed, dict):
            for key in ("receipt_id", "delivery_id", "message_id"):
                ref = _sanitize_external_ref(parsed.get(key), secrets=secrets)
                if ref:
                    return ref
    return None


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

    def _check_ip(addr: ipaddress.IPv4Address | ipaddress.IPv6Address) -> None:
        if is_forbidden_endpoint_ip(addr):
            raise UrlSafetyError("url_host_forbidden", "目标 SMTP 地址属于云元数据、链路本地或保留网段，已拒绝连接。")
        if not allow_private_network and is_private_or_loopback_ip(addr):
            raise UrlSafetyError("url_private_network_forbidden", "禁止连接本机回环或内网 SMTP 地址。")

    if literal_ip is not None:
        _check_ip(literal_ip)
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
            _check_ip(parsed)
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


def channel_view_from_row(row) -> NotificationChannelView:
    config = row["config_json"] or {}
    target_url = config.get("target_url")
    display_url = sanitize_url_for_display(target_url) if isinstance(target_url, str) and target_url else None
    return NotificationChannelView(
        channel_id=row["channel_id"],
        project_id=row["project_id"],
        binding_id=row["binding_id"],
        name=row["name"],
        channel_type=row["channel_type"],
        target_url_display=display_url or None,
        allow_private_network=bool(config.get("allow_private_network", False)),
        auth_header_name=config.get("auth_header_name"),
        signing_mode=config.get("signing_mode", "none"),
        smtp_host=config.get("smtp_host"),
        smtp_port=config.get("smtp_port"),
        smtp_from=config.get("smtp_from"),
        smtp_to=tuple(config.get("smtp_to") or ()),
        smtp_use_tls=bool(config.get("smtp_use_tls", True)),
        has_secret=row["secret_sha256"] is not None,
        secret_sha256=row["secret_sha256"],
        timeout_seconds=int(config.get("timeout_seconds", 10)),
        max_retries=int(config.get("max_retries", 3)),
        enabled=bool(row["enabled"]),
        created_by=row["created_by"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def channel_runtime_from_row(row, *, secret: str | None = None) -> NotificationChannelRuntime:
    config = row["config_json"] or {}
    return NotificationChannelRuntime(
        channel_id=row["channel_id"],
        project_id=row["project_id"],
        binding_id=row["binding_id"],
        name=row["name"],
        channel_type=row["channel_type"],
        target_url=config.get("target_url"),
        allow_private_network=bool(config.get("allow_private_network", False)),
        auth_header_name=config.get("auth_header_name"),
        signing_mode=config.get("signing_mode", "none"),
        smtp_host=config.get("smtp_host"),
        smtp_port=config.get("smtp_port"),
        smtp_username=config.get("smtp_username"),
        smtp_from=config.get("smtp_from"),
        smtp_to=tuple(config.get("smtp_to") or ()),
        smtp_use_tls=bool(config.get("smtp_use_tls", True)),
        timeout_seconds=int(config.get("timeout_seconds", 10)),
        max_retries=int(config.get("max_retries", 3)),
        secret=secret,
    )


def channels_configured(connection, project_id: str, binding_id: str | None = None) -> bool:
    """检查项目或指定环境是否存在已启用的通知渠道。"""
    c = notification_channels.c
    query = select(c.channel_id).where(c.project_id == project_id, c.enabled.is_(True))
    if binding_id is not None:
        query = query.where(or_(c.binding_id == binding_id, c.binding_id.is_(None)))
    return bool(connection.scalar(select(query.exists())))


def _format_title(message: NotificationMessage) -> str:
    prefix = "【测试通知】" if message.is_test else ""
    severity = _SEVERITY_LABEL.get(message.severity, message.severity)
    change = _CHANGE_LABEL.get(message.change, message.change)
    return f"{prefix}[{severity}] {change} - 环境 {message.environment_id}"


def _format_plain_lines(message: NotificationMessage, *, secrets: tuple[str | None, ...] = ()) -> list[str]:
    services = "、".join(message.affected_services) if message.affected_services else "无"
    safe_impact = sanitize_notification_detail(message.impact, secrets=secrets)
    lines = [
        f"环境：{message.environment_id}",
        f"状态：{_CHANGE_LABEL.get(message.change, message.change)}",
        f"严重级别：{_SEVERITY_LABEL.get(message.severity, message.severity)}",
        f"来源与原因：{message.source} / {message.reason}",
        f"受影响服务：{services}",
        f"影响说明：{safe_impact}",
        f"接收人：{message.recipient_id}",
        f"故障编号：{message.incident_id}",
    ]
    safe_detail = sanitize_notification_detail(message.detail, secrets=secrets)
    if safe_detail:
        label = "已尝试动作与停止原因" if message.change == "remediation_stopped" else "补充说明"
        lines.append(f"{label}：{safe_detail}")
    elif message.change == "remediation_stopped":
        lines.append("已尝试动作与停止原因：自动处置已按策略边界停止，请进入故障详情页查看详情并人工接手。")
    return lines


def _format_markdown(message: NotificationMessage, *, secrets: tuple[str | None, ...] = ()) -> str:
    title = _format_title(message)
    lines = [f"### {title}"]
    for item in _format_plain_lines(message, secrets=secrets):
        lines.append(f"- {item}")
    return "\n".join(lines)


def _append_query_params(url: str, extra: str) -> str:
    parts = urlsplit(url)
    query = f"{parts.query}&{extra}" if parts.query else extra
    return urlunsplit((parts.scheme, parts.netloc, parts.path, query, ""))


def _apply_channel_auth_headers(
    channel: NotificationChannelRuntime,
    headers: dict[str, str],
    raw_body: bytes,
) -> None:
    if channel.auth_header_name and channel.secret:
        headers[channel.auth_header_name] = channel.secret
    if channel.signing_mode == "hmac_sha256" and channel.secret:
        signature = hmac.new(channel.secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
        headers["X-CloudHelm-Signature-256"] = f"sha256={signature}"


def _build_http_request(
    channel: NotificationChannelRuntime,
    message: NotificationMessage,
    now: datetime,
) -> tuple[str, dict[str, str], bytes]:
    if not channel.target_url:
        raise UrlSafetyError("url_invalid", "渠道未配置目标地址。")
    url = channel.target_url
    secrets = (channel.secret,)
    headers: dict[str, str] = {
        "Content-Type": "application/json; charset=utf-8",
        "Accept-Encoding": "identity",
        "Idempotency-Key": message.notification_id,
        "X-CloudHelm-Delivery-Id": message.notification_id,
    }
    title = _format_title(message)
    plain_lines = _format_plain_lines(message, secrets=secrets)
    plain_text = title + "\n" + "\n".join(plain_lines)
    markdown_text = _format_markdown(message, secrets=secrets)
    safe_detail = sanitize_notification_detail(message.detail, secrets=secrets) or None

    if channel.channel_type == "webhook":
        payload: dict[str, object] = {
            "schema_revision": "cloudhelm-notification-v1",
            "notification_id": message.notification_id,
            "incident_id": message.incident_id,
            "project_id": message.project_id,
            "binding_id": message.binding_id,
            "environment_id": message.environment_id,
            "recipient_id": message.recipient_id,
            "severity": message.severity,
            "change": message.change,
            "source": message.source,
            "reason": message.reason,
            "impact": sanitize_notification_detail(message.impact, secrets=secrets),
            "affected_services": list(message.affected_services),
            "is_test": message.is_test,
            "sent_at": now.isoformat(),
        }
        if safe_detail is not None:
            payload["detail"] = safe_detail
    elif channel.channel_type == "slack":
        payload = {
            "text": plain_text,
            "blocks": [
                {"type": "header", "text": {"type": "plain_text", "text": title[:150]}},
                {"type": "section", "text": {"type": "mrkdwn", "text": "\n".join(plain_lines)}},
            ],
        }
    elif channel.channel_type == "feishu":
        color = (
            "green"
            if message.change in {"resolved", "closed"}
            else ("orange" if message.change == "remediation_stopped" or message.severity != "critical" else "red")
        )
        payload = {
            "msg_type": "interactive",
            "card": {
                "header": {
                    "title": {"tag": "plain_text", "content": title},
                    "template": color,
                },
                "elements": [
                    {"tag": "markdown", "content": "\n".join(plain_lines)},
                ],
            },
        }
        if channel.signing_mode == "feishu_v2" and channel.secret:
            timestamp = str(int(now.timestamp()))
            string_to_sign = f"{timestamp}\n{channel.secret}"
            digest = hmac.new(string_to_sign.encode("utf-8"), b"", digestmod=hashlib.sha256).digest()
            payload["timestamp"] = timestamp
            payload["sign"] = base64.b64encode(digest).decode("utf-8")
    elif channel.channel_type == "dingtalk":
        payload = {
            "msgtype": "markdown",
            "markdown": {"title": title, "text": markdown_text},
        }
        if channel.signing_mode == "dingtalk_v2" and channel.secret:
            timestamp = str(int(now.timestamp() * 1000))
            string_to_sign = f"{timestamp}\n{channel.secret}"
            digest = hmac.new(
                channel.secret.encode("utf-8"),
                string_to_sign.encode("utf-8"),
                digestmod=hashlib.sha256,
            ).digest()
            sign = quote_plus(base64.b64encode(digest).decode("utf-8"))
            url = _append_query_params(url, f"timestamp={timestamp}&sign={sign}")
    elif channel.channel_type == "wecom":
        payload = {
            "msgtype": "markdown",
            "markdown": {"content": markdown_text},
        }
    else:
        raise UrlSafetyError("url_invalid", f"不支持的 HTTP 通知渠道类型：{channel.channel_type}")

    raw_body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    _apply_channel_auth_headers(channel, headers, raw_body)
    return url, headers, raw_body


def _build_query_request(
    channel: NotificationChannelRuntime,
    *,
    notification_id: str,
    external_ref: str | None,
) -> tuple[str, dict[str, str]]:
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
    _apply_channel_auth_headers(channel, headers, b"")
    return url, headers


def _prepare_pinned_request(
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
        target_url, extensions = _pinned_request_target(validated)
        if not any(key.lower() == "host" for key in req_headers):
            req_headers["Host"] = _host_header(validated)
    else:
        target_url = validated.url
    return target_url, req_headers, extensions


def _evaluate_http_response(
    channel: NotificationChannelRuntime,
    status_code: int,
    headers: Mapping[str, str],
    body: bytes,
    delivered_at: datetime,
) -> DeliveryOutcome:
    secrets = (channel.secret,)
    supports_query = channel.channel_type == "webhook"
    external_ref = _extract_external_ref(headers, body, secrets=secrets)

    if not 200 <= status_code < 300:
        retryable = status_code in (408, 429) or status_code >= 500
        return DeliveryOutcome(
            delivered=False,
            retryable=retryable,
            state="failed",
            status_code=status_code,
            detail=sanitize_notification_detail(f"目标接口返回 HTTP {status_code}", secrets=secrets),
            external_ref=external_ref,
            supports_query=supports_query,
        )

    if channel.channel_type in {"webhook", "slack"}:
        return DeliveryOutcome(
            delivered=True,
            retryable=False,
            state="delivered",
            status_code=status_code,
            detail=f"通知已送达（HTTP {status_code}）",
            delivered_at=delivered_at,
            external_ref=external_ref,
            supports_query=supports_query,
        )

    if channel.channel_type == "feishu":
        if body.strip():
            try:
                parsed = json.loads(body.decode("utf-8", errors="replace"))
            except ValueError:
                parsed = None
            if isinstance(parsed, dict):
                code = parsed.get("code")
                status_val = parsed.get("StatusCode")
                if (code is not None and code != 0) or (status_val is not None and status_val != 0):
                    raw_msg = str(parsed.get("msg") or parsed.get("StatusMessage") or "接口返回业务错误")
                    msg = sanitize_notification_detail(raw_msg, secrets=secrets, max_len=160)
                    return DeliveryOutcome(
                        delivered=False,
                        retryable=False,
                        state="failed",
                        status_code=status_code,
                        detail=f"飞书返回错误（code={code if code is not None else status_val}）：{msg}",
                        external_ref=external_ref,
                        supports_query=False,
                    )
        return DeliveryOutcome(
            delivered=True,
            retryable=False,
            state="delivered",
            status_code=status_code,
            detail="飞书通知已送达",
            delivered_at=delivered_at,
            external_ref=external_ref,
            supports_query=False,
        )

    # 钉钉与企业微信均要求 2xx 且响应 JSON 中 errcode == 0。
    try:
        parsed = json.loads(body.decode("utf-8", errors="replace"))
    except ValueError:
        return DeliveryOutcome(
            delivered=False,
            retryable=False,
            state="failed",
            status_code=status_code,
            detail="接收方响应不是有效的 JSON 格式",
            external_ref=external_ref,
            supports_query=False,
        )
    if isinstance(parsed, dict) and parsed.get("errcode") == 0:
        return DeliveryOutcome(
            delivered=True,
            retryable=False,
            state="delivered",
            status_code=status_code,
            detail="通知已送达",
            delivered_at=delivered_at,
            external_ref=external_ref,
            supports_query=False,
        )
    errcode = parsed.get("errcode") if isinstance(parsed, dict) else "unknown"
    raw_msg = str(parsed.get("errmsg") or "返回非零错误码") if isinstance(parsed, dict) else "响应格式异常"
    errmsg = sanitize_notification_detail(raw_msg, secrets=secrets, max_len=160)
    return DeliveryOutcome(
        delivered=False,
        retryable=False,
        state="failed",
        status_code=status_code,
        detail=f"接收方返回错误（errcode={errcode}）：{errmsg}",
        external_ref=external_ref,
        supports_query=False,
    )


def _evaluate_query_response(
    channel: NotificationChannelRuntime,
    status_code: int,
    headers: Mapping[str, str],
    body: bytes,
    *,
    fallback_ref: str | None,
) -> DeliveryQueryOutcome:
    secrets = (channel.secret,)
    external_ref = _extract_external_ref(headers, body, secrets=secrets) or fallback_ref

    if status_code in (405, 501):
        return DeliveryQueryOutcome(
            state="unsupported",
            status_code=status_code,
            detail=f"channel_query_unsupported: 接收端不支持状态回查（HTTP {status_code}）",
            external_ref=external_ref,
        )
    if status_code == 404:
        return DeliveryQueryOutcome(
            state="not_found",
            status_code=404,
            detail="回查确认接收端未收到该通知（HTTP 404）",
            external_ref=external_ref,
        )
    if 200 <= status_code < 300:
        try:
            parsed = json.loads(body.decode("utf-8", errors="replace")) if body.strip() else None
        except ValueError:
            parsed = None
        if isinstance(parsed, dict):
            raw_status = str(parsed.get("status") or "").strip().lower()
            raw_delivered = parsed.get("delivered")
            if raw_status == "delivered" or raw_delivered is True:
                return DeliveryQueryOutcome(
                    state="delivered",
                    status_code=status_code,
                    detail="回查确认接收端已收到该通知",
                    external_ref=external_ref,
                )
            if raw_status in {"not_found", "missing", "absent"} or raw_delivered is False:
                return DeliveryQueryOutcome(
                    state="not_found",
                    status_code=status_code,
                    detail="回查确认接收端未收到该通知",
                    external_ref=external_ref,
                )
        return DeliveryQueryOutcome(
            state="unknown",
            status_code=status_code,
            detail="回查响应未能明确送达状态",
            external_ref=external_ref,
        )

    return DeliveryQueryOutcome(
        state="unknown",
        status_code=status_code,
        detail=f"回查接口返回 HTTP {status_code}，无法确认送达状态",
        external_ref=external_ref,
    )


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


def _perform_http_request(
    method: str,
    target_url: str,
    headers: dict[str, str],
    extensions: dict[str, object],
    *,
    content: bytes | None,
    timeout_seconds: int,
    transport: HttpTransport,
) -> tuple[int, dict[str, str], bytes]:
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


def _send_http(
    channel: NotificationChannelRuntime,
    message: NotificationMessage,
    *,
    transport: HttpTransport = None,
) -> DeliveryOutcome:
    now = datetime.now(UTC)
    supports_query = channel.channel_type == "webhook"
    secrets = (channel.secret,)
    try:
        url, headers, raw_body = _build_http_request(channel, message, now)
        target_url, req_headers, extensions = _prepare_pinned_request(
            url,
            headers,
            allow_private_network=channel.allow_private_network,
            transport=transport,
        )
    except UrlSafetyError as error:
        return DeliveryOutcome(
            delivered=False,
            retryable=(error.code == "url_dns_resolution_failed"),
            state="failed",
            status_code=None,
            detail=sanitize_notification_detail(f"目标地址校验未通过：{error.message}", secrets=secrets),
            supports_query=supports_query,
        )

    try:
        status_code, resp_headers, body = _perform_http_request(
            "POST",
            target_url,
            req_headers,
            extensions,
            content=raw_body,
            timeout_seconds=channel.timeout_seconds,
            transport=transport,
        )
        return _evaluate_http_response(channel, status_code, resp_headers, body, datetime.now(UTC))
    except (TimeoutError, httpx.TimeoutException):
        return DeliveryOutcome(
            delivered=False,
            retryable=False,
            state="unknown",
            status_code=None,
            detail="http_timeout_status_unknown: 通知请求超时，无法确认对端是否已接收",
            supports_query=supports_query,
        )
    except (httpx.ConnectError, ConnectionRefusedError, socket.gaierror):
        return DeliveryOutcome(
            delivered=False,
            retryable=True,
            state="failed",
            status_code=None,
            detail="无法连接到目标通知服务，请求未送达对端",
            supports_query=supports_query,
        )
    except (httpx.RemoteProtocolError, httpx.ReadError, httpx.WriteError, httpx.CloseError):
        return DeliveryOutcome(
            delivered=False,
            retryable=False,
            state="unknown",
            status_code=None,
            detail="response_lost_status_unknown: 通知连接中断或响应丢失，无法确认对端是否已接收",
            supports_query=supports_query,
        )
    except (httpx.NetworkError, OSError):
        return DeliveryOutcome(
            delivered=False,
            retryable=False,
            state="unknown",
            status_code=None,
            detail="response_lost_status_unknown: 通知传输出现网络异常，无法确认对端是否已接收",
            supports_query=supports_query,
        )
    except httpx.HTTPError:
        return DeliveryOutcome(
            delivered=False,
            retryable=False,
            state="unknown",
            status_code=None,
            detail="http_transport_error_status_unknown: HTTP 请求传输异常，无法确认对端是否已接收",
            supports_query=supports_query,
        )


def _send_smtp(channel: NotificationChannelRuntime, message: NotificationMessage) -> DeliveryOutcome:
    secrets = (channel.secret,)
    if not channel.smtp_host or channel.smtp_port is None or not channel.smtp_from or not channel.smtp_to:
        return DeliveryOutcome(
            delivered=False,
            retryable=False,
            state="failed",
            status_code=None,
            detail="SMTP 渠道配置不完整",
            supports_query=False,
        )
    try:
        host, port, resolved = validate_smtp_target(
            channel.smtp_host,
            channel.smtp_port,
            allow_private_network=channel.allow_private_network,
            resolve_dns=True,
        )
    except UrlSafetyError as error:
        return DeliveryOutcome(
            delivered=False,
            retryable=(error.code == "url_dns_resolution_failed"),
            state="failed",
            status_code=None,
            detail=sanitize_notification_detail(f"SMTP 地址校验未通过：{error.message}", secrets=secrets),
            supports_query=False,
        )

    now = datetime.now(UTC)
    email_msg = EmailMessage()
    email_msg["Subject"] = _format_title(message)
    email_msg["From"] = channel.smtp_from
    email_msg["To"] = ", ".join(channel.smtp_to)
    email_msg["Date"] = format_datetime(now)
    message_id_ref = f"<{message.notification_id}@cloudhelm.local>"
    email_msg["Message-ID"] = message_id_ref
    email_msg.set_content("\n".join(_format_plain_lines(message, secrets=secrets)), subtype="plain", charset="utf-8")

    # 优先使用已通过安全校验的主机名（保持 TLS 证书域名核验正常）；字面量 IP 直接连接。
    connect_host = host if resolved else host
    tls_context = ssl.create_default_context()
    sending_data = False
    try:
        if channel.smtp_use_tls and port == 465:
            client_ctx = smtplib.SMTP_SSL(connect_host, port, timeout=channel.timeout_seconds, context=tls_context)
        else:
            client_ctx = smtplib.SMTP(connect_host, port, timeout=channel.timeout_seconds)
        with client_ctx as server:
            server.ehlo()
            if channel.smtp_use_tls and port != 465:
                server.starttls(context=tls_context)
                server.ehlo()
            if channel.smtp_username and channel.secret:
                server.login(channel.smtp_username, channel.secret)
            sending_data = True
            server.send_message(email_msg, from_addr=channel.smtp_from, to_addrs=list(channel.smtp_to))
        return DeliveryOutcome(
            delivered=True,
            retryable=False,
            state="delivered",
            status_code=250,
            detail="邮件通知已送达",
            delivered_at=datetime.now(UTC),
            external_ref=message_id_ref,
            supports_query=False,
        )
    except smtplib.SMTPAuthenticationError:
        return DeliveryOutcome(
            delivered=False,
            retryable=False,
            state="failed",
            status_code=535,
            detail="SMTP 账号认证失败",
            supports_query=False,
        )
    except smtplib.SMTPServerDisconnected:
        return DeliveryOutcome(
            delivered=False,
            retryable=False,
            state="unknown",
            status_code=None,
            detail="response_lost_status_unknown: SMTP 连接意外断开，无法确认邮件是否已投递",
            supports_query=False,
        )
    except smtplib.SMTPResponseException as error:
        code = error.smtp_code if isinstance(error.smtp_code, int) else None
        retryable = bool(code is not None and 400 <= code < 500)
        return DeliveryOutcome(
            delivered=False,
            retryable=retryable,
            state="failed",
            status_code=code,
            detail=f"SMTP 服务器拒绝投递（状态码 {code}）",
            supports_query=False,
        )
    except (TimeoutError, socket.timeout):
        return DeliveryOutcome(
            delivered=False,
            retryable=False,
            state="unknown",
            status_code=None,
            detail="http_timeout_status_unknown: SMTP 投递超时，无法确认邮件是否已送达",
            supports_query=False,
        )
    except (ConnectionRefusedError, socket.gaierror):
        return DeliveryOutcome(
            delivered=False,
            retryable=True,
            state="failed",
            status_code=None,
            detail="无法连接到 SMTP 服务器，邮件未发送",
            supports_query=False,
        )
    except (smtplib.SMTPException, OSError):
        if sending_data:
            return DeliveryOutcome(
                delivered=False,
                retryable=False,
                state="unknown",
                status_code=None,
                detail="response_lost_status_unknown: SMTP 发送邮件数据期间异常，无法确认是否已投递",
                supports_query=False,
            )
        return DeliveryOutcome(
            delivered=False,
            retryable=True,
            state="failed",
            status_code=None,
            detail="连接 SMTP 服务器失败，邮件未发送",
            supports_query=False,
        )


def deliver_notification(
    channel: NotificationChannelRuntime,
    message: NotificationMessage,
    *,
    transport: HttpTransport = None,
) -> DeliveryOutcome:
    """按渠道类型执行一次真实告警通知投递，返回送达状态、结果归类与脱敏中文说明。"""
    if channel.channel_type == "email_smtp":
        return _send_smtp(channel, message)
    return _send_http(channel, message, transport=transport)


def query_notification_delivery(
    channel: NotificationChannelRuntime,
    *,
    notification_id: str,
    external_ref: str | None = None,
    transport: HttpTransport = None,
) -> DeliveryQueryOutcome:
    """事务外按原 notification_id 回查通知送达状态；非 webhook 渠道直接返回不支持。"""
    if channel.channel_type != "webhook":
        return DeliveryQueryOutcome(
            state="unsupported",
            status_code=None,
            detail="channel_query_unsupported",
            external_ref=external_ref,
        )
    secrets = (channel.secret,)
    try:
        url, headers = _build_query_request(
            channel,
            notification_id=notification_id,
            external_ref=external_ref,
        )
        target_url, req_headers, extensions = _prepare_pinned_request(
            url,
            headers,
            allow_private_network=channel.allow_private_network,
            transport=transport,
        )
    except UrlSafetyError as error:
        return DeliveryQueryOutcome(
            state="unknown",
            status_code=None,
            detail=sanitize_notification_detail(f"回查地址校验未通过：{error.message}", secrets=secrets),
            external_ref=external_ref,
        )

    try:
        status_code, resp_headers, body = _perform_http_request(
            "GET",
            target_url,
            req_headers,
            extensions,
            content=None,
            timeout_seconds=channel.timeout_seconds,
            transport=transport,
        )
        return _evaluate_query_response(
            channel,
            status_code,
            resp_headers,
            body,
            fallback_ref=external_ref,
        )
    except (TimeoutError, httpx.TimeoutException):
        return DeliveryQueryOutcome(
            state="unknown",
            status_code=None,
            detail="http_timeout_status_unknown: 回查送达状态超时",
            external_ref=external_ref,
        )
    except (httpx.HTTPError, OSError):
        return DeliveryQueryOutcome(
            state="unknown",
            status_code=None,
            detail="response_lost_status_unknown: 回查送达状态时网络异常",
            external_ref=external_ref,
        )
