"""Bounded, redacted argument and output summaries for Agent tool timelines and live streams."""

from __future__ import annotations

from collections.abc import Sequence
import json
import re
from typing import Any

from modules.tool_gateway.url_safety import sanitize_url_for_display
from .stream_store import sanitize_display_text

MAX_ARGUMENTS_SUMMARY_CHARS = 480
MAX_OUTPUT_SUMMARY_CHARS = 960
_MAX_FIELD_CHARS = 160
_MAX_OUTPUT_LINES = 6
_MAX_LINE_CHARS = 200
_MAX_ARGV_ITEMS = 16

_INLINE_SECRET_KV_RE = re.compile(
    r"(?i)(\b(?:password|passwd|secret|token|api[_-]?key|access[_-]?key|private[_-]?key|authorization|cookie)\b\s*[:=]\s*)"
    r"(\"[^\"]*\"|'[^']*'|[^\s,;]+)"
)
_SINGLE_LINE_CTRL_RE = re.compile(r"[\x00-\x1f\x7f]+")
_MULTILINE_CTRL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")

_FORBIDDEN_ARG_KEYS = frozenset({
    "content_utf8", "content", "old_text", "new_text", "edits", "source_text",
    "headers", "extra_headers", "body", "body_utf8", "body_text", "body_json",
    "api_key", "token", "secret", "password", "passwd", "authorization",
    "cookie", "credentials", "private_key", "access_key", "content_base64",
    "value", "text", "message",
})

_SENSITIVE_CLI_FLAGS = frozenset({
    "-p", "--password", "--passwd", "--token", "--api-key", "--apikey",
    "--secret", "--auth", "--authorization", "--header", "-h",
})

_WHITELIST_SCALAR_KEYS = (
    "path", "file_path", "relative_path", "target_path",
    "glob", "pattern", "query", "filter_expr",
    "command", "suite_id", "target_id", "action", "phase", "phase_id", "probe_key",
    "working_dir",
    "binding_id", "environment_id", "plan_id", "release_id",
    "operation_id", "candidate_id", "work_item_id", "incident_id",
    "question_id", "message_id", "reply_to", "to_work_item_id", "workspace_id", "proposal_id",
)

_FAILURE_STATUSES = frozenset({
    "failed", "rejected", "error", "denied", "timed_out", "timeout",
    "unusable", "cancelled", "interrupted",
})

_ERROR_CODE_EXACT = frozenset({
    "error", "failed", "rejected", "denied", "forbidden", "timeout",
    "timed_out", "invalid", "conflict",
})

_ERROR_CODE_SUFFIXES = (
    "_forbidden", "_failed", "_invalid", "_not_found", "_denied", "_rejected",
    "_conflict", "_timeout", "_timed_out", "_unavailable", "_exceeded",
    "_mismatch", "_required", "_missing", "_unsupported", "_disabled",
    "_closed", "_stale", "_error", "_too_large", "_not_ready", "_not_allowed",
    "_unusable",
)


