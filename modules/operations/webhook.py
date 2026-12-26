"""可配置多渠道告警通知适配器（Webhook / Slack / 飞书 / 钉钉 / 企业微信 / SMTP 邮件）与加密密钥工具。"""

from __future__ import annotations

import asyncio
import base64
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.message import EmailMessage
from email.utils import format_datetime
import hashlib
import hmac
import ipaddress
import json
import os
import smtplib
import socket
import ssl
from typing import Literal
from urllib.parse import quote_plus, urlsplit, urlunsplit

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
_FORBIDDEN_SMTP_HOSTS = frozenset({
    "metadata.google.internal",
    "metadata.goog",
    "metadata.azure.internal",
    "instance-data",
})

_CHANGE_LABEL = {
    "opened": "新故障告警",
    "escalated": "故障升级告警",
    "resolved": "故障已恢复",
    "closed": "故障已关闭",
}
_SEVERITY_LABEL = {
    "critical": "严重",
    "warning": "警告",
}


@dataclass(frozen=True, slots=True)
class NotificationMessage:
    notification_id: str
    project_id: str
    binding_id: str
    environment_id: str
    incident_id: str
    recipient_id: str
    severity: Literal["critical", "warning"]
    change: Literal["opened", "escalated", "resolved", "closed"]
    impact: str
    source: str
    reason: str
    affected_services: tuple[str, ...] = ()
    is_test: bool = False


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
    status_code: int | None
    detail: str
    delivered_at: datetime | None = None
    retryable: bool = False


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


def _format_plain_lines(message: NotificationMessage) -> list[str]:
    services = "、".join(message.affected_services) if message.affected_services else "无"
    return [
        f"环境：{message.environment_id}",
        f"状态：{_CHANGE_LABEL.get(message.change, message.change)}",
        f"严重级别：{_SEVERITY_LABEL.get(message.severity, message.severity)}",
        f"来源与原因：{message.source} / {message.reason}",
        f"受影响服务：{services}",
        f"影响说明：{message.impact}",
        f"接收人：{message.recipient_id}",
        f"故障编号：{message.incident_id}",
    ]


def _format_markdown(message: NotificationMessage) -> str:
    title = _format_title(message)
    lines = [f"### {title}"]
    for item in _format_plain_lines(message):
        lines.append(f"- {item}")
    return "\n".join(lines)


def _append_query_params(url: str, extra: str) -> str:
    parts = urlsplit(url)
    query = f"{parts.query}&{extra}" if parts.query else extra
    return urlunsplit((parts.scheme, parts.netloc, parts.path, query, ""))


