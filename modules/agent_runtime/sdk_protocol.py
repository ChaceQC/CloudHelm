"""模型协议适配、流事件转译、消息边界校验与可重试错误归类。"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, replace
import time
from typing import Any

import httpx
import openai
from openai import AsyncOpenAI
from pydantic import SecretStr
from pydantic_ai import DeferredToolRequests, DeferredToolResults
from pydantic_ai.exceptions import ModelAPIError, ModelHTTPError, UnexpectedModelBehavior, UsageLimitExceeded
from pydantic_ai.messages import (
    DeferredToolRequestsEvent, FunctionToolCallEvent, FunctionToolResultEvent, ModelMessage,
    ModelRequest, ModelResponse, PartDeltaEvent, PartEndEvent, PartStartEvent, RetryPromptPart,
    TextPart, TextPartDelta, ThinkingPart, ThinkingPartDelta, ToolCallPart, ToolReturnPart,
)
from pydantic_ai.models.openai import OpenAIChatModel, OpenAIResponsesModel
from pydantic_ai.providers.deepseek import DeepSeekProvider
from pydantic_ai.providers.openai import OpenAIProvider

from modules.tool_gateway.gateway import GatewayFailure
from packages.contracts.agent.deployment_agent import DeploymentHandoff
from packages.contracts.agent.model_configs import ApiProtocol, AuthMode, ModelRequestOptions
from packages.contracts.agent.review_agent import ReviewHandoff
from packages.contracts.agent.tool_protocol import (
    AgentRunRole,
    NAMED_TOOL_ACTIONS,
    NAMED_TOOL_PROTOCOLS,
    ToolDisplayKind,
)
from packages.contracts.agent.verification_agent import VerificationHandoff
from packages.contracts.operations.investigation import OperatorHandoff
from .anthropic_model import AnthropicMessagesModel
from .task_run_detail import _tool_return_summary
from .tool_summaries import summarize_tool_arguments, summarize_tool_output

StreamEventCallback = Callable[[dict[str, Any]], Awaitable[None]]

NO_AUTH_PLACEHOLDER = "cloudhelm-no-auth"
# 流式空闲分块超时：模型持续返回字节、思考或工具调用时不超时，静默满 10 分钟后中断。
MODEL_STREAM_TIMEOUT = httpx.Timeout(connect=30.0, read=600.0, write=60.0, pool=30.0)
RETRYABLE_HTTP_STATUSES = frozenset({
    408, 409, 429, 500, 502, 503, 504, 520, 521, 522, 523, 524, 525, 526, 527, 528, 529,
})
NON_RETRYABLE_API_ERROR_MARKERS = (
    "authentication_error", "permission_error", "invalid_request_error",
    "context_length_exceeded", "insufficient_quota", "not_found_error",
    "request_too_large", "billing_error", "model_not_found", "invalid_api_key",
)
CONTINUOUS_CHAT_ROLES: frozenset[AgentRunRole] = frozenset({
    "developer",
    "subagent_write",
    "subagent_readonly",
})
ROLE_HANDOFF_TYPES: dict[AgentRunRole, type[Any]] = {
    "verifier": VerificationHandoff,
    "reviewer": ReviewHandoff,
    "operator": OperatorHandoff,
    "deployment_planner": DeploymentHandoff,
}
NAMED_TOOL_DISPLAY_KINDS: dict[str, ToolDisplayKind] = {}
for _protocol_tools in NAMED_TOOL_PROTOCOLS.values():
    for _tool in _protocol_tools:
        NAMED_TOOL_DISPLAY_KINDS.setdefault(_tool.model_name, _tool.display_kind)
        NAMED_TOOL_DISPLAY_KINDS.setdefault(_tool.action, _tool.display_kind)


def output_type_for_role(role: AgentRunRole) -> list[Any]:
    """按角色返回输出类型：连续对话角色返回纯文本，专员角色返回结构化结果。"""
    if role in CONTINUOUS_CHAT_ROLES:
        return [str, DeferredToolRequests]
    return [ROLE_HANDOFF_TYPES[role], DeferredToolRequests]


@dataclass(frozen=True)
class TurnOutput:
    messages: tuple[ModelMessage, ...]
    deferred: DeferredToolRequests | None
    assistant_text: str | None = None
    stop_reason: str | None = None
    candidate_operation_id: str | None = None
    epoch_id: str | None = None
    full_history_replaced: bool = False
    consumed_input_ids: tuple[str, ...] = ()
    has_pending_model_switch: bool = False
    tool_calls: int = 0
    repeated_feedback_calls: int = 0
    max_no_progress_calls: int | None = None
    recent_feedback: tuple[dict[str, Any], ...] = ()
    verification: VerificationHandoff | None = None
    review: ReviewHandoff | None = None
    investigation: OperatorHandoff | None = None
    deployment: DeploymentHandoff | None = None


class RuntimeFailure(Exception):
    def __init__(
        self,
        code: str,
        messages: Sequence[ModelMessage] = (),
        *,
        epoch_id: str | None = None,
        full_history_replaced: bool = False,
    ):
        super().__init__(code)
        self.code = code
        self.messages = tuple(messages)
        self.epoch_id = epoch_id
        self.full_history_replaced = full_history_replaced


class RuntimeStop(Exception):
    pass


class IncompleteSSEStreamError(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def tool_call_frontier(message_history: Sequence[ModelMessage]) -> tuple[list[ToolCallPart], set[str]]:
    """找出历史末尾最后一轮模型响应中的工具调用及已返回的工具调用 ID。"""
    returned_ids: set[str] = set()
    for message in reversed(message_history):
        if isinstance(message, ModelResponse):
            return message.tool_calls, returned_ids
        if isinstance(message, ModelRequest):
            returned_ids.update(
                part.tool_call_id for part in message.parts
                if isinstance(part, (ToolReturnPart, RetryPromptPart)) and part.tool_call_id
            )
    return [], returned_ids


def validate_deferred_frontier(
    message_history: Sequence[ModelMessage],
    deferred_results: DeferredToolResults | None,
) -> None:
    """校验待返回工具调用与传入的延迟结果是否一一匹配。"""
    calls, returned_ids = tool_call_frontier(message_history)
    call_ids = {call.tool_call_id for call in calls}
    if len(call_ids) != len(calls):
        raise RuntimeFailure("deferred_results_incomplete")
    pending_ids = call_ids - returned_ids
    if deferred_results is not None:
        result_ids = set(deferred_results.calls) | set(deferred_results.approvals)
        if not pending_ids or pending_ids != result_ids or (set(deferred_results.calls) & set(deferred_results.approvals)):
            raise RuntimeFailure("deferred_results_incomplete")
    elif pending_ids:
        raise RuntimeFailure("deferred_results_required")


def normalize_committed_message(msg: ModelMessage) -> ModelMessage | None:
    """规整单条已完成消息；思考因长度上限截断时转为文本保留给续跑。"""
    if not isinstance(msg, ModelResponse):
        return msg
    if getattr(msg, "state", "complete") != "complete":
        return None
    if getattr(msg, "finish_reason", None) == "length" and not msg.tool_calls:
        has_text = any(isinstance(part, TextPart) and bool(part.content and part.content.strip()) for part in msg.parts)
        if not has_text:
            thinking = "\n".join(
                part.content.strip() for part in msg.parts
                if isinstance(part, ThinkingPart) and part.content and part.content.strip()
            ).strip()
            if not thinking:
                return None
            if len(thinking) > 32_000:
                thinking = thinking[:12_000] + "\n...[中间部分已折叠]...\n" + thinking[-19_000:]
            return ModelResponse(
                parts=[TextPart(content="【上轮思考内容（因达到模型单次输出上限暂停，请直接基于此思考继续执行）】\n" + thinking)],
                usage=msg.usage, model_name=msg.model_name, timestamp=msg.timestamp,
            )
    return msg


def extract_retry_committed(
    attempt_captured: Sequence[ModelMessage],
    fallback_history: Sequence[ModelMessage],
    *,
    drop_last_response: bool = False,
) -> list[ModelMessage]:
    """重试或异常退出时仅清理本轮新增消息，保留此前已提交的历史。"""
    committed = list(fallback_history)
    new_messages = attempt_captured[len(committed):]
    if drop_last_response:
        for idx in range(len(new_messages) - 1, -1, -1):
            msg = new_messages[idx]
            if isinstance(msg, ModelResponse):
                if not any(call.tool_name != "final_result" for call in msg.tool_calls):
                    new_messages = new_messages[:idx]
                break
    for msg in new_messages:
        normalized = normalize_committed_message(msg)
        if normalized is None:
            continue
        # final_result 是 SDK 内部的结构化输出校验，同一消息内可能还包含真正的工具调用或结果。
        parts = [
            part for part in normalized.parts
            if not (isinstance(part, (ToolCallPart, ToolReturnPart, RetryPromptPart)) and part.tool_name in (None, "final_result"))
        ]
        if parts:
            committed.append(normalized if len(parts) == len(normalized.parts) else replace(normalized, parts=parts))
    return committed


def build_turn_output(
    result: Any,
    initial_history_len: int,
    *,
    messages_override: Sequence[ModelMessage] | None = None,
    epoch_id: str | None = None,
    full_history_replaced: bool = False,
    candidate_operation_id: str | None = None,
    consumed_input_ids: Sequence[str] = (),
    has_pending_model_switch: bool = False,
    tool_calls: int = 0,
    repeated_feedback_calls: int = 0,
    max_no_progress_calls: int | None = None,
    recent_feedback: Sequence[dict[str, Any]] = (),
) -> TurnOutput:
    """将 PydanticAI 执行结果封装为统一的 TurnOutput。"""
    output = result.output
    messages = (
        tuple(messages_override)
        if messages_override is not None
        else tuple(result.all_messages()[initial_history_len:])
    )
    return TurnOutput(
        messages,
        output if isinstance(output, DeferredToolRequests) else None,
        assistant_text=output if isinstance(output, str) else None,
        candidate_operation_id=candidate_operation_id,
        epoch_id=epoch_id,
        full_history_replaced=full_history_replaced,
        consumed_input_ids=tuple(consumed_input_ids),
        has_pending_model_switch=has_pending_model_switch,
        tool_calls=tool_calls,
        repeated_feedback_calls=repeated_feedback_calls,
        max_no_progress_calls=max_no_progress_calls,
        recent_feedback=tuple(recent_feedback),
        verification=output if isinstance(output, VerificationHandoff) else None,
        review=output if isinstance(output, ReviewHandoff) else None,
        investigation=output if isinstance(output, OperatorHandoff) else None,
        deployment=output if isinstance(output, DeploymentHandoff) else None,
    )


async def emit_safe(callback: StreamEventCallback | None, event: dict[str, Any]) -> None:
    if callback is None:
        return
    try:
        await callback(event)
    except Exception:
        pass


def resolve_stream_tool_action(tool_name: str) -> str:
    return NAMED_TOOL_ACTIONS.get(tool_name, tool_name)


def resolve_stream_tool_display_kind(tool_name: str) -> ToolDisplayKind:
    return NAMED_TOOL_DISPLAY_KINDS.get(tool_name, "json")


def _translate_part_start(part: Any, *, part_index: int | None = None) -> dict[str, Any] | None:
    extra = {"part_index": part_index} if type(part_index) is int and part_index >= 0 else {}
    if isinstance(part, ThinkingPart) and part.content:
        return {"kind": "thinking_delta", "text": part.content, **extra}
    if isinstance(part, TextPart) and part.content:
        return {"kind": "text_delta", "text": part.content, **extra}
    if isinstance(part, ToolCallPart):
        if part.tool_name == "final_result":
            return {"kind": "handoff_started"}
        action = resolve_stream_tool_action(part.tool_name)
        return {
            "kind": "tool_call",
            "tool_call_id": part.tool_call_id,
            "tool_name": action,
            "action": action,
            "display_kind": resolve_stream_tool_display_kind(part.tool_name),
            "tool_status": "streaming",
        }
    return None


def _translate_tool_result(result: Any, tool_started_at: dict[str, float] | None) -> dict[str, Any] | None:
    started = tool_started_at.pop(result.tool_call_id, None) if tool_started_at is not None and result.tool_call_id else None
    duration_ms = min(86_400_000, max(0, int((time.perf_counter() - started) * 1000))) if started is not None else None
    if isinstance(result, ToolReturnPart):
        action = resolve_stream_tool_action(result.tool_name)
        summary, operation_id = _tool_return_summary(action, result.content)
        output_summary, ok = summarize_tool_output(action, result.content, is_retry=False)
        return {
            "kind": "tool_result",
            "tool_call_id": result.tool_call_id,
            "tool_name": action,
            "action": action,
            "display_kind": resolve_stream_tool_display_kind(result.tool_name),
            "tool_status": "returned",
            "operation_id": operation_id,
            "summary": summary,
            "output_summary": output_summary,
            "duration_ms": duration_ms,
            "ok": ok,
        }
    if isinstance(result, RetryPromptPart):
        raw_name = result.tool_name or ""
        action = resolve_stream_tool_action(raw_name) if raw_name else None
        output_summary, ok = summarize_tool_output(action or "", result.content, is_retry=True)
        return {
            "kind": "tool_result",
            "tool_call_id": result.tool_call_id,
            "tool_name": action,
            "action": action,
            "display_kind": resolve_stream_tool_display_kind(raw_name),
            "tool_status": "retry",
            "summary": "tool_arguments_retry",
            "output_summary": output_summary,
            "duration_ms": duration_ms,
            "ok": ok,
        }
    return None


def _translate_deferred_requests(event: DeferredToolRequestsEvent) -> list[dict[str, Any]]:
    requests = getattr(event, "requests", None)
    calls = [
        part
        for group in (getattr(requests, "calls", None), getattr(requests, "approvals", None))
        if group
        for part in group
        if getattr(part, "tool_call_id", None)
    ]
    if not calls:
        return [{
            "kind": "status",
            "session_state": "waiting_external",
            "summary": "agent_operation_waiting",
        }]
    frames: list[dict[str, Any]] = []
    for part in calls:
        raw_name = getattr(part, "tool_name", None) or ""
        action = resolve_stream_tool_action(raw_name) if raw_name else None
        frames.append({
            "kind": "tool_result",
            "tool_call_id": part.tool_call_id,
            "tool_name": action,
            "action": action,
            "display_kind": resolve_stream_tool_display_kind(raw_name) if raw_name else "json",
            "tool_status": "deferred",
            "summary": "agent_operation_waiting",
        })
    return frames


def translate_stream_events(
    event: Any, tool_started_at: dict[str, float] | None = None,
) -> list[dict[str, Any]]:
    """将 SDK 流事件转为零条或多条前端实时展示事件字典（不发缺 tool_call_id 的 tool_result）。"""
    if isinstance(event, DeferredToolRequestsEvent):
        return _translate_deferred_requests(event)
    if isinstance(event, PartStartEvent):
        translated = _translate_part_start(event.part, part_index=getattr(event, "index", None))
        return [translated] if translated is not None else []
    if isinstance(event, PartDeltaEvent):
        delta = event.delta
        part_index = getattr(event, "index", None)
        extra = {"part_index": part_index} if type(part_index) is int and part_index >= 0 else {}
        if isinstance(delta, ThinkingPartDelta) and delta.content_delta:
            return [{"kind": "thinking_delta", "text": delta.content_delta, **extra}]
        if isinstance(delta, TextPartDelta) and delta.content_delta:
            return [{"kind": "text_delta", "text": delta.content_delta, **extra}]
        return []
    if isinstance(event, PartEndEvent):
        return [{"kind": "flush"}] if isinstance(event.part, (ThinkingPart, TextPart)) else []
    if isinstance(event, FunctionToolCallEvent):
        part = event.part
        action = resolve_stream_tool_action(part.tool_name)
        if tool_started_at is not None and part.tool_call_id:
            tool_started_at[part.tool_call_id] = time.perf_counter()
        return [{
            "kind": "tool_call",
            "tool_call_id": part.tool_call_id,
            "tool_name": action,
            "action": action,
            "display_kind": resolve_stream_tool_display_kind(part.tool_name),
            "tool_status": "executing",
            "arguments_summary": summarize_tool_arguments(action, part.args),
        }]
    if isinstance(event, FunctionToolResultEvent):
        translated = _translate_tool_result(event.part, tool_started_at)
        return [translated] if translated is not None else []
    return []


def translate_stream_event(event: Any, tool_started_at: dict[str, float] | None = None) -> dict[str, Any] | None:
    """将 SDK 流事件转为单条前端实时展示事件字典（兼容调用入口）。"""
    events = translate_stream_events(event, tool_started_at)
    return events[0] if events else None


def _build_anthropic_model(
    *, model_name: str, base_url: str, api_key: SecretStr | None, auth_mode: AuthMode | None,
    options: ModelRequestOptions, http_client: httpx.AsyncClient,
) -> AnthropicMessagesModel:
    raw_api_key = api_key.get_secret_value().strip() if api_key is not None else ""
    anthropic_api_key = (
        None if auth_mode == "none" or not raw_api_key or raw_api_key == NO_AUTH_PLACEHOLDER else raw_api_key
    )
    # 结构化输出依赖强制 tool_choice，Anthropic 禁止与 extended thinking 共存，不映射 reasoning_effort。
    return AnthropicMessagesModel(
        model_name, base_url=base_url, api_key=anthropic_api_key,
        http_client=http_client, default_headers=options.extra_headers or None,
    )


def _build_openai_model(
    *, model_name: str, base_url: str, api_key: SecretStr | None, api_protocol: ApiProtocol,
    options: ModelRequestOptions, model_settings: dict[str, Any], http_client: httpx.AsyncClient,
    prompt_cache_key: str | None,
) -> tuple[Any, dict[str, Any]]:
    openai_api_key = (api_key.get_secret_value() if api_key is not None else NO_AUTH_PLACEHOLDER) or NO_AUTH_PLACEHOLDER
    client_kwargs: dict[str, Any] = {
        "api_key": openai_api_key, "base_url": base_url, "http_client": http_client,
        "max_retries": 0, "timeout": MODEL_STREAM_TIMEOUT,
    }
    merged_headers = dict(options.extra_headers) if options.extra_headers else {}
    cache_key = prompt_cache_key.strip() if isinstance(prompt_cache_key, str) else ""
    if api_protocol == "openai_responses" and cache_key:
        lower_keys = {k.lower() for k in merged_headers}
        merged_headers.setdefault("session_id", cache_key) if "session_id" not in lower_keys else None
        merged_headers.setdefault("conversation_id", cache_key) if "conversation_id" not in lower_keys else None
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


def build_turn_model(
    *, model_name: str, base_url: str, api_key: SecretStr | None, auth_mode: AuthMode | None,
    api_protocol: ApiProtocol, request_options: ModelRequestOptions | None, max_output_tokens: int,
    has_gateway: bool, http_client: httpx.AsyncClient, prompt_cache_key: str | None,
) -> tuple[Any, dict[str, Any]]:
    """按协议类型构造本轮使用的模型客户端与请求参数。"""
    options = request_options or ModelRequestOptions()
    model_settings: dict[str, Any] = {"max_tokens": max_output_tokens, "parallel_tool_calls": has_gateway}
    if options.temperature is not None:
        model_settings["temperature"] = options.temperature
    if api_protocol == "anthropic_messages":
        model = _build_anthropic_model(
            model_name=model_name, base_url=base_url, api_key=api_key,
            auth_mode=auth_mode, options=options, http_client=http_client,
        )
        return model, model_settings
    return _build_openai_model(
        model_name=model_name, base_url=base_url, api_key=api_key, api_protocol=api_protocol,
        options=options, model_settings=model_settings, http_client=http_client, prompt_cache_key=prompt_cache_key,
    )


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
        if isinstance(cause, IncompleteSSEStreamError):
            return cause.reason
        if isinstance(cause, openai.APIStatusError):
            status = getattr(cause, "status_code", None)
            return f"http_{status}" if type(status) is int and status in RETRYABLE_HTTP_STATUSES else None
        if isinstance(cause, openai.APITimeoutError):
            inner = _classify_httpx_error(cause.__cause__) if cause.__cause__ is not None else None
            return inner or "read_timeout"
        if isinstance(cause, openai.APIConnectionError):
            inner = _classify_httpx_error(cause.__cause__) if cause.__cause__ is not None else None
            return inner or "network_error"
        if (httpx_reason := _classify_httpx_error(cause)) is not None:
            return httpx_reason
    http_status = diagnostics.get("http_status")
    if isinstance(http_status, int) and http_status >= 400 and http_status not in RETRYABLE_HTTP_STATUSES:
        return None
    message_lower = str(error).lower()
    sse_code = str(diagnostics.get("sse_error_code") or "").lower()
    if any(marker in message_lower or marker in sse_code for marker in NON_RETRYABLE_API_ERROR_MARKERS):
        return None
    if "empty_stream" in message_lower:
        return "empty_stream"
    if "incomplete" in message_lower:
        return "empty_stream" if diagnostics.get("sse_saw_event") is False else "stream_incomplete"
    if diagnostics.get("sse_saw_error") is True or "stream" in message_lower:
        return "stream_error"
    if http_status in RETRYABLE_HTTP_STATUSES:
        return f"http_{http_status}"
    return "stream_error"


def classify_retryable_error(error: Exception, transport: Any) -> str | None:
    """将可恢复的网络、瞬时 HTTP 或流中断错误归类为简短脱敏原因码；不可重试返回 None。"""
    if isinstance(error, TimeoutError):
        return None
    for exc in _iter_error_chain(error):
        if isinstance(exc, (RuntimeStop, RuntimeFailure, GatewayFailure, UsageLimitExceeded,
                            httpx.UnsupportedProtocol, httpx.LocalProtocolError)):
            return None
        if isinstance(exc, IncompleteSSEStreamError):
            return exc.reason
    if (httpx_reason := _classify_httpx_error(error)) is not None:
        return httpx_reason
    if isinstance(error, (ModelHTTPError, openai.APIStatusError)):
        status = getattr(error, "status_code", None)
        return f"http_{status}" if type(status) is int and status in RETRYABLE_HTTP_STATUSES else None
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
        if http_status in RETRYABLE_HTTP_STATUSES:
            return f"http_{http_status}"
        if diagnostics.get("sse_saw_error") is True:
            return "stream_error"
        if diagnostics.get("sse_saw_terminal") is False:
            return "empty_stream" if diagnostics.get("sse_saw_event") is False else "stream_incomplete"
    return None


def is_incomplete_turn_result(result: Any, transport: Any, api_protocol: ApiProtocol) -> bool:
    """检查模型流式响应是否在完整结束前被截断。"""
    last_response = next((msg for msg in reversed(result.new_messages()) if isinstance(msg, ModelResponse)), None)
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
