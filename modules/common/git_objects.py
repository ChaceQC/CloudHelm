"""Registered managed sources and verified raw Git objects, without checkout hooks."""

import hashlib
import logging
import re
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import NamedTuple

import rfc8785

from modules.common.text_safety import safe_context_text
from modules.common.git_process import run_git, validate_bare_metadata
from modules.common.safe_paths import PrivateRoot, directory_at, read_regular
from modules.common.errors import WorkspaceFileError
from packages.contracts.workspaces.git import (
    GitFile,
    MAX_FILES,
    MAX_FILE_BYTES,
    MAX_SOURCE_BYTES,
    RegisteredGitSource,
    SourceTree,
    content_digest,
    git_branch_ref,
    manifest_bytes,
    safe_symlink_target,
    workspace_path,
)

logger = logging.getLogger(__name__)

TREE_LIMIT = 16 * 1024 * 1024
_SYMLINK_LIMIT = 4096
GIT_OPERATION_SECONDS = 60
_SAFE_ATTRIBUTES = frozenset({
    "text", "-text", "!text", "text=auto",
    "binary", "-binary", "!binary",
    "eol=lf", "eol=crlf", "-eol", "!eol",
    "diff", "-diff", "!diff",
    "merge", "-merge", "!merge",
    "export-ignore", "-export-ignore", "!export-ignore",
    "export-subst", "-export-subst", "!export-subst",
})
_SAFE_ATTRIBUTE_PREFIXES = ("eol=", "diff=", "merge=", "linguist-", "-linguist-", "!linguist-")
_COMMIT_IDENTITY_TS_RE = re.compile(rb">\s+(-?\d+)\s+[+-]\d{4}\s*$")
_EMPTY_COMMIT_SUBJECT = "（无提交说明）"
_REVISION_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,159}$")
_REVISION_REF_PREFIX = "refs/cloudhelm/revisions/"


def _revision_ref(source_revision_id: str) -> str:
    if (
        not isinstance(source_revision_id, str)
        or not _REVISION_ID_RE.fullmatch(source_revision_id)
        or ".." in source_revision_id
    ):
        raise WorkspaceFileError("git_revision_id_invalid")
    return _REVISION_REF_PREFIX + source_revision_id


@dataclass(frozen=True, slots=True)
class GitTreeEntry:
    path: str
    mode: str
    blob_id: str


class GitCommitMetadata(NamedTuple):
    sha: str
    subject: str
    authored_at: datetime


def managed_repository_slot(source: RegisteredGitSource) -> str:
    """Trusted importers place a bare here; requests never select host paths."""
    digest = hashlib.sha256(rfc8785.dumps([source.project_id, source.source_id])).hexdigest()
    return "repo-" + digest


def git_object_id(value: str, object_format: str) -> str:
    length = 40 if object_format == "sha1" else 64
    if not isinstance(value, str) or re.fullmatch(rf"[0-9a-f]{{{length}}}", value) is None:
        raise WorkspaceFileError("git_object_format_mismatch")
    return value


def read_git_object(directory: int, kind: str, oid: str, limit: int, deadline: float,
                 *, object_directory: int | None = None) -> bytes:
    _, data = run_git(directory, ("cat-file", kind, oid), limit=limit, deadline=deadline,
                      object_directory=object_directory)
    algorithm = "sha1" if len(oid) == 40 else "sha256"
    digest = hashlib.new(algorithm, f"{kind} {len(data)}\0".encode("ascii") + data).hexdigest()
    if digest != oid:
        raise WorkspaceFileError("git_object_digest_mismatch")
    return data


def _is_safe_gitattribute(attr: str) -> bool:
    if attr in _SAFE_ATTRIBUTES:
        return True
    return any(attr.startswith(prefix) and len(attr) > len(prefix) for prefix in _SAFE_ATTRIBUTE_PREFIXES)


def _validate_symlink_target(repo_path: str, raw_target: bytes) -> str:
    if not raw_target or b"\x00" in raw_target:
        raise WorkspaceFileError("git_entry_type_unsupported")
    try:
        target = raw_target.decode("utf-8")
        return safe_symlink_target(repo_path, target)
    except (UnicodeError, ValueError):
        raise WorkspaceFileError("git_entry_type_unsupported") from None


