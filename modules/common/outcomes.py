"""后台推进结果纯数据类与去重键生成工具。"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
from typing import Literal

AutopilotOutcomeState = Literal["waiting_user", "waiting_external", "ready", "failed", "completed"]

_MAX_DEDUPE_KEY_LENGTH = 160


@dataclass(frozen=True, slots=True)
class AutopilotOutcome:
    state: AutopilotOutcomeState
    reason_code: str


def make_bounded_dedupe_key(prefix: str, *parts: str) -> str:
    """生成不超过 160 字符的确定性去重键，过长时保留前缀与首段并附内容摘要。"""
    raw = "-".join((prefix, *(str(part) for part in parts if part)))
    if len(raw) <= _MAX_DEDUPE_KEY_LENGTH:
        return raw
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]
    if parts and len(prefix) + len(parts[0]) + 34 <= _MAX_DEDUPE_KEY_LENGTH:
        return f"{prefix}-{parts[0]}-{digest}"
    return f"{prefix}-{digest}"[:_MAX_DEDUPE_KEY_LENGTH]
