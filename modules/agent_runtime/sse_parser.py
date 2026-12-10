"""Bounded incremental SSE metadata and usage extractor for OpenAI Responses & Chat Completions."""

from __future__ import annotations

import codecs
import json
import re
from typing import Any

import httpx

MAX_SSE_EVENT_BYTES = 2 * 1024 * 1024
_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,159}$")
_SERVICE_TIER_RE = re.compile(r"^[a-z0-9_-]{1,48}$")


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

    cache_write = safe_token_count(input_details.get("cache_write_tokens"))
    if cache_write is None:
        cache_write = safe_token_count(prompt_details.get("cache_write_tokens"))
    if cache_write is None:
        cache_write = safe_token_count(usage.get("cache_creation_input_tokens"))

    return {
        "input_tokens": input_tokens,
        "cached_input_tokens": cached_input,
        "cache_write_tokens": cache_write,
        "output_tokens": output_tokens,
    }


def extract_usage_from_json(headers: httpx.Headers, data: dict[str, Any]) -> dict[str, Any]:
    """Extract normalized usage metadata from a JSON response or error body."""
    request_id = next(iter(headers.get_list("x-request-id", split_commas=True)), None)
    return {
        "provider_response_id": safe_identifier(data.get("id")),
        "provider_request_id": safe_identifier(request_id),
        "response_model": safe_identifier(data.get("model")),
        "service_tier": safe_service_tier(data.get("service_tier")),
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
        self.saw_event = False
        self.saw_terminal = False
        self.saw_error = False
        self.error_code: str | None = None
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
        if event_type in {"response.completed", "response.incomplete", "response.failed", "error"}:
            self.saw_terminal = True
        nested = parsed.get("response")
        source = nested if isinstance(nested, dict) else parsed
        self._observe_error(event_name, event_type, parsed, source)
        self._observe_source(source)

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
        if isinstance(source.get("usage"), dict):
            extracted = _extract_usage_fields(source)
            for key, value in extracted.items():
                if value is not None:
                    self.usage[key] = value

    def extract_payload(self, headers: httpx.Headers) -> dict[str, Any]:
        request_id = next(iter(headers.get_list("x-request-id", split_commas=True)), None)
        return {
            "provider_response_id": self.provider_response_id,
            "provider_request_id": safe_identifier(request_id),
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