def _check_symlink(directory: int, repo_path: str, blob_id: str, deadline: float,
                   *, object_directory: int | None = None) -> str:
    try:
        target = read_git_object(directory, "blob", blob_id, _SYMLINK_LIMIT, deadline,
                              object_directory=object_directory)
    except WorkspaceFileError as error:
        if error.code == "git_output_limit_exceeded":
            raise WorkspaceFileError("git_entry_type_unsupported") from None
        raise
    return _validate_symlink_target(repo_path, target)


def _tree_entries(directory: int, oid: str, deadline: float, *, object_directory: int | None = None):
    data = read_git_object(directory, "tree", oid, TREE_LIMIT, deadline, object_directory=object_directory)
    width, offset, seen, entries = len(oid) // 2, 0, set(), []
    while offset < len(data):
        space, end = data.find(b" ", offset), data.find(b"\0", offset)
        if not offset < space < end or end + 1 + width > len(data):
            raise WorkspaceFileError("git_tree_invalid")
        mode = data[offset:space]
        try:
            name = workspace_path(data[space + 1:end].decode("utf-8"))
        except (ValueError, UnicodeError):
            raise WorkspaceFileError("git_path_unsupported") from None
        if "/" in name or name in seen:
            raise WorkspaceFileError("git_tree_invalid")
        if mode not in {b"40000", b"100644", b"100755", b"120000", b"160000"}:
            raise WorkspaceFileError("git_entry_type_unsupported")
        if name.casefold() == ".lfsconfig":
            raise WorkspaceFileError("git_extension_unsupported")
        child = data[end + 1:end + 1 + width].hex()
        entries.append((mode.decode("ascii"), name, child))
        seen.add(name)
        offset = end + 1 + width
    return entries


def check_content(path: str, data: bytes) -> None:
    if data[:200].splitlines()[:1] == [b"version https://git-lfs.github.com/spec/v1"]:
        raise WorkspaceFileError("git_lfs_unsupported")
    if path.split("/")[-1].casefold() != ".gitattributes":
        return
    try:
        for raw in data.decode("utf-8").splitlines():
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            fields = line.split()
            if (len(fields) < 2 or fields[0].startswith("[attr]")
                    or not all(_is_safe_gitattribute(attr) for attr in fields[1:])):
                raise WorkspaceFileError("git_attributes_unsupported")
    except UnicodeError:
        raise WorkspaceFileError("git_attributes_unsupported") from None


def _selected_tree(directory: int, root: str, prefix: str, deadline: float,
                   *, object_directory: int | None = None, read_attributes: bool = True) -> str:
    for part in prefix.split("/") if prefix else ():
        entries = _tree_entries(directory, root, deadline, object_directory=object_directory)
        for mode, name, oid in entries:
            if name == ".gitattributes":
                if mode not in {"100644", "100755"}:
                    raise WorkspaceFileError("git_attributes_unsupported")
                if read_attributes:
                    check_content(name, read_git_object(directory, "blob", oid, MAX_FILE_BYTES, deadline,
                                                     object_directory=object_directory))
        matches = [(mode, oid) for mode, name, oid in entries if name == part]
        if len(matches) != 1 or matches[0][0] != "40000":
            raise WorkspaceFileError("git_source_prefix_unavailable")
        root = matches[0][1]
    return root


