"""Bounded incremental SSE metadata and usage extractor for OpenAI Responses, Chat Completions & Anthropic Messages."""

from __future__ import annotations

from collections.abc import AsyncIterator
import codecs
import json
import re
from typing import Any

import httpx

MAX_SSE_EVENT_BYTES = 2 * 1024 * 1024
_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,159}$")
_SERVICE_TIER_RE = re.compile(r"^[a-z0-9_-]{1,48}$")
_ANTHROPIC_EVENT_TYPES = frozenset({
    "message_start",
    "message_delta",
    "message_stop",
    "content_block_start",
    "content_block_delta",
    "content_block_stop",
})
_OPENAI_RESPONSES_CONTENT_DELTA_TYPES = frozenset({
    "response.output_text.delta",
    "response.reasoning_summary_text.delta",
    "response.reasoning_text.delta",
    "response.refusal.delta",
})


def is_sse_content_type(headers: httpx.Headers) -> bool:
    raw = headers.get("content-type", "")
    media_type = raw.split(";", 1)[0].strip().lower()
    return media_type == "text/event-stream"


def safe_identifier(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    trimmed = value.strip()
    return trimmed if _SAFE_ID_RE.fullmatch(trimmed) else None


def safe_service_tier(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    normalized = value.strip().lower()
    return normalized if _SERVICE_TIER_RE.fullmatch(normalized) else None


def safe_token_count(value: Any) -> int | None:
    if type(value) is int and 0 <= value <= 9007199254740991:
        return value
    return None


def _request_id_from_headers(headers: httpx.Headers) -> str | None:
    raw = (
        next(iter(headers.get_list("x-request-id", split_commas=True)), None)
        or next(iter(headers.get_list("request-id", split_commas=True)), None)
    )
    return safe_identifier(raw)


def _extract_usage_fields(source: dict[str, Any]) -> dict[str, int | None]:
    usage = source.get("usage")
    usage = usage if isinstance(usage, dict) else {}
    input_details = usage.get("input_tokens_details")
    input_details = input_details if isinstance(input_details, dict) else {}
    prompt_details = usage.get("prompt_tokens_details")
    prompt_details = prompt_details if isinstance(prompt_details, dict) else {}

    input_tokens = safe_token_count(usage.get("input_tokens"))
    if input_tokens is None:
        input_tokens = safe_token_count(usage.get("prompt_tokens"))

    output_tokens = safe_token_count(usage.get("output_tokens"))
    if output_tokens is None:
        output_tokens = safe_token_count(usage.get("completion_tokens"))

    cached_input = safe_token_count(input_details.get("cached_tokens"))
    if cached_input is None:
        cached_input = safe_token_count(prompt_details.get("cached_tokens"))
    if cached_input is None:
        cached_input = safe_token_count(usage.get("prompt_cache_hit_tokens"))
    if cached_input is None:
        cached_input = safe_token_count(usage.get("cache_read_input_tokens"))

    cache_write = safe_token_count(input_details.get("cache_write_tokens"))
    if cache_write is None:
        cache_write = safe_token_count(prompt_details.get("cache_write_tokens"))
    if cache_write is None:
        cache_write = safe_token_count(usage.get("cache_creation_input_tokens"))

    total_tokens = safe_token_count(usage.get("total_tokens"))
    has_openai_shape = (
        isinstance(usage.get("input_tokens_details"), dict)
        or isinstance(usage.get("prompt_tokens_details"), dict)
        or "prompt_tokens" in usage
        or "completion_tokens" in usage
        or source.get("object") in {"response", "chat.completion", "chat.completion.chunk"}
        or (
            total_tokens is not None
            and input_tokens is not None
            and output_tokens is not None
            and total_tokens == input_tokens + output_tokens
        )
    )
    is_anthropic = not has_openai_shape and (
        source.get("type") == "message"
        or "cache_read_input_tokens" in usage
        or "cache_creation_input_tokens" in usage
    )
    if is_anthropic and input_tokens is not None:
        input_tokens = input_tokens + (cached_input or 0) + (cache_write or 0)

    return {
        "input_tokens": input_tokens,
        "cached_input_tokens": cached_input,
        "cache_write_tokens": cache_write,
        "output_tokens": output_tokens,
    }


def extract_usage_from_json(headers: httpx.Headers, data: dict[str, Any]) -> dict[str, Any]:
    """Extract normalized usage metadata from a JSON response or error body."""
    usage_obj = data.get("usage")
    tier = safe_service_tier(data.get("service_tier"))
    if tier is None and isinstance(usage_obj, dict):
        tier = safe_service_tier(usage_obj.get("service_tier"))
    return {
        "provider_response_id": safe_identifier(data.get("id")),
        "provider_request_id": _request_id_from_headers(headers),
        "response_model": safe_identifier(data.get("model")),
        "service_tier": tier,
        "usage": _extract_usage_fields(data),
    }


class SSEUsageAccumulator:
    """Incrementally observe SSE frames with bounded memory; never buffers full output."""

    def __init__(self) -> None:
        self._decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        self._line_buffer = ""
        self._event_name: str | None = None
        self._data_lines: list[str] = []
        self._event_bytes = 0
        self._event_oversized = False
        self._is_anthropic = False
        self._anthropic_raw_input: int | None = None
        self.saw_event = False
        self.saw_first_content: bool = False
        self.estimated_output_chars: int = 0
        self.saw_terminal = False
        self.saw_error = False
        self.error_code: str | None = None
        self.stop_reason: str | None = None
        self.provider_response_id: str | None = None
        self.response_model: str | None = None
        self.service_tier: str | None = None
        self.usage: dict[str, int | None] = {
            "input_tokens": None,
            "cached_input_tokens": None,
            "cache_write_tokens": None,
            "output_tokens": None,
        }

    def feed(self, chunk: bytes) -> None:
        if not chunk:
            return
        self._consume_text(self._decoder.decode(chunk, final=False))

    def finish(self) -> None:
        tail = self._decoder.decode(b"", final=True)
        if tail:
            self._consume_text(tail)
        if self._line_buffer:
            self._process_line(self._line_buffer)
            self._line_buffer = ""
        self._dispatch_event()

    def _consume_text(self, text: str) -> None:
        data = self._line_buffer + text
        lines = data.split("\n")
        self._line_buffer = lines.pop()
        if len(self._line_buffer.encode("utf-8")) > MAX_SSE_EVENT_BYTES:
            self._line_buffer = ""
            self._event_oversized = True
        for line in lines:
            self._process_line(line)

    def _process_line(self, raw_line: str) -> None:
        line = raw_line[:-1] if raw_line.endswith("\r") else raw_line
        if not line:
            self._dispatch_event()
            return
        if line.startswith(":"):
            return
        if line.startswith("event:"):
            name = line[6:].strip().lower()
            self._event_name = name[:64] if name else None
            return
        if line.startswith("data:"):
            payload = line[5:]
            if payload.startswith(" "):
                payload = payload[1:]
            if self._event_oversized:
                return
            self._event_bytes += len(payload.encode("utf-8"))
            if self._event_bytes > MAX_SSE_EVENT_BYTES:
                self._data_lines.clear()
                self._event_oversized = True
                return
            self._data_lines.append(payload)

    def _dispatch_event(self) -> None:
        oversized = self._event_oversized
        event_name = self._event_name
        lines = self._data_lines
        self._event_name = None
        self._data_lines = []
        self._event_bytes = 0
        self._event_oversized = False
        if oversized or not lines:
            return
        raw = "\n".join(lines).strip()
        if not raw:
            return
        if raw == "[DONE]":
            self.saw_terminal = True
            return
        try:
            parsed = json.loads(raw)
        except ValueError:
            if event_name == "error":
                self.saw_event = True
                self.saw_error = True
                self.saw_terminal = True
            return
        if not isinstance(parsed, dict):
            return
        self.saw_event = True
        event_type = parsed.get("type")
        if event_type in _ANTHROPIC_EVENT_TYPES:
            self._is_anthropic = True
        if event_type in {"response.completed", "response.incomplete", "response.failed", "message_stop", "error"}:
            self.saw_terminal = True
        if event_type == "message_delta":
            delta = parsed.get("delta")
            if isinstance(delta, dict) and (stop_reason := safe_identifier(delta.get("stop_reason"))) is not None:
                self.stop_reason = stop_reason
        self._observe_content_delta(event_type, parsed)
        nested = parsed.get("response")
        if not isinstance(nested, dict) and event_type == "message_start":
            nested = parsed.get("message")
        source = nested if isinstance(nested, dict) else parsed
        self._observe_error(event_name, event_type, parsed, source)
        self._observe_source(source)

    def _record_content_piece(self, piece: Any) -> None:
        if isinstance(piece, str) and piece:
            self.saw_first_content = True
            self.estimated_output_chars += len(piece)

    def _observe_content_delta(self, event_type: Any, parsed: dict[str, Any]) -> None:
        choices = parsed.get("choices")
        if isinstance(choices, list):
            for choice in choices:
                delta = choice.get("delta") if isinstance(choice, dict) else None
                if isinstance(delta, dict):
                    for key in ("content", "reasoning_content", "reasoning"):
                        self._record_content_piece(delta.get(key))
        if event_type in _OPENAI_RESPONSES_CONTENT_DELTA_TYPES:
            self._record_content_piece(parsed.get("delta"))
        elif event_type == "content_block_delta":
            delta = parsed.get("delta")
            if isinstance(delta, dict):
                delta_type = delta.get("type")
                if delta_type == "text_delta":
                    self._record_content_piece(delta.get("text"))
                elif delta_type == "thinking_delta":
                    self._record_content_piece(delta.get("thinking"))
        elif event_type == "content_block_start":
            block = parsed.get("content_block")
            if isinstance(block, dict):
                block_type = block.get("type")
                if block_type == "text":
                    self._record_content_piece(block.get("text"))
                elif block_type == "thinking":
                    self._record_content_piece(block.get("thinking"))

    def _observe_error(
        self,
        event_name: str | None,
        event_type: Any,
        parsed: dict[str, Any],
        source: dict[str, Any],
    ) -> None:
        top_err = parsed.get("error")
        nested_err = source.get("error") if source is not parsed else None
        is_failed = (
            event_name == "error"
            or event_type in {"response.failed", "error"}
            or isinstance(top_err, dict)
            or isinstance(nested_err, dict)
            or source.get("status") == "failed"
        )
        if not is_failed:
            return
        self.saw_error = True
        err_obj = top_err if isinstance(top_err, dict) else nested_err if isinstance(nested_err, dict) else {}
        code = safe_identifier(err_obj.get("code")) or safe_identifier(err_obj.get("type"))
        if code is not None:
            self.error_code = code

    def _observe_source(self, source: dict[str, Any]) -> None:
        if (response_id := safe_identifier(source.get("id"))) is not None:
            self.provider_response_id = response_id
        if (model_name := safe_identifier(source.get("model"))) is not None:
            self.response_model = model_name
        if (tier := safe_service_tier(source.get("service_tier"))) is not None:
            self.service_tier = tier
        usage = source.get("usage")
        if isinstance(usage, dict):
            if self.service_tier is None and (tier := safe_service_tier(usage.get("service_tier"))) is not None:
                self.service_tier = tier
            if self._is_anthropic or source.get("type") == "message":
                self._observe_anthropic_usage(usage)
            else:
                extracted = _extract_usage_fields(source)
                for key, value in extracted.items():
                    if value is not None:
                        self.usage[key] = value

    def _observe_anthropic_usage(self, usage: dict[str, Any]) -> None:
        raw_in = safe_token_count(usage.get("input_tokens"))
        cache_read = safe_token_count(usage.get("cache_read_input_tokens"))
        cache_write = safe_token_count(usage.get("cache_creation_input_tokens"))
        out = safe_token_count(usage.get("output_tokens"))
        if raw_in is not None:
            self._anthropic_raw_input = raw_in
        if cache_read is not None:
            self.usage["cached_input_tokens"] = cache_read
        if cache_write is not None:
            self.usage["cache_write_tokens"] = cache_write
        if out is not None:
            self.usage["output_tokens"] = out
        if self._anthropic_raw_input is not None:
            self.usage["input_tokens"] = (
                self._anthropic_raw_input
                + (self.usage["cached_input_tokens"] or 0)
                + (self.usage["cache_write_tokens"] or 0)
            )

    def extract_payload(self, headers: httpx.Headers) -> dict[str, Any]:
        return {
            "provider_response_id": self.provider_response_id,
            "provider_request_id": _request_id_from_headers(headers),
            "response_model": self.response_model,
            "service_tier": self.service_tier,
            "usage": dict(self.usage),
        }

    def has_observation(self, headers: httpx.Headers) -> bool:
        payload = self.extract_payload(headers)
        return bool(
            payload["provider_response_id"] is not None
            or payload["provider_request_id"] is not None
            or payload["response_model"] is not None
            or payload["service_tier"] is not None
            or any(value is not None for value in payload["usage"].values())
        )


class SSEFrameNormalizer:
    """Drop empty-data SSE blocks per WHATWG SSE rules before openai-python decodes them.

    Some OpenAI-compatible gateways (e.g. safety-buffered Responses streams) emit blocks with
    ``event:`` and comment lines but no ``data:`` payload. ``openai._streaming.SSEDecoder``
    dispatches those as ``data=""``, triggering ``JSONDecodeError`` on ``sse.json()``.
    """

    def __init__(self) -> None:
        self._decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        self._line_buffer = ""
        self._block_lines: list[str] = []
        self._block_bytes = 0
        self._has_data = False
        self._passthrough = False
        self._drop = False

    def feed(self, chunk: bytes) -> bytes:
        if not chunk:
            return b""
        out = bytearray()
        self._consume_text(self._decoder.decode(chunk, final=False), out)
        return bytes(out)

    def finish(self) -> bytes:
        out = bytearray()
        tail = self._decoder.decode(b"", final=True)
        if tail:
            self._consume_text(tail, out)
        if self._line_buffer:
            self._process_line(self._line_buffer, out)
            self._line_buffer = ""
        if self._passthrough:
            out.extend(b"\n")
            self._reset_block()
        else:
            self._flush_block(out)
        return bytes(out)

    def _reset_block(self) -> None:
        self._block_lines = []
        self._block_bytes = 0
        self._has_data = False
        self._passthrough = False
        self._drop = False

    def _consume_text(self, text: str, out: bytearray) -> None:
        data = self._line_buffer + text
        lines = data.split("\n")
        self._line_buffer = lines.pop()
        for raw_line in lines:
            self._process_line(raw_line, out)
        if self._line_buffer and len(self._line_buffer.encode("utf-8")) > MAX_SSE_EVENT_BYTES:
            if self._passthrough:
                out.extend(self._line_buffer.encode("utf-8"))
                self._line_buffer = ""
            elif self._has_data or (self._line_buffer.startswith("data:") and self._line_buffer[5:].strip()):
                if self._block_lines:
                    out.extend(("\n".join(self._block_lines) + "\n").encode("utf-8"))
                out.extend(self._line_buffer.encode("utf-8"))
                self._block_lines = []
                self._block_bytes = 0
                self._line_buffer = ""
                self._has_data = True
                self._passthrough = True
            else:
                self._line_buffer = ""
                self._reset_block()
                self._drop = True

    def _process_line(self, raw_line: str, out: bytearray) -> None:
        line = raw_line[:-1] if raw_line.endswith("\r") else raw_line
        if not line:
            if self._passthrough:
                out.extend(b"\n")
                self._reset_block()
            else:
                self._flush_block(out)
            return
        if self._drop:
            return
        if self._passthrough:
            out.extend((line + "\n").encode("utf-8"))
            return
        if line.startswith(":"):
            return
        if line.startswith("data:") and line[5:].strip():
            self._has_data = True
        encoded_len = len(line.encode("utf-8")) + 1
        if self._block_bytes + encoded_len > MAX_SSE_EVENT_BYTES:
            if self._has_data:
                if self._block_lines:
                    out.extend(("\n".join(self._block_lines) + "\n").encode("utf-8"))
                out.extend((line + "\n").encode("utf-8"))
                self._block_lines = []
                self._block_bytes = 0
                self._passthrough = True
            else:
                self._reset_block()
                self._drop = True
            return
        self._block_lines.append(line)
        self._block_bytes += encoded_len

    def _flush_block(self, out: bytearray) -> None:
        lines = self._block_lines
        has_data = self._has_data
        self._reset_block()
        if has_data and lines:
            out.extend(("\n".join(lines) + "\n\n").encode("utf-8"))


async def iter_sse_json_events(response: httpx.Response) -> AsyncIterator[dict[str, Any]]:
    """Yield parsed JSON-object payloads from an httpx streaming SSE response."""
    data_lines: list[str] = []

    def _flush() -> dict[str, Any] | None:
        raw = "\n".join(data_lines).strip()
        data_lines.clear()
        try:
            parsed = json.loads(raw) if raw else None
        except ValueError:
            return None
        return parsed if isinstance(parsed, dict) else None

    async for line in response.aiter_lines():
        if not line:
            if (ev := _flush()) is not None:
                yield ev
        elif line.startswith("data:"):
            payload = line[5:]
            data_lines.append(payload[1:] if payload.startswith(" ") else payload)
    if (ev := _flush()) is not None:
        yield ev