def _build_http_request(
    channel: NotificationChannelRuntime,
    message: NotificationMessage,
    now: datetime,
) -> tuple[str, dict[str, str], bytes]:
    if not channel.target_url:
        raise UrlSafetyError("url_invalid", "渠道未配置目标地址。")
    url = channel.target_url
    headers: dict[str, str] = {
        "Content-Type": "application/json; charset=utf-8",
        "Accept-Encoding": "identity",
        "Idempotency-Key": message.notification_id,
        "X-CloudHelm-Delivery-Id": message.notification_id,
    }
    title = _format_title(message)
    plain_text = title + "\n" + "\n".join(_format_plain_lines(message))
    markdown_text = _format_markdown(message)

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
            "impact": message.impact,
            "affected_services": list(message.affected_services),
            "is_test": message.is_test,
            "sent_at": now.isoformat(),
        }
    elif channel.channel_type == "slack":
        payload = {
            "text": plain_text,
            "blocks": [
                {"type": "header", "text": {"type": "plain_text", "text": title[:150]}},
                {"type": "section", "text": {"type": "mrkdwn", "text": "\n".join(_format_plain_lines(message))}},
            ],
        }
    elif channel.channel_type == "feishu":
        color = "green" if message.change in {"resolved", "closed"} else (
            "red" if message.severity == "critical" else "orange"
        )
        payload = {
            "msg_type": "interactive",
            "card": {
                "header": {
                    "title": {"tag": "plain_text", "content": title},
                    "template": color,
                },
                "elements": [
                    {"tag": "markdown", "content": "\n".join(_format_plain_lines(message))},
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
    if channel.auth_header_name and channel.secret:
        headers[channel.auth_header_name] = channel.secret
    if channel.signing_mode == "hmac_sha256" and channel.secret:
        signature = hmac.new(channel.secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
        headers["X-CloudHelm-Signature-256"] = f"sha256={signature}"
    return url, headers, raw_body


def _evaluate_http_response(
    channel_type: NotificationChannelType,
    status_code: int,
    body: bytes,
    delivered_at: datetime,
) -> DeliveryOutcome:
    if not 200 <= status_code < 300:
        retryable = status_code == 429 or status_code >= 500
        return DeliveryOutcome(
            delivered=False,
            status_code=status_code,
            detail=f"目标接口返回 HTTP {status_code}",
            retryable=retryable,
        )

    if channel_type in {"webhook", "slack"}:
        return DeliveryOutcome(
            delivered=True,
            status_code=status_code,
            detail=f"通知已送达（HTTP {status_code}）",
            delivered_at=delivered_at,
        )

    if channel_type == "feishu":
        if body.strip():
            try:
                parsed = json.loads(body.decode("utf-8", errors="replace"))
            except ValueError:
                parsed = None
            if isinstance(parsed, dict):
                code = parsed.get("code")
                status_val = parsed.get("StatusCode")
                if (code is not None and code != 0) or (status_val is not None and status_val != 0):
                    msg = str(parsed.get("msg") or parsed.get("StatusMessage") or "接口返回业务错误")[:160]
                    return DeliveryOutcome(
                        delivered=False,
                        status_code=status_code,
                        detail=f"飞书返回错误（code={code if code is not None else status_val}）：{msg}",
                        retryable=False,
                    )
        return DeliveryOutcome(
            delivered=True,
            status_code=status_code,
            detail="飞书通知已送达",
            delivered_at=delivered_at,
        )

    # 钉钉与企业微信均要求 2xx 且响应 JSON 中 errcode == 0。
    try:
        parsed = json.loads(body.decode("utf-8", errors="replace"))
    except ValueError:
        return DeliveryOutcome(
            delivered=False,
            status_code=status_code,
            detail="接收方响应不是有效的 JSON 格式",
            retryable=False,
        )
    if isinstance(parsed, dict) and parsed.get("errcode") == 0:
        return DeliveryOutcome(
            delivered=True,
            status_code=status_code,
            detail="通知已送达",
            delivered_at=delivered_at,
        )
    errcode = parsed.get("errcode") if isinstance(parsed, dict) else "unknown"
    errmsg = str(parsed.get("errmsg") or "返回非零错误码")[:160] if isinstance(parsed, dict) else "响应格式异常"
    return DeliveryOutcome(
        delivered=False,
        status_code=status_code,
        detail=f"接收方返回错误（errcode={errcode}）：{errmsg}",
        retryable=False,
    )


async def _send_http(channel: NotificationChannelRuntime, message: NotificationMessage) -> DeliveryOutcome:
    now = datetime.now(UTC)
    try:
        url, headers, raw_body = _build_http_request(channel, message, now)
        validated = validate_channel_url(
            url,
            allow_private_network=channel.allow_private_network,
            resolve_dns=True,
        )
    except UrlSafetyError as error:
        return DeliveryOutcome(
            delivered=False,
            status_code=None,
            detail=f"目标地址校验未通过：{error.message}",
            retryable=error.code == "url_dns_resolution_failed",
        )

    extensions: dict[str, object] = {}
    if validated.resolved_ips:
        target_url, extensions = _pinned_request_target(validated)
        if not any(key.lower() == "host" for key in headers):
            headers["Host"] = _host_header(validated)
    else:
        target_url = validated.url

    try:
        async with (
            asyncio.timeout(channel.timeout_seconds),
            httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=None) as client,
            client.stream("POST", target_url, content=raw_body, headers=headers, extensions=extensions) as response,
        ):
            status_code = response.status_code
            body = bytearray()
            async for chunk in response.aiter_raw():
                if len(body) >= _MAX_RESPONSE_BYTES:
                    break
                remaining = _MAX_RESPONSE_BYTES - len(body)
                body.extend(chunk[:remaining])
        return _evaluate_http_response(channel.channel_type, status_code, bytes(body), datetime.now(UTC))
    except (TimeoutError, httpx.TimeoutException):
        return DeliveryOutcome(delivered=False, status_code=None, detail="请求超时", retryable=True)
    except (OSError, httpx.NetworkError):
        return DeliveryOutcome(delivered=False, status_code=None, detail="网络连接失败", retryable=True)
    except httpx.HTTPError:
        return DeliveryOutcome(delivered=False, status_code=None, detail="HTTP 请求异常", retryable=True)


def _send_smtp(channel: NotificationChannelRuntime, message: NotificationMessage) -> DeliveryOutcome:
    if not channel.smtp_host or channel.smtp_port is None or not channel.smtp_from or not channel.smtp_to:
        return DeliveryOutcome(delivered=False, status_code=None, detail="SMTP 渠道配置不完整", retryable=False)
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
            status_code=None,
            detail=f"SMTP 地址校验未通过：{error.message}",
            retryable=error.code == "url_dns_resolution_failed",
        )

    now = datetime.now(UTC)
    email_msg = EmailMessage()
    email_msg["Subject"] = _format_title(message)
    email_msg["From"] = channel.smtp_from
    email_msg["To"] = ", ".join(channel.smtp_to)
    email_msg["Date"] = format_datetime(now)
    email_msg["Message-ID"] = f"<{message.notification_id}@cloudhelm.local>"
    email_msg.set_content("\n".join(_format_plain_lines(message)), subtype="plain", charset="utf-8")

    # 优先使用已通过安全校验的主机名（保持 TLS 证书域名核验正常）；字面量 IP 直接连接。
    connect_host = host if resolved else host
    tls_context = ssl.create_default_context()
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
            server.send_message(email_msg, from_addr=channel.smtp_from, to_addrs=list(channel.smtp_to))
        return DeliveryOutcome(
            delivered=True,
            status_code=250,
            detail="邮件通知已送达",
            delivered_at=datetime.now(UTC),
        )
    except smtplib.SMTPAuthenticationError:
        return DeliveryOutcome(delivered=False, status_code=535, detail="SMTP 账号认证失败", retryable=False)
    except smtplib.SMTPResponseException as error:
        code = error.smtp_code if isinstance(error.smtp_code, int) else None
        retryable = bool(code is not None and 400 <= code < 500)
        return DeliveryOutcome(
            delivered=False,
            status_code=code,
            detail=f"SMTP 服务器拒绝投递（状态码 {code}）",
            retryable=retryable,
        )
    except (TimeoutError, socket.timeout):
        return DeliveryOutcome(delivered=False, status_code=None, detail="连接 SMTP 服务器超时", retryable=True)
    except (smtplib.SMTPException, OSError):
        return DeliveryOutcome(delivered=False, status_code=None, detail="连接 SMTP 服务器失败", retryable=True)


def deliver_notification(channel: NotificationChannelRuntime, message: NotificationMessage) -> DeliveryOutcome:
    """按渠道类型执行一次真实告警通知投递，返回送达状态与中文说明。"""
    if channel.channel_type == "email_smtp":
        return _send_smtp(channel, message)
    return asyncio.run(_send_http(channel, message))
