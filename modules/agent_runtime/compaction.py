"""Deterministic, reference-preserving SDK history compaction and Epoch progression."""

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Sequence

from pydantic_ai.messages import (
    ModelMessage, ModelMessagesTypeAdapter, ModelRequest, ModelResponse,
    RetryPromptPart, ToolCallPart, ToolReturnPart, UserPromptPart,
)

from .source_context import safe_context_text

HISTORY_SOFT_LIMIT_BYTES = 196 * 1024
HISTORY_HARD_LIMIT_BYTES = 262_144
COMPACTION_MARKER = "cloudhelm_history_compaction_v1"

_EPOCH_SUFFIX = re.compile(r":e([0-9]+)$")


def epoch_family(epoch_id: str) -> str:
    """Return the immutable base policy epoch before any automatic compaction suffix."""
    return _EPOCH_SUFFIX.sub("", epoch_id)


def next_epoch_id(epoch_id: str) -> str:
    """Advance the automatic compaction generation suffix while staying within Identifier limits."""
    match = _EPOCH_SUFFIX.search(epoch_id)
    base = epoch_family(epoch_id)
    generation = int(match.group(1)) + 1 if match else 1
    return f"{base}:e{generation}"


def canonical_history_bytes(messages: Sequence[ModelMessage]) -> bytes:
    raw = ModelMessagesTypeAdapter.dump_json(list(messages))
    return json.dumps(json.loads(raw), ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _is_turn_boundary(message: ModelMessage) -> bool:
    if not isinstance(message, ModelRequest):
        return False
    return not any(isinstance(part, (ToolReturnPart, RetryPromptPart)) for part in message.parts)


def _group_turns(messages: Sequence[ModelMessage]) -> list[list[ModelMessage]]:
    """Group messages into indivisible tool-call / tool-return safe turn blocks."""
    groups: list[list[ModelMessage]] = []
    current: list[ModelMessage] = []
    for msg in messages:
        if _is_turn_boundary(msg) and current:
            groups.append(current)
            current = [msg]
        else:
            current.append(msg)
    if current:
        groups.append(current)
    return groups


def _extract_compact_summary(dropped: Sequence[ModelMessage], *, previous_epoch: str, new_epoch: str) -> str:
    tool_counts: Counter[str] = Counter()
    operations: list[str] = []
    candidates: list[str] = []
    reports: list[str] = []
    environments: list[str] = []
    paths: list[str] = []
    recent_outcomes: list[dict[str, str]] = []

    def _add_unique(bucket: list[str], value: object, limit: int) -> None:
        if isinstance(value, str) and value and len(value) <= 160 and value not in bucket and len(bucket) < limit:
            bucket.append(safe_context_text(value))

    for message in dropped:
        if isinstance(message, ModelResponse):
            for part in message.parts:
                if isinstance(part, ToolCallPart):
                    tool_counts[part.tool_name] += 1
                    try:
                        args = part.args_as_dict()
                    except Exception:
                        args = {}
                    inner = args.get("arguments") if part.tool_name == "dispatch_tool" and isinstance(args.get("arguments"), dict) else args
                    if isinstance(inner, dict):
                        _add_unique(paths, inner.get("path"), 32)
                        _add_unique(operations, inner.get("operation_id"), 24)
                        _add_unique(candidates, inner.get("candidate_id"), 12)
                        _add_unique(environments, inner.get("environment_id"), 8)
                        _add_unique(reports, inner.get("report_id"), 12)
        elif isinstance(message, ModelRequest):
            for part in message.parts:
                if isinstance(part, ToolReturnPart) and isinstance(part.content, dict):
                    content = part.content
                    _add_unique(operations, content.get("operation_id"), 24)
                    _add_unique(candidates, content.get("candidate_id"), 12)
                    _add_unique(reports, content.get("report_id"), 12)
                    _add_unique(environments, content.get("environment_id"), 8)
                    env = content.get("environment")
                    if isinstance(env, dict):
                        _add_unique(environments, env.get("environment_id"), 8)
                    status = content.get("status") or content.get("state")
                    if isinstance(status, str):
                        recent_outcomes.append({"tool": part.tool_name, "status": safe_context_text(status)[:64]})

    payload = {
        "marker": COMPACTION_MARKER,
        "previous_epoch": previous_epoch,
        "epoch_id": new_epoch,
        "dropped_message_count": len(dropped),
        "note": (
            "Earlier tool payloads were deterministically compacted to stay within the 256 KiB history bound. "
            "Authoritative requirements, acceptance rules, workspace state and evidence must be read from the "
            "current ContextPackage and live tools."
        ),
        "tool_call_counts": dict(sorted(tool_counts.items())),
        "touched_paths": paths,
        "operation_ids": operations,
        "candidate_ids": candidates,
        "environment_ids": environments,
        "report_ids": reports,
        "recent_outcomes": recent_outcomes[-12:],
    }
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _trim_large_tool_returns(messages: Sequence[ModelMessage], max_content_chars: int = 2048) -> list[ModelMessage]:
    trimmed: list[ModelMessage] = []
    for msg in messages:
        if not isinstance(msg, ModelRequest):
            trimmed.append(msg)
            continue
        changed = False
        new_parts = []
        for part in msg.parts:
            if isinstance(part, ToolReturnPart):
                serialized = json.dumps(part.content, ensure_ascii=False, default=str)
                if len(serialized) > max_content_chars:
                    summary = {"compacted": True, "tool_name": part.tool_name}
                    if isinstance(part.content, dict):
                        for key in ("status", "state", "code", "operation_id", "candidate_id",
                                    "environment_id", "report_id", "manifest_digest", "path", "exit_code"):
                            if key in part.content:
                                summary[key] = part.content[key]
                    new_parts.append(ToolReturnPart(
                        tool_name=part.tool_name,
                        content=summary,
                        tool_call_id=part.tool_call_id,
                        timestamp=part.timestamp,
                    ))
                    changed = True
                    continue
            new_parts.append(part)
        trimmed.append(ModelRequest(parts=new_parts, instructions=msg.instructions) if changed else msg)
    return trimmed


def compact_history_if_needed(
    history: Sequence[ModelMessage],
    new_messages: Sequence[ModelMessage],
    *,
    epoch_id: str,
    soft_limit: int = HISTORY_SOFT_LIMIT_BYTES,
    hard_limit: int = HISTORY_HARD_LIMIT_BYTES,
) -> tuple[bytes, str, bool]:
    """Return canonical history bytes, effective epoch_id, and whether compaction ran.

    Compaction preserves the current Run's new messages intact whenever possible and folds
    older committed turns into a deterministic, redacted checkpoint message.
    """
    combined = [*history, *new_messages]
    raw = canonical_history_bytes(combined)
    if len(raw) <= soft_limit:
        return raw, epoch_id, False

    new_epoch = next_epoch_id(epoch_id)
    old_groups = _group_turns(history)
    # Try keeping progressively fewer older turn groups while keeping current Run messages whole.
    for keep_old_groups in range(max(len(old_groups) - 1, 0), -1, -1):
        dropped = [msg for grp in old_groups[:len(old_groups) - keep_old_groups] for msg in grp]
        kept_old = [msg for grp in old_groups[len(old_groups) - keep_old_groups:] for msg in grp]
        if not dropped:
            continue
        checkpoint = ModelRequest(parts=[UserPromptPart(
            content=_extract_compact_summary(dropped, previous_epoch=epoch_id, new_epoch=new_epoch),
        )])
        candidate = [checkpoint, *kept_old, *new_messages]
        candidate_raw = canonical_history_bytes(candidate)
        if len(candidate_raw) <= soft_limit:
            return candidate_raw, new_epoch, True

    # Fallback: also trim verbose tool-return payloads in the kept tail while preserving call/return pairing.
    checkpoint = ModelRequest(parts=[UserPromptPart(
        content=_extract_compact_summary(history, previous_epoch=epoch_id, new_epoch=new_epoch),
    )])
    trimmed_tail = _trim_large_tool_returns(new_messages, max_content_chars=1024)
    candidate = [checkpoint, *trimmed_tail] if history else trimmed_tail
    candidate_raw = canonical_history_bytes(candidate)
    if len(candidate_raw) <= hard_limit:
        return candidate_raw, new_epoch, True
    return candidate_raw, new_epoch, True
