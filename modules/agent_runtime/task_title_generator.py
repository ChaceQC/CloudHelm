"""首条用户消息并发 AI 自动生成任务展示标题（三协议流式解析、安全校验与无覆盖落库）。"""

from __future__ import annotations

import asyncio
import codecs
import json
import os
import re
from typing import Any
from urllib.parse import urlsplit

import httpx
from pydantic import SecretStr
from sqlalchemy.engine import Connection

from database.uow import UnitOfWork, require_transaction
from modules.common.text_safety import safe_context_text
from modules.common.url_safety import UrlSafetyError, validate_outbound_url
from modules.sync.events import append_event
from modules.tasks.store import set_task_display_title_if_unset_in_uow
from packages.contracts.agent.model_configs import ApiProtocol, AuthMode, ModelRequestOptions
from packages.contracts.common.primitives import Contract, Identifier
from packages.contracts.tasks.requests import PublicTitle, TASK_EVENT_SCHEMA
from .anthropic_model import DEFAULT_ANTHROPIC_VERSION, anthropic_messages_url

TASK_TITLE_SYSTEM_PROMPT = (
    "根据用户的首条需求消息，生成一个简短准确的任务标题。"
    "要求：使用与用户输入相同的语言，长度控制在 8 到 24 个字符以内，"
    "直接输出纯标题文本，不要加引号、书名号、序号、前缀、Markdown 符号或解释。"
)
MAX_TITLE_LENGTH = 160
MAX_GOAL_CHARS = 2000
MAX_TITLE_RESPONSE_BYTES = 65_536
_NO_AUTH_PLACEHOLDER = "cloudhelm-no-auth"
_RESERVED_TEST_HOSTS = frozenset({"test", "invalid", "example"})
_RESERVED_TEST_SUFFIXES = (".test", ".invalid", ".example")

_THINK_BLOCK_RE = re.compile(r"<think\b[^>]*>[\s\S]*?</think>", re.IGNORECASE)
_UNCLOSED_THINK_RE = re.compile(r"<think\b[^>]*>[\s\S]*\Z", re.IGNORECASE)
_CLOSING_THINK_RE = re.compile(r"</think>", re.IGNORECASE)
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]")
_FENCE_ONLY_RE = re.compile(r"^(?:`{3,}|~{3,})[A-Za-z0-9_+-]*$")
_RULE_ONLY_RE = re.compile(r"^[-*_]{3,}$")
_PREFIX_PATTERNS = (
    re.compile(r"^(?:任务标题|标题|task\s*title|title)\s*[:：]\s*", re.IGNORECASE),
    re.compile(r"^#{1,6}\s*"),
    re.compile(r"^>+\s*"),
    re.compile(r"^[-*+]\s+(?:\[[ xX]\]\s+)?"),
    re.compile(r"^\d+\.(?!\d)\s*"),
    re.compile(r"^\d+[)）、]\s*"),
)
_PAIRED_WRAPPERS: tuple[tuple[str, str], ...] = (
    ("**", "**"),
    ("__", "__"),
    ("```", "```"),
    ('"', '"'),
    ("'", "'"),
    ("“", "”"),
    ("‘", "’"),
    ("「", "」"),
    ("『", "』"),
    ("《", "》"),
    ("【", "】"),
    ("`", "`"),
)
_NATURAL_BREAK_CHARS = frozenset("。！？.!?;；，,、 \t")


class TaskTitleGeneratedEvent(Contract):
    task_id: Identifier
    title: PublicTitle


def _has_outer_wrapper(text: str, left: str, right: str) -> bool:
    if len(text) < len(left) + len(right):
        return False
    if not (text.startswith(left) and text.endswith(right)):
        return False
    inner = text[len(left) : len(text) - len(right)]
    if left == right:
        return left not in inner
    depth = 0
    for ch in text[:-len(right)]:
        if ch == left:
            depth += 1
        elif ch == right:
            depth -= 1
            if depth == 0:
                return False
    return depth == 1


def _strip_trailing_periods(text: str) -> str:
    cleaned = text.rstrip("。．")
    while cleaned.endswith(".") and not cleaned.endswith(".."):
        cleaned = cleaned[:-1].rstrip()
    return cleaned


def _clean_single_line(raw_line: str) -> str:
    cleaned = _CONTROL_CHARS_RE.sub(" ", raw_line).strip()
    if not cleaned or _FENCE_ONLY_RE.fullmatch(cleaned) or _RULE_ONLY_RE.fullmatch(cleaned):
        return ""
    for _ in range(8):
        before = cleaned
        for pattern in _PREFIX_PATTERNS:
            cleaned = pattern.sub("", cleaned, count=1).strip()
        for left, right in _PAIRED_WRAPPERS:
            if _has_outer_wrapper(cleaned, left, right):
                cleaned = cleaned[len(left) : len(cleaned) - len(right)].strip()
        cleaned = _strip_trailing_periods(cleaned).strip()
        if cleaned == before:
            break
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if _FENCE_ONLY_RE.fullmatch(cleaned) or _RULE_ONLY_RE.fullmatch(cleaned):
        return ""
    return cleaned


