"""任务工作区空闲快捷读写与原子批量上传服务，遵守接管归属、Agent 运行拦截与可写范围约束。"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import stat
from typing import Literal
from uuid import uuid4

from sqlalchemy import select, update

from database.commands import lock_and_get, save_result
from database.readiness import assert_schema_ready
from database.uow import UnitOfWork
from modules.common.errors import TaskBoundaryError, WorkspaceFileError
from modules.common.git_objects import check_content
from modules.common.safe_paths import (
    PrivateRoot,
    check_trusted_stat,
    directory_at,
    exists_at,
    remove_staging,
    write_new_file,
)
from modules.common.text_safety import has_high_entropy_secret, secret_context_path
from modules.execution import engineering_registry
from modules.identity.authorization import authorize_current
from modules.repositories.file_writer import UnpackedUpload, unpack_uploaded_entries
from modules.sync.events import append_event
from modules.tasks.guards import MAX_REVISION, read_declaration, task_resource
from modules.tasks.tables import work_items
from modules.tasks.writable_paths import read_writable_policy
from modules.workflow.hooks import require_hook
from modules.workspaces.handoff_gates import active_handoff
from modules.workspaces.operations import (
    WorkspaceError,
    pending_workspace_operations,
    read_workspace_operation,
    require_assigned_path,
)
from modules.workspaces.queries import lock_workspace_read, workspace_record
from modules.workspaces.tables import workspaces
from modules.workspaces.workfiles import _read_receipt, _storage_id
from modules.workspaces.workspace_views import file_parent
from packages.contracts.common.primitives import Contract, Identifier, Revision
from packages.contracts.identity.auth import CommandEnvelope, CommandIntent, request_digest
from packages.contracts.workspaces.files import (
    FileUploadResult,
    WorkspaceQuickEditRequest,
    WorkspaceQuickEditResult,
)
from packages.contracts.workspaces.git import WorkspaceBinding, WorkspaceReadSpec, workspace_path
from packages.contracts.workspaces.records import workspace_metadata_digest

WORKSPACE_QUICK_EDIT_SCHEMA = "workspace-quick-edit-r1"
WORKSPACE_FILE_UPLOAD_SCHEMA = "workspace-file-upload-r1"
_FORBIDDEN_GIT_EXT_FILES = frozenset({".lfsconfig", ".gitmodules"})


@dataclass(frozen=True, slots=True)
class _QuickEditContext:
    task_id: str
    project_id: str
    binding: WorkspaceBinding
    spec: WorkspaceReadSpec
    mode: Literal["quick_edit", "human_owned"]
    writable_globs: tuple[str, ...]
    protected_globs: tuple[str, ...]
    run_requirements: dict


class _ScopedQuickEditDigest(Contract):
    workspace_id: Identifier
    request: WorkspaceQuickEditRequest


class _ScopedWorkspaceUploadDigest(Contract):
    workspace_id: Identifier
    target_dir: str
    file_count: int
    total_bytes: int
    content_hash: str


class _BoundedWorkspaceUploadEvent(Contract):
    workspace_id: Identifier
    workspace_revision: Revision
    write_generation: Revision
    mode: Literal["quick_edit", "human_owned"]
    uploaded_count: int
    skipped_count: int
    total_bytes: int
    sample_uploaded_paths: tuple[str, ...]
    sample_skipped_paths: tuple[str, ...]


def _has_active_run(connection, task_id: str) -> bool:
    return bool(require_hook("agent_runtime.has_active_task_run")(connection, task_id))


def _has_pending_dev_ops(connection, task_id: str, workspace_id: str) -> bool:
    return bool(require_hook("sandboxes.has_pending_workspace_dev_operations")(connection, task_id, workspace_id))


def _has_pending_workspace_ops(connection, task_id: str, workspace_id: str) -> bool:
    for fact in pending_workspace_operations(connection, task_id):
        intent, _ = read_workspace_operation(connection, fact.operation_ref.object_id)
        if intent.result.workspace_id == workspace_id:
            return True
    return False


def _validate_policy_path(
    path: str,
    writable_globs: tuple[str, ...],
    protected_globs: tuple[str, ...],
    run_requirements: dict,
) -> str:
    try:
        cleaned = workspace_path(path)
    except ValueError:
        raise WorkspaceError("workspace_path_invalid", status_code=422) from None
    if secret_context_path(cleaned):
        raise WorkspaceError("workspace_code_secret_path", status_code=403)
    if cleaned.rsplit("/", 1)[-1].casefold() in _FORBIDDEN_GIT_EXT_FILES:
        raise WorkspaceError("git_extension_unsupported", status_code=422)
    require_assigned_path((writable_globs, protected_globs), run_requirements, cleaned)
    return cleaned


def _preflight_quick_edit_in_uow(
    uow: UnitOfWork,
    actor,
    workspace_id: str,
    *,
    expected_workspace_revision: int | None,
    has_active_run_fn: Callable[[object, str], bool] = _has_active_run,
    has_pending_dev_ops_fn: Callable[[object, str, str], bool] = _has_pending_dev_ops,
) -> tuple[_QuickEditContext, object, object]:
    if actor.principal.kind != "human" or actor.authentication_source != "device_session":
        raise WorkspaceError("workspace_handoff_human_required", status_code=403)
    task, row = lock_workspace_read(uow, actor, workspace_id)
    authorization = authorize_current(uow, actor, task_resource(task), "workspace.write")
    if (
        task["state"] in {"completed", "cancelled"}
        or task["cancel_requested_at"] is not None
        or task["ordinary_progress_closed"]
    ):
        raise WorkspaceError("task_progress_closed", status_code=409)
    record = workspace_record(row)
    if record.files is None:
        raise WorkspaceError("workspace_not_materialized", status_code=409)
    binding = record.binding
    if expected_workspace_revision is not None and binding.workspace_revision != expected_workspace_revision:
        raise WorkspaceError("workspace_revision_conflict", status_code=409)
    if max(binding.workspace_revision, binding.write_generation) >= MAX_REVISION:
        raise WorkspaceError("revision_exhausted", status_code=409)

    item = uow.connection.execute(
        select(work_items.c.run_requirements_json, work_items.c.state).where(
            work_items.c.task_id == task["task_id"],
            work_items.c.work_item_id == binding.work_item_id,
        )
    ).mappings().one()
    if item["state"] not in {"ready", "running", "submitted"}:
        raise WorkspaceError("workspace_work_item_closed", status_code=409)

    handoff = active_handoff(uow.connection, workspace_id)
    if handoff is not None:
        if handoff.state == "human_owned" and handoff.human_user_id == actor.principal.subject_id:
            mode: Literal["quick_edit", "human_owned"] = "human_owned"
            if (
                _has_pending_workspace_ops(uow.connection, task["task_id"], workspace_id)
                or has_pending_dev_ops_fn(uow.connection, task["task_id"], workspace_id)
            ):
                raise WorkspaceError("workspace_operation_pending", status_code=409)
        else:
            raise WorkspaceError("workspace_locked_by_handoff", status_code=409)
    else:
        if (
            has_active_run_fn(uow.connection, task["task_id"])
            or _has_pending_workspace_ops(uow.connection, task["task_id"], workspace_id)
            or has_pending_dev_ops_fn(uow.connection, task["task_id"], workspace_id)
        ):
            raise WorkspaceError("workspace_agent_running", status_code=409)
        mode = "quick_edit"

    writable_globs, protected_globs = read_writable_policy(
        uow.connection, task["project_id"], read_declaration(uow.connection, task),
    )
    ctx = _QuickEditContext(
        task_id=task["task_id"],
        project_id=task["project_id"],
        binding=binding,
        spec=WorkspaceReadSpec(binding=binding, materialization_operation_id=record.files.operation_id),
        mode=mode,
        writable_globs=writable_globs,
        protected_globs=protected_globs,
        run_requirements=item["run_requirements_json"],
    )
    return ctx, task, authorization


def _atomic_write_in_dir(parent_fd: int, leaf: str, data: bytes, *, executable: bool, device: int) -> None:
    if exists_at(parent_fd, leaf):
        info = os.stat(leaf, dir_fd=parent_fd, follow_symlinks=False)
        if stat.S_ISDIR(info.st_mode):
            raise WorkspaceError("workspace_path_conflict", status_code=409)
        check_trusted_stat(info, directory=False, device=device)
    tmp_name = f".tmp-qe-{uuid4().hex}"
    write_new_file(parent_fd, tmp_name, data, executable=executable)
    try:
        os.replace(tmp_name, leaf, src_dir_fd=parent_fd, dst_dir_fd=parent_fd)
        os.fsync(parent_fd)
    except OSError:
        try:
            os.unlink(tmp_name, dir_fd=parent_fd)
        except OSError:
            pass
        raise WorkspaceFileError("storage_write_failed") from None


def _check_case_collision_in_dir(parent_fd: int, leaf: str, *, allow_exact: bool) -> None:
    leaf_cf = leaf.casefold()
    for name in os.listdir(parent_fd):
        if name.casefold() == leaf_cf:
            if allow_exact and name == leaf:
                continue
            raise WorkspaceError("workspace_path_conflict", status_code=409)


def _check_ancestor_collisions(files_fd: int, rel_path: str, device: int) -> None:
    parts = rel_path.split("/")[:-1]
    current = os.dup(files_fd)
    try:
        for part in parts:
            part_cf = part.casefold()
            matched = None
            for name in os.listdir(current):
                if name.casefold() == part_cf:
                    if name != part:
                        raise WorkspaceError("workspace_path_conflict", status_code=409)
                    matched = name
                    break
            if matched is None:
                return
            info = os.stat(matched, dir_fd=current, follow_symlinks=False)
            if not stat.S_ISDIR(info.st_mode):
                raise WorkspaceError("workspace_path_conflict", status_code=409)
            check_trusted_stat(info, directory=True, device=device)
            nxt = os.open(matched, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=current)
            os.close(current)
            current = nxt
    finally:
        os.close(current)


def _collect_subtree_files(
    dir_fd: int, prefix: str, device: int, *, depth: int = 0,
) -> list[str]:
    if depth > 32:
        raise WorkspaceFileError("workspace_tree_limit_exceeded")
    paths: list[str] = []
    for name in sorted(os.listdir(dir_fd)):
        full = f"{prefix}/{name}" if prefix else name
        info = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
        if stat.S_ISDIR(info.st_mode):
            check_trusted_stat(info, directory=True, device=device)
            with directory_at(dir_fd, name) as child:
                paths.extend(_collect_subtree_files(child, full, device, depth=depth + 1))
        elif stat.S_ISREG(info.st_mode):
            check_trusted_stat(info, directory=False, device=device)
            paths.append(full)
        else:
            raise WorkspaceError("workspace_entry_not_readable", status_code=422)
    return paths


def _remove_dir_recursive(parent_fd: int, name: str, device: int, *, depth: int = 0) -> None:
    if depth > 32:
        raise WorkspaceFileError("workspace_tree_limit_exceeded")
    with directory_at(parent_fd, name) as child:
        for entry in list(os.listdir(child)):
            info = os.stat(entry, dir_fd=child, follow_symlinks=False)
            if stat.S_ISDIR(info.st_mode):
                check_trusted_stat(info, directory=True, device=device)
                _remove_dir_recursive(child, entry, device, depth=depth + 1)
            else:
                check_trusted_stat(info, directory=False, device=device)
                os.unlink(entry, dir_fd=child)
        os.fsync(child)
    os.rmdir(name, dir_fd=parent_fd)
    os.fsync(parent_fd)


def apply_workspace_disk_edit(
    workspace_root: str | Path,
    spec: WorkspaceReadSpec,
    request: WorkspaceQuickEditRequest,
    *,
    check_path: Callable[[str], None] | None = None,
) -> tuple[str, ...]:
    """在工作区排他锁下原子落盘 write/mkdir/rename/delete，绝不占用单文件 journal 槽位。"""
    if secret_context_path(request.path):
        raise WorkspaceError("workspace_code_secret_path", status_code=403)
    if request.new_path is not None and secret_context_path(request.new_path):
        raise WorkspaceError("workspace_code_secret_path", status_code=403)
    if request.path.rsplit("/", 1)[-1].casefold() in _FORBIDDEN_GIT_EXT_FILES:
        raise WorkspaceError("git_extension_unsupported", status_code=422)
    if request.new_path is not None and request.new_path.rsplit("/", 1)[-1].casefold() in _FORBIDDEN_GIT_EXT_FILES:
        raise WorkspaceError("git_extension_unsupported", status_code=422)
    if check_path is not None:
        check_path(request.path)
        if request.new_path is not None:
            check_path(request.new_path)

    data_bytes: bytes | None = None
    if request.action == "write":
        assert request.content_utf8 is not None
        if has_high_entropy_secret(request.content_utf8):
            raise WorkspaceError("workspace_edit_secret_content", status_code=403)
        data_bytes = request.content_utf8.encode("utf-8")
        try:
            check_content(request.path, data_bytes)
        except WorkspaceFileError as error:
            raise WorkspaceError(error.code, status_code=422) from None

    storage = PrivateRoot(workspace_root)
    try:
        with storage.exclusive() as root:
            initial = _read_receipt(root, _storage_id(spec.binding))
            with directory_at(root, initial.storage_id) as stored, directory_at(stored, "files") as files_fd:
                device = os.fstat(files_fd).st_dev
                if request.action == "write":
                    assert data_bytes is not None
                    _check_ancestor_collisions(files_fd, request.path, device)
                    with file_parent(files_fd, request.path, create=True) as (parent_fd, leaf):
                        _check_case_collision_in_dir(parent_fd, leaf, allow_exact=True)
                        executable = False
                        if exists_at(parent_fd, leaf):
                            info = os.stat(leaf, dir_fd=parent_fd, follow_symlinks=False)
                            if stat.S_ISDIR(info.st_mode):
                                raise WorkspaceError("workspace_path_conflict", status_code=409)
                            check_trusted_stat(info, directory=False, device=device)
                            executable = bool(info.st_mode & 0o111)
                        _atomic_write_in_dir(parent_fd, leaf, data_bytes, executable=executable, device=device)
                    return (request.path,)

                if request.action == "mkdir":
                    _check_ancestor_collisions(files_fd, request.path, device)
                    with file_parent(files_fd, request.path, create=True) as (parent_fd, leaf):
                        if exists_at(parent_fd, leaf):
                            info = os.stat(leaf, dir_fd=parent_fd, follow_symlinks=False)
                            if not stat.S_ISDIR(info.st_mode):
                                raise WorkspaceError("workspace_path_conflict", status_code=409)
                            check_trusted_stat(info, directory=True, device=device)
                        else:
                            _check_case_collision_in_dir(parent_fd, leaf, allow_exact=False)
                            os.mkdir(leaf, 0o755, dir_fd=parent_fd)
                            os.fsync(parent_fd)
                    return (request.path,)

                if request.action == "rename":
                    assert request.new_path is not None
                    try:
                        with file_parent(files_fd, request.path) as (src_parent, src_leaf):
                            try:
                                src_info = os.stat(src_leaf, dir_fd=src_parent, follow_symlinks=False)
                            except FileNotFoundError:
                                raise WorkspaceError("workspace_file_not_found", status_code=404) from None
                            is_dir = stat.S_ISDIR(src_info.st_mode)
                            if not is_dir and not stat.S_ISREG(src_info.st_mode):
                                raise WorkspaceError("workspace_entry_not_readable", status_code=422)
                            check_trusted_stat(src_info, directory=is_dir, device=device)

                            changed: list[str] = []
                            if is_dir:
                                with directory_at(src_parent, src_leaf) as sub_fd:
                                    sub_files = _collect_subtree_files(sub_fd, request.path, device)
                                for old_f in sub_files:
                                    new_f = request.new_path + old_f[len(request.path):]
                                    if secret_context_path(old_f) or secret_context_path(new_f):
                                        raise WorkspaceError("workspace_code_secret_path", status_code=403)
                                    if check_path is not None:
                                        check_path(old_f)
                                        check_path(new_f)
                                    changed.extend((old_f, new_f))
                                if not changed:
                                    changed.extend((request.path, request.new_path))
                            else:
                                changed.extend((request.path, request.new_path))

                            _check_ancestor_collisions(files_fd, request.new_path, device)
                            with file_parent(files_fd, request.new_path, create=True) as (dst_parent, dst_leaf):
                                same_dir = os.fstat(src_parent).st_ino == os.fstat(dst_parent).st_ino
                                same_case_rename = same_dir and src_leaf.casefold() == dst_leaf.casefold()
                                if exists_at(dst_parent, dst_leaf):
                                    raise WorkspaceError("workspace_path_conflict", status_code=409)
                                if not same_case_rename:
                                    _check_case_collision_in_dir(dst_parent, dst_leaf, allow_exact=False)
                                os.rename(src_leaf, dst_leaf, src_dir_fd=src_parent, dst_dir_fd=dst_parent)
                                os.fsync(src_parent)
                                os.fsync(dst_parent)
                            return tuple(sorted(set(changed)))
                    except WorkspaceFileError as error:
                        if error.code == "storage_path_unavailable":
                            raise WorkspaceError("workspace_file_not_found", status_code=404) from None
                        raise

                # delete
                try:
                    with file_parent(files_fd, request.path) as (parent_fd, leaf):
                        try:
                            info = os.stat(leaf, dir_fd=parent_fd, follow_symlinks=False)
                        except FileNotFoundError:
                            raise WorkspaceError("workspace_file_not_found", status_code=404) from None
                        if stat.S_ISDIR(info.st_mode):
                            check_trusted_stat(info, directory=True, device=device)
                            with directory_at(parent_fd, leaf) as sub_fd:
                                sub_files = _collect_subtree_files(sub_fd, request.path, device)
                            for sub_f in sub_files:
                                if secret_context_path(sub_f):
                                    raise WorkspaceError("workspace_code_secret_path", status_code=403)
                                if check_path is not None:
                                    check_path(sub_f)
                            _remove_dir_recursive(parent_fd, leaf, device)
                            return tuple(sorted(sub_files)) if sub_files else (request.path,)
                        if not stat.S_ISREG(info.st_mode):
                            raise WorkspaceError("workspace_entry_not_readable", status_code=422)
                        check_trusted_stat(info, directory=False, device=device)
                        os.unlink(leaf, dir_fd=parent_fd)
                        os.fsync(parent_fd)
                        return (request.path,)
                except WorkspaceFileError as error:
                    if error.code == "storage_path_unavailable":
                        raise WorkspaceError("workspace_file_not_found", status_code=404) from None
                    raise
    except WorkspaceFileError as error:
        raise WorkspaceError(error.code, status_code=409) from None
    except OSError:
        raise WorkspaceError("workspace_reader_unavailable", status_code=503) from None
    finally:
        storage.close()


def apply_workspace_disk_upload(
    workspace_root: str | Path,
    spec: WorkspaceReadSpec,
    raw_files: Sequence[tuple[str, bytes]],
    *,
    target_dir: str = "",
    extract_archive: bool = False,
    check_path: Callable[[str], None] | None = None,
) -> UnpackedUpload:
    """单次原子暂存并批量落盘上传文件到工作区 files/，清理全部临时目录，不撞 JOURNAL_LIMIT。"""
    unpacked = unpack_uploaded_entries(raw_files, target_dir=target_dir, extract_archive=extract_archive)
    if check_path is not None:
        for item in unpacked.files:
            check_path(item.path)

    stage_name = "stage-upload-" + uuid4().hex
    storage = PrivateRoot(workspace_root)
    try:
        with storage.exclusive() as root:
            initial = _read_receipt(root, _storage_id(spec.binding))
            with directory_at(root, initial.storage_id) as stored, directory_at(stored, "files") as files_fd:
                device = os.fstat(files_fd).st_dev
                # 先校验全部目标路径不与现有目录/大小写冲突，再暂存与原子替换。
                for item in unpacked.files:
                    _check_ancestor_collisions(files_fd, item.path, device)
                    try:
                        with file_parent(files_fd, item.path) as (existing_parent, leaf):
                            _check_case_collision_in_dir(existing_parent, leaf, allow_exact=True)
                            if exists_at(existing_parent, leaf):
                                info = os.stat(leaf, dir_fd=existing_parent, follow_symlinks=False)
                                if stat.S_ISDIR(info.st_mode):
                                    raise WorkspaceError("workspace_path_conflict", status_code=409)
                                check_trusted_stat(info, directory=False, device=device)
                    except WorkspaceFileError as error:
                        if error.code != "storage_path_unavailable":
                            raise

                os.mkdir(stage_name, 0o700, dir_fd=stored)
                try:
                    with directory_at(stored, stage_name) as stage_fd:
                        staged_names: list[tuple[str, str]] = []
                        for idx, item in enumerate(unpacked.files):
                            flat_name = f"f-{idx:05d}"
                            write_new_file(stage_fd, flat_name, item.data, executable=item.mode == "100755")
                            staged_names.append((flat_name, item.path))
                        for flat_name, rel_path in staged_names:
                            with file_parent(files_fd, rel_path, create=True) as (dest_parent, leaf):
                                os.replace(flat_name, leaf, src_dir_fd=stage_fd, dst_dir_fd=dest_parent)
                                os.fsync(dest_parent)
                        os.fsync(stage_fd)
                finally:
                    if exists_at(stored, stage_name):
                        remove_staging(stored, stage_name)
                    os.fsync(stored)
                return unpacked
    except WorkspaceFileError as error:
        raise WorkspaceError(error.code, status_code=409) from None
    except OSError:
        raise WorkspaceError("workspace_reader_unavailable", status_code=503) from None
    finally:
        storage.close()


def _resolve_registration(engineering_registration):
    reg = engineering_registration if engineering_registration is not None else engineering_registry.load_registration()
    if reg is None:
        raise WorkspaceError("workspace_reader_unavailable", status_code=503)
    return reg


def _upload_content_hash(raw_files: Sequence[tuple[str, bytes]]) -> str:
    hasher = hashlib.sha256()
    for name, data in raw_files:
        hasher.update(name.encode("utf-8", errors="replace"))
        hasher.update(b"\0")
        hasher.update(hashlib.sha256(data).digest())
    return "sha256:" + hasher.hexdigest()


def apply_workspace_quick_edit(
    engine,
    actor,
    workspace_id: str,
    request: WorkspaceQuickEditRequest,
    *,
    idempotency_key: str | None = None,
    engineering_registration=None,
    has_active_run_fn: Callable[[object, str], bool] = _has_active_run,
    has_pending_dev_ops_fn: Callable[[object, str, str], bool] = _has_pending_dev_ops,
) -> WorkspaceQuickEditResult:
    """在人工接管或 Agent 空闲时直接原子编辑工作区文件，递增修订号并记录审计事件。"""
    with UnitOfWork(engine) as uow:
        ctx, task, _ = _preflight_quick_edit_in_uow(
            uow,
            actor,
            workspace_id,
            expected_workspace_revision=request.expected_workspace_revision,
            has_active_run_fn=has_active_run_fn,
            has_pending_dev_ops_fn=has_pending_dev_ops_fn,
        )
        if idempotency_key is not None:
            resource = task_resource(task)
            preflight_intent = CommandIntent(
                request_schema_revision=WORKSPACE_QUICK_EDIT_SCHEMA,
                caller=actor.principal,
                scope=resource.scope,
                target=resource.target_scope,
                action="workspace.write",
                expected_resource_revision=0,
            )
            preflight_env = CommandEnvelope(
                **preflight_intent.model_dump(),
                command_id=uuid4().hex,
                idempotency_key=idempotency_key,
                request_digest=request_digest(
                    preflight_intent, _ScopedQuickEditDigest(workspace_id=workspace_id, request=request),
                ),
            )
            replayed = lock_and_get(uow.connection, preflight_env)
            if replayed is not None:
                return WorkspaceQuickEditResult.model_validate(replayed.result)

    def _check_policy(path: str) -> None:
        _validate_policy_path(path, ctx.writable_globs, ctx.protected_globs, ctx.run_requirements)

    _check_policy(request.path)
    if request.new_path is not None:
        _check_policy(request.new_path)

    reg = _resolve_registration(engineering_registration)
    requested_bytes = len(request.content_utf8.encode("utf-8")) if request.content_utf8 else 0
    try:
        with engineering_registry.EngineeringRegistry(reg).admit(requested_bytes, shared=False) as storage:
            changed_paths = apply_workspace_disk_edit(
                storage.workspace_root, ctx.spec, request, check_path=_check_policy,
            )
            with UnitOfWork(engine) as uow:
                assert_schema_ready(uow.connection)
                latest_ctx, task, authorization = _preflight_quick_edit_in_uow(
                    uow,
                    actor,
                    workspace_id,
                    expected_workspace_revision=ctx.binding.workspace_revision,
                    has_active_run_fn=has_active_run_fn,
                    has_pending_dev_ops_fn=has_pending_dev_ops_fn,
                )
                if latest_ctx.binding.write_generation != ctx.binding.write_generation:
                    raise WorkspaceError("workspace_write_generation_conflict", status_code=409)
                new_binding = latest_ctx.binding.model_copy(
                    update={
                        "workspace_revision": latest_ctx.binding.workspace_revision + 1,
                        "write_generation": latest_ctx.binding.write_generation + 1,
                    }
                )
                uow.connection.execute(
                    update(workspaces)
                    .where(workspaces.c.workspace_id == workspace_id)
                    .values(
                        workspace_revision=new_binding.workspace_revision,
                        write_generation=new_binding.write_generation,
                        binding_json=new_binding.model_dump(mode="json"),
                        binding_digest=workspace_metadata_digest(new_binding),
                    )
                )
                resource = task_resource(task)
                key = idempotency_key or f"workspace-quick-edit-{uuid4().hex}"
                intent = CommandIntent(
                    request_schema_revision=WORKSPACE_QUICK_EDIT_SCHEMA,
                    caller=actor.principal,
                    scope=resource.scope,
                    target=resource.target_scope,
                    action="workspace.write",
                    expected_resource_revision=0,
                )
                envelope = CommandEnvelope(
                    **intent.model_dump(),
                    command_id=uuid4().hex,
                    idempotency_key=key,
                    request_digest=request_digest(
                        intent, _ScopedQuickEditDigest(workspace_id=workspace_id, request=request),
                    ),
                )
                result = WorkspaceQuickEditResult(
                    workspace_id=workspace_id,
                    workspace_revision=new_binding.workspace_revision,
                    write_generation=new_binding.write_generation,
                    changed_paths=changed_paths,
                    mode=latest_ctx.mode,
                )
                save_result(uow.connection, envelope, result, status_code=200, authorization=authorization.envelope)
                append_event(
                    uow.connection,
                    command_id=envelope.command_id,
                    project_id=latest_ctx.project_id,
                    aggregate_kind="workspace",
                    aggregate_id=workspace_id,
                    aggregate_version=new_binding.workspace_revision,
                    event_type="workspace.quick_edited",
                    schema_version=WORKSPACE_QUICK_EDIT_SCHEMA,
                    payload=result,
                )
                return result
    except (engineering_registry.DevelopmentStorageError, engineering_registry.EngineeringRegistryError):
        raise WorkspaceError("workspace_reader_unavailable", status_code=503) from None


def upload_workspace_files(
    engine,
    actor,
    workspace_id: str,
    raw_files: Sequence[tuple[str, bytes]],
    *,
    target_dir: str = "",
    extract_archive: bool = False,
    expected_workspace_revision: int | None = None,
    idempotency_key: str | None = None,
    engineering_registration=None,
    has_active_run_fn: Callable[[object, str], bool] = _has_active_run,
    has_pending_dev_ops_fn: Callable[[object, str, str], bool] = _has_pending_dev_ops,
) -> FileUploadResult:
    """在人工接管或 Agent 空闲时单次原子批量上传文件到工作区，递增修订号并记录审计事件。"""
    with UnitOfWork(engine) as uow:
        ctx, _, _ = _preflight_quick_edit_in_uow(
            uow,
            actor,
            workspace_id,
            expected_workspace_revision=expected_workspace_revision,
            has_active_run_fn=has_active_run_fn,
            has_pending_dev_ops_fn=has_pending_dev_ops_fn,
        )

    def _check_policy(path: str) -> None:
        _validate_policy_path(path, ctx.writable_globs, ctx.protected_globs, ctx.run_requirements)

    reg = _resolve_registration(engineering_registration)
    requested_bytes = sum(len(data) for _, data in raw_files)
    try:
        with engineering_registry.EngineeringRegistry(reg).admit(requested_bytes, shared=False) as storage:
            unpacked = apply_workspace_disk_upload(
                storage.workspace_root,
                ctx.spec,
                raw_files,
                target_dir=target_dir,
                extract_archive=extract_archive,
                check_path=_check_policy,
            )
            with UnitOfWork(engine) as uow:
                assert_schema_ready(uow.connection)
                latest_ctx, task, authorization = _preflight_quick_edit_in_uow(
                    uow,
                    actor,
                    workspace_id,
                    expected_workspace_revision=ctx.binding.workspace_revision,
                    has_active_run_fn=has_active_run_fn,
                    has_pending_dev_ops_fn=has_pending_dev_ops_fn,
                )
                if latest_ctx.binding.write_generation != ctx.binding.write_generation:
                    raise WorkspaceError("workspace_write_generation_conflict", status_code=409)
                new_binding = latest_ctx.binding.model_copy(
                    update={
                        "workspace_revision": latest_ctx.binding.workspace_revision + 1,
                        "write_generation": latest_ctx.binding.write_generation + 1,
                    }
                )
                uow.connection.execute(
                    update(workspaces)
                    .where(workspaces.c.workspace_id == workspace_id)
                    .values(
                        workspace_revision=new_binding.workspace_revision,
                        write_generation=new_binding.write_generation,
                        binding_json=new_binding.model_dump(mode="json"),
                        binding_digest=workspace_metadata_digest(new_binding),
                    )
                )
                resource = task_resource(task)
                key = idempotency_key or f"workspace-upload-{uuid4().hex}"
                intent = CommandIntent(
                    request_schema_revision=WORKSPACE_FILE_UPLOAD_SCHEMA,
                    caller=actor.principal,
                    scope=resource.scope,
                    target=resource.target_scope,
                    action="workspace.write",
                    expected_resource_revision=0,
                )
                digest_body = _ScopedWorkspaceUploadDigest(
                    workspace_id=workspace_id,
                    target_dir=target_dir,
                    file_count=len(unpacked.files),
                    total_bytes=unpacked.total_bytes,
                    content_hash=_upload_content_hash(raw_files),
                )
                envelope = CommandEnvelope(
                    **intent.model_dump(),
                    command_id=uuid4().hex,
                    idempotency_key=key,
                    request_digest=request_digest(intent, digest_body),
                )
                uploaded_paths = tuple(item.path for item in unpacked.files)
                audit_payload = _BoundedWorkspaceUploadEvent(
                    workspace_id=workspace_id,
                    workspace_revision=new_binding.workspace_revision,
                    write_generation=new_binding.write_generation,
                    mode=latest_ctx.mode,
                    uploaded_count=len(uploaded_paths),
                    skipped_count=len(unpacked.skipped_paths),
                    total_bytes=unpacked.total_bytes,
                    sample_uploaded_paths=uploaded_paths[:64],
                    sample_skipped_paths=unpacked.skipped_paths[:64],
                )
                save_result(uow.connection, envelope, audit_payload, status_code=200, authorization=authorization.envelope)
                append_event(
                    uow.connection,
                    command_id=envelope.command_id,
                    project_id=latest_ctx.project_id,
                    aggregate_kind="workspace",
                    aggregate_id=workspace_id,
                    aggregate_version=new_binding.workspace_revision,
                    event_type="workspace.files_uploaded",
                    schema_version=WORKSPACE_FILE_UPLOAD_SCHEMA,
                    payload=audit_payload,
                )
                return FileUploadResult(
                    uploaded_paths=uploaded_paths,
                    skipped_paths=unpacked.skipped_paths,
                    total_bytes=unpacked.total_bytes,
                    workspace_revision=new_binding.workspace_revision,
                )
    except (engineering_registry.DevelopmentStorageError, engineering_registry.EngineeringRegistryError):
        raise WorkspaceError("workspace_reader_unavailable", status_code=503) from None
