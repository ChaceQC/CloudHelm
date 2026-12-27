"""通知渠道的数据模型、消息脱敏、各渠道报文适配与响应解析。"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from email.message import EmailMessage
from email.utils import format_datetime
import json
import re
from typing import Literal
from urllib.parse import quote, quote_plus

from sqlalchemy import or_, select

from modules.operations.tables import notification_channels
from modules.common.url_safety import UrlSafetyError, sanitize_url_for_display
from packages.contracts.operations.incidents import (
    NotificationChange,
    NotificationChannelType,
    NotificationChannelView,
    NotificationSigningMode,
)

_MAX_DETAIL_LENGTH = 512
_MAX_EXTERNAL_REF_LENGTH = 256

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
            safe_ref = sanitize_external_ref(self.external_ref)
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
            safe_ref = sanitize_external_ref(self.external_ref)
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


def sanitize_external_ref(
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


def extract_external_ref(
    headers: Mapping[str, str] | None,
    body: bytes,
    *,
    secrets: tuple[str | None, ...] = (),
) -> str | None:
    if headers:
        lowered = {str(key).lower(): val for key, val in headers.items()}
        for header_name in ("x-cloudhelm-receipt-id", "x-request-id"):
            ref = sanitize_external_ref(lowered.get(header_name), secrets=secrets)
            if ref:
                return ref
    parsed = _parse_json_dict(body)
    if parsed is not None:
        for key in ("receipt_id", "delivery_id", "message_id"):
            ref = sanitize_external_ref(parsed.get(key), secrets=secrets)
            if ref:
                return ref
    return None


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


def format_notification_title(message: NotificationMessage) -> str:
    prefix = "【测试通知】" if message.is_test else ""
    severity = _SEVERITY_LABEL.get(message.severity, message.severity)
    change = _CHANGE_LABEL.get(message.change, message.change)
    return f"{prefix}[{severity}] {change} - 环境 {message.environment_id}"


def format_notification_lines(
    message: NotificationMessage,
    *,
    secrets: tuple[str | None, ...] = (),
) -> list[str]:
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
    title = format_notification_title(message)
    lines = [f"### {title}"]
    for item in format_notification_lines(message, secrets=secrets):
        lines.append(f"- {item}")
    return "\n".join(lines)


def _build_webhook_payload(
    message: NotificationMessage,
    now: datetime,
    *,
    secrets: tuple[str | None, ...],
) -> dict[str, object]:
    safe_detail = sanitize_notification_detail(message.detail, secrets=secrets) or None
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
    return payload


def _build_feishu_payload(
    message: NotificationMessage,
    title: str,
    plain_lines: list[str],
) -> dict[str, object]:
    color = (
        "green"
        if message.change in {"resolved", "closed"}
        else ("orange" if message.change == "remediation_stopped" or message.severity != "critical" else "red")
    )
    return {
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


def build_channel_payload(
    channel: NotificationChannelRuntime,
    message: NotificationMessage,
    now: datetime,
) -> dict[str, object]:
    """按渠道类型构造待发送的 JSON 报文体。"""
    secrets = (channel.secret,)
    title = format_notification_title(message)
    plain_lines = format_notification_lines(message, secrets=secrets)
    plain_text = title + "\n" + "\n".join(plain_lines)
    markdown_text = _format_markdown(message, secrets=secrets)

    if channel.channel_type == "webhook":
        return _build_webhook_payload(message, now, secrets=secrets)
    if channel.channel_type == "slack":
        return {
            "text": plain_text,
            "blocks": [
                {"type": "header", "text": {"type": "plain_text", "text": title[:150]}},
                {"type": "section", "text": {"type": "mrkdwn", "text": "\n".join(plain_lines)}},
            ],
        }
    if channel.channel_type == "feishu":
        return _build_feishu_payload(message, title, plain_lines)
    if channel.channel_type == "dingtalk":
        return {"msgtype": "markdown", "markdown": {"title": title, "text": markdown_text}}
    if channel.channel_type == "wecom":
        return {"msgtype": "markdown", "markdown": {"content": markdown_text}}
    raise UrlSafetyError("url_invalid", f"不支持的 HTTP 通知渠道类型：{channel.channel_type}")


def build_smtp_email_message(
    channel: NotificationChannelRuntime,
    message: NotificationMessage,
    now: datetime,
) -> tuple[EmailMessage, str]:
    """构造纯文本邮件对象及对应的 Message-ID。"""
    email_msg = EmailMessage()
    email_msg["Subject"] = format_notification_title(message)
    email_msg["From"] = channel.smtp_from or ""
    email_msg["To"] = ", ".join(channel.smtp_to)
    email_msg["Date"] = format_datetime(now)
    message_id_ref = f"<{message.notification_id}@cloudhelm.local>"
    email_msg["Message-ID"] = message_id_ref
    email_msg.set_content(
        "\n".join(format_notification_lines(message, secrets=(channel.secret,))),
        subtype="plain",
        charset="utf-8",
    )
    return email_msg, message_id_ref


def _parse_json_dict(body: bytes) -> dict[str, object] | None:
    if not body.strip():
        return None
    try:
        parsed = json.loads(body.decode("utf-8", errors="replace"))
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None


def _evaluate_feishu_response(
    status_code: int,
    body: bytes,
    delivered_at: datetime,
    *,
    external_ref: str | None,
    secrets: tuple[str | None, ...],
) -> DeliveryOutcome:
    parsed = _parse_json_dict(body)
    if parsed is not None:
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


def _evaluate_errcode_response(
    status_code: int,
    body: bytes,
    delivered_at: datetime,
    *,
    external_ref: str | None,
    secrets: tuple[str | None, ...],
) -> DeliveryOutcome:
    """钉钉与企业微信均要求 2xx 且响应 JSON 中 errcode == 0。"""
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


def evaluate_http_response(
    channel: NotificationChannelRuntime,
    status_code: int,
    headers: Mapping[str, str],
    body: bytes,
    delivered_at: datetime,
) -> DeliveryOutcome:
    """按渠道协议判定 HTTP 响应是否送达成功及是否可重试。"""
    secrets = (channel.secret,)
    supports_query = channel.channel_type == "webhook"
    external_ref = extract_external_ref(headers, body, secrets=secrets)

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
        return _evaluate_feishu_response(
            status_code,
            body,
            delivered_at,
            external_ref=external_ref,
            secrets=secrets,
        )

    return _evaluate_errcode_response(
        status_code,
        body,
        delivered_at,
        external_ref=external_ref,
        secrets=secrets,
    )


def evaluate_query_response(
    channel: NotificationChannelRuntime,
    status_code: int,
    headers: Mapping[str, str],
    body: bytes,
    *,
    fallback_ref: str | None,
) -> DeliveryQueryOutcome:
    """解析 webhook 送达回查接口的响应结果。"""
    secrets = (channel.secret,)
    external_ref = extract_external_ref(headers, body, secrets=secrets) or fallback_ref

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
        parsed = _parse_json_dict(body)
        if parsed is not None:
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
