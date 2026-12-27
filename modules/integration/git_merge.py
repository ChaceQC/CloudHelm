"""Git 三方合并准备与目标分支原子更新，支持多提交候选、真实作者时间戳与 Monorepo 子树校验。"""

import json
import time
from collections.abc import Callable
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass, field
from typing import Literal

import rfc8785

from modules.workspaces.candidate_git import replace_subtree
from modules.common.git_objects import git_object_id, read_git_object, read_commit_files
from modules.common.git_process import run_git
from modules.common.git_store import write_git_object
from modules.common.errors import WorkspaceFileError
from packages.contracts.workspaces.git import (
    RegisteredGitSource,
    WorkspaceManifest,
    content_digest,
    workspace_path,
)

_SECONDS = 60
_START_SECONDS = 5
_METADATA_LIMIT = 256 * 1024
_MERGE_OUTPUT_LIMIT = 4 * 1024 * 1024
_DEFAULT_AUTHOR_NAME = "CloudHelm integration"
_DEFAULT_AUTHOR_EMAIL = "integration@cloudhelm.local"
_UNSUPPORTED_TREE = {
    "git_path_unsupported", "git_tree_invalid", "git_entry_type_unsupported", "git_extension_unsupported",
    "git_attributes_unsupported", "git_lfs_unsupported", "git_source_limit_exceeded",
    "git_tree_limit_exceeded", "git_source_paths_unsupported", "git_source_prefix_unavailable",
    "git_integrated_tree_unsupported",
}
_RESULT_REASONS = frozenset({
    None, "git_conflict", "git_conflict_outside_prefix",
    "git_candidate_base_not_target", "git_integrated_tree_unsupported",
})


@dataclass(frozen=True)
class MergePreparation:
    state: Literal["prepared", "conflict", "pending"]
    base_commit: str
    candidate_commit: str
    integrated_commit: str | None = None
    conflict_paths: tuple[str, ...] = ()
    conflict_paths_truncated: bool = False
    reason_code: str | None = None
    applied: bool = False
    apply_state: Literal["not_started", "applied", "closed", "unknown"] = "not_started"
    _result_oid: str | None = field(default=None, repr=False, compare=False)


def _require_writable_source(source: RegisteredGitSource) -> None:
    if source.access_mode != "read_write":
        raise WorkspaceFileError("merge_source_read_only")


def _sanitize_identity(name: str | None, email: str | None) -> tuple[str, str]:
    clean_name = "".join(ch for ch in (name or "") if ord(ch) >= 32 and ch not in "<>\r\n").strip()[:128]
    clean_email = "".join(ch for ch in (email or "") if ord(ch) >= 32 and ch not in "<>\r\n\t ").strip()[:160]
    return clean_name or _DEFAULT_AUTHOR_NAME, clean_email or _DEFAULT_AUTHOR_EMAIL


def _normalize_timestamp(timestamp: int | None) -> int:
    value = int(time.time()) if timestamp is None else timestamp
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise WorkspaceFileError("merge_timestamp_invalid")
    return value


def _refs(operation_id: str) -> tuple[str, str, str, str]:
    if not isinstance(operation_id, str) or not 1 <= len(operation_id) <= 160:
        raise WorkspaceFileError("merge_operation_invalid")
    suffix = content_digest(rfc8785.dumps(operation_id))[7:]
    return tuple(f"refs/cloudhelm/merge-{kind}/{suffix}" for kind in ("intents", "results", "started", "applied"))


def git_reference_name(directory: int, source: RegisteredGitSource, ref: str, deadline: float) -> str | None:
    code, raw = run_git(directory, ("rev-parse", "--verify", "--quiet", "--end-of-options", ref),
                        limit=80, deadline=deadline, accepted_codes=(0, 1))
    if code == 1:
        return None
    try:
        return git_object_id(raw.decode("ascii").strip(), source.object_format)
    except UnicodeError:
        raise WorkspaceFileError("merge_reference_invalid") from None


def merge_target_branch(directory: int, source: RegisteredGitSource, deadline: float) -> str:
    code, _ = run_git(directory, ("symbolic-ref", "--quiet", source.target_branch),
                      limit=256, deadline=deadline, accepted_codes=(0, 1))
    if code == 0:
        raise WorkspaceFileError("git_target_branch_symbolic")
    tip = git_reference_name(directory, source, source.target_branch, deadline)
    if tip is None:
        raise WorkspaceFileError("git_target_branch_unavailable")
    read_git_object(directory, "commit", tip, 1024 * 1024, deadline)
    return tip


