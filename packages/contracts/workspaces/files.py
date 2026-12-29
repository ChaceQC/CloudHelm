"""任务工作区与托管裸仓共享的文件浏览、内容预览、快捷读写与批量上传契约。"""

from __future__ import annotations

from typing import Literal

from pydantic import Field, field_validator, model_validator

from packages.contracts.common.primitives import Contract, Digest, Identifier, Revision
from packages.contracts.workspaces.git import GitObjectId, workspace_path

MAX_TEXT_PREVIEW_BYTES = 1_048_576
MAX_UPLOAD_SINGLE_FILE_BYTES = 32 * 1024 * 1024
MAX_UPLOAD_TOTAL_BYTES = 128 * 1024 * 1024
MAX_UPLOAD_FILE_COUNT = 5000
MAX_TREE_ENTRIES = 2000
MAX_ARCHIVE_BYTES = 128 * 1024 * 1024
MAX_ARCHIVE_FILES = 5000

FileEntryKind = Literal["file", "directory", "symlink"]
FileChangeStatus = Literal["added", "modified", "deleted", "unmodified"]
FilePreviewKind = Literal["text", "markdown", "image", "binary", "sensitive", "too_large"]
FileEditAction = Literal["write", "mkdir", "rename", "delete"]


class FileTreeEntry(Contract):
    name: str = Field(min_length=1, max_length=255)
    path: str = Field(min_length=1, max_length=1024)
    kind: FileEntryKind
    size_bytes: int | None = Field(default=None, strict=True, ge=0)
    mode: str | None = Field(default=None, max_length=16)
    is_sensitive: bool = False
    change_status: FileChangeStatus | None = None

    @field_validator("path")
    @classmethod
    def check_path(cls, value: str) -> str:
        return workspace_path(value)


class FileTreeView(Contract):
    root_path: str = ""
    ref: str = Field(min_length=1, max_length=256)
    commit: GitObjectId | None = None
    entries: tuple[FileTreeEntry, ...] = ()
    truncated: bool = False

    @field_validator("root_path")
    @classmethod
    def check_root_path(cls, value: str) -> str:
        return workspace_path(value, allow_root=True)


class FileContentView(Contract):
    path: str = Field(min_length=1, max_length=1024)
    size_bytes: int = Field(strict=True, ge=0)
    sha256: Digest | None = None
    mime_type: str = Field(min_length=1, max_length=128)
    preview_kind: FilePreviewKind
    content_utf8: str | None = Field(default=None, repr=False)
    truncated: bool = False
    line_count: int | None = Field(default=None, strict=True, ge=0)
    is_editable: bool = False
    ref: str = Field(min_length=1, max_length=256)
    commit: GitObjectId | None = None
    workspace_revision: Revision | None = None
    write_generation: Revision | None = None

    @field_validator("path")
    @classmethod
    def check_path(cls, value: str) -> str:
        return workspace_path(value)


class WorkspaceQuickEditRequest(Contract):
    action: FileEditAction
    path: str = Field(min_length=1, max_length=1024)
    new_path: str | None = Field(default=None, min_length=1, max_length=1024)
    content_utf8: str | None = Field(default=None, max_length=MAX_TEXT_PREVIEW_BYTES, repr=False)
    expected_workspace_revision: Revision | None = None

    @field_validator("path")
    @classmethod
    def check_path(cls, value: str) -> str:
        return workspace_path(value)

    @field_validator("new_path")
    @classmethod
    def check_new_path(cls, value: str | None) -> str | None:
        return None if value is None else workspace_path(value)

    @model_validator(mode="after")
    def check_action(self):
        if self.action == "write":
            if self.content_utf8 is None or self.new_path is not None:
                raise ValueError("workspace_edit_write_invalid")
            if "\x00" in self.content_utf8:
                raise ValueError("workspace_code_not_text")
            if len(self.content_utf8.encode("utf-8")) > MAX_TEXT_PREVIEW_BYTES:
                raise ValueError("workspace_code_file_too_large")
        elif self.action == "rename":
            if self.new_path is None or self.new_path == self.path or self.content_utf8 is not None:
                raise ValueError("workspace_edit_rename_invalid")
            if self.new_path.startswith(self.path + "/"):
                raise ValueError("workspace_edit_rename_invalid")
        else:
            if self.new_path is not None or self.content_utf8 is not None:
                raise ValueError("workspace_edit_action_invalid")
        return self


class WorkspaceQuickEditResult(Contract):
    workspace_id: Identifier
    workspace_revision: Revision
    write_generation: Revision
    changed_paths: tuple[str, ...]
    mode: Literal["quick_edit", "human_owned"]


class FileUploadResult(Contract):
    uploaded_paths: tuple[str, ...]
    skipped_paths: tuple[str, ...] = ()
    total_bytes: int = Field(strict=True, ge=0)
    commit: GitObjectId | None = None
    source_revision_id: Identifier | None = None
    source_id: Identifier | None = None
    workspace_revision: Revision | None = None
