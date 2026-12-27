"""Low-level bare Git storage primitives (loose objects, trees, bare init) and safe repo file reads."""

from contextlib import contextmanager
import hashlib
import os
from pathlib import Path
import stat
import zlib

from modules.common.errors import WorkspaceFileError
from modules.common.safe_paths import directory_at, exists_at, read_regular, write_new_file
from packages.contracts.workspaces.git import RegisteredGitSource


def sha256_digest(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


@contextmanager
def open_root(repository: str | Path):
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_CLOEXEC", 0)
    fd = os.open(Path(repository).resolve(), flags)
    try:
        yield fd
    finally:
        os.close(fd)


def read_public_file(root_fd: int, relative: str, max_bytes: int = 1024 * 1024) -> bytes:
    parts = [part for part in relative.strip("/").split("/") if part]
    if not parts or any(part in {".", ".."} for part in parts):
        raise ValueError("invalid_public_file_path")
    dir_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    file_flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0)
    device = os.fstat(root_fd).st_dev
    current = os.dup(root_fd)
    try:
        for part in parts[:-1]:
            nxt = os.open(part, dir_flags, dir_fd=current)
            os.close(current)
            current = nxt
            info = os.fstat(current)
            if not stat.S_ISDIR(info.st_mode) or info.st_dev != device:
                raise ValueError("invalid_public_directory")
        file_fd = os.open(parts[-1], file_flags, dir_fd=current)
        with os.fdopen(file_fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_dev != device or info.st_size > max_bytes:
                raise ValueError("invalid_public_file")
            data = stream.read(max_bytes + 1)
            if len(data) > max_bytes:
                raise ValueError("public_file_too_large")
            return data
    finally:
        os.close(current)


def initialize_bare(directory: int, source: RegisteredGitSource) -> None:
    config = b"[core]\nrepositoryformatversion = 0\nfilemode = true\nbare = true\n"
    if source.object_format == "sha256":
        config = config.replace(b"repositoryformatversion = 0", b"repositoryformatversion = 1")
        config += b"[extensions]\nobjectformat = sha256\n"
    write_new_file(directory, "config", config)
    write_new_file(directory, "HEAD", f"ref: {source.target_branch}\n".encode("utf-8"))
    for path in ("objects", "refs/heads"):
        with directory_at(directory, path, create=True):
            pass


def write_git_object(directory: int, kind: str, data: bytes, object_format: str = "sha1") -> str:
    if object_format not in {"sha1", "sha256"} or kind not in {"blob", "tree", "commit"}:
        raise WorkspaceFileError("git_object_format_mismatch")
    raw = f"{kind} {len(data)}\0".encode("ascii") + data
    oid = hashlib.new(object_format, raw).hexdigest()
    compressed = zlib.compress(raw)
    with directory_at(directory, "objects/" + oid[:2], create=True) as objects:
        if exists_at(objects, oid[2:]):
            decoder = zlib.decompressobj()
            try:
                existing = decoder.decompress(read_regular(objects, oid[2:], len(raw) * 2 + 1024), len(raw) + 1)
            except zlib.error:
                raise WorkspaceFileError("source_import_object_conflict") from None
            if existing != raw or not decoder.eof or decoder.unused_data or decoder.unconsumed_tail:
                raise WorkspaceFileError("source_import_object_conflict")
        else:
            write_new_file(objects, oid[2:], compressed)
    return oid


def write_tree(directory: int, files, object_format: str = "sha1") -> str:
    root = {}
    for entry in files:
        node, parts = root, entry.path.split("/")
        for part in parts[:-1]:
            node = node.setdefault(part, {})
        node[parts[-1]] = entry

    def emit(node):
        entries = []
        ordered = sorted(
            node.items(),
            key=lambda item: (item[0] + ("/" if isinstance(item[1], dict) else "")).encode("utf-8"),
        )
        for name, value in ordered:
            mode, oid = ("40000", emit(value)) if isinstance(value, dict) else (value.mode, value.blob_id)
            entries.append(mode.encode("ascii") + b" " + name.encode("utf-8") + b"\0" + bytes.fromhex(oid))
        return write_git_object(directory, "tree", b"".join(entries), object_format)

    return emit(root)
