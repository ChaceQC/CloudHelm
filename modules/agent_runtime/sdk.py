"""Ephemeral streaming PydanticAI turn with admission at each actual HTTP attempt."""

import asyncio
import hashlib
import json
import math
import random
import sys
import time
import traceback
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any

import httpx
import openai
import rfc8785
from openai import AsyncOpenAI
from pydantic import SecretStr
from pydantic_ai import Agent, DeferredToolRequests, DeferredToolResults, capture_run_messages
from pydantic_ai.exceptions import ModelAPIError, ModelHTTPError, UnexpectedModelBehavior, UsageLimitExceeded
from pydantic_ai.messages import (
    DeferredToolRequestsEvent,
    FunctionToolCallEvent,
    FunctionToolResultEvent,
    ModelMessage,
    ModelRequest,
    ModelResponse,
    PartDeltaEvent,
    PartEndEvent,
    PartStartEvent,
    RetryPromptPart,
    TextPart,
    TextPartDelta,
    ThinkingPart,
    ThinkingPartDelta,
    ToolCallPart,
    ToolReturnPart,
    repair_messages,
)
from pydantic_ai.models.openai import OpenAIChatModel, OpenAIResponsesModel
from pydantic_ai.providers.deepseek import DeepSeekProvider
from pydantic_ai.providers.openai import OpenAIProvider
from pydantic_ai.usage import UsageLimits

from modules.collaboration.errors import TaskBoundaryError
from modules.tool_gateway.gateway import GatewayFailure, ToolGateway
from packages.contracts.p1.investigation import OperatorHandoff
from packages.contracts.p2.deployment import DeploymentHandoff
from packages.contracts.p2.model_configs import ApiProtocol, AuthMode, ModelRequestOptions
from packages.contracts.p2.review_agent import ReviewHandoff
from packages.contracts.p2.runtime import CoordinatorHandoff, DevelopmentHandoff
from packages.contracts.p2.tool_protocol import AgentRunRole, NAMED_TOOL_ACTIONS
from packages.contracts.p2.verification_agent import VerificationHandoff
from .anthropic_model import AnthropicMessagesModel
from .sse_parser import (
    SSEFrameNormalizer,
    SSEUsageAccumulator,
    extract_usage_from_json,
    is_sse_content_type,
    safe_identifier,
)
from .task_run_detail import _tool_return_summary
from .tool_summaries import summarize_tool_arguments, summarize_tool_output

RequestAdmission = Callable[[str, int], Awaitable[str]]
ResponseRecorder = Callable[[str, dict[str, Any]], Awaitable[None]]
StreamEventCallback = Callable[[dict[str, Any]], Awaitable[None]]
MAX_REQUEST_BYTES = 4 * 1024 * 1024
_NO_AUTH_PLACEHOLDER = "cloudhelm-no-auth"
# 流式空闲分块超时：只要模型持续返回字节/思考/工具调用就不会超时，仅在连接彻底静默超过 10 分钟时中断。
_MODEL_STREAM_TIMEOUT = httpx.Timeout(connect=30.0, read=600.0, write=60.0, pool=30.0)
MAX_STEP_RETRIES = 3
MAX_RUN_RETRIES = 6
_RETRY_BASE_DELAY_SECONDS = 1.0
_RETRY_MAX_DELAY_SECONDS = 30.0
_RETRY_JITTER_MAX_SECONDS = 0.4
_RETRY_AFTER_CAP_SECONDS = 30.0
_PRE_DELIVERY_EXCEPTIONS = (
    httpx.ConnectError,
    httpx.ConnectTimeout,
    httpx.PoolTimeout,
    httpx.ProxyError,
    httpx.UnsupportedProtocol,
    httpx.LocalProtocolError,
)
_RETRYABLE_HTTP_STATUSES = frozenset({
    408, 409, 429, 500, 502, 503, 504,
    520, 521, 522, 523, 524, 525, 526, 527, 528, 529,
})
_NON_RETRYABLE_API_ERROR_MARKERS = (
    "authentication_error",
    "permission_error",
    "invalid_request_error",
    "context_length_exceeded",
    "insufficient_quota",
    "not_found_error",
    "request_too_large",
    "billing_error",
    "model_not_found",
    "invalid_api_key",
)


def _pre_delivery_no_charge_reason(error: BaseException) -> str:
    if isinstance(error, httpx.PoolTimeout):
        return "pool_timeout"
    if isinstance(error, httpx.ConnectTimeout):
        return "connect_timeout"
    if isinstance(error, httpx.ProxyError):
        return "proxy_error"
    if isinstance(error, (httpx.UnsupportedProtocol, httpx.LocalProtocolError)):
        return "request_not_sent"
    return "connect_failed"


def _has_usage_values(usage: Any) -> bool:
    return isinstance(usage, dict) and any(value is not None for value in usage.values())


def _parse_retry_after(headers: httpx.Headers) -> float | None:
    raw = headers.get("retry-after")
    if not raw:
        return None
    trimmed = raw.strip()
    if not trimmed:
        return None
    try:
        seconds = float(trimmed)
    except ValueError:
        seconds = None
    else:
        if math.isfinite(seconds):
            return min(_RETRY_AFTER_CAP_SECONDS, max(0.0, seconds))
        return None
    try:
        target = parsedate_to_datetime(trimmed)
    except (TypeError, ValueError, IndexError):
        return None
    if target is None:
        return None
    if target.tzinfo is None:
        target = target.replace(tzinfo=UTC)
    delta = (target - datetime.now(UTC)).total_seconds()
    if not math.isfinite(delta):
        return None
    return min(_RETRY_AFTER_CAP_SECONDS, max(0.0, delta))


