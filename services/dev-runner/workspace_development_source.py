"""Current Workspace source identity from the controlled, mutable file view."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from modules.workspaces.safe_paths import PrivateRoot, WorkspaceFileError, directory_at, read_regular
from modules.workspaces.workspace_views import observe
from packages.contracts.p1.migration_chain import (
    NOTES_TITLE_PATH, REFERENCE_CHAIN, REFERENCE_MIGRATION_FILES, MigrationRevision, read_notes_title_revision,
)
from packages.contracts.p1.workspace_git import WorkspaceManifest

from .backend_build_inputs import MAX_SOURCE_FILE_BYTES, SOURCE_DIGESTS
from .workspace_development_inputs import workspace_storage_id
from .toolchain import ProbeFailure

RUNTIME_DIRECTORY = "runtime-environments"
MIGRATION_DIGEST_FILE = "migration-digest"


@dataclass(frozen=True)
class WorkspaceSourceObservation:
    manifest_digest: str
    source_path: str
    file_count: int
    total_bytes: int
    migration: MigrationRevision | None = None


def _notes_migration(files: int, manifest: WorkspaceManifest) -> MigrationRevision:
    digests = {item.path: item.content_digest for item in manifest.files
               if item.path.startswith("backend/migrations/") or item.path == "backend/alembic.ini"}
    title_digest = digests.pop(NOTES_TITLE_PATH, None)
    if digests != REFERENCE_MIGRATION_FILES | {"backend/alembic.ini": SOURCE_DIGESTS["alembic.ini"]}:
        raise ProbeFailure("workspace_development_migration_files_mismatch")
    if title_digest is None:
        return REFERENCE_CHAIN[-1]
    try:
        revision = read_notes_title_revision(read_regular(files, NOTES_TITLE_PATH, MAX_SOURCE_FILE_BYTES))
    except (SyntaxError, ValueError):
        raise ProbeFailure("workspace_development_migration_invalid") from None
    if revision.digest != title_digest:
        raise ProbeFailure("workspace_development_migration_files_mismatch")
    return revision


def observe_workspace_source(storage, binding, *, resolve_migration=False,
                             existing_environment_id: str | None = None) -> WorkspaceSourceObservation:
    """Observe actual live bytes under the same short workspace lock as writes."""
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
                migration = _notes_migration(files, current.manifest) if resolve_migration else None
                if existing_environment_id and migration and migration.path == NOTES_TITLE_PATH:
                    # 两版 0003 同名，原库只能继续使用创建时的脚本。
                    path = f"{RUNTIME_DIRECTORY}/{existing_environment_id}/{MIGRATION_DIGEST_FILE}"
                    if read_regular(root_fd, path, 128) != migration.digest.encode("ascii"):
                        raise ProbeFailure("workspace_development_migration_script_changed")
        storage.observe()
        return WorkspaceSourceObservation(
            manifest_digest=current.digest, source_path=source,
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
