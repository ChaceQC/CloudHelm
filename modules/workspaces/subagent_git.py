"""写代码子 Agent 的物理隔离工作区同步、分支管理与 Git 三方合并引擎。"""

from __future__ import annotations

import os
import re
import stat
import subprocess
import tempfile
import time
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Literal
from uuid import uuid4

from modules.common.errors import WorkspaceFileError
from modules.common.git_objects import (
    GitObjectStore, check_content, commit_tree, git_object_id, read_git_object,
)
from modules.common.git_process import run_git
from modules.common.git_store import write_git_object, write_tree
from modules.common.safe_paths import (
    PrivateRoot, check_trusted_stat, directory_at, exists_at, read_regular, write_new_file,
)
from modules.common.text_safety import safe_context_text, secret_context_path
from modules.workspaces.candidate_git import _preserved_special_entries, replace_subtree
from modules.workspaces.workfiles import _read_receipt, _storage_id
from modules.workspaces.workspace_views import file_parent, observe
from packages.contracts.agent.subagents import SubagentConflictFile
from packages.contracts.workspaces.git import (
    GitFile, MAX_FILE_BYTES, RegisteredGitSource, WorkspaceFile, WorkspaceReadSpec,
    content_digest, git_branch_ref,
)

_SUBAGENT_BRANCH_RE = re.compile(r"^cloudhelm/subagent/[A-Za-z0-9._-]{1,64}$")
_GIT_SECONDS = 60
_COMMIT_LIMIT = 1024 * 1024
_MAX_CHANGED_FILES = 256
_MAX_CONFLICT_EXCERPT_CHARS = 4000
_MERGE_FILE_TIMEOUT_SECONDS = 15
_MERGE_FILE_ENV = {
    "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8",
    "HOME": "/nonexistent", "XDG_CONFIG_HOME": "/nonexistent",
    "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_SYSTEM": "/dev/null",
    "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_TERMINAL_PROMPT": "0",
}


@dataclass(frozen=True, slots=True)
class SubagentWorkspacePrepared:
    branch_name: str
    base_commit: str
    manifest_digest: str


@dataclass(frozen=True, slots=True)
class MergeFileOp:
    action: Literal["write", "delete"]
    path: str
    content: bytes | None = None
    mode: Literal["100644", "100755"] | None = None
    expected_file: WorkspaceFile | None = None


@dataclass(frozen=True, slots=True)
class ThreeWayMergePlan:
    child_head_commit: str
    parent_manifest_digest: str
    changed_files: tuple[str, ...]
    operations: tuple[MergeFileOp, ...]
    conflicts: tuple[SubagentConflictFile, ...]


@dataclass(frozen=True, slots=True)
class _MergeCandidate:
    path: str
    base_entry: GitFile | None
    ours_entry: WorkspaceFile | None
    theirs_entry: WorkspaceFile | None
    direct: bool
    base_bytes: bytes | None = None
    ours_bytes: bytes | None = None
    theirs_bytes: bytes | None = None


def normalize_subagent_branch(branch_name: str) -> str:
    """校验子 Agent 分支名，返回完整分支引用名 refs/heads/<branch_name>。"""
    if not isinstance(branch_name, str) or not _SUBAGENT_BRANCH_RE.fullmatch(branch_name) or ".." in branch_name:
        raise WorkspaceFileError("subagent_branch_invalid")
    try:
        return git_branch_ref("refs/heads/" + branch_name)
    except ValueError:
        raise WorkspaceFileError("subagent_branch_invalid") from None


@contextmanager
def _open_workspace_root(workspace_root):
    root = PrivateRoot(workspace_root)
    try:
        yield root
    finally:
        root.close()


