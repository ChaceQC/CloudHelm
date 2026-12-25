"""Ephemeral streaming PydanticAI turn with admission at each actual HTTP attempt."""

import asyncio
import hashlib
import json
import sys
import time
import traceback
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import rfc8785
from openai import AsyncOpenAI
from pydantic import SecretStr
from pydantic_ai import Agent, DeferredToolRequests, DeferredToolResults, capture_run_messages
from pydantic_ai.exceptions import UnexpectedModelBehavior, UsageLimitExceeded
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


class _ObservedSSEStream(httpx.AsyncByteStream):
    """在 HTTP 解压后解析事件和用量，流关闭时记录本次调用。"""

    def __init__(
        self,
        response: httpx.Response,
        *,
        record_id: str,
        record_response: ResponseRecorder,
        stop_reason: Callable[[], str | None] | None,
        started: float | None = None,
    ) -> None:
        self._response = response
        self._headers = response.headers
        self._record_id = record_id
        self._record_response = record_response
        self._stop_reason = stop_reason
        self._started = started
        self._accumulator = SSEUsageAccumulator()
        self._normalizer = SSEFrameNormalizer()
        self._finalized = False

    def diagnostic_summary(self) -> dict[str, Any]:
        return {
            "sse_saw_event": self._accumulator.saw_event,
            "sse_saw_terminal": self._accumulator.saw_terminal,
            "sse_saw_error": self._accumulator.saw_error,
            "sse_error_code": self._accumulator.error_code,
        }

    async def __aiter__(self) -> AsyncIterator[bytes]:
        async for chunk in self._response.aiter_bytes():
            if self._stop_reason is not None and (reason := self._stop_reason()):
                raise _RuntimeStop(reason)
            self._accumulator.feed(chunk)
            if self._accumulator.saw_terminal and not self._finalized:
                await self._finalize(strict=True)
            normalized = self._normalizer.feed(chunk)
            if normalized:
                yield normalized
        tail = self._normalizer.finish()
        if not self._finalized:
            await self._finalize(strict=True)
        if tail:
            yield tail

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
        task = asyncio.create_task(self._record_response(self._record_id, payload))
        cancelled = False
        try:
            while not task.done():
                try:
                    await asyncio.wait_for(asyncio.shield(task), timeout=5.0)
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
    ):
        self._inner = inner
        self._admit_request = admit_request
        self._record_response = record_response
        self._stop_reason = stop_reason
        self._last_stream: _ObservedSSEStream | None = None
        self._last_http_status: int | None = None
        self._turn_state: str | None = None

    def last_diagnostics(self) -> dict[str, Any]:
        summary: dict[str, Any] = {"http_status": self._last_http_status}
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
        started = time.perf_counter()
        response = await self._inner.handle_async_request(request)
        if turn_state := response.headers.get("x-codex-turn-state"):
            trimmed_state = turn_state.strip()
            if trimmed_state and len(trimmed_state) <= 4096 and not any(ch in "\r\n\x00" for ch in trimmed_state):
                self._turn_state = trimmed_state
        self._last_http_status = response.status_code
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
    captured: list[ModelMessage] = []
    history_length = len(message_history)
    admitted: _AdmittedTransport | None = None
    try:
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
        history_length = len(repair_messages(message_history, repair_last_response=False))
        async with asyncio.timeout(max_seconds):
            admitted = _AdmittedTransport(transport or httpx.AsyncHTTPTransport(), admit_request,
                                           record_response, stop_reason)
            async with httpx.AsyncClient(
                transport=admitted,
                timeout=_MODEL_STREAM_TIMEOUT,
                follow_redirects=False,
            ) as http_client:
                options = request_options or ModelRequestOptions()
                model_settings: dict[str, Any] = {
                    "max_tokens": max_output_tokens,
                    "parallel_tool_calls": gateway is not None,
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
                else:
                    openai_api_key = api_key.get_secret_value() if api_key is not None else _NO_AUTH_PLACEHOLDER
                    if not openai_api_key:
                        openai_api_key = _NO_AUTH_PLACEHOLDER
                    client_kwargs: dict[str, Any] = {
                        "api_key": openai_api_key,
                        "base_url": base_url,
                        "http_client": http_client,
                        "max_retries": 2,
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
                    provider = (DeepSeekProvider(openai_client=client) if client.base_url.host == "api.deepseek.com"
                                else OpenAIProvider(openai_client=client))
                    if options.reasoning_effort is not None:
                        model_settings["openai_reasoning_effort"] = options.reasoning_effort
                    if options.service_tier is not None:
                        model_settings["openai_service_tier"] = options.service_tier
                    if api_protocol == "openai_chat_completions":
                        model = OpenAIChatModel(model_name, provider=provider)
                    else:
                        model = OpenAIResponsesModel(model_name, provider=provider)
                        if cache_key:
                            model_settings["openai_prompt_cache_key"] = cache_key
                        if options.reasoning_effort is not None and options.reasoning_effort != "none":
                            model_settings["openai_reasoning_summary"] = "auto"
                        if options.send_openai_store is not None:
                            model_settings["openai_store"] = options.send_openai_store
                handoff_type = {
                    "developer": DevelopmentHandoff,
                    "verifier": VerificationHandoff,
                    "reviewer": ReviewHandoff,
                    "coordinator": CoordinatorHandoff,
                    "operator": OperatorHandoff,
                    "deployment_planner": DeploymentHandoff,
                }[role]
                agent = Agent(model, tools=gateway.tools() if gateway else (), instructions=instructions,
                              output_type=[handoff_type, DeferredToolRequests])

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

                with capture_run_messages() as captured:
                    coro = agent.run(
                        prompt,
                        message_history=message_history,
                        deferred_tool_results=deferred_results,
                        model_settings=model_settings,
                        usage_limits=UsageLimits(request_limit=None, output_tokens_limit=None),
                        event_stream_handler=_handle_stream_events,
                    )
                    if cancel_event is None:
                        result = await coro
                    else:
                        run_task = asyncio.create_task(coro)
                        cancel_task = asyncio.create_task(cancel_event.wait())
                        try:
                            done, _ = await asyncio.wait(
                                (run_task, cancel_task),
                                return_when=asyncio.FIRST_COMPLETED,
                            )
                            if run_task in done:
                                result = run_task.result()
                            else:
                                run_task.cancel()
                                try:
                                    await run_task
                                except asyncio.CancelledError:
                                    pass
                                except (_RuntimeStop, TimeoutError, GatewayFailure, UsageLimitExceeded, RuntimeFailure):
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
                return TurnOutput(tuple(result.new_messages()),
                                  result.output if isinstance(result.output, DeferredToolRequests) else None,
                                  handoff=result.output if isinstance(result.output, DevelopmentHandoff) else None,
                                  verification=result.output if isinstance(result.output, VerificationHandoff) else None,
                                  review=result.output if isinstance(result.output, ReviewHandoff) else None,
                                  investigation=result.output if isinstance(result.output, OperatorHandoff) else None,
                                  deployment=result.output if isinstance(result.output, DeploymentHandoff) else None,
                                  coordination=result.output if isinstance(result.output, CoordinatorHandoff) else None)
    except TimeoutError:
        return TurnOutput(_committed_messages(captured, history_length), None, stop_reason="turn_timeout")
    except _RuntimeStop as error:
        return TurnOutput(_committed_messages(captured, history_length), None, stop_reason=str(error))
    except GatewayFailure as error:
        code = str(error)
        if code in {"tool_admission_denied", "agent_run_cancelled", "agent_run_deadline_exceeded", "agent_no_progress"}:
            return TurnOutput(_committed_messages(captured, history_length), None, stop_reason=code)
    except UsageLimitExceeded:
        reason = stop_reason() if stop_reason is not None else None
        return TurnOutput(_committed_messages(captured, history_length), None, stop_reason=reason or "turn_limit_reached")
    except UnexpectedModelBehavior as error:
        _log_model_failure(error, model_name=model_name, api_protocol=api_protocol, transport=admitted)
        detail = str(error).lower()
        if "token limit" in detail or "max_tokens" in detail or "length" in detail:
            return TurnOutput(_committed_messages(captured, history_length), None, stop_reason="agent_output_token_limit")
        code = "model_request_failed"
    except RuntimeFailure as error:
        code = error.code
    except Exception as error:
        _log_model_failure(error, model_name=model_name, api_protocol=api_protocol, transport=admitted)
        code = "model_request_failed"
    # Raise outside the handler so provider, callback, and history exceptions are not chained.
    raise RuntimeFailure(code, _committed_messages(captured, history_length))


def _log_model_failure(
    error: Exception,
    *,
    model_name: str,
    api_protocol: ApiProtocol,
    transport: _AdmittedTransport | None,
) -> None:
    """Emit a strictly desensitized JSON diagnostic line (never secrets, headers, or provider text)."""
    try:
        frame_label = None
        frames = traceback.extract_tb(error.__traceback__)
        if frames:
            top = frames[-1]
            frame_label = f"{Path(top.filename).name}:{top.lineno}:{top.name}"
        status = getattr(error, "status_code", None)
        payload: dict[str, Any] = {
            "event": "model_request_failed",
            "time": datetime.now(UTC).isoformat(),
            "model_name": safe_identifier(model_name),
            "api_protocol": api_protocol,
            "error_type": type(error).__name__,
            "cause_type": type(error.__cause__).__name__ if error.__cause__ is not None else None,
            "error_status_code": status if type(status) is int else None,
            "frame": frame_label,
        }
        if transport is not None:
            payload.update(transport.last_diagnostics())
        print(json.dumps(payload, ensure_ascii=False), file=sys.stderr, flush=True)
    except Exception:
        pass
