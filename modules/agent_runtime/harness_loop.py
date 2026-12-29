"""两层 Agent Harness 步进循环：外层连续回合调度与内层 PydanticAI 节点流式推进。"""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field, replace
import hashlib
import json
import math
import random
import time
from typing import Any

import rfc8785
from pydantic_ai import Agent, DeferredToolRequests, DeferredToolResults, capture_run_messages
from pydantic_ai._agent_graph import CallToolsNode, ModelRequestNode, UserPromptNode
from pydantic_ai.exceptions import UsageLimitExceeded
from pydantic_ai.messages import (
    FunctionToolCallEvent, FunctionToolResultEvent, ModelMessage, ModelRequest,
    ModelResponse, RetryPromptPart, ToolReturnPart, UserPromptPart,
)
from pydantic_ai.usage import UsageLimits
from pydantic_graph import End

from modules.common.text_safety import safe_context_text
from modules.tool_gateway.gateway import GatewayFailure
from packages.contracts.agent.model_configs import ApiProtocol
from packages.contracts.agent.tool_protocol import AgentRunRole
from .compaction import compact_messages_if_needed
from .sdk_protocol import (
    CONTINUOUS_CHAT_ROLES, RuntimeFailure, RuntimeStop, StreamEventCallback, TurnOutput,
    build_turn_output, classify_retryable_error, emit_safe, extract_retry_committed,
    is_incomplete_turn_result, resolve_stream_tool_action, resolve_stream_tool_display_kind,
    tool_call_frontier, translate_stream_events,
)
from .sdk_transport import AdmittedTransport, MetricsCallback
from .tool_summaries import summarize_tool_arguments

MAX_STEP_RETRIES = 3
MAX_RUN_RETRIES = 6
_RETRY_BASE_DELAY_SECONDS = 1.0
_RETRY_MAX_DELAY_SECONDS = 30.0
_RETRY_JITTER_MAX_SECONDS = 0.4
_NO_PROGRESS_NUDGE_TEXT = "提示：你已连续多次收到相同的工具结果，请换一种排查思路或修改方案，避免重复相同的调用。"
_WORKSPACE_EDIT_ACTIONS = frozenset({"workspace.create_file", "workspace.apply_patch", "workspace.delete_file"})
_SANDBOX_RESULT_ACTIONS = frozenset({"workspace.run_test", "workspace.run_lint", "workspace.http_probe", "sandbox.exec"})


