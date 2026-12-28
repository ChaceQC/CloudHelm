"""工具参数与输出的脱敏、JSONB 字节裁剪及多行展示摘要。"""

from __future__ import annotations

from collections.abc import Callable, Sequence
import json
import math
import re
from typing import Any

from modules.common.text_safety import safe_context_text, secret_context_path
from modules.common.url_safety import sanitize_url_for_display

MAX_ARGUMENTS_SUMMARY_CHARS = 1600
MAX_OUTPUT_SUMMARY_CHARS = 3200
MAX_TOOL_IO_JSONB_BYTES = 63488

_REDACTED = "[REDACTED]"
_REDACTED_PATH = "[REDACTED_PATH]"
_MAX_SANITIZE_DEPTH = 32

_CAMEL_BOUNDARY_RE = re.compile(r"([a-z0-9])([A-Z])")
_SINGLE_LINE_CTRL_RE = re.compile(r"[\x00-\x1f\x7f]+")
_MULTILINE_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_INLINE_SECRET_KV_RE = re.compile(
    r"(?i)(?P<prefix>(?P<q>[\"']?)\b(?:password|passwd|secret|token|api[_-]?key|"
    r"access[_-]?key|private[_-]?key|authorization|cookie)\b(?P=q)[ \t]*[:=](?!=)[ \t]*)"
    r"(?P<value>(?:Bearer|Basic)[ \t]+[^\s,;]+|\"[^\r\n\"]*\"|'[^\r\n']*'|[^\s,;&]+)"
)
_SAFE_INLINE_VALUES = frozenset({
    "", "[redacted]", "redacted", "***", "none", "null", "undefined", "true", "false",
})
_CODE_TYPE_WORDS = frozenset({
    "str", "string", "int", "integer", "float", "number", "bool", "boolean", "bytes",
    "any", "unknown", "void", "never", "object", "dict", "list", "tuple", "set",
    "optional", "annotated", "literal", "union", "secretstr", "identifier", "safeidentifier",
})

_NON_SECRET_EXACT_KEYS = frozenset({
    "tokens", "max_tokens", "max_output_tokens", "prompt_tokens", "completion_tokens",
    "input_tokens", "output_tokens", "cached_input_tokens", "context_tokens",
    "context_window_tokens", "total_tokens", "reasoning_tokens",
    "secret_version_id", "secret_ref", "secret_refs", "secret_name", "auth_mode",
})
_NON_SECRET_KEY_PREFIXES = ("has_", "is_", "allow_", "require_", "max_", "min_", "num_", "total_")
_NON_SECRET_KEY_SUFFIXES = (
    "_tokens", "_count", "_unit", "_limit", "_length", "_revision", "_id", "_ids",
    "_ref", "_refs", "_name", "_path", "_file", "_env", "_mode", "_ready", "_status",
    "_type", "_kind", "_header", "_headers", "_algorithm", "_policy", "_field",
    "_required", "_enabled", "_hint", "_mask", "_digest", "_envelope", "_label", "_title",
    "_summary", "_error", "_code", "_url", "_uri", "_endpoint", "_scope", "_version",
)
_SECRET_KEY_RE = re.compile(
    r"(?:^|_)(?:password|passwd|passphrase|secret|secrets|token|tokens|api_?key|"
    r"access_?key|private_?key|secret_?key|authorization|cookie|cookies|credential|credentials)(?:$|_)"
)
_SENSITIVE_HEADER_KEYS = frozenset({
    "authorization", "cookie", "set_cookie", "proxy_authorization",
    "x_api_key", "x_auth_token", "x_access_token", "x_csrf_token", "x_xsrf_token",
})
_HEADER_DICT_KEYS = frozenset({"headers", "extra_headers"})
_PATH_FIELDS = frozenset({"path", "file_path", "relative_path", "target_path", "working_dir"})
_PATH_BOUND_CONTENT_FIELDS = frozenset({
    "content", "content_utf8", "old_text", "new_text", "edits", "patch", "diff",
    "text", "lines", "stdout", "stderr", "matches", "files", "snippet",
})
_PATH_LIST_FIELDS = frozenset({"paths", "files"})
_SENSITIVE_LONG_CLI_FLAGS = frozenset({
    "--password", "--passwd", "--token", "--api-key", "--apikey",
    "--secret", "--auth", "--authorization", "--header",
})
_SENSITIVE_SHORT_CLI_FLAGS = frozenset({"-p", "-H"})

