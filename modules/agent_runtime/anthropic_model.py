"""Native PydanticAI Model for the Anthropic Messages HTTP API (zero SDK dependencies)."""

from __future__ import annotations

import json
from collections.abc import AsyncGenerator, AsyncIterator, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import httpx
from pydantic_ai.exceptions import ModelAPIError, ModelHTTPError
from pydantic_ai.messages import (
    FinishReason, ModelMessage, ModelRequest, ModelResponse, ModelResponsePart,
    ModelResponseStreamEvent, RetryPromptPart, SystemPromptPart, TextPart, ThinkingPart,
    ToolCallPart, ToolReturnPart, UserPromptPart,
)
from pydantic_ai.models import Model, ModelRequestParameters, StreamedResponse
from pydantic_ai.profiles import ModelProfile, ModelProfileSpec
from pydantic_ai.settings import ModelSettings
from pydantic_ai.usage import RequestUsage

from .sse_parser import iter_sse_json_events

DEFAULT_ANTHROPIC_VERSION = "2023-06-01"
_NO_AUTH_PLACEHOLDER = "cloudhelm-no-auth"
_DEFAULT_MAX_TOKENS = 4096
_DEFAULT_PROFILE: ModelProfile = {
    "supports_tools": True, "supports_json_schema_output": False,
    "supports_json_object_output": False, "default_structured_output_mode": "tool",
}
_FINISH_REASON_MAP: dict[str, FinishReason] = {
    "end_turn": "stop", "stop_sequence": "stop", "max_tokens": "length",
    "tool_use": "tool_call", "refusal": "content_filter",
}


def anthropic_v1_base_url(base_url: str) -> str:
    """Normalize an Anthropic base URL to its `/v1` root with or without trailing `/v1`."""
    base = base_url.rstrip("/")
    if base.endswith("/messages"):
        base = base[:-len("/messages")]
    return base if base.endswith("/v1") else base + "/v1"


def anthropic_messages_url(base_url: str) -> str:
    return anthropic_v1_base_url(base_url) + "/messages"


def _parse_usage(data: Mapping[str, Any] | None) -> RequestUsage:
    if not isinstance(data, Mapping):
        return RequestUsage()
    raw_in = int(data.get("input_tokens") or 0)
    cache_read = int(data.get("cache_read_input_tokens") or 0)
    cache_write = int(data.get("cache_creation_input_tokens") or 0)
    return RequestUsage(
        input_tokens=raw_in + cache_read + cache_write, output_tokens=int(data.get("output_tokens") or 0),
        cache_read_tokens=cache_read, cache_write_tokens=cache_write,
    )


def _tool_args_dict(part: ToolCallPart) -> dict[str, Any]:
    if isinstance(part.args, dict):
        return part.args
    if isinstance(part.args, str) and part.args.strip():
        try:
            parsed = json.loads(part.args)
            return parsed if isinstance(parsed, dict) else {}
        except ValueError:
            pass
    return {}


def _convert_messages(
    messages: Sequence[ModelMessage], instructions: list[str],
) -> tuple[str | None, list[dict[str, Any]]]:
    system_parts, wire = [text for text in instructions if text], []

    def push(role: str, blocks: list[dict[str, Any]]) -> None:
        if blocks:
            if wire and wire[-1]["role"] == role:
                wire[-1]["content"].extend(blocks)
            else:
                wire.append({"role": role, "content": blocks})

    for message in messages:
        if isinstance(message, ModelRequest):
            tool_results, user_blocks = [], []
            for part in message.parts:
                if isinstance(part, SystemPromptPart) and part.content:
                    (system_parts.append(part.content) if not wire else user_blocks.append({"type": "text", "text": part.content}))
                elif isinstance(part, UserPromptPart):
                    for item in ((part.content,) if isinstance(part.content, str) else part.content):
                        text = item if isinstance(item, str) else (str(item) if item is not None else "")
                        if text:
                            user_blocks.append({"type": "text", "text": text})
                elif isinstance(part, ToolReturnPart):
                    tool_results.append({"type": "tool_result", "tool_use_id": part.tool_call_id, "content": part.model_response_str()})
                elif isinstance(part, RetryPromptPart):
                    if part.tool_name and part.tool_call_id:
                        tool_results.append({"type": "tool_result", "tool_use_id": part.tool_call_id, "content": part.model_response(), "is_error": True})
                    else:
                        user_blocks.append({"type": "text", "text": part.model_response()})
            push("user", tool_results + user_blocks)
        elif isinstance(message, ModelResponse):
            blocks = []
            for part in message.parts:
                if isinstance(part, ThinkingPart) and part.signature:
                    blocks.append({"type": "thinking", "thinking": part.content, "signature": part.signature})
                elif isinstance(part, TextPart) and part.content:
                    blocks.append({"type": "text", "text": part.content})
                elif isinstance(part, ToolCallPart):
                    blocks.append({"type": "tool_use", "id": part.tool_call_id, "name": part.tool_name, "input": _tool_args_dict(part)})
            push("assistant", blocks)
    return ("\n\n".join(system_parts) if system_parts else None), wire