@contextmanager
def _open_workspace_files(root: int, spec: WorkspaceReadSpec):
    initial = _read_receipt(root, _storage_id(spec.binding))
    excluded = {"workspace_revision", "write_generation"}
    if (initial.operation_id != spec.materialization_operation_id
            or initial.binding.model_dump(exclude=excluded) != spec.binding.model_dump(exclude=excluded)):
        raise WorkspaceFileError("workspace_binding_mismatch")
    if spec.binding.workspace_revision < initial.binding.workspace_revision:
        raise WorkspaceFileError("workspace_revision_stale")
    if spec.binding.write_generation < initial.binding.write_generation:
        raise WorkspaceFileError("workspace_generation_stale")
    with directory_at(root, initial.storage_id) as stored:
        with directory_at(stored, "files") as files:
            yield files


def _atomic_replace_file(
    parent_fd: int, leaf: str, data: bytes, *, executable: bool = False,
    prefix: str = "tmp-", error_code: str = "storage_write_failed",
) -> None:
    if exists_at(parent_fd, leaf):
        info = os.stat(leaf, dir_fd=parent_fd, follow_symlinks=False)
        check_trusted_stat(info, directory=False, device=os.fstat(parent_fd).st_dev)
    staged = f"{prefix}{uuid4().hex}"
    write_new_file(parent_fd, staged, data, executable=executable)
    try:
        os.replace(staged, leaf, src_dir_fd=parent_fd, dst_dir_fd=parent_fd)
        os.fsync(parent_fd)
    except OSError:
        try:
            os.unlink(staged, dir_fd=parent_fd)
        except OSError:
            pass
        raise WorkspaceFileError(error_code) from None


def _update_subagent_ref(directory: int, full_ref: str, oid: str, deadline: float) -> None:
    try:
        run_git(directory, ("update-ref", "--no-deref", full_ref, oid), limit=128, deadline=deadline)
    except WorkspaceFileError as error:
        if error.code != "git_operation_unsupported":
            raise
        parent, leaf = full_ref.rsplit("/", 1)
        with directory_at(directory, parent, create=True) as refs:
            _atomic_replace_file(
                refs, leaf, (oid + "\n").encode("ascii"),
                prefix="tmp-ref-", error_code="git_ref_update_failed",
            )


def create_subagent_branch_ref(
    git: GitObjectStore, source: RegisteredGitSource, *, branch_name: str, target_commit: str,
) -> str:
    """校验提交对象存在于托管裸仓，并创建或更新子 Agent 分支引用。"""
    full_ref = normalize_subagent_branch(branch_name)
    oid = git_object_id(target_commit, source.object_format)
    with git.integration_repository(source) as directory:
        deadline = time.monotonic() + _GIT_SECONDS
        read_git_object(directory, "commit", oid, _COMMIT_LIMIT, deadline)
        _update_subagent_ref(directory, full_ref, oid, deadline)
    return oid


def _sanitize_label(label: str) -> str:
    cleaned = "".join(ch for ch in (label or "") if ord(ch) >= 32 and ord(ch) != 127).strip()
    return cleaned[:160] or "snapshot"


def _read_verified_file(files_fd: int, entry: WorkspaceFile) -> bytes:
    data = read_regular(files_fd, entry.path, entry.size_bytes)
    if len(data) != entry.size_bytes or content_digest(data) != entry.content_digest:
        raise WorkspaceFileError("workspace_file_changed")
    return data


