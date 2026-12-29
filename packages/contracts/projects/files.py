"""项目托管裸仓的文件浏览、预览、在线提交变更与上传契约。"""

from __future__ import annotations

from pydantic import Field, field_validator, model_validator

from packages.contracts.common.primitives import Contract, Identifier
from packages.contracts.projects.sources import normalize_target_branch
from packages.contracts.workspaces.files import (
    FileChangeStatus,
    FileContentView,
    FileEditAction,
    FileEntryKind,
    FilePreviewKind,
    FileTreeEntry,
    FileTreeView,
    FileUploadResult,
    MAX_ARCHIVE_BYTES,
    MAX_ARCHIVE_FILES,
    MAX_TEXT_PREVIEW_BYTES,
    MAX_TREE_ENTRIES,
    MAX_UPLOAD_FILE_COUNT,
    MAX_UPLOAD_SINGLE_FILE_BYTES,
    MAX_UPLOAD_TOTAL_BYTES,
)
from packages.contracts.workspaces.git import GitObjectId, workspace_path

__all__ = [
    "FileChangeStatus",
    "FileContentView",
    "FileEditAction",
    "FileEntryKind",
    "FilePreviewKind",
    "FileTreeEntry",
    "FileTreeView",
    "FileUploadResult",
    "MAX_ARCHIVE_BYTES",
    "MAX_ARCHIVE_FILES",
    "MAX_TEXT_PREVIEW_BYTES",
    "MAX_TREE_ENTRIES",
    "MAX_UPLOAD_FILE_COUNT",
    "MAX_UPLOAD_SINGLE_FILE_BYTES",
    "MAX_UPLOAD_TOTAL_BYTES",
    "RepoFileChangeRequest",
    "RepoFileChangeResult",
]


class RepoFileChangeRequest(Contract):
    branch: str | None = Field(default=None, min_length=1, max_length=200)
    expected_commit: GitObjectId | None = None
    action: FileEditAction
    path: str = Field(min_length=1, max_length=1024)
    new_path: str | None = Field(default=None, min_length=1, max_length=1024)
    content_utf8: str | None = Field(default=None, max_length=MAX_TEXT_PREVIEW_BYTES, repr=False)
    commit_message: str | None = Field(default=None, max_length=500)

    @field_validator("branch")
    @classmethod
    def check_branch(cls, value: str | None) -> str | None:
        return None if value is None else normalize_target_branch(value)

    @field_validator("path")
    @classmethod
    def check_path(cls, value: str) -> str:
        return workspace_path(value)

    @field_validator("new_path")
    @classmethod
    def check_new_path(cls, value: str | None) -> str | None:
        return None if value is None else workspace_path(value)

    @field_validator("commit_message")
    @classmethod
    def check_commit_message(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if "\x00" in value:
            raise ValueError("repository_commit_message_invalid")
        cleaned = value.strip()
        return cleaned or None

    @model_validator(mode="after")
    def check_action(self):
        if self.action == "write":
            if self.content_utf8 is None or self.new_path is not None:
                raise ValueError("repository_change_write_invalid")
            if "\x00" in self.content_utf8:
                raise ValueError("workspace_code_not_text")
            if len(self.content_utf8.encode("utf-8")) > MAX_TEXT_PREVIEW_BYTES:
                raise ValueError("workspace_code_file_too_large")
        elif self.action == "rename":
            if self.new_path is None or self.new_path == self.path or self.content_utf8 is not None:
                raise ValueError("repository_change_rename_invalid")
            if self.new_path.startswith(self.path + "/"):
                raise ValueError("repository_change_rename_invalid")
        else:
            if self.new_path is not None or self.content_utf8 is not None:
                raise ValueError("repository_change_action_invalid")
        return self


class RepoFileChangeResult(Contract):
    source_id: Identifier
    branch: str = Field(min_length=12, max_length=200)
    previous_commit: GitObjectId
    commit: GitObjectId
    source_revision_id: Identifier
    changed_paths: tuple[str, ...]
