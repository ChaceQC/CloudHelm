"""在工作区只读锁下准备单文件增删改内容，计算变更统计并在失败时提供脱敏现场线索。"""

from __future__ import annotations

import difflib
import os
import stat
from typing import Any

from modules.agent_runtime.code_reading import nearby_manifest_files
from modules.common.text_safety import has_high_entropy_secret, safe_context_text, secret_context_path
from modules.common.errors import WorkspaceFileError
from modules.common.safe_paths import read_regular
from modules.workspaces.workspace_views import file_parent, observe
from packages.contracts.agent.workspace_edits import WorkspaceApplyPatch, WorkspaceCreateFile, WorkspaceDeleteFile
from packages.contracts.workspaces.git import WorkspaceBinding, WorkspaceFile, content_digest

_MAX_CREATE_BYTES = 131072
_MAX_PATCH_BYTES = 262144
_NEAREST_MAX_LINES = 20
_NEAREST_MAX_CHARS = 1200


def _secret_line_numbers(text: str, *, limit: int = 10) -> list[int]:
    """只返回触发高熵密钥规则的 1-based 行号，绝不输出任何明文片段。"""
    lines = [
        line_number
        for line_number, line in enumerate(text.splitlines(), 1)
        if has_high_entropy_secret(line)
    ]
    return lines[:limit]


def _diff_line_counts(before_lines: list[str], after_lines: list[str]) -> tuple[int, int]:
    added = 0
    removed = 0
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, before_lines, after_lines).get_opcodes():
        if tag in {"replace", "delete"}:
            removed += i2 - i1
        if tag in {"replace", "insert"}:
            added += j2 - j1
    return added, removed


def _patch_no_match_hint(text: str, old_text: str) -> str:
    normalized_text = text.replace("\r\n", "\n")
    normalized_old = old_text.replace("\r\n", "\n")
    if normalized_old and normalized_old in normalized_text and ("\r\n" in text) != ("\r\n" in old_text):
        return "目标文件与 old_text 仅换行符（CRLF/LF）不同，请按文件实际换行符重新读取后再提交补丁。"
    stripped_old = [line.strip() for line in normalized_old.splitlines() if line.strip()]
    if stripped_old:
        stripped_file = [line.strip() for line in normalized_text.splitlines() if line.strip()]
        span = len(stripped_old)
        for index in range(len(stripped_file) - span + 1):
            if stripped_file[index:index + span] == stripped_old:
                return "目标文件中对应代码段的缩进或行尾空白与 old_text 不同，请按 nearest_match 中的实际缩进重写 old_text。"
    return "未在目标文件中匹配到 old_text，请对照 nearest_match 核对文件内容后重试。"


def _sanitize_snippet_lines(lines: list[str], start_line: int) -> str:
    rendered: list[str] = []
    for offset, line in enumerate(lines):
        cleaned = safe_context_text(line)
        if has_high_entropy_secret(cleaned):
            cleaned = "[REDACTED]"
        rendered.append(f"{start_line + offset}: {cleaned}")
    snippet = "\n".join(rendered)
    if len(snippet) > _NEAREST_MAX_CHARS:
        return snippet[:_NEAREST_MAX_CHARS - 4] + "\n..."
    return snippet