_TRUNCATE_FIELD_PRIORITY = (
    "stdout", "stderr", "content_utf8", "content", "patch", "diff",
    "text", "new_text", "old_text", "body_text", "body_utf8", "body",
    "snippet", "source_text", "message", "output", "value",
)
_TRUNCATE_FIELD_RANK = {name: idx for idx, name in enumerate(_TRUNCATE_FIELD_PRIORITY)}
_TRUNCATE_LIST_RANK = {name: idx for idx, name in enumerate(("matches", "entries", "files", "lines", "results", "edits"))}
_EDIT_TOOL_ALIASES = {
    "workspace_apply_patch": "workspace.apply_patch",
    "workspace_create_file": "workspace.create_file",
    "workspace_delete_file": "workspace.delete_file",
}
_GENERAL_SCALAR_KEYS = (
    "path", "file_path", "relative_path", "target_path",
    "query", "glob", "pattern", "filter_expr",
    "command", "suite_id", "target_id", "action", "phase", "phase_id", "probe_key",
    "working_dir", "binding_id", "environment_id", "plan_id", "release_id",
    "operation_id", "candidate_id", "work_item_id", "incident_id",
    "question_id", "message_id", "reply_to", "to_work_item_id", "workspace_id",
    "proposal_id", "child_session_id", "role", "title",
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
    "_closed", "_stale", "_error", "_too_large", "_not_ready", "_not_allowed", "_unusable",
)


def _normalize_key(key: str) -> str:
    return _CAMEL_BOUNDARY_RE.sub(r"\1_\2", key.replace("\x00", "")).casefold().replace("-", "_").strip()


def _is_secret_key(key: str) -> bool:
    norm = _normalize_key(key)
    if not norm or norm in _NON_SECRET_EXACT_KEYS:
        return False
    if norm.startswith(_NON_SECRET_KEY_PREFIXES) or norm.endswith(_NON_SECRET_KEY_SUFFIXES):
        return False
    return _SECRET_KEY_RE.search(norm) is not None


def _is_sensitive_header_key(key: str) -> bool:
    norm = _normalize_key(key)
    return bool(norm) and (norm in _SENSITIVE_HEADER_KEYS or _SECRET_KEY_RE.search(norm) is not None)


def _is_sensitive_path(value: str) -> bool:
    cleaned = value.replace("\x00", "").strip().replace("\\", "/")
    return bool(cleaned) and secret_context_path(cleaned)


def _redact_inline_kv_match(match: re.Match[str]) -> str:
    prefix, raw_val = match.group("prefix"), match.group("value")
    unquoted = raw_val[1:-1] if len(raw_val) >= 2 and raw_val[0] == raw_val[-1] and raw_val[0] in "\"'" else raw_val
    stripped = unquoted.strip()
    if stripped.casefold() in _SAFE_INLINE_VALUES:
        return match.group(0)
    if ":" in prefix and raw_val == unquoted:
        if re.split(r"[\[\]|(),;{}]+", stripped, maxsplit=1)[0].casefold() in _CODE_TYPE_WORDS:
            return match.group(0)
    return f"{prefix}{_REDACTED}"


def _sanitize_preserved_text(value: str) -> str:
    """脱敏字符串中的凭据与空字节，完整保留换行与代码缩进。"""
    cleaned = _INLINE_SECRET_KV_RE.sub(_redact_inline_kv_match, safe_context_text(value.replace("\x00", "")))
    return _MULTILINE_CTRL_RE.sub("", cleaned.replace("\r\n", "\n").replace("\r", "\n"))


