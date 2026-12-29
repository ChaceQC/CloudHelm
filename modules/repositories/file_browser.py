"""项目托管裸仓只读文件浏览、内容分类预览、原始流读取与 ZIP 打包导出服务。"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
import mimetypes
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import tempfile
import time
import zipfile

from database.uow import UnitOfWork
from modules.common.errors import TaskBoundaryError, WorkspaceFileError
from modules.common.git_objects import (
    GIT_OPERATION_SECONDS,
    TREE_LIMIT,
    commit_tree,
    git_object_id,
    managed_repository_slot,
    read_git_object,
)
from modules.common.git_process import run_git, validate_bare_metadata
from modules.common.safe_paths import PrivateRoot, directory_at
from modules.common.text_safety import has_high_entropy_secret, secret_context_path
from modules.execution import engineering_registry
from modules.identity.actors import AuthoritativeResource, validate_actor
from modules.identity.authorization import authorize_current
from modules.repositories.revisions import read_registered_repository
from packages.contracts.projects.files import (
    FileContentView,
    FileTreeEntry,
    FileTreeView,
    MAX_ARCHIVE_BYTES,
    MAX_ARCHIVE_FILES,
    MAX_TEXT_PREVIEW_BYTES,
    MAX_TREE_ENTRIES,
)
from packages.contracts.projects.sources import normalize_target_branch
from packages.contracts.workspaces.git import (
    MAX_FILE_BYTES,
    RegisteredGitSource,
    content_digest,
    workspace_path,
)

_OID_RE = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
_REVISION_REF_RE = re.compile(r"^refs/cloudhelm/revisions/[A-Za-z0-9][A-Za-z0-9._-]{0,159}$")
_CONTROLLED_GIT_ENV = {
    "PATH": "/usr/bin:/bin",
    "LANG": "C.UTF-8",
    "LC_ALL": "C.UTF-8",
    "HOME": "/nonexistent",
    "XDG_CONFIG_HOME": "/nonexistent",
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_CONFIG_SYSTEM": "/dev/null",
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_ATTR_NOSYSTEM": "1",
    "GIT_NO_REPLACE_OBJECTS": "1",
    "GIT_TERMINAL_PROMPT": "0",
    "GIT_OPTIONAL_LOCKS": "0",
}
_CONTROLLED_GIT_OPTIONS = (
    "--no-pager",
    "--no-replace-objects",
    "-c", "core.hooksPath=/dev/null",
    "-c", "core.attributesFile=/dev/null",
    "-c", "core.fsmonitor=false",
    "-c", "diff.external=",
    "-c", "credential.helper=",
    "-c", "protocol.allow=never",
)

_EXPLICIT_MIME: dict[str, str] = {
    ".md": "text/markdown",
    ".markdown": "text/markdown",
    ".mdx": "text/markdown",
    ".txt": "text/plain",
    ".py": "text/x-python",
    ".pyi": "text/x-python",
    ".ts": "text/typescript",
    ".tsx": "text/tsx",
    ".js": "text/javascript",
    ".jsx": "text/jsx",
    ".mjs": "text/javascript",
    ".cjs": "text/javascript",
    ".json": "application/json",
    ".yaml": "application/yaml",
    ".yml": "application/yaml",
    ".toml": "application/toml",
    ".xml": "application/xml",
    ".html": "text/html",
    ".htm": "text/html",
    ".css": "text/css",
    ".scss": "text/x-scss",
    ".sql": "application/sql",
    ".sh": "text/x-shellscript",
    ".rs": "text/x-rust",
    ".go": "text/x-go",
    ".java": "text/x-java-source",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".ico": "image/x-icon",
    ".bmp": "image/bmp",
    ".avif": "image/avif",
    ".pdf": "application/pdf",
    ".zip": "application/zip",
    ".gz": "application/gzip",
    ".wasm": "application/wasm",
}
_IMAGE_EXTENSIONS = frozenset({".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".bmp", ".avif", ".svg"})
_MARKDOWN_EXTENSIONS = frozenset({".md", ".markdown", ".mdx"})
_BINARY_EXTENSIONS = frozenset({
    ".zip", ".tar", ".gz", ".tgz", ".bz2", ".xz", ".7z", ".rar",
    ".pdf", ".wasm", ".exe", ".dll", ".so", ".dylib", ".bin", ".dat",
    ".class", ".pyc", ".pyo", ".jar", ".war", ".o", ".a", ".obj",
    ".mp3", ".wav", ".ogg", ".flac", ".mp4", ".webm", ".mov", ".avi",
    ".woff", ".woff2", ".ttf", ".otf", ".eot", ".sqlite", ".db",
})


@dataclass(slots=True)
class RawFileStream:
    """释放底层存储锁后的有界流式句柄，消费完毕自动回收临时缓冲。"""

    stream: tempfile.SpooledTemporaryFile[bytes]
    mime_type: str
    size_bytes: int
    filename: str

    def iter_chunks(self, chunk_size: int = 65_536) -> Iterator[bytes]:
        try:
            self.stream.seek(0)
            while True:
                chunk = self.stream.read(chunk_size)
                if not chunk:
                    break
                yield chunk
        finally:
            self.stream.close()

    def close(self) -> None:
        self.stream.close()


def guess_mime_type(path: str) -> str:
    suffix = PurePosixPath(path).suffix.casefold()
    if suffix in _EXPLICIT_MIME:
        return _EXPLICIT_MIME[suffix]
    guessed, _ = mimetypes.guess_type(path)
    return guessed or "application/octet-stream"


def is_image_extension(path: str) -> bool:
    return PurePosixPath(path).suffix.casefold() in _IMAGE_EXTENSIONS


def is_markdown_extension(path: str) -> bool:
    return PurePosixPath(path).suffix.casefold() in _MARKDOWN_EXTENSIONS


def is_known_binary_extension(path: str) -> bool:
    return PurePosixPath(path).suffix.casefold() in _BINARY_EXTENSIONS


def _decode_utf8_prefix(raw: bytes) -> str | None:
    """对按字节截断的 UTF-8 切片安全解码，丢弃末尾被腰斩的多字节序列。"""
    for trim in range(min(4, len(raw) + 1)):
        candidate = raw if trim == 0 else raw[:-trim]
        try:
            return candidate.decode("utf-8")
        except UnicodeDecodeError:
            continue
    return None


def classify_file_content(
    *,
    path: str,
    size_bytes: int,
    raw: bytes | None,
    ref: str,
    commit: str | None = None,
    max_bytes: int | None = None,
    editable: bool = True,
    workspace_revision: int | None = None,
    write_generation: int | None = None,
) -> FileContentView:
    """按敏感路径、扩展名、体积上限与 UTF-8 有效性对单个文件内容做分类预览。"""
    mime_type = guess_mime_type(path)
    common = dict(
        path=path,
        size_bytes=size_bytes,
        ref=ref,
        commit=commit,
        workspace_revision=workspace_revision,
        write_generation=write_generation,
    )
    if secret_context_path(path):
        return FileContentView(
            **common,
            sha256=None,
            mime_type="application/octet-stream",
            preview_kind="sensitive",
            content_utf8=None,
            truncated=False,
            line_count=None,
            is_editable=False,
        )
    if is_image_extension(path):
        digest = content_digest(raw) if raw is not None and len(raw) == size_bytes else None
        return FileContentView(
            **common,
            sha256=digest,
            mime_type=mime_type,
            preview_kind="image",
            content_utf8=None,
            truncated=False,
            line_count=None,
            is_editable=False,
        )
    if is_known_binary_extension(path):
        digest = content_digest(raw) if raw is not None and len(raw) == size_bytes else None
        return FileContentView(
            **common,
            sha256=digest,
            mime_type=mime_type,
            preview_kind="binary",
            content_utf8=None,
            truncated=False,
            line_count=None,
            is_editable=False,
        )
    if size_bytes > MAX_TEXT_PREVIEW_BYTES:
        if raw is not None and (b"\x00" in raw[:8192] or _decode_utf8_prefix(raw[:8192]) is None):
            return FileContentView(
                **common,
                sha256=None,
                mime_type=mime_type,
                preview_kind="binary",
                content_utf8=None,
                truncated=False,
                line_count=None,
                is_editable=False,
            )
        return FileContentView(
            **common,
            sha256=None,
            mime_type=mime_type if mime_type != "application/octet-stream" else "text/plain",
            preview_kind="too_large",
            content_utf8=None,
            truncated=True,
            line_count=None,
            is_editable=False,
        )
    if raw is None:
        raise TaskBoundaryError("repository_file_unavailable", status_code=503)
    digest = content_digest(raw)
    if b"\x00" in raw:
        return FileContentView(
            **common,
            sha256=digest,
            mime_type=mime_type,
            preview_kind="binary",
            content_utf8=None,
            truncated=False,
            line_count=None,
            is_editable=False,
        )
    try:
        full_text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return FileContentView(
            **common,
            sha256=digest,
            mime_type=mime_type,
            preview_kind="binary",
            content_utf8=None,
            truncated=False,
            line_count=None,
            is_editable=False,
        )
    if has_high_entropy_secret(full_text):
        return FileContentView(
            **common,
            sha256=None,
            mime_type="application/octet-stream",
            preview_kind="sensitive",
            content_utf8=None,
            truncated=False,
            line_count=None,
            is_editable=False,
        )
    kind = "markdown" if is_markdown_extension(path) else "text"
    effective_mime = mime_type if mime_type != "application/octet-stream" else "text/plain"
    if max_bytes is not None and 0 < max_bytes < len(raw):
        sliced = _decode_utf8_prefix(raw[:max_bytes])
        text = sliced if sliced is not None else ""
        return FileContentView(
            **common,
            sha256=digest,
            mime_type=effective_mime,
            preview_kind=kind,
            content_utf8=text,
            truncated=True,
            line_count=len(text.splitlines()),
            is_editable=False,
        )
    return FileContentView(
        **common,
        sha256=digest,
        mime_type=effective_mime,
        preview_kind=kind,
        content_utf8=full_text,
        truncated=False,
        line_count=len(full_text.splitlines()),
        is_editable=editable,
    )


def parse_tree_entries(directory: int, tree_oid: str, deadline: float) -> list[tuple[str, str, str]]:
    """仅读取单层 Git tree 对象，返回 (mode, name, oid_hex) 列表。"""
    data = read_git_object(directory, "tree", tree_oid, TREE_LIMIT, deadline)
    width = len(tree_oid) // 2
    offset, seen, entries = 0, set(), []
    while offset < len(data):
        space, end = data.find(b" ", offset), data.find(b"\0", offset)
        if not offset < space < end or end + 1 + width > len(data):
            raise WorkspaceFileError("git_tree_invalid")
        mode_raw = data[offset:space]
        name_raw = data[space + 1:end]
        child_oid = data[end + 1:end + 1 + width].hex()
        offset = end + 1 + width
        try:
            mode = mode_raw.decode("ascii")
            name = name_raw.decode("utf-8")
        except UnicodeError:
            continue
        if name.casefold() == ".git" or "/" in name or name in {"", ".", ".."} or name in seen:
            continue
        if mode not in {"40000", "100644", "100755", "120000", "160000"}:
            continue
        try:
            workspace_path(name)
        except ValueError:
            continue
        seen.add(name)
        entries.append((mode, name, child_oid))
    return entries


def batch_git_blob_sizes(directory: int, oids: list[str], deadline: float) -> dict[str, int]:
    """通过单次受控 git cat-file --batch-check 查询当前目录全部 blob 字节数，不读取正文。"""
    clean = [oid for oid in oids if _OID_RE.fullmatch(oid)]
    if not clean:
        return {}
    remaining = max(1.0, deadline - time.monotonic())
    payload = ("\n".join(clean) + "\n").encode("ascii")
    try:
        proc = subprocess.run(
            [
                "/usr/bin/git",
                *_CONTROLLED_GIT_OPTIONS,
                f"--git-dir=/proc/self/fd/{directory}",
                "cat-file",
                "--batch-check=%(objectname) %(objectsize)",
            ],
            input=payload,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=_CONTROLLED_GIT_ENV,
            cwd="/",
            pass_fds=(directory,),
            timeout=remaining,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return {}
    if proc.returncode != 0:
        return {}
    sizes: dict[str, int] = {}
    for line in proc.stdout.decode("ascii", errors="ignore").splitlines():
        parts = line.split()
        if len(parts) == 2 and _OID_RE.fullmatch(parts[0]) and parts[1].isdigit():
            sizes[parts[0]] = int(parts[1])
    return sizes


def resolve_ref_commit(
    directory: int,
    source: RegisteredGitSource,
    ref: str | None,
    deadline: float,
    *,
    fallback_commit: str | None = None,
) -> tuple[str, str]:
    """解析分支名、保活引用或精确提交 SHA，返回 (canonical_ref, commit_oid)。"""
    expected_len = 40 if source.object_format == "sha1" else 64
    if ref is None or not ref.strip():
        try:
            _, raw = run_git(
                directory,
                ("rev-parse", "--verify", "--end-of-options", source.target_branch + "^{commit}"),
                limit=80,
                deadline=deadline,
            )
            oid = git_object_id(raw.decode("ascii").strip(), source.object_format)
            return source.target_branch, oid
        except (WorkspaceFileError, UnicodeError):
            if fallback_commit is not None:
                oid = git_object_id(fallback_commit, source.object_format)
                read_git_object(directory, "commit", oid, 1024 * 1024, deadline)
                return oid, oid
            raise TaskBoundaryError("repository_ref_not_found", status_code=404) from None

    candidate = ref.strip()
    if len(candidate) == expected_len and _OID_RE.fullmatch(candidate):
        try:
            read_git_object(directory, "commit", candidate, 1024 * 1024, deadline)
            return candidate, candidate
        except WorkspaceFileError:
            raise TaskBoundaryError("repository_ref_not_found", status_code=404) from None

    if candidate.startswith("refs/cloudhelm/revisions/"):
        if not _REVISION_REF_RE.fullmatch(candidate) or ".." in candidate:
            raise TaskBoundaryError("repository_ref_invalid", status_code=422)
        try:
            code, raw = run_git(
                directory,
                ("rev-parse", "--verify", "--quiet", "--end-of-options", candidate + "^{commit}"),
                limit=80,
                deadline=deadline,
                accepted_codes=(0, 1),
            )
            if code != 0:
                raise TaskBoundaryError("repository_ref_not_found", status_code=404)
            oid = git_object_id(raw.decode("ascii").strip(), source.object_format)
            return candidate, oid
        except (WorkspaceFileError, UnicodeError):
            raise TaskBoundaryError("repository_ref_not_found", status_code=404) from None

    try:
        branch = normalize_target_branch(candidate)
    except ValueError:
        raise TaskBoundaryError("repository_ref_invalid", status_code=422) from None
    try:
        _, raw = run_git(
            directory,
            ("rev-parse", "--verify", "--end-of-options", branch + "^{commit}"),
            limit=80,
            deadline=deadline,
        )
        oid = git_object_id(raw.decode("ascii").strip(), source.object_format)
        return branch, oid
    except (WorkspaceFileError, UnicodeError):
        raise TaskBoundaryError("repository_ref_not_found", status_code=404) from None


def _descend_tree(
    directory: int, root_tree_oid: str, segments: list[str], deadline: float,
) -> str:
    current = root_tree_oid
    for part in segments:
        entries = parse_tree_entries(directory, current, deadline)
        found = next(((mode, oid) for mode, name, oid in entries if name == part), None)
        if found is None:
            raise TaskBoundaryError("repository_path_not_found", status_code=404)
        mode, oid = found
        if mode != "40000":
            raise TaskBoundaryError("repository_path_not_directory", status_code=422)
        current = oid
    return current


def _resolve_entry_at_path(
    directory: int, root_tree_oid: str, source_prefix: str, rel_path: str, deadline: float,
) -> tuple[str, str, str]:
    prefix_parts = source_prefix.split("/") if source_prefix else []
    rel_parts = rel_path.split("/")
    base_tree = _descend_tree(directory, root_tree_oid, [*prefix_parts, *rel_parts[:-1]], deadline)
    leaf = rel_parts[-1]
    entries = parse_tree_entries(directory, base_tree, deadline)
    found = next(((mode, name, oid) for mode, name, oid in entries if name == leaf), None)
    if found is None:
        raise TaskBoundaryError("repository_file_not_found", status_code=404)
    return found


def _validate_rel_path(path: str, *, allow_root: bool) -> str:
    cleaned = path.strip("/") if allow_root and path == "/" else path
    try:
        return workspace_path(cleaned, allow_root=allow_root)
    except ValueError:
        raise TaskBoundaryError("workspace_path_invalid", status_code=422) from None


def _resolve_registration(engineering_registration):
    reg = engineering_registration if engineering_registration is not None else engineering_registry.load_registration()
    if reg is None:
        raise TaskBoundaryError("git_source_storage_unavailable", status_code=503)
    return reg


def list_bare_tree(
    git_root: str | Path,
    source: RegisteredGitSource,
    *,
    ref: str | None = None,
    path: str = "",
    fallback_commit: str | None = None,
) -> FileTreeView:
    """在共享锁下按单目录懒加载裸仓目录项，绝不扫描子目录或计算全仓哈希。"""
    rel_path = _validate_rel_path(path, allow_root=True)
    storage = PrivateRoot(git_root)
    try:
        with storage.shared() as root, directory_at(root, managed_repository_slot(source)) as directory:
            validate_bare_metadata(directory, source.object_format)
            deadline = time.monotonic() + GIT_OPERATION_SECONDS
            canonical_ref, commit_oid = resolve_ref_commit(
                directory, source, ref, deadline, fallback_commit=fallback_commit,
            )
            root_tree = commit_tree(directory, commit_oid, deadline)
            segments = [*(source.source_prefix.split("/") if source.source_prefix else []), *(rel_path.split("/") if rel_path else [])]
            target_tree = _descend_tree(directory, root_tree, segments, deadline)
            raw_entries = parse_tree_entries(directory, target_tree, deadline)

            raw_entries.sort(key=lambda item: (0 if item[0] == "40000" else 1, item[1].casefold(), item[1]))
            truncated = len(raw_entries) > MAX_TREE_ENTRIES
            selected = raw_entries[:MAX_TREE_ENTRIES]
            blob_oids = [oid for mode, _, oid in selected if mode in {"100644", "100755"}]
            sizes = batch_git_blob_sizes(directory, blob_oids, deadline)

            items: list[FileTreeEntry] = []
            for mode, name, oid in selected:
                entry_path = f"{rel_path}/{name}" if rel_path else name
                if mode == "40000":
                    kind = "directory"
                    size_bytes = None
                elif mode == "120000":
                    kind = "symlink"
                    size_bytes = None
                elif mode == "160000":
                    kind = "directory"
                    size_bytes = None
                else:
                    kind = "file"
                    size_bytes = sizes.get(oid)
                items.append(
                    FileTreeEntry(
                        name=name,
                        path=entry_path,
                        kind=kind,
                        size_bytes=size_bytes,
                        mode=mode,
                        is_sensitive=secret_context_path(entry_path),
                    )
                )
            return FileTreeView(
                root_path=rel_path,
                ref=canonical_ref,
                commit=commit_oid,
                entries=tuple(items),
                truncated=truncated,
            )
    except WorkspaceFileError as error:
        raise TaskBoundaryError(error.code, status_code=409) from None
    finally:
        storage.close()


def read_bare_file(
    git_root: str | Path,
    source: RegisteredGitSource,
    *,
    path: str,
    ref: str | None = None,
    max_bytes: int | None = None,
    fallback_commit: str | None = None,
) -> FileContentView:
    """在共享锁下分类读取单个裸仓文件；敏感文件绝不读取或暴露内容。"""
    rel_path = _validate_rel_path(path, allow_root=False)
    storage = PrivateRoot(git_root)
    try:
        with storage.shared() as root, directory_at(root, managed_repository_slot(source)) as directory:
            validate_bare_metadata(directory, source.object_format)
            deadline = time.monotonic() + GIT_OPERATION_SECONDS
            canonical_ref, commit_oid = resolve_ref_commit(
                directory, source, ref, deadline, fallback_commit=fallback_commit,
            )
            root_tree = commit_tree(directory, commit_oid, deadline)
            mode, _, oid = _resolve_entry_at_path(directory, root_tree, source.source_prefix, rel_path, deadline)
            if mode == "40000":
                raise TaskBoundaryError("repository_path_is_directory", status_code=422)
            if mode not in {"100644", "100755"}:
                raise TaskBoundaryError("repository_entry_not_readable", status_code=422)
            size_map = batch_git_blob_sizes(directory, [oid], deadline)
            size_bytes = size_map.get(oid)
            if secret_context_path(rel_path):
                return classify_file_content(
                    path=rel_path,
                    size_bytes=size_bytes or 0,
                    raw=None,
                    ref=canonical_ref,
                    commit=commit_oid,
                    editable=False,
                )
            if is_image_extension(rel_path) or is_known_binary_extension(rel_path):
                # 图片与二进制不读大正文，指引调用方走 /raw。
                small_raw = None
                if size_bytes is not None and size_bytes <= MAX_TEXT_PREVIEW_BYTES:
                    small_raw = read_git_object(directory, "blob", oid, MAX_TEXT_PREVIEW_BYTES, deadline)
                return classify_file_content(
                    path=rel_path,
                    size_bytes=size_bytes if size_bytes is not None else (len(small_raw) if small_raw is not None else 0),
                    raw=small_raw,
                    ref=canonical_ref,
                    commit=commit_oid,
                    editable=False,
                )
            if size_bytes is not None and size_bytes > MAX_TEXT_PREVIEW_BYTES:
                return classify_file_content(
                    path=rel_path,
                    size_bytes=size_bytes,
                    raw=None,
                    ref=canonical_ref,
                    commit=commit_oid,
                    editable=False,
                )
            raw = read_git_object(directory, "blob", oid, MAX_TEXT_PREVIEW_BYTES, deadline)
            return classify_file_content(
                path=rel_path,
                size_bytes=len(raw),
                raw=raw,
                ref=canonical_ref,
                commit=commit_oid,
                max_bytes=max_bytes,
                editable=source.access_mode == "read_write",
            )
    except WorkspaceFileError as error:
        if error.code == "git_output_limit_exceeded":
            return FileContentView(
                path=rel_path,
                size_bytes=MAX_TEXT_PREVIEW_BYTES + 1,
                sha256=None,
                mime_type=guess_mime_type(rel_path),
                preview_kind="too_large",
                content_utf8=None,
                truncated=True,
                line_count=None,
                is_editable=False,
                ref=ref or source.target_branch,
                commit=fallback_commit,
            )
        raise TaskBoundaryError(error.code, status_code=409) from None
    finally:
        storage.close()


def open_bare_raw(
    git_root: str | Path,
    source: RegisteredGitSource,
    *,
    path: str,
    ref: str | None = None,
    fallback_commit: str | None = None,
) -> RawFileStream:
    """在共享锁下安全读取裸仓原始文件流，严格拦截敏感路径。"""
    rel_path = _validate_rel_path(path, allow_root=False)
    if secret_context_path(rel_path):
        raise TaskBoundaryError("workspace_code_secret_path", status_code=403)
    storage = PrivateRoot(git_root)
    try:
        with storage.shared() as root, directory_at(root, managed_repository_slot(source)) as directory:
            validate_bare_metadata(directory, source.object_format)
            deadline = time.monotonic() + GIT_OPERATION_SECONDS
            _, commit_oid = resolve_ref_commit(
                directory, source, ref, deadline, fallback_commit=fallback_commit,
            )
            root_tree = commit_tree(directory, commit_oid, deadline)
            mode, leaf, oid = _resolve_entry_at_path(directory, root_tree, source.source_prefix, rel_path, deadline)
            if mode == "40000":
                raise TaskBoundaryError("repository_path_is_directory", status_code=422)
            if mode not in {"100644", "100755"}:
                raise TaskBoundaryError("repository_entry_not_readable", status_code=422)
            size_map = batch_git_blob_sizes(directory, [oid], deadline)
            known_size = size_map.get(oid)
            if known_size is not None and known_size > MAX_FILE_BYTES:
                raise TaskBoundaryError("workspace_code_file_too_large", status_code=422)
            raw = read_git_object(directory, "blob", oid, MAX_FILE_BYTES, deadline)
    except WorkspaceFileError as error:
        if error.code == "git_output_limit_exceeded":
            raise TaskBoundaryError("workspace_code_file_too_large", status_code=422) from None
        raise TaskBoundaryError(error.code, status_code=409) from None
    finally:
        storage.close()

    spooled: tempfile.SpooledTemporaryFile[bytes] = tempfile.SpooledTemporaryFile(max_size=2 * 1024 * 1024)
    spooled.write(raw)
    spooled.seek(0)
    return RawFileStream(
        stream=spooled,
        mime_type=guess_mime_type(rel_path),
        size_bytes=len(raw),
        filename=leaf,
    )


def stream_bare_archive(
    git_root: str | Path,
    source: RegisteredGitSource,
    *,
    ref: str | None = None,
    path: str = "",
    fallback_commit: str | None = None,
) -> RawFileStream:
    """按指定引用与可选子路径生成 ZIP 打包流，自动排除 .git、软链、子模块与敏感路径。"""
    rel_path = _validate_rel_path(path, allow_root=True)
    spooled: tempfile.SpooledTemporaryFile[bytes] = tempfile.SpooledTemporaryFile(max_size=4 * 1024 * 1024)
    storage = PrivateRoot(git_root)
    try:
        with storage.shared() as root, directory_at(root, managed_repository_slot(source)) as directory:
            validate_bare_metadata(directory, source.object_format)
            deadline = time.monotonic() + GIT_OPERATION_SECONDS
            _, commit_oid = resolve_ref_commit(
                directory, source, ref, deadline, fallback_commit=fallback_commit,
            )
            root_tree = commit_tree(directory, commit_oid, deadline)
            archive_items: list[tuple[str, str, str]] = []  # (arcname, mode, blob_oid)

            if rel_path:
                mode, leaf, oid = _resolve_entry_at_path(directory, root_tree, source.source_prefix, rel_path, deadline)
                if mode == "40000":
                    start_tree = oid
                    archive_label = leaf
                elif mode in {"100644", "100755"}:
                    if secret_context_path(rel_path):
                        raise TaskBoundaryError("workspace_code_secret_path", status_code=403)
                    start_tree = None
                    archive_items.append((leaf, mode, oid))
                    archive_label = leaf
                else:
                    raise TaskBoundaryError("repository_entry_not_readable", status_code=422)
            else:
                prefix_parts = source.source_prefix.split("/") if source.source_prefix else []
                start_tree = _descend_tree(directory, root_tree, prefix_parts, deadline)
                archive_label = source.source_id

            if start_tree is not None:
                pending: list[tuple[str, str, str]] = [(start_tree, "", rel_path)]
                while pending:
                    tree_oid, arc_prefix, full_prefix = pending.pop()
                    for mode, name, oid in sorted(parse_tree_entries(directory, tree_oid, deadline), key=lambda x: x[1]):
                        full_path = f"{full_prefix}/{name}" if full_prefix else name
                        arc_path = f"{arc_prefix}/{name}" if arc_prefix else name
                        if secret_context_path(full_path):
                            continue
                        if mode == "40000":
                            pending.append((oid, arc_path, full_path))
                        elif mode in {"100644", "100755"}:
                            archive_items.append((arc_path, mode, oid))
                            if len(archive_items) > MAX_ARCHIVE_FILES:
                                raise TaskBoundaryError("archive_file_limit_exceeded", status_code=422)

            archive_items.sort(key=lambda item: item[0].encode("utf-8"))
            total_bytes = 0
            with zipfile.ZipFile(spooled, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
                for arc_path, mode, oid in archive_items:
                    remaining_budget = MAX_ARCHIVE_BYTES - total_bytes
                    if remaining_budget < 0:
                        raise TaskBoundaryError("archive_size_limit_exceeded", status_code=422)
                    blob = read_git_object(
                        directory, "blob", oid, min(MAX_FILE_BYTES, remaining_budget), deadline,
                    )
                    total_bytes += len(blob)
                    if total_bytes > MAX_ARCHIVE_BYTES:
                        raise TaskBoundaryError("archive_size_limit_exceeded", status_code=422)
                    info = zipfile.ZipInfo(filename=arc_path, date_time=(2026, 1, 1, 0, 0, 0))
                    info.compress_type = zipfile.ZIP_DEFLATED
                    unix_mode = 0o100755 if mode == "100755" else 0o100644
                    info.external_attr = unix_mode << 16
                    zf.writestr(info, blob)
            filename = f"{archive_label}-{commit_oid[:8]}.zip"
    except WorkspaceFileError as error:
        spooled.close()
        if error.code == "git_output_limit_exceeded":
            raise TaskBoundaryError("archive_size_limit_exceeded", status_code=422) from None
        raise TaskBoundaryError(error.code, status_code=409) from None
    except BaseException:
        spooled.close()
        raise
    finally:
        storage.close()

    size_bytes = spooled.tell()
    spooled.seek(0)
    return RawFileStream(
        stream=spooled,
        mime_type="application/zip",
        size_bytes=size_bytes,
        filename=filename,
    )


def _authorize_and_read_repo(control_engine, actor, project_id: str, source_id: str):
    with UnitOfWork(control_engine) as uow:
        validate_actor(actor)
        authorize_current(uow, actor, AuthoritativeResource(project_id, "project", project_id), "resource.read")
        row, source = read_registered_repository(uow.connection, project_id, source_id)
        return source, row["latest_commit"]


def list_repo_tree(
    control_engine,
    actor,
    project_id: str,
    source_id: str,
    *,
    ref: str | None = None,
    path: str = "",
    engineering_registration=None,
) -> FileTreeView:
    source, latest_commit = _authorize_and_read_repo(control_engine, actor, project_id, source_id)
    reg = _resolve_registration(engineering_registration)
    try:
        with engineering_registry.EngineeringRegistry(reg).admit(0, shared=True) as storage:
            return list_bare_tree(storage.git_root, source, ref=ref, path=path, fallback_commit=latest_commit)
    except (engineering_registry.DevelopmentStorageError, engineering_registry.EngineeringRegistryError):
        raise TaskBoundaryError("git_source_storage_unavailable", status_code=503) from None


def read_repo_file(
    control_engine,
    actor,
    project_id: str,
    source_id: str,
    *,
    path: str,
    ref: str | None = None,
    max_bytes: int | None = None,
    engineering_registration=None,
) -> FileContentView:
    source, latest_commit = _authorize_and_read_repo(control_engine, actor, project_id, source_id)
    reg = _resolve_registration(engineering_registration)
    try:
        with engineering_registry.EngineeringRegistry(reg).admit(0, shared=True) as storage:
            return read_bare_file(
                storage.git_root, source, path=path, ref=ref, max_bytes=max_bytes, fallback_commit=latest_commit,
            )
    except (engineering_registry.DevelopmentStorageError, engineering_registry.EngineeringRegistryError):
        raise TaskBoundaryError("git_source_storage_unavailable", status_code=503) from None


def open_repo_raw(
    control_engine,
    actor,
    project_id: str,
    source_id: str,
    *,
    path: str,
    ref: str | None = None,
    engineering_registration=None,
) -> RawFileStream:
    source, latest_commit = _authorize_and_read_repo(control_engine, actor, project_id, source_id)
    reg = _resolve_registration(engineering_registration)
    try:
        with engineering_registry.EngineeringRegistry(reg).admit(0, shared=True) as storage:
            return open_bare_raw(
                storage.git_root, source, path=path, ref=ref, fallback_commit=latest_commit,
            )
    except (engineering_registry.DevelopmentStorageError, engineering_registry.EngineeringRegistryError):
        raise TaskBoundaryError("git_source_storage_unavailable", status_code=503) from None


def stream_repo_archive(
    control_engine,
    actor,
    project_id: str,
    source_id: str,
    *,
    ref: str | None = None,
    path: str = "",
    engineering_registration=None,
) -> RawFileStream:
    source, latest_commit = _authorize_and_read_repo(control_engine, actor, project_id, source_id)
    reg = _resolve_registration(engineering_registration)
    try:
        with engineering_registry.EngineeringRegistry(reg).admit(0, shared=True) as storage:
            return stream_bare_archive(
                storage.git_root, source, ref=ref, path=path, fallback_commit=latest_commit,
            )
    except (engineering_registry.DevelopmentStorageError, engineering_registry.EngineeringRegistryError):
        raise TaskBoundaryError("git_source_storage_unavailable", status_code=503) from None