def _commit_parts(directory: int, source: RegisteredGitSource, commit: str, deadline: float) -> tuple[str, tuple[str, ...]]:
    git_object_id(commit, source.object_format)
    raw = read_git_object(directory, "commit", commit, 1024 * 1024, deadline)
    try:
        headers = raw.split(b"\n\n", 1)[0].splitlines()
        if not headers or not headers[0].startswith(b"tree "):
            raise ValueError
        tree = git_object_id(headers[0][5:].decode("ascii"), source.object_format)
        parents = tuple(git_object_id(line[7:].decode("ascii"), source.object_format)
                        for line in headers[1:] if line.startswith(b"parent "))
        return tree, parents
    except (UnicodeError, ValueError):
        raise WorkspaceFileError("merge_commit_invalid") from None


def _metadata_bytes(
    tree: str,
    parents: tuple[str, ...],
    payload: dict,
    *,
    author_name: str,
    author_email: str,
    timestamp: int,
) -> bytes:
    headers = (
        f"tree {tree}\n"
        + "".join(f"parent {parent}\n" for parent in parents)
        + f"author {author_name} <{author_email}> {timestamp} +0000\n"
        + f"committer {author_name} <{author_email}> {timestamp} +0000\n\n"
    )
    return headers.encode("utf-8") + rfc8785.dumps(payload) + b"\n"


def _checked_tree(directory: int, commit: str, prefix: str, deadline: float) -> str:
    tree, files = read_commit_files(directory, commit, prefix, deadline)
    try:
        WorkspaceManifest(files=files)
    except ValueError:
        raise WorkspaceFileError("git_source_paths_unsupported") from None
    return tree


def _metadata_commit(
    directory: int, source: RegisteredGitSource, ref: str, deadline: float,
) -> tuple[str, str, tuple[str, ...], dict] | None:
    oid = git_reference_name(directory, source, ref, deadline)
    if oid is None:
        return None
    raw = read_git_object(directory, "commit", oid, _METADATA_LIMIT, deadline)
    tree, parents = _commit_parts(directory, source, oid, deadline)
    try:
        body_bytes = raw.split(b"\n\n", 1)[1]
        payload = json.loads(body_bytes)
        if not isinstance(payload, dict) or body_bytes != rfc8785.dumps(payload) + b"\n":
            raise ValueError
    except (IndexError, UnicodeError, ValueError):
        raise WorkspaceFileError("merge_record_invalid") from None
    return oid, tree, parents, payload


def create_git_ref(directory: int, ref: str, oid: str, deadline: float) -> None:
    run_git(directory, ("update-ref", "--no-deref", ref, oid, "0" * len(oid)),
            limit=128, deadline=deadline)


def _publish(
    directory: int,
    source: RegisteredGitSource,
    ref: str,
    tree: str,
    parents: tuple[str, ...],
    payload: dict,
    deadline: float,
    *,
    author_name: str,
    author_email: str,
    timestamp: int,
) -> str:
    raw = _metadata_bytes(
        tree, parents, payload,
        author_name=author_name, author_email=author_email, timestamp=timestamp,
    )
    oid = write_git_object(directory, "commit", raw, source.object_format)
    create_git_ref(directory, ref, oid, deadline)
    return oid


