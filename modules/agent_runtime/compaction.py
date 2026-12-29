"""Deterministic, semantic-preserving SDK history compaction and Epoch progression."""

from __future__ import annotations

import dataclasses
import json
import re
from collections import Counter
from collections.abc import Sequence

from pydantic_ai.messages import (
    ModelMessage,
    ModelMessagesTypeAdapter,
    ModelRequest,
    ModelResponse,
    RetryPromptPart,
    TextPart,
    ThinkingPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)

from modules.common.text_safety import safe_context_text

HISTORY_SOFT_LIMIT_BYTES = 3 * 1024 * 1024
HISTORY_HARD_LIMIT_BYTES = 4 * 1024 * 1024
HISTORY_JSONB_SAFE_MARGIN_BYTES = 6_144
CONTEXT_WINDOW_COMPACT_RATIO = 0.80
CONTEXT_WINDOW_TARGET_RATIO = 0.55
HISTORY_SOFT_HYSTERESIS_RATIO = 0.65
COMPACTION_MARKER = "cloudhelm_history_compaction_v1"

_EPOCH_SUFFIX = re.compile(r":e([0-9]+)$")
_MAX_GOAL_CHARS = 600
_MAX_STDERR_TAIL_CHARS = 300
_MAX_FINDING_TEXT_CHARS = 240
_MAX_SUMMARY_BYTES = 16 * 1024

_COMPACT_ARG_KEYS = (
    "workspace_id",
    "path",
    "operation_id",
    "candidate_id",
    "environment_id",
    "report_id",
    "proposal_id",
    "suite_id",
    "target_id",
    "service",
    "action",
    "argv",
    "query",
)

_PRESERVED_RETURN_KEYS = (
    "status",
    "state",
    "code",
    "message",
    "hint",
    "diagnostic_hint",
    "path",
    "exit_code",
    "hunk_index",
    "nearest_match",
    "lines_added",
    "lines_removed",
    "file_digest",
    "manifest_digest",
    "operation_id",
    "candidate_id",
    "environment_id",
    "report_id",
    "proposal_id",
    "writable_globs",
    "start_line",
    "end_line",
    "total_lines",
    "truncated",
    "query",
    "match_count",
)

_EDIT_TOOL_ACTIONS: dict[str, str] = {
    "workspace_create_file": "created",
    "workspace.create_file": "created",
    "workspace_apply_patch": "modified",
    "workspace.apply_patch": "modified",
    "workspace_delete_file": "deleted",
    "workspace.delete_file": "deleted",
}

_READ_TOOL_NAMES = frozenset({
    "workspace_read_file",
    "workspace.read_file",
    "workspace_search",
    "workspace.search",
    "workspace_list_directory",
    "workspace.list_directory",
    "workspace_repo_map",
    "workspace.repo_map",
    "code_read_file",
    "code.read_file",
    "code_search",
    "code.search",
    "code_list_directory",
    "code.list_directory",
    "code_repo_map",
    "code.repo_map",
    "candidate_read_file",
    "candidate.read_file",
    "candidate_list_directory",
    "candidate.list_directory",
    "workspace_diff",
    "workspace.diff",
    "candidate_diff",
    "candidate.diff",
    "web_search",
    "web.search",
    "web_fetch",
    "web.fetch",
})

_CHECK_TOOL_NAMES = frozenset({
    "workspace_run_test",
    "workspace.run_test",
    "workspace_run_lint",
    "workspace.run_lint",
    "sandbox_exec",
    "sandbox.exec",
    "workspace_http_probe",
    "workspace.http_probe",
    "compose_validate",
    "compose.validate",
    "verification_run_phase",
    "verification.run_phase",
    "verification_finalize",
    "verification.finalize",
})

_DELIVERY_TOOL_NAMES = frozenset({
    "workspace_submit_candidate",
    "workspace.submit_candidate",
    "build_request",
    "build.request",
    "build_result",
    "build.result",
    "workspace_prepare_environment",
    "workspace.prepare_environment",
    "workspace_control_environment",
    "workspace.control_environment",
    "workspace_environment_status",
    "workspace.environment_status",
})

_ERROR_STATUSES = frozenset({"rejected", "failed", "error", "unknown", "timeout", "timed_out"})


def epoch_family(epoch_id: str) -> str:
    """Return the immutable base policy epoch before any compaction suffix."""
    return _EPOCH_SUFFIX.sub("", epoch_id)


def next_epoch_id(epoch_id: str) -> str:
    """Advance the compaction generation suffix while staying within Identifier limits."""
    match = _EPOCH_SUFFIX.search(epoch_id)
    base = epoch_family(epoch_id)
    generation = int(match.group(1)) + 1 if match else 1
    return f"{base}:e{generation}"


def strip_redundant_instructions(messages: Sequence[ModelMessage]) -> list[ModelMessage]:
    """第 0a 层无损瘦身：清空历史 ModelRequest 中重复携带的 instructions（每次请求由 Agent 统一注入）。"""
    cleaned: list[ModelMessage] = []
    for msg in messages:
        if isinstance(msg, ModelRequest) and msg.instructions is not None:
            cleaned.append(dataclasses.replace(msg, instructions=None))
        else:
            cleaned.append(msg)
    return cleaned