def _walk_tree_files(directory: int, tree: str, deadline: float,
                     *, object_directory: int | None = None,
                     max_files: int = MAX_FILES,
                     root_prefix: str = "",
                     gitlinks: dict[str, str] | None = None,
                     symlinks: dict[str, str] | None = None,
                     special_entries: dict[str, GitTreeEntry] | None = None) -> Iterator[GitTreeEntry]:
    pending, files, visited = [(tree, "")], 0, 0
    while pending:
        oid, prefix = pending.pop()
        entries = _tree_entries(directory, oid, deadline, object_directory=object_directory)
        visited += len(entries)
        if visited > max_files * 2:
            raise WorkspaceFileError("git_tree_limit_exceeded")
        for mode, name, child in entries:
            path = f"{prefix}/{name}" if prefix else name
            try:
                workspace_path(path)
            except (ValueError, UnicodeError):
                raise WorkspaceFileError("git_path_unsupported") from None
            if mode == "40000":
                pending.append((child, path))
                continue
            if mode == "120000":
                repo_path = f"{root_prefix}/{path}" if root_prefix else path
                target = _check_symlink(directory, repo_path, child, deadline, object_directory=object_directory)
                if symlinks is not None:
                    symlinks[path] = target
                if special_entries is not None:
                    special_entries[path] = GitTreeEntry(path, mode, child)
                continue
            if mode == "160000":
                if gitlinks is not None:
                    gitlinks[path] = child
                if special_entries is not None:
                    special_entries[path] = GitTreeEntry(path, mode, child)
                logger.debug("Skipping git submodule %s -> %s", path, child)
                continue
            files += 1
            if files > max_files:
                raise WorkspaceFileError("git_source_limit_exceeded")
            yield GitTreeEntry(path, mode, child)


def _collect_files(directory: int, tree: str, deadline: float,
                   *, object_directory: int | None = None,
                   max_files: int = MAX_FILES,
                   max_source_bytes: int = MAX_SOURCE_BYTES,
                   root_prefix: str = "",
                   gitlinks: dict[str, str] | None = None,
                   symlinks: dict[str, str] | None = None) -> tuple[GitFile, ...]:
    files, total = [], 0
    for entry in _walk_tree_files(
        directory, tree, deadline, object_directory=object_directory,
        max_files=max_files, root_prefix=root_prefix, gitlinks=gitlinks, symlinks=symlinks,
    ):
        data = read_git_object(directory, "blob", entry.blob_id, MAX_FILE_BYTES, deadline,
                            object_directory=object_directory)
        check_content(entry.path, data)
        total += len(data)
        if total > max_source_bytes:
            raise WorkspaceFileError("git_source_limit_exceeded")
        files.append(GitFile(path=entry.path, mode=entry.mode, blob_id=entry.blob_id, size_bytes=len(data),
                             content_digest=content_digest(data)))
    return tuple(sorted(files, key=lambda item: item.path.encode("utf-8")))


def commit_tree(directory: int, oid: str, deadline: float, *,
                 expected_parent: str | None = None, object_directory: int | None = None) -> str:
    commit = read_git_object(directory, "commit", oid, 1024 * 1024, deadline,
                          object_directory=object_directory)
    headers = commit.split(b"\n\n", 1)[0].splitlines()
    try:
        if not headers or not headers[0].startswith(b"tree "):
            raise WorkspaceFileError("git_commit_invalid")
        object_format = "sha1" if len(oid) == 40 else "sha256"
        root = git_object_id(headers[0][5:].decode("ascii"), object_format)
        parents = tuple(
            git_object_id(line[7:].decode("ascii"), object_format)
            for line in headers[1:] if line.startswith(b"parent ")
        )
    except UnicodeError:
        raise WorkspaceFileError("git_commit_invalid") from None
    if expected_parent is not None and expected_parent not in parents:
        if object_directory is not None:
            raise WorkspaceFileError("candidate_git_parent_mismatch")
        code, _ = run_git(
            directory, ("merge-base", "--is-ancestor", expected_parent, oid),
            limit=0, deadline=deadline, accepted_codes=(0, 1),
        )
        if code != 0:
            raise WorkspaceFileError("candidate_git_parent_mismatch")
    return root


def read_commit_entries(directory: int, commit: str, prefix: str, deadline: float,
                        *, expected_parent: str | None = None,
                        max_files: int = MAX_FILES) -> dict[str, GitTreeEntry]:
    """Read authenticated commit and tree metadata without opening blobs."""
    root = commit_tree(directory, commit, deadline, expected_parent=expected_parent)
    tree = _selected_tree(directory, root, prefix, deadline, read_attributes=False)
    return {
        entry.path: entry
        for entry in _walk_tree_files(directory, tree, deadline, max_files=max_files, root_prefix=prefix)
    }


