"""任务工作区只读文件浏览、分类预览、原始流下载与 ZIP 打包导出服务（无需接管即可查看）。"""

from __future__ import annotations

import os
from pathlib import Path
import stat
import tempfile
import zipfile

from database.uow import UnitOfWork
from modules.common.errors import TaskBoundaryError, WorkspaceFileError
from modules.common.safe_paths import PrivateRoot, check_trusted_stat, directory_at, read_regular
from modules.common.text_safety import secret_context_path
from modules.execution import engineering_registry
from modules.repositories.file_browser import (
    RawFileStream,
    classify_file_content,
    guess_mime_type,
    is_image_extension,
    is_known_binary_extension,
)
from modules.workspaces.operations import WorkspaceError
from modules.workspaces.queries import workspace_read_spec_in_uow
from modules.workspaces.workfiles import _read_receipt, _storage_id
from modules.workspaces.workspace_views import file_parent
from packages.contracts.workspaces.files import (
    FileContentView,
    FileTreeEntry,
    FileTreeView,
    MAX_ARCHIVE_BYTES,
    MAX_ARCHIVE_FILES,
    MAX_TEXT_PREVIEW_BYTES,
    MAX_TREE_ENTRIES,
)
from packages.contracts.workspaces.git import (
    MAX_FILE_BYTES,
    WorkspaceManifest,
    WorkspaceReadSpec,
    content_digest,
    workspace_path,
)

_HASH_VERIFY_LIMIT = 2 * 1024 * 1024
_PROBE_BYTES = 8192
_PIN = os.O_PATH | os.O_NOFOLLOW | os.O_CLOEXEC
_READ = os.O_RDONLY | os.O_CLOEXEC | os.O_NONBLOCK


def _validate_rel_path(path: str, *, allow_root: bool) -> str:
    cleaned = path.strip("/") if allow_root and path == "/" else path
    try:
        return workspace_path(cleaned, allow_root=allow_root)
    except ValueError:
        raise WorkspaceError("workspace_path_invalid", status_code=422) from None


def _resolve_registration(engineering_registration):
    reg = engineering_registration if engineering_registration is not None else engineering_registry.load_registration()
    if reg is None:
        raise WorkspaceError("workspace_reader_unavailable", status_code=503)
    return reg


def _open_verified_workspace(root: int, spec: WorkspaceReadSpec):
    storage_id = _storage_id(spec.binding)
    initial = _read_receipt(root, storage_id)
    excluded = {"workspace_revision", "write_generation"}
    if (
        initial.operation_id != spec.materialization_operation_id
        or initial.binding.model_dump(exclude=excluded) != spec.binding.model_dump(exclude=excluded)
    ):
        raise WorkspaceFileError("workspace_binding_mismatch")
    if spec.binding.workspace_revision < initial.binding.workspace_revision:
        raise WorkspaceFileError("workspace_revision_stale")
    if spec.binding.write_generation < initial.binding.write_generation:
        raise WorkspaceFileError("workspace_generation_stale")
    return initial


def _read_sample(parent_fd: int, leaf: str, limit: int, device: int) -> bytes:
    """对大文件仅安全读取前 limit 字节做二进制/文本嗅探，绝不加载整文件到内存。"""
    pinned, descriptor = -1, -1
    try:
        pinned = os.open(leaf, _PIN, dir_fd=parent_fd)
        info = os.fstat(pinned)
        check_trusted_stat(info, directory=False, device=device)
        descriptor = os.open(f"/proc/self/fd/{pinned}", _READ)
        buf = bytearray()
        while len(buf) < limit:
            chunk = os.read(descriptor, limit - len(buf))
            if not chunk:
                break
            buf.extend(chunk)
        return bytes(buf)
    except OSError:
        raise WorkspaceFileError("storage_file_unavailable") from None
    finally:
        if descriptor >= 0:
            os.close(descriptor)
        if pinned >= 0:
            os.close(pinned)