def _truncate_title(text: str, max_length: int = MAX_TITLE_LENGTH) -> str:
    if len(text) <= max_length:
        return text
    limit = max_length - 1
    floor = max(1, int(max_length * 0.75))
    for idx in range(limit, floor - 1, -1):
        if text[idx] in _NATURAL_BREAK_CHARS:
            prefix = text[:idx].rstrip(" 。！？.!?;；，,、")
            if prefix:
                return prefix + "…"
    prefix = text[:limit].rstrip()
    return (prefix or text[:limit]) + "…"


def clean_ai_generated_title(raw: str) -> str | None:
    """清洗模型生成的标题文本：剥离思考标签、前缀与成对包裹符号，并限长 160 字符。"""
    if not isinstance(raw, str):
        return None
    text = raw.replace("\x00", "")
    text = _THINK_BLOCK_RE.sub("", text)
    text = _UNCLOSED_THINK_RE.sub("", text)
    if _CLOSING_THINK_RE.search(text):
        text = _CLOSING_THINK_RE.split(text)[-1]
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    for line in text.split("\n"):
        cleaned = _clean_single_line(line)
        if cleaned:
            return _truncate_title(cleaned, MAX_TITLE_LENGTH)
    return None


def allow_private_model_endpoints_for_scope(scope_kind: str) -> bool:
    """与模型配置探测保持一致：项目级默认禁私网，全局级默认允许私网。"""
    env_flag = os.environ.get("CLOUDHELM_ALLOW_PRIVATE_MODEL_ENDPOINTS")
    if scope_kind == "project":
        return env_flag == "1"
    return env_flag != "0"


def _is_reserved_test_host(host: str) -> bool:
    normalized = host.strip().rstrip(".").casefold()
    return normalized in _RESERVED_TEST_HOSTS or normalized.endswith(_RESERVED_TEST_SUFFIXES)


def _extract_host_without_dns(base_url: str) -> str:
    try:
        return (urlsplit((base_url or "").strip()).hostname or "").strip().rstrip(".").casefold()
    except ValueError:
        return ""


def _build_title_request(
    *,
    model_name: str,
    base_url: str,
    api_key: SecretStr | None,
    auth_mode: AuthMode,
    api_protocol: ApiProtocol,
    request_options: ModelRequestOptions | None,
    trimmed_goal: str,
) -> tuple[str, dict[str, str], dict[str, Any]]:
    headers: dict[str, str] = {}
    if request_options is not None and request_options.extra_headers:
        headers.update(request_options.extra_headers)
    headers["Accept"] = "text/event-stream"
    headers["Content-Type"] = "application/json"

    raw_key = api_key.get_secret_value().strip() if api_key is not None else ""
    if raw_key == _NO_AUTH_PLACEHOLDER:
        raw_key = ""

    if api_protocol == "anthropic_messages":
        if not any(k.lower() == "anthropic-version" for k in headers):
            headers["anthropic-version"] = DEFAULT_ANTHROPIC_VERSION
        if auth_mode == "secret_store" and raw_key:
            headers["x-api-key"] = raw_key
        url = anthropic_messages_url(base_url)
        body: dict[str, Any] = {
            "model": model_name,
            "max_tokens": 128,
            "system": TASK_TITLE_SYSTEM_PROMPT,
            "messages": [{"role": "user", "content": trimmed_goal}],
            "stream": True,
        }
        return url, headers, body

    if auth_mode == "secret_store" and raw_key:
        headers["Authorization"] = f"Bearer {raw_key}"

    base = base_url.rstrip("/")
    if api_protocol == "openai_responses":
        body = {
            "model": model_name,
            "instructions": TASK_TITLE_SYSTEM_PROMPT,
            "input": trimmed_goal,
            "max_output_tokens": 128,
            "stream": True,
        }
        if request_options is not None and request_options.send_openai_store is not None:
            body["store"] = request_options.send_openai_store
        return base + "/responses", headers, body

    body = {
        "model": model_name,
        "messages": [
            {"role": "system", "content": TASK_TITLE_SYSTEM_PROMPT},
            {"role": "user", "content": trimmed_goal},
        ],
        "max_tokens": 128,
        "stream": True,
    }
    return base + "/chat/completions", headers, body


