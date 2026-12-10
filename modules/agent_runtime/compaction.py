"""Deterministic, reference-preserving SDK history compaction and Epoch progression."""

from __future__ import annotations

import dataclasses
import json
import re
from collections import Counter
from collections.abc import Sequence

from pydantic_ai.messages import (
    ModelMessage, ModelMessagesTypeAdapter, ModelRequest, ModelResponse,
    RetryPromptPart, ThinkingPart, ToolCallPart, ToolReturnPart, UserPromptPart,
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


def _is_tool_return_request(message: ModelMessage) -> bool:
    return isinstance(message, ModelRequest) and any(
        isinstance(part, (ToolReturnPart, RetryPromptPart)) for part in message.parts
    )


def _group_atomic_steps(
    messages: Sequence[ModelMessage],
    history_len: int,
) -> list[tuple[list[ModelMessage], int]]:
    """Group combined messages into atomic tool-call / tool-return safe blocks.

    Each entry is ``(block_messages, history_message_count)`` so callers know exactly how many
    kept messages originated from prior Runs and can never split a ToolReturnPart from its
    preceding ToolCallPart across the history/new_messages boundary.
    """
    blocks: list[tuple[list[ModelMessage], int]] = []
    current: list[ModelMessage] = []
    current_hist = 0
    for idx, msg in enumerate(messages):
        from_hist = 1 if idx < history_len else 0
        if _is_tool_return_request(msg) and current:
            current.append(msg)
            current_hist += from_hist
        else:
            if current:
                blocks.append((current, current_hist))
            current = [msg]
            current_hist = from_hist
    if current:
        blocks.append((current, current_hist))
    return blocks


def _pending_tool_call_ids(messages: Sequence[ModelMessage]) -> set[str]:
    pending: set[str] = set()
    for msg in messages:
        if isinstance(msg, ModelResponse):
            for part in msg.parts:
                if isinstance(part, ToolCallPart) and part.tool_call_id:
                    pending.add(part.tool_call_id)
        elif isinstance(msg, ModelRequest):
            for part in msg.parts:
                if isinstance(part, (ToolReturnPart, RetryPromptPart)) and part.tool_call_id:
                    pending.discard(part.tool_call_id)
    return pending


def _block_has_pending(block: Sequence[ModelMessage], pending_call_ids: set[str]) -> bool:
    if not pending_call_ids:
        return False
    return any(
        isinstance(part, ToolCallPart) and part.tool_call_id in pending_call_ids
        for msg in block if isinstance(msg, ModelResponse) for part in msg.parts
    )


def _extract_compact_summary(
    dropped: Sequence[ModelMessage],
    *,
    previous_epoch: str,
    new_epoch: str,
    kept_previous_message_count: int = 0,
) -> str:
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
        "kept_previous_message_count": kept_previous_message_count,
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


_COMPACT_ARG_KEYS = (
    "workspace_id", "path", "operation_id", "candidate_id", "environment_id",
    "report_id", "suite_id", "target_id", "service", "action", "phase",
    "expected_workspace_revision", "expected_write_generation", "expected_manifest_digest",
)


def _compact_tool_call_args(part: ToolCallPart, max_args_bytes: int) -> ToolCallPart:
    raw = part.args
    if raw is None:
        return part
    raw_bytes = len(raw.encode("utf-8")) if isinstance(raw, str) else len(
        json.dumps(raw, ensure_ascii=False, default=str).encode("utf-8")
    )
    if raw_bytes <= max_args_bytes:
        return part
    try:
        parsed = part.args_as_dict()
    except Exception:
        parsed = {}
    if part.tool_name == "dispatch_tool" and isinstance(parsed, dict):
        inner = parsed.get("arguments")
        kept_inner = {"_compacted": True}
        if isinstance(inner, dict):
            for key in _COMPACT_ARG_KEYS:
                if key in inner and isinstance(inner[key], (str, int, bool)):
                    kept_inner[key] = inner[key]
        compact: dict[str, object] = {"name": parsed.get("name"), "arguments": kept_inner}
    else:
        compact = {"_compacted": True}
        if isinstance(parsed, dict):
            for key in _COMPACT_ARG_KEYS:
                if key in parsed and isinstance(parsed[key], (str, int, bool)):
                    compact[key] = parsed[key]
    return dataclasses.replace(part, args=compact, provider_details=None)


def _trim_verbose_messages(
    messages: Sequence[ModelMessage],
    *,
    pending_call_ids: set[str],
    max_content_bytes: int = 1024,
    max_args_bytes: int = 1024,
) -> list[ModelMessage]:
    trimmed: list[ModelMessage] = []
    for msg in messages:
        if isinstance(msg, ModelRequest):
            changed = False
            new_parts = []
            for part in msg.parts:
                if isinstance(part, ToolReturnPart):
                    serialized = json.dumps(part.content, ensure_ascii=False, default=str).encode("utf-8")
                    if len(serialized) > max_content_bytes:
                        summary: dict[str, object] = {"compacted": True, "tool_name": part.tool_name}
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
            continue
        if isinstance(msg, ModelResponse):
            changed = False
            new_parts = []
            has_non_thinking = any(not isinstance(p, ThinkingPart) for p in msg.parts)
            for part in msg.parts:
                if isinstance(part, ToolCallPart) and part.tool_call_id not in pending_call_ids:
                    compacted_part = _compact_tool_call_args(part, max_args_bytes)
                    if compacted_part is not part:
                        changed = True
                    new_parts.append(compacted_part)
                elif isinstance(part, ThinkingPart):
                    too_large = (
                        bool(part.signature)
                        or bool(part.provider_details)
                        or len((part.content or "").encode("utf-8")) > max_content_bytes
                    )
                    if too_large:
                        changed = True
                        if not has_non_thinking:
                            new_parts.append(ThinkingPart(content=safe_context_text(part.content or "")[:256]))
                        continue
                    new_parts.append(part)
                else:
                    new_parts.append(part)
            trimmed.append(dataclasses.replace(msg, parts=new_parts) if changed else msg)
            continue
        trimmed.append(msg)
    return trimmed


def _build_candidate(
    dropped: Sequence[ModelMessage],
    kept: Sequence[ModelMessage],
    *,
    epoch_id: str,
    new_epoch: str,
    kept_previous_message_count: int,
) -> list[ModelMessage]:
    if not dropped:
        return list(kept)
    checkpoint = ModelRequest(parts=[UserPromptPart(
        content=_extract_compact_summary(
            dropped,
            previous_epoch=epoch_id,
            new_epoch=new_epoch,
            kept_previous_message_count=kept_previous_message_count,
        ),
    )])
    return [checkpoint, *kept]


def compact_history_if_needed(
    history: Sequence[ModelMessage],
    new_messages: Sequence[ModelMessage],
    *,
    epoch_id: str,
    soft_limit: int = HISTORY_SOFT_LIMIT_BYTES,
    hard_limit: int = HISTORY_HARD_LIMIT_BYTES,
) -> tuple[bytes, str, bool]:
    """Return canonical history bytes, effective epoch_id, and whether compaction ran.

    Never splits a ToolReturnPart from its preceding ToolCallPart across the history boundary,
    preserves pending/unreturned tool calls verbatim, and trims verbose tool returns, returned
    tool-call arguments, and bulky reasoning payloads when needed to stay under the 256 KiB bound.
    """
    combined = [*history, *new_messages]
    raw = canonical_history_bytes(combined)
    if len(raw) <= soft_limit:
        return raw, epoch_id, False

    new_epoch = next_epoch_id(epoch_id)
    pending_ids = _pending_tool_call_ids(combined)
    blocks = _group_atomic_steps(combined, len(history))

    # First block containing any message from new_messages (or containing a pending call).
    new_start_block = len(blocks)
    consumed = 0
    for idx, (blk, _) in enumerate(blocks):
        if consumed + len(blk) > len(history) or _block_has_pending(blk, pending_ids):
            new_start_block = idx
            break
        consumed += len(blk)

    # Tier 1: drop oldest complete historical blocks while keeping the current Run's messages
    # (plus any paired history ToolCallPart block) intact.
    for drop_blocks in range(1, new_start_block + 1):
        dropped = [msg for blk, _ in blocks[:drop_blocks] for msg in blk]
        kept_blocks = blocks[drop_blocks:]
        kept = [msg for blk, _ in kept_blocks for msg in blk]
        kept_hist_count = sum(hc for _, hc in kept_blocks)
        candidate = _build_candidate(
            dropped, kept, epoch_id=epoch_id, new_epoch=new_epoch,
            kept_previous_message_count=kept_hist_count,
        )
        candidate_raw = canonical_history_bytes(candidate)
        if len(candidate_raw) <= soft_limit:
            return candidate_raw, new_epoch, True

    # Tier 2: drop all purely older blocks (preserving any paired history block!) and trim
    # verbose ToolReturnPart contents, already-returned ToolCallPart args, and bulky ThinkingParts.
    base_dropped = [msg for blk, _ in blocks[:new_start_block] for msg in blk]
    tail_blocks = blocks[new_start_block:]
    tail_messages = [msg for blk, _ in tail_blocks for msg in blk]
    tail_hist_count = sum(hc for _, hc in tail_blocks)
    best_raw = raw
    for limit_bytes in (1024, 256):
        trimmed_tail = _trim_verbose_messages(
            tail_messages,
            pending_call_ids=pending_ids,
            max_content_bytes=limit_bytes,
            max_args_bytes=limit_bytes,
        )
        candidate = _build_candidate(
            base_dropped, trimmed_tail, epoch_id=epoch_id, new_epoch=new_epoch,
            kept_previous_message_count=tail_hist_count,
        )
        candidate_raw = canonical_history_bytes(candidate)
        if len(candidate_raw) < len(best_raw):
            best_raw = candidate_raw
        if len(candidate_raw) <= soft_limit:
            return candidate_raw, new_epoch, True

    # Tier 3: even a single Run with many steps exceeded the bound; fold oldest completed
    # blocks from the tail too while never dropping the final block or any pending-call block.
    for extra_drop in range(1, len(tail_blocks)):
        if _block_has_pending(tail_blocks[extra_drop - 1][0], pending_ids):
            break
        dropped = base_dropped + [msg for blk, _ in tail_blocks[:extra_drop] for msg in blk]
        remaining_blocks = tail_blocks[extra_drop:]
        remaining_msgs = [msg for blk, _ in remaining_blocks for msg in blk]
        remaining_hist = sum(hc for _, hc in remaining_blocks)
        trimmed = _trim_verbose_messages(
            remaining_msgs,
            pending_call_ids=pending_ids,
            max_content_bytes=256,
            max_args_bytes=256,
        )
        candidate = _build_candidate(
            dropped, trimmed, epoch_id=epoch_id, new_epoch=new_epoch,
            kept_previous_message_count=remaining_hist,
        )
        candidate_raw = canonical_history_bytes(candidate)
        if len(candidate_raw) < len(best_raw):
            best_raw = candidate_raw
        if len(candidate_raw) <= soft_limit:
            return candidate_raw, new_epoch, True

    return best_raw, new_epoch, True