def list_workspace_dir(
    workspace_root: str | Path,
    spec: WorkspaceReadSpec,
    *,
    path: str = "",
) -> FileTreeView:
    """共享锁下按单目录 os.listdir/stat 懒加载工作区目录，并对照基线 manifest 标注增删改。"""
    rel_path = _validate_rel_path(path, allow_root=True)
    storage = PrivateRoot(workspace_root)
    try:
        with storage.shared() as root:
            initial = _open_verified_workspace(root, spec)
            with directory_at(root, initial.storage_id) as stored:
                manifest_stat = os.stat("manifest.json", dir_fd=stored, follow_symlinks=False)
                baseline = WorkspaceManifest.model_validate_json(
                    read_regular(stored, "manifest.json", 32 * 1024 * 1024)
                )
                base_map = {item.path: item for item in baseline.files}
                base_dir_prefixes = {
                    "/".join(item.path.split("/")[:idx])
                    for item in baseline.files
                    for idx in range(1, len(item.path.split("/")))
                }
                with directory_at(stored, "files") as files_fd:
                    device = os.fstat(files_fd).st_dev
                    if rel_path:
                        try:
                            dir_ctx = directory_at(files_fd, rel_path)
                        except WorkspaceFileError:
                            raise WorkspaceError("workspace_path_not_found", status_code=404) from None
                    else:
                        dir_ctx = None

                    def _scan_dir(target_fd: int) -> tuple[list[FileTreeEntry], bool]:
                        seen_names: set[str] = set()
                        raw_items: list[FileTreeEntry] = []
                        try:
                            names = os.listdir(target_fd)
                        except OSError:
                            raise WorkspaceError("workspace_path_not_found", status_code=404) from None
                        for name in names:
                            if name.casefold() == ".git" or name.startswith(".tmp-qe-"):
                                continue
                            entry_path = f"{rel_path}/{name}" if rel_path else name
                            try:
                                workspace_path(entry_path)
                            except ValueError:
                                continue
                            try:
                                info = os.stat(name, dir_fd=target_fd, follow_symlinks=False)
                            except FileNotFoundError:
                                continue
                            seen_names.add(name)
                            sensitive = secret_context_path(entry_path)
                            if stat.S_ISDIR(info.st_mode):
                                change = "unmodified" if entry_path in base_dir_prefixes else "added"
                                raw_items.append(FileTreeEntry(
                                    name=name,
                                    path=entry_path,
                                    kind="directory",
                                    size_bytes=None,
                                    mode="40000",
                                    is_sensitive=sensitive,
                                    change_status=change,
                                ))
                            elif stat.S_ISLNK(info.st_mode):
                                raw_items.append(FileTreeEntry(
                                    name=name,
                                    path=entry_path,
                                    kind="symlink",
                                    size_bytes=None,
                                    mode="120000",
                                    is_sensitive=sensitive,
                                    change_status=None,
                                ))
                            elif stat.S_ISREG(info.st_mode):
                                mode = "100755" if info.st_mode & 0o111 else "100644"
                                base_entry = base_map.get(entry_path)
                                if base_entry is None:
                                    change = "added"
                                elif base_entry.size_bytes != info.st_size or base_entry.mode != mode:
                                    change = "modified"
                                elif info.st_mtime_ns <= manifest_stat.st_mtime_ns:
                                    change = "unmodified"
                                elif not sensitive and info.st_size <= _HASH_VERIFY_LIMIT:
                                    try:
                                        current_bytes = read_regular(target_fd, name, _HASH_VERIFY_LIMIT)
                                        change = (
                                            "unmodified"
                                            if content_digest(current_bytes) == base_entry.content_digest
                                            else "modified"
                                        )
                                    except WorkspaceFileError:
                                        change = "modified"
                                else:
                                    change = "modified"
                                raw_items.append(FileTreeEntry(
                                    name=name,
                                    path=entry_path,
                                    kind="file",
                                    size_bytes=info.st_size,
                                    mode=mode,
                                    is_sensitive=sensitive,
                                    change_status=change,
                                ))
                        # 补充当前目录下相对基线已被删除的文件条目。
                        prefix_slash = f"{rel_path}/" if rel_path else ""
                        for base_path, base_entry in base_map.items():
                            if prefix_slash:
                                if not base_path.startswith(prefix_slash):
                                    continue
                                remainder = base_path[len(prefix_slash):]
                            else:
                                remainder = base_path
                            if "/" in remainder or remainder in seen_names:
                                continue
                            raw_items.append(FileTreeEntry(
                                name=remainder,
                                path=base_path,
                                kind="file",
                                size_bytes=base_entry.size_bytes,
                                mode=base_entry.mode,
                                is_sensitive=secret_context_path(base_path),
                                change_status="deleted",
                            ))

                        raw_items.sort(key=lambda item: (0 if item.kind == "directory" else 1, item.name.casefold(), item.name))
                        truncated = len(raw_items) > MAX_TREE_ENTRIES
                        return raw_items[:MAX_TREE_ENTRIES], truncated

                    if dir_ctx is not None:
                        try:
                            with dir_ctx as target_fd:
                                check_trusted_stat(os.fstat(target_fd), directory=True, device=device)
                                entries, truncated = _scan_dir(target_fd)
                        except WorkspaceFileError:
                            raise WorkspaceError("workspace_path_not_found", status_code=404) from None
                    else:
                        entries, truncated = _scan_dir(files_fd)

                    return FileTreeView(
                        root_path=rel_path,
                        ref=f"rev-{spec.binding.workspace_revision}",
                        commit=spec.binding.base_commit,
                        entries=tuple(entries),
                        truncated=truncated,
                    )
    except WorkspaceFileError as error:
        raise WorkspaceError(error.code, status_code=409) from None
    finally:
        storage.close()