def _extract_responses_completed_text(event: dict[str, Any]) -> str:
    resp = event.get("response")
    if not isinstance(resp, dict):
        return ""
    if isinstance(resp.get("output_text"), str) and resp["output_text"]:
        return resp["output_text"]
    parts: list[str] = []
    output = resp.get("output")
    if isinstance(output, list):
        for item in output:
            if not isinstance(item, dict) or item.get("type") != "message":
                continue
            content = item.get("content")
            if not isinstance(content, list):
                continue
            for block in content:
                if isinstance(block, dict) and block.get("type") == "output_text":
                    text = block.get("text")
                    if isinstance(text, str) and text:
                        parts.append(text)
    return "".join(parts)


class _TitleSSECollector:
    """有界增量 SSE 文本收集器，只提取各协议正式输出文本并忽略思考字段。"""

    def __init__(self, api_protocol: ApiProtocol) -> None:
        self._protocol = api_protocol
        self._decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        self._line_buffer = ""
        self._data_lines: list[str] = []
        self._delta_parts: list[str] = []
        self._done_parts: list[str] = []
        self._fallback_text = ""
        self.done = False

    def feed(self, chunk: bytes) -> None:
        if not chunk or self.done:
            return
        self._consume_text(self._decoder.decode(chunk, final=False))

    def finish(self) -> str:
        tail = self._decoder.decode(b"", final=True)
        if tail and not self.done:
            self._consume_text(tail)
        if self._line_buffer and not self.done:
            self._process_line(self._line_buffer)
            self._line_buffer = ""
        self._dispatch_event()
        if self._delta_parts:
            return "".join(self._delta_parts)
        if self._done_parts:
            return "".join(self._done_parts)
        return self._fallback_text

    def _consume_text(self, text: str) -> None:
        combined = self._line_buffer + text
        lines = combined.split("\n")
        self._line_buffer = lines.pop()
        for raw_line in lines:
            self._process_line(raw_line)
            if self.done:
                return

    def _process_line(self, raw_line: str) -> None:
        line = raw_line[:-1] if raw_line.endswith("\r") else raw_line
        if not line:
            self._dispatch_event()
            return
        if line.startswith(":"):
            return
        if line.startswith("data:"):
            payload = line[5:]
            self._data_lines.append(payload[1:] if payload.startswith(" ") else payload)

    def _dispatch_event(self) -> None:
        if not self._data_lines:
            return
        raw = "\n".join(self._data_lines).strip()
        self._data_lines.clear()
        if not raw:
            return
        if raw == "[DONE]":
            self.done = True
            return
        try:
            parsed = json.loads(raw)
        except ValueError:
            return
        if not isinstance(parsed, dict):
            return
        self._consume_event(parsed)

    def _consume_event(self, event: dict[str, Any]) -> None:
        ev_type = event.get("type")
        if self._protocol == "anthropic_messages":
            if ev_type == "content_block_delta":
                delta = event.get("delta")
                if isinstance(delta, dict) and delta.get("type") == "text_delta":
                    text = delta.get("text")
                    if isinstance(text, str) and text:
                        self._delta_parts.append(text)
            elif ev_type == "content_block_start":
                block = event.get("content_block")
                if isinstance(block, dict) and block.get("type") == "text":
                    text = block.get("text")
                    if isinstance(text, str) and text:
                        self._delta_parts.append(text)
            elif ev_type in {"message_stop", "error"}:
                self.done = True
            return

        if self._protocol == "openai_responses":
            if ev_type == "response.output_text.delta":
                delta_text = event.get("delta")
                if isinstance(delta_text, str) and delta_text:
                    self._delta_parts.append(delta_text)
            elif ev_type == "response.output_text.done":
                done_text = event.get("text")
                if isinstance(done_text, str) and done_text:
                    self._done_parts.append(done_text)
            elif ev_type in {"response.completed", "response.incomplete"}:
                completed = _extract_responses_completed_text(event)
                if completed:
                    self._fallback_text = completed
                self.done = True
            elif ev_type in {"response.failed", "error"}:
                self.done = True
            return

        choices = event.get("choices")
        if isinstance(choices, list):
            for choice in choices:
                if not isinstance(choice, dict):
                    continue
                delta = choice.get("delta")
                if isinstance(delta, dict):
                    content = delta.get("content")
                    if isinstance(content, str) and content:
                        self._delta_parts.append(content)
                elif isinstance(msg := choice.get("message"), dict):
                    content = msg.get("content")
                    if isinstance(content, str) and content and not self._fallback_text:
                        self._fallback_text = content