def _query(directory: int, source: RegisteredGitSource, operation_id: str, deadline: float) -> MergePreparation | None:
    intent_ref, result_ref, started_ref, applied_ref = _refs(operation_id)
    intent = _metadata_commit(directory, source, intent_ref, deadline)
    if intent is None:
        return None
    intent_oid, intent_tree, intent_parents, body = intent
    try:
        required_keys = {"schema", "operation_id", "source", "base_commit", "candidate_commit"}
        optional_keys = {"author_name", "author_email", "timestamp"}
        if (not required_keys.issubset(body)
                or not set(body).issubset(required_keys | optional_keys)
                or body["schema"] != "cloudhelm-git-merge-intent-r1"
                or body["operation_id"] != operation_id
                or body["source"] != source.model_dump(mode="json")):
            raise ValueError
        if "author_name" in body and not isinstance(body["author_name"], str):
            raise ValueError
        if "author_email" in body and not isinstance(body["author_email"], str):
            raise ValueError
        if "timestamp" in body and (type(body["timestamp"]) is not int or body["timestamp"] < 0):
            raise ValueError
        base = git_object_id(body["base_commit"], source.object_format)
        candidate = git_object_id(body["candidate_commit"], source.object_format)
        tree, _ = _commit_parts(directory, source, base, deadline)
        if intent_tree != tree or intent_parents != (base, candidate):
            raise ValueError
        result = _metadata_commit(directory, source, result_ref, deadline)
        started = git_reference_name(directory, source, started_ref, deadline)
        applied = git_reference_name(directory, source, applied_ref, deadline)
        if result is None:
            if started is not None or applied is not None:
                raise ValueError
            return MergePreparation("pending", base, candidate, reason_code="merge_preparation_unconfirmed")
        result_oid, result_tree, result_parents, saved = result
        if (set(saved) != {"schema", "intent", "state", "integrated_commit", "conflict_paths",
                           "conflict_paths_truncated", "reason_code"}
                or saved["schema"] != "cloudhelm-git-merge-result-r1" or saved["intent"] != intent_oid
                or saved["state"] not in {"prepared", "conflict"}
                or not isinstance(saved["conflict_paths"], list)
                or len(saved["conflict_paths"]) > 128
                or type(saved["conflict_paths_truncated"]) is not bool
                or saved["reason_code"] not in _RESULT_REASONS):
            raise ValueError
        paths = tuple(workspace_path(path) for path in saved["conflict_paths"])
        integrated = saved["integrated_commit"]
        if saved["state"] == "prepared":
            git_object_id(integrated, source.object_format)
            if paths or saved["conflict_paths_truncated"] or saved["reason_code"] is not None:
                raise ValueError
            expected_parents = (intent_oid, integrated)
        else:
            if integrated is not None or saved["reason_code"] is None or started is not None or applied is not None:
                raise ValueError
            expected_parents = (intent_oid,)
        if (result_tree != tree or result_parents != expected_parents
                or started not in {None, integrated, result_oid}
                or applied is not None and (applied != integrated or started != integrated)):
            raise ValueError
        apply_state = "not_started"
        if started == result_oid:
            apply_state = "closed"
        elif started is not None:
            apply_state = "unknown"
            try:
                tip = merge_target_branch(directory, source, deadline)
                code, _ = run_git(directory, ("merge-base", "--is-ancestor", integrated, tip),
                                  limit=0, deadline=deadline, accepted_codes=(0, 1))
                if code == 0:
                    apply_state = "applied"
            except WorkspaceFileError:
                pass
        return MergePreparation(saved["state"], base, candidate, integrated, paths,
                                saved["conflict_paths_truncated"], saved["reason_code"],
                                apply_state == "applied", apply_state, result_oid)
    except WorkspaceFileError:
        raise
    except (KeyError, TypeError, ValueError, UnicodeError):
        raise WorkspaceFileError("merge_record_invalid") from None


def _conflicts(output: bytes, source_prefix: str = "") -> tuple[tuple[str, ...], bool, bool]:
    fields = output.split(b"\0")
    paths: set[str] = set()
    outside_prefix = False
    prefix_slash = f"{source_prefix}/" if source_prefix else ""
    try:
        for item in fields[1:]:
            if not item:
                break
            _, path = item.split(b"\t", 1)
            decoded = workspace_path(path.decode("utf-8"))
            if prefix_slash:
                if decoded.startswith(prefix_slash):
                    paths.add(workspace_path(decoded[len(prefix_slash):]))
                else:
                    outside_prefix = True
            else:
                paths.add(decoded)
    except (ValueError, UnicodeError):
        raise WorkspaceFileError("merge_output_invalid") from None
    ordered = sorted(paths, key=lambda path: path.encode("utf-8"))
    return tuple(ordered[:128]), len(ordered) > 128, outside_prefix


