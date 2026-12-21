"""Hub 和独立监测共用的本机 HTTPS 通知渠道。"""

import asyncio
import json
import os
import re
import ssl
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

import httpx
from pydantic import Field

from packages.contracts.p0.decision_common import Contract, Identifier
from packages.contracts.p0.engineering_contracts import UtcTimestamp

_URL = "https://127.0.0.1:58093/notifications"
_CA_FILE = "CLOUDHELM_WEBHOOK_CA_FILE"
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,159}")
_MAX_BYTES = 2048


class _Delivery(Contract):
    notification_id: Identifier
    status: Literal["received"]
    received_at: UtcTimestamp
    request_count: int = Field(gt=0)


def webhook_configured() -> bool:
    path = os.environ.get(_CA_FILE)
    return bool(path and Path(path).is_file())


def deliver(notification_id: str, *, project_id: str, environment_id: str, incident_id: str,
            recipient_id: str, severity: str, change: str) -> datetime | Literal["unknown"]:
    ids = dict(notification_id=notification_id, project_id=project_id, environment_id=environment_id,
               incident_id=incident_id, recipient_id=recipient_id)
    if (not all(_ID.fullmatch(value) for value in ids.values())
            or severity not in ("warning", "critical")
            or change not in ("opened", "escalated", "resolved", "closed")):
        return "unknown"
    payload = dict(ids, schema_revision="p5-drill-notification-r1", severity=severity, change=change)
    return asyncio.run(_request(notification_id, payload))


def lookup(notification_id: str) -> datetime | Literal["missing", "unknown"]:
    if not _ID.fullmatch(notification_id):
        return "unknown"
    return asyncio.run(_request(notification_id))


async def _request(notification_id: str, payload: dict | None = None):
    ca = os.environ.get(_CA_FILE)
    if not ca:
        return "unknown"
    method, url = ("POST", _URL) if payload else ("GET", f"{_URL}/{notification_id}")
    try:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.load_verify_locations(cafile=ca)
        async with (
            asyncio.timeout(3),
            httpx.AsyncClient(verify=context, trust_env=False, follow_redirects=False, timeout=None) as client,
            client.stream(method, url, json=payload, headers={"Accept-Encoding": "identity"}) as response,
        ):
            if response.status_code not in ((200, 201) if payload else (200, 404)):
                return "unknown"
            body = bytearray()
            async for block in response.aiter_raw():
                if len(body) + len(block) > _MAX_BYTES:
                    return "unknown"
                body.extend(block)
        # 只有查询接口明确说没收到时才允许重发，不能把路由错误也当成未送达。
        if response.status_code == 404:
            return "missing" if json.loads(body) == {"detail": "未收到这条通知"} else "unknown"
        record = _Delivery.model_validate_json(body, strict=True)
        if record.notification_id == notification_id and record.received_at <= datetime.now(UTC):
            return record.received_at
    except (OSError, httpx.HTTPError, ValueError, RecursionError):
        return "unknown"
    return "unknown"