def snapshot_workspace_to_branch(
    workspace_root, git: GitObjectStore, source: RegisteredGitSource, spec: WorkspaceReadSpec,
    *, branch_name: str, parent_commit: str, label: str,
) -> tuple[str, str]:
    """将工作区当前文件树写入裸仓提交并更新分支引用，返回 (commit_sha, manifest_digest)。"""
    full_ref = normalize_subagent_branch(branch_name)
    parent_oid = git_object_id(parent_commit, source.object_format)
    with _open_workspace_root(workspace_root) as ws_root, ws_root.shared() as root:
        with _open_workspace_files(root, spec) as files:
            observed = observe(files)
            with git.integration_repository(source) as directory:
                deadline = time.monotonic() + _GIT_SECONDS
                parent_tree = commit_tree(directory, parent_oid, deadline)
                entries: list[GitFile] = []
                for entry in observed.manifest.files:
                    data = _read_verified_file(files, entry)
                    check_content(entry.path, data)
                    if entry.path.split("/")[-1].casefold() == ".lfsconfig":
                        raise WorkspaceFileError("git_extension_unsupported")
                    blob_id = write_git_object(directory, "blob", data, source.object_format)
                    entries.append(GitFile(**entry.model_dump(), blob_id=blob_id))
                preserved = _preserved_special_entries(
                    directory, parent_oid, source.source_prefix, observed.manifest.files, deadline,
                )
                subtree_id = write_tree(directory, [*entries, *preserved.values()], source.object_format)
                tree_id = (
                    replace_subtree(
                        directory, parent_tree, source.source_prefix, subtree_id,
                        source.object_format, deadline, write=True,
                    )
                    if source.source_prefix else subtree_id
                )
                if tree_id == parent_tree:
                    commit_sha = parent_oid
                else:
                    ts = int(time.time())
                    commit_raw = (
                        f"tree {tree_id}\nparent {parent_oid}\n"
                        f"author CloudHelm subagent <subagent@cloudhelm.invalid> {ts} +0000\n"
                        f"committer CloudHelm subagent <subagent@cloudhelm.invalid> {ts} +0000\n\n"
                        f"CloudHelm subagent snapshot: {_sanitize_label(label)}\n"
                    ).encode("utf-8")
                    commit_sha = write_git_object(directory, "commit", commit_raw, source.object_format)
                _update_subagent_ref(directory, full_ref, commit_sha, deadline)
            return commit_sha, observed.digest


def _prune_empty_dirs(parent_fd: int, device: int, *, depth: int = 0) -> None:
    if depth >= 32:
        return
    removed = False
    for name in sorted(os.listdir(parent_fd)):
        info = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
        if not stat.S_ISDIR(info.st_mode):
            continue
        check_trusted_stat(info, directory=True, device=device)
        with directory_at(parent_fd, name) as child:
            _prune_empty_dirs(child, device, depth=depth + 1)
            is_empty = not os.listdir(child)
        if is_empty:
            os.rmdir(name, dir_fd=parent_fd)
            removed = True
    if removed:
        os.fsync(parent_fd)


def seed_subagent_workspace_from_parent(
    workspace_root, parent_spec: WorkspaceReadSpec, child_spec: WorkspaceReadSpec,
) -> str:
    """将主工作区当前文件同步到子工作区，保持子工作区初始收据和清单文件不变。"""
    if _storage_id(parent_spec.binding) == _storage_id(child_spec.binding):
        raise WorkspaceFileError("subagent_workspace_conflict")
    with _open_workspace_root(workspace_root) as ws_root, ws_root.exclusive() as root:
        with _open_workspace_files(root, parent_spec) as parent_files:
            with _open_workspace_files(root, child_spec) as child_files:
                parent_obs, child_obs = observe(parent_files), observe(child_files)
                parent_map = {entry.path: entry for entry in parent_obs.manifest.files}
                child_map = {entry.path: entry for entry in child_obs.manifest.files}
                try:
                    for path in sorted(child_map.keys() - parent_map.keys(), key=lambda p: p.encode("utf-8")):
                        with file_parent(child_files, path) as (parent_fd, leaf):
                            info = os.stat(leaf, dir_fd=parent_fd, follow_symlinks=False)
                            check_trusted_stat(info, directory=False, device=os.fstat(parent_fd).st_dev)
                            os.unlink(leaf, dir_fd=parent_fd)
                            os.fsync(parent_fd)
                    _prune_empty_dirs(child_files, os.fstat(child_files).st_dev)
                    for path, entry in sorted(parent_map.items(), key=lambda kv: kv[0].encode("utf-8")):
                        existing = child_map.get(path)
                        if existing == entry:
                            continue
                        data = _read_verified_file(parent_files, entry)
                        with file_parent(child_files, entry.path, create=True) as (dest_fd, leaf):
                            if existing is None:
                                if exists_at(dest_fd, leaf):
                                    raise WorkspaceFileError("workspace_path_conflict")
                                write_new_file(dest_fd, leaf, data, executable=entry.mode == "100755")
                            else:
                                _atomic_replace_file(
                                    dest_fd, leaf, data, executable=entry.mode == "100755", prefix="tmp-seed-",
                                )
                except OSError:
                    raise WorkspaceFileError("storage_write_failed") from None
                updated = observe(child_files)
                if updated.digest != parent_obs.digest:
                    raise WorkspaceFileError("workspace_seed_mismatch")
                return updated.digest