class MergeGitStore:
    """调用方负责授权与准入检查，本类仅读写托管裸仓中的 Git 事实对象。"""

    def __init__(self, git):
        self._git = git

    def current_tip(self, source: RegisteredGitSource) -> str:
        with self._git.integration_repository(source) as directory:
            return merge_target_branch(directory, source, time.monotonic() + _SECONDS)

    def query(self, source: RegisteredGitSource, operation_id: str) -> MergePreparation | None:
        with self._git.integration_repository(source) as directory:
            return _query(directory, source, operation_id, time.monotonic() + _SECONDS)

    def prepare(
        self,
        source: RegisteredGitSource,
        operation_id: str,
        candidate_commit: str,
        *,
        author_name: str = _DEFAULT_AUTHOR_NAME,
        author_email: str = _DEFAULT_AUTHOR_EMAIL,
        timestamp: int | None = None,
    ) -> MergePreparation:
        _require_writable_source(source)
        git_object_id(candidate_commit, source.object_format)
        clean_name, clean_email = _sanitize_identity(author_name, author_email)
        ts = _normalize_timestamp(timestamp)
        with self._git.integration_repository(source) as directory:
            deadline = time.monotonic() + _SECONDS
            existing = _query(directory, source, operation_id, deadline)
            if existing is not None:
                if existing.candidate_commit != candidate_commit:
                    raise WorkspaceFileError("merge_request_digest_conflict")
                return existing
            _, candidate_parents = _commit_parts(directory, source, candidate_commit, deadline)
            if len(candidate_parents) < 1:
                raise WorkspaceFileError("merge_candidate_parent_invalid")
            _checked_tree(directory, candidate_commit, source.source_prefix, deadline)
            base = merge_target_branch(directory, source, deadline)
            _checked_tree(directory, base, source.source_prefix, deadline)
            tree, _ = _commit_parts(directory, source, base, deadline)
            intent_ref, result_ref, _, _ = _refs(operation_id)
            body = {
                "schema": "cloudhelm-git-merge-intent-r1",
                "operation_id": operation_id,
                "source": source.model_dump(mode="json"),
                "base_commit": base,
                "candidate_commit": candidate_commit,
                "author_name": clean_name,
                "author_email": clean_email,
                "timestamp": ts,
            }
            intent = _publish(
                directory, source, intent_ref, tree, (base, candidate_commit), body, deadline,
                author_name=clean_name, author_email=clean_email, timestamp=ts,
            )
            code, mb_output = run_git(
                directory, ("merge-base", base, candidate_commit),
                limit=80, deadline=deadline, accepted_codes=(0, 1),
            )
            state, integrated, paths, truncated, reason = "conflict", None, (), False, "git_candidate_base_not_target"
            if code == 0 and mb_output.strip():
                try:
                    merge_base = git_object_id(mb_output.decode("ascii").strip(), source.object_format)
                except UnicodeError:
                    raise WorkspaceFileError("merge_output_invalid") from None
                merge_base_ok = True
                try:
                    _checked_tree(directory, merge_base, source.source_prefix, deadline)
                except WorkspaceFileError as error:
                    if error.code not in _UNSUPPORTED_TREE:
                        raise
                    merge_base_ok = False
                    reason = "git_integrated_tree_unsupported"
                if merge_base_ok:
                    code, output = run_git(
                        directory, ("merge-tree", "--write-tree", "-z", base, candidate_commit),
                        limit=_MERGE_OUTPUT_LIMIT, deadline=deadline, accepted_codes=(0, 1),
                    )
                    if code == 1:
                        paths, truncated, outside_prefix = _conflicts(output, source.source_prefix)
                        reason = "git_conflict_outside_prefix" if outside_prefix else "git_conflict"
                    else:
                        try:
                            merged_tree = git_object_id(
                                output.split(b"\0", 1)[0].strip().decode("ascii"), source.object_format,
                            )
                        except UnicodeError:
                            raise WorkspaceFileError("merge_output_invalid") from None
                        content = (
                            f"tree {merged_tree}\nparent {base}\nparent {candidate_commit}\n"
                            f"author {clean_name} <{clean_email}> {ts} +0000\n"
                            f"committer {clean_name} <{clean_email}> {ts} +0000\n\n"
                            f"CloudHelm integration r1\noperation {content_digest(rfc8785.dumps(operation_id))}\n"
                        ).encode("utf-8")
                        integrated = write_git_object(directory, "commit", content, source.object_format)
                        try:
                            merged_subtree = _checked_tree(directory, integrated, source.source_prefix, deadline)
                            if source.source_prefix:
                                expected_root = replace_subtree(
                                    directory, tree, source.source_prefix, merged_subtree,
                                    source.object_format, deadline, write=False,
                                )
                                if expected_root != merged_tree:
                                    raise WorkspaceFileError("git_integrated_tree_unsupported")
                            state, reason = "prepared", None
                        except WorkspaceFileError as error:
                            if error.code not in _UNSUPPORTED_TREE:
                                raise
                            integrated, reason = None, "git_integrated_tree_unsupported"
            result = {
                "schema": "cloudhelm-git-merge-result-r1",
                "intent": intent,
                "state": state,
                "integrated_commit": integrated,
                "conflict_paths": list(paths),
                "conflict_paths_truncated": truncated,
                "reason_code": reason,
            }
            parents = (intent, integrated) if integrated is not None else (intent,)
            result_oid = _publish(
                directory, source, result_ref, tree, parents, result, deadline,
                author_name=clean_name, author_email=clean_email, timestamp=ts,
            )
            return MergePreparation(state, base, candidate_commit, integrated, paths, truncated, reason,
                                    _result_oid=result_oid)

    def close_apply(self, source: RegisteredGitSource, operation_id: str) -> Literal["closed", "merged", "unknown"]:
        """永久封闭尚未启动分支写入的准备尝试，防止旧任务再写入。"""
        _require_writable_source(source)
        try:
            with self._git.integration_repository(source) as directory:
                deadline = time.monotonic() + _SECONDS
                prepared = _query(directory, source, operation_id, deadline)
                if prepared is None or prepared.state != "prepared" or prepared._result_oid is None:
                    return "unknown"
                if prepared.apply_state == "applied":
                    return "merged"
                if prepared.apply_state != "not_started":
                    return prepared.apply_state
                create_git_ref(directory, _refs(operation_id)[2], prepared._result_oid, deadline)
                return "closed"
        except WorkspaceFileError:
            return "unknown"

    def apply(
        self, source: RegisteredGitSource, operation_id: str, expected_base_commit: str, integrated_commit: str,
        *, start_gate: Callable[[], AbstractContextManager[None]] = nullcontext,
    ) -> Literal["merged", "baseline_changed", "closed", "unknown"]:
        _require_writable_source(source)
        git_object_id(expected_base_commit, source.object_format)
        git_object_id(integrated_commit, source.object_format)
        with self._git.integration_repository(source) as directory:
            deadline = time.monotonic() + _SECONDS
            prepared = _query(directory, source, operation_id, deadline)
            if prepared is None or prepared.state != "prepared":
                raise WorkspaceFileError("merge_preparation_not_ready")
            if (prepared.base_commit, prepared.integrated_commit) != (expected_base_commit, integrated_commit):
                raise WorkspaceFileError("merge_request_digest_conflict")
            if prepared.apply_state == "applied":
                return "merged"
            if prepared.apply_state != "not_started":
                return prepared.apply_state
            baseline_changed = merge_target_branch(directory, source, deadline) != expected_base_commit
            started_ref, applied_ref = _refs(operation_id)[2:]
            transaction = (f"start\noption no-deref\nupdate {source.target_branch} {integrated_commit} {expected_base_commit}\n"
                           f"create {applied_ref} {integrated_commit}\nprepare\ncommit\n").encode("utf-8")
            with start_gate():
                if baseline_changed:
                    return "baseline_changed"
                write_deadline = min(deadline, time.monotonic() + _START_SECONDS)
                try:
                    create_git_ref(directory, started_ref, integrated_commit, write_deadline)
                except WorkspaceFileError:
                    return "unknown"
                try:
                    code, _ = run_git(directory, ("update-ref", "--stdin"), input_data=transaction, limit=128,
                                      deadline=write_deadline, accepted_codes=(0, 1, 128))
                except WorkspaceFileError as error:
                    if error.code == "git_stop_unconfirmed":
                        return "unknown"
                    code = None
            if code == 0:
                return "merged"
            try:
                result = _query(directory, source, operation_id, deadline)
                if result is not None and result.applied:
                    return "merged"
                if code is not None and merge_target_branch(directory, source, deadline) != expected_base_commit:
                    return "baseline_changed"
            except WorkspaceFileError:
                return "unknown"
            return "unknown"