def _strip_old_thinking_metadata(
    messages: Sequence[ModelMessage],
    *,
    keep_recent_responses: int = 2,
) -> tuple[list[ModelMessage], bool]:
    """第 0b 层瘦身：清理已结束早期轮次的 ThinkingPart.signature 与 provider_details，保留最近 1~2 步。"""
    response_indices = [idx for idx, msg in enumerate(messages) if isinstance(msg, ModelResponse)]
    if len(response_indices) <= keep_recent_responses:
        return list(messages), False
    protected = set(response_indices[-keep_recent_responses:]) if keep_recent_responses > 0 else set()
    changed = False
    out: list[ModelMessage] = []
    for idx, msg in enumerate(messages):
        if isinstance(msg, ModelResponse) and idx not in protected:
            msg_changed = False
            new_parts = []
            for part in msg.parts:
                if isinstance(part, ThinkingPart) and (part.signature is not None or part.provider_details is not None):
                    new_parts.append(dataclasses.replace(part, signature=None, provider_details=None))
                    msg_changed = True
                else:
                    new_parts.append(part)
            if msg_changed:
                changed = True
                out.append(dataclasses.replace(msg, parts=new_parts))
                continue
        out.append(msg)
    return out, changed


def canonical_history_bytes(messages: Sequence[ModelMessage]) -> bytes:
    slimmed = strip_redundant_instructions(messages)
    raw = ModelMessagesTypeAdapter.dump_json(slimmed)
    return json.dumps(json.loads(raw), ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _jsonb_text_bytes(messages: Sequence[ModelMessage]) -> int:
    """按 PostgreSQL jsonb::text 风格（', ' 与 ': ' 分隔）估算实际落库字节数。"""
    slimmed = strip_redundant_instructions(messages)
    raw = ModelMessagesTypeAdapter.dump_json(slimmed)
    return len(
        json.dumps(json.loads(raw), ensure_ascii=False, sort_keys=True, separators=(", ", ": ")).encode("utf-8")
    )


def _measure_history(messages: Sequence[ModelMessage]) -> tuple[bytes, int]:
    parsed = json.loads(ModelMessagesTypeAdapter.dump_json(list(messages)))
    compact = json.dumps(parsed, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    jsonb_len = len(json.dumps(parsed, ensure_ascii=False, sort_keys=True, separators=(", ", ": ")).encode("utf-8"))
    return compact, jsonb_len


def _effective_hard_limit(hard_limit: int) -> int:
    if hard_limit <= 0:
        return 0
    margin = min(HISTORY_JSONB_SAFE_MARGIN_BYTES, hard_limit // 32)
    return max(1, hard_limit - margin)


def _is_tool_return_request(message: ModelMessage) -> bool:
    return isinstance(message, ModelRequest) and any(
        isinstance(part, (ToolReturnPart, RetryPromptPart)) for part in message.parts
    )


def _group_atomic_steps(
    messages: Sequence[ModelMessage],
    history_len: int,
) -> list[tuple[list[ModelMessage], int]]:
    """Group combined messages into atomic tool-call / tool-return safe blocks."""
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
        for msg in block
        if isinstance(msg, ModelResponse)
        for part in msg.parts
    )


def _clean_text(value: object, limit: int) -> str | None:
    if not isinstance(value, str):
        return None
    text = safe_context_text(value).strip()
    if not text:
        return None
    return text[:limit]


def _head_excerpt(value: str, limit: int) -> str:
    cleaned = safe_context_text(value)
    if limit <= 0 or len(cleaned) <= limit:
        return cleaned[:limit] if limit > 0 else ""
    marker = "\n...[已截断]..."
    keep = max(1, limit - len(marker))
    return cleaned[:keep] + marker


def _tail_excerpt(value: str, limit: int) -> str:
    cleaned = safe_context_text(value)
    if limit <= 0 or len(cleaned) <= limit:
        return cleaned[-limit:] if limit > 0 else ""
    marker = "...[已截断]...\n"
    keep = max(1, limit - len(marker))
    return marker + cleaned[-keep:]


def _compact_argv_preview(value: object) -> list[str] | str | None:
    if isinstance(value, (list, tuple)):
        items = [safe_context_text(str(item))[:80] for item in value[:12] if item is not None]
        return items if items else None
    if isinstance(value, str) and value.strip():
        return safe_context_text(value.strip())[:160]
    return None


_GOAL_PREFIX_RE = re.compile(r"^(?:任务目标|子任务目标|工作项目标|目标|标题)\s*[:：]\s*(.+)$")


def _extract_goal_from_text(content: str) -> str | None:
    """从自然文本首轮提示词的目标段或标题行提取简洁目标。"""
    lines = [line.strip() for line in content.splitlines()]
    in_goal_section = False
    segments: list[str] = []
    for line in lines:
        if not line:
            if in_goal_section and segments:
                break
            continue
        if line.startswith("# "):
            heading = line[2:].strip()
            in_goal_section = True
            if heading and heading not in {"任务目标", "子任务目标", "正式验收任务", "代码审查任务"}:
                segments.append(heading)
            continue
        if line.startswith("## "):
            if in_goal_section:
                break
            continue
        if in_goal_section:
            match = _GOAL_PREFIX_RE.match(line)
            piece = match.group(1).strip() if match else line
            if piece and piece not in segments:
                segments.append(piece)
            if len(segments) >= 3:
                break
            continue
        if match := _GOAL_PREFIX_RE.match(line):
            piece = match.group(1).strip()
            if piece and piece not in segments:
                segments.append(piece)
    if segments:
        return _clean_text(" | ".join(segments), _MAX_GOAL_CHARS)
    first_block = next((line for line in lines if line and not line.startswith("#")), content)
    return _clean_text(first_block, _MAX_GOAL_CHARS)


def _extract_goal_from_prompt(content: object) -> str | None:
    if not isinstance(content, str) or not content.strip():
        return None
    try:
        parsed = json.loads(content)
    except ValueError:
        return _extract_goal_from_text(content)
    if not isinstance(parsed, dict):
        return _extract_goal_from_text(content)
    if parsed.get("marker") == COMPACTION_MARKER:
        return _clean_text(parsed.get("task_goal"), _MAX_GOAL_CHARS)

    segments: list[str] = []

    def _push(raw: object) -> None:
        text = _clean_text(raw, _MAX_GOAL_CHARS)
        if text and text not in segments:
            segments.append(text)

    _push(parsed.get("task_goal"))
    req = parsed.get("requirement")
    if isinstance(req, dict):
        _push(req.get("title"))
        _push(req.get("summary"))
        req_content = req.get("content")
        if isinstance(req_content, dict):
            _push(req_content.get("title"))
            _push(req_content.get("summary"))
            _push(req_content.get("goal"))
    _push(parsed.get("work_item_goal"))
    for key in ("work_item", "assignment"):
        section = parsed.get(key)
        if isinstance(section, dict):
            _push(section.get("deliverable"))
            _push(section.get("title"))
            _push(section.get("goal"))
    prev_summary = parsed.get("compaction_summary")
    if not segments and isinstance(prev_summary, dict):
        _push(prev_summary.get("task_goal"))
    if not segments:
        return None
    return " | ".join(segments)[:_MAX_GOAL_CHARS]


def _inherit_prior_checkpoint(
    content: object,
    modified_map: dict[str, dict[str, object]],
    read_paths: list[str],
) -> None:
    if not isinstance(content, str) or COMPACTION_MARKER not in content:
        return
    try:
        parsed = json.loads(content)
    except ValueError:
        return
    if not isinstance(parsed, dict) or parsed.get("marker") != COMPACTION_MARKER:
        return
    prior_modified = parsed.get("modified_files")
    if isinstance(prior_modified, list):
        for item in prior_modified[:32]:
            if isinstance(item, dict) and isinstance(item.get("path"), str) and item["path"]:
                modified_map[item["path"]] = dict(item)
    prior_reads = parsed.get("read_files")
    if isinstance(prior_reads, list):
        for item in prior_reads[:32]:
            if isinstance(item, str) and item and item not in read_paths and len(read_paths) < 32:
                read_paths.append(item)


def _is_error_return(content: dict) -> bool:
    status = content.get("status") or content.get("state")
    if isinstance(status, str) and status.lower() in _ERROR_STATUSES:
        return True
    outcome = content.get("outcome")
    if isinstance(outcome, str) and outcome.lower() in {"rejected", "failed", "not_applied"}:
        return True
    exit_code = content.get("exit_code")
    if type(exit_code) is int and exit_code != 0:
        return True
    return bool(content.get("timed_out"))


def _record_modified_file(
    modified_map: dict[str, dict[str, object]],
    tool_name: str,
    call_args: dict,
    content: dict,
) -> None:
    action = _EDIT_TOOL_ACTIONS.get(tool_name)
    if action is None or _is_error_return(content):
        return
    raw_path = content.get("path") or call_args.get("path")
    path = _clean_text(raw_path, 160)
    if not path:
        return
    entry: dict[str, object] = {"path": path, "action": action}
    digest = content.get("file_digest") or content.get("after_file_digest")
    if not digest and isinstance(content.get("after_file"), dict):
        digest = content["after_file"].get("content_digest")
    if isinstance(digest, str) and digest:
        entry["file_digest"] = safe_context_text(digest)[:96]
    if type(content.get("lines_added")) is int:
        entry["lines_added"] = content["lines_added"]
    if type(content.get("lines_removed")) is int:
        entry["lines_removed"] = content["lines_removed"]
    modified_map[path] = entry


def _extract_error_entry(tool_name: str, call_args: dict, content: dict) -> dict[str, object]:
    code = (
        content.get("code")
        or content.get("reason_code")
        or content.get("failure_code")
        or content.get("status")
        or content.get("state")
        or "error"
    )
    entry: dict[str, object] = {"tool": tool_name, "code": safe_context_text(str(code))[:96]}
    path = _clean_text(content.get("path") or call_args.get("path"), 160)
    if path:
        entry["path"] = path
    argv_preview = _compact_argv_preview(call_args.get("argv") or content.get("argv"))
    if argv_preview is not None:
        entry["argv"] = argv_preview
    msg = _clean_text(content.get("message"), 240)
    if msg:
        entry["message"] = msg
    hint = _clean_text(content.get("hint") or content.get("diagnostic_hint"), 240)
    if hint:
        entry["hint"] = hint
    raw_stderr = content.get("stderr")
    if isinstance(raw_stderr, str) and raw_stderr.strip():
        entry["stderr_tail"] = _tail_excerpt(raw_stderr.strip(), _MAX_STDERR_TAIL_CHARS)
    return entry


def _extract_finding_entry(tool_name: str, call_args: dict, content: dict) -> dict[str, object] | None:
    status = _clean_text(content.get("status") or content.get("state") or content.get("outcome"), 64)
    if tool_name in _CHECK_TOOL_NAMES:
        entry: dict[str, object] = {"kind": "check", "tool": tool_name}
        if status:
            entry["status"] = status
        if type(content.get("exit_code")) is int:
            entry["exit_code"] = content["exit_code"]
        if type(content.get("http_status")) is int:
            entry["http_status"] = content["http_status"]
        target = (
            _clean_text(call_args.get("suite_id") or call_args.get("target_id") or call_args.get("service"), 96)
            or _clean_text(content.get("service"), 96)
        )
        if not target and isinstance(call_args.get("argv"), (list, tuple)) and call_args["argv"]:
            target = safe_context_text(" ".join(str(x) for x in call_args["argv"][:4]))[:96]
        if target:
            entry["target"] = target
        raw_out = (
            content.get("stderr")
            if _is_error_return(content) and isinstance(content.get("stderr"), str) and content["stderr"].strip()
            else (content.get("stdout") or content.get("response_body") or content.get("message"))
        )
        if isinstance(raw_out, str) and raw_out.strip():
            entry["output_tail"] = _tail_excerpt(raw_out.strip(), _MAX_FINDING_TEXT_CHARS)
        return entry
    if tool_name in _DELIVERY_TOOL_NAMES:
        entry = {"kind": "delivery", "tool": tool_name}
        if status:
            entry["status"] = status
        for key in ("code", "candidate_id", "operation_id", "environment_id", "report_id"):
            val = _clean_text(content.get(key), 96)
            if val:
                entry[key] = val
        return entry
    return None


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
    read_paths: list[str] = []
    modified_map: dict[str, dict[str, object]] = {}
    recent_outcomes: list[dict[str, str]] = []
    recent_errors: list[dict[str, object]] = []
    check_findings: list[dict[str, object]] = []
    analysis_findings: list[dict[str, object]] = []
    call_by_id: dict[str, tuple[str, dict]] = {}
    task_goal: str | None = None

    def _add_unique(bucket: list[str], value: object, limit: int) -> None:
        if isinstance(value, str) and value and len(value) <= 160 and value not in bucket and len(bucket) < limit:
            bucket.append(safe_context_text(value))

    for message in dropped:
        if isinstance(message, ModelResponse):
            for part in message.parts:
                if isinstance(part, ToolCallPart):
                    tool_counts[part.tool_name] += 1
                    args = part.args_as_dict()
                    if part.tool_call_id:
                        call_by_id[part.tool_call_id] = (part.tool_name, args)
                    _add_unique(paths, args.get("path"), 32)
                    if part.tool_name in _READ_TOOL_NAMES:
                        _add_unique(read_paths, args.get("path"), 32)
                    _add_unique(operations, args.get("operation_id"), 24)
                    _add_unique(candidates, args.get("candidate_id"), 12)
                    _add_unique(environments, args.get("environment_id"), 8)
                    _add_unique(reports, args.get("report_id"), 12)
                elif isinstance(part, TextPart):
                    excerpt = _clean_text(part.content, _MAX_FINDING_TEXT_CHARS)
                    if excerpt:
                        analysis_findings.append({"kind": "analysis", "text": excerpt})
        elif isinstance(message, ModelRequest):
            for part in message.parts:
                if isinstance(part, UserPromptPart):
                    _inherit_prior_checkpoint(part.content, modified_map, read_paths)
                    if task_goal is None:
                        task_goal = _extract_goal_from_prompt(part.content)
                elif isinstance(part, RetryPromptPart):
                    msg = _clean_text(
                        part.content if isinstance(part.content, str) else json.dumps(part.content, ensure_ascii=False, default=str),
                        240,
                    )
                    recent_errors.append({
                        "tool": part.tool_name or "model",
                        "code": "retry_prompt",
                        **({"message": msg} if msg else {}),
                    })
                elif isinstance(part, ToolReturnPart) and isinstance(part.content, dict):
                    content = part.content
                    _, call_args = call_by_id.get(part.tool_call_id or "", (part.tool_name, {}))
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
                    if part.tool_name in _EDIT_TOOL_ACTIONS:
                        _record_modified_file(modified_map, part.tool_name, call_args, content)
                    elif part.tool_name in _READ_TOOL_NAMES:
                        _add_unique(read_paths, content.get("path") or call_args.get("path"), 32)
                    if _is_error_return(content):
                        recent_errors.append(_extract_error_entry(part.tool_name, call_args, content))
                    finding = _extract_finding_entry(part.tool_name, call_args, content)
                    if finding is not None:
                        check_findings.append(finding)

    modified_files = list(modified_map.values())[-32:]
    read_files = [path for path in read_paths if path not in modified_map][:32]
    key_findings = [*check_findings[-10:], *analysis_findings[-4:]]

    payload: dict[str, object] = {
        "marker": COMPACTION_MARKER,
        "previous_epoch": previous_epoch,
        "epoch_id": new_epoch,
        "dropped_message_count": len(dropped),
        "kept_previous_message_count": kept_previous_message_count,
        "note": (
            "早期对话与工具返回已按上限压缩，保留任务目标、文件改动、近期报错与关键检查结论；"
            "最新工作区状态和验收依据请以当前上下文及实时工具为准。"
        ),
        "task_goal": task_goal or "",
        "tool_call_counts": dict(sorted(tool_counts.items())),
        "modified_files": modified_files,
        "read_files": read_files,
        "touched_paths": paths,
        "operation_ids": operations,
        "candidate_ids": candidates,
        "environment_ids": environments,
        "report_ids": reports,
        "recent_errors": recent_errors[-8:],
        "key_findings": key_findings,
        "recent_outcomes": recent_outcomes[-12:],
    }
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    if len(encoded.encode("utf-8")) > _MAX_SUMMARY_BYTES:
        payload["key_findings"] = check_findings[-4:] + analysis_findings[-2:]
        payload["recent_errors"] = recent_errors[-4:]
        payload["modified_files"] = modified_files[-16:]
        payload["read_files"] = read_files[:16]
        payload["recent_outcomes"] = recent_outcomes[-6:]
        encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return encoded


def _compact_tool_call_args(part: ToolCallPart, max_args_bytes: int) -> ToolCallPart:
    raw = part.args
    if raw is None:
        return part
    raw_bytes = len(raw.encode("utf-8")) if isinstance(raw, str) else len(
        json.dumps(raw, ensure_ascii=False, default=str).encode("utf-8")
    )
    if raw_bytes <= max_args_bytes:
        return part
    parsed = part.args_as_dict()
    compact: dict[str, object] = {"_compacted": True}
    for key in _COMPACT_ARG_KEYS:
        if key not in parsed:
            continue
        val = parsed[key]
        if key == "argv":
            preview = _compact_argv_preview(val)
            if preview is not None:
                compact[key] = preview
        elif isinstance(val, str):
            compact[key] = safe_context_text(val)[:256]
        elif isinstance(val, (int, bool)):
            compact[key] = val
    return dataclasses.replace(part, args=compact, provider_details=None)


def _trim_matches(matches: list, budget_chars: int) -> tuple[list, bool]:
    if budget_chars <= 0:
        return [], bool(matches)
    kept: list = []
    used = 0
    for item in matches:
        serialized = json.dumps(item, ensure_ascii=False, default=str)
        if kept and used + len(serialized) > budget_chars:
            return kept, True
        if len(serialized) > budget_chars:
            if isinstance(item, dict):
                slim = {k: item[k] for k in ("path", "line", "column") if k in item}
                if isinstance(item.get("snippet"), str):
                    slim["snippet"] = _head_excerpt(item["snippet"], max(64, budget_chars // 2))
                kept.append(slim)
            return kept, len(matches) > len(kept)
        kept.append(item)
        used += len(serialized)
    return kept, False


def _trim_tool_return_content(content: object, max_content_bytes: int) -> object:
    if isinstance(content, str):
        return _head_excerpt(content, max(64, max_content_bytes))
    if not isinstance(content, dict):
        return _head_excerpt(str(content), max(64, max_content_bytes))

    summary: dict[str, object] = {"compacted": True}
    text_cap = max(160, max_content_bytes // 2)
    for key in _PRESERVED_RETURN_KEYS:
        if key not in content:
            continue
        val = content[key]
        if key == "writable_globs" and isinstance(val, (list, tuple)):
            summary[key] = [safe_context_text(str(item))[:128] for item in val[:32]]
        elif isinstance(val, str):
            summary[key] = _head_excerpt(val, text_cap)
        elif isinstance(val, (int, float, bool)) or val is None:
            summary[key] = val
        elif isinstance(val, (list, dict)):
            encoded = json.dumps(val, ensure_ascii=False, default=str)
            if len(encoded) <= text_cap:
                summary[key] = val
            else:
                summary[key] = _head_excerpt(encoded, text_cap)

    if max_content_bytes <= 0:
        return summary

    # 按正文配额对高信息量字段做定向摘录：错误/日志留尾，源码/差异/搜索留头。
    excerpt_budget = max(96, max_content_bytes)
    stderr_val = content.get("stderr")
    if isinstance(stderr_val, str) and stderr_val:
        trimmed_stderr = _tail_excerpt(stderr_val, excerpt_budget)
        summary["stderr"] = trimmed_stderr
        if len(trimmed_stderr) < len(stderr_val):
            summary["stderr_truncated"] = True

    stdout_val = content.get("stdout")
    if isinstance(stdout_val, str) and stdout_val:
        stdout_budget = excerpt_budget // 2 if "stderr" in summary else excerpt_budget
        trimmed_stdout = _tail_excerpt(stdout_val, max(64, stdout_budget))
        summary["stdout"] = trimmed_stdout
        if len(trimmed_stdout) < len(stdout_val):
            summary["stdout_truncated"] = True

    for head_key in ("content", "diff", "patch", "response_body"):
        head_val = content.get(head_key)
        if isinstance(head_val, str) and head_val:
            trimmed_head = _head_excerpt(head_val, excerpt_budget)
            summary[head_key] = trimmed_head
            if len(trimmed_head) < len(head_val):
                summary[f"{head_key}_truncated"] = True

    matches_val = content.get("matches")
    if isinstance(matches_val, list) and matches_val:
        trimmed_matches, truncated = _trim_matches(matches_val, excerpt_budget)
        summary["matches"] = trimmed_matches
        if truncated:
            summary["matches_truncated"] = True

    entries_val = content.get("entries")
    if isinstance(entries_val, list) and entries_val:
        trimmed_entries, truncated = _trim_matches(entries_val, excerpt_budget)
        summary["entries"] = trimmed_entries
        summary["entries_count"] = len(entries_val)
        if truncated:
            summary["entries_truncated"] = True

    return summary


def _trim_early_tool_outputs_preserving_prefix(
    messages: Sequence[ModelMessage],
    *,
    pending_call_ids: set[str],
    max_content_bytes: int,
    max_args_bytes: int = 1024,
    recent_message_count: int = 4,
    only_tool_names: frozenset[str] | None = None,
    trim_tool_calls_and_thinking: bool = False,
) -> tuple[list[ModelMessage], bool]:
    """第 1 层压缩：优先裁剪早期超大工具返回正文，严格保留 messages[0] 与最近消息不被破坏。"""
    total = len(messages)
    cutoff = max(1, total - recent_message_count)
    if cutoff <= 1:
        return list(messages), False

    changed_any = False
    out: list[ModelMessage] = []
    for idx, msg in enumerate(messages):
        if idx == 0 or idx >= cutoff:
            out.append(msg)
            continue

        if isinstance(msg, ModelRequest):
            changed = False
            new_parts = []
            for part in msg.parts:
                if isinstance(part, ToolReturnPart) and (
                    only_tool_names is None or part.tool_name in only_tool_names
                ):
                    serialized = json.dumps(part.content, ensure_ascii=False, default=str).encode("utf-8")
                    if len(serialized) > max_content_bytes:
                        summary = _trim_tool_return_content(part.content, max_content_bytes)
                        if isinstance(summary, dict):
                            summary.setdefault("tool_name", part.tool_name)
                        new_parts.append(ToolReturnPart(
                            tool_name=part.tool_name,
                            content=summary,
                            tool_call_id=part.tool_call_id,
                            timestamp=part.timestamp,
                        ))
                        changed = True
                        continue
                new_parts.append(part)
            if changed:
                changed_any = True
                out.append(ModelRequest(parts=new_parts, instructions=None))
            else:
                out.append(msg)
            continue

        if trim_tool_calls_and_thinking and isinstance(msg, ModelResponse):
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
                        or len((part.content or "").encode("utf-8")) > max(256, max_content_bytes // 2)
                    )
                    if too_large:
                        changed = True
                        if not has_non_thinking:
                            new_parts.append(ThinkingPart(content=safe_context_text(part.content or "")[:256]))
                        continue
                    new_parts.append(part)
                else:
                    new_parts.append(part)
            if changed:
                changed_any = True
                out.append(dataclasses.replace(msg, parts=new_parts))
            else:
                out.append(msg)
            continue

        out.append(msg)
    return out, changed_any


def _trim_verbose_messages(
    messages: Sequence[ModelMessage],
    *,
    pending_call_ids: set[str],
    max_content_bytes: int = 2048,
    max_args_bytes: int = 1024,
    recent_message_count: int = 4,
    recent_content_bytes: int | None = None,
    recent_args_bytes: int | None = None,
) -> list[ModelMessage]:
    """渐进裁剪超长消息：更早消息收紧正文配额，最近消息保留更高正文配额。"""
    total = len(messages)
    recent_start = max(0, total - recent_message_count)
    high_content = recent_content_bytes if recent_content_bytes is not None else max(max_content_bytes * 3, 2048)
    high_args = recent_args_bytes if recent_args_bytes is not None else max(max_args_bytes * 2, 1024)

    trimmed: list[ModelMessage] = []
    for idx, msg in enumerate(messages):
        content_limit = high_content if idx >= recent_start else max_content_bytes
        args_limit = high_args if idx >= recent_start else max_args_bytes

        if isinstance(msg, ModelRequest):
            changed = False
            new_parts = []
            for part in msg.parts:
                if isinstance(part, ToolReturnPart):
                    serialized = json.dumps(part.content, ensure_ascii=False, default=str).encode("utf-8")
                    if len(serialized) > content_limit:
                        summary = _trim_tool_return_content(part.content, content_limit)
                        if isinstance(summary, dict):
                            summary.setdefault("tool_name", part.tool_name)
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
                    compacted_part = _compact_tool_call_args(part, args_limit)
                    if compacted_part is not part:
                        changed = True
                    new_parts.append(compacted_part)
                elif isinstance(part, ThinkingPart):
                    too_large = (
                        bool(part.signature)
                        or bool(part.provider_details)
                        or len((part.content or "").encode("utf-8")) > max(256, content_limit // 2)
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


def _pick_better(
    best_raw: bytes,
    best_jsonb: int,
    candidate_raw: bytes,
    candidate_jsonb: int,
    effective_hard: int,
) -> tuple[bytes, int]:
    candidate_fits = candidate_jsonb <= effective_hard and len(candidate_raw) <= effective_hard
    best_fits = best_jsonb <= effective_hard and len(best_raw) <= effective_hard
    if candidate_fits and not best_fits:
        return candidate_raw, candidate_jsonb
    if candidate_fits == best_fits and candidate_jsonb < best_jsonb:
        return candidate_raw, candidate_jsonb
    return best_raw, best_jsonb


_TRIM_PROFILES: tuple[tuple[int, int, int, int], ...] = (
    # (older_content, recent_content, older_args, recent_args)
    (4096, 12288, 1024, 2048),
    (1536, 6144, 768, 1536),
    (512, 2048, 512, 1024),
    (256, 768, 256, 512),
    (128, 256, 256, 256),
    (0, 128, 128, 256),
    (0, 0, 128, 128),
)


_EARLY_READ_TRIM_CAPS: tuple[int, ...] = (4096, 1536, 512, 128, 0)
_EARLY_ALL_TRIM_PROFILES: tuple[tuple[int, int], ...] = (
    (4096, 1024),
    (1536, 768),
    (512, 512),
    (128, 256),
    (0, 128),
)


def _compute_hysteresis_target(
    effective_soft: int,
    effective_hard: int,
    *,
    target_bytes: int | None,
) -> int:
    if target_bytes is not None:
        floor = min(4096, effective_soft)
        return max(floor, min(effective_soft, effective_hard, target_bytes))
    hysteresis = int(effective_soft * HISTORY_SOFT_HYSTERESIS_RATIO)
    floor = min(4096, effective_soft)
    return max(floor, min(effective_soft, effective_hard, hysteresis))


def compact_history_if_needed(
    history: Sequence[ModelMessage],
    new_messages: Sequence[ModelMessage],
    *,
    epoch_id: str,
    soft_limit: int = HISTORY_SOFT_LIMIT_BYTES,
    hard_limit: int = HISTORY_HARD_LIMIT_BYTES,
    target_bytes: int | None = None,
) -> tuple[bytes, str, bool]:
    """Return canonical history bytes, effective epoch_id, and whether compaction ran.

    Layer 0: Strip redundant ModelRequest.instructions (always) and old ThinkingPart signatures.
    Layer 1: Trim verbose early tool returns first while preserving messages[0] prefix for Prompt Cache.
    Layer 2: Fold early atomic blocks into a checkpoint summary with hysteresis headroom only when needed.
    """
    combined = strip_redundant_instructions([*history, *new_messages])
    raw, raw_jsonb = _measure_history(combined)
    effective_hard = _effective_hard_limit(hard_limit)
    effective_soft = min(soft_limit, effective_hard)
    needs_compact = (
        len(raw) > effective_soft
        or raw_jsonb > effective_hard
        or (target_bytes is not None and len(raw) > target_bytes)
    )
    if not needs_compact:
        return raw, epoch_id, False

    goal_bytes = _compute_hysteresis_target(effective_soft, effective_hard, target_bytes=target_bytes)
    new_epoch = next_epoch_id(epoch_id)
    pending_ids = _pending_tool_call_ids(combined)
    best_raw, best_jsonb = raw, raw_jsonb

    # 第 0b 层：先清理已结束早期轮次的 ThinkingPart 签名与供应商细节（保留最近 2 步）。
    working, stripped_thinking = _strip_old_thinking_metadata(combined, keep_recent_responses=2)
    if stripped_thinking:
        w_raw, w_jsonb = _measure_history(working)
        best_raw, best_jsonb = _pick_better(best_raw, best_jsonb, w_raw, w_jsonb, effective_hard)
        if len(w_raw) <= goal_bytes and w_jsonb <= effective_hard:
            return w_raw, new_epoch, True

    # 第 1 层（优先保护 Prompt Cache）：先裁剪早期超大工具返回正文，不动 messages[0] 原始前缀。
    for cap in _EARLY_READ_TRIM_CAPS:
        trimmed_read, changed = _trim_early_tool_outputs_preserving_prefix(
            working,
            pending_call_ids=pending_ids,
            max_content_bytes=cap,
            only_tool_names=_READ_TOOL_NAMES,
            trim_tool_calls_and_thinking=False,
        )
        if not changed:
            continue
        c_raw, c_jsonb = _measure_history(trimmed_read)
        best_raw, best_jsonb = _pick_better(best_raw, best_jsonb, c_raw, c_jsonb, effective_hard)
        if len(c_raw) <= goal_bytes and c_jsonb <= effective_hard:
            return c_raw, new_epoch, True

    for content_cap, args_cap in _EARLY_ALL_TRIM_PROFILES:
        trimmed_all, changed = _trim_early_tool_outputs_preserving_prefix(
            working,
            pending_call_ids=pending_ids,
            max_content_bytes=content_cap,
            max_args_bytes=args_cap,
            only_tool_names=None,
            trim_tool_calls_and_thinking=True,
        )
        if not changed:
            continue
        c_raw, c_jsonb = _measure_history(trimmed_all)
        best_raw, best_jsonb = _pick_better(best_raw, best_jsonb, c_raw, c_jsonb, effective_hard)
        if len(c_raw) <= goal_bytes and c_jsonb <= effective_hard:
            return c_raw, new_epoch, True

    # 第 2 层（兜底）：第 0+1 层后仍超目标时，基于原始语义块折叠早期消息并压出迟滞余量。
    blocks = _group_atomic_steps(working, len(history))
    new_start_block = len(blocks)
    consumed = 0
    for idx, (blk, _) in enumerate(blocks):
        if consumed + len(blk) > len(history) or _block_has_pending(blk, pending_ids):
            new_start_block = idx
            break
        consumed += len(blk)
    if not new_messages and len(blocks) > 1 and new_start_block >= len(blocks):
        new_start_block = len(blocks) - 1

    for drop_blocks in range(1, new_start_block + 1):
        dropped = [msg for blk, _ in blocks[:drop_blocks] for msg in blk]
        kept_blocks = blocks[drop_blocks:]
        kept = [msg for blk, _ in kept_blocks for msg in blk]
        kept_hist_count = sum(hc for _, hc in kept_blocks)
        candidate = _build_candidate(
            dropped, kept, epoch_id=epoch_id, new_epoch=new_epoch,
            kept_previous_message_count=kept_hist_count,
        )
        candidate_raw, candidate_jsonb = _measure_history(candidate)
        best_raw, best_jsonb = _pick_better(best_raw, best_jsonb, candidate_raw, candidate_jsonb, effective_hard)
        if len(candidate_raw) <= goal_bytes and candidate_jsonb <= effective_hard:
            return candidate_raw, new_epoch, True

    base_dropped = [msg for blk, _ in blocks[:new_start_block] for msg in blk]
    tail_blocks = blocks[new_start_block:]
    tail_messages = [msg for blk, _ in tail_blocks for msg in blk]
    tail_hist_count = sum(hc for _, hc in tail_blocks)
    for older_c, recent_c, older_a, recent_a in _TRIM_PROFILES:
        trimmed_tail = _trim_verbose_messages(
            tail_messages,
            pending_call_ids=pending_ids,
            max_content_bytes=older_c,
            max_args_bytes=older_a,
            recent_content_bytes=recent_c,
            recent_args_bytes=recent_a,
        )
        candidate = _build_candidate(
            base_dropped, trimmed_tail, epoch_id=epoch_id, new_epoch=new_epoch,
            kept_previous_message_count=tail_hist_count,
        )
        candidate_raw, candidate_jsonb = _measure_history(candidate)
        best_raw, best_jsonb = _pick_better(best_raw, best_jsonb, candidate_raw, candidate_jsonb, effective_hard)
        if len(candidate_raw) <= goal_bytes and candidate_jsonb <= effective_hard:
            return candidate_raw, new_epoch, True

    for extra_drop in range(1, len(tail_blocks)):
        if _block_has_pending(tail_blocks[extra_drop - 1][0], pending_ids):
            break
        dropped = base_dropped + [msg for blk, _ in tail_blocks[:extra_drop] for msg in blk]
        remaining_blocks = tail_blocks[extra_drop:]
        remaining_msgs = [msg for blk, _ in remaining_blocks for msg in blk]
        remaining_hist = sum(hc for _, hc in remaining_blocks)
        for older_c, recent_c, older_a, recent_a in ((1536, 4096, 512, 1024), (256, 768, 256, 512), (0, 128, 128, 256), (0, 0, 128, 128)):
            trimmed = _trim_verbose_messages(
                remaining_msgs,
                pending_call_ids=pending_ids,
                max_content_bytes=older_c,
                max_args_bytes=older_a,
                recent_content_bytes=recent_c,
                recent_args_bytes=recent_a,
            )
            candidate = _build_candidate(
                dropped, trimmed, epoch_id=epoch_id, new_epoch=new_epoch,
                kept_previous_message_count=remaining_hist,
            )
            candidate_raw, candidate_jsonb = _measure_history(candidate)
            best_raw, best_jsonb = _pick_better(best_raw, best_jsonb, candidate_raw, candidate_jsonb, effective_hard)
            if len(candidate_raw) <= goal_bytes and candidate_jsonb <= effective_hard:
                return candidate_raw, new_epoch, True

    return best_raw, new_epoch, True


def compact_messages_if_needed(
    messages: Sequence[ModelMessage],
    *,
    epoch_id: str,
    last_context_tokens: int | None = None,
    context_window_tokens: int | None = None,
    soft_limit: int = HISTORY_SOFT_LIMIT_BYTES,
    hard_limit: int = HISTORY_HARD_LIMIT_BYTES,
) -> tuple[list[ModelMessage], str, bool]:
    """按上下文窗口占用比例（带迟滞余量）或字节上限压缩消息列表，保留待决工具调用不被拆散。"""
    if not messages:
        return [], epoch_id, False

    slimmed = strip_redundant_instructions(messages)
    target_bytes: int | None = None
    if (
        last_context_tokens is not None
        and context_window_tokens
        and context_window_tokens > 0
        and last_context_tokens >= int(context_window_tokens * CONTEXT_WINDOW_COMPACT_RATIO)
    ):
        current_raw, _ = _measure_history(slimmed)
        current_ratio = last_context_tokens / context_window_tokens
        scale = min(0.70, max(0.35, CONTEXT_WINDOW_TARGET_RATIO / current_ratio))
        target_bytes = max(4096, min(soft_limit, int(len(current_raw) * scale)))

    raw, new_epoch, compacted = compact_history_if_needed(
        slimmed,
        (),
        epoch_id=epoch_id,
        soft_limit=soft_limit,
        hard_limit=hard_limit,
        target_bytes=target_bytes,
    )
    if not compacted:
        return slimmed, epoch_id, False
    return list(ModelMessagesTypeAdapter.validate_json(raw)), new_epoch, True
