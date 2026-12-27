"""可配置多渠道告警通知投递与送达回查主入口。"""

from __future__ import annotations

from datetime import UTC, datetime
import smtplib
import socket
import ssl

import httpx

from modules.operations.webhook_channels import (
    DeliveryOutcome,
    DeliveryQueryOutcome,
    DeliveryQueryState,
    DeliveryState,
    NotificationChannelRuntime,
    NotificationMessage,
    build_smtp_email_message,
    channel_runtime_from_row,
    channel_view_from_row,
    channels_configured,
    evaluate_http_response,
    evaluate_query_response,
    sanitize_notification_detail,
)
from modules.operations.webhook_transport import (
    NOTIFICATION_SECRET_KEY_ENVS,
    HttpTransport,
    build_signed_http_request,
    build_signed_query_request,
    decrypt_channel_secret,
    encrypt_channel_secret,
    perform_http_request,
    prepare_pinned_request,
    probe_smtp_connectivity,
    validate_channel_url,
    validate_smtp_target,
)
from modules.common.url_safety import UrlSafetyError

__all__ = [
    "NOTIFICATION_SECRET_KEY_ENVS",
    "DeliveryState",
    "DeliveryQueryState",
    "HttpTransport",
    "NotificationMessage",
    "NotificationChannelRuntime",
    "DeliveryOutcome",
    "DeliveryQueryOutcome",
    "sanitize_notification_detail",
    "encrypt_channel_secret",
    "decrypt_channel_secret",
    "validate_channel_url",
    "validate_smtp_target",
    "probe_smtp_connectivity",
    "channel_view_from_row",
    "channel_runtime_from_row",
    "channels_configured",
    "deliver_notification",
    "query_notification_delivery",
]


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
        url, headers, raw_body = build_signed_http_request(channel, message, now)
        target_url, req_headers, extensions = prepare_pinned_request(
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
        status_code, resp_headers, body = perform_http_request(
            "POST",
            target_url,
            req_headers,
            extensions,
            content=raw_body,
            timeout_seconds=channel.timeout_seconds,
            transport=transport,
        )
        return evaluate_http_response(channel, status_code, resp_headers, body, datetime.now(UTC))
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


def _map_smtp_error(error: Exception, *, sending_data: bool) -> DeliveryOutcome:
    if isinstance(error, smtplib.SMTPAuthenticationError):
        return DeliveryOutcome(
            delivered=False,
            retryable=False,
            state="failed",
            status_code=535,
            detail="SMTP 账号认证失败",
            supports_query=False,
        )
    if isinstance(error, smtplib.SMTPServerDisconnected):
        return DeliveryOutcome(
            delivered=False,
            retryable=False,
            state="unknown",
            status_code=None,
            detail="response_lost_status_unknown: SMTP 连接意外断开，无法确认邮件是否已投递",
            supports_query=False,
        )
    if isinstance(error, smtplib.SMTPResponseException):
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
    if isinstance(error, (TimeoutError, socket.timeout)):
        return DeliveryOutcome(
            delivered=False,
            retryable=False,
            state="unknown",
            status_code=None,
            detail="http_timeout_status_unknown: SMTP 投递超时，无法确认邮件是否已送达",
            supports_query=False,
        )
    if isinstance(error, (ConnectionRefusedError, socket.gaierror)):
        return DeliveryOutcome(
            delivered=False,
            retryable=True,
            state="failed",
            status_code=None,
            detail="无法连接到 SMTP 服务器，邮件未发送",
            supports_query=False,
        )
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

    email_msg, message_id_ref = build_smtp_email_message(channel, message, datetime.now(UTC))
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
    except (
        smtplib.SMTPAuthenticationError,
        smtplib.SMTPServerDisconnected,
        smtplib.SMTPResponseException,
        TimeoutError,
        socket.timeout,
        ConnectionRefusedError,
        socket.gaierror,
        smtplib.SMTPException,
        OSError,
    ) as error:
        return _map_smtp_error(error, sending_data=sending_data)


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
        url, headers = build_signed_query_request(
            channel,
            notification_id=notification_id,
            external_ref=external_ref,
        )
        target_url, req_headers, extensions = prepare_pinned_request(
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
        status_code, resp_headers, body = perform_http_request(
            "GET",
            target_url,
            req_headers,
            extensions,
            content=None,
            timeout_seconds=channel.timeout_seconds,
            transport=transport,
        )
        return evaluate_query_response(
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