def _payload_digest(value: Any) -> str:
    try:
        raw = rfc8785.dumps(value)
    except Exception:
        raw = json.dumps(value, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")
    return "sha256:" + hashlib.sha256(raw).hexdigest()


def _normalized_feedback(action: str, result: Any) -> Any:
    if not isinstance(result, dict):
        return result
    if action in _SANDBOX_RESULT_ACTIONS:
        return {k: v for k, v in result.items() if k not in {"started_at", "finished_at", "evidence_digest"}}
    if action == "query_operation":
        return {k: result.get(k) for k in ("operation_id", "state", "execution_state", "result") if k in result}
    if action == "web.search":
        return {
            "status": result.get("status"), "code": result.get("code"), "query": result.get("query"),
            "urls": [item.get("url") for item in (result.get("results") or ()) if isinstance(item, dict)],
        }
    if action == "web.fetch":
        return {
            "status": result.get("status"), "code": result.get("code"),
            "final_url": result.get("final_url") or result.get("url"),
            "status_code": result.get("status_code"), "truncated": result.get("truncated"),
            "text_digest": _payload_digest(result.get("text", "")),
        }
    return result


def _candidate_op_from_result(action: str, result: Any) -> tuple[bool, str | None]:
    """判断工具结果是否更新或失效候选冻结操作，返回 (是否更新, 最新操作 ID)。"""
    if not isinstance(result, dict):
        return False, None
    if action in {"await_operation", "query_operation"}:
        op_id = result.get("operation_id")
        registration = result.get("registration")
        if not isinstance(registration, dict) and isinstance(result.get("result"), dict):
            registration = result["result"].get("registration")
        if (isinstance(op_id, str) and op_id.startswith("workspace-candidate-")
                and isinstance(registration, dict) and registration.get("applicable") is True):
            return True, op_id
    elif action in _WORKSPACE_EDIT_ACTIONS and result.get("status") == "applied":
        return True, None
    return False, None


class ProgressTracker:
    """追踪工具调用进展、无进展计数、单次纠偏提醒以及生效的候选冻结操作。"""

    def __init__(self, max_no_progress_calls: int) -> None:
        self.limit = max_no_progress_calls
        self.repeated = 0
        self.calls = 0
        self.seen: set[str] = set()
        self.feedback: deque[dict[str, Any]] = deque(maxlen=4)
        self.candidate_operation_id: str | None = None
        self._nudged = False
        self._observed_call_ids: set[str] = set()

    def observe(self, name: str, arguments: dict[str, Any], tool_call_id: str, result: Any) -> None:
        action = resolve_stream_tool_action(name)
        digest = _payload_digest(result)
        fingerprint = _payload_digest([action, arguments, _normalized_feedback(action, result)])
        self.repeated = self.repeated + 1 if fingerprint in self.seen else 0
        self.seen.add(fingerprint)
        self.calls += 1
        if tool_call_id:
            self._observed_call_ids.add(tool_call_id)
        changed, candidate_op = _candidate_op_from_result(action, result)
        if changed:
            self.candidate_operation_id = candidate_op
        entry: dict[str, Any] = {"tool": action, "tool_call_id": tool_call_id, "result_digest": digest}
        if isinstance(result, dict):
            if isinstance(status := (result.get("status") or result.get("state")), str) and status:
                entry["status"] = status
            if isinstance(code := result.get("code"), str) and code:
                entry["code"] = code
        raw_path = (
            result.get("path") if isinstance(result, dict) and isinstance(result.get("path"), str) and result["path"]
            else arguments.get("path") if isinstance(arguments, dict) and isinstance(arguments.get("path"), str) and arguments["path"]
            else None
        )
        if raw_path:
            entry["path"] = safe_context_text(raw_path)[:256]
        self.feedback.append(entry)

    def observe_stream_result(self, name: str, arguments: dict[str, Any], tool_call_id: str, result: Any) -> None:
        if tool_call_id and tool_call_id in self._observed_call_ids:
            return
        self.observe(name, arguments, tool_call_id, result)

    def should_nudge(self) -> bool:
        if not self._nudged and self.repeated > 0 and self.repeated == self.limit - 1:
            self._nudged = True
            return True
        return False

    def stop_reason(self) -> str | None:
        return "agent_no_progress" if self.repeated >= self.limit else None


@dataclass(frozen=True, slots=True)
class HarnessCallbacks:
    stop_reason: Callable[[], str | None] | None = None
    cancel_event: asyncio.Event | None = None
    interrupt_event: asyncio.Event | None = None
    has_interrupt_steer: Callable[[], Awaitable[bool]] | None = None
    pull_steers: Callable[[], Awaitable[tuple[Sequence[Any], Sequence[Any], bool]]] | None = None
    pull_next_queue: Callable[[], Awaitable[tuple[Any | None, Sequence[Any], bool]]] | None = None
    on_stream_event: StreamEventCallback | None = None
    on_turn_item: Callable[[str, dict[str, Any]], Awaitable[None]] | None = None
    on_tool_io_call: Callable[[dict[str, Any]], Awaitable[bool]] | None = None
    on_tool_io_result: Callable[[dict[str, Any]], Awaitable[bool]] | None = None
    on_metrics: MetricsCallback | None = None
    current_request_sequence: Callable[[], int] | None = None
    on_step_archived: Callable[[], Awaitable[None]] | None = None
    on_step_turns_archived: Callable[[Sequence[tuple[str, dict[str, Any]]]], Awaitable[None]] | None = None


@dataclass
class HarnessRunState:
    initial_history_len: int
    latest_committed: list[ModelMessage]
    epoch_id: str | None = None
    full_history_replaced: bool = False
    consumed_input_ids: list[str] = field(default_factory=list)
    has_pending_model_switch: bool = False
    candidate_operation_id: str | None = None
    pending_context_tokens: int | None = None
    step_request_sequence: int = 0
    attempt_captured: list[ModelMessage] = field(default_factory=list)
    admitted: AdmittedTransport | None = None

    def effective_epoch_id(self) -> str:
        return self.epoch_id or "epoch-0"

    def record_consumed_input(self, input_id: Any) -> None:
        if isinstance(input_id, str) and input_id and input_id not in self.consumed_input_ids:
            self.consumed_input_ids.append(input_id)

    def committed_messages_for_output(self) -> tuple[ModelMessage, ...]:
        committed = extract_retry_committed(self.attempt_captured, self.latest_committed)
        return tuple(committed) if self.full_history_replaced else tuple(committed[self.initial_history_len:])


class _SteerInterrupt(Exception):
    def __init__(self, committed_history: list[ModelMessage]) -> None:
        super().__init__("steer_interrupt")
        self.committed_history = committed_history


def _input_field(item: Any, name: str, default: Any = None) -> Any:
    return item.get(name, default) if isinstance(item, dict) else getattr(item, name, default)


def _join_input_contents(items: Sequence[Any]) -> str:
    return "\n\n".join(part for item in items if (part := str(_input_field(item, "content", "") or "")))


def _resolve_stop_reason(callbacks: HarnessCallbacks, tracker: ProgressTracker | None) -> str | None:
    if callbacks.stop_reason is not None and (reason := callbacks.stop_reason()):
        return reason
    if tracker is not None and (reason := tracker.stop_reason()):
        return reason
    return "agent_run_cancelled" if callbacks.cancel_event is not None and callbacks.cancel_event.is_set() else None


def _check_stop(callbacks: HarnessCallbacks, tracker: ProgressTracker | None) -> None:
    if reason := _resolve_stop_reason(callbacks, tracker):
        raise RuntimeStop(reason)


async def _drain_task(task: asyncio.Task[Any] | None) -> None:
    if task is None:
        return
    if not task.done():
        task.cancel()
    try:
        await task
    except BaseException:
        pass


async def _cancel_stream_and_task(request_stream: Any, next_task: asyncio.Task[Any] | None) -> None:
    try:
        await request_stream.cancel()
    except Exception:
        pass
    await _drain_task(next_task)


async def _emit_turn_item_safe(
    callback: Callable[[str, dict[str, Any]], Awaitable[None]] | None, kind: str, payload: dict[str, Any],
) -> bool:
    if callback is None:
        return False
    try:
        await callback(kind, payload)
        return True
    except Exception:
        return False


async def _invoke_tool_io_safe(
    callback: Callable[[dict[str, Any]], Awaitable[bool]] | None, payload: dict[str, Any],
) -> bool:
    if callback is None:
        return False
    try:
        return bool(await callback(payload))
    except Exception:
        return False


def _translate_all_safe(event: Any, tool_started_at: dict[str, float]) -> list[dict[str, Any]]:
    try:
        return translate_stream_events(event, tool_started_at)
    except Exception:
        return []


def _resolve_request_sequence(callbacks: HarnessCallbacks, state: HarnessRunState) -> int:
    if callbacks.current_request_sequence is not None:
        try:
            seq = callbacks.current_request_sequence()
            if type(seq) is int and seq >= 1:
                return seq
        except Exception:
            pass
    return max(1, state.step_request_sequence)


async def _invoke_step_archived_safe(callback: Callable[[], Awaitable[None]] | None) -> None:
    if callback is None:
        return
    try:
        await callback()
    except Exception:
        return


async def _emit_consumed_inputs(
    items: Sequence[Any], pending: Sequence[Any], callbacks: HarnessCallbacks, state: HarnessRunState,
) -> None:
    for item in items:
        state.record_consumed_input(_input_field(item, "input_id"))
        await emit_safe(callbacks.on_stream_event, {
            "kind": "user_message", "text": _input_field(item, "content", ""),
            "input_id": _input_field(item, "input_id"),
            "input_mode": _input_field(item, "mode"), "input_state": _input_field(item, "state"),
        })
    await emit_safe(callbacks.on_stream_event, {"kind": "input_queue", "pending_inputs": list(pending)})


def _append_request_parts(node: ModelRequestNode[Any, Any], extra_parts: Sequence[UserPromptPart]) -> None:
    if not extra_parts:
        return
    if isinstance(node.request.parts, list):
        node.request.parts.extend(extra_parts)
    else:
        node.request.parts = [*node.request.parts, *extra_parts]


async def _pull_and_inject_steers(
    node: ModelRequestNode[Any, Any], callbacks: HarnessCallbacks, state: HarnessRunState,
) -> tuple[int, bool]:
    if callbacks.pull_steers is None or getattr(node, "_resume_suspended", None) is not None:
        return 0, False
    steers, pending, requires_new_run = await callbacks.pull_steers()
    if requires_new_run:
        state.has_pending_model_switch = True
    if not steers:
        return 0, requires_new_run
    extra_parts = [
        UserPromptPart(content=content)
        for item in steers
        if isinstance(content := _input_field(item, "content"), str) and content
    ]
    _append_request_parts(node, extra_parts)
    await _emit_consumed_inputs(steers, pending, callbacks, state)
    return len(steers), requires_new_run


def _snapshot_before_request(history: Sequence[ModelMessage], node: ModelRequestNode[Any, Any]) -> list[ModelMessage]:
    committed = list(history)
    if getattr(node, "_resume_suspended", None) is None and node.request.parts:
        committed.append(replace(node.request, parts=list(node.request.parts)))
    return committed


def _merge_interrupt_prompt(
    interrupted_history: list[ModelMessage],
    next_prompt: str,
) -> tuple[list[ModelMessage], str | None]:
    """流式打断后若末尾已是未获回复的 ModelRequest，将新引导并入其中，避免连续两条 user 消息。"""
    if not interrupted_history:
        return [], next_prompt
    last = interrupted_history[-1]
    if not isinstance(last, ModelRequest) or not last.parts:
        return interrupted_history, next_prompt
    parts = list(last.parts)
    for idx in range(len(parts) - 1, -1, -1):
        part = parts[idx]
        if isinstance(part, UserPromptPart) and isinstance(part.content, str):
            combined = f"{part.content}\n\n{next_prompt}" if part.content.strip() else next_prompt
            parts[idx] = replace(part, content=combined)
            updated = [*interrupted_history[:-1], replace(last, parts=parts)]
            return updated, None
    parts.append(UserPromptPart(content=next_prompt))
    updated = [*interrupted_history[:-1], replace(last, parts=parts)]
    return updated, None


def _response_is_complete(response: ModelResponse, admitted: AdmittedTransport | None, api_protocol: ApiProtocol) -> bool:
    if getattr(response, "state", "complete") != "complete":
        return False
    if admitted is None:
        return True
    diag = admitted.last_diagnostics()
    if diag.get("sse_saw_terminal") is False:
        if api_protocol in {"anthropic_messages", "openai_responses"}:
            return False
        if diag.get("sse_saw_error") is True or response.finish_reason is None:
            return False
    return True


def _refresh_context_tokens(state: HarnessRunState, admitted: AdmittedTransport | None) -> None:
    metrics = admitted.last_metrics() if admitted is not None else None
    if isinstance(metrics, dict) and metrics.get("live") is False:
        ctx_tokens = metrics.get("context_tokens")
        if type(ctx_tokens) is int and ctx_tokens >= 0:
            state.pending_context_tokens = ctx_tokens


def _tracker_fields(state: HarnessRunState, tracker: ProgressTracker | None) -> dict[str, Any]:
    if tracker is None:
        return {
            "candidate_operation_id": state.candidate_operation_id, "tool_calls": 0,
            "repeated_feedback_calls": 0, "max_no_progress_calls": None, "recent_feedback": (),
        }
    return {
        "candidate_operation_id": tracker.candidate_operation_id, "tool_calls": tracker.calls,
        "repeated_feedback_calls": tracker.repeated, "max_no_progress_calls": tracker.limit,
        "recent_feedback": tuple(tracker.feedback),
    }


def build_state_turn_output(
    state: HarnessRunState, tracker: ProgressTracker | None, *,
    stop_reason: str | None = None, messages: Sequence[ModelMessage] | None = None,
) -> TurnOutput:
    """根据当前已提交状态构造 TurnOutput，用于打断、取消、切模型或异常收尾。"""
    if messages is not None:
        out_messages = tuple(messages) if state.full_history_replaced else tuple(messages[state.initial_history_len:])
    else:
        out_messages = state.committed_messages_for_output()
    return TurnOutput(
        out_messages, None, stop_reason=stop_reason, epoch_id=state.epoch_id,
        full_history_replaced=state.full_history_replaced, consumed_input_ids=tuple(state.consumed_input_ids),
        has_pending_model_switch=state.has_pending_model_switch, **_tracker_fields(state, tracker),
    )


async def _prepare_model_request_node(
    node: ModelRequestNode[Any, Any], agent_run: Any, *, callbacks: HarnessCallbacks,
    state: HarnessRunState, tracker: ProgressTracker | None, context_window_tokens: int | None,
) -> list[ModelMessage]:
    _check_stop(callbacks, tracker)
    await _pull_and_inject_steers(node, callbacks, state)
    if tracker is not None and tracker.should_nudge() and getattr(node, "_resume_suspended", None) is None:
        _append_request_parts(node, (UserPromptPart(content=_NO_PROGRESS_NUDGE_TEXT),))
    compacted, new_epoch, did_compact = compact_messages_if_needed(
        agent_run.ctx.state.message_history, epoch_id=state.effective_epoch_id(),
        last_context_tokens=state.pending_context_tokens, context_window_tokens=context_window_tokens,
    )
    if did_compact:
        agent_run.ctx.state.message_history[:] = compacted
        state.epoch_id = new_epoch
        state.full_history_replaced = True
        state.latest_committed = list(compacted)
        state.pending_context_tokens = None
    if callbacks.interrupt_event is not None:
        callbacks.interrupt_event.clear()
    if callbacks.has_interrupt_steer is not None and await callbacks.has_interrupt_steer():
        pulled_count, requires_new_run = await _pull_and_inject_steers(node, callbacks, state)
        if pulled_count == 0 and requires_new_run:
            raise _SteerInterrupt(_snapshot_before_request(agent_run.ctx.state.message_history, node))
    return _snapshot_before_request(agent_run.ctx.state.message_history, node)


async def _record_stream_event(
    ev: Any, *, tool_started_at: dict[str, float], callbacks: HarnessCallbacks,
    state: HarnessRunState, thinking_by_part: dict[int, list[str]], text_by_part: dict[int, list[str]],
) -> None:
    events = _translate_all_safe(ev, tool_started_at)
    if not events:
        return
    req_seq = _resolve_request_sequence(callbacks, state)
    for translated in events:
        kind = translated.get("kind")
        if kind in {"thinking_delta", "text_delta"} and isinstance(translated.get("text"), str):
            raw_idx = translated.get("part_index")
            part_index = raw_idx if type(raw_idx) is int and raw_idx >= 0 else 0
            translated = {**translated, "request_sequence": req_seq, "part_index": part_index}
            target = thinking_by_part if kind == "thinking_delta" else text_by_part
            target.setdefault(part_index, []).append(translated["text"])
        await emit_safe(callbacks.on_stream_event, translated)


async def _consume_request_stream(
    request_stream: Any, *, committed_on_interrupt: list[ModelMessage], callbacks: HarnessCallbacks,
    state: HarnessRunState, tracker: ProgressTracker | None, tool_started_at: dict[str, float],
) -> tuple[list[tuple[int, str]], list[tuple[int, str]]]:
    thinking_by_part: dict[int, list[str]] = {}
    text_by_part: dict[int, list[str]] = {}
    stream_iter = aiter(request_stream)
    cancel_task = asyncio.create_task(callbacks.cancel_event.wait()) if callbacks.cancel_event is not None else None
    interrupt_task = (
        asyncio.create_task(callbacks.interrupt_event.wait())
        if callbacks.interrupt_event is not None and callbacks.has_interrupt_steer is not None else None
    )
    next_task: asyncio.Task[Any] | None = None
    try:
        while True:
            _check_stop(callbacks, tracker)
            if next_task is None:
                next_task = asyncio.create_task(anext(stream_iter))
            waiters = {t for t in (next_task, cancel_task, interrupt_task) if t is not None}
            done, _ = await asyncio.wait(waiters, return_when=asyncio.FIRST_COMPLETED)
            if cancel_task is not None and cancel_task in done:
                await _cancel_stream_and_task(request_stream, next_task)
                next_task = None
                raise RuntimeStop(_resolve_stop_reason(callbacks, tracker) or "agent_run_cancelled")
            if interrupt_task is not None and interrupt_task in done:
                assert callbacks.interrupt_event is not None and callbacks.has_interrupt_steer is not None
                callbacks.interrupt_event.clear()
                if await callbacks.has_interrupt_steer():
                    await _cancel_stream_and_task(request_stream, next_task)
                    next_task = None
                    raise _SteerInterrupt(committed_on_interrupt)
                interrupt_task = asyncio.create_task(callbacks.interrupt_event.wait())
                if next_task not in done:
                    continue
            if next_task in done:
                try:
                    ev = next_task.result()
                except StopAsyncIteration:
                    next_task = None
                    break
                next_task = None
                await _record_stream_event(
                    ev, tool_started_at=tool_started_at, callbacks=callbacks, state=state,
                    thinking_by_part=thinking_by_part, text_by_part=text_by_part,
                )
    finally:
        for task in (next_task, cancel_task, interrupt_task):
            await _drain_task(task)
    thinking_parts = [
        (part_idx, text)
        for part_idx, chunks in thinking_by_part.items()
        if (text := "".join(chunks).strip())
    ]
    text_parts = [
        (part_idx, text)
        for part_idx, chunks in text_by_part.items()
        if (text := "".join(chunks).strip())
    ]
    return thinking_parts, text_parts


async def _handle_model_request_node(
    node: ModelRequestNode[Any, Any], agent_run: Any, *, callbacks: HarnessCallbacks,
    state: HarnessRunState, tracker: ProgressTracker | None, admitted: AdmittedTransport | None,
    api_protocol: ApiProtocol, context_window_tokens: int | None, tool_started_at: dict[str, float],
) -> Any:
    committed_on_interrupt = await _prepare_model_request_node(
        node, agent_run, callbacks=callbacks, state=state, tracker=tracker, context_window_tokens=context_window_tokens,
    )
    state.step_request_sequence += 1
    async with node.stream(agent_run.ctx) as request_stream:
        thinking_parts, text_parts = await _consume_request_stream(
            request_stream, committed_on_interrupt=committed_on_interrupt, callbacks=callbacks,
            state=state, tracker=tracker, tool_started_at=tool_started_at,
        )
        response = request_stream.response
    _refresh_context_tokens(state, admitted)
    if _response_is_complete(response, admitted, api_protocol):
        step_req_seq = _resolve_request_sequence(callbacks, state)
        step_turns: list[tuple[str, dict[str, Any]]] = [
            ("thinking", {"text": thinking_text, "request_sequence": step_req_seq, "part_index": part_index})
            for part_index, thinking_text in thinking_parts
        ] + [
            ("assistant_text", {"text": assistant_text, "request_sequence": step_req_seq, "part_index": part_index})
            for part_index, assistant_text in text_parts
        ]
        if callbacks.on_step_turns_archived is not None:
            try:
                await callbacks.on_step_turns_archived(step_turns)
            except Exception:
                pass
        else:
            await emit_safe(callbacks.on_stream_event, {"kind": "flush"})
            for kind, payload in step_turns:
                await _emit_turn_item_safe(callbacks.on_turn_item, kind, payload)
            await _invoke_step_archived_safe(callbacks.on_step_archived)
    return await agent_run.next(node)


async def _handle_tool_result_event(
    part: Any, *, args_dict: dict[str, Any], translated: dict[str, Any] | None,
    callbacks: HarnessCallbacks, state: HarnessRunState, tracker: ProgressTracker | None,
) -> None:
    raw_name = getattr(part, "tool_name", None) or ""
    action = resolve_stream_tool_action(raw_name) if raw_name else ""
    display_kind = resolve_stream_tool_display_kind(raw_name)
    call_id = getattr(part, "tool_call_id", None) or ""
    if isinstance(part, ToolReturnPart):
        if tracker is not None:
            tracker.observe_stream_result(action, args_dict, call_id, part.content)
        else:
            changed, candidate_op = _candidate_op_from_result(action, part.content)
            if changed:
                state.candidate_operation_id = candidate_op
    if not isinstance(part, (ToolReturnPart, RetryPromptPart)):
        return
    has_full_io = False
    if call_id and callbacks.on_tool_io_result is not None:
        has_full_io = await _invoke_tool_io_safe(callbacks.on_tool_io_result, {
            "tool_call_id": call_id,
            "tool_name": raw_name or action,
            "action": action or raw_name,
            "display_kind": display_kind,
            "arguments": args_dict,
            "output": part.content,
            "ok": translated.get("ok") if translated else None,
            "duration_ms": translated.get("duration_ms") if translated else None,
        })
        if has_full_io and translated is not None:
            translated["has_full_io"] = True
    if callbacks.on_turn_item is not None:
        await _emit_turn_item_safe(callbacks.on_turn_item, "tool_call", {
            "tool_call_id": call_id or None,
            "tool_name": raw_name or None,
            "action": action or None,
            "display_kind": display_kind,
            "tool_status": translated.get("tool_status") if translated else None,
            "operation_id": translated.get("operation_id") if translated else None,
            "summary": translated.get("summary") if translated else None,
            "arguments_summary": summarize_tool_arguments(action, args_dict),
            "output_summary": translated.get("output_summary") if translated else None,
            "has_full_io": has_full_io,
            "duration_ms": translated.get("duration_ms") if translated else None,
            "ok": translated.get("ok") if translated else None,
        })


async def _handle_tool_event(
    ev: Any, *, call_args_by_id: dict[str, dict[str, Any]], tool_started_at: dict[str, float],
    callbacks: HarnessCallbacks, state: HarnessRunState, tracker: ProgressTracker | None,
) -> None:
    raw_call_args: Any = None
    if isinstance(ev, FunctionToolCallEvent) and ev.part.tool_call_id:
        try:
            parsed_args = ev.part.args_as_dict()
            call_args_by_id[ev.part.tool_call_id] = parsed_args
            raw_call_args = parsed_args
        except Exception:
            call_args_by_id.setdefault(ev.part.tool_call_id, {})
            raw_call_args = ev.part.args
    events = _translate_all_safe(ev, tool_started_at)
    translated = events[0] if events else None
    if isinstance(ev, FunctionToolCallEvent) and ev.part.tool_call_id and callbacks.on_tool_io_call is not None:
        raw_name = ev.part.tool_name or ""
        action = resolve_stream_tool_action(raw_name) if raw_name else ""
        stored = await _invoke_tool_io_safe(callbacks.on_tool_io_call, {
            "tool_call_id": ev.part.tool_call_id,
            "tool_name": raw_name or action,
            "action": action or raw_name,
            "display_kind": resolve_stream_tool_display_kind(raw_name),
            "arguments": raw_call_args,
        })
        if stored and translated is not None:
            translated["has_full_io"] = True
    if isinstance(ev, FunctionToolResultEvent):
        call_id = getattr(ev.part, "tool_call_id", None) or ""
        await _handle_tool_result_event(
            ev.part, args_dict=call_args_by_id.get(call_id, {}), translated=translated,
            callbacks=callbacks, state=state, tracker=tracker,
        )
    for item in events:
        await emit_safe(callbacks.on_stream_event, item)


async def _handle_call_tools_node(
    node: CallToolsNode[Any, Any], agent_run: Any, *, callbacks: HarnessCallbacks,
    state: HarnessRunState, tracker: ProgressTracker | None, tool_started_at: dict[str, float],
) -> Any:
    _check_stop(callbacks, tracker)
    call_args_by_id: dict[str, dict[str, Any]] = {}
    for call_part in node.model_response.tool_calls:
        if call_part.tool_call_id:
            try:
                call_args_by_id[call_part.tool_call_id] = call_part.args_as_dict()
            except Exception:
                call_args_by_id[call_part.tool_call_id] = {}
    saw_tool_event = False
    async with node.stream(agent_run.ctx) as tool_stream:
        stream_iter = aiter(tool_stream)
        cancel_task = asyncio.create_task(callbacks.cancel_event.wait()) if callbacks.cancel_event is not None else None
        next_task: asyncio.Task[Any] | None = None
        try:
            while True:
                _check_stop(callbacks, tracker)
                if next_task is None:
                    next_task = asyncio.create_task(anext(stream_iter))
                waiters = {next_task} if cancel_task is None else {next_task, cancel_task}
                done, _ = await asyncio.wait(waiters, return_when=asyncio.FIRST_COMPLETED)
                if cancel_task is not None and cancel_task in done:
                    await _drain_task(next_task)
                    next_task = None
                    raise RuntimeStop(_resolve_stop_reason(callbacks, tracker) or "agent_run_cancelled")
                try:
                    ev = next_task.result()
                except StopAsyncIteration:
                    next_task = None
                    break
                next_task = None
                saw_tool_event = True
                await _handle_tool_event(
                    ev, call_args_by_id=call_args_by_id, tool_started_at=tool_started_at,
                    callbacks=callbacks, state=state, tracker=tracker,
                )
        finally:
            await _drain_task(next_task)
            await _drain_task(cancel_task)
    if saw_tool_event:
        await _invoke_step_archived_safe(callbacks.on_step_archived)
    _check_stop(callbacks, tracker)
    return await agent_run.next(node)


async def _run_iter_attempt(
    *, agent: Agent, model_settings: dict[str, Any], api_protocol: ApiProtocol,
    admitted: AdmittedTransport | None, state: HarnessRunState, prompt: str | None,
    history: list[ModelMessage], deferred: DeferredToolResults | None,
    context_window_tokens: int | None, callbacks: HarnessCallbacks, tracker: ProgressTracker | None,
) -> tuple[Any, int]:
    completed_steps = 0
    tool_started_at: dict[str, float] = {}
    state.attempt_captured = []
    with capture_run_messages() as captured:
        state.attempt_captured = captured
        async with agent.iter(
            prompt, message_history=history, deferred_tool_results=deferred, model_settings=model_settings,
            usage_limits=UsageLimits(request_limit=None, output_tokens_limit=None),
        ) as agent_run:
            node = agent_run.next_node
            while not isinstance(node, End):
                if isinstance(node, UserPromptNode):
                    _check_stop(callbacks, tracker)
                    node = await agent_run.next(node)
                elif isinstance(node, ModelRequestNode):
                    node = await _handle_model_request_node(
                        node, agent_run, callbacks=callbacks, state=state, tracker=tracker, admitted=admitted,
                        api_protocol=api_protocol, context_window_tokens=context_window_tokens,
                        tool_started_at=tool_started_at,
                    )
                    completed_steps += 1
                elif isinstance(node, CallToolsNode):
                    node = await _handle_call_tools_node(
                        node, agent_run, callbacks=callbacks, state=state, tracker=tracker,
                        tool_started_at=tool_started_at,
                    )
                else:
                    node = await agent_run.next(node)
            return agent_run.result, completed_steps


async def _pull_next_outer_prompt(callbacks: HarnessCallbacks, state: HarnessRunState) -> tuple[str | None, bool]:
    """按引导优先、排队次之的顺序拉取下一轮输入；返回 (新提示词, 是否因切模型停止)。"""
    if callbacks.pull_steers is not None:
        steers, pending, requires_new_run = await callbacks.pull_steers()
        if requires_new_run:
            state.has_pending_model_switch = True
        if steers:
            await _emit_consumed_inputs(steers, pending, callbacks, state)
            return _join_input_contents(steers), False
        if requires_new_run:
            return None, True
    if callbacks.pull_next_queue is not None:
        next_input, pending, requires_new_run = await callbacks.pull_next_queue()
        if requires_new_run:
            state.has_pending_model_switch = True
        if next_input is not None:
            await _emit_consumed_inputs((next_input,), pending, callbacks, state)
            return str(_input_field(next_input, "content", "") or ""), False
        if requires_new_run:
            return None, True
    return None, False


def _compute_retry_delay(step_retries: int, transport: AdmittedTransport | None) -> float:
    retry_after = transport.last_diagnostics().get("retry_after") if transport is not None else None
    if isinstance(retry_after, (int, float)) and math.isfinite(retry_after):
        return min(_RETRY_MAX_DELAY_SECONDS, max(0.0, float(retry_after)))
    base = min(_RETRY_MAX_DELAY_SECONDS, _RETRY_BASE_DELAY_SECONDS * (2 ** max(0, step_retries - 1)))
    jitter = random.uniform(0.0, _RETRY_JITTER_MAX_SECONDS) if _RETRY_JITTER_MAX_SECONDS > 0 else 0.0
    return base + jitter


async def _wait_retry_backoff(delay: float, *, callbacks: HarnessCallbacks, tracker: ProgressTracker | None) -> None:
    _check_stop(callbacks, tracker)
    if delay <= 0:
        return
    deadline = time.monotonic() + delay
    while (remaining := deadline - time.monotonic()) > 0:
        step = min(0.2, remaining)
        if callbacks.cancel_event is not None:
            try:
                await asyncio.wait_for(callbacks.cancel_event.wait(), timeout=step)
            except TimeoutError:
                pass
            else:
                raise RuntimeStop(_resolve_stop_reason(callbacks, tracker) or "agent_run_cancelled")
        else:
            await asyncio.sleep(step)
        _check_stop(callbacks, tracker)


def _advance_retry_inputs(
    current_history: list[ModelMessage], current_prompt: str | None,
    current_deferred: DeferredToolResults | None, *, had_captured: bool, made_progress: bool,
) -> tuple[str | None, DeferredToolResults | None]:
    calls, returned_ids = tool_call_frontier(current_history)
    if not ({call.tool_call_id for call in calls} - returned_ids):
        current_deferred = None
    elif made_progress:
        raise RuntimeFailure("model_request_failed")
    if had_captured and current_history and isinstance(current_history[-1], ModelRequest):
        current_prompt = None
    return current_prompt, current_deferred


def _finalize_result_output(result: Any, state: HarnessRunState, tracker: ProgressTracker | None) -> TurnOutput:
    all_msgs = tuple(result.all_messages())
    out_msgs = all_msgs if state.full_history_replaced else all_msgs[state.initial_history_len:]
    return build_turn_output(
        result, state.initial_history_len, messages_override=out_msgs, epoch_id=state.epoch_id,
        full_history_replaced=state.full_history_replaced, consumed_input_ids=state.consumed_input_ids,
        has_pending_model_switch=state.has_pending_model_switch, **_tracker_fields(state, tracker),
    )


async def _prepare_retry_or_raise(
    *, retry_error: Exception | None, retry_reason: str, drop_last_response: bool, completed_steps: int,
    step_retries: int, total_retries: int, model_name: str, api_protocol: ApiProtocol,
    admitted: AdmittedTransport | None, state: HarnessRunState, current_prompt: str | None,
    current_deferred: DeferredToolResults | None, callbacks: HarnessCallbacks,
    tracker: ProgressTracker | None, log_failure: Callable[..., None] | None,
) -> tuple[list[ModelMessage], str | None, DeferredToolResults | None, int, int]:
    had_captured = bool(state.attempt_captured)
    committed = extract_retry_committed(state.attempt_captured, state.latest_committed, drop_last_response=drop_last_response)
    state.latest_committed, state.attempt_captured = committed, []
    _check_stop(callbacks, tracker)
    if completed_steps > 0:
        step_retries = 0
    if step_retries >= MAX_STEP_RETRIES or total_retries >= MAX_RUN_RETRIES:
        if retry_error is not None:
            raise retry_error
        if log_failure is not None:
            log_failure(None, model_name=model_name, api_protocol=api_protocol, transport=admitted)
        raise RuntimeFailure("model_request_failed")
    step_retries += 1
    total_retries += 1
    next_prompt, next_deferred = _advance_retry_inputs(
        committed, current_prompt, current_deferred, had_captured=had_captured, made_progress=completed_steps > 0,
    )
    delay = _compute_retry_delay(step_retries, admitted)
    delay_ms = max(0, round(delay * 1000))
    await emit_safe(callbacks.on_stream_event, {
        "kind": "request_retry", "reason": retry_reason,
        "attempt": step_retries, "max_attempts": MAX_STEP_RETRIES, "delay_ms": delay_ms,
    })
    if log_failure is not None:
        log_failure(
            retry_error, model_name=model_name, api_protocol=api_protocol, transport=admitted,
            event="model_request_retry", retry_reason=retry_reason,
            attempt=step_retries, max_attempts=MAX_STEP_RETRIES, delay_ms=delay_ms,
        )
    await _wait_retry_backoff(delay, callbacks=callbacks, tracker=tracker)
    return committed, next_prompt, next_deferred, step_retries, total_retries


async def _execute_outer_step(
    *, agent: Agent, model_settings: dict[str, Any], api_protocol: ApiProtocol,
    admitted: AdmittedTransport | None, state: HarnessRunState, prompt: str | None,
    history: list[ModelMessage], deferred: DeferredToolResults | None,
    context_window_tokens: int | None, callbacks: HarnessCallbacks, tracker: ProgressTracker | None,
) -> tuple[Any | None, list[ModelMessage] | None, Exception | None, str | None, int]:
    try:
        result, completed_steps = await _run_iter_attempt(
            agent=agent, model_settings=model_settings, api_protocol=api_protocol, admitted=admitted,
            state=state, prompt=prompt, history=history, deferred=deferred,
            context_window_tokens=context_window_tokens, callbacks=callbacks, tracker=tracker,
        )
        return result, None, None, None, completed_steps
    except _SteerInterrupt as interrupted:
        return None, list(interrupted.committed_history), None, None, 0
    except Exception as error:
        if isinstance(error, (RuntimeStop, RuntimeFailure, GatewayFailure, UsageLimitExceeded, TimeoutError)):
            raise
        _check_stop(callbacks, tracker)
        retry_reason = classify_retryable_error(error, admitted)
        if retry_reason is None:
            raise
        return None, None, error, retry_reason, 0


async def run_harness_loop(
    *, agent: Agent, model_settings: dict[str, Any], model_name: str, api_protocol: ApiProtocol,
    role: AgentRunRole, admitted: AdmittedTransport | None, prompt: str | None,
    state: HarnessRunState | None = None, message_history: Sequence[ModelMessage] = (),
    deferred_results: DeferredToolResults | None = None, epoch_id: str | None = None,
    context_window_tokens: int | None = None, callbacks: HarnessCallbacks | None = None,
    progress_tracker: ProgressTracker | None = None, log_failure: Callable[..., None] | None = None,
) -> TurnOutput:
    """运行外层连续回合循环与内层步进迭代，处理引导注入、打断、步前压缩与瞬时重试。"""
    active_callbacks = callbacks or HarnessCallbacks()
    active_state = state or HarnessRunState(
        initial_history_len=len(message_history), latest_committed=list(message_history),
        epoch_id=epoch_id, admitted=admitted,
    )
    if deferred_results is not None and deferred_results.calls:
        for call_result in deferred_results.calls.values():
            changed, candidate_op = _candidate_op_from_result("await_operation", call_result)
            if changed and candidate_op:
                if progress_tracker is not None:
                    progress_tracker.candidate_operation_id = candidate_op
                else:
                    active_state.candidate_operation_id = candidate_op
    current_history = list(active_state.latest_committed)
    current_prompt, current_deferred = prompt, deferred_results
    step_retries = total_retries = 0

    while True:
        result, interrupted_history, retry_error, retry_reason, completed_steps = await _execute_outer_step(
            agent=agent, model_settings=model_settings, api_protocol=api_protocol, admitted=admitted,
            state=active_state, prompt=current_prompt, history=current_history, deferred=current_deferred,
            context_window_tokens=context_window_tokens, callbacks=active_callbacks, tracker=progress_tracker,
        )
        if interrupted_history is not None:
            active_state.latest_committed, active_state.attempt_captured = interrupted_history, []
            _check_stop(active_callbacks, progress_tracker)
            next_prompt, _ = await _pull_next_outer_prompt(active_callbacks, active_state)
            if next_prompt:
                merged_history, merged_prompt = _merge_interrupt_prompt(interrupted_history, next_prompt)
                active_state.latest_committed = merged_history
                current_history, current_prompt, current_deferred, step_retries = merged_history, merged_prompt, None, 0
                continue
            return build_state_turn_output(active_state, progress_tracker, messages=interrupted_history)

        if result is not None and not is_incomplete_turn_result(result, admitted, api_protocol):
            committed = list(result.all_messages())
            active_state.latest_committed, active_state.attempt_captured = committed, []
            if isinstance(result.output, DeferredToolRequests) or role not in CONTINUOUS_CHAT_ROLES:
                return _finalize_result_output(result, active_state, progress_tracker)
            next_prompt, _ = await _pull_next_outer_prompt(active_callbacks, active_state)
            if next_prompt:
                current_history, current_prompt, current_deferred, step_retries = committed, next_prompt, None, 0
                continue
            return _finalize_result_output(result, active_state, progress_tracker)

        current_history, current_prompt, current_deferred, step_retries, total_retries = await _prepare_retry_or_raise(
            retry_error=retry_error, retry_reason=retry_reason or "stream_incomplete",
            drop_last_response=result is not None, completed_steps=completed_steps,
            step_retries=step_retries, total_retries=total_retries, model_name=model_name,
            api_protocol=api_protocol, admitted=admitted, state=active_state,
            current_prompt=current_prompt, current_deferred=current_deferred,
            callbacks=active_callbacks, tracker=progress_tracker, log_failure=log_failure,
        )