_EPHEMERAL_CACHE_CONTROL: dict[str, str] = {"type": "ephemeral"}
_CACHEABLE_BLOCK_TYPES = frozenset({"text", "tool_result", "tool_use"})


def _apply_prompt_cache_control(
    system_text: str | None,
    wire_messages: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]] | None, list[dict[str, Any]]]:
    """在 Anthropic system 块与最后一条历史消息的最后一个可缓存块上附加 ephemeral cache_control。"""
    system_blocks = (
        [{"type": "text", "text": system_text, "cache_control": dict(_EPHEMERAL_CACHE_CONTROL)}]
        if system_text
        else None
    )
    if not wire_messages:
        return system_blocks, wire_messages
    marked_messages = [
        {"role": msg["role"], "content": [dict(blk) for blk in msg["content"]]}
        for msg in wire_messages
    ]
    for msg in reversed(marked_messages):
        content = msg["content"]
        for idx in range(len(content) - 1, -1, -1):
            if content[idx].get("type") in _CACHEABLE_BLOCK_TYPES:
                content[idx]["cache_control"] = dict(_EPHEMERAL_CACHE_CONTROL)
                return system_blocks, marked_messages
    return system_blocks, marked_messages


def _build_tools_and_choice(
    params: ModelRequestParameters, settings: Mapping[str, Any],
) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    tools = [
        {"name": td.name, "input_schema": {**td.parameters_json_schema, "type": td.parameters_json_schema.get("type", "object")},
         **({"description": td.description} if td.description else {})}
        for td in params.declared_tool_defs.values()
    ]
    if not tools:
        return tools, None
    explicit = settings.get("tool_choice")
    choice: dict[str, Any] | None = None
    if isinstance(explicit, dict):
        choice = dict(explicit)
    elif isinstance(explicit, str):
        choice = {"type": "any"} if explicit == "required" else ({"type": explicit} if explicit in {"auto", "none"} else {"type": "tool", "name": explicit})
    elif not params.allow_text_output and params.output_tools:
        choice = {"type": "tool", "name": tools[0]["name"]} if len(tools) == 1 else {"type": "any"}
    if settings.get("parallel_tool_calls") is False:
        choice = choice or {"type": "auto"}
        if choice.get("type") != "none":
            choice["disable_parallel_tool_use"] = True
    return tools, choice


def _error_body(response: httpx.Response) -> object:
    try:
        return response.json()
    except (ValueError, UnicodeDecodeError):
        return response.text[:1024]


def _parse_content_parts(content: Any) -> list[ModelResponsePart]:
    parts: list[ModelResponsePart] = []
    for blk in content or ():
        if not isinstance(blk, Mapping):
            continue
        bt = blk.get("type")
        if bt == "text":
            parts.append(TextPart(content=str(blk.get("text") or "")))
        elif bt == "thinking":
            sig = blk.get("signature") if isinstance(blk.get("signature"), str) else None
            parts.append(ThinkingPart(content=str(blk.get("thinking") or ""), signature=sig, provider_name="anthropic"))
        elif bt == "tool_use":
            parts.append(ToolCallPart(tool_name=str(blk.get("name") or ""), tool_call_id=str(blk.get("id") or ""),
                                      args=blk.get("input") if isinstance(blk.get("input"), dict) else {}))
    return parts