def _sanitize_single_line(value: str) -> str:
    return re.sub(r"[ \t]{2,}", " ", _SINGLE_LINE_CTRL_RE.sub(" ", _sanitize_preserved_text(value))).strip()


def _truncate(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] if limit <= 1 else text[: limit - 1].rstrip() + "…"


def _is_sensitive_cli_flag(token: str) -> bool:
    return token in _SENSITIVE_SHORT_CLI_FLAGS or token.casefold() in _SENSITIVE_LONG_CLI_FLAGS


def _sanitize_argv_list(argv: Sequence[Any], depth: int) -> list[Any]:
    out: list[Any] = []
    redact_next = False
    for raw in argv:
        if redact_next:
            out.append(_REDACTED)
            redact_next = False
            continue
        if not isinstance(raw, str):
            out.append(_sanitize_node(raw, depth + 1))
            continue
        cleaned = raw.replace("\x00", "")
        if _is_sensitive_cli_flag(cleaned):
            out.append(cleaned)
            redact_next = True
        elif "=" in cleaned and _is_sensitive_cli_flag(cleaned.partition("=")[0]):
            out.append(f"{cleaned.partition('=')[0]}={_REDACTED}")
        elif "=" in cleaned and cleaned.startswith("-") and _is_sensitive_path(cleaned.partition("=")[2]):
            out.append(f"{cleaned.partition('=')[0]}={_REDACTED_PATH}")
        elif _is_sensitive_path(cleaned):
            out.append(_REDACTED_PATH)
        else:
            out.append(_sanitize_preserved_text(cleaned))
    return out


def _sanitize_dict(mapping: dict[Any, Any], depth: int = 0) -> dict[str, Any]:
    if depth >= _MAX_SANITIZE_DEPTH:
        return {"truncated": True}
    items = [(str(k).replace("\x00", ""), v) for k, v in mapping.items()]
    has_sensitive_path = any(
        _normalize_key(k) in _PATH_FIELDS and isinstance(v, str) and _is_sensitive_path(v)
        for k, v in items
    )
    out: dict[str, Any] = {}
    for key, val in items:
        k_norm = _normalize_key(key)
        if k_norm in _PATH_FIELDS and isinstance(val, str) and _is_sensitive_path(val):
            out[key] = _REDACTED_PATH
        elif has_sensitive_path and k_norm in _PATH_BOUND_CONTENT_FIELDS:
            out[key] = _REDACTED
        elif k_norm in _HEADER_DICT_KEYS and isinstance(val, dict):
            out[key] = {
                str(hk).replace("\x00", ""): (
                    _REDACTED if _is_sensitive_header_key(str(hk)) else _sanitize_node(hv, depth + 2)
                )
                for hk, hv in val.items()
            }
        elif k_norm == "argv" and isinstance(val, (list, tuple)):
            out[key] = _sanitize_argv_list(val, depth + 1)
        elif k_norm in _PATH_LIST_FIELDS and isinstance(val, (list, tuple)):
            out[key] = [
                _REDACTED_PATH if isinstance(item, str) and _is_sensitive_path(item) else _sanitize_node(item, depth + 2)
                for item in val
            ]
        elif _is_secret_key(key):
            out[key] = _REDACTED
        else:
            out[key] = _sanitize_node(val, depth + 1)
    return out


def _sanitize_node(value: Any, depth: int = 0) -> Any:
    if depth >= _MAX_SANITIZE_DEPTH:
        return "[TRUNCATED_DEPTH]"
    if value is None or isinstance(value, (bool, int)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else str(value)
    if isinstance(value, str):
        return _sanitize_preserved_text(value)
    if isinstance(value, (bytes, bytearray)):
        return _sanitize_preserved_text(bytes(value).decode("utf-8", errors="replace"))
    dump = getattr(value, "model_dump", None)
    if callable(dump):
        try:
            return _sanitize_node(dump(mode="json"), depth + 1)
        except Exception:
            return _sanitize_preserved_text(str(value))
    if isinstance(value, dict):
        return _sanitize_dict(value, depth)
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_sanitize_node(item, depth + 1) for item in value]
    return _sanitize_preserved_text(str(value))