def read_commit_special_entries(directory: int, commit: str, prefix: str, deadline: float,
                                *, max_files: int = MAX_FILES) -> dict[str, GitTreeEntry]:
    """Read verified safe symlink (120000) and submodule (160000) tree entries."""
    root = commit_tree(directory, commit, deadline)
    tree = _selected_tree(directory, root, prefix, deadline, read_attributes=False)
    specials: dict[str, GitTreeEntry] = {}
    for _ in _walk_tree_files(
        directory, tree, deadline, max_files=max_files, root_prefix=prefix, special_entries=specials,
    ):
        pass
    return specials


def read_commit_files(directory: int, base_commit: str, prefix: str, deadline: float,
                      *, object_directory: int | None = None,
                      max_files: int = MAX_FILES,
                      max_source_bytes: int = MAX_SOURCE_BYTES,
                      gitlinks: dict[str, str] | None = None,
                      symlinks: dict[str, str] | None = None) -> tuple[str, tuple[GitFile, ...]]:
    """Read only verified raw objects, optionally from a trusted seed object fd."""
    root = commit_tree(directory, base_commit, deadline, object_directory=object_directory)
    tree = _selected_tree(directory, root, prefix, deadline, object_directory=object_directory)
    return tree, _collect_files(
        directory, tree, deadline, object_directory=object_directory,
        max_files=max_files, max_source_bytes=max_source_bytes, root_prefix=prefix,
        gitlinks=gitlinks, symlinks=symlinks,
    )


def _read_exact_ref(directory: int, ref: str, object_format: str, deadline: float) -> str | None:
    code, raw = run_git(
        directory,
        ("rev-parse", "--verify", "--quiet", "--end-of-options", ref + "^{commit}"),
        limit=80, deadline=deadline, accepted_codes=(0, 1),
    )
    if code == 1:
        return None
    try:
        return git_object_id(raw.decode("ascii").strip(), object_format)
    except UnicodeError:
        raise WorkspaceFileError("git_revision_ref_mismatch") from None


def inspect_source_tree(
    directory: int,
    source: RegisteredGitSource,
    base_commit: str,
    deadline: float,
    *,
    require_branch_ancestor: bool = True,
    expected_revision_ref: str | None = None,
) -> SourceTree:
    if expected_revision_ref is not None:
        pinned = _read_exact_ref(directory, expected_revision_ref, source.object_format, deadline)
        if pinned != base_commit:
            raise WorkspaceFileError("git_revision_ref_mismatch")
    if require_branch_ancestor:
        code, _ = run_git(directory, ("symbolic-ref", "--quiet", source.target_branch),
                          limit=256, deadline=deadline, accepted_codes=(0, 1))
        if code == 0:
            raise WorkspaceFileError("git_target_branch_symbolic")
        _, target = run_git(directory, ("rev-parse", "--verify", "--end-of-options",
                                       source.target_branch + "^{commit}"), limit=80, deadline=deadline)
        try:
            tip = git_object_id(target.decode("ascii").strip(), source.object_format)
        except UnicodeError:
            raise WorkspaceFileError("git_target_branch_unavailable") from None
        code, _ = run_git(directory, ("merge-base", "--is-ancestor", base_commit, tip),
                          limit=0, deadline=deadline, accepted_codes=(0, 1))
        if code != 0:
            raise WorkspaceFileError("git_commit_outside_target")
    gitlinks: dict[str, str] = {}
    symlinks: dict[str, str] = {}
    tree, files = read_commit_files(
        directory, base_commit, source.source_prefix, deadline,
        gitlinks=gitlinks, symlinks=symlinks,
    )
    try:
        return SourceTree(source=source, commit=base_commit, tree_id=tree, files=files,
                          manifest_digest=content_digest(manifest_bytes(files)),
                          submodules=gitlinks, symlinks=symlinks)
    except ValueError:
        raise WorkspaceFileError("git_source_paths_unsupported") from None


def _parse_identity_timestamp(line: bytes) -> datetime | None:
    match = _COMMIT_IDENTITY_TS_RE.search(line)
    if match is None:
        return None
    try:
        return datetime.fromtimestamp(int(match.group(1)), tz=UTC)
    except (ValueError, OverflowError, OSError):
        return None