def _file_signature(entry: WorkspaceFile | None) -> tuple[str, int, str] | None:
    return None if entry is None else (entry.mode, entry.size_bytes, entry.content_digest)


def diff_workspace_against_commit(
    workspace_root, git: GitObjectStore, source: RegisteredGitSource,
    child_spec: WorkspaceReadSpec, base_commit: str,
) -> tuple[str, ...]:
    """返回子工作区相对基准提交新增、修改或删除的路径（已过滤敏感路径，最多 256 条）。"""
    base_oid = git_object_id(base_commit, source.object_format)
    with _open_workspace_root(workspace_root) as ws_root, ws_root.shared() as root:
        with _open_workspace_files(root, child_spec) as files:
            observed = observe(files)
        base_tree = git.inspect_commit(source, base_oid, require_branch_ancestor=False)
    base_map = {entry.path: entry for entry in base_tree.files}
    current_map = {entry.path: entry for entry in observed.manifest.files}
    changed = [
        path for path in sorted(base_map.keys() | current_map.keys(), key=lambda p: p.encode("utf-8"))
        if not secret_context_path(path)
        and _file_signature(base_map.get(path)) != _file_signature(current_map.get(path))
    ]
    return tuple(changed[:_MAX_CHANGED_FILES])


def _is_utf8_text(data: bytes) -> bool:
    if b"\x00" in data:
        return False
    try:
        data.decode("utf-8")
        return True
    except UnicodeDecodeError:
        return False


def _truncate_text(text: str, max_chars: int) -> str:
    if len(text) <= max_chars:
        return text
    suffix = "\n...[已截断]"
    return text[: max(0, max_chars - len(suffix))] + suffix


def _extract_conflict_excerpt(path: str, merged_bytes: bytes) -> str:
    if secret_context_path(path):
        return "敏感路径文件发生合并冲突，已省略内容片段。"
    safe_text = safe_context_text(merged_bytes.decode("utf-8", errors="replace"))
    if len(safe_text) <= _MAX_CONFLICT_EXCERPT_CHARS:
        return safe_text
    lines = safe_text.splitlines(keepends=True)
    spans: list[tuple[int, int]] = []
    block_start: int | None = None
    for idx, line in enumerate(lines):
        if line.startswith("<<<<<<<") and block_start is None:
            block_start = idx
        elif line.startswith(">>>>>>>") and block_start is not None:
            spans.append((max(0, block_start - 3), min(len(lines), idx + 4)))
            block_start = None
    if block_start is not None:
        spans.append((max(0, block_start - 3), len(lines)))
    if not spans:
        return _truncate_text(safe_text, _MAX_CONFLICT_EXCERPT_CHARS)
    merged: list[tuple[int, int]] = []
    for start, end in spans:
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return _truncate_text("\n...\n".join("".join(lines[s:e]) for s, e in merged), _MAX_CONFLICT_EXCERPT_CHARS)


def _run_git_merge_file(ours_data: bytes, base_data: bytes, theirs_data: bytes, child_branch: str) -> tuple[int, bytes]:
    with tempfile.TemporaryDirectory(prefix="cloudhelm-merge-") as tmp_dir:
        paths = [os.path.join(tmp_dir, name) for name in ("ours", "base", "theirs")]
        for file_path, payload in zip(paths, (ours_data, base_data, theirs_data)):
            with open(file_path, "wb") as handle:
                handle.write(payload)
        try:
            proc = subprocess.run(
                ["git", "merge-file", "-p", "-L", "parent", "-L", "base", "-L", child_branch, *paths],
                capture_output=True, timeout=_MERGE_FILE_TIMEOUT_SECONDS, env=_MERGE_FILE_ENV,
            )
        except subprocess.TimeoutExpired:
            raise WorkspaceFileError("git_merge_file_timeout") from None
        except OSError:
            raise WorkspaceFileError("git_unavailable") from None
    if proc.returncode < 0 or (proc.returncode >= 128 and not proc.stdout):
        raise WorkspaceFileError("git_merge_file_failed")
    if len(proc.stdout) > MAX_FILE_BYTES:
        raise WorkspaceFileError("workspace_file_too_large")
    return proc.returncode, proc.stdout