def _jsonb_text_bytes(value: Any) -> int:
    return len(json.dumps(value, ensure_ascii=False, separators=(", ", ": ")).encode("utf-8"))


def _max_fit_prefix(upper: int, fits: Callable[[int], bool]) -> int:
    lo, hi = 0, upper
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if fits(mid):
            lo = mid
        else:
            hi = mid - 1
    return lo


def _collect_slots(
    node: Any,
    str_slots: list[tuple[Any, Any, str, int]],
    list_slots: list[tuple[Any, Any, str, int]],
    *,
    parent_field: str = "",
) -> None:
    if isinstance(node, dict):
        entries = [(key, val, _normalize_key(key)) for key, val in node.items()]
    elif isinstance(node, list):
        entries = [(idx, val, parent_field) for idx, val in enumerate(node)]
    else:
        return
    for key, val, field_norm in entries:
        if isinstance(val, str) and val:
            str_slots.append((node, key, field_norm, len(val)))
        elif isinstance(val, list):
            if val:
                list_slots.append((node, key, field_norm, len(val)))
            _collect_slots(val, str_slots, list_slots, parent_field=field_norm)
        elif isinstance(val, dict):
            _collect_slots(val, str_slots, list_slots, parent_field=field_norm)


def _binary_shrink_string(root: Any, container: Any, key: Any, max_bytes: int) -> bool:
    original = container[key]
    if not isinstance(original, str) or not original:
        return _jsonb_text_bytes(root) <= max_bytes
    container[key] = ""
    if _jsonb_text_bytes(root) > max_bytes:
        return False
    container[key] = "…"
    if _jsonb_text_bytes(root) > max_bytes:
        container[key] = ""
        return True

    def _fits(n: int) -> bool:
        container[key] = original[:n] + "…"
        return _jsonb_text_bytes(root) <= max_bytes

    keep = _max_fit_prefix(len(original) - 1, _fits)
    container[key] = (original[:keep] + "…") if keep > 0 else "…"
    return True


def _shrink_containers(value: Any, list_slots: list[tuple[Any, Any, str, int]], max_bytes: int) -> Any:
    list_slots.sort(key=lambda item: (_TRUNCATE_LIST_RANK.get(item[2], len(_TRUNCATE_LIST_RANK)), -item[3]))
    for container, key, _, _ in list_slots:
        original = container[key]
        if not isinstance(original, list) or not original:
            continue
        container[key] = []
        if _jsonb_text_bytes(value) > max_bytes:
            continue

        def _fits(n: int, orig: list[Any] = original, box: Any = container, k: Any = key) -> bool:
            box[k] = orig[:n]
            return _jsonb_text_bytes(value) <= max_bytes

        container[key] = original[: _max_fit_prefix(len(original) - 1, _fits)]
        return value
    if isinstance(value, list):
        return value[: _max_fit_prefix(len(value), lambda n: _jsonb_text_bytes(value[:n]) <= max_bytes)]
    if isinstance(value, dict):
        for key in sorted(value.keys(), key=lambda k: _jsonb_text_bytes(value[k]), reverse=True):
            value.pop(key, None)
            if _jsonb_text_bytes(value) <= max_bytes:
                return value
        return {}
    return value