async def _record_response_shielded(
    record_response: ResponseRecorder,
    record_id: str,
    payload: dict[str, Any],
    *,
    timeout: float = 5.0,
) -> None:
    """屏蔽取消并在有限超时内尽量落盘响应记录，不掩盖调用方原始异常。"""
    task = asyncio.create_task(record_response(record_id, payload))
    cancelled = False
    try:
        while not task.done():
            try:
                await asyncio.wait_for(asyncio.shield(task), timeout=timeout)
                break
            except asyncio.CancelledError:
                cancelled = True
            except TimeoutError:
                task.cancel()
                try:
                    await task
                except BaseException:
                    pass
                break
            except Exception:
                break
    finally:
        if not task.done():
            task.cancel()
            try:
                await task
            except BaseException:
                pass
    if cancelled:
        raise asyncio.CancelledError


@dataclass(frozen=True)
class TurnOutput:
    messages: tuple[ModelMessage, ...]
    deferred: DeferredToolRequests | None
    handoff: DevelopmentHandoff | None = None
    stop_reason: str | None = None
    verification: VerificationHandoff | None = None
    review: ReviewHandoff | None = None
    coordination: CoordinatorHandoff | None = None
    investigation: OperatorHandoff | None = None
    deployment: DeploymentHandoff | None = None


class RuntimeFailure(Exception):
    def __init__(self, code: str, messages: Sequence[ModelMessage] = ()):
        super().__init__(code)
        self.code = code
        self.messages = tuple(messages)


class _RuntimeStop(Exception):
    pass


