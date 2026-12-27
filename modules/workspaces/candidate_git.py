"""Immutable candidate Git objects and service-private refs, never a branch merge."""

import hashlib
import time

import rfc8785

from modules.workspaces.candidate_view import retain_candidate_manifest
from modules.common.git_objects import (
    TREE_LIMIT as _TREE_LIMIT,
    GitTreeEntry,
    check_content as _check_content,
    commit_tree as _commit_tree,
    read_git_object,
    read_commit_files,
    read_commit_special_entries,
)
from modules.common.git_store import write_git_object, write_tree as _write_tree
from modules.common.errors import WorkspaceFileError
from modules.common.safe_paths import directory_at, exists_at, read_regular, write_new_file
from packages.contracts.workspaces.candidates import candidate_freeze_digest
from packages.contracts.workspaces.git import GitFile, content_digest, manifest_bytes


def _parse_raw_tree(directory: int, oid: str, deadline: float) -> list[tuple[bytes, bytes, bytes]]:
    data = read_git_object(directory, "tree", oid, _TREE_LIMIT, deadline)
    width, offset, entries = len(oid) // 2, 0, []
    while offset < len(data):
        space, end = data.find(b" ", offset), data.find(b"\0", offset)
        if not offset < space < end or end + 1 + width > len(data):
            raise WorkspaceFileError("git_tree_invalid")
        entries.append((data[offset:space], data[space + 1:end], data[end + 1:end + 1 + width]))
        offset = end + 1 + width
    return entries


def replace_subtree(directory: int, base_root: str, prefix: str, subtree_id: str,
                    object_format: str, deadline: float, *, write: bool) -> str:
    """Replace only the subtree at ``prefix`` inside ``base_root``, preserving siblings verbatim."""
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
        if write:
            child_oid = write_git_object(directory, "tree", raw, object_format)
        else:
            header = f"tree {len(raw)}\0".encode("ascii")
            child_oid = hashlib.new(object_format, header + raw).hexdigest()
    return child_oid


def candidate_ref(operation_id):
    return "refs/cloudhelm/candidates/" + content_digest(rfc8785.dumps(operation_id))[7:]


def commit_bytes(tree_id, spec, operation_id):
    operation = content_digest(rfc8785.dumps(operation_id))
    return (
        f"tree {tree_id}\nparent {spec.binding.base_commit}\n"
        "author CloudHelm candidate <candidate@cloudhelm.invalid> 0 +0000\n"
        "committer CloudHelm candidate <candidate@cloudhelm.invalid> 0 +0000\n\n"
        f"Physical workspace candidate r1\noperation {operation}\nrequest {candidate_freeze_digest(spec)}\n"
    ).encode("ascii")


def _preserved_special_entries(
    directory: int, base_commit: str, source_prefix: str, manifest_files, deadline: float,
) -> dict[str, GitTreeEntry]:
    """保留基准提交中未被工作区普通文件占用或覆盖的安全软链（120000）与 submodule（160000）。"""
    base_specials = read_commit_special_entries(directory, base_commit, source_prefix, deadline)
    if not base_specials:
        return {}
    file_paths_cf: set[str] = set()
    file_dirs_cf: set[str] = set()
    for item in manifest_files:
        path_cf = item.path.casefold()
        file_paths_cf.add(path_cf)
        parts = path_cf.split("/")
        for index in range(1, len(parts)):
            file_dirs_cf.add("/".join(parts[:index]))
    preserved: dict[str, GitTreeEntry] = {}
    for path, entry in base_specials.items():
        path_cf = path.casefold()
        if path_cf in file_paths_cf or path_cf in file_dirs_cf:
            continue
        parts = path_cf.split("/")
        if any("/".join(parts[:index]) in file_paths_cf for index in range(1, len(parts))):
            continue
        preserved[path] = entry
    return preserved


def prepare(directory, source, files, manifest, spec, operation_id):
    deadline = time.monotonic() + 60
    entries = []
    for entry in manifest.files:
        data = read_regular(files, entry.path, entry.size_bytes)
        if len(data) != entry.size_bytes or content_digest(data) != entry.content_digest:
            raise WorkspaceFileError("candidate_content_changed")
        _check_content(entry.path, data)
        if entry.path.split("/")[-1].casefold() == ".lfsconfig":
            raise WorkspaceFileError("git_extension_unsupported")
        oid = write_git_object(directory, "blob", data, source.object_format)
        entries.append(GitFile(**entry.model_dump(), blob_id=oid))
    preserved = _preserved_special_entries(
        directory, spec.binding.base_commit, source.source_prefix, manifest.files, deadline,
    )
    subtree_id = _write_tree(directory, [*entries, *preserved.values()], source.object_format)
    if source.source_prefix:
        base_root = _commit_tree(directory, spec.binding.base_commit, deadline)
        tree_id = replace_subtree(directory, base_root, source.source_prefix, subtree_id,
                                  source.object_format, deadline, write=True)
    else:
        tree_id = subtree_id
    commit = write_git_object(directory, "commit", commit_bytes(tree_id, spec, operation_id), source.object_format)
    retain_candidate_manifest(directory, entries)
    return commit


def retain(directory, operation_id, commit):
    ref = candidate_ref(operation_id)
    parent, name = ref.rsplit("/", 1)
    with directory_at(directory, parent, create=True) as refs:
        if exists_at(refs, name):
            if read_regular(refs, name, 80) != (commit + "\n").encode("ascii"):
                raise WorkspaceFileError("candidate_request_digest_conflict")
        else:
            write_new_file(refs, name, (commit + "\n").encode("ascii"))


def verify(directory, source, manifest, spec, operation_id, commit, *, require_ref=True):
    deadline = time.monotonic() + 60
    subtree_id, entries = read_commit_files(directory, commit, source.source_prefix, deadline)
    expected_specials = _preserved_special_entries(
        directory, spec.binding.base_commit, source.source_prefix, manifest.files, deadline,
    )
    actual_specials = read_commit_special_entries(directory, commit, source.source_prefix, deadline)
    if actual_specials != expected_specials:
        raise WorkspaceFileError("candidate_git_mismatch")
    if source.source_prefix:
        base_root = _commit_tree(directory, spec.binding.base_commit, deadline)
        expected_tree = replace_subtree(directory, base_root, source.source_prefix, subtree_id,
                                        source.object_format, deadline, write=False)
    else:
        expected_tree = subtree_id
    if (content_digest(manifest_bytes(entries)) != spec.expected_manifest_digest
            or manifest_bytes(entries) != manifest_bytes(manifest.files)
            or read_git_object(directory, "commit", commit, 65536, deadline) != commit_bytes(expected_tree, spec, operation_id)):
        raise WorkspaceFileError("candidate_git_mismatch")
    if require_ref and read_regular(directory, candidate_ref(operation_id), 80) != (commit + "\n").encode("ascii"):
        raise WorkspaceFileError("candidate_git_mismatch")
