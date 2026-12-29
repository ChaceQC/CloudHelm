"""项目托管裸仓原子文件提交、批量上传合并提交与上传初始化新仓库服务。"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
import hashlib
import io
import os
from pathlib import Path
import re
import subprocess
import tarfile
import time
from uuid import uuid4
import zipfile

from sqlalchemy import insert, select

from database.commands import lock_and_get, save_result
from database.readiness import assert_schema_ready
from database.uow import UnitOfWork
from modules.common.errors import IdentityError, TaskBoundaryError, WorkspaceFileError
from modules.common.git_objects import (
    GIT_OPERATION_SECONDS,
    TREE_LIMIT,
    GitTreeEntry,
    check_content,
    commit_tree,
    git_object_id,
    managed_repository_slot,
    read_commit_entries,
    read_commit_files,
    read_commit_special_entries,
    read_git_object,
)
from modules.common.git_process import run_git, validate_bare_metadata
from modules.common.git_store import initialize_bare, write_git_object, write_tree
from modules.common.safe_paths import PrivateRoot, directory_at, exists_at, remove_staging
from modules.common.text_safety import has_high_entropy_secret, secret_context_path
from modules.execution import engineering_registry
from modules.identity.actors import AuthenticatedActor, AuthoritativeResource, validate_actor
from modules.identity.authorization import authorize_current
from modules.projects.repository_sync import update_project_repository_state_in_uow
from modules.projects.tables import projects
from modules.repositories.file_browser import (
    is_image_extension,
    is_known_binary_extension,
    resolve_ref_commit,
)
from modules.repositories.revisions import (
    read_registered_repository,
    register_source_revision_in_uow,
    update_repository_head_in_uow,
)
from modules.repositories.tables import repositories
from modules.sync.events import append_event
from packages.contracts.common.primitives import Contract, Identifier
from packages.contracts.identity.auth import CommandEnvelope, CommandIntent, request_digest
from packages.contracts.projects.files import (
    FileUploadResult,
    MAX_TEXT_PREVIEW_BYTES,
    MAX_UPLOAD_FILE_COUNT,
    MAX_UPLOAD_SINGLE_FILE_BYTES,
    MAX_UPLOAD_TOTAL_BYTES,
    RepoFileChangeRequest,
    RepoFileChangeResult,
)
from packages.contracts.projects.sources import (
    make_source_revision_id,
    normalize_target_branch,
    revision_git_ref,
)
from packages.contracts.workspaces.git import (
    MAX_FILES,
    MAX_SOURCE_BYTES,
    RegisteredGitSource,
    content_digest,
    git_branch_ref,
    manifest_bytes,
    workspace_path,
)
from packages.contracts.workspaces.records import workspace_metadata_digest

REPO_CHANGE_SCHEMA = "repo-file-change-r1"
REPO_UPLOAD_SCHEMA = "repo-file-upload-r1"
REPO_IMPORT_UPLOAD_SCHEMA = "repo-import-upload-r1"
_MAX_REVISION = 9007199254740991
_DRIVE_PREFIX_RE = re.compile(r"^[A-Za-z]:")
_FORBIDDEN_GIT_EXT_FILES = frozenset({".lfsconfig", ".gitmodules"})
_ARCHIVE_SKIP_NAMES = frozenset({"__macosx", ".ds_store"})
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


@dataclass(frozen=True, slots=True)
class UploadedFile:
    path: str
    data: bytes
    mode: str = "100644"


@dataclass(frozen=True, slots=True)
class UnpackedUpload:
    files: tuple[UploadedFile, ...]
    skipped_paths: tuple[str, ...]
    total_bytes: int


@dataclass(frozen=True, slots=True)
class BareCommitOutcome:
    branch: str
    previous_commit: str
    commit: str
    tree_id: str
    file_manifest_digest: str
    source_revision_id: str
    changed_paths: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class BareUploadOutcome:
    branch: str
    previous_commit: str | None
    commit: str
    tree_id: str
    file_manifest_digest: str
    source_revision_id: str
    uploaded_paths: tuple[str, ...]
    skipped_paths: tuple[str, ...]
    total_bytes: int


class _BoundedUploadAuditPayload(Contract):
    """命令结果与同步事件的受控摘要，避免数千条路径突破 64 KiB 载荷上限。"""

    source_id: Identifier
    commit: str
    source_revision_id: Identifier
    uploaded_count: int
    skipped_count: int
    total_bytes: int
    sample_uploaded_paths: tuple[str, ...]
    sample_skipped_paths: tuple[str, ...]


class _ScopedRepoChangeDigest(Contract):
    source_id: Identifier
    request: RepoFileChangeRequest


class _ScopedUploadDigest(Contract):
    source_id: Identifier | None
    branch: str
    target_dir: str
    file_count: int
    total_bytes: int
    content_hash: str


def _normalize_target_dir(target_dir: str) -> str:
    if not target_dir:
        return ""
    if "\x00" in target_dir or "\\" in target_dir or target_dir.startswith("/") or _DRIVE_PREFIX_RE.match(target_dir):
        raise TaskBoundaryError("upload_path_traversal_denied", status_code=422)
    cleaned = target_dir.rstrip("/")
    if not cleaned or cleaned == ".":
        return ""
    if any(seg == ".." for seg in cleaned.split("/")):
        raise TaskBoundaryError("upload_path_traversal_denied", status_code=422)
    try:
        return workspace_path(cleaned, allow_root=True)
    except ValueError:
        raise TaskBoundaryError("workspace_path_invalid", status_code=422) from None


def _normalize_entry_path(raw_name: str, target_dir: str, *, from_archive: bool) -> tuple[str | None, str | None]:
    """返回 (normalized_path, skipped_reason_path)；若命中路径穿越立即抛出 422。"""
    if not isinstance(raw_name, str) or "\x00" in raw_name:
        raise TaskBoundaryError("upload_path_traversal_denied", status_code=422)
    if raw_name.startswith(("/", "\\")) or _DRIVE_PREFIX_RE.match(raw_name):
        raise TaskBoundaryError("upload_path_traversal_denied", status_code=422)
    unified = raw_name.replace("\\", "/")
    if unified.endswith("/"):
        return None, None
    raw_parts = [part for part in unified.split("/") if part not in {"", "."}]
    if not raw_parts:
        return None, None
    if any(part == ".." for part in raw_parts):
        raise TaskBoundaryError("upload_path_traversal_denied", status_code=422)
    lowered = [part.casefold() for part in raw_parts]
    if any(part == ".git" or part in _ARCHIVE_SKIP_NAMES for part in lowered):
        if from_archive:
            return None, "/".join(raw_parts)
        raise TaskBoundaryError("workspace_path_invalid", status_code=422)
    joined = f"{target_dir}/{'/'.join(raw_parts)}" if target_dir else "/".join(raw_parts)
    try:
        validated = workspace_path(joined)
    except ValueError:
        raise TaskBoundaryError("workspace_path_invalid", status_code=422) from None
    if validated.rsplit("/", 1)[-1].casefold() in _FORBIDDEN_GIT_EXT_FILES:
        if from_archive:
            return None, validated
        raise TaskBoundaryError("git_extension_unsupported", status_code=422)
    if secret_context_path(validated):
        if from_archive:
            return None, validated
        raise TaskBoundaryError("workspace_code_secret_path", status_code=403)
    return validated, None


def _check_uploaded_content(path: str, data: bytes) -> None:
    try:
        check_content(path, data)
    except WorkspaceFileError as error:
        raise TaskBoundaryError(error.code, status_code=422) from None
    # 仅对文本文件做高熵密钥检测，不误杀图片或二进制文件。
    if is_image_extension(path) or is_known_binary_extension(path):
        return
    if len(data) > MAX_TEXT_PREVIEW_BYTES or b"\x00" in data[:8192]:
        return
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return
    if has_high_entropy_secret(text):
        raise TaskBoundaryError("workspace_edit_secret_content", status_code=403)


def _read_stream_bounded(stream, *, single_limit: int, total_remaining: int) -> bytes:
    limit = min(single_limit, total_remaining)
    buf = bytearray()
    while True:
        chunk = stream.read(65_536)
        if not chunk:
            break
        buf.extend(chunk)
        if len(buf) > single_limit:
            raise TaskBoundaryError("upload_file_too_large", status_code=422)
        if len(buf) > limit:
            raise TaskBoundaryError("upload_archive_limit_exceeded", status_code=422)
    return bytes(buf)


def _extract_zip_entries(
    archive_bytes: bytes,
    target_dir: str,
    *,
    single_limit: int,
    total_limit: int,
    max_files: int,
    current_total: int,
    current_count: int,
) -> tuple[list[UploadedFile], list[str], int]:
    extracted: list[UploadedFile] = []
    skipped: list[str] = []
    total = current_total
    try:
        zf = zipfile.ZipFile(io.BytesIO(archive_bytes), mode="r")
    except zipfile.BadZipFile:
        raise TaskBoundaryError("upload_archive_invalid", status_code=422) from None
    with zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            unix_type = (info.external_attr >> 16) & 0o170000
            if unix_type == 0o120000:
                skipped.append(info.filename)
                continue
            normalized, skip_path = _normalize_entry_path(info.filename, target_dir, from_archive=True)
            if skip_path is not None:
                skipped.append(skip_path)
                continue
            if normalized is None:
                continue
            if current_count + len(extracted) + 1 > max_files:
                raise TaskBoundaryError("upload_file_count_exceeded", status_code=422)
            with zf.open(info, mode="r") as member_stream:
                data = _read_stream_bounded(
                    member_stream,
                    single_limit=single_limit,
                    total_remaining=total_limit - total,
                )
            total += len(data)
            _check_uploaded_content(normalized, data)
            is_exec = bool((info.external_attr >> 16) & 0o111)
            extracted.append(UploadedFile(path=normalized, data=data, mode="100755" if is_exec else "100644"))
    return extracted, skipped, total


def _extract_tar_entries(
    archive_bytes: bytes,
    target_dir: str,
    *,
    single_limit: int,
    total_limit: int,
    max_files: int,
    current_total: int,
    current_count: int,
) -> tuple[list[UploadedFile], list[str], int]:
    extracted: list[UploadedFile] = []
    skipped: list[str] = []
    total = current_total
    try:
        tf = tarfile.open(fileobj=io.BytesIO(archive_bytes), mode="r:*")
    except (tarfile.TarError, OSError):
        raise TaskBoundaryError("upload_archive_invalid", status_code=422) from None
    with tf:
        for member in tf.getmembers():
            if member.isdir():
                continue
            if not member.isfile():
                skipped.append(member.name)
                continue
            normalized, skip_path = _normalize_entry_path(member.name, target_dir, from_archive=True)
            if skip_path is not None:
                skipped.append(skip_path)
                continue
            if normalized is None:
                continue
            if current_count + len(extracted) + 1 > max_files:
                raise TaskBoundaryError("upload_file_count_exceeded", status_code=422)
            member_stream = tf.extractfile(member)
            if member_stream is None:
                continue
            with member_stream:
                data = _read_stream_bounded(
                    member_stream,
                    single_limit=single_limit,
                    total_remaining=total_limit - total,
                )
            total += len(data)
            _check_uploaded_content(normalized, data)
            is_exec = bool(member.mode & 0o111)
            extracted.append(UploadedFile(path=normalized, data=data, mode="100755" if is_exec else "100644"))
    return extracted, skipped, total


def _is_zip_archive(filename: str, data: bytes) -> bool:
    lower = filename.casefold()
    return lower.endswith(".zip") or data[:4] in {b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08"}


def _is_tar_archive(filename: str, data: bytes) -> bool:
    lower = filename.casefold()
    return lower.endswith((".tar.gz", ".tgz", ".tar")) or data[:2] == b"\x1f\x8b"


def unpack_uploaded_entries(
    raw_files: Sequence[tuple[str, bytes]],
    *,
    target_dir: str = "",
    extract_archive: bool = False,
    max_single_bytes: int = MAX_UPLOAD_SINGLE_FILE_BYTES,
    max_total_bytes: int = MAX_UPLOAD_TOTAL_BYTES,
    max_files: int = MAX_UPLOAD_FILE_COUNT,
) -> UnpackedUpload:
    """统一解包并校验批量上传文件与 ZIP/TAR.GZ 压缩包，防 Zip Slip / Zip Bomb / 敏感泄露。"""
    if not raw_files:
        raise TaskBoundaryError("upload_empty", status_code=422)
    normalized_dir = _normalize_target_dir(target_dir)
    by_path: dict[str, UploadedFile] = {}
    skipped: list[str] = []
    total_bytes = 0

    for raw_name, raw_bytes in raw_files:
        if extract_archive:
            if len(raw_bytes) > max_total_bytes:
                raise TaskBoundaryError("upload_archive_limit_exceeded", status_code=422)
            if _is_zip_archive(raw_name, raw_bytes):
                items, sk, total_bytes = _extract_zip_entries(
                    raw_bytes,
                    normalized_dir,
                    single_limit=max_single_bytes,
                    total_limit=max_total_bytes,
                    max_files=max_files,
                    current_total=total_bytes,
                    current_count=len(by_path),
                )
            elif _is_tar_archive(raw_name, raw_bytes):
                items, sk, total_bytes = _extract_tar_entries(
                    raw_bytes,
                    normalized_dir,
                    single_limit=max_single_bytes,
                    total_limit=max_total_bytes,
                    max_files=max_files,
                    current_total=total_bytes,
                    current_count=len(by_path),
                )
            else:
                raise TaskBoundaryError("upload_archive_invalid", status_code=422)
            skipped.extend(sk)
            for item in items:
                by_path[item.path] = item
        else:
            if len(raw_bytes) > max_single_bytes:
                raise TaskBoundaryError("upload_file_too_large", status_code=422)
            normalized, skip_path = _normalize_entry_path(raw_name, normalized_dir, from_archive=False)
            if skip_path is not None:
                skipped.append(skip_path)
                continue
            if normalized is None:
                continue
            total_bytes += len(raw_bytes)
            if total_bytes > max_total_bytes:
                raise TaskBoundaryError("upload_size_limit_exceeded", status_code=422)
            if len(by_path) + 1 > max_files:
                raise TaskBoundaryError("upload_file_count_exceeded", status_code=422)
            _check_uploaded_content(normalized, raw_bytes)
            by_path[normalized] = UploadedFile(path=normalized, data=raw_bytes)

    if not by_path:
        if skipped and all(secret_context_path(p) for p in skipped):
            raise TaskBoundaryError("workspace_code_secret_path", status_code=403)
        raise TaskBoundaryError("upload_empty", status_code=422)

    # 检查批次内的大小写冲突与文件/目录冲突。
    seen_cf: dict[str, str] = {}
    dir_cf: set[str] = set()
    ordered_files = tuple(sorted(by_path.values(), key=lambda item: item.path.encode("utf-8")))
    for item in ordered_files:
        p_cf = item.path.casefold()
        parts = p_cf.split("/")
        parents = {"/".join(parts[:idx]) for idx in range(1, len(parts))}
        if p_cf in seen_cf or p_cf in dir_cf or parents.intersection(seen_cf):
            raise TaskBoundaryError("upload_path_conflict", status_code=409)
        seen_cf[p_cf] = item.path
        dir_cf.update(parents)

    actual_total = sum(len(item.data) for item in ordered_files)
    return UnpackedUpload(
        files=ordered_files,
        skipped_paths=tuple(sorted(set(skipped))),
        total_bytes=actual_total,
    )


def _parse_raw_tree(directory: int, oid: str, deadline: float) -> list[tuple[bytes, bytes, bytes]]:
    data = read_git_object(directory, "tree", oid, TREE_LIMIT, deadline)
    width, offset, entries = len(oid) // 2, 0, []
    while offset < len(data):
        space, end = data.find(b" ", offset), data.find(b"\0", offset)
        if not offset < space < end or end + 1 + width > len(data):
            raise WorkspaceFileError("git_tree_invalid")
        entries.append((data[offset:space], data[space + 1:end], data[end + 1:end + 1 + width]))
        offset = end + 1 + width
    return entries


def _replace_subtree(
    directory: int,
    base_root: str,
    prefix: str,
    subtree_id: str,
    object_format: str,
    deadline: float,
) -> str:
    """替换 base_root 中 prefix 下的子树，原样保留 prefix 之外的兄弟目录与文件。"""
    if not prefix:
        return subtree_id
    parts = [part.encode("utf-8") for part in prefix.split("/")]
    stack: list[tuple[list[tuple[bytes, bytes, bytes]], bytes]] = []
    current = base_root
    for part in parts:
        entries = _parse_raw_tree(directory, current, deadline)
        matches = [(mode, child) for mode, name, child in entries if name == part]
        if len(matches) != 1 or matches[0][0] != b"40000":
            raise WorkspaceFileError("git_source_prefix_unavailable")
        stack.append((entries, part))
        current = matches[0][1].hex()
    child_oid = subtree_id
    for entries, part in reversed(stack):
        updated = [
            (b"40000", part, bytes.fromhex(child_oid)) if name == part else (mode, name, oid_bytes)
            for mode, name, oid_bytes in entries
        ]
        updated.sort(key=lambda item: item[1] + (b"/" if item[0] == b"40000" else b""))
        raw = b"".join(mode + b" " + name + b"\0" + oid_bytes for mode, name, oid_bytes in updated)
        child_oid = write_git_object(directory, "tree", raw, object_format)
    return child_oid


def _sanitize_identity(name: str | None, email: str | None) -> tuple[str, str]:
    clean_name = "".join(ch for ch in (name or "") if ord(ch) >= 32 and ch not in "<>\r\n").strip()[:128]
    clean_email = "".join(ch for ch in (email or "") if ord(ch) >= 32 and ch not in "<>\r\n\t ").strip()[:160]
    return clean_name or "CloudHelm", clean_email or "cloudhelm@local"


def _sanitize_commit_message(message: str | None, fallback: str) -> str:
    if not message:
        return fallback
    cleaned = message.replace("\r\n", "\n").replace("\r", "\n").strip()
    cleaned = "".join(ch for ch in cleaned if ch == "\n" or (ord(ch) >= 32 and ord(ch) != 127))
    return cleaned[:500] if cleaned else fallback


def _atomic_update_branch_ref(
    directory: int,
    branch: str,
    new_oid: str,
    old_oid: str,
    object_format: str,
    deadline: float,
) -> None:
    git_branch_ref(branch)
    git_object_id(new_oid, object_format)
    zero = "0" * (40 if object_format == "sha1" else 64)
    if old_oid != zero:
        git_object_id(old_oid, object_format)
    remaining = max(1.0, deadline - time.monotonic())
    try:
        proc = subprocess.run(
            [
                "/usr/bin/git",
                *_CONTROLLED_GIT_OPTIONS,
                f"--git-dir=/proc/self/fd/{directory}",
                "update-ref",
                "--no-deref",
                branch,
                new_oid,
                old_oid,
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=_CONTROLLED_GIT_ENV,
            cwd="/",
            pass_fds=(directory,),
            timeout=remaining,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        raise TaskBoundaryError("git_ref_update_failed", status_code=503) from None
    if proc.returncode != 0:
        raise TaskBoundaryError("repository_commit_conflict", status_code=409)


def _retain_revision_ref(
    directory: int,
    source_revision_id: str,
    commit_oid: str,
    object_format: str,
    deadline: float,
) -> str:
    ref = revision_git_ref(source_revision_id)
    code, existing = run_git(
        directory,
        ("rev-parse", "--verify", "--quiet", "--end-of-options", ref + "^{commit}"),
        limit=80,
        deadline=deadline,
        accepted_codes=(0, 1),
    )
    if code == 0:
        if existing.decode("ascii", errors="ignore").strip() == commit_oid:
            return ref
        raise WorkspaceFileError("git_revision_ref_conflict")
    run_git(
        directory,
        ("update-ref", "--no-deref", ref, commit_oid, "0" * len(commit_oid)),
        limit=128,
        deadline=deadline,
    )
    return ref


def _check_path_collisions(entries: dict[str, GitTreeEntry], specials: dict[str, GitTreeEntry]) -> None:
    seen_cf: dict[str, str] = {}
    dir_cf: set[str] = set()
    for path in (*entries.keys(), *specials.keys()):
        p_cf = path.casefold()
        parts = p_cf.split("/")
        parents = {"/".join(parts[:idx]) for idx in range(1, len(parts))}
        if p_cf in seen_cf or p_cf in dir_cf or parents.intersection(seen_cf):
            raise TaskBoundaryError("repository_path_conflict", status_code=409)
        seen_cf[p_cf] = path
        dir_cf.update(parents)


def _prune_colliding_specials(
    specials: dict[str, GitTreeEntry], entries: dict[str, GitTreeEntry],
) -> dict[str, GitTreeEntry]:
    file_cf = {path.casefold() for path in entries}
    dir_cf = {
        "/".join(p.split("/")[:i])
        for p in file_cf
        for i in range(1, len(p.split("/")))
    }
    kept: dict[str, GitTreeEntry] = {}
    for path, item in specials.items():
        p_cf = path.casefold()
        parts = p_cf.split("/")
        if p_cf in file_cf or p_cf in dir_cf:
            continue
        if any("/".join(parts[:i]) in file_cf for i in range(1, len(parts))):
            continue
        kept[path] = item
    return kept


def _build_commit_and_update(
    directory: int,
    source: RegisteredGitSource,
    *,
    branch: str,
    previous_commit: str,
    entries: dict[str, GitTreeEntry],
    specials: dict[str, GitTreeEntry],
    commit_message: str,
    author_name: str,
    author_email: str,
    deadline: float,
) -> tuple[str, str, str, str]:
    """写入子树与提交对象，原子更新分支 ref 并写入保活引用，返回 (commit, subtree_id, manifest_digest, srev_id)。"""
    if len(entries) > MAX_FILES:
        raise TaskBoundaryError("git_source_limit_exceeded", status_code=422)
    _check_path_collisions(entries, specials)
    subtree_id = write_tree(directory, [*entries.values(), *specials.values()], source.object_format)
    if source.source_prefix:
        base_root = commit_tree(directory, previous_commit, deadline)
        root_tree_id = _replace_subtree(
            directory, base_root, source.source_prefix, subtree_id, source.object_format, deadline,
        )
    else:
        root_tree_id = subtree_id
    ts = int(datetime.now(UTC).timestamp())
    clean_name, clean_email = _sanitize_identity(author_name, author_email)
    commit_body = (
        f"tree {root_tree_id}\n"
        f"parent {previous_commit}\n"
        f"author {clean_name} <{clean_email}> {ts} +0000\n"
        f"committer {clean_name} <{clean_email}> {ts} +0000\n\n"
        f"{commit_message}\n"
    ).encode("utf-8")
    new_commit = write_git_object(directory, "commit", commit_body, source.object_format)
    verified_subtree, verified_files = read_commit_files(directory, new_commit, source.source_prefix, deadline)
    if sum(item.size_bytes for item in verified_files) > MAX_SOURCE_BYTES:
        raise TaskBoundaryError("git_source_limit_exceeded", status_code=422)
    file_manifest_digest = content_digest(manifest_bytes(verified_files))
    source_revision_id = make_source_revision_id(source.source_id, new_commit, source.source_prefix)
    _retain_revision_ref(directory, source_revision_id, new_commit, source.object_format, deadline)
    _atomic_update_branch_ref(directory, branch, new_commit, previous_commit, source.object_format, deadline)
    return new_commit, verified_subtree, file_manifest_digest, source_revision_id


def apply_bare_change(
    git_root: str | Path,
    source: RegisteredGitSource,
    request: RepoFileChangeRequest,
    *,
    author_name: str = "CloudHelm",
    author_email: str = "cloudhelm@local",
) -> BareCommitOutcome:
    """在排他锁下对托管裸仓执行单次原子变更（write/mkdir/rename/delete）。"""
    if source.access_mode != "read_write":
        raise TaskBoundaryError("repository_read_only", status_code=403)
    if secret_context_path(request.path):
        raise TaskBoundaryError("workspace_code_secret_path", status_code=403)
    if request.new_path is not None and secret_context_path(request.new_path):
        raise TaskBoundaryError("workspace_code_secret_path", status_code=403)
    if request.path.rsplit("/", 1)[-1].casefold() in _FORBIDDEN_GIT_EXT_FILES:
        raise TaskBoundaryError("git_extension_unsupported", status_code=422)
    if request.new_path is not None and request.new_path.rsplit("/", 1)[-1].casefold() in _FORBIDDEN_GIT_EXT_FILES:
        raise TaskBoundaryError("git_extension_unsupported", status_code=422)

    data_bytes: bytes | None = None
    if request.action == "write":
        assert request.content_utf8 is not None
        if has_high_entropy_secret(request.content_utf8):
            raise TaskBoundaryError("workspace_edit_secret_content", status_code=403)
        data_bytes = request.content_utf8.encode("utf-8")
        try:
            check_content(request.path, data_bytes)
        except WorkspaceFileError as error:
            raise TaskBoundaryError(error.code, status_code=422) from None

    target_branch = request.branch or source.target_branch
    storage = PrivateRoot(git_root)
    try:
        with storage.exclusive() as root, directory_at(root, managed_repository_slot(source)) as directory:
            validate_bare_metadata(directory, source.object_format)
            deadline = time.monotonic() + GIT_OPERATION_SECONDS
            canonical_branch, previous_commit = resolve_ref_commit(directory, source, target_branch, deadline)
            if request.expected_commit is not None and previous_commit != request.expected_commit:
                raise TaskBoundaryError("repository_commit_conflict", status_code=409)

            entries = read_commit_entries(directory, previous_commit, source.source_prefix, deadline)
            specials = read_commit_special_entries(directory, previous_commit, source.source_prefix, deadline)
            changed_paths: list[str] = []

            if request.action == "write":
                assert data_bytes is not None
                existing = entries.get(request.path)
                mode = existing.mode if existing is not None else "100644"
                blob_id = write_git_object(directory, "blob", data_bytes, source.object_format)
                entries[request.path] = GitTreeEntry(path=request.path, mode=mode, blob_id=blob_id)
                specials = _prune_colliding_specials(specials, entries)
                changed_paths.append(request.path)
                default_msg = f"Update {request.path}"
            elif request.action == "mkdir":
                # 防止与已有同名文件冲突。
                path_cf = request.path.casefold()
                if any(p.casefold() == path_cf for p in (*entries, *specials)):
                    raise TaskBoundaryError("repository_path_conflict", status_code=409)
                keep_path = f"{request.path}/.gitkeep"
                if keep_path not in entries:
                    blob_id = write_git_object(directory, "blob", b"", source.object_format)
                    entries[keep_path] = GitTreeEntry(path=keep_path, mode="100644", blob_id=blob_id)
                changed_paths.append(keep_path)
                default_msg = f"Create directory {request.path}"
            elif request.action == "rename":
                assert request.new_path is not None
                prefix_slash = request.path + "/"
                matched_files = [p for p in list(entries) if p == request.path or p.startswith(prefix_slash)]
                matched_specials = [p for p in list(specials) if p == request.path or p.startswith(prefix_slash)]
                if not matched_files and not matched_specials:
                    raise TaskBoundaryError("repository_file_not_found", status_code=404)
                for old_p in matched_files:
                    item = entries.pop(old_p)
                    new_p = request.new_path if old_p == request.path else request.new_path + old_p[len(request.path):]
                    if secret_context_path(new_p):
                        raise TaskBoundaryError("workspace_code_secret_path", status_code=403)
                    if new_p in entries or new_p in specials:
                        raise TaskBoundaryError("repository_path_conflict", status_code=409)
                    entries[new_p] = GitTreeEntry(path=new_p, mode=item.mode, blob_id=item.blob_id)
                    changed_paths.extend((old_p, new_p))
                for old_p in matched_specials:
                    item = specials.pop(old_p)
                    new_p = request.new_path if old_p == request.path else request.new_path + old_p[len(request.path):]
                    if secret_context_path(new_p):
                        raise TaskBoundaryError("workspace_code_secret_path", status_code=403)
                    if new_p in entries or new_p in specials:
                        raise TaskBoundaryError("repository_path_conflict", status_code=409)
                    specials[new_p] = GitTreeEntry(path=new_p, mode=item.mode, blob_id=item.blob_id)
                    changed_paths.extend((old_p, new_p))
                default_msg = f"Rename {request.path} to {request.new_path}"
            else:  # delete
                prefix_slash = request.path + "/"
                matched_files = [p for p in list(entries) if p == request.path or p.startswith(prefix_slash)]
                matched_specials = [p for p in list(specials) if p == request.path or p.startswith(prefix_slash)]
                if not matched_files and not matched_specials:
                    raise TaskBoundaryError("repository_file_not_found", status_code=404)
                for old_p in matched_files:
                    entries.pop(old_p)
                    changed_paths.append(old_p)
                for old_p in matched_specials:
                    specials.pop(old_p)
                    changed_paths.append(old_p)
                default_msg = f"Delete {request.path}"

            message = _sanitize_commit_message(request.commit_message, default_msg)
            new_commit, subtree_id, manifest_digest, srev_id = _build_commit_and_update(
                directory,
                source,
                branch=canonical_branch,
                previous_commit=previous_commit,
                entries=entries,
                specials=specials,
                commit_message=message,
                author_name=author_name,
                author_email=author_email,
                deadline=deadline,
            )
            return BareCommitOutcome(
                branch=canonical_branch,
                previous_commit=previous_commit,
                commit=new_commit,
                tree_id=subtree_id,
                file_manifest_digest=manifest_digest,
                source_revision_id=srev_id,
                changed_paths=tuple(sorted(set(changed_paths))),
            )
    except WorkspaceFileError as error:
        raise TaskBoundaryError(error.code, status_code=409) from None
    finally:
        storage.close()


def upload_bare_files(
    git_root: str | Path,
    source: RegisteredGitSource,
    raw_files: Sequence[tuple[str, bytes]],
    *,
    target_dir: str = "",
    extract_archive: bool = False,
    branch: str | None = None,
    expected_commit: str | None = None,
    commit_message: str | None = None,
    author_name: str = "CloudHelm",
    author_email: str = "cloudhelm@local",
) -> BareUploadOutcome:
    """在排他锁下将多个上传文件或解压后的压缩包合并为单次原子 Git 提交。"""
    if source.access_mode != "read_write":
        raise TaskBoundaryError("repository_read_only", status_code=403)
    unpacked = unpack_uploaded_entries(raw_files, target_dir=target_dir, extract_archive=extract_archive)
    target_branch = normalize_target_branch(branch) if branch else source.target_branch

    storage = PrivateRoot(git_root)
    try:
        with storage.exclusive() as root, directory_at(root, managed_repository_slot(source)) as directory:
            validate_bare_metadata(directory, source.object_format)
            deadline = time.monotonic() + GIT_OPERATION_SECONDS
            canonical_branch, previous_commit = resolve_ref_commit(directory, source, target_branch, deadline)
            if expected_commit is not None and previous_commit != expected_commit:
                raise TaskBoundaryError("repository_commit_conflict", status_code=409)

            entries = read_commit_entries(directory, previous_commit, source.source_prefix, deadline)
            specials = read_commit_special_entries(directory, previous_commit, source.source_prefix, deadline)
            for item in unpacked.files:
                blob_id = write_git_object(directory, "blob", item.data, source.object_format)
                entries[item.path] = GitTreeEntry(path=item.path, mode=item.mode, blob_id=blob_id)
            specials = _prune_colliding_specials(specials, entries)

            default_msg = f"Upload {len(unpacked.files)} file(s)"
            message = _sanitize_commit_message(commit_message, default_msg)
            new_commit, subtree_id, manifest_digest, srev_id = _build_commit_and_update(
                directory,
                source,
                branch=canonical_branch,
                previous_commit=previous_commit,
                entries=entries,
                specials=specials,
                commit_message=message,
                author_name=author_name,
                author_email=author_email,
                deadline=deadline,
            )
            return BareUploadOutcome(
                branch=canonical_branch,
                previous_commit=previous_commit,
                commit=new_commit,
                tree_id=subtree_id,
                file_manifest_digest=manifest_digest,
                source_revision_id=srev_id,
                uploaded_paths=tuple(item.path for item in unpacked.files),
                skipped_paths=unpacked.skipped_paths,
                total_bytes=unpacked.total_bytes,
            )
    except WorkspaceFileError as error:
        raise TaskBoundaryError(error.code, status_code=409) from None
    finally:
        storage.close()


def init_bare_from_upload(
    git_root: str | Path,
    source: RegisteredGitSource,
    raw_files: Sequence[tuple[str, bytes]],
    *,
    target_dir: str = "",
    extract_archive: bool = False,
    display_name: str | None = None,
    commit_message: str | None = None,
    author_name: str = "CloudHelm",
    author_email: str = "cloudhelm@local",
) -> BareUploadOutcome:
    """从上传文件或压缩包在暂存目录初始化全新的受管裸仓并原子发布到目标槽位。"""
    unpacked = unpack_uploaded_entries(raw_files, target_dir=target_dir, extract_archive=extract_archive)
    if len(unpacked.files) > MAX_FILES or unpacked.total_bytes > MAX_SOURCE_BYTES:
        raise TaskBoundaryError("git_source_limit_exceeded", status_code=422)

    slot = managed_repository_slot(source)
    stage_id = "stage-" + uuid4().hex
    published = False
    storage = PrivateRoot(git_root)
    try:
        with storage.exclusive() as root:
            if exists_at(root, slot):
                raise TaskBoundaryError("repository_already_exists", status_code=409)
            os.mkdir(stage_id, 0o700, dir_fd=root)
            try:
                with directory_at(root, stage_id) as staged:
                    initialize_bare(staged, source)
                    deadline = time.monotonic() + GIT_OPERATION_SECONDS
                    git_entries: list[GitTreeEntry] = []
                    for item in unpacked.files:
                        full_path = f"{source.source_prefix}/{item.path}" if source.source_prefix else item.path
                        blob_id = write_git_object(staged, "blob", item.data, source.object_format)
                        git_entries.append(GitTreeEntry(path=full_path, mode=item.mode, blob_id=blob_id))
                    root_tree = write_tree(staged, git_entries, source.object_format)
                    ts = int(datetime.now(UTC).timestamp())
                    clean_name, clean_email = _sanitize_identity(author_name, author_email)
                    fallback = (
                        f"Initial import: {display_name.strip()}"
                        if display_name and display_name.strip()
                        else "Initial import from upload"
                    )
                    message = _sanitize_commit_message(commit_message, fallback)
                    commit_body = (
                        f"tree {root_tree}\n"
                        f"author {clean_name} <{clean_email}> {ts} +0000\n"
                        f"committer {clean_name} <{clean_email}> {ts} +0000\n\n"
                        f"{message}\n"
                    ).encode("utf-8")
                    commit_oid = write_git_object(staged, "commit", commit_body, source.object_format)
                    zero = "0" * (40 if source.object_format == "sha1" else 64)
                    _atomic_update_branch_ref(
                        staged, source.target_branch, commit_oid, zero, source.object_format, deadline,
                    )
                    verified_subtree, verified_files = read_commit_files(
                        staged, commit_oid, source.source_prefix, deadline,
                    )
                    file_manifest_digest = content_digest(manifest_bytes(verified_files))
                    srev_id = make_source_revision_id(source.source_id, commit_oid, source.source_prefix)
                    _retain_revision_ref(staged, srev_id, commit_oid, source.object_format, deadline)
                    validate_bare_metadata(staged, source.object_format)
                    os.fsync(staged)
                os.rename(stage_id, slot, src_dir_fd=root, dst_dir_fd=root)
                published = True
                os.fsync(root)
            finally:
                if not published and exists_at(root, stage_id):
                    remove_staging(root, stage_id)
            return BareUploadOutcome(
                branch=source.target_branch,
                previous_commit=None,
                commit=commit_oid,
                tree_id=verified_subtree,
                file_manifest_digest=file_manifest_digest,
                source_revision_id=srev_id,
                uploaded_paths=tuple(item.path for item in unpacked.files),
                skipped_paths=unpacked.skipped_paths,
                total_bytes=unpacked.total_bytes,
            )
    except WorkspaceFileError as error:
        raise TaskBoundaryError(error.code, status_code=409) from None
    except OSError:
        raise TaskBoundaryError("git_source_storage_unavailable", status_code=503) from None
    finally:
        storage.close()


def _authorize_repo_write(uow: UnitOfWork, actor, project_id: str, *, require_manage: bool = False):
    validate_actor(actor)
    if not isinstance(actor, AuthenticatedActor):
        raise IdentityError("authentication_failed")
    resource = AuthoritativeResource(project_id, "project", project_id)
    authorize_current(uow, actor, resource, "resource.read")
    try:
        decision = authorize_current(uow, actor, resource, "project.manage")
        return resource, decision, "project.manage"
    except IdentityError as error:
        if require_manage or error.code != "permission_denied":
            raise
    decision = authorize_current(uow, actor, resource, "workspace.write")
    return resource, decision, "workspace.write"


def _resolve_registration(engineering_registration):
    reg = engineering_registration if engineering_registration is not None else engineering_registry.load_registration()
    if reg is None:
        raise TaskBoundaryError("git_source_storage_unavailable", status_code=503)
    return reg


def _upload_content_hash(raw_files: Sequence[tuple[str, bytes]]) -> str:
    hasher = hashlib.sha256()
    for name, data in raw_files:
        hasher.update(name.encode("utf-8", errors="replace"))
        hasher.update(b"\0")
        hasher.update(hashlib.sha256(data).digest())
    return "sha256:" + hasher.hexdigest()


def apply_repo_change(
    engine,
    actor,
    project_id: str,
    source_id: str,
    request: RepoFileChangeRequest,
    *,
    idempotency_key: str | None = None,
    engineering_registration=None,
) -> RepoFileChangeResult:
    """授权后在托管裸仓提交单次原子变更，并登记 SourceRevision 与仓库最新指针。"""
    with UnitOfWork(engine) as uow:
        resource, _, action = _authorize_repo_write(uow, actor, project_id)
        _, source = read_registered_repository(uow.connection, project_id, source_id)
        if idempotency_key is not None:
            preflight_intent = CommandIntent(
                request_schema_revision=REPO_CHANGE_SCHEMA,
                caller=actor.principal,
                scope=resource.scope,
                target=resource.target_scope,
                action=action,
                expected_resource_revision=0,
            )
            preflight_env = CommandEnvelope(
                **preflight_intent.model_dump(),
                command_id=uuid4().hex,
                idempotency_key=idempotency_key,
                request_digest=request_digest(
                    preflight_intent, _ScopedRepoChangeDigest(source_id=source_id, request=request),
                ),
            )
            replayed = lock_and_get(uow.connection, preflight_env)
            if replayed is not None:
                return RepoFileChangeResult.model_validate(replayed.result)
    reg = _resolve_registration(engineering_registration)
    requested_bytes = len(request.content_utf8.encode("utf-8")) if request.content_utf8 else 0
    try:
        with engineering_registry.EngineeringRegistry(reg).admit(requested_bytes, shared=False) as storage:
            outcome = apply_bare_change(
                storage.git_root,
                source,
                request,
                author_name=actor.principal.subject_id,
                author_email=f"{actor.principal.subject_id}@cloudhelm.local",
            )
    except (engineering_registry.DevelopmentStorageError, engineering_registry.EngineeringRegistryError):
        raise TaskBoundaryError("git_source_storage_unavailable", status_code=503) from None

    with UnitOfWork(engine) as uow:
        assert_schema_ready(uow.connection)
        resource, decision, action = _authorize_repo_write(uow, actor, project_id)
        project = uow.connection.execute(
            select(projects).where(projects.c.project_id == project_id).with_for_update()
        ).mappings().one()
        if int(project["revision"]) >= _MAX_REVISION:
            raise TaskBoundaryError("revision_limit_reached", status_code=409)
        key = idempotency_key or f"repo-change-{uuid4().hex}"
        intent = CommandIntent(
            request_schema_revision=REPO_CHANGE_SCHEMA,
            caller=actor.principal,
            scope=resource.scope,
            target=resource.target_scope,
            action=action,
            expected_resource_revision=0,
        )
        envelope = CommandEnvelope(
            **intent.model_dump(),
            command_id=uuid4().hex,
            idempotency_key=key,
            request_digest=request_digest(intent, _ScopedRepoChangeDigest(source_id=source_id, request=request)),
        )
        existing = lock_and_get(uow.connection, envelope)
        if existing is not None:
            return RepoFileChangeResult.model_validate(existing.result)
        revision_record = register_source_revision_in_uow(
            uow.connection,
            project_id=project_id,
            repository_id=source_id,
            branch=outcome.branch,
            commit_sha=outcome.commit,
            subdirectory=source.source_prefix,
            tree_id=outcome.tree_id,
            file_manifest_digest=outcome.file_manifest_digest,
            origin_kind="merge",
            origin_operation_id=None,
            command_id=envelope.command_id,
            authorization_decision_id=decision.envelope.decision_id,
        )
        update_repository_head_in_uow(
            uow.connection,
            project_id=project_id,
            repository_id=source_id,
            target_branch=outcome.branch,
            latest_source_revision_id=revision_record.source_revision_id,
            latest_commit=outcome.commit,
        )
        new_project_rev = int(project["revision"]) + 1
        update_project_repository_state_in_uow(
            uow.connection,
            project_id=project_id,
            expected_revision=int(project["revision"]),
            new_revision=new_project_rev,
        )
        uow.invalidate_auth_cache(project_id=project_id)
        result = RepoFileChangeResult(
            source_id=source_id,
            branch=outcome.branch,
            previous_commit=outcome.previous_commit,
            commit=outcome.commit,
            source_revision_id=revision_record.source_revision_id,
            changed_paths=outcome.changed_paths,
        )
        save_result(uow.connection, envelope, result, status_code=200, authorization=decision.envelope)
        append_event(
            uow.connection,
            command_id=envelope.command_id,
            project_id=project_id,
            aggregate_kind="repository",
            aggregate_id=source_id,
            aggregate_version=new_project_rev,
            event_type="project.repository_files_changed",
            schema_version=REPO_CHANGE_SCHEMA,
            payload=result,
        )
        return result


def upload_repo_files(
    engine,
    actor,
    project_id: str,
    source_id: str,
    raw_files: Sequence[tuple[str, bytes]],
    *,
    target_dir: str = "",
    extract_archive: bool = False,
    branch: str | None = None,
    expected_commit: str | None = None,
    commit_message: str | None = None,
    idempotency_key: str | None = None,
    engineering_registration=None,
) -> FileUploadResult:
    """授权后将上传的多文件或压缩包合并提交到已有托管裸仓并更新数据库指针。"""
    with UnitOfWork(engine) as uow:
        _authorize_repo_write(uow, actor, project_id)
        _, source = read_registered_repository(uow.connection, project_id, source_id)
    reg = _resolve_registration(engineering_registration)
    requested_bytes = sum(len(data) for _, data in raw_files)
    try:
        with engineering_registry.EngineeringRegistry(reg).admit(requested_bytes, shared=False) as storage:
            outcome = upload_bare_files(
                storage.git_root,
                source,
                raw_files,
                target_dir=target_dir,
                extract_archive=extract_archive,
                branch=branch,
                expected_commit=expected_commit,
                commit_message=commit_message,
                author_name=actor.principal.subject_id,
                author_email=f"{actor.principal.subject_id}@cloudhelm.local",
            )
    except (engineering_registry.DevelopmentStorageError, engineering_registry.EngineeringRegistryError):
        raise TaskBoundaryError("git_source_storage_unavailable", status_code=503) from None

    with UnitOfWork(engine) as uow:
        assert_schema_ready(uow.connection)
        resource, decision, action = _authorize_repo_write(uow, actor, project_id)
        project = uow.connection.execute(
            select(projects).where(projects.c.project_id == project_id).with_for_update()
        ).mappings().one()
        if int(project["revision"]) >= _MAX_REVISION:
            raise TaskBoundaryError("revision_limit_reached", status_code=409)
        key = idempotency_key or f"repo-upload-{uuid4().hex}"
        intent = CommandIntent(
            request_schema_revision=REPO_UPLOAD_SCHEMA,
            caller=actor.principal,
            scope=resource.scope,
            target=resource.target_scope,
            action=action,
            expected_resource_revision=int(project["revision"]),
        )
        digest_body = _ScopedUploadDigest(
            source_id=source_id,
            branch=outcome.branch,
            target_dir=target_dir,
            file_count=len(outcome.uploaded_paths),
            total_bytes=outcome.total_bytes,
            content_hash=_upload_content_hash(raw_files),
        )
        envelope = CommandEnvelope(
            **intent.model_dump(),
            command_id=uuid4().hex,
            idempotency_key=key,
            request_digest=request_digest(intent, digest_body),
        )
        revision_record = register_source_revision_in_uow(
            uow.connection,
            project_id=project_id,
            repository_id=source_id,
            branch=outcome.branch,
            commit_sha=outcome.commit,
            subdirectory=source.source_prefix,
            tree_id=outcome.tree_id,
            file_manifest_digest=outcome.file_manifest_digest,
            origin_kind="merge",
            origin_operation_id=None,
            command_id=envelope.command_id,
            authorization_decision_id=decision.envelope.decision_id,
        )
        update_repository_head_in_uow(
            uow.connection,
            project_id=project_id,
            repository_id=source_id,
            target_branch=outcome.branch,
            latest_source_revision_id=revision_record.source_revision_id,
            latest_commit=outcome.commit,
        )
        new_project_rev = int(project["revision"]) + 1
        update_project_repository_state_in_uow(
            uow.connection,
            project_id=project_id,
            expected_revision=int(project["revision"]),
            new_revision=new_project_rev,
        )
        uow.invalidate_auth_cache(project_id=project_id)
        audit_summary = _BoundedUploadAuditPayload(
            source_id=source_id,
            commit=outcome.commit,
            source_revision_id=revision_record.source_revision_id,
            uploaded_count=len(outcome.uploaded_paths),
            skipped_count=len(outcome.skipped_paths),
            total_bytes=outcome.total_bytes,
            sample_uploaded_paths=outcome.uploaded_paths[:64],
            sample_skipped_paths=outcome.skipped_paths[:64],
        )
        save_result(uow.connection, envelope, audit_summary, status_code=200, authorization=decision.envelope)
        append_event(
            uow.connection,
            command_id=envelope.command_id,
            project_id=project_id,
            aggregate_kind="repository",
            aggregate_id=source_id,
            aggregate_version=new_project_rev,
            event_type="project.repository_files_uploaded",
            schema_version=REPO_UPLOAD_SCHEMA,
            payload=audit_summary,
        )
        return FileUploadResult(
            uploaded_paths=outcome.uploaded_paths,
            skipped_paths=outcome.skipped_paths,
            total_bytes=outcome.total_bytes,
            commit=outcome.commit,
            source_revision_id=revision_record.source_revision_id,
            source_id=source_id,
        )


def import_repo_from_upload(
    engine,
    actor,
    project_id: str,
    raw_files: Sequence[tuple[str, bytes]],
    *,
    target_dir: str = "",
    extract_archive: bool = False,
    display_name: str | None = None,
    default_branch: str = "refs/heads/main",
    source_prefix: str = "",
    commit_message: str | None = None,
    idempotency_key: str | None = None,
    engineering_registration=None,
) -> FileUploadResult:
    """从上传文件或压缩包初始化新的受管裸仓，并登记 repositories 与首条 source_revisions。"""
    try:
        normalized_branch = normalize_target_branch(default_branch or "main")
        normalized_prefix = workspace_path(source_prefix, allow_root=True)
    except ValueError:
        raise TaskBoundaryError("repository_import_params_invalid", status_code=422) from None

    with UnitOfWork(engine) as uow:
        _authorize_repo_write(uow, actor, project_id, require_manage=True)

    command_id = uuid4().hex
    repository_id = "repo-" + command_id
    source = RegisteredGitSource(
        project_id=project_id,
        source_id=repository_id,
        source_revision=1,
        kind="managed_bare",
        target_branch=normalized_branch,
        source_prefix=normalized_prefix,
        object_format="sha1",
        access_mode="read_write",
    )
    reg = _resolve_registration(engineering_registration)
    requested_bytes = sum(len(data) for _, data in raw_files)
    try:
        with engineering_registry.EngineeringRegistry(reg).admit(requested_bytes, shared=False) as storage:
            outcome = init_bare_from_upload(
                storage.git_root,
                source,
                raw_files,
                target_dir=target_dir,
                extract_archive=extract_archive,
                display_name=display_name,
                commit_message=commit_message,
                author_name=actor.principal.subject_id,
                author_email=f"{actor.principal.subject_id}@cloudhelm.local",
            )
    except (engineering_registry.DevelopmentStorageError, engineering_registry.EngineeringRegistryError):
        raise TaskBoundaryError("git_source_storage_unavailable", status_code=503) from None

    with UnitOfWork(engine) as uow:
        assert_schema_ready(uow.connection)
        resource, decision, action = _authorize_repo_write(uow, actor, project_id, require_manage=True)
        project = uow.connection.execute(
            select(projects).where(projects.c.project_id == project_id).with_for_update()
        ).mappings().one()
        if int(project["revision"]) >= _MAX_REVISION:
            raise TaskBoundaryError("revision_limit_reached", status_code=409)
        key = idempotency_key or f"repo-import-upload-{command_id}"
        intent = CommandIntent(
            request_schema_revision=REPO_IMPORT_UPLOAD_SCHEMA,
            caller=actor.principal,
            scope=resource.scope,
            target=resource.target_scope,
            action=action,
            expected_resource_revision=int(project["revision"]),
        )
        digest_body = _ScopedUploadDigest(
            source_id=repository_id,
            branch=normalized_branch,
            target_dir=target_dir,
            file_count=len(outcome.uploaded_paths),
            total_bytes=outcome.total_bytes,
            content_hash=_upload_content_hash(raw_files),
        )
        envelope = CommandEnvelope(
            **intent.model_dump(),
            command_id=command_id,
            idempotency_key=key,
            request_digest=request_digest(intent, digest_body),
        )
        uow.connection.execute(insert(repositories).values(
            repository_id=repository_id,
            project_id=project_id,
            source_revision=1,
            kind=source.kind,
            repository_url=None,
            credential_id=None,
            target_branch=normalized_branch,
            subdirectory=normalized_prefix,
            latest_source_revision_id=outcome.source_revision_id,
            latest_commit=outcome.commit,
            source_json=source.model_dump(mode="json"),
            source_digest=workspace_metadata_digest(source),
            registered_by_command_id=command_id,
            authorization_decision_id=decision.envelope.decision_id,
        ))
        revision_record = register_source_revision_in_uow(
            uow.connection,
            project_id=project_id,
            repository_id=repository_id,
            branch=normalized_branch,
            commit_sha=outcome.commit,
            subdirectory=normalized_prefix,
            tree_id=outcome.tree_id,
            file_manifest_digest=outcome.file_manifest_digest,
            origin_kind="empty_repo",
            origin_operation_id=None,
            command_id=command_id,
            authorization_decision_id=decision.envelope.decision_id,
        )
        new_project_rev = int(project["revision"]) + 1
        update_project_repository_state_in_uow(
            uow.connection,
            project_id=project_id,
            expected_revision=int(project["revision"]),
            new_revision=new_project_rev,
        )
        uow.invalidate_auth_cache(project_id=project_id)
        audit_summary = _BoundedUploadAuditPayload(
            source_id=repository_id,
            commit=outcome.commit,
            source_revision_id=revision_record.source_revision_id,
            uploaded_count=len(outcome.uploaded_paths),
            skipped_count=len(outcome.skipped_paths),
            total_bytes=outcome.total_bytes,
            sample_uploaded_paths=outcome.uploaded_paths[:64],
            sample_skipped_paths=outcome.skipped_paths[:64],
        )
        save_result(uow.connection, envelope, audit_summary, status_code=201, authorization=decision.envelope)
        append_event(
            uow.connection,
            command_id=command_id,
            project_id=project_id,
            aggregate_kind="repository",
            aggregate_id=repository_id,
            aggregate_version=1,
            event_type="project.repository_files_imported",
            schema_version=REPO_IMPORT_UPLOAD_SCHEMA,
            payload=audit_summary,
        )
        return FileUploadResult(
            uploaded_paths=outcome.uploaded_paths,
            skipped_paths=outcome.skipped_paths,
            total_bytes=outcome.total_bytes,
            commit=outcome.commit,
            source_revision_id=revision_record.source_revision_id,
            source_id=repository_id,
        )