def _truncate(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    if limit <= 1:
        return text[:limit]
    return text[: limit - 1].rstrip() + "…"


def _sanitize_text(value: str, *, multiline: bool = False) -> str:
    redacted = sanitize_display_text(value)
    redacted = _INLINE_SECRET_KV_RE.sub(r"\1[REDACTED]", redacted)
    if multiline:
        normalized = redacted.replace("\r\n", "\n").replace("\r", "\n")
        cleaned = _MULTILINE_CTRL_RE.sub("", normalized)
        return cleaned.strip()
    cleaned = _SINGLE_LINE_CTRL_RE.sub(" ", redacted)
    return re.sub(r"[ \t]{2,}", " ", cleaned).strip()


def _coerce_args_dict(args: object) -> dict[str, Any] | None:
    if isinstance(args, dict):
        return args
    if isinstance(args, str):
        trimmed = args.strip()
        if not trimmed:
            return None
        try:
            parsed = json.loads(trimmed)
        except ValueError:
            return None
        return parsed if isinstance(parsed, dict) else None
    dump = getattr(args, "model_dump", None)
    if callable(dump):
        try:
            dumped = dump(mode="json")
        except Exception:
            return None
        return dumped if isinstance(dumped, dict) else None
    return None


def _format_argv(argv: Sequence[Any]) -> str | None:
    tokens: list[str] = []
    redact_next = False
    for raw in argv[:_MAX_ARGV_ITEMS]:
        if not isinstance(raw, str):
            continue
        item = _sanitize_text(raw, multiline=False)
        if not item:
            continue
        if redact_next:
            tokens.append("[REDACTED]")
            redact_next = False
            continue
        lower = item.casefold()
        if lower in _SENSITIVE_CLI_FLAGS:
            tokens.append(item)
            redact_next = True
            continue
        tokens.append(_truncate(item, 80))
    if not tokens:
        return None
    suffix = f" (+{len(argv) - _MAX_ARGV_ITEMS})" if len(argv) > _MAX_ARGV_ITEMS else ""
    return _truncate(" ".join(tokens) + suffix, _MAX_FIELD_CHARS)


def _format_str_list(values: Any, *, max_items: int) -> str | None:
    if not isinstance(values, (list, tuple)):
        return None
    cleaned = [_truncate(_sanitize_text(v, multiline=False), 64) for v in values[:max_items] if isinstance(v, str)]
    cleaned = [item for item in cleaned if item]
    if not cleaned:
        return None
    suffix = f",+{len(values) - max_items}" if len(values) > max_items else ""
    return _truncate(",".join(cleaned) + suffix, _MAX_FIELD_CHARS)


def _format_line_range(data: dict[str, Any]) -> str | None:
    start = data.get("start_line")
    end = data.get("end_line")
    max_lines = data.get("max_lines")
    has_start = type(start) is int and start >= 0
    has_end = type(end) is int and end >= 0
    if has_start and has_end:
        return f"lines={start}-{end}"
    if has_start:
        if type(max_lines) is int and max_lines > 0:
            return f"lines={start}+{max_lines}"
        return f"start_line={start}"
    if has_end:
        return f"end_line={end}"
    return None


def summarize_tool_arguments(tool_name: str, args: object) -> str | None:
    """Extract a bounded, allowlisted and redacted argument summary for display."""
    _ = tool_name
    data = _coerce_args_dict(args)
    if not data:
        return None
    parts: list[str] = []
    consumed: set[str] = set()

    service = data.get("service")
    if isinstance(service, str) and service.strip():
        safe_svc = _truncate(_sanitize_text(service, multiline=False), 64)
        if safe_svc:
            parts.append(f"service={safe_svc}")
            consumed.add("service")

    method = data.get("method")
    raw_path = data.get("path")
    if isinstance(method, str) and method.strip() and isinstance(raw_path, str) and raw_path.strip():
        safe_method = _truncate(_sanitize_text(method, multiline=False).upper(), 16)
        safe_path = _truncate(_sanitize_text(raw_path, multiline=False), _MAX_FIELD_CHARS)
        if safe_method and safe_path:
            parts.append(f"{safe_method} {safe_path}")
            consumed.update({"method", "path"})

    raw_url = data.get("url")
    if isinstance(raw_url, str) and raw_url.strip():
        safe_url = sanitize_url_for_display(raw_url)
        if safe_url:
            parts.append(f"url={_truncate(_sanitize_text(safe_url, multiline=False), _MAX_FIELD_CHARS)}")
        consumed.add("url")

    raw_argv = data.get("argv")
    if isinstance(raw_argv, (list, tuple)) and raw_argv:
        formatted_argv = _format_argv(raw_argv)
        if formatted_argv:
            parts.append(f"argv={formatted_argv}")
        consumed.add("argv")

    if (line_range := _format_line_range(data)) is not None:
        parts.append(line_range)
        consumed.update({"start_line", "end_line", "max_lines"})

    for list_key, max_items in (("paths", 4), ("domains", 3)):
        if list_key in data and (formatted := _format_str_list(data.get(list_key), max_items=max_items)):
            parts.append(f"{list_key}={formatted}")
            consumed.add(list_key)

    for key in _WHITELIST_SCALAR_KEYS:
        if key in consumed or key in _FORBIDDEN_ARG_KEYS:
            continue
        val = data.get(key)
        if not isinstance(val, str):
            continue
        cleaned = _sanitize_text(val, multiline=False)
        if not cleaned or (key == "working_dir" and cleaned == "."):
            continue
        parts.append(f"{key}={_truncate(cleaned, _MAX_FIELD_CHARS)}")

    if not parts:
        return None
    joined = _sanitize_text(" ".join(parts), multiline=False)
    return _truncate(joined, MAX_ARGUMENTS_SUMMARY_CHARS) if joined else None


def _is_error_code(code: str) -> bool:
    lower = code.strip().casefold()
    if not lower:
        return False
    if lower in _ERROR_CODE_EXACT:
        return True
    return any(lower.endswith(suffix) for suffix in _ERROR_CODE_SUFFIXES)


def _is_tool_output_ok(content: object, *, is_retry: bool) -> bool:
    if is_retry:
        return False
    if not isinstance(content, dict):
        return True
    if isinstance(content.get("ok"), bool) and not content["ok"]:
        return False
    if content.get("timed_out") is True:
        return False
    err = content.get("error")
    if err is not None and err is not False and err != "" and err != {} and err != []:
        return False
    exit_code = content.get("exit_code")
    if type(exit_code) is int and exit_code != 0:
        return False
    for status_key in ("http_status", "status_code"):
        code_val = content.get(status_key)
        if type(code_val) is int and code_val >= 400:
            return False
    status = content.get("status") or content.get("state")
    if isinstance(status, str) and status.strip().casefold() in _FAILURE_STATUSES:
        return False
    if content.get("usable") is False or content.get("result") in {"failed", "error", "unusable"}:
        return False
    report = content.get("report")
    if isinstance(report, dict) and report.get("valid") is False:
        return False
    code = content.get("code")
    if isinstance(code, str) and _is_error_code(code):
        return False
    return True


def _extract_nonempty_lines(raw: Any, *, max_lines: int = _MAX_OUTPUT_LINES) -> list[str]:
    if not isinstance(raw, str) or not raw.strip():
        return []
    sanitized = _sanitize_text(raw, multiline=True)
    lines: list[str] = []
    for line in sanitized.splitlines():
        trimmed = line.strip()
        if not trimmed:
            continue
        lines.append(_truncate(trimmed, _MAX_LINE_CHARS))
        if len(lines) >= max_lines:
            break
    return lines


def _summarize_retry_content(content: object) -> str:
    if isinstance(content, list):
        items: list[str] = []
        for entry in content[:4]:
            if not isinstance(entry, dict):
                continue
            loc = entry.get("loc")
            loc_text = ".".join(str(part) for part in loc) if isinstance(loc, (list, tuple)) else ""
            err_type = entry.get("type") or entry.get("msg")
            err_text = _sanitize_text(str(err_type), multiline=False) if err_type else ""
            if loc_text and err_text:
                items.append(f"{loc_text} ({_truncate(err_text, 80)})")
            elif loc_text or err_text:
                items.append(_truncate(loc_text or err_text, 96))
        if items:
            return _truncate(_sanitize_text("validation_error: " + "; ".join(items), multiline=False), MAX_OUTPUT_SUMMARY_CHARS)
        return "tool_arguments_invalid"
    if isinstance(content, str) and content.strip():
        cleaned = _sanitize_text(content, multiline=False)
        if cleaned:
            return _truncate(cleaned, MAX_OUTPUT_SUMMARY_CHARS)
    return "tool_retry_requested"


def _extract_error_brief(err: Any) -> str | None:
    if isinstance(err, str) and err.strip():
        return _truncate(_sanitize_text(err, multiline=False), 160)
    if isinstance(err, dict):
        pieces = []
        for key in ("code", "type", "message"):
            val = err.get(key)
            if isinstance(val, str) and val.strip():
                pieces.append(_truncate(_sanitize_text(val, multiline=False), 120))
        if pieces:
            return ": ".join(pieces)
    return None


def summarize_tool_output(
    tool_name: str, content: object, *, is_retry: bool = False,
) -> tuple[str | None, bool]:
    """Classify tool outcome and build a bounded, redacted output summary."""
    _ = tool_name
    ok = _is_tool_output_ok(content, is_retry=is_retry)
    if is_retry:
        return _summarize_retry_content(content), False

    if isinstance(content, str):
        lines = _extract_nonempty_lines(content)
        if not lines:
            return None, ok
        return _truncate("\n".join(lines), MAX_OUTPUT_SUMMARY_CHARS), ok

    if not isinstance(content, dict):
        return None, ok

    header_parts: list[str] = []
    exit_code = content.get("exit_code")
    if type(exit_code) is int:
        header_parts.append(f"exit_code={exit_code}")
    http_status = content.get("http_status")
    if type(http_status) is not int:
        http_status = content.get("status_code")
    if type(http_status) is int:
        header_parts.append(f"http_status={http_status}")
    status = content.get("status") or content.get("state")
    if isinstance(status, str) and status.strip():
        header_parts.append(f"status={_truncate(_sanitize_text(status, multiline=False), 48)}")
    code = content.get("code")
    if isinstance(code, str) and code.strip():
        header_parts.append(f"code={_truncate(_sanitize_text(code, multiline=False), 80)}")
    if content.get("timed_out") is True:
        header_parts.append("timed_out=true")
    if (err_brief := _extract_error_brief(content.get("error"))) is not None:
        header_parts.append(f"error={err_brief}")

    report = content.get("report")
    if isinstance(report, dict) and isinstance(report.get("valid"), bool):
        header_parts.append(f"valid={str(report['valid']).lower()}")
        if isinstance(report.get("errors"), list) and report["errors"]:
            header_parts.append(f"errors={len(report['errors'])}")

    if not header_parts:
        for count_key, label in (("result_count", "results"), ("total_lines", "lines")):
            val = content.get(count_key)
            if type(val) is int:
                header_parts.append(f"{label}={val}")
        for seq_key in ("matches", "entries", "files"):
            seq_val = content.get(seq_key)
            if isinstance(seq_val, list):
                header_parts.append(f"{seq_key}={len(seq_val)}")

    sections: list[str] = []
    if header_parts:
        sections.append(" ".join(header_parts))

    hint = content.get("diagnostic_hint")
    if isinstance(hint, str) and hint.strip():
        safe_hint = _truncate(_sanitize_text(hint, multiline=False), 240)
        if safe_hint:
            sections.append(f"hint: {safe_hint}")

    stderr_lines = _extract_nonempty_lines(content.get("stderr"))
    if stderr_lines:
        prefix = "stderr: " if len(stderr_lines) == 1 else "stderr:\n"
        sections.append(prefix + "\n".join(stderr_lines))

    stdout_lines = _extract_nonempty_lines(content.get("stdout"))
    if stdout_lines:
        prefix = "stdout: " if len(stdout_lines) == 1 else "stdout:\n"
        sections.append(prefix + "\n".join(stdout_lines))

    if not hint and not stderr_lines and not stdout_lines:
        msg = content.get("message")
        if isinstance(msg, str) and msg.strip():
            safe_msg = _truncate(_sanitize_text(msg, multiline=False), 240)
            if safe_msg:
                sections.append(safe_msg)

    if not sections:
        return None, ok
    combined = _sanitize_text("\n".join(sections), multiline=True)
    return (_truncate(combined, MAX_OUTPUT_SUMMARY_CHARS) if combined else None), ok