def read_workspace_entry(
    workspace_root: str | Path,
    spec: WorkspaceReadSpec,
    *,
    path: str,
    max_bytes: int | None = None,
) -> FileContentView:
    """共享锁下读取单个工作区文件的分类预览；敏感路径不读正文，图片/二进制指引走 /raw。"""
    rel_path = _validate_rel_path(path, allow_root=False)
    ref_label = f"rev-{spec.binding.workspace_revision}"
    storage = PrivateRoot(workspace_root)
    try:
        with storage.shared() as root:
            initial = _open_verified_workspace(root, spec)
            with directory_at(root, initial.storage_id) as stored, directory_at(stored, "files") as files_fd:
                device = os.fstat(files_fd).st_dev
                try:
                    with file_parent(files_fd, rel_path) as (parent_fd, leaf):
                        try:
                            info = os.stat(leaf, dir_fd=parent_fd, follow_symlinks=False)
                        except FileNotFoundError:
                            raise WorkspaceError("workspace_file_not_found", status_code=404) from None
                        if stat.S_ISDIR(info.st_mode):
                            raise WorkspaceError("workspace_path_is_directory", status_code=422)
                        if not stat.S_ISREG(info.st_mode):
                            raise WorkspaceError("workspace_entry_not_readable", status_code=422)
                        check_trusted_stat(info, directory=False, device=device)
                        size_bytes = info.st_size
                        if secret_context_path(rel_path):
                            return classify_file_content(
                                path=rel_path,
                                size_bytes=size_bytes,
                                raw=None,
                                ref=ref_label,
                                commit=spec.binding.base_commit,
                                editable=False,
                                workspace_revision=spec.binding.workspace_revision,
                                write_generation=spec.binding.write_generation,
                            )
                        if is_image_extension(rel_path) or is_known_binary_extension(rel_path):
                            small_raw = (
                                read_regular(parent_fd, leaf, MAX_TEXT_PREVIEW_BYTES)
                                if size_bytes <= MAX_TEXT_PREVIEW_BYTES
                                else None
                            )
                            return classify_file_content(
                                path=rel_path,
                                size_bytes=size_bytes,
                                raw=small_raw,
                                ref=ref_label,
                                commit=spec.binding.base_commit,
                                editable=False,
                                workspace_revision=spec.binding.workspace_revision,
                                write_generation=spec.binding.write_generation,
                            )
                        if size_bytes > MAX_TEXT_PREVIEW_BYTES:
                            sample = _read_sample(parent_fd, leaf, _PROBE_BYTES, device)
                            return classify_file_content(
                                path=rel_path,
                                size_bytes=size_bytes,
                                raw=sample,
                                ref=ref_label,
                                commit=spec.binding.base_commit,
                                editable=False,
                                workspace_revision=spec.binding.workspace_revision,
                                write_generation=spec.binding.write_generation,
                            )
                        raw = read_regular(parent_fd, leaf, MAX_TEXT_PREVIEW_BYTES)
                        return classify_file_content(
                            path=rel_path,
                            size_bytes=len(raw),
                            raw=raw,
                            ref=ref_label,
                            commit=spec.binding.base_commit,
                            max_bytes=max_bytes,
                            editable=True,
                            workspace_revision=spec.binding.workspace_revision,
                            write_generation=spec.binding.write_generation,
                        )
                except WorkspaceFileError as error:
                    if error.code == "storage_path_unavailable":
                        raise WorkspaceError("workspace_file_not_found", status_code=404) from None
                    raise
    except WorkspaceFileError as error:
        raise WorkspaceError(error.code, status_code=409) from None
    finally:
        storage.close()


