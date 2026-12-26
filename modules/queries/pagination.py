"""分页游标编解码、排序边界过滤与模糊搜索转义工具。"""

from __future__ import annotations

import base64
from datetime import UTC, datetime
import json
import re
from typing import Any

from sqlalchemy import tuple_

from modules.collaboration.errors import TaskBoundaryError

_CURSOR_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{1,180}$")
_CURSOR_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,159}$")


def to_utc(value: datetime | str | None) -> datetime | None:
    """将数据库或字符串时间戳规范化为 UTC 时区对象。"""
    if value is None:
        return None
    if isinstance(value, str):
        raw = value.strip()
        if not raw:
            return None
        if raw.endswith("Z"):
            raw = raw[:-1] + "+00:00"
        try:
            parsed = datetime.fromisoformat(raw)
        except ValueError:
            return None
    else:
        parsed = value
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def encode_cursor(ts: datetime, obj_id: str) -> str:
    """将排序时间戳与主键编码为稳定游标，供降序无漏项翻页使用。"""
    if not isinstance(obj_id, str) or not _CURSOR_ID_RE.fullmatch(obj_id):
        raise TaskBoundaryError("invalid_cursor", status_code=400)
    normalized = to_utc(ts)
    if normalized is None:
        raise TaskBoundaryError("invalid_cursor", status_code=400)
    payload = json.dumps([normalized.isoformat(), obj_id], separators=(",", ":")).encode("utf-8")
    token = base64.urlsafe_b64encode(payload).rstrip(b"=").decode("ascii")
    if not _CURSOR_TOKEN_RE.fullmatch(token):
        raise TaskBoundaryError("invalid_cursor", status_code=400)
    return token


def decode_cursor(token: str) -> tuple[datetime, str]:
    """校验并解码游标；任何格式、编码或字段异常均返回 400 invalid_cursor。"""
    if not isinstance(token, str) or not _CURSOR_TOKEN_RE.fullmatch(token):
        raise TaskBoundaryError("invalid_cursor", status_code=400)
    remainder = len(token) % 4
    if remainder == 1:
        raise TaskBoundaryError("invalid_cursor", status_code=400)
    padded = token + ("=" * ((4 - remainder) % 4))
    try:
        raw = base64.urlsafe_b64decode(padded.encode("ascii"))
        if base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii") != token:
            raise ValueError
        decoded = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise TaskBoundaryError("invalid_cursor", status_code=400) from None
    if not isinstance(decoded, list) or len(decoded) != 2:
        raise TaskBoundaryError("invalid_cursor", status_code=400)
    ts_iso, obj_id = decoded
    if not isinstance(ts_iso, str) or not isinstance(obj_id, str) or not _CURSOR_ID_RE.fullmatch(obj_id):
        raise TaskBoundaryError("invalid_cursor", status_code=400)
    raw_ts = ts_iso.strip()
    if raw_ts.endswith("Z"):
        raw_ts = raw_ts[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(raw_ts)
    except ValueError:
        raise TaskBoundaryError("invalid_cursor", status_code=400) from None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise TaskBoundaryError("invalid_cursor", status_code=400)
    return parsed.astimezone(UTC), obj_id


def desc_cursor_filter(ts_col: Any, id_col: Any, cursor: tuple[datetime, str]):
    """生成 PostgreSQL 行值元组比较条件，匹配 (ts_col DESC, id_col DESC) 复合索引。"""
    return tuple_(ts_col, id_col) < cursor


def validate_page_limit(limit: int, *, min_limit: int = 1, max_limit: int = 100) -> int:
    if type(limit) is not int or not min_limit <= limit <= max_limit:
        raise TaskBoundaryError("page_limit_invalid", status_code=422)
    return limit


def escape_like(keyword: str) -> str:
    """转义 SQL LIKE 通配符，防止用户输入中的 %、_ 或反斜杠影响匹配。"""
    return keyword.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
