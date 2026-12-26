"""Interpret the committed SDK history for one Agent Run."""

from hashlib import sha256
import json

from pydantic_ai.messages import (
    ModelMessagesTypeAdapter, ModelRequest, RetryPromptPart, ToolCallPart, ToolReturnPart, UserPromptPart,
)

from packages.contracts.agent.tool_protocol import NAMED_TOOL_ACTIONS
from .compaction import COMPACTION_MARKER


_EMPTY_HISTORY = "sha256:" + sha256(b"[]").hexdigest()


def _tool_history_boundaries(run):
    result = run["result_json"]
    if result is None:
        return ()
    start = run["start_json"]["runtime_input"]["committed_history"]["digest"]
    end = result["turn"]["history_delta"]["digest"]
    return (start, end) if start != end else ()


def _tool_history_messages(session_id, boundaries, histories):
    start, end = boundaries
    previous = [] if start == _EMPTY_HISTORY else histories.get((session_id, start))
    history = histories.get((session_id, end))
    if previous is None or history is None:
        return [], 0, True
    if history[:len(previous)] == previous:
        return ModelMessagesTypeAdapter.validate_python(history), len(previous), False
    # Handle controlled epoch compaction where older turns were folded into a leading checkpoint.
    parsed = ModelMessagesTypeAdapter.validate_python(history)
    if (parsed and isinstance(parsed[0], ModelRequest) and parsed[0].parts
            and isinstance(checkpoint := parsed[0].parts[0], UserPromptPart)
            and isinstance(checkpoint.content, str) and COMPACTION_MARKER in checkpoint.content):
        try:
            payload = json.loads(checkpoint.content)
        except ValueError:
            return [], 0, True
        if isinstance(payload, dict) and payload.get("marker") == COMPACTION_MARKER:
            kept_previous = payload.get("kept_previous_message_count")
            if type(kept_previous) is int and 0 <= kept_previous < len(parsed):
                return parsed, 1 + kept_previous, True
    return [], 0, True


def _tool_call_events(run_id, messages, previous_count, permitted, continuation_wait):
    pending, results = {}, []
    for index, message in enumerate(messages):
        in_prefix = index < previous_count
        for part in message.parts:
            if isinstance(part, ToolCallPart):
                # Only the fixed wait may carry a pending call from the committed prefix.
                if in_prefix and (continuation_wait is None or part.tool_call_id != continuation_wait["tool_call_id"]):
                    continue
                action = NAMED_TOOL_ACTIONS.get(part.tool_name)
                if action not in permitted:
                    pending.pop(part.tool_call_id, None)
                    continue
                origin = continuation_wait["from_run_id"] if in_prefix else run_id
                pending[part.tool_call_id] = (part.tool_name, action, origin)
                if not in_prefix:
                    results.append({"kind": "call", "tool_call_id": part.tool_call_id,
                                    "tool_name": action, "call_run_id": origin, "result": None, "args": part.args})
            elif isinstance(part, (ToolReturnPart, RetryPromptPart)):
                call = pending.get(part.tool_call_id)
                if call is None or call[0] != part.tool_name:
                    continue
                del pending[part.tool_call_id]
                if in_prefix:
                    continue
                _, action, origin = call
                entry = {"tool_call_id": part.tool_call_id, "tool_name": action, "call_run_id": origin}
                if isinstance(part, RetryPromptPart):
                    code = "tool_arguments_invalid" if isinstance(part.content, list) else "tool_retry_requested"
                    entry.update(kind="retry", result=code, raw_content=part.content)
                else:
                    entry.update(kind="return", result=part.content)
                results.append(entry)
    return results