def open_workspace_entry_raw(
    workspace_root: str | Path,
    spec: WorkspaceReadSpec,
    *,
    path: str,
) -> RawFileStream:
    """共享锁下安全读取工作区原始文件流（支持图片与二进制预览/下载，拦截敏感路径）。"""
    rel_path = _validate_rel_path(path, allow_root=False)
    if secret_context_path(rel_path):
        raise WorkspaceError("workspace_code_secret_path", status_code=403)
    storage = PrivateRoot(workspace_root)
    try:
        with storage.shared() as root:
            initial = _open_verified_workspace(root, spec)
            with directory_at(root, initial.storage_id) as stored, directory_at(stored, "files") as files_fd:
                device = os.fstat(files_fd).st_dev
                try:
                    with file_parent(files_fd, rel_path) as (parent_fd, leaf):
                        try:
                            info = os.stat(leaf, dir_fd=parent_fd, follow_symlinks=False)
                        except FileNotFoundError:
                            raise WorkspaceError("workspace_file_not_found", status_code=404) from None
                        if stat.S_ISDIR(info.st_mode):
                            raise WorkspaceError("workspace_path_is_directory", status_code=422)
                        if not stat.S_ISREG(info.st_mode):
                            raise WorkspaceError("workspace_entry_not_readable", status_code=422)
                        check_trusted_stat(info, directory=False, device=device)
                        if info.st_size > MAX_FILE_BYTES:
                            raise WorkspaceError("workspace_code_file_too_large", status_code=422)
                        raw = read_regular(parent_fd, leaf, MAX_FILE_BYTES)
                except WorkspaceFileError as error:
                    if error.code == "storage_path_unavailable":
                        raise WorkspaceError("workspace_file_not_found", status_code=404) from None
                    if error.code == "storage_file_too_large":
                        raise WorkspaceError("workspace_code_file_too_large", status_code=422) from None
                    raise
    except WorkspaceFileError as error:
        raise WorkspaceError(error.code, status_code=409) from None
    finally:
        storage.close()

    spooled: tempfile.SpooledTemporaryFile[bytes] = tempfile.SpooledTemporaryFile(max_size=2 * 1024 * 1024)
    spooled.write(raw)
    spooled.seek(0)
    return RawFileStream(
        stream=spooled,
        mime_type=guess_mime_type(rel_path),
        size_bytes=len(raw),
        filename=rel_path.rsplit("/", 1)[-1],
    )