def _collect_merge_candidates(
    workspace_root, git: GitObjectStore, source: RegisteredGitSource, *,
    base_oid: str, parent_spec: WorkspaceReadSpec, child_spec: WorkspaceReadSpec, expected_child_digest: str,
) -> tuple[str, dict[str, WorkspaceFile], list[_MergeCandidate]]:
    with _open_workspace_root(workspace_root) as ws_root, ws_root.shared() as root:
        with _open_workspace_files(root, parent_spec) as parent_files:
            with _open_workspace_files(root, child_spec) as child_files:
                parent_obs, child_obs = observe(parent_files), observe(child_files)
                if child_obs.digest != expected_child_digest:
                    raise WorkspaceFileError("workspace_tree_changed")
                ours_map = {e.path: e for e in parent_obs.manifest.files}
                theirs_map = {e.path: e for e in child_obs.manifest.files}
                candidates: list[_MergeCandidate] = []
                with git.open_commit(source, base_oid, require_branch_ancestor=False) as (base_tree, read_base):
                    base_map = {e.path: e for e in base_tree.files}
                    for path in sorted(base_map.keys() | theirs_map.keys(), key=lambda p: p.encode("utf-8")):
                        base_e, ours_e, theirs_e = base_map.get(path), ours_map.get(path), theirs_map.get(path)
                        if (_file_signature(theirs_e) == _file_signature(base_e)
                                or _file_signature(ours_e) == _file_signature(theirs_e)):
                            continue
                        if _file_signature(ours_e) == _file_signature(base_e):
                            candidates.append(_MergeCandidate(
                                path, base_e, ours_e, theirs_e, direct=True,
                                theirs_bytes=_read_verified_file(child_files, theirs_e) if theirs_e else None,
                            ))
                        else:
                            candidates.append(_MergeCandidate(
                                path, base_e, ours_e, theirs_e, direct=False,
                                base_bytes=read_base(base_e) if base_e else None,
                                ours_bytes=_read_verified_file(parent_files, ours_e) if ours_e else None,
                                theirs_bytes=_read_verified_file(child_files, theirs_e) if theirs_e else None,
                            ))
                return parent_obs.digest, ours_map, candidates


def _resolve_candidate(item: _MergeCandidate, child_branch: str) -> tuple[MergeFileOp | None, SubagentConflictFile | None]:
    if item.direct:
        if item.theirs_entry is not None:
            return MergeFileOp("write", item.path, item.theirs_bytes, item.theirs_entry.mode, item.ours_entry), None
        return MergeFileOp("delete", item.path, expected_file=item.ours_entry), None
    if item.ours_bytes is None or item.ours_entry is None:
        return None, SubagentConflictFile(path=item.path, excerpt="主工作区已删除该文件，但子工作区仍对其进行了修改。")
    if item.theirs_bytes is None or item.theirs_entry is None:
        return None, SubagentConflictFile(path=item.path, excerpt="子工作区已删除该文件，但主工作区对其进行了修改。")
    base_bytes = item.base_bytes if item.base_bytes is not None else b""
    if not (_is_utf8_text(item.ours_bytes) and _is_utf8_text(item.theirs_bytes) and _is_utf8_text(base_bytes)):
        return None, SubagentConflictFile(path=item.path, excerpt="二进制文件在主工作区和子工作区均发生改动，无法自动文本合并。")
    returncode, merged_bytes = _run_git_merge_file(item.ours_bytes, base_bytes, item.theirs_bytes, child_branch)
    if returncode > 0:
        return None, SubagentConflictFile(path=item.path, excerpt=_extract_conflict_excerpt(item.path, merged_bytes))
    check_content(item.path, merged_bytes)
    merged_mode = (
        item.theirs_entry.mode
        if (item.base_entry is not None and item.ours_entry.mode == item.base_entry.mode
            and item.theirs_entry.mode != item.base_entry.mode)
        else item.ours_entry.mode
    )
    if merged_bytes == item.ours_bytes and merged_mode == item.ours_entry.mode:
        return None, None
    return MergeFileOp("write", item.path, merged_bytes, merged_mode, item.ours_entry), None


