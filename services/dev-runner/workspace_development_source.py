"""从工作区受控文件视图观测当前源码摘要与可选迁移链。"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from modules.common.safe_paths import PrivateRoot, directory_at, exists_at, read_regular
from modules.common.errors import WorkspaceFileError
from modules.workspaces.workspace_views import observe
from packages.contracts.releases.migrations import (
    MigrationRevision,
    is_revision_script,
    order_migration_chain,
    read_migration_revision,
)
from packages.contracts.workspaces.git import MAX_FILE_BYTES, WorkspaceManifest

from modules.builds.toolchain import ProbeFailure
from .workspace_development_inputs import workspace_storage_id

RUNTIME_DIRECTORY = "runtime-environments"
MIGRATION_DIGEST_FILE = "migration-digest"


@dataclass(frozen=True)
class WorkspaceSourceObservation:
    manifest_digest: str
    source_path: str
    file_count: int
    total_bytes: int
    migration: MigrationRevision | None = None


def _linear_migration(files: int, manifest: WorkspaceManifest) -> MigrationRevision | None:
    script_items = [item for item in manifest.files if is_revision_script(item.path)]
    if not script_items:
        return None
    revisions: list[MigrationRevision] = []
    for item in script_items:
        try:
            revision = read_migration_revision(item.path, read_regular(files, item.path, MAX_FILE_BYTES))
        except (SyntaxError, UnicodeDecodeError, ValueError):
            return None
        if revision.digest != item.content_digest:
            raise ProbeFailure("workspace_development_migration_files_mismatch")
        revisions.append(revision)
    try:
        chain = order_migration_chain(tuple(revisions))
    except ValueError:
        return None
    return chain[-1]


def observe_workspace_source(
    storage,
    binding,
    *,
    resolve_migration: bool = False,
    existing_environment_id: str | None = None,
) -> WorkspaceSourceObservation:
    """在工作区独占锁下观测实际源码字节与摘要。"""
    root = None
    files = -1
    try:
        storage.observe()
        root = PrivateRoot(storage.workspace_root)
        workspace_id = workspace_storage_id(binding)
        with root.exclusive() as root_fd, directory_at(root_fd, workspace_id) as workspace_fd:
            with directory_at(workspace_fd, "files") as files_fd:
                files = os.dup(files_fd)
                expected = str(Path(storage.workspace_root) / workspace_id / "files")
                source = os.readlink(f"/proc/self/fd/{files}")
                if source != expected:
                    raise ProbeFailure("workspace_development_source_path_mismatch")
                current = observe(files)
                migration = _linear_migration(files, current.manifest) if resolve_migration else None
                if existing_environment_id and migration:
                    path = f"{RUNTIME_DIRECTORY}/{existing_environment_id}/{MIGRATION_DIGEST_FILE}"
                    if (
                        exists_at(root_fd, path)
                        and read_regular(root_fd, path, 128) != migration.digest.encode("ascii")
                    ):
                        raise ProbeFailure("workspace_development_migration_script_changed")
        storage.observe()
        return WorkspaceSourceObservation(
            manifest_digest=current.digest,
            source_path=source,
            file_count=len(current.manifest.files),
            total_bytes=sum(item.size_bytes for item in current.manifest.files),
            migration=migration,
        )
    except ProbeFailure:
        raise
    except (WorkspaceFileError, OSError, ValueError, AttributeError):
        raise ProbeFailure("workspace_development_source_observation_failed") from None
    finally:
        if files >= 0:
            os.close(files)
        if root is not None:
            root.close()