def stream_workspace_dir_archive(
    workspace_root: str | Path,
    spec: WorkspaceReadSpec,
    *,
    path: str = "",
) -> RawFileStream:
    """共享锁下打包工作区或子目录为 ZIP 字节流，自动排除 .git、软链与敏感路径。"""
    rel_path = _validate_rel_path(path, allow_root=True)
    spooled: tempfile.SpooledTemporaryFile[bytes] = tempfile.SpooledTemporaryFile(max_size=4 * 1024 * 1024)
    storage = PrivateRoot(workspace_root)
    try:
        with storage.shared() as root:
            initial = _open_verified_workspace(root, spec)
            with directory_at(root, initial.storage_id) as stored, directory_at(stored, "files") as files_fd:
                device = os.fstat(files_fd).st_dev
                file_count = 0
                total_bytes = 0

                def _write_zip_file(zf: zipfile.ZipFile, parent_fd: int, leaf: str, arc_path: str, info: os.stat_result):
                    nonlocal file_count, total_bytes
                    file_count += 1
                    if file_count > MAX_ARCHIVE_FILES:
                        raise WorkspaceError("archive_file_limit_exceeded", status_code=422)
                    remaining = MAX_ARCHIVE_BYTES - total_bytes
                    if info.st_size > min(MAX_FILE_BYTES, remaining):
                        raise WorkspaceError("archive_size_limit_exceeded", status_code=422)
                    data = read_regular(parent_fd, leaf, min(MAX_FILE_BYTES, remaining))
                    total_bytes += len(data)
                    if total_bytes > MAX_ARCHIVE_BYTES:
                        raise WorkspaceError("archive_size_limit_exceeded", status_code=422)
                    zinfo = zipfile.ZipInfo(filename=arc_path, date_time=(2026, 1, 1, 0, 0, 0))
                    zinfo.compress_type = zipfile.ZIP_DEFLATED
                    unix_mode = 0o100755 if info.st_mode & 0o111 else 0o100644
                    zinfo.external_attr = unix_mode << 16
                    zf.writestr(zinfo, data)

                def _walk_dir(zf: zipfile.ZipFile, dir_fd: int, arc_prefix: str, full_prefix: str, depth: int):
                    if depth > 32:
                        return
                    for name in sorted(os.listdir(dir_fd)):
                        if name.casefold() == ".git" or name.startswith(".tmp-qe-"):
                            continue
                        full_path = f"{full_prefix}/{name}" if full_prefix else name
                        arc_path = f"{arc_prefix}/{name}" if arc_prefix else name
                        try:
                            workspace_path(full_path)
                        except ValueError:
                            continue
                        if secret_context_path(full_path):
                            continue
                        try:
                            info = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
                        except FileNotFoundError:
                            continue
                        if stat.S_ISDIR(info.st_mode):
                            check_trusted_stat(info, directory=True, device=device)
                            with directory_at(dir_fd, name) as child_fd:
                                _walk_dir(zf, child_fd, arc_path, full_path, depth + 1)
                        elif stat.S_ISREG(info.st_mode):
                            check_trusted_stat(info, directory=False, device=device)
                            _write_zip_file(zf, dir_fd, name, arc_path, info)

                with zipfile.ZipFile(spooled, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
                    if rel_path:
                        try:
                            with file_parent(files_fd, rel_path) as (parent_fd, leaf):
                                try:
                                    info = os.stat(leaf, dir_fd=parent_fd, follow_symlinks=False)
                                except FileNotFoundError:
                                    raise WorkspaceError("workspace_path_not_found", status_code=404) from None
                                if stat.S_ISDIR(info.st_mode):
                                    check_trusted_stat(info, directory=True, device=device)
                                    with directory_at(parent_fd, leaf) as sub_fd:
                                        _walk_dir(zf, sub_fd, "", rel_path, 0)
                                    label = leaf
                                elif stat.S_ISREG(info.st_mode):
                                    if secret_context_path(rel_path):
                                        raise WorkspaceError("workspace_code_secret_path", status_code=403)
                                    check_trusted_stat(info, directory=False, device=device)
                                    _write_zip_file(zf, parent_fd, leaf, leaf, info)
                                    label = leaf
                                else:
                                    raise WorkspaceError("workspace_entry_not_readable", status_code=422)
                        except WorkspaceFileError as error:
                            if error.code == "storage_path_unavailable":
                                raise WorkspaceError("workspace_path_not_found", status_code=404) from None
                            raise
                    else:
                        _walk_dir(zf, files_fd, "", "", 0)
                        label = spec.binding.workspace_id
                filename = f"{label}-rev{spec.binding.workspace_revision}.zip"
    except WorkspaceFileError as error:
        spooled.close()
        raise WorkspaceError(error.code, status_code=409) from None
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


def _read_spec(control_engine, actor, workspace_id: str) -> WorkspaceReadSpec:
    with UnitOfWork(control_engine) as uow:
        return workspace_read_spec_in_uow(uow, actor, workspace_id)


def list_workspace_tree(
    control_engine,
    actor,
    workspace_id: str,
    *,
    path: str = "",
    engineering_registration=None,
) -> FileTreeView:
    spec = _read_spec(control_engine, actor, workspace_id)
    reg = _resolve_registration(engineering_registration)
    try:
        with engineering_registry.EngineeringRegistry(reg).admit(0, shared=True) as storage:
            return list_workspace_dir(storage.workspace_root, spec, path=path)
    except (engineering_registry.DevelopmentStorageError, engineering_registry.EngineeringRegistryError):
        raise WorkspaceError("workspace_reader_unavailable", status_code=503) from None


def read_workspace_file(
    control_engine,
    actor,
    workspace_id: str,
    *,
    path: str,
    max_bytes: int | None = None,
    engineering_registration=None,
) -> FileContentView:
    spec = _read_spec(control_engine, actor, workspace_id)
    reg = _resolve_registration(engineering_registration)
    try:
        with engineering_registry.EngineeringRegistry(reg).admit(0, shared=True) as storage:
            return read_workspace_entry(storage.workspace_root, spec, path=path, max_bytes=max_bytes)
    except (engineering_registry.DevelopmentStorageError, engineering_registry.EngineeringRegistryError):
        raise WorkspaceError("workspace_reader_unavailable", status_code=503) from None


def open_workspace_raw(
    control_engine,
    actor,
    workspace_id: str,
    *,
    path: str,
    engineering_registration=None,
) -> RawFileStream:
    spec = _read_spec(control_engine, actor, workspace_id)
    reg = _resolve_registration(engineering_registration)
    try:
        with engineering_registry.EngineeringRegistry(reg).admit(0, shared=True) as storage:
            return open_workspace_entry_raw(storage.workspace_root, spec, path=path)
    except (engineering_registry.DevelopmentStorageError, engineering_registry.EngineeringRegistryError):
        raise WorkspaceError("workspace_reader_unavailable", status_code=503) from None


def stream_workspace_archive(
    control_engine,
    actor,
    workspace_id: str,
    *,
    path: str = "",
    engineering_registration=None,
) -> RawFileStream:
    spec = _read_spec(control_engine, actor, workspace_id)
    reg = _resolve_registration(engineering_registration)
    try:
        with engineering_registry.EngineeringRegistry(reg).admit(0, shared=True) as storage:
            return stream_workspace_dir_archive(storage.workspace_root, spec, path=path)
    except (engineering_registry.DevelopmentStorageError, engineering_registry.EngineeringRegistryError):
        raise WorkspaceError("workspace_reader_unavailable", status_code=503) from None