@dataclass
class _AnthropicStreamedResponse(StreamedResponse):
    _response: httpx.Response
    _model_name: str
    _provider_url: str
    _timestamp: datetime
    _raw_input_tokens: int | None = field(default=None, init=False)

    async def close_stream(self) -> None:
        await self._response.aclose()

    def _update_usage(self, data: Any) -> None:
        if not isinstance(data, Mapping):
            return
        if type(data.get("input_tokens")) is int:
            self._raw_input_tokens = data["input_tokens"]
        if type(data.get("cache_read_input_tokens")) is int:
            self._usage.cache_read_tokens = data["cache_read_input_tokens"]
        if type(data.get("cache_creation_input_tokens")) is int:
            self._usage.cache_write_tokens = data["cache_creation_input_tokens"]
        if type(data.get("output_tokens")) is int:
            self._usage.output_tokens = data["output_tokens"]
        if self._raw_input_tokens is not None:
            self._usage.input_tokens = self._raw_input_tokens + self._usage.cache_read_tokens + self._usage.cache_write_tokens

    def _block_events(self, ev_type: str, data: Mapping[str, Any]) -> list[ModelResponseStreamEvent]:
        pm, idx = self._parts_manager, data.get("index")
        if ev_type == "content_block_start" and isinstance(blk := data.get("content_block"), Mapping):
            bt = blk.get("type")
            if bt == "text" and blk.get("text"):
                return list(pm.handle_text_delta(vendor_part_id=idx, content=str(blk["text"])))
            if bt == "thinking" and (blk.get("thinking") or blk.get("signature")):
                sig = blk.get("signature") if isinstance(blk.get("signature"), str) else None
                return list(pm.handle_thinking_delta(vendor_part_id=idx, content=str(blk.get("thinking") or ""), signature=sig, provider_name="anthropic"))
            if bt == "tool_use":
                raw_in = blk.get("input")
                ev = pm.handle_tool_call_delta(vendor_part_id=idx, tool_name=str(blk.get("name") or ""), tool_call_id=str(blk.get("id") or ""), args=raw_in if isinstance(raw_in, dict) and raw_in else None)
                return [ev] if ev is not None else []
        elif ev_type == "content_block_delta" and isinstance(delta := data.get("delta"), Mapping):
            dt = delta.get("type")
            if dt == "text_delta" and delta.get("text"):
                return list(pm.handle_text_delta(vendor_part_id=idx, content=str(delta["text"])))
            if dt == "thinking_delta" and delta.get("thinking"):
                return list(pm.handle_thinking_delta(vendor_part_id=idx, content=str(delta["thinking"]), provider_name="anthropic"))
            if dt == "signature_delta" and delta.get("signature"):
                return list(pm.handle_thinking_delta(vendor_part_id=idx, signature=str(delta["signature"]), provider_name="anthropic"))
            if dt == "input_json_delta" and isinstance(pj := delta.get("partial_json"), str) and pj:
                ev = pm.handle_tool_call_delta(vendor_part_id=idx, args=pj)
                return [ev] if ev is not None else []
        return []

    async def _get_event_iterator(self) -> AsyncIterator[ModelResponseStreamEvent]:
        saw_event = False
        saw_stop = False
        async for data in iter_sse_json_events(self._response):
            saw_event = True
            ev_type = data.get("type")
            if ev_type == "message_start" and isinstance(msg := data.get("message"), Mapping):
                self.provider_response_id = msg["id"] if isinstance(msg.get("id"), str) else self.provider_response_id
                self._model_name = msg["model"] if isinstance(msg.get("model"), str) else self._model_name
                self._update_usage(msg.get("usage"))
            elif ev_type in {"content_block_start", "content_block_delta"}:
                for ev in self._block_events(ev_type, data):
                    yield ev
            elif ev_type == "message_delta":
                if isinstance(delta := data.get("delta"), Mapping) and isinstance(delta.get("stop_reason"), str):
                    self.finish_reason = _FINISH_REASON_MAP.get(delta["stop_reason"])
                self._update_usage(data.get("usage"))
            elif ev_type == "message_stop":
                saw_stop = True
                break
            elif ev_type == "error":
                err = data.get("error")
                code = (
                    (err.get("type") or err.get("code"))
                    if isinstance(err, Mapping) and (err.get("type") or err.get("code"))
                    else "anthropic_stream_error"
                )
                self.state = "incomplete"
                raise ModelAPIError(model_name=self.model_name, message=str(code))
        if not saw_stop and not self._cancelled:
            self.state = "incomplete"
            message = "anthropic_stream_incomplete" if saw_event else "anthropic_empty_stream"
            raise ModelAPIError(model_name=self.model_name, message=message)

    model_name = property(lambda self: self._model_name)
    provider_name = property(lambda self: "anthropic")
    provider_url = property(lambda self: self._provider_url)
    timestamp = property(lambda self: self._timestamp)


