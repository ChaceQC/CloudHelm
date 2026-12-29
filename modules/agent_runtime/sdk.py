"""流式 PydanticAI 执行入口：装配传输准入与模型客户端，并委托给两层 Harness 步进循环。"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import UTC, datetime
import json
from pathlib import Path
import sys
import traceback
from typing import Any

import httpx
from pydantic import SecretStr
from pydantic_ai import Agent, DeferredToolResults
from pydantic_ai.exceptions import UnexpectedModelBehavior, UsageLimitExceeded
from pydantic_ai.messages import ModelMessage, repair_messages

from modules.tool_gateway.gateway import GatewayFailure, ToolGateway
from packages.contracts.agent.model_configs import ApiProtocol, AuthMode, ModelRequestOptions
from packages.contracts.agent.tool_protocol import AgentRunRole
from .harness_loop import (
    HarnessCallbacks, HarnessRunState, MAX_RUN_RETRIES, MAX_STEP_RETRIES,
    ProgressTracker, build_state_turn_output, run_harness_loop,
)
from .sdk_protocol import (
    CONTINUOUS_CHAT_ROLES, MODEL_STREAM_TIMEOUT, RuntimeFailure, RuntimeStop,
    StreamEventCallback, TurnOutput, build_turn_model, output_type_for_role,
    tool_call_frontier, validate_deferred_frontier,
)
from .sdk_transport import (
    AdmittedTransport, MAX_REQUEST_BYTES, MetricsCallback, ObservedSSEStream,
    RequestAdmission, ResponseRecorder,
)
from .sse_parser import safe_identifier

_AdmittedTransport = AdmittedTransport
_ObservedSSEStream = ObservedSSEStream
_RuntimeStop = RuntimeStop


def _merge_callbacks(
    callbacks: HarnessCallbacks | None, *, stop_reason: Callable[[], str | None] | None,
    cancel_event: asyncio.Event | None, on_stream_event: StreamEventCallback | None,
) -> HarnessCallbacks:
    if callbacks is None:
        return HarnessCallbacks(stop_reason=stop_reason, cancel_event=cancel_event, on_stream_event=on_stream_event)
    merged_stop = callbacks.stop_reason
    if stop_reason is not None and callbacks.stop_reason is not None:
        cb_stop = callbacks.stop_reason
        merged_stop = lambda: cb_stop() or stop_reason()
    elif stop_reason is not None:
        merged_stop = stop_reason
    return replace(
        callbacks,
        stop_reason=merged_stop,
        cancel_event=callbacks.cancel_event or cancel_event,
        on_stream_event=callbacks.on_stream_event or on_stream_event,
    )


async def _execute_turn_client(
    *, state: HarnessRunState, model_name: str, base_url: str, api_key: SecretStr | None,
    auth_mode: AuthMode | None, api_protocol: ApiProtocol, request_options: ModelRequestOptions | None,
    prompt: str | None, max_seconds: float | None, max_output_tokens: int,
    admit_request: RequestAdmission, record_response: ResponseRecorder, role: AgentRunRole,
    deferred_results: DeferredToolResults | None, gateway: ToolGateway | None,
    transport: httpx.AsyncBaseTransport | None, instructions: str | None,
    prompt_cache_key: str | None, context_window_tokens: int | None,
    callbacks: HarnessCallbacks, progress_tracker: ProgressTracker | None,
) -> TurnOutput:
    def _transport_stop() -> str | None:
        if callbacks.stop_reason is not None and (reason := callbacks.stop_reason()):
            return reason
        return progress_tracker.stop_reason() if progress_tracker is not None else None

    async with asyncio.timeout(max_seconds):
        admitted = AdmittedTransport(
            transport or httpx.AsyncHTTPTransport(), admit_request, record_response, _transport_stop,
            api_protocol=api_protocol, context_window_tokens=context_window_tokens, on_metrics=callbacks.on_metrics,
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
                output_type=output_type_for_role(role),
            )
            return await run_harness_loop(
                agent=agent, model_settings=model_settings, model_name=model_name, api_protocol=api_protocol,
                role=role, admitted=admitted, prompt=prompt, state=state, deferred_results=deferred_results,
                context_window_tokens=context_window_tokens, callbacks=callbacks,
                progress_tracker=progress_tracker, log_failure=_log_model_failure,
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
    epoch_id: str | None = None, context_window_tokens: int | None = None,
    initial_context_tokens: int | None = None,
    callbacks: HarnessCallbacks | None = None, progress_tracker: ProgressTracker | None = None,
) -> TurnOutput:
    """在内存中执行流式对话与工具步进循环，持久化由调用方负责。"""
    effective_callbacks = _merge_callbacks(
        callbacks, stop_reason=stop_reason, cancel_event=cancel_event, on_stream_event=on_stream_event,
    )
    initial_ctx = (
        initial_context_tokens
        if type(initial_context_tokens) is int and initial_context_tokens >= 0
        else None
    )
    state = HarnessRunState(
        initial_history_len=len(message_history),
        latest_committed=list(message_history),
        epoch_id=epoch_id,
        pending_context_tokens=initial_ctx,
    )
    try:
        validate_deferred_frontier(message_history, deferred_results)
        base_history = list(repair_messages(message_history, repair_last_response=False))
        if len(base_history) != len(message_history) or any(
            repaired is not orig for repaired, orig in zip(base_history, message_history)
        ):
            state.full_history_replaced = True
        state.initial_history_len = len(base_history)
        state.latest_committed = list(base_history)
        return await _execute_turn_client(
            state=state, model_name=model_name, base_url=base_url, api_key=api_key, auth_mode=auth_mode,
            api_protocol=api_protocol, request_options=request_options, prompt=prompt, max_seconds=max_seconds,
            max_output_tokens=max_output_tokens, admit_request=admit_request, record_response=record_response,
            role=role, deferred_results=deferred_results, gateway=gateway, transport=transport,
            instructions=instructions, prompt_cache_key=prompt_cache_key, context_window_tokens=context_window_tokens,
            callbacks=effective_callbacks, progress_tracker=progress_tracker,
        )
    except TimeoutError:
        return build_state_turn_output(state, progress_tracker, stop_reason="turn_timeout")
    except RuntimeStop as error:
        return build_state_turn_output(state, progress_tracker, stop_reason=str(error))
    except GatewayFailure as error:
        code = str(error)
        if code in {"tool_admission_denied", "agent_run_cancelled", "agent_run_deadline_exceeded", "agent_no_progress"}:
            return build_state_turn_output(state, progress_tracker, stop_reason=code)
    except UsageLimitExceeded:
        reason = effective_callbacks.stop_reason() if effective_callbacks.stop_reason is not None else None
        return build_state_turn_output(state, progress_tracker, stop_reason=reason or "turn_limit_reached")
    except UnexpectedModelBehavior as error:
        _log_model_failure(error, model_name=model_name, api_protocol=api_protocol, transport=state.admitted)
        detail = str(error).lower()
        if "token limit" in detail or "max_tokens" in detail or "length" in detail:
            return build_state_turn_output(state, progress_tracker, stop_reason="agent_output_token_limit")
        code = "model_request_failed"
    except RuntimeFailure as error:
        code = error.code
    except Exception as error:
        _log_model_failure(error, model_name=model_name, api_protocol=api_protocol, transport=state.admitted)
        code = "model_request_failed"
    # 在异常处理器外重新抛出，避免把第三方 SDK 或回调异常链挂到业务异常上。
    raise RuntimeFailure(
        code, state.committed_messages_for_output(),
        epoch_id=state.epoch_id, full_history_replaced=state.full_history_replaced,
    )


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
    "CONTINUOUS_CHAT_ROLES", "HarnessCallbacks", "MAX_REQUEST_BYTES", "MAX_RUN_RETRIES",
    "MAX_STEP_RETRIES", "MetricsCallback", "ProgressTracker", "RequestAdmission",
    "ResponseRecorder", "RuntimeFailure", "StreamEventCallback", "TurnOutput",
    "output_type_for_role", "run_turn", "tool_call_frontier",
]