class _IncompleteSSEStreamError(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _has_chat_finish_reason(normalized_sse: bytes) -> bool:
    if b"finish_reason" not in normalized_sse:
        return False
    for raw_line in normalized_sse.decode("utf-8", errors="ignore").splitlines():
        if not raw_line.startswith("data:") or "finish_reason" not in raw_line:
            continue
        payload = raw_line[5:].strip()
        if not payload or payload == "[DONE]":
            continue
        try:
            parsed = json.loads(payload)
        except ValueError:
            continue
        if isinstance(parsed, dict) and isinstance(choices := parsed.get("choices"), list):
            if any(isinstance(c, dict) and bool(c.get("finish_reason")) for c in choices):
                return True
    return False


class _ObservedSSEStream(httpx.AsyncByteStream):
    """在 HTTP 解压后解析事件和用量，流关闭时记录本次调用。"""

    def __init__(
        self,
        response: httpx.Response,
        *,
        record_id: str,
        record_response: ResponseRecorder,
        stop_reason: Callable[[], str | None] | None,
        api_protocol: ApiProtocol,
        started: float | None = None,
    ) -> None:
        self._response = response
        self._headers = response.headers
        self._record_id = record_id
        self._record_response = record_response
        self._stop_reason = stop_reason
        self._api_protocol = api_protocol
        self._started = started
        self._accumulator = SSEUsageAccumulator()
        self._normalizer = SSEFrameNormalizer()
        self._saw_chat_finish_reason = False
        self._finalized = False

    def diagnostic_summary(self) -> dict[str, Any]:
        return {
            "sse_saw_event": self._accumulator.saw_event,
            "sse_saw_terminal": self._accumulator.saw_terminal,
            "sse_saw_error": self._accumulator.saw_error,
            "sse_error_code": self._accumulator.error_code,
        }

    def _observe_chat_chunk(self, normalized: bytes) -> None:
        if (self._api_protocol == "openai_chat_completions"
                and not self._saw_chat_finish_reason
                and _has_chat_finish_reason(normalized)):
            self._saw_chat_finish_reason = True

    async def __aiter__(self) -> AsyncIterator[bytes]:
        async for chunk in self._response.aiter_bytes():
            if self._stop_reason is not None and (reason := self._stop_reason()):
                raise _RuntimeStop(reason)
            self._accumulator.feed(chunk)
            if self._accumulator.saw_terminal and not self._finalized:
                await self._finalize(strict=True)
            normalized = self._normalizer.feed(chunk)
            if normalized:
                self._observe_chat_chunk(normalized)
                yield normalized
        tail = self._normalizer.finish()
        if not self._finalized:
            await self._finalize(strict=True)
        if tail:
            self._observe_chat_chunk(tail)
            yield tail
        if not self._accumulator.saw_terminal and not self._accumulator.saw_error:
            if self._api_protocol == "openai_responses":
                reason = "empty_stream" if not self._accumulator.saw_event else "stream_incomplete"
                raise _IncompleteSSEStreamError(reason)
            if self._api_protocol == "openai_chat_completions" and not self._saw_chat_finish_reason:
                reason = "empty_stream" if not self._accumulator.saw_event else "stream_incomplete"
                raise _IncompleteSSEStreamError(reason)

    async def aclose(self) -> None:
        try:
            await self._response.aclose()
        finally:
            if not self._finalized:
                await self._finalize(strict=False)

    async def _finalize(self, *, strict: bool) -> None:
        if self._finalized:
            return
        self._finalized = True
        self._accumulator.finish()
        if not strict and not self._accumulator.has_observation(self._headers):
            return
        payload = self._accumulator.extract_payload(self._headers)
        if self._started is not None:
            payload["latency_ms"] = min(86_400_000, max(0, int((time.perf_counter() - self._started) * 1000)))
        if strict:
            try:
                await self._record_response(self._record_id, payload)
            except Exception:
                raise RuntimeFailure("response_record_failed") from None
            return
        await _record_response_shielded(self._record_response, self._record_id, payload, timeout=5.0)


def _is_allowed_function_tool(tool: Any) -> bool:
    if not isinstance(tool, dict):
        return False
    tool_type = tool.get("type")
    if tool_type == "function":
        return True
    return tool_type in (None, "custom") and isinstance(tool.get("name"), str) and isinstance(tool.get("input_schema"), dict)


class _AdmittedTransport(httpx.AsyncBaseTransport):
    def __init__(
        self,
        inner: httpx.AsyncBaseTransport,
        admit_request: RequestAdmission,
        record_response: ResponseRecorder,
        stop_reason: Callable[[], str | None] | None,
        api_protocol: ApiProtocol = "openai_responses",
    ):
        self._inner = inner
        self._admit_request = admit_request
        self._record_response = record_response
        self._stop_reason = stop_reason
        self._api_protocol = api_protocol
        self._last_stream: _ObservedSSEStream | None = None
        self._last_http_status: int | None = None
        self._last_retry_after: float | None = None
        self._turn_state: str | None = None

    def last_diagnostics(self) -> dict[str, Any]:
        summary: dict[str, Any] = {
            "http_status": self._last_http_status,
            "retry_after": self._last_retry_after,
        }
        if self._last_stream is not None:
            summary.update(self._last_stream.diagnostic_summary())
        return summary

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if self._stop_reason is not None and (reason := self._stop_reason()):
            raise _RuntimeStop(reason)
        if self._turn_state and "x-codex-turn-state" not in request.headers:
            request.headers["x-codex-turn-state"] = self._turn_state
        raw = await request.aread()
        if len(raw) > MAX_REQUEST_BYTES:
            raise RuntimeFailure("request_body_too_large")
        if request.method != "POST":
            raise RuntimeFailure("unsupported_model_request")
        body = json.loads(raw)
        # Strict streaming only; hosted tools, background windows and custom cache
        # lifetimes stay outside the versioned price basis used for reservation and cost.
        if (body.get("stream") is not True or body.get("background")
                or any(body.get(name) is not None for name in ("prompt_cache_options", "prompt_cache_retention"))
                or any(not _is_allowed_function_tool(tool) for tool in body.get("tools", []))):
            raise RuntimeFailure("unsupported_model_request")
        digest = "sha256:" + hashlib.sha256(rfc8785.dumps(body)).hexdigest()
        try:
            record_id = await self._admit_request(digest, len(raw))
        except TaskBoundaryError as error:
            raise _RuntimeStop(error.code) from None
        except Exception:
            raise _RuntimeStop("request_admission_denied") from None
        self._last_http_status = None
        self._last_stream = None
        self._last_retry_after = None
        started = time.perf_counter()
        try:
            response = await self._inner.handle_async_request(request)
        except _PRE_DELIVERY_EXCEPTIONS as error:
            latency_ms = min(86_400_000, max(0, int((time.perf_counter() - started) * 1000)))
            await _record_response_shielded(
                self._record_response,
                record_id,
                {"latency_ms": latency_ms, "no_charge_reason": _pre_delivery_no_charge_reason(error)},
                timeout=5.0,
            )
            raise
        if turn_state := response.headers.get("x-codex-turn-state"):
            trimmed_state = turn_state.strip()
            if trimmed_state and len(trimmed_state) <= 4096 and not any(ch in "\r\n\x00" for ch in trimmed_state):
                self._turn_state = trimmed_state
        self._last_http_status = response.status_code
        self._last_retry_after = _parse_retry_after(response.headers) if response.status_code >= 400 else None
        self._last_stream = None
        if response.status_code >= 400 or not is_sse_content_type(response.headers):
            try:
                await response.aread()
            except BaseException:
                await response.aclose()
                raise
            latency_ms = min(86_400_000, max(0, int((time.perf_counter() - started) * 1000)))
            data: dict[str, Any] = {}
            try:
                parsed = response.json()
                if isinstance(parsed, dict):
                    data = parsed
            except (ValueError, UnicodeDecodeError):
                pass
            payload = extract_usage_from_json(response.headers, data)
            payload["latency_ms"] = latency_ms
            if response.status_code >= 400 and not _has_usage_values(payload.get("usage")):
                payload["usage"] = None
                payload["no_charge_reason"] = f"http_{response.status_code}"
            try:
                await self._record_response(record_id, payload)
            except Exception:
                raise RuntimeFailure("response_record_failed") from None
            if response.status_code < 400:
                await response.aclose()
                raise RuntimeFailure("unsupported_model_request")
            return response

        wrapped = _ObservedSSEStream(
            response,
            record_id=record_id,
            record_response=self._record_response,
            stop_reason=self._stop_reason,
            api_protocol=self._api_protocol,
            started=started,
        )
        self._last_stream = wrapped
        headers = response.headers.copy()
        headers.pop("content-encoding", None)
        headers.pop("content-length", None)
        return httpx.Response(
            status_code=response.status_code,
            headers=headers,
            stream=wrapped,
            extensions=response.extensions,
            request=request,
        )

    async def aclose(self) -> None:
        await self._inner.aclose()


def tool_call_frontier(message_history: Sequence[ModelMessage]) -> tuple[list[ToolCallPart], set[str]]:
    returned_ids: set[str] = set()
    for message in reversed(message_history):
        if isinstance(message, ModelResponse):
            return message.tool_calls, returned_ids
        if isinstance(message, ModelRequest):
            returned_ids.update(part.tool_call_id for part in message.parts
                if isinstance(part, (ToolReturnPart, RetryPromptPart)) and part.tool_call_id)
    return [], returned_ids


def _normalize_committed_message(msg: ModelMessage) -> ModelMessage | None:
    if not isinstance(msg, ModelResponse):
        return msg
    if getattr(msg, "state", "complete") != "complete":
        return None
    # 若模型在思考阶段达到单次输出上限，保留已生成的思考内容供续跑接力，不丢弃思考。
    if getattr(msg, "finish_reason", None) == "length" and not msg.tool_calls:
        has_text = any(isinstance(part, TextPart) and bool(part.content and part.content.strip()) for part in msg.parts)
        if not has_text:
            thinking = "\n".join(
                part.content.strip()
                for part in msg.parts
                if isinstance(part, ThinkingPart) and part.content and part.content.strip()
            ).strip()
            if not thinking:
                return None
            if len(thinking) > 32_000:
                thinking = thinking[:12_000] + "\n...[中间部分已折叠]...\n" + thinking[-19_000:]
            return ModelResponse(
                parts=[TextPart(content="【上轮思考内容（因达到模型单次输出上限暂停，请直接基于此思考继续执行）】\n" + thinking)],
                usage=msg.usage,
                model_name=msg.model_name,
                timestamp=msg.timestamp,
            )
    return msg


def _committed_messages(captured: Sequence[ModelMessage], history_length: int) -> tuple[ModelMessage, ...]:
    """Commit completed messages and preserve thinking-only truncated output for seamless continuation."""
    committed: list[ModelMessage] = []
    for msg in captured[history_length:]:
        normalized = _normalize_committed_message(msg)
        if normalized is not None:
            committed.append(normalized)
    return tuple(committed)


async def _emit_safe(callback: StreamEventCallback | None, event: dict[str, Any]) -> None:
    if callback is None:
        return
    try:
        await callback(event)
    except Exception:
        pass


def _resolve_stream_tool_action(tool_name: str) -> str:
    return NAMED_TOOL_ACTIONS.get(tool_name, tool_name)


def _translate_stream_event(
    event: Any,
    tool_started_at: dict[str, float] | None = None,
) -> dict[str, Any] | None:
    if isinstance(event, PartStartEvent):
        part = event.part
        if isinstance(part, ThinkingPart) and part.content:
            return {"kind": "thinking_delta", "text": part.content}
        if isinstance(part, TextPart) and part.content:
            return {"kind": "text_delta", "text": part.content}
        if isinstance(part, ToolCallPart):
            if part.tool_name == "final_result":
                return {"kind": "handoff_started"}
            action = _resolve_stream_tool_action(part.tool_name)
            return {
                "kind": "tool_call",
                "tool_call_id": part.tool_call_id,
                "tool_name": action,
                "tool_status": "streaming",
            }
        return None
    if isinstance(event, PartDeltaEvent):
        delta = event.delta
        if isinstance(delta, ThinkingPartDelta) and delta.content_delta:
            return {"kind": "thinking_delta", "text": delta.content_delta}
        if isinstance(delta, TextPartDelta) and delta.content_delta:
            return {"kind": "text_delta", "text": delta.content_delta}
        return None
    if isinstance(event, PartEndEvent):
        if isinstance(event.part, (ThinkingPart, TextPart)):
            return {"kind": "flush"}
        return None
    if isinstance(event, FunctionToolCallEvent):
        part = event.part
        action = _resolve_stream_tool_action(part.tool_name)
        if tool_started_at is not None and part.tool_call_id:
            tool_started_at[part.tool_call_id] = time.perf_counter()
        arguments_summary = summarize_tool_arguments(action, part.args)
        return {
            "kind": "tool_call",
            "tool_call_id": part.tool_call_id,
            "tool_name": action,
            "tool_status": "executing",
            "arguments_summary": arguments_summary,
        }
    if isinstance(event, FunctionToolResultEvent):
        result = event.part
        started = (
            tool_started_at.pop(result.tool_call_id, None)
            if tool_started_at is not None and result.tool_call_id
            else None
        )
        duration_ms = (
            min(86_400_000, max(0, int((time.perf_counter() - started) * 1000)))
            if started is not None
            else None
        )
        if isinstance(result, ToolReturnPart):
            action = _resolve_stream_tool_action(result.tool_name)
            summary, operation_id = _tool_return_summary(action, result.content)
            output_summary, ok = summarize_tool_output(action, result.content, is_retry=False)
            return {
                "kind": "tool_result",
                "tool_call_id": result.tool_call_id,
                "tool_name": action,
                "tool_status": "returned",
                "operation_id": operation_id,
                "summary": summary,
                "output_summary": output_summary,
                "duration_ms": duration_ms,
                "ok": ok,
            }
        if isinstance(result, RetryPromptPart):
            action = _resolve_stream_tool_action(result.tool_name)
            output_summary, ok = summarize_tool_output(action, result.content, is_retry=True)
            return {
                "kind": "tool_result",
                "tool_call_id": result.tool_call_id,
                "tool_name": action,
                "tool_status": "retry",
                "summary": "tool_arguments_retry",
                "output_summary": output_summary,
                "duration_ms": duration_ms,
                "ok": ok,
            }
        return None
    if isinstance(event, DeferredToolRequestsEvent):
        return {
            "kind": "tool_result",
            "tool_status": "deferred",
            "summary": "agent_operation_waiting",
        }
    return None


def _iter_error_chain(error: BaseException, *, max_depth: int = 5):
    current: BaseException | None = error
    seen: set[int] = set()
    for _ in range(max_depth):
        if current is None or id(current) in seen:
            break
        seen.add(id(current))
        yield current
        current = current.__cause__


def _classify_httpx_error(error: BaseException) -> str | None:
    if isinstance(error, httpx.ConnectTimeout):
        return "connect_timeout"
    if isinstance(error, httpx.ReadTimeout):
        return "read_timeout"
    if isinstance(error, httpx.WriteTimeout):
        return "write_timeout"
    if isinstance(error, httpx.PoolTimeout):
        return "pool_timeout"
    if isinstance(error, httpx.TimeoutException):
        return "timeout"
    if isinstance(error, httpx.RemoteProtocolError):
        return "remote_protocol_error"
    if isinstance(error, (httpx.NetworkError, httpx.ProxyError)):
        return "network_error"
    return None


def _classify_model_api_error(error: ModelAPIError, diagnostics: dict[str, Any]) -> str | None:
    for cause in list(_iter_error_chain(error))[1:]:
        if isinstance(cause, _IncompleteSSEStreamError):
            return cause.reason
        if isinstance(cause, openai.APIStatusError):
            status = getattr(cause, "status_code", None)
            return f"http_{status}" if type(status) is int and status in _RETRYABLE_HTTP_STATUSES else None
        if isinstance(cause, openai.APITimeoutError):
            inner = _classify_httpx_error(cause.__cause__) if cause.__cause__ is not None else None
            return inner or "read_timeout"
        if isinstance(cause, openai.APIConnectionError):
            inner = _classify_httpx_error(cause.__cause__) if cause.__cause__ is not None else None
            return inner or "network_error"
        if (httpx_reason := _classify_httpx_error(cause)) is not None:
            return httpx_reason
    http_status = diagnostics.get("http_status")
    if isinstance(http_status, int) and http_status >= 400 and http_status not in _RETRYABLE_HTTP_STATUSES:
        return None
    message_lower = str(error).lower()
    sse_code = str(diagnostics.get("sse_error_code") or "").lower()
    if any(marker in message_lower or marker in sse_code for marker in _NON_RETRYABLE_API_ERROR_MARKERS):
        return None
    if "empty_stream" in message_lower:
        return "empty_stream"
    if "incomplete" in message_lower:
        if diagnostics.get("sse_saw_event") is False:
            return "empty_stream"
        return "stream_incomplete"
    if diagnostics.get("sse_saw_error") is True or "stream" in message_lower:
        return "stream_error"
    if http_status in _RETRYABLE_HTTP_STATUSES:
        return f"http_{http_status}"
    return "stream_error"


def _classify_retryable_error(error: Exception, transport: _AdmittedTransport | None) -> str | None:
    """将可恢复的网络、瞬时 HTTP 或流中断错误归类为简短脱敏原因码；不可重试返回 None。"""
    if isinstance(error, TimeoutError):
        return None
    for exc in _iter_error_chain(error):
        if isinstance(
            exc,
            (_RuntimeStop, RuntimeFailure, GatewayFailure, UsageLimitExceeded,
             httpx.UnsupportedProtocol, httpx.LocalProtocolError),
        ):
            return None
        if isinstance(exc, _IncompleteSSEStreamError):
            return exc.reason
    if (httpx_reason := _classify_httpx_error(error)) is not None:
        return httpx_reason
    if isinstance(error, (ModelHTTPError, openai.APIStatusError)):
        status = getattr(error, "status_code", None)
        return f"http_{status}" if type(status) is int and status in _RETRYABLE_HTTP_STATUSES else None
    if isinstance(error, openai.APITimeoutError):
        inner = _classify_httpx_error(error.__cause__) if error.__cause__ is not None else None
        return inner or "read_timeout"
    if isinstance(error, openai.APIConnectionError):
        inner = _classify_httpx_error(error.__cause__) if error.__cause__ is not None else None
        return inner or "network_error"
    diagnostics = transport.last_diagnostics() if transport is not None else {}
    if isinstance(error, ModelAPIError):
        return _classify_model_api_error(error, diagnostics)
    if isinstance(error, UnexpectedModelBehavior):
        detail = str(error).lower()
        if "token limit" in detail or "max_tokens" in detail or "length" in detail:
            return None
        http_status = diagnostics.get("http_status")
        if http_status in _RETRYABLE_HTTP_STATUSES:
            return f"http_{http_status}"
        if diagnostics.get("sse_saw_error") is True:
            return "stream_error"
        if diagnostics.get("sse_saw_terminal") is False:
            return "empty_stream" if diagnostics.get("sse_saw_event") is False else "stream_incomplete"
    return None


def _is_incomplete_turn_result(
    result: Any,
    transport: _AdmittedTransport | None,
    api_protocol: ApiProtocol,
) -> bool:
    last_response = next(
        (msg for msg in reversed(result.new_messages()) if isinstance(msg, ModelResponse)),
        None,
    )
    if last_response is None:
        return False
    if getattr(last_response, "state", "complete") != "complete":
        return True
    if transport is None:
        return False
    diagnostics = transport.last_diagnostics()
    if diagnostics.get("sse_saw_terminal") is False:
        if api_protocol in {"anthropic_messages", "openai_responses"}:
            return True
        if diagnostics.get("sse_saw_error") is True or last_response.finish_reason is None:
            return True
        if last_response.tool_calls and last_response.finish_reason != "tool_call":
            return True
    return False


def _is_output_retry_request(msg: ModelMessage) -> bool:
    if not isinstance(msg, ModelRequest) or not msg.parts:
        return False
    return all(isinstance(part, RetryPromptPart) and part.tool_name in (None, "final_result") for part in msg.parts)


def _extract_retry_committed(
    attempt_captured: Sequence[ModelMessage],
    fallback_history: Sequence[ModelMessage],
    *,
    drop_last_response: bool,
    drop_output_retry_tail: bool,
) -> list[ModelMessage]:
    if not attempt_captured:
        return list(fallback_history)
    committed = list(_committed_messages(attempt_captured, 0))
    if len(committed) < len(fallback_history):
        return list(fallback_history)
    if drop_last_response:
        for idx in range(len(committed) - 1, len(fallback_history) - 1, -1):
            if isinstance(committed[idx], ModelResponse):
                committed = committed[:idx]
                break
    if drop_output_retry_tail:
        floor = len(fallback_history)
        while len(committed) > floor:
            tail = committed[-1]
            if isinstance(tail, ModelResponse) and all(tc.tool_name == "final_result" for tc in tail.tool_calls):
                committed.pop()
                continue
            if _is_output_retry_request(tail):
                committed.pop()
                continue
            break
    return committed


def _compute_retry_delay(step_retries: int, transport: _AdmittedTransport | None) -> float:
    retry_after = transport.last_diagnostics().get("retry_after") if transport is not None else None
    if isinstance(retry_after, (int, float)) and math.isfinite(retry_after):
        return min(_RETRY_MAX_DELAY_SECONDS, max(0.0, float(retry_after)))
    base = min(_RETRY_MAX_DELAY_SECONDS, _RETRY_BASE_DELAY_SECONDS * (2 ** max(0, step_retries - 1)))
    jitter = random.uniform(0.0, _RETRY_JITTER_MAX_SECONDS) if _RETRY_JITTER_MAX_SECONDS > 0 else 0.0
    return base + jitter


async def _wait_retry_backoff(
    delay: float,
    *,
    cancel_event: asyncio.Event | None,
    stop_reason: Callable[[], str | None] | None,
) -> None:
    if stop_reason is not None and (reason := stop_reason()):
        raise _RuntimeStop(reason)
    if cancel_event is not None and cancel_event.is_set():
        reason = (stop_reason() if stop_reason is not None else None) or "agent_run_cancelled"
        raise _RuntimeStop(reason)
    if delay <= 0:
        return
    deadline = time.monotonic() + delay
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return
        step = min(0.2, remaining)
        if cancel_event is not None:
            try:
                await asyncio.wait_for(cancel_event.wait(), timeout=step)
            except TimeoutError:
                pass
            else:
                reason = (stop_reason() if stop_reason is not None else None) or "agent_run_cancelled"
                raise _RuntimeStop(reason)
        else:
            await asyncio.sleep(step)
        if stop_reason is not None and (reason := stop_reason()):
            raise _RuntimeStop(reason)


def _build_turn_model(
    *,
    model_name: str,
    base_url: str,
    api_key: SecretStr | None,
    auth_mode: AuthMode | None,
    api_protocol: ApiProtocol,
    request_options: ModelRequestOptions | None,
    max_output_tokens: int,
    has_gateway: bool,
    http_client: httpx.AsyncClient,
    prompt_cache_key: str | None,
) -> tuple[Any, dict[str, Any]]:
    options = request_options or ModelRequestOptions()
    model_settings: dict[str, Any] = {
        "max_tokens": max_output_tokens,
        "parallel_tool_calls": has_gateway,
    }
    if options.temperature is not None:
        model_settings["temperature"] = options.temperature
    if api_protocol == "anthropic_messages":
        raw_api_key = api_key.get_secret_value().strip() if api_key is not None else ""
        anthropic_api_key = (
            None
            if auth_mode == "none" or not raw_api_key or raw_api_key == _NO_AUTH_PLACEHOLDER
            else raw_api_key
        )
        # CloudHelm 结构化输出使用强制 tool_choice（any/tool），Anthropic API 禁止与
        # extended thinking 共存，且非 thinking 模型/兼容代理会拒绝 thinking 字段，故不映射 reasoning_effort。
        model = AnthropicMessagesModel(
            model_name,
            base_url=base_url,
            api_key=anthropic_api_key,
            http_client=http_client,
            default_headers=options.extra_headers or None,
        )
        return model, model_settings

    openai_api_key = api_key.get_secret_value() if api_key is not None else _NO_AUTH_PLACEHOLDER
    if not openai_api_key:
        openai_api_key = _NO_AUTH_PLACEHOLDER
    client_kwargs: dict[str, Any] = {
        "api_key": openai_api_key,
        "base_url": base_url,
        "http_client": http_client,
        "max_retries": 0,
        "timeout": _MODEL_STREAM_TIMEOUT,
    }
    merged_headers = dict(options.extra_headers) if options.extra_headers else {}
    cache_key = prompt_cache_key.strip() if isinstance(prompt_cache_key, str) else ""
    if api_protocol == "openai_responses" and cache_key:
        lower_keys = {k.lower() for k in merged_headers}
        if "session_id" not in lower_keys:
            merged_headers["session_id"] = cache_key
        if "conversation_id" not in lower_keys:
            merged_headers["conversation_id"] = cache_key
    if merged_headers:
        client_kwargs["default_headers"] = merged_headers
    client = AsyncOpenAI(**client_kwargs)
    # DeepSeek 在连续工具调用中要求回传上一轮的 reasoning_content。
    provider = (
        DeepSeekProvider(openai_client=client) if client.base_url.host == "api.deepseek.com"
        else OpenAIProvider(openai_client=client)
    )
    if options.reasoning_effort is not None:
        model_settings["openai_reasoning_effort"] = options.reasoning_effort
    if options.service_tier is not None:
        model_settings["openai_service_tier"] = options.service_tier
    if api_protocol == "openai_chat_completions":
        return OpenAIChatModel(model_name, provider=provider), model_settings
    model = OpenAIResponsesModel(model_name, provider=provider)
    if cache_key:
        model_settings["openai_prompt_cache_key"] = cache_key
    if options.reasoning_effort is not None and options.reasoning_effort != "none":
        model_settings["openai_reasoning_summary"] = "auto"
    if options.send_openai_store is not None:
        model_settings["openai_store"] = options.send_openai_store
    return model, model_settings


async def _run_single_attempt(
    agent: Agent,
    *,
    prompt: str | None,
    message_history: Sequence[ModelMessage],
    deferred_results: DeferredToolResults | None,
    model_settings: dict[str, Any],
    event_stream_handler: Callable[..., Awaitable[None]],
    cancel_event: asyncio.Event | None,
    stop_reason: Callable[[], str | None] | None,
) -> Any:
    coro = agent.run(
        prompt,
        message_history=message_history,
        deferred_tool_results=deferred_results,
        model_settings=model_settings,
        usage_limits=UsageLimits(request_limit=None, output_tokens_limit=None),
        event_stream_handler=event_stream_handler,
    )
    if cancel_event is None:
        return await coro
    run_task = asyncio.create_task(coro)
    cancel_task = asyncio.create_task(cancel_event.wait())
    try:
        done, _ = await asyncio.wait(
            (run_task, cancel_task),
            return_when=asyncio.FIRST_COMPLETED,
        )
        if run_task in done:
            return run_task.result()
        run_task.cancel()
        try:
            await run_task
        except asyncio.CancelledError:
            pass
        except Exception:
            pass
        reason = (stop_reason() if stop_reason is not None else None) or "agent_run_cancelled"
        raise _RuntimeStop(reason)
    finally:
        cancel_task.cancel()
        try:
            await cancel_task
        except asyncio.CancelledError:
            pass
        if not run_task.done():
            run_task.cancel()
            try:
                await run_task
            except BaseException:
                pass


def _build_turn_output(result: Any, initial_history_len: int) -> TurnOutput:
    return TurnOutput(
        tuple(result.all_messages()[initial_history_len:]),
        result.output if isinstance(result.output, DeferredToolRequests) else None,
        handoff=result.output if isinstance(result.output, DevelopmentHandoff) else None,
        verification=result.output if isinstance(result.output, VerificationHandoff) else None,
        review=result.output if isinstance(result.output, ReviewHandoff) else None,
        investigation=result.output if isinstance(result.output, OperatorHandoff) else None,
        deployment=result.output if isinstance(result.output, DeploymentHandoff) else None,
        coordination=result.output if isinstance(result.output, CoordinatorHandoff) else None,
    )


def _validate_deferred_frontier(
    message_history: Sequence[ModelMessage],
    deferred_results: DeferredToolResults | None,
) -> None:
    calls, returned_ids = tool_call_frontier(message_history)
    call_ids = {call.tool_call_id for call in calls}
    if len(call_ids) != len(calls):
        raise RuntimeFailure("deferred_results_incomplete")
    pending_ids = call_ids - returned_ids
    if deferred_results is not None:
        result_ids = set(deferred_results.calls) | set(deferred_results.approvals)
        if (not pending_ids or pending_ids != result_ids
                or set(deferred_results.calls) & set(deferred_results.approvals)):
            raise RuntimeFailure("deferred_results_incomplete")
    elif pending_ids:
        raise RuntimeFailure("deferred_results_required")


async def run_turn(
    *,
    model_name: str,
    base_url: str,
    api_key: SecretStr | None,
    auth_mode: AuthMode | None = None,
    api_protocol: ApiProtocol = "openai_responses",
    request_options: ModelRequestOptions | None = None,
    prompt: str | None,
    message_history: Sequence[ModelMessage],
    max_seconds: float | None = None,
    max_output_tokens: int,
    admit_request: RequestAdmission,
    record_response: ResponseRecorder,
    role: AgentRunRole,
    deferred_results: DeferredToolResults | None = None,
    gateway: ToolGateway | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    instructions: str | None = None,
    stop_reason: Callable[[], str | None] | None = None,
    cancel_event: asyncio.Event | None = None,
    on_stream_event: StreamEventCallback | None = None,
    prompt_cache_key: str | None = None,
) -> TurnOutput:
    """Inputs and history live only in memory; persistence belongs to the caller."""
    attempt_captured: list[ModelMessage] = []
    latest_committed: list[ModelMessage] = list(message_history)
    initial_history_len = len(message_history)
    admitted: _AdmittedTransport | None = None

    def _current_committed() -> tuple[ModelMessage, ...]:
        if attempt_captured:
            captured_all = _committed_messages(attempt_captured, 0)
            if len(captured_all) >= len(latest_committed):
                return captured_all[initial_history_len:]
        return _committed_messages(latest_committed, initial_history_len)

    try:
        _validate_deferred_frontier(message_history, deferred_results)
        base_history = list(repair_messages(message_history, repair_last_response=False))
        initial_history_len = len(base_history)
        latest_committed = list(base_history)
        async with asyncio.timeout(max_seconds):
            admitted = _AdmittedTransport(
                transport or httpx.AsyncHTTPTransport(), admit_request, record_response, stop_reason,
                api_protocol=api_protocol,
            )
            async with httpx.AsyncClient(
                transport=admitted, timeout=_MODEL_STREAM_TIMEOUT, follow_redirects=False,
            ) as http_client:
                model, model_settings = _build_turn_model(
                    model_name=model_name, base_url=base_url, api_key=api_key, auth_mode=auth_mode,
                    api_protocol=api_protocol, request_options=request_options,
                    max_output_tokens=max_output_tokens, has_gateway=gateway is not None,
                    http_client=http_client, prompt_cache_key=prompt_cache_key,
                )
                handoff_type = {
                    "developer": DevelopmentHandoff,
                    "verifier": VerificationHandoff,
                    "reviewer": ReviewHandoff,
                    "coordinator": CoordinatorHandoff,
                    "operator": OperatorHandoff,
                    "deployment_planner": DeploymentHandoff,
                }[role]
                agent = Agent(
                    model, tools=gateway.tools() if gateway else (), instructions=instructions,
                    output_type=[handoff_type, DeferredToolRequests],
                )
                tool_started_at: dict[str, float] = {}

                async def _handle_stream_events(_ctx, event_stream) -> None:
                    async for ev in event_stream:
                        if stop_reason is not None and (reason := stop_reason()):
                            raise _RuntimeStop(reason)
                        try:
                            translated = _translate_stream_event(ev, tool_started_at)
                        except Exception:
                            translated = None
                        if translated is not None:
                            await _emit_safe(on_stream_event, translated)

                current_history = list(base_history)
                current_prompt = prompt
                current_deferred = deferred_results
                step_retries = 0
                total_retries = 0

                while True:
                    prev_responses = sum(1 for msg in current_history if isinstance(msg, ModelResponse))
                    retry_error: Exception | None = None
                    retry_reason: str | None = None
                    drop_last_response = False
                    drop_output_retry_tail = False
                    attempt_captured = []
                    try:
                        with capture_run_messages() as captured:
                            attempt_captured = captured
                            result = await _run_single_attempt(
                                agent,
                                prompt=current_prompt,
                                message_history=current_history,
                                deferred_results=current_deferred,
                                model_settings=model_settings,
                                event_stream_handler=_handle_stream_events,
                                cancel_event=cancel_event,
                                stop_reason=stop_reason,
                            )
                    except Exception as error:
                        if isinstance(error, (_RuntimeStop, RuntimeFailure, GatewayFailure, UsageLimitExceeded, TimeoutError)):
                            raise
                        if stop_reason is not None and (reason := stop_reason()):
                            raise _RuntimeStop(reason) from None
                        if cancel_event is not None and cancel_event.is_set():
                            raise _RuntimeStop("agent_run_cancelled") from None
                        retry_reason = _classify_retryable_error(error, admitted)
                        if retry_reason is None:
                            raise
                        retry_error = error
                        drop_output_retry_tail = isinstance(error, UnexpectedModelBehavior)
                    else:
                        if not _is_incomplete_turn_result(result, admitted, api_protocol):
                            return _build_turn_output(result, initial_history_len)
                        retry_reason = "stream_incomplete"
                        drop_last_response = True

                    had_captured = bool(attempt_captured)
                    committed = _extract_retry_committed(
                        attempt_captured,
                        current_history,
                        drop_last_response=drop_last_response,
                        drop_output_retry_tail=drop_output_retry_tail,
                    )
                    latest_committed = committed
                    attempt_captured = []
                    if stop_reason is not None and (reason := stop_reason()):
                        raise _RuntimeStop(reason)
                    if cancel_event is not None and cancel_event.is_set():
                        raise _RuntimeStop("agent_run_cancelled")
                    committed_responses = sum(1 for msg in committed if isinstance(msg, ModelResponse))
                    if committed_responses > prev_responses:
                        step_retries = 0
                    if step_retries >= MAX_STEP_RETRIES or total_retries >= MAX_RUN_RETRIES:
                        if retry_error is not None:
                            raise retry_error
                        _log_model_failure(None, model_name=model_name, api_protocol=api_protocol, transport=admitted)
                        raise RuntimeFailure("model_request_failed", _committed_messages(latest_committed, initial_history_len))

                    step_retries += 1
                    total_retries += 1
                    current_history = committed
                    calls, returned_ids = tool_call_frontier(current_history)
                    if not ({call.tool_call_id for call in calls} - returned_ids):
                        current_deferred = None
                    if had_captured and current_history and isinstance(current_history[-1], ModelRequest):
                        current_prompt = None
                    delay = _compute_retry_delay(step_retries, admitted)
                    delay_ms = max(0, round(delay * 1000))
                    await _emit_safe(on_stream_event, {
                        "kind": "request_retry",
                        "reason": retry_reason,
                        "attempt": step_retries,
                        "max_attempts": MAX_STEP_RETRIES,
                        "delay_ms": delay_ms,
                    })
                    _log_model_failure(
                        retry_error,
                        model_name=model_name,
                        api_protocol=api_protocol,
                        transport=admitted,
                        event="model_request_retry",
                        retry_reason=retry_reason,
                        attempt=step_retries,
                        max_attempts=MAX_STEP_RETRIES,
                        delay_ms=delay_ms,
                    )
                    await _wait_retry_backoff(delay, cancel_event=cancel_event, stop_reason=stop_reason)
    except TimeoutError:
        return TurnOutput(_current_committed(), None, stop_reason="turn_timeout")
    except _RuntimeStop as error:
        return TurnOutput(_current_committed(), None, stop_reason=str(error))
    except GatewayFailure as error:
        code = str(error)
        if code in {"tool_admission_denied", "agent_run_cancelled", "agent_run_deadline_exceeded", "agent_no_progress"}:
            return TurnOutput(_current_committed(), None, stop_reason=code)
    except UsageLimitExceeded:
        reason = stop_reason() if stop_reason is not None else None
        return TurnOutput(_current_committed(), None, stop_reason=reason or "turn_limit_reached")
    except UnexpectedModelBehavior as error:
        _log_model_failure(error, model_name=model_name, api_protocol=api_protocol, transport=admitted)
        detail = str(error).lower()
        if "token limit" in detail or "max_tokens" in detail or "length" in detail:
            return TurnOutput(_current_committed(), None, stop_reason="agent_output_token_limit")
        code = "model_request_failed"
    except RuntimeFailure as error:
        code = error.code
    except Exception as error:
        _log_model_failure(error, model_name=model_name, api_protocol=api_protocol, transport=admitted)
        code = "model_request_failed"
    # Raise outside the handler so provider, callback, and history exceptions are not chained.
    raise RuntimeFailure(code, _current_committed())


def _log_model_failure(
    error: Exception | None,
    *,
    model_name: str,
    api_protocol: ApiProtocol,
    transport: _AdmittedTransport | None,
    event: str = "model_request_failed",
    retry_reason: str | None = None,
    attempt: int | None = None,
    max_attempts: int | None = None,
    delay_ms: int | None = None,
) -> None:
    """Emit a strictly desensitized JSON diagnostic line (never secrets, headers, or provider text)."""
    try:
        frame_label = None
        if error is not None:
            frames = traceback.extract_tb(error.__traceback__)
            if frames:
                top = frames[-1]
                frame_label = f"{Path(top.filename).name}:{top.lineno}:{top.name}"
        status = getattr(error, "status_code", None) if error is not None else None
        payload: dict[str, Any] = {
            "event": event,
            "time": datetime.now(UTC).isoformat(),
            "model_name": safe_identifier(model_name),
            "api_protocol": api_protocol,
            "error_type": type(error).__name__ if error is not None else None,
            "cause_type": type(error.__cause__).__name__ if error is not None and error.__cause__ is not None else None,
            "error_status_code": status if type(status) is int else None,
            "frame": frame_label,
        }
        if retry_reason is not None:
            payload["retry_reason"] = retry_reason
            payload["attempt"] = attempt
            payload["max_attempts"] = max_attempts
            payload["delay_ms"] = delay_ms
        if transport is not None:
            payload.update(transport.last_diagnostics())
        print(json.dumps(payload, ensure_ascii=False), file=sys.stderr, flush=True)
    except Exception:
        pass