class AnthropicMessagesModel(Model):
    """Direct HTTP client for Anthropic `/v1/messages` using an injected `httpx.AsyncClient`."""

    def __init__(
        self, model_name: str, *, base_url: str, api_key: str | None = None,
        http_client: httpx.AsyncClient, default_headers: Mapping[str, str] | None = None,
        anthropic_version: str = DEFAULT_ANTHROPIC_VERSION,
        settings: ModelSettings | None = None, profile: ModelProfileSpec | None = None,
    ) -> None:
        super().__init__(settings=settings, profile=profile or _DEFAULT_PROFILE)
        cleaned_key = api_key.strip() if isinstance(api_key, str) else ""
        self._model_name = model_name
        self._api_key = None if not cleaned_key or cleaned_key == _NO_AUTH_PLACEHOLDER else cleaned_key
        self._base_url, self._messages_url = anthropic_v1_base_url(base_url), anthropic_messages_url(base_url)
        self._http_client = http_client
        self._default_headers = dict(default_headers or {})
        self._anthropic_version = anthropic_version

    model_name = property(lambda self: self._model_name)
    system = property(lambda self: "anthropic")
    base_url = property(lambda self: self._base_url)

    def _build_request(
        self, messages: list[ModelMessage], model_settings: ModelSettings | None,
        model_request_parameters: ModelRequestParameters, *, stream: bool,
    ) -> tuple[dict[str, str], dict[str, Any], ModelRequestParameters]:
        settings, params = self.prepare_request(model_settings, model_request_parameters)
        smap: Mapping[str, Any] = settings or {}
        instr = [p.content for p in (self._get_instruction_parts(messages, params) or ())]
        system_text, wire_messages = _convert_messages(messages, instr)
        system_blocks, cached_messages = _apply_prompt_cache_control(system_text, wire_messages)
        payload: dict[str, Any] = {
            "model": self._model_name, "messages": cached_messages,
            "max_tokens": int(smap.get("max_tokens") or _DEFAULT_MAX_TOKENS),
        }
        if stream:
            payload["stream"] = True
        if system_blocks:
            payload["system"] = system_blocks
        for key in ("temperature", "top_p"):
            if smap.get(key) is not None:
                payload[key] = smap[key]
        if smap.get("stop_sequences"):
            payload["stop_sequences"] = list(smap["stop_sequences"])
        tools, tool_choice = _build_tools_and_choice(params, smap)
        if tools:
            payload["tools"] = tools
            if tool_choice is not None:
                payload["tool_choice"] = tool_choice
        headers = {"Content-Type": "application/json", "Accept": "text/event-stream" if stream else "application/json", **self._default_headers}
        if isinstance(extra := smap.get("extra_headers"), Mapping):
            headers.update({str(k): str(v) for k, v in extra.items()})
        if not any(k.lower() == "anthropic-version" for k in headers):
            headers["anthropic-version"] = self._anthropic_version
        # 不自动将 OpenAI 风格的 reasoning_effort 转为 Anthropic extended thinking：
        # 1) 本平台结构化交接强制 tool_choice=any/tool，Anthropic 禁止与 thinking.enabled 共用；
        # 2) 启用 thinking 要求 max_tokens > budget_tokens >= 1024 且禁传 temperature，易导致不支持 thinking 的兼容端点报错。
        # 模型响应中主动返回的 thinking 块与 signature 仍完整保留并按协议回传。
        if self._api_key:
            headers["x-api-key"] = self._api_key
        return headers, payload, params

    async def request(
        self, messages: list[ModelMessage], model_settings: ModelSettings | None,
        model_request_parameters: ModelRequestParameters,
    ) -> ModelResponse:
        headers, payload, _ = self._build_request(messages, model_settings, model_request_parameters, stream=False)
        resp = await self._http_client.post(self._messages_url, headers=headers, json=payload)
        if resp.status_code >= 400:
            raise ModelHTTPError(status_code=resp.status_code, model_name=self._model_name, body=_error_body(resp), headers=resp.headers)
        data = resp.json()
        return ModelResponse(
            parts=_parse_content_parts(data.get("content")), usage=_parse_usage(data.get("usage")),
            model_name=data.get("model") if isinstance(data.get("model"), str) else self._model_name,
            timestamp=datetime.now(UTC), provider_name="anthropic", provider_url=self._base_url,
            provider_response_id=data.get("id") if isinstance(data.get("id"), str) else None,
            finish_reason=_FINISH_REASON_MAP.get(str(data.get("stop_reason") or "")),
        )

    @asynccontextmanager
    async def request_stream(
        self, messages: list[ModelMessage], model_settings: ModelSettings | None,
        model_request_parameters: ModelRequestParameters, run_context: Any | None = None,
    ) -> AsyncGenerator[StreamedResponse]:
        headers, payload, params = self._build_request(messages, model_settings, model_request_parameters, stream=True)
        async with self._http_client.stream("POST", self._messages_url, headers=headers, json=payload) as resp:
            if resp.status_code >= 400:
                await resp.aread()
                raise ModelHTTPError(status_code=resp.status_code, model_name=self._model_name, body=_error_body(resp), headers=resp.headers)
            yield _AnthropicStreamedResponse(
                model_request_parameters=params, _response=resp,
                _model_name=self._model_name, _provider_url=self._base_url, _timestamp=datetime.now(UTC),
            )