def _fit_jsonb_bytes(value: Any, *, max_bytes: int) -> tuple[Any, bool]:
    if _jsonb_text_bytes(value) <= max_bytes:
        return value, False
    if not isinstance(value, (dict, list)):
        text = value if isinstance(value, str) else str(value)
        if _jsonb_text_bytes("…") > max_bytes:
            return "", True
        keep = _max_fit_prefix(len(text) - 1, lambda n: _jsonb_text_bytes(text[:n] + "…") <= max_bytes)
        return ((text[:keep] + "…") if keep > 0 else "…"), True

    str_slots: list[tuple[Any, Any, str, int]] = []
    list_slots: list[tuple[Any, Any, str, int]] = []
    _collect_slots(value, str_slots, list_slots)
    str_slots.sort(key=lambda item: (_TRUNCATE_FIELD_RANK.get(item[2], len(_TRUNCATE_FIELD_RANK)), -item[3]))

    # 第一轮对超大优先字段设软上限，避免同时存在长 stdout 和长 stderr 时把第一项裁空。
    soft_cap = max(256, max_bytes // 4)
    for container, key, field_norm, length in str_slots:
        if field_norm not in _TRUNCATE_FIELD_RANK or length <= soft_cap:
            continue
        original = container[key]
        container[key] = ""
        fits_if_empty = _jsonb_text_bytes(value) <= max_bytes
        container[key] = original
        if fits_if_empty:
            _binary_shrink_string(value, container, key, max_bytes)
            return value, True
        container[key] = original[:soft_cap] + "…"
        if _jsonb_text_bytes(value) <= max_bytes:
            return value, True

    for container, key, _, _ in str_slots:
        if _binary_shrink_string(value, container, key, max_bytes):
            return value, True
    return _shrink_containers(value, list_slots, max_bytes), True


def sanitize_tool_payload(value: Any, *, max_bytes: int = MAX_TOOL_IO_JSONB_BYTES) -> tuple[Any, bool]:
    """对任意工具入参或输出执行凭据与敏感路径脱敏，并裁剪到 JSONB 字节上限内。"""
    return _fit_jsonb_bytes(_sanitize_node(value), max_bytes=max_bytes)


def _coerce_args_dict(args: object) -> dict[str, Any] | None:
    if isinstance(args, dict):
        return args
    if isinstance(args, str) and args.strip():
        try:
            parsed = json.loads(args.strip())
            return parsed if isinstance(parsed, dict) else None
        except ValueError:
            return None
    dump = getattr(args, "model_dump", None)
    if callable(dump):
        try:
            dumped = dump(mode="json")
            return dumped if isinstance(dumped, dict) else None
        except Exception:
            return None
    return None


def sanitize_tool_arguments(args: object, *, max_bytes: int = MAX_TOOL_IO_JSONB_BYTES) -> tuple[dict[str, Any], bool]:
    """脱敏工具调用入参并确保返回字典；非字典值包装为 {"value": ...}。"""
    if args is None:
        return {}, False
    coerced = _coerce_args_dict(args)
    sanitized, truncated = sanitize_tool_payload(coerced if coerced is not None else {"value": args}, max_bytes=max_bytes)
    return (sanitized, truncated) if isinstance(sanitized, dict) else ({}, True)


def sanitize_tool_output(output: object, *, max_bytes: int = MAX_TOOL_IO_JSONB_BYTES) -> tuple[Any, bool]:
    """脱敏工具输出结果并按优先级裁剪到 JSONB 字节上限内。"""
    return sanitize_tool_payload(output, max_bytes=max_bytes)


def _format_line_range(data: dict[str, Any]) -> str | None:
    start, end, max_lines, total = data.get("start_line"), data.get("end_line"), data.get("max_lines"), data.get("total_lines")
    has_start, has_end, has_total = type(start) is int and start >= 0, type(end) is int and end >= 0, type(total) is int and total >= 0
    if has_start and has_end:
        return f"lines={start}-{end}/{total}" if has_total else f"lines={start}-{end}"
    if has_start:
        return f"lines={start}+{max_lines}" if type(max_lines) is int and max_lines > 0 else f"start_line={start}"
    if has_end:
        return f"end_line={end}"
    return f"total_lines={total}" if has_total else None


def _format_patch_preview(old_text: Any, new_text: Any) -> list[str]:
    if old_text == _REDACTED and new_text == _REDACTED:
        return [_REDACTED]
    lines: list[str] = []
    if isinstance(old_text, str) and old_text:
        lines.extend(f"- {line}" for line in old_text.splitlines())
    if isinstance(new_text, str) and new_text:
        lines.extend(f"+ {line}" for line in new_text.splitlines())
    return lines


def _summarize_edit_arguments(tool_name: str, data: dict[str, Any]) -> str | None:
    header: list[str] = []
    if isinstance(path := data.get("path"), str) and path:
        header.append(f"path={_sanitize_single_line(path)}")
    if isinstance(mode := data.get("mode"), str) and mode and mode != "100644":
        header.append(f"mode={_sanitize_single_line(mode)}")
    if data.get("create_parents") is True:
        header.append("create_parents=true")

    body: list[str] = []
    if tool_name == "workspace.create_file" and isinstance(content := data.get("content_utf8"), str) and content:
        body.append(content.rstrip("\n"))
    elif tool_name == "workspace.apply_patch":
        edits = data.get("edits")
        if edits == _REDACTED:
            body.append(_REDACTED)
        elif isinstance(edits, list) and edits:
            header.append(f"edits={len(edits)}")
            for idx, hunk in enumerate(edits, 1):
                if isinstance(hunk, dict) and (hunk_lines := _format_patch_preview(hunk.get("old_text"), hunk.get("new_text"))):
                    if len(edits) > 1:
                        body.append(f"@@ hunk {idx} @@")
                    body.extend(hunk_lines)
        else:
            body.extend(_format_patch_preview(data.get("old_text"), data.get("new_text")))

    sections = [s for s in (" ".join(header), "\n".join(body)) if s]
    return _truncate("\n".join(sections), MAX_ARGUMENTS_SUMMARY_CHARS) if sections else None


def summarize_tool_arguments(tool_name: str, args: object) -> str | None:
    """生成经过敏感路径与凭据脱敏的多行工具入参预览摘要。"""
    coerced = _coerce_args_dict(args)
    if not coerced:
        return None
    data = _sanitize_dict(coerced)
    canonical = _EDIT_TOOL_ALIASES.get(tool_name, tool_name)
    if canonical in {"workspace.apply_patch", "workspace.create_file", "workspace.delete_file"}:
        return _summarize_edit_arguments(canonical, data)

    parts, consumed = [], set()
    if isinstance(svc := data.get("service"), str) and svc.strip():
        parts.append(f"service={_sanitize_single_line(svc)}")
        consumed.add("service")
    if isinstance(m := data.get("method"), str) and m.strip() and isinstance(p := data.get("path"), str) and p.strip():
        parts.append(f"{_sanitize_single_line(m).upper()} {_sanitize_single_line(p)}")
        consumed.update({"method", "path"})
    if isinstance(raw_url := data.get("url"), str) and raw_url.strip():
        if safe_url := (sanitize_url_for_display(raw_url) or _sanitize_single_line(raw_url)):
            parts.append(f"url={safe_url}")
        consumed.add("url")
    for key in _GENERAL_SCALAR_KEYS:
        if key not in consumed and isinstance(val := data.get(key), str):
            cleaned = _sanitize_single_line(val)
            if cleaned and not (key == "working_dir" and cleaned == "."):
                parts.append(f"{key}={cleaned}")
                consumed.add(key)
    if (line_range := _format_line_range(data)) is not None:
        parts.append(line_range)
    for list_key in ("paths", "domains"):
        if isinstance(vals := data.get(list_key), (list, tuple)):
            items = [_sanitize_single_line(v) for v in vals if isinstance(v, str) and v.strip()]
            if items:
                parts.append(f"{list_key}={','.join(items)}")
    if data.get("regex") is True:
        parts.append("regex=true")
    if isinstance(raw_argv := data.get("argv"), list) and raw_argv:
        tokens = [item if isinstance(item, str) else str(item) for item in raw_argv if item is not None and item != ""]
        if tokens:
            parts.append(f"argv={' '.join(tokens)}")
    if not parts:
        for key, val in data.items():
            if val not in (None, "", [], {}):
                rendered = _sanitize_single_line(val) if isinstance(val, str) else json.dumps(val, ensure_ascii=False)
                if rendered:
                    parts.append(f"{key}={rendered}")
    return _truncate(" ".join(parts), MAX_ARGUMENTS_SUMMARY_CHARS) if parts else None


def _is_tool_output_ok(content: object, *, is_retry: bool) -> bool:
    if is_retry:
        return False
    if not isinstance(content, dict):
        return True
    if content.get("ok") is False or content.get("timed_out") is True or content.get("usable") is False:
        return False
    if content.get("error") not in (None, False, "", {}, []):
        return False
    if type(content.get("exit_code")) is int and content["exit_code"] != 0:
        return False
    if any(type(content.get(k)) is int and content[k] >= 400 for k in ("http_status", "status_code")):
        return False
    status = content.get("status") or content.get("state")
    if isinstance(status, str) and status.strip().casefold() in _FAILURE_STATUSES:
        return False
    if content.get("result") in {"failed", "error", "unusable"}:
        return False
    if isinstance(report := content.get("report"), dict) and report.get("valid") is False:
        return False
    code = content.get("code")
    if isinstance(code, str) and (lower := code.strip().casefold()):
        return lower not in _ERROR_CODE_EXACT and not any(lower.endswith(s) for s in _ERROR_CODE_SUFFIXES)
    return True


def _summarize_retry_content(content: object) -> str:
    if isinstance(content, list):
        items: list[str] = []
        for entry in content[:8]:
            if not isinstance(entry, dict):
                continue
            loc = ".".join(str(p) for p in entry["loc"]) if isinstance(entry.get("loc"), (list, tuple)) else ""
            err = _sanitize_single_line(str(entry.get("type") or entry.get("msg") or ""))
            if loc and err:
                items.append(f"{loc} ({_truncate(err, 120)})")
            elif loc or err:
                items.append(_truncate(loc or err, 160))
        return _truncate("validation_error: " + "; ".join(items), MAX_OUTPUT_SUMMARY_CHARS) if items else "tool_arguments_invalid"
    if isinstance(content, str) and content.strip():
        return _truncate(_sanitize_preserved_text(content).strip(), MAX_OUTPUT_SUMMARY_CHARS)
    return "tool_retry_requested"


def _build_output_header(data: dict[str, Any]) -> list[str]:
    parts: list[str] = []
    if type(exit_code := data.get("exit_code")) is int:
        parts.append(f"exit_code={exit_code}")
    http_status = data.get("http_status") if type(data.get("http_status")) is int else data.get("status_code")
    if type(http_status) is int:
        parts.append(f"http_status={http_status}")
    if isinstance(status := (data.get("status") or data.get("state")), str) and status.strip():
        parts.append(f"status={_sanitize_single_line(status)}")
    if isinstance(code := data.get("code"), str) and code.strip():
        parts.append(f"code={_sanitize_single_line(code)}")
    if data.get("timed_out") is True:
        parts.append("timed_out=true")
    err = data.get("error")
    if isinstance(err, str) and err.strip():
        parts.append(f"error={_truncate(_sanitize_single_line(err), 240)}")
    elif isinstance(err, dict):
        pieces = [_truncate(_sanitize_single_line(v), 160) for k in ("code", "type", "message") if isinstance(v := err.get(k), str) and v.strip()]
        if pieces:
            parts.append("error=" + ": ".join(pieces))
    if isinstance(report := data.get("report"), dict) and isinstance(report.get("valid"), bool):
        parts.append(f"valid={str(report['valid']).lower()}")
        if isinstance(report.get("errors"), list) and report["errors"]:
            parts.append(f"errors={len(report['errors'])}")
    if isinstance(path := data.get("path"), str) and path.strip():
        parts.append(f"path={_sanitize_single_line(path)}")
    if (line_range := _format_line_range(data)) is not None:
        parts.append(line_range)
    added, removed = data.get("lines_added"), data.get("lines_removed")
    if type(added) is int or type(removed) is int:
        parts.append(f"+{added if type(added) is int else 0}/-{removed if type(removed) is int else 0}")
    if type(hunks := data.get("hunks_applied")) is int and hunks > 0:
        parts.append(f"hunks={hunks}")
    if isinstance(matches := data.get("matches"), list):
        parts.append(f"matches={len(matches)}")
    elif not parts:
        if type(rc := data.get("result_count")) is int:
            parts.append(f"results={rc}")
        for seq_key in ("entries", "files"):
            if isinstance(seq_val := data.get(seq_key), list):
                parts.append(f"{seq_key}={len(seq_val)}")
    return parts


def _format_labeled_stream(label: str, raw: Any, *, max_chars: int | None = None) -> str | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    text = _truncate(raw.rstrip("\n"), max_chars) if max_chars is not None else raw.rstrip("\n")
    return (f"{label}: " if "\n" not in text else f"{label}:\n") + text


def _format_search_matches(matches: Any) -> str | None:
    if matches == _REDACTED:
        return _REDACTED
    if not isinstance(matches, list) or not matches:
        return None
    lines: list[str] = []
    for item in matches:
        if isinstance(item, dict):
            m_path, line_no, snippet = _sanitize_single_line(str(item.get("path") or "")), item.get("line"), item.get("snippet")
            loc = f"{m_path}:{line_no}" if m_path and type(line_no) is int else (m_path or str(line_no or ""))
            if isinstance(snippet, str) and snippet:
                lines.append(f"{loc}: {snippet.rstrip(chr(10))}" if loc else snippet.rstrip("\n"))
            elif loc:
                lines.append(loc)
        elif isinstance(item, str) and item.strip():
            lines.append(item.rstrip("\n"))
    return "\n".join(lines) if lines else None


def summarize_tool_output(tool_name: str, content: object, *, is_retry: bool = False) -> tuple[str | None, bool]:
    """判定工具是否成功并构造完整脱敏的多行输出摘要。"""
    _ = tool_name
    ok = _is_tool_output_ok(content, is_retry=is_retry)
    if is_retry:
        return _summarize_retry_content(content), False
    if isinstance(content, str):
        cleaned = _sanitize_preserved_text(content).rstrip("\n")
        return (_truncate(cleaned, MAX_OUTPUT_SUMMARY_CHARS) if cleaned.strip() else None), ok
    if not isinstance(content, dict):
        return None, ok

    data = _sanitize_dict(content)
    sections = [" ".join(header)] if (header := _build_output_header(data)) else []
    hint = data.get("diagnostic_hint") or data.get("hint")
    if isinstance(hint, str) and hint.strip():
        sections.append(f"hint: {_truncate(_sanitize_single_line(hint), 320)}")

    stderr_raw = data.get("stderr") if isinstance(data.get("stderr"), str) and data["stderr"].strip() else None
    stdout_raw = data.get("stdout") if isinstance(data.get("stdout"), str) and data["stdout"].strip() else None
    remaining = max(256, MAX_OUTPUT_SUMMARY_CHARS - sum(len(s) + 1 for s in sections))
    stderr_cap = (
        min(len(stderr_raw), remaining // 2)
        if stderr_raw and stdout_raw and len(stderr_raw) + len(stdout_raw) > remaining
        else None
    )
    for label, raw, cap in (("stderr", stderr_raw, stderr_cap), ("stdout", stdout_raw, None)):
        if formatted := _format_labeled_stream(label, raw, max_chars=cap):
            sections.append(formatted)

    has_body = bool(stderr_raw or stdout_raw)
    for field in ("diff", "patch", "content", "content_utf8"):
        if isinstance(raw_val := data.get(field), str) and raw_val.strip():
            sections.append(raw_val.rstrip("\n"))
            has_body = True
            break
    if match_text := _format_search_matches(data.get("matches")):
        sections.append(match_text)
        has_body = True
    if not has_body and not hint:
        for field in ("text", "body_text", "message"):
            if isinstance(raw_val := data.get(field), str) and raw_val.strip():
                sections.append(raw_val.rstrip("\n"))
                break
    return (_truncate("\n".join(sections), MAX_OUTPUT_SUMMARY_CHARS) if sections else None), ok