def _nearest_match(text: str, old_text: str) -> dict[str, Any] | None:
    """用 difflib 定位最相近代码区域并返回脱敏后的行号片段。"""
    file_lines = text.splitlines()
    if not file_lines:
        return None
    needle_lines = old_text.splitlines() or [old_text]
    eval_needle = needle_lines[:_NEAREST_MAX_LINES]
    window_size = min(max(1, len(eval_needle)), len(file_lines))
    needle_block = "\n".join(line.strip() for line in eval_needle)
    norm_file = [line.strip() for line in file_lines]
    max_start = len(file_lines) - window_size

    if max_start <= 200:
        candidates = list(range(max_start + 1))
    else:
        anchor_set: set[int] = set()
        anchors = sorted((line for line in (item.strip() for item in eval_needle) if line), key=len, reverse=True)[:3]
        for idx, line in enumerate(norm_file):
            if any(anchor in line or line in anchor for anchor in anchors if line):
                anchor_set.add(max(0, min(max_start, idx)))
        step = max(1, window_size // 2)
        anchor_set.update(range(0, max_start + 1, step))
        anchor_set.add(max_start)
        scored: list[tuple[float, int]] = []
        matcher = difflib.SequenceMatcher(None, needle_block, "")
        for idx in sorted(anchor_set):
            matcher.set_seq2("\n".join(norm_file[idx:idx + window_size]))
            scored.append((matcher.quick_ratio(), idx))
        scored.sort(key=lambda item: item[0], reverse=True)
        candidates = [idx for _, idx in scored[:40]]

    best_idx = 0
    best_ratio = -1.0
    for idx in candidates:
        window_block = "\n".join(norm_file[idx:idx + window_size])
        ratio = difflib.SequenceMatcher(None, needle_block, window_block).ratio()
        if ratio > best_ratio:
            best_ratio = ratio
            best_idx = idx

    extra = max(0, _NEAREST_MAX_LINES - window_size)
    before_pad = min(2, extra // 2)
    after_pad = min(2, extra - before_pad)
    start_idx = max(0, best_idx - before_pad)
    end_idx = min(len(file_lines), best_idx + window_size + after_pad)
    if end_idx - start_idx > _NEAREST_MAX_LINES:
        end_idx = start_idx + _NEAREST_MAX_LINES

    return {
        "start_line": start_idx + 1,
        "end_line": end_idx,
        "similarity": round(max(0.0, best_ratio), 3),
        "snippet": _sanitize_snippet_lines(file_lines[start_idx:end_idx], start_idx + 1),
    }


def _find_match_positions(text: str, old_text: str) -> tuple[int, list[int]]:
    """返回命中总次数与最多前 10 处命中的 1-based 行号。"""
    count = 0
    match_lines: list[int] = []
    cursor = 0
    while True:
        found = text.find(old_text, cursor)
        if found < 0:
            break
        count += 1
        if len(match_lines) < 10:
            match_lines.append(text.count("\n", 0, found) + 1)
        cursor = found + 1
    return count, match_lines


def _count_existing_lines(files: int, entry: WorkspaceFile) -> int:
    if entry.size_bytes > _MAX_PATCH_BYTES:
        return 0
    try:
        with file_parent(files, entry.path) as (parent, leaf):
            raw = read_regular(parent, leaf, _MAX_PATCH_BYTES)
        text = raw.decode("utf-8")
        return 0 if "\x00" in text else len(text.splitlines())
    except (WorkspaceFileError, UnicodeDecodeError, OSError):
        return 0


def _check_parent_file_conflict(manifest_files, path: str) -> None:
    existing_by_cf = {item.path.casefold(): item.path for item in manifest_files}
    prefix = ""
    for part in path.split("/")[:-1]:
        prefix = f"{prefix}/{part}" if prefix else part
        conflict = existing_by_cf.get(prefix.casefold())
        if conflict is not None:
            raise WorkspaceFileError(
                "workspace_path_conflict",
                details={"path": path, "conflict_path": conflict},
            )


_ALREADY_EXISTS_HINT = "文件已存在；局部修改请用 workspace_apply_patch，整文件重写可传入 overwrite=true。"


def _read_existing_editable_text(files: int, entry: WorkspaceFile, path: str) -> str:
    """校验已有普通文件的大小、非二进制、摘要一致及无明文高熵密钥后返回文本。"""
    if entry.size_bytes > _MAX_PATCH_BYTES:
        raise WorkspaceFileError(
            "workspace_code_file_too_large",
            details={"path": path, "size_bytes": entry.size_bytes, "max_bytes": _MAX_PATCH_BYTES},
        )
    with file_parent(files, path) as (parent, leaf):
        original = read_regular(parent, leaf, _MAX_PATCH_BYTES)
    if content_digest(original) != entry.content_digest:
        raise WorkspaceFileError("workspace_file_changed", details={"path": path})
    try:
        original_text = original.decode("utf-8")
    except UnicodeDecodeError:
        raise WorkspaceFileError("workspace_code_not_text", details={"path": path}) from None
    if "\x00" in original_text:
        raise WorkspaceFileError("workspace_code_not_text", details={"path": path})
    if has_high_entropy_secret(original_text):
        raise WorkspaceFileError(
            "workspace_edit_secret_content",
            details={
                "path": path,
                "source": "existing_file",
                "line_numbers": _secret_line_numbers(original_text),
            },
        )
    return original_text


def _validate_create_content(path: str, text: str) -> bytes:
    if "\x00" in text:
        raise WorkspaceFileError("workspace_code_not_text", details={"path": path})
    if has_high_entropy_secret(text):
        raise WorkspaceFileError(
            "workspace_edit_secret_content",
            details={
                "path": path,
                "source": "new_content",
                "line_numbers": _secret_line_numbers(text),
            },
        )
    data = text.encode("utf-8")
    if len(data) > _MAX_CREATE_BYTES:
        raise WorkspaceFileError(
            "workspace_edit_text_too_large",
            details={"path": path, "size_bytes": len(data), "max_bytes": _MAX_CREATE_BYTES},
        )
    return data


def _prepare_overwrite(files: int, observed, entry: WorkspaceFile, request: WorkspaceCreateFile):
    original_text = _read_existing_editable_text(files, entry, request.path)
    text = request.content_utf8
    data = _validate_create_content(request.path, text)
    replacement = WorkspaceFile(
        path=request.path,
        mode=request.mode,
        size_bytes=len(data),
        content_digest=content_digest(data),
    )
    if replacement == entry:
        raise WorkspaceFileError(
            "workspace_edit_unchanged",
            details={"path": request.path, "file_digest": entry.content_digest},
        )
    after_lines = text.splitlines()
    lines_added, lines_removed = _diff_line_counts(original_text.splitlines(), after_lines)
    summary: dict[str, Any] = {
        "current_manifest_digest": observed.digest,
        "before_file_digest": entry.content_digest,
        "after_file_digest": replacement.content_digest,
        "lines_added": lines_added,
        "lines_removed": lines_removed,
        "total_lines": len(after_lines),
        "size_bytes": len(data),
        "hunks_applied": 0,
    }
    return entry, replacement, data, summary


def _prepare_create(files: int, observed, entry: WorkspaceFile | None, request: WorkspaceCreateFile):
    _check_parent_file_conflict(observed.manifest.files, request.path)
    overwrite = bool(getattr(request, "overwrite", False))
    if entry is not None:
        if overwrite:
            return _prepare_overwrite(files, observed, entry, request)
        raise WorkspaceFileError(
            "workspace_file_already_exists",
            details={
                "path": request.path,
                "file_digest": entry.content_digest,
                "size_bytes": entry.size_bytes,
                "hint": _ALREADY_EXISTS_HINT,
            },
        )
    create_parents = bool(getattr(request, "create_parents", True))
    info = None
    try:
        with file_parent(files, request.path) as (parent, leaf):
            try:
                info = os.stat(leaf, dir_fd=parent, follow_symlinks=False)
            except FileNotFoundError:
                info = None
    except WorkspaceFileError as error:
        if error.code != "storage_path_unavailable":
            raise
        if not create_parents:
            missing_parent = request.path.rsplit("/", 1)[0] if "/" in request.path else ""
            raise WorkspaceFileError(
                "storage_path_unavailable",
                details={
                    "path": request.path,
                    "missing_parent": missing_parent,
                    "hint": "父目录不存在，请传入 create_parents=true 自动创建缺失目录。",
                },
            ) from None
    except OSError:
        raise WorkspaceFileError("workspace_file_unavailable", details={"path": request.path}) from None
    if info is not None:
        if stat.S_ISDIR(info.st_mode):
            raise WorkspaceFileError(
                "workspace_path_conflict",
                details={"path": request.path, "hint": "目标路径已是目录，不能作为普通文件创建或覆写。"},
            )
        if not stat.S_ISREG(info.st_mode):
            raise WorkspaceFileError(
                "storage_not_service_owned",
                details={"path": request.path, "hint": "目标路径不是普通文件，禁止创建或覆写。"},
            )
        if overwrite:
            raise WorkspaceFileError("workspace_file_changed", details={"path": request.path})
        raise WorkspaceFileError(
            "workspace_file_already_exists",
            details={"path": request.path, "hint": _ALREADY_EXISTS_HINT},
        )

    text = request.content_utf8
    data = _validate_create_content(request.path, text)
    replacement = WorkspaceFile(
        path=request.path,
        mode=request.mode,
        size_bytes=len(data),
        content_digest=content_digest(data),
    )
    total_lines = len(text.splitlines())
    summary: dict[str, Any] = {
        "current_manifest_digest": observed.digest,
        "before_file_digest": None,
        "after_file_digest": replacement.content_digest,
        "lines_added": total_lines,
        "lines_removed": 0,
        "total_lines": total_lines,
        "size_bytes": len(data),
        "hunks_applied": 0,
    }
    return None, replacement, data, summary


def _prepare_patch(files: int, observed, entry: WorkspaceFile | None, request: WorkspaceApplyPatch):
    if entry is None:
        raise WorkspaceFileError(
            "workspace_code_file_not_found",
            details={
                "path": request.path,
                "nearby_files": nearby_manifest_files(observed.manifest.files, request.path),
            },
        )
    original_text = _read_existing_editable_text(files, entry, request.path)

    hunks = request.hunks()
    text = original_text
    for hunk_index, hunk in enumerate(hunks):
        match_count, match_lines = _find_match_positions(text, hunk.old_text)
        if match_count == 0:
            raise WorkspaceFileError(
                "workspace_patch_no_match",
                details={
                    "path": request.path,
                    "hunk_index": hunk_index,
                    "hunk_number": hunk_index + 1,
                    "total_hunks": len(hunks),
                    "file_digest": entry.content_digest,
                    "total_lines": len(text.splitlines()),
                    "hint": _patch_no_match_hint(text, hunk.old_text),
                    "nearest_match": _nearest_match(text, hunk.old_text),
                },
            )
        if match_count > 1:
            raise WorkspaceFileError(
                "workspace_patch_ambiguous",
                details={
                    "path": request.path,
                    "hunk_index": hunk_index,
                    "hunk_number": hunk_index + 1,
                    "match_count": match_count,
                    "match_lines": match_lines,
                    "hint": "old_text 在目标文件中命中了多处，请在前后补充更多唯一上下文行。",
                },
            )
        start = text.find(hunk.old_text)
        text = text[:start] + hunk.new_text + text[start + len(hunk.old_text):]

    if has_high_entropy_secret(text):
        raise WorkspaceFileError(
            "workspace_edit_secret_content",
            details={
                "path": request.path,
                "source": "new_content",
                "line_numbers": _secret_line_numbers(text),
            },
        )
    data = text.encode("utf-8")
    if len(data) > _MAX_PATCH_BYTES:
        raise WorkspaceFileError(
            "workspace_edit_text_too_large",
            details={"path": request.path, "size_bytes": len(data), "max_bytes": _MAX_PATCH_BYTES},
        )
    replacement = WorkspaceFile(
        path=request.path,
        mode=entry.mode,
        size_bytes=len(data),
        content_digest=content_digest(data),
    )
    if replacement == entry:
        raise WorkspaceFileError(
            "workspace_edit_unchanged",
            details={"path": request.path, "file_digest": entry.content_digest},
        )
    after_lines = text.splitlines()
    lines_added, lines_removed = _diff_line_counts(original_text.splitlines(), after_lines)
    summary: dict[str, Any] = {
        "current_manifest_digest": observed.digest,
        "before_file_digest": entry.content_digest,
        "after_file_digest": replacement.content_digest,
        "lines_added": lines_added,
        "lines_removed": lines_removed,
        "total_lines": len(after_lines),
        "size_bytes": len(data),
        "hunks_applied": len(hunks),
    }
    return entry, replacement, data, summary


def prepare_workspace_edit(
    files: int,
    binding: WorkspaceBinding,
    name: str,
    request: WorkspaceCreateFile | WorkspaceApplyPatch | WorkspaceDeleteFile,
) -> tuple[WorkspaceFile | None, WorkspaceFile | None, bytes | None, dict[str, Any]]:
    """基于当前磁盘状态计算原文件元数据、替换内容字节及编辑统计，不直接写入工作区。"""
    if name not in {"workspace.create_file", "workspace.apply_patch", "workspace.delete_file"}:
        raise WorkspaceFileError("workspace_edit_tool_unknown")
    if request.workspace_id != binding.workspace_id:
        raise WorkspaceFileError("workspace_binding_mismatch", details={"workspace_id": request.workspace_id})
    if secret_context_path(request.path):
        raise WorkspaceFileError("workspace_code_secret_path", details={"path": request.path})
    if request.path.split("/")[-1].casefold() == ".lfsconfig":
        raise WorkspaceFileError("git_extension_unsupported", details={"path": request.path})

    observed = observe(files)
    entry = next((item for item in observed.manifest.files if item.path == request.path), None)
    if name == "workspace.delete_file":
        if entry is None:
            raise WorkspaceFileError(
                "workspace_code_file_not_found",
                details={
                    "path": request.path,
                    "nearby_files": nearby_manifest_files(observed.manifest.files, request.path),
                },
            )
        summary: dict[str, Any] = {
            "current_manifest_digest": observed.digest,
            "before_file_digest": entry.content_digest,
            "after_file_digest": None,
            "lines_added": 0,
            "lines_removed": _count_existing_lines(files, entry),
            "total_lines": 0,
            "size_bytes": 0,
            "hunks_applied": 0,
        }
        return entry, None, None, summary
    if name == "workspace.create_file":
        return _prepare_create(files, observed, entry, request)
    return _prepare_patch(files, observed, entry, request)
