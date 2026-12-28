"""Git identities and initial file receipts; these grant no authority."""

import hashlib
import re
from typing import Annotated, Literal

import rfc8785
from pydantic import AfterValidator, Field, field_validator, model_validator

from packages.contracts.common.primitives import Contract, Digest, Identifier, Revision
from packages.contracts.common.references import UtcTimestamp

GitObjectId = Annotated[str, Field(pattern=r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")]
StorageId = Annotated[str, Field(pattern=r"^[a-z]+-[0-9a-f]{64}$")]
MAX_FILES = 20000
MAX_FILE_BYTES = 32 * 1024 * 1024
MAX_SOURCE_BYTES = 256 * 1024 * 1024
_WINDOWS_DEVICES = {"con", "prn", "aux", "nul", *(f"{kind}{n}" for kind in ("com", "lpt") for n in range(1, 10))}


def workspace_path(value: str, *, allow_root: bool = False) -> str:
    """Canonical, portable relative paths; filesystem checks remain mandatory."""
    if value == "" and allow_root:
        return value
    if (not isinstance(value, str) or not value or len(value.encode("utf-8")) > 1024
            or any(ord(char) < 32 or ord(char) == 127 for char in value)
            or any(char in value for char in '\\:<>"|?*')):
        raise ValueError("workspace_path_invalid")
    parts = value.split("/")
    if len(parts) > 32 or any(
        part in {"", ".", ".."} or part.casefold() == ".git"
        or part.endswith((".", " ")) or len(part.encode("utf-8")) > 255
        or part.split(".", 1)[0].casefold() in _WINDOWS_DEVICES for part in parts
    ):
        raise ValueError("workspace_path_invalid")
    return value


WritablePath = Annotated[str, AfterValidator(workspace_path)]


def git_branch_ref(value: str) -> str:
    if (not isinstance(value, str) or not 12 <= len(value) <= 200
            or not value.startswith("refs/heads/") or value.endswith(("/", "."))
            or ".." in value or "@{" in value
            or re.search(r"[\x00-\x20\x7f~^:?*\[\\]", value)
            or any(not part or part.startswith(".") or part.endswith(".lock")
                   for part in value.split("/"))):
        raise ValueError("git_target_branch_invalid")
    return value


def safe_symlink_target(path: str, target: str, *, root_prefix: str = "") -> str:
    """校验仓内相对软链目标不逃出根目录且不指向 .git。"""
    if (
        not isinstance(target, str)
        or not target
        or len(target.encode("utf-8")) > 4096
        or "\x00" in target
        or target.startswith(("/", "\\"))
        or "\\" in target
        or re.match(r"^[A-Za-z]:", target)
        or any(ord(char) < 32 or ord(char) == 127 for char in target)
    ):
        raise ValueError("git_entry_type_unsupported")
    full_path = f"{root_prefix}/{path}" if root_prefix else path
    parts = full_path.split("/")[:-1]
    for segment in target.split("/"):
        if segment in {"", "."}:
            continue
        if segment == "..":
            if not parts:
                raise ValueError("git_entry_type_unsupported")
            parts.pop()
            continue
        if segment.casefold() == ".git":
            raise ValueError("git_entry_type_unsupported")
        parts.append(segment)
    return target


WORKSPACE_GIT_SCHEMA = "workspace-git-r1"
WORKSPACE_MANIFEST_SCHEMA = "workspace-manifest-r1"
WORKSPACE_OPERATION_SCHEMA = "workspace-operation-r1"
WORKSPACE_FILE_OPERATION_SCHEMA = "workspace-file-operation-r1"


class RegisteredGitSource(Contract):
    schema_revision: Literal["workspace-git-r1"] = WORKSPACE_GIT_SCHEMA
    project_id: Identifier
    source_id: Identifier
    source_revision: Revision
    kind: Literal["managed_bare", "external"]
    target_branch: str = Field(min_length=12, max_length=200)
    source_prefix: str = ""
    object_format: Literal["sha1", "sha256"]
    access_mode: Literal["read_only", "read_write"]

    @field_validator("source_prefix")
    @classmethod
    def check_prefix(cls, value: str) -> str:
        return workspace_path(value, allow_root=True)

    @field_validator("target_branch")
    @classmethod
    def check_branch(cls, value: str) -> str:
        return git_branch_ref(value)


class WorkspaceBinding(Contract):
    workspace_id: Identifier
    project_id: Identifier
    task_id: Identifier
    work_item_id: Identifier
    owner_user_id: Identifier
    source_id: Identifier
    source_revision: Revision
    source_revision_id: Identifier
    base_commit: GitObjectId
    workspace_revision: Revision
    write_generation: Revision


class WorkspaceFiles(Contract):
    """Immutable receipt for the initial bytes, not current mutable view evidence."""

    binding: WorkspaceBinding
    operation_id: Identifier
    storage_id: StorageId
    manifest_digest: Digest
    file_count: int = Field(strict=True, ge=0, le=MAX_FILES)
    total_bytes: int = Field(strict=True, ge=0, le=MAX_SOURCE_BYTES)


CandidateKind = Literal["workspace_candidate", "integration_candidate"]


class CandidateSnapshot(Contract):
    binding: WorkspaceBinding
    source_revision_id: Identifier
    candidate_kind: CandidateKind = "workspace_candidate"
    candidate_id: Identifier
    candidate_commit: GitObjectId
    parent_commit: GitObjectId
    freeze_operation_id: Identifier
    storage_id: StorageId
    manifest_digest: Digest

    @model_validator(mode="after")
    def check_object_format(self):
        if len({len(self.binding.base_commit), len(self.candidate_commit), len(self.parent_commit)}) != 1:
            raise ValueError("git_object_format_mismatch")
        if self.source_revision_id != self.binding.source_revision_id:
            raise ValueError("candidate_source_revision_mismatch")
        return self


class WorkspaceFile(Contract):
    path: str
    mode: Literal["100644", "100755"]
    size_bytes: int = Field(strict=True, ge=0, le=MAX_FILE_BYTES)
    content_digest: Digest

    @field_validator("path")
    @classmethod
    def check_path(cls, value: str) -> str:
        return workspace_path(value)


class GitFile(WorkspaceFile):
    blob_id: GitObjectId


def _check_unique_paths(paths) -> None:
    seen, directories = set(), set()
    for raw_path in paths:
        path = raw_path.casefold()
        parents = {path[:index] for index, char in enumerate(path) if char == "/"}
        if path in seen or path in directories or parents.intersection(seen):
            raise ValueError("duplicate_source_path")
        seen.add(path)
        directories.update(parents)


def _check_file_paths(files: tuple[WorkspaceFile, ...]) -> None:
    _check_unique_paths(item.path for item in files)
    if sum(item.size_bytes for item in files) > MAX_SOURCE_BYTES:
        raise ValueError("source_bytes_exceeded")


class WorkspaceManifest(Contract):
    schema_revision: Literal["workspace-manifest-r1"] = WORKSPACE_MANIFEST_SCHEMA
    files: tuple[WorkspaceFile, ...] = Field(max_length=MAX_FILES)

    @model_validator(mode="after")
    def check_files(self):
        _check_file_paths(self.files)
        return self


def manifest_bytes(files: tuple[WorkspaceFile, ...]) -> bytes:
    entries = [item.model_dump(exclude={"blob_id"}) for item in files]
    entries.sort(key=lambda item: item["path"].encode("utf-8"))
    return rfc8785.dumps({"schema_revision": WORKSPACE_MANIFEST_SCHEMA, "files": entries})


def content_digest(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


class SourceTree(Contract):
    source: RegisteredGitSource
    commit: GitObjectId
    tree_id: GitObjectId
    files: tuple[GitFile, ...] = Field(max_length=MAX_FILES)
    manifest_digest: Digest
    submodules: dict[str, GitObjectId] = Field(default_factory=dict, max_length=1024)
    symlinks: dict[str, str] = Field(default_factory=dict, max_length=1024)

    @field_validator("submodules")
    @classmethod
    def check_submodules(cls, value: dict[str, str]) -> dict[str, str]:
        return {workspace_path(path): oid for path, oid in sorted(value.items())}

    @field_validator("symlinks")
    @classmethod
    def check_symlinks(cls, value: dict[str, str]) -> dict[str, str]:
        return {workspace_path(path): target for path, target in sorted(value.items())}

    @model_validator(mode="after")
    def check_tree(self):
        expected = 40 if self.source.object_format == "sha1" else 64
        if any(len(oid) != expected for oid in (
            self.commit, self.tree_id, *(f.blob_id for f in self.files), *self.submodules.values(),
        )):
            raise ValueError("git_object_format_mismatch")
        for path, target in self.symlinks.items():
            safe_symlink_target(path, target, root_prefix=self.source.source_prefix)
        _check_file_paths(self.files)
        if self.submodules or self.symlinks:
            _check_unique_paths((
                *(item.path for item in self.files),
                *self.submodules.keys(),
                *self.symlinks.keys(),
            ))
        if self.manifest_digest != content_digest(manifest_bytes(self.files)):
            raise ValueError("source_manifest_mismatch")
        return self

    @property
    def total_bytes(self) -> int:
        return sum(item.size_bytes for item in self.files)


class WorkspaceReadSpec(Contract):
    binding: WorkspaceBinding
    materialization_operation_id: Identifier


class WorkspaceMutationSpec(WorkspaceReadSpec):
    action: Literal["write", "delete"]
    path: str
    expected_manifest_digest: Digest
    expected_file: WorkspaceFile | None
    content: bytes | None = Field(default=None, strict=True, max_length=MAX_FILE_BYTES, exclude=True, repr=False)
    mode: Literal["100644", "100755"] | None = None
    create_parents: bool = Field(default=False, exclude_if=lambda value: not value)

    @field_validator("path")
    @classmethod
    def check_path(cls, value: str) -> str:
        return workspace_path(value)

    @model_validator(mode="after")
    def check_mutation(self):
        if self.expected_file is not None and self.expected_file.path != self.path:
            raise ValueError("workspace_file_path_mismatch")
        if self.action == "delete":
            if self.expected_file is None or self.content is not None or self.mode is not None or self.create_parents:
                raise ValueError("workspace_delete_invalid")
        elif self.content is None or self.replacement == self.expected_file:
            raise ValueError("workspace_write_invalid_or_unchanged")
        return self

    @property
    def replacement(self) -> WorkspaceFile | None:
        if self.action == "delete":
            return None
        data = self.content if self.content is not None else b""
        return WorkspaceFile(path=self.path, mode=self.mode or (self.expected_file.mode if self.expected_file else "100644"),
                             size_bytes=len(data), content_digest=content_digest(data))


def workspace_mutation_digest(spec: WorkspaceMutationSpec) -> str:
    payload = {
        "schema_revision": WORKSPACE_FILE_OPERATION_SCHEMA, "binding": spec.binding.model_dump(mode="json"),
        "materialization_operation_id": spec.materialization_operation_id, "action": spec.action, "path": spec.path,
        "expected_manifest_digest": spec.expected_manifest_digest,
        "expected_file": spec.expected_file.model_dump() if spec.expected_file else None,
        "replacement": spec.replacement.model_dump() if spec.replacement else None,
    }
    if spec.create_parents:
        payload["create_parents"] = True
    return content_digest(rfc8785.dumps(payload))


class WorkspaceChange(Contract):
    path: str
    kind: Literal["added", "modified", "deleted"]
    before: WorkspaceFile | None
    after: WorkspaceFile | None


class WorkspaceStatus(Contract):
    binding: WorkspaceBinding
    materialization_operation_id: Identifier
    observation_only: Literal[True] = True
    initial_manifest_digest: Digest
    current_manifest_digest: Digest
    file_count: int = Field(strict=True, ge=0, le=MAX_FILES)
    total_bytes: int = Field(strict=True, ge=0, le=MAX_SOURCE_BYTES)
    files: tuple[WorkspaceFile, ...] = Field(max_length=128)
    changes: tuple[WorkspaceChange, ...] = Field(max_length=128)
    files_truncated: bool
    changes_truncated: bool
    change_count: int = Field(strict=True, ge=0, le=MAX_FILES * 2)
    unresolved_operations: int = Field(strict=True, ge=0, le=256)


class WorkspaceDiff(Contract):
    binding: WorkspaceBinding
    path: str
    observation_only: Literal[True] = True
    before: WorkspaceFile | None
    after: WorkspaceFile | None
    patch: str = Field(max_length=65536)
    binary: bool
    truncated: bool
    reason_code: Literal["binary", "input_limit", "output_limit"] | None = None


class WorkspaceMutationReceipt(Contract):
    schema_revision: Literal["workspace-file-operation-r1"] = WORKSPACE_FILE_OPERATION_SCHEMA
    operation_id: Identifier
    request_digest: Digest
    binding: WorkspaceBinding
    materialization_operation_id: Identifier
    action: Literal["write", "delete"]
    path: str
    outcome: Literal["applied", "not_applied"]
    before_file: WorkspaceFile | None
    after_file: WorkspaceFile | None
    before_manifest_digest: Digest
    after_manifest_digest: Digest
    observed_at: UtcTimestamp


class WorkspaceMutationStatus(Contract):
    operation_id: Identifier
    request_digest: Digest
    state: Literal["not_found", "pending", "unknown", "applied", "not_applied"]
    target_state: Literal["old", "new", "other", "unavailable"] | None = None
    receipt: WorkspaceMutationReceipt | None = None
    reason_code: str | None = None
