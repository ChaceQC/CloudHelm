"""流式 PydanticAI 单轮执行入口：在每次 HTTP 请求前做准入校验，并处理瞬时故障重试。"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
import json
import math
from pathlib import Path
import random
import sys
import time
import traceback
from typing import Any

import httpx
from pydantic import SecretStr
from pydantic_ai import Agent, DeferredToolRequests, DeferredToolResults, capture_run_messages
from pydantic_ai.exceptions import UnexpectedModelBehavior, UsageLimitExceeded
from pydantic_ai.messages import ModelMessage, ModelRequest, ModelResponse, repair_messages
from pydantic_ai.usage import UsageLimits

from modules.tool_gateway.gateway import GatewayFailure, ToolGateway
from packages.contracts.agent.model_configs import ApiProtocol, AuthMode, ModelRequestOptions
from packages.contracts.agent.tool_protocol import AgentRunRole
from .sdk_protocol import (
    MODEL_STREAM_TIMEOUT, ROLE_HANDOFF_TYPES, RuntimeFailure, RuntimeStop, StreamEventCallback,
    TurnOutput, build_turn_model, build_turn_output, classify_retryable_error, emit_safe,
    extract_retry_committed, is_incomplete_turn_result, tool_call_frontier,
    translate_stream_event, validate_deferred_frontier,
)
from .sdk_transport import (
    AdmittedTransport, MAX_REQUEST_BYTES, ObservedSSEStream, RequestAdmission, ResponseRecorder,
)
from .sse_parser import safe_identifier

MAX_STEP_RETRIES = 3
MAX_RUN_RETRIES = 6
_RETRY_BASE_DELAY_SECONDS = 1.0
_RETRY_MAX_DELAY_SECONDS = 30.0
_RETRY_JITTER_MAX_SECONDS = 0.4

_AdmittedTransport = AdmittedTransport
_ObservedSSEStream = ObservedSSEStream
_RuntimeStop = RuntimeStop


@dataclass
class _TurnRetryState:
    latest_committed: list[ModelMessage]
    initial_history_len: int
    attempt_captured: list[ModelMessage] = field(default_factory=list)
    admitted: AdmittedTransport | None = None

    def committed_new_messages(self) -> tuple[ModelMessage, ...]:
        committed = extract_retry_committed(self.attempt_captured, self.latest_committed)
        return tuple(committed[self.initial_history_len:])


def _compute_retry_delay(step_retries: int, transport: AdmittedTransport | None) -> float:
    retry_after = transport.last_diagnostics().get("retry_after") if transport is not None else None
    if isinstance(retry_after, (int, float)) and math.isfinite(retry_after):
        return min(_RETRY_MAX_DELAY_SECONDS, max(0.0, float(retry_after)))
    base = min(_RETRY_MAX_DELAY_SECONDS, _RETRY_BASE_DELAY_SECONDS * (2 ** max(0, step_retries - 1)))
    jitter = random.uniform(0.0, _RETRY_JITTER_MAX_SECONDS) if _RETRY_JITTER_MAX_SECONDS > 0 else 0.0
    return base + jitter


async def _wait_retry_backoff(
    delay: float, *, cancel_event: asyncio.Event | None, stop_reason: Callable[[], str | None] | None,
) -> None:
    if stop_reason is not None and (reason := stop_reason()):
        raise RuntimeStop(reason)
    if cancel_event is not None and cancel_event.is_set():
        raise RuntimeStop((stop_reason() if stop_reason is not None else None) or "agent_run_cancelled")
    if delay <= 0:
        return
    deadline = time.monotonic() + delay
    while (remaining := deadline - time.monotonic()) > 0:
        step = min(0.2, remaining)
        if cancel_event is not None:
            try:
                await asyncio.wait_for(cancel_event.wait(), timeout=step)
            except TimeoutError:
                pass
            else:
                raise RuntimeStop((stop_reason() if stop_reason is not None else None) or "agent_run_cancelled")
        else:
            await asyncio.sleep(step)
        if stop_reason is not None and (reason := stop_reason()):
            raise RuntimeStop(reason)


async def _run_single_attempt(
    agent: Agent, *, prompt: str | None, message_history: Sequence[ModelMessage],
    deferred_results: DeferredToolResults | None, model_settings: dict[str, Any],
    event_stream_handler: Callable[..., Awaitable[None]],
    cancel_event: asyncio.Event | None, stop_reason: Callable[[], str | None] | None,
) -> Any:
    coro = agent.run(
        prompt, message_history=message_history, deferred_tool_results=deferred_results,
        model_settings=model_settings, usage_limits=UsageLimits(request_limit=None, output_tokens_limit=None),
        event_stream_handler=event_stream_handler,
    )
    if cancel_event is None:
        return await coro
    run_task = asyncio.create_task(coro)
    cancel_task = asyncio.create_task(cancel_event.wait())
    try:
        done, _ = await asyncio.wait((run_task, cancel_task), return_when=asyncio.FIRST_COMPLETED)
        if run_task in done:
            return run_task.result()
        run_task.cancel()
        try:
            await run_task
        except (asyncio.CancelledError, Exception):
            pass
        raise RuntimeStop((stop_reason() if stop_reason is not None else None) or "agent_run_cancelled")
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


def _make_stream_handler(
    *, stop_reason: Callable[[], str | None] | None, on_stream_event: StreamEventCallback | None,
) -> Callable[..., Awaitable[None]]:
    tool_started_at: dict[str, float] = {}

    async def _handle_stream_events(_ctx, event_stream) -> None:
        async for ev in event_stream:
            if stop_reason is not None and (reason := stop_reason()):
                raise RuntimeStop(reason)
            try:
                translated = translate_stream_event(ev, tool_started_at)
            except Exception:
                translated = None
            if translated is not None:
                await emit_safe(on_stream_event, translated)

    return _handle_stream_events


async def _execute_single_round(
    *, agent: Agent, model_settings: dict[str, Any], api_protocol: ApiProtocol,
    admitted: AdmittedTransport, state: _TurnRetryState, current_prompt: str | None,
    current_history: list[ModelMessage], current_deferred: DeferredToolResults | None,
    event_handler: Callable[..., Awaitable[None]], cancel_event: asyncio.Event | None,
    stop_reason: Callable[[], str | None] | None,
) -> tuple[Any | None, Exception | None, str | None, bool]:
    state.attempt_captured = []
    try:
        with capture_run_messages() as captured:
            state.attempt_captured = captured
            result = await _run_single_attempt(
                agent, prompt=current_prompt, message_history=current_history,
                deferred_results=current_deferred, model_settings=model_settings,
                event_stream_handler=event_handler, cancel_event=cancel_event, stop_reason=stop_reason,
            )
    except Exception as error:
        if isinstance(error, (RuntimeStop, RuntimeFailure, GatewayFailure, UsageLimitExceeded, TimeoutError)):
            raise
        if stop_reason is not None and (reason := stop_reason()):
            raise RuntimeStop(reason) from None
        if cancel_event is not None and cancel_event.is_set():
            raise RuntimeStop("agent_run_cancelled") from None
        retry_reason = classify_retryable_error(error, admitted)
        if retry_reason is None:
            raise
        return None, error, retry_reason, False

    if not is_incomplete_turn_result(result, admitted, api_protocol):
        return result, None, None, False
    return None, None, "stream_incomplete", True


def _advance_retry_inputs(
    current_history: list[ModelMessage], current_prompt: str | None,
    current_deferred: DeferredToolResults | None, *, had_captured: bool, made_progress: bool,
) -> tuple[str | None, DeferredToolResults | None]:
    calls, returned_ids = tool_call_frontier(current_history)
    if not ({call.tool_call_id for call in calls} - returned_ids):
        current_deferred = None
    elif made_progress:
        # 新工具调用缺少结果时结束本轮，由续跑核对原操作，避免重复执行写入工具。
        raise RuntimeFailure("model_request_failed")
    if had_captured and current_history and isinstance(current_history[-1], ModelRequest):
        current_prompt = None
    return current_prompt, current_deferred


async def _emit_retry_and_backoff(
    *, step_retries: int, retry_error: Exception | None, retry_reason: str, model_name: str,
    api_protocol: ApiProtocol, admitted: AdmittedTransport, on_stream_event: StreamEventCallback | None,
    cancel_event: asyncio.Event | None, stop_reason: Callable[[], str | None] | None,
) -> None:
    delay = _compute_retry_delay(step_retries, admitted)
    delay_ms = max(0, round(delay * 1000))
    await emit_safe(on_stream_event, {
        "kind": "request_retry", "reason": retry_reason,
        "attempt": step_retries, "max_attempts": MAX_STEP_RETRIES, "delay_ms": delay_ms,
    })
    _log_model_failure(
        retry_error, model_name=model_name, api_protocol=api_protocol, transport=admitted,
        event="model_request_retry", retry_reason=retry_reason,
        attempt=step_retries, max_attempts=MAX_STEP_RETRIES, delay_ms=delay_ms,
    )
    await _wait_retry_backoff(delay, cancel_event=cancel_event, stop_reason=stop_reason)


async def _run_retry_loop(
    *, agent: Agent, model_settings: dict[str, Any], model_name: str, api_protocol: ApiProtocol,
    admitted: AdmittedTransport, state: _TurnRetryState, prompt: str | None,
    deferred_results: DeferredToolResults | None, stop_reason: Callable[[], str | None] | None,
    cancel_event: asyncio.Event | None, on_stream_event: StreamEventCallback | None,
) -> TurnOutput:
    event_handler = _make_stream_handler(stop_reason=stop_reason, on_stream_event=on_stream_event)
    current_history = list(state.latest_committed)
    current_prompt, current_deferred = prompt, deferred_results
    step_retries = total_retries = 0

    while True:
        prev_responses = sum(1 for msg in current_history if isinstance(msg, ModelResponse))
        result, retry_error, retry_reason, drop_last_response = await _execute_single_round(
            agent=agent, model_settings=model_settings, api_protocol=api_protocol,
            admitted=admitted, state=state, current_prompt=current_prompt,
            current_history=current_history, current_deferred=current_deferred,
            event_handler=event_handler, cancel_event=cancel_event, stop_reason=stop_reason,
        )
        if result is not None:
            return build_turn_output(result, state.initial_history_len)

        had_captured = bool(state.attempt_captured)
        committed = extract_retry_committed(state.attempt_captured, current_history, drop_last_response=drop_last_response)
        state.latest_committed, state.attempt_captured = committed, []
        if stop_reason is not None and (reason := stop_reason()):
            raise RuntimeStop(reason)
        if cancel_event is not None and cancel_event.is_set():
            raise RuntimeStop("agent_run_cancelled")

        committed_responses = sum(1 for msg in committed if isinstance(msg, ModelResponse))
        if committed_responses > prev_responses:
            step_retries = 0
        if step_retries >= MAX_STEP_RETRIES or total_retries >= MAX_RUN_RETRIES:
            if retry_error is not None:
                raise retry_error
            _log_model_failure(None, model_name=model_name, api_protocol=api_protocol, transport=admitted)
            raise RuntimeFailure("model_request_failed")

        step_retries += 1
        total_retries += 1
        current_history = committed
        current_prompt, current_deferred = _advance_retry_inputs(
            current_history, current_prompt, current_deferred,
            had_captured=had_captured, made_progress=committed_responses > prev_responses,
        )
        await _emit_retry_and_backoff(
            step_retries=step_retries, retry_error=retry_error, retry_reason=retry_reason or "stream_incomplete",
            model_name=model_name, api_protocol=api_protocol, admitted=admitted,
            on_stream_event=on_stream_event, cancel_event=cancel_event, stop_reason=stop_reason,
        )


async def _execute_turn_client(
    *, state: _TurnRetryState, model_name: str, base_url: str, api_key: SecretStr | None,
    auth_mode: AuthMode | None, api_protocol: ApiProtocol, request_options: ModelRequestOptions | None,
    prompt: str | None, max_seconds: float | None, max_output_tokens: int,
    admit_request: RequestAdmission, record_response: ResponseRecorder, role: AgentRunRole,
    deferred_results: DeferredToolResults | None, gateway: ToolGateway | None,
    transport: httpx.AsyncBaseTransport | None, instructions: str | None,
    stop_reason: Callable[[], str | None] | None, cancel_event: asyncio.Event | None,
    on_stream_event: StreamEventCallback | None, prompt_cache_key: str | None,
) -> TurnOutput:
    async with asyncio.timeout(max_seconds):
        admitted = AdmittedTransport(
            transport or httpx.AsyncHTTPTransport(), admit_request, record_response,
            stop_reason, api_protocol=api_protocol,
        )
        state.admitted = admitted
        async with httpx.AsyncClient(transport=admitted, timeout=MODEL_STREAM_TIMEOUT, follow_redirects=False) as http_client:
            model, model_settings = build_turn_model(
                model_name=model_name, base_url=base_url, api_key=api_key, auth_mode=auth_mode,
                api_protocol=api_protocol, request_options=request_options, max_output_tokens=max_output_tokens,
                has_gateway=gateway is not None, http_client=http_client, prompt_cache_key=prompt_cache_key,
            )
            agent = Agent(
                model, tools=gateway.tools() if gateway else (), instructions=instructions,
                output_type=[ROLE_HANDOFF_TYPES[role], DeferredToolRequests],
            )
            return await _run_retry_loop(
                agent=agent, model_settings=model_settings, model_name=model_name, api_protocol=api_protocol,
                admitted=admitted, state=state, prompt=prompt, deferred_results=deferred_results,
                stop_reason=stop_reason, cancel_event=cancel_event, on_stream_event=on_stream_event,
            )


async def run_turn(
    *, model_name: str, base_url: str, api_key: SecretStr | None, auth_mode: AuthMode | None = None,
    api_protocol: ApiProtocol = "openai_responses", request_options: ModelRequestOptions | None = None,
    prompt: str | None, message_history: Sequence[ModelMessage], max_seconds: float | None = None,
    max_output_tokens: int, admit_request: RequestAdmission, record_response: ResponseRecorder,
    role: AgentRunRole, deferred_results: DeferredToolResults | None = None, gateway: ToolGateway | None = None,
    transport: httpx.AsyncBaseTransport | None = None, instructions: str | None = None,
    stop_reason: Callable[[], str | None] | None = None, cancel_event: asyncio.Event | None = None,
    on_stream_event: StreamEventCallback | None = None, prompt_cache_key: str | None = None,
) -> TurnOutput:
    """在内存中执行单轮流式对话，持久化由调用方负责。"""
    state = _TurnRetryState(latest_committed=list(message_history), initial_history_len=len(message_history))
    try:
        validate_deferred_frontier(message_history, deferred_results)
        base_history = list(repair_messages(message_history, repair_last_response=False))
        state.initial_history_len = len(base_history)
        state.latest_committed = list(base_history)
        return await _execute_turn_client(
            state=state, model_name=model_name, base_url=base_url, api_key=api_key, auth_mode=auth_mode,
            api_protocol=api_protocol, request_options=request_options, prompt=prompt, max_seconds=max_seconds,
            max_output_tokens=max_output_tokens, admit_request=admit_request, record_response=record_response,
            role=role, deferred_results=deferred_results, gateway=gateway, transport=transport,
            instructions=instructions, stop_reason=stop_reason, cancel_event=cancel_event,
            on_stream_event=on_stream_event, prompt_cache_key=prompt_cache_key,
        )
    except TimeoutError:
        return TurnOutput(state.committed_new_messages(), None, stop_reason="turn_timeout")
    except RuntimeStop as error:
        return TurnOutput(state.committed_new_messages(), None, stop_reason=str(error))
    except GatewayFailure as error:
        code = str(error)
        if code in {"tool_admission_denied", "agent_run_cancelled", "agent_run_deadline_exceeded", "agent_no_progress"}:
            return TurnOutput(state.committed_new_messages(), None, stop_reason=code)
    except UsageLimitExceeded:
        reason = stop_reason() if stop_reason is not None else None
        return TurnOutput(state.committed_new_messages(), None, stop_reason=reason or "turn_limit_reached")
    except UnexpectedModelBehavior as error:
        _log_model_failure(error, model_name=model_name, api_protocol=api_protocol, transport=state.admitted)
        detail = str(error).lower()
        if "token limit" in detail or "max_tokens" in detail or "length" in detail:
            return TurnOutput(state.committed_new_messages(), None, stop_reason="agent_output_token_limit")
        code = "model_request_failed"
    except RuntimeFailure as error:
        code = error.code
    except Exception as error:
        _log_model_failure(error, model_name=model_name, api_protocol=api_protocol, transport=state.admitted)
        code = "model_request_failed"
    # 在异常处理器外重新抛出，避免把第三方 SDK 或回调异常链挂到业务异常上。
    raise RuntimeFailure(code, state.committed_new_messages())


def _log_model_failure(
    error: Exception | None, *, model_name: str, api_protocol: ApiProtocol,
    transport: AdmittedTransport | None, event: str = "model_request_failed",
    retry_reason: str | None = None, attempt: int | None = None,
    max_attempts: int | None = None, delay_ms: int | None = None,
) -> None:
    """向标准错误输出脱敏 JSON 诊断行，不记录密钥、请求头或响应正文。"""
    try:
        frame_label = None
        if error is not None:
            frames = traceback.extract_tb(error.__traceback__)
            if frames:
                top = frames[-1]
                frame_label = f"{Path(top.filename).name}:{top.lineno}:{top.name}"
        status = getattr(error, "status_code", None) if error is not None else None
        payload: dict[str, Any] = {
            "event": event, "time": datetime.now(UTC).isoformat(),
            "model_name": safe_identifier(model_name), "api_protocol": api_protocol,
            "error_type": type(error).__name__ if error is not None else None,
            "cause_type": type(error.__cause__).__name__ if error is not None and error.__cause__ is not None else None,
            "error_status_code": status if type(status) is int else None, "frame": frame_label,
        }
        if retry_reason is not None:
            payload.update({"retry_reason": retry_reason, "attempt": attempt, "max_attempts": max_attempts, "delay_ms": delay_ms})
        if transport is not None:
            payload.update(transport.last_diagnostics())
        print(json.dumps(payload, ensure_ascii=False), file=sys.stderr, flush=True)
    except Exception:
        pass


__all__ = [
    "MAX_REQUEST_BYTES", "MAX_RUN_RETRIES", "MAX_STEP_RETRIES",
    "RequestAdmission", "ResponseRecorder", "RuntimeFailure",
    "StreamEventCallback", "TurnOutput", "run_turn", "tool_call_frontier",
]