def _path_collision_conflicts(ours_map: dict[str, WorkspaceFile], operations: list[MergeFileOp]) -> list[SubagentConflictFile]:
    deleted = {op.path for op in operations if op.action == "delete"}
    existing_cf = {path.casefold(): path for path in ours_map if path not in deleted}
    existing_dirs = {
        "/".join(path_cf.split("/")[:idx])
        for path_cf in existing_cf for idx in range(1, len(path_cf.split("/")))
    }
    conflicts: list[SubagentConflictFile] = []
    for op in operations:
        if op.action != "write" or op.expected_file is not None:
            continue
        path_cf = op.path.casefold()
        parts = path_cf.split("/")
        parents = {"/".join(parts[:idx]) for idx in range(1, len(parts))}
        same_cf = existing_cf.get(path_cf)
        if (same_cf is not None and same_cf != op.path) or path_cf in existing_dirs or parents.intersection(existing_cf):
            conflicts.append(SubagentConflictFile(
                path=op.path, excerpt="文件路径与主工作区现有文件、目录或大小写路径冲突，需要手动合并。",
            ))
            continue
        existing_cf[path_cf] = op.path
        existing_dirs.update(parents)
    return conflicts


def compute_three_way_merge(
    workspace_root, git: GitObjectStore, source: RegisteredGitSource, *,
    base_commit: str, parent_spec: WorkspaceReadSpec, child_spec: WorkspaceReadSpec, child_branch: str,
) -> ThreeWayMergePlan:
    """提交子工作区快照并按 base / parent / child 计算三方合并计划，有冲突时不输出写操作。"""
    if (parent_spec.binding.project_id != child_spec.binding.project_id
            or parent_spec.binding.source_id != child_spec.binding.source_id):
        raise WorkspaceFileError("subagent_workspace_source_mismatch")
    base_oid = git_object_id(base_commit, source.object_format)
    child_head_commit, snapshot_digest = snapshot_workspace_to_branch(
        workspace_root, git, source, child_spec, branch_name=child_branch, parent_commit=base_oid, label="merge-head",
    )
    parent_manifest_digest, ours_map, candidates = _collect_merge_candidates(
        workspace_root, git, source, base_oid=base_oid,
        parent_spec=parent_spec, child_spec=child_spec, expected_child_digest=snapshot_digest,
    )
    operations: list[MergeFileOp] = []
    conflicts: list[SubagentConflictFile] = []
    for item in candidates:
        op, conflict = _resolve_candidate(item, child_branch)
        if conflict is not None:
            conflicts.append(conflict)
        elif op is not None:
            operations.append(op)
    conflicts.extend(_path_collision_conflicts(ours_map, operations))
    if conflicts:
        conflicts.sort(key=lambda item: item.path.encode("utf-8"))
        return ThreeWayMergePlan(child_head_commit, parent_manifest_digest, (), (), tuple(conflicts))
    deletes = sorted((op for op in operations if op.action == "delete"), key=lambda op: op.path.encode("utf-8"))
    writes = sorted((op for op in operations if op.action == "write"), key=lambda op: op.path.encode("utf-8"))
    ordered_ops = (*deletes, *writes)
    changed_files = tuple(sorted((op.path for op in ordered_ops), key=lambda path: path.encode("utf-8")))
    return ThreeWayMergePlan(child_head_commit, parent_manifest_digest, changed_files, ordered_ops, ())