def _sanitize_commit_subject(body_bytes: bytes) -> str:
    body = body_bytes.decode("utf-8", errors="replace")
    first_line = ""
    for line in body.splitlines():
        if line.strip():
            first_line = line
            break
    if not first_line:
        return _EMPTY_COMMIT_SUBJECT
    without_ctrl = "".join(
        " " if ch == "\t" else ch
        for ch in first_line
        if ch == "\t" or (ord(ch) >= 32 and not (127 <= ord(ch) <= 159))
    )
    cleaned = safe_context_text(without_ctrl).strip()
    if not cleaned:
        return _EMPTY_COMMIT_SUBJECT
    return cleaned if len(cleaned) <= 200 else cleaned[:199] + "…"


def _parse_commit_metadata(oid: str, raw: bytes) -> GitCommitMetadata | None:
    header_bytes, _, body_bytes = raw.partition(b"\n\n")
    author_at: datetime | None = None
    committer_at: datetime | None = None
    for line in header_bytes.splitlines():
        if line.startswith(b"author ") and author_at is None:
            author_at = _parse_identity_timestamp(line)
        elif line.startswith(b"committer ") and committer_at is None:
            committer_at = _parse_identity_timestamp(line)
    authored_at = author_at or committer_at
    if authored_at is None:
        return None
    return GitCommitMetadata(
        sha=oid,
        subject=_sanitize_commit_subject(body_bytes),
        authored_at=authored_at,
    )


def _resolve_commit_oid(
    directory: int, source: RegisteredGitSource, commit: str | None, deadline: float,
) -> str:
    if commit is not None:
        if commit.startswith("refs/heads/"):
            git_branch_ref(commit)
            _, target = run_git(
                directory,
                ("rev-parse", "--verify", "--end-of-options", commit + "^{commit}"),
                limit=80, deadline=deadline,
            )
            return git_object_id(target.decode("ascii").strip(), source.object_format)
        return git_object_id(commit, source.object_format)
    try:
        _, target = run_git(
            directory,
            ("rev-parse", "--verify", "--end-of-options", source.target_branch + "^{commit}"),
            limit=80, deadline=deadline,
        )
        return git_object_id(target.decode("ascii").strip(), source.object_format)
    except (WorkspaceFileError, UnicodeError):
        pass
    head_raw = read_regular(directory, "HEAD", 256).decode("ascii").strip()
    if head_raw.startswith("ref: "):
        head_ref = head_raw[5:].strip()
        git_branch_ref(head_ref)
        _, target = run_git(
            directory,
            ("rev-parse", "--verify", "--end-of-options", head_ref + "^{commit}"),
            limit=80, deadline=deadline,
        )
        return git_object_id(target.decode("ascii").strip(), source.object_format)
    return git_object_id(head_raw, source.object_format)