async def generate_task_title_via_ai(
    model_name: str,
    base_url: str,
    api_key: SecretStr | None,
    auth_mode: AuthMode,
    api_protocol: ApiProtocol,
    request_options: ModelRequestOptions | None,
    goal: str,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
    allow_private_endpoints: bool = True,
    timeout_seconds: float = 12.0,
) -> str | None:
    """使用三协议流式接口生成任务标题；任何安全校验、网络、超时或解析失败均静默返回 None。"""
    try:
        trimmed_goal = safe_context_text(goal or "").strip()[:MAX_GOAL_CHARS]
        if not trimmed_goal or not (model_name or "").strip() or not (base_url or "").strip():
            return None
        if transport is None and _is_reserved_test_host(_extract_host_without_dns(base_url)):
            return None
        try:
            validated = await asyncio.to_thread(
                validate_outbound_url,
                base_url,
                allow_private=allow_private_endpoints,
                resolve_dns=transport is None,
                fail_on_dns_error=False,
            )
        except UrlSafetyError:
            return None
        if transport is None and _is_reserved_test_host(validated.host):
            return None

        url, headers, body = _build_title_request(
            model_name=model_name,
            base_url=base_url,
            api_key=api_key,
            auth_mode=auth_mode,
            api_protocol=api_protocol,
            request_options=request_options,
            trimmed_goal=trimmed_goal,
        )
        timeout = httpx.Timeout(timeout_seconds, connect=min(3.0, float(timeout_seconds)))
        collector = _TitleSSECollector(api_protocol)
        async with httpx.AsyncClient(
            transport=transport, timeout=timeout, follow_redirects=False,
        ) as client:
            async with client.stream("POST", url, headers=headers, json=body) as response:
                if response.status_code != 200:
                    return None
                total_bytes = 0
                async for chunk in response.aiter_bytes():
                    if not chunk:
                        continue
                    remaining = MAX_TITLE_RESPONSE_BYTES - total_bytes
                    if remaining <= 0:
                        break
                    if len(chunk) > remaining:
                        collector.feed(chunk[:remaining])
                        break
                    collector.feed(chunk)
                    total_bytes += len(chunk)
                    if collector.done:
                        break
        return clean_ai_generated_title(collector.finish())
    except Exception:
        return None


def save_ai_generated_task_title_in_uow(
    connection: Connection,
    *,
    task_id: str,
    title: str,
    command_id: str,
) -> bool:
    """在当前事务内无覆盖写入 AI 生成的任务展示标题，并登记 tasks 域同步刷新事件。"""
    require_transaction(connection)
    cleaned = clean_ai_generated_title(title)
    if cleaned is None:
        return False
    row = set_task_display_title_if_unset_in_uow(
        connection, task_id=task_id, display_title=cleaned,
    )
    if row is None:
        return False
    append_event(
        connection,
        command_id=command_id,
        project_id=row["project_id"],
        aggregate_kind="task",
        aggregate_id=task_id,
        aggregate_version=int(row["version"]),
        event_id=f"task-auto-title-{task_id}"[:160],
        event_type="task.title_generated",
        schema_version=TASK_EVENT_SCHEMA,
        payload=TaskTitleGeneratedEvent(task_id=task_id, title=cleaned),
    )
    return True


async def maybe_generate_and_save_task_title(
    engine,
    *,
    task_id: str,
    command_id: str,
    goal: str,
    model_name: str,
    base_url: str,
    api_key: SecretStr | None,
    auth_mode: AuthMode,
    api_protocol: ApiProtocol,
    request_options: ModelRequestOptions | None,
    transport: httpx.AsyncBaseTransport | None = None,
    allow_private_endpoints: bool = True,
    timeout_seconds: float = 12.0,
) -> str | None:
    """并发生成任务标题并在独立短事务内落库；失败或已被用户改名时静默返回 None。"""
    title = await generate_task_title_via_ai(
        model_name=model_name,
        base_url=base_url,
        api_key=api_key,
        auth_mode=auth_mode,
        api_protocol=api_protocol,
        request_options=request_options,
        goal=goal,
        transport=transport,
        allow_private_endpoints=allow_private_endpoints,
        timeout_seconds=timeout_seconds,
    )
    if title is None:
        return None

    def _save_sync() -> bool:
        with UnitOfWork(engine) as uow:
            return save_ai_generated_task_title_in_uow(
                uow.connection,
                task_id=task_id,
                title=title,
                command_id=command_id,
            )

    try:
        saved = await asyncio.to_thread(_save_sync)
    except Exception:
        return None
    return title if saved else None


async def finalize_title_task(
    title_task: asyncio.Task[Any] | None,
    *,
    timeout_seconds: float = 1.5,
) -> None:
    """在主回合收尾阶段给标题生成协程有限收尾窗口，超时后安全取消并回收。"""
    if title_task is None:
        return
    if not title_task.done():
        try:
            await asyncio.wait_for(asyncio.shield(title_task), timeout=timeout_seconds)
        except (TimeoutError, asyncio.CancelledError, Exception):
            pass
    if not title_task.done():
        title_task.cancel()
    try:
        await title_task
    except (asyncio.CancelledError, Exception):
        pass