class GitObjectStore:
    """从 Hub 登记记录恢复的托管裸仓对象存储，支持单项目多源。"""

    def __init__(self, repository_root):
        self._root = PrivateRoot(repository_root)
        self._sources: dict[tuple[str, str, int], RegisteredGitSource] = {}

    def register_source(self, source: RegisteredGitSource) -> RegisteredGitSource:
        if type(source) is not RegisteredGitSource:
            raise WorkspaceFileError("git_source_invalid")
        try:
            source = RegisteredGitSource.model_validate(source.model_dump())
        except ValueError:
            raise WorkspaceFileError("git_source_invalid") from None
        if source.kind != "managed_bare":
            raise WorkspaceFileError("git_external_source_unsupported")
        key = (source.project_id, source.source_id, source.source_revision)
        with self._root.exclusive() as root:
            existing = self._sources.get(key)
            if existing is not None and existing != source:
                raise WorkspaceFileError("git_source_already_registered")
            with directory_at(root, managed_repository_slot(source)) as directory:
                validate_bare_metadata(directory, source.object_format)
            self._sources[key] = source
        return source

    def resolve_source(
        self, project_id: str, source_id: str, source_revision: int | None = None,
    ) -> RegisteredGitSource:
        if source_revision is not None:
            source = self._sources.get((project_id, source_id, source_revision))
            if source is None:
                raise WorkspaceFileError("git_source_not_current")
            return source
        matches = [
            item for (pid, sid, _), item in self._sources.items()
            if pid == project_id and sid == source_id
        ]
        if not matches:
            raise WorkspaceFileError("git_source_not_current")
        matches.sort(key=lambda item: item.source_revision)
        return matches[-1]

    @contextmanager
    def open_commit(
        self,
        source: RegisteredGitSource,
        base_commit: str,
        *,
        require_branch_ancestor: bool = True,
        revision_ref: str | None = None,
    ):
        if type(source) is not RegisteredGitSource:
            raise WorkspaceFileError("git_source_invalid")
        registered = self.resolve_source(source.project_id, source.source_id, source.source_revision)
        if source != registered:
            raise WorkspaceFileError("git_source_binding_mismatch")
        git_object_id(base_commit, source.object_format)
        with self._root.exclusive() as root:
            with directory_at(root, managed_repository_slot(source)) as directory:
                validate_bare_metadata(directory, source.object_format)
                deadline = time.monotonic() + GIT_OPERATION_SECONDS
                tree = inspect_source_tree(
                    directory, source, base_commit, deadline,
                    require_branch_ancestor=require_branch_ancestor,
                    expected_revision_ref=revision_ref,
                )
                allowed = {item.path: item for item in tree.files}
                active = [True]

                def read_file(entry: GitFile) -> bytes:
                    if not active[0] or allowed.get(entry.path) != entry:
                        raise WorkspaceFileError("git_file_scope_mismatch")
                    data = read_git_object(directory, "blob", entry.blob_id, MAX_FILE_BYTES, deadline)
                    if len(data) != entry.size_bytes or content_digest(data) != entry.content_digest:
                        raise WorkspaceFileError("git_file_digest_mismatch")
                    return data

                try:
                    yield tree, read_file
                finally:
                    active[0] = False

    def inspect_commit(
        self,
        source: RegisteredGitSource,
        base_commit: str,
        *,
        require_branch_ancestor: bool = True,
        revision_ref: str | None = None,
    ) -> SourceTree:
        with self.open_commit(
            source, base_commit,
            require_branch_ancestor=require_branch_ancestor,
            revision_ref=revision_ref,
        ) as (tree, _):
            return tree

    def retain_revision_ref(
        self,
        source: RegisteredGitSource,
        source_revision_id: str,
        commit_sha: str,
    ) -> str:
        """在托管裸仓中写入私有保活引用，确保远端分支前进或强推后旧版本对象仍可读。"""
        if type(source) is not RegisteredGitSource:
            raise WorkspaceFileError("git_source_invalid")
        registered = self.resolve_source(source.project_id, source.source_id, source.source_revision)
        if source != registered:
            raise WorkspaceFileError("git_source_binding_mismatch")
        ref = _revision_ref(source_revision_id)
        oid = git_object_id(commit_sha, source.object_format)
        with self._root.exclusive() as root:
            with directory_at(root, managed_repository_slot(source)) as directory:
                validate_bare_metadata(directory, source.object_format)
                deadline = time.monotonic() + GIT_OPERATION_SECONDS
                # 先校验提交对象真实存在且摘要完整，再写入保活引用。
                read_git_object(directory, "commit", oid, 1024 * 1024, deadline)
                existing = _read_exact_ref(directory, ref, source.object_format, deadline)
                if existing is not None:
                    if existing != oid:
                        raise WorkspaceFileError("git_revision_ref_conflict")
                    return ref
                run_git(
                    directory,
                    ("update-ref", "--no-deref", ref, oid, "0" * len(oid)),
                    limit=128, deadline=deadline,
                )
        return ref

    @contextmanager
    def open_revision(
        self,
        source: RegisteredGitSource,
        source_revision_id: str,
        commit_sha: str,
    ):
        """按已登记的只读源码版本读取文件，不依赖目标分支当前祖先关系。"""
        ref = _revision_ref(source_revision_id)
        with self.open_commit(
            source, commit_sha,
            require_branch_ancestor=False,
            revision_ref=ref,
        ) as opened:
            yield opened

    def inspect_revision(
        self,
        source: RegisteredGitSource,
        source_revision_id: str,
        commit_sha: str,
    ) -> SourceTree:
        with self.open_revision(source, source_revision_id, commit_sha) as (tree, _):
            return tree

    def has_revision_ref(
        self,
        source: RegisteredGitSource,
        source_revision_id: str,
        commit_sha: str,
    ) -> bool:
        """检查裸仓中是否已写入指向指定提交的保活引用。"""
        try:
            ref = _revision_ref(source_revision_id)
            oid = git_object_id(commit_sha, source.object_format)
            registered = self.resolve_source(source.project_id, source.source_id, source.source_revision)
            if source != registered:
                return False
            with self._root.exclusive() as root:
                with directory_at(root, managed_repository_slot(source)) as directory:
                    validate_bare_metadata(directory, source.object_format)
                    return _read_exact_ref(
                        directory, ref, source.object_format, time.monotonic() + GIT_OPERATION_SECONDS,
                    ) == oid
        except (OSError, WorkspaceFileError):
            return False

    def read_commit_metadata(
        self, source: RegisteredGitSource, commit: str | None = None,
    ) -> GitCommitMetadata | None:
        """只读解析分支顶端或指定提交的元数据；裸仓缺失或读取失败时返回 None。"""
        if not isinstance(source, RegisteredGitSource) or source.kind != "managed_bare":
            return None
        existing = self._sources.get((source.project_id, source.source_id, source.source_revision))
        if existing is not None and existing != source:
            return None
        try:
            with self._root.exclusive() as root:
                with directory_at(root, managed_repository_slot(source)) as directory:
                    validate_bare_metadata(directory, source.object_format)
                    deadline = time.monotonic() + GIT_OPERATION_SECONDS
                    oid = _resolve_commit_oid(directory, source, commit, deadline)
                    raw = read_git_object(directory, "commit", oid, 1024 * 1024, deadline)
                    return _parse_commit_metadata(oid, raw)
        except (OSError, ValueError, WorkspaceFileError):
            return None

    @contextmanager
    def candidate_repository(
        self,
        source: RegisteredGitSource,
        base_commit: str,
        *,
        source_revision_id: str | None = None,
    ):
        """Trusted candidate publisher only; target refs remain owned by integration.

        The caller already holds the workspace writer lock. This second lock
        protects service metadata while immutable objects and private candidate
        refs are published; no arbitrary Git command is exposed to a request.
        """
        if type(source) is not RegisteredGitSource:
            raise WorkspaceFileError("candidate_source_unsupported")
        registered = self.resolve_source(source.project_id, source.source_id, source.source_revision)
        if registered != source:
            raise WorkspaceFileError("candidate_source_unsupported")
        oid = git_object_id(base_commit, source.object_format)
        with self._root.exclusive() as root:
            with directory_at(root, managed_repository_slot(source)) as directory:
                validate_bare_metadata(directory, source.object_format)
                deadline = time.monotonic() + GIT_OPERATION_SECONDS
                pinned_ref = None
                require_ancestor = True
                if source_revision_id is not None:
                    candidate_ref = _revision_ref(source_revision_id)
                    if _read_exact_ref(directory, candidate_ref, source.object_format, deadline) == oid:
                        pinned_ref = candidate_ref
                        require_ancestor = False
                tree = inspect_source_tree(
                    directory, source, base_commit, deadline,
                    require_branch_ancestor=require_ancestor,
                    expected_revision_ref=pinned_ref,
                )
                yield directory, tree

    @contextmanager
    def integration_repository(self, source: RegisteredGitSource):
        """Open current registered metadata for the trusted integration service."""
        if type(source) is not RegisteredGitSource:
            raise WorkspaceFileError("git_source_invalid")
        registered = self.resolve_source(source.project_id, source.source_id, source.source_revision)
        if registered != source:
            raise WorkspaceFileError("git_source_binding_mismatch")
        with self._root.exclusive() as root:
            with directory_at(root, managed_repository_slot(source)) as directory:
                validate_bare_metadata(directory, source.object_format)
                yield directory

    def close(self) -> None:
        self._root.close()
