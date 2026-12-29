"""Validated inputs for bounded developer workspace edits (create, single/multi-hunk patch, delete)."""

from typing import Any, Literal

from pydantic import Field, field_validator, model_validator

from packages.contracts.common.primitives import Contract, Identifier
from packages.contracts.workspaces.git import workspace_path


def _bounded_utf8(value: str, *, max_bytes: int = 65536) -> str:
    try:
        size = len(value.encode("utf-8"))
    except UnicodeEncodeError:
        raise ValueError("workspace_edit_invalid_utf8") from None
    if size > max_bytes:
        raise ValueError("workspace_edit_text_too_large")
    if "\x00" in value:
        raise ValueError("workspace_code_not_text")
    return value


class WorkspaceEditRequest(Contract):
    workspace_id: Identifier
    path: str = Field(strict=True, description="Portable path relative to the workspace.")

    @field_validator("path")
    @classmethod
    def check_path(cls, value: str) -> str:
        try:
            return workspace_path(value)
        except UnicodeEncodeError:
            raise ValueError("workspace_path_invalid") from None


class WorkspaceCreateFile(WorkspaceEditRequest):
    """Create one UTF-8 file (auto-creating missing parent directories by default), or overwrite an existing regular file when overwrite=True."""

    content_utf8: str = Field(
        strict=True, max_length=131072, repr=False, description="UTF-8 content, at most 131072 bytes."
    )
    mode: Literal["100644", "100755"] = "100644"
    create_parents: bool = Field(
        default=True,
        description="When true (default), create missing parent directories under the workspace root before publishing the file; set false to reject missing parent directories.",
    )
    overwrite: bool = Field(
        default=False,
        description="When true, replace an existing regular file's full content cleanly; keep false (default) to avoid accidental overwrite.",
    )

    @model_validator(mode="before")
    @classmethod
    def accept_content_alias(cls, data: Any) -> Any:
        if isinstance(data, dict) and "content_utf8" not in data and "content" in data:
            copied = dict(data)
            copied["content_utf8"] = copied.pop("content")
            return copied
        return data

    @field_validator("content_utf8")
    @classmethod
    def check_content(cls, value: str) -> str:
        return _bounded_utf8(value, max_bytes=131072)


class WorkspacePatchHunk(Contract):
    """One unique literal replacement inside a multi-hunk patch."""

    old_text: str = Field(
        strict=True, min_length=1, max_length=65536, repr=False,
        description="Nonempty literal text occurring exactly once; at most 65536 UTF-8 bytes.",
    )
    new_text: str = Field(
        strict=True, max_length=65536, repr=False, description="Replacement text, at most 65536 UTF-8 bytes."
    )

    @field_validator("old_text", "new_text")
    @classmethod
    def check_text(cls, value: str) -> str:
        return _bounded_utf8(value)


class WorkspaceApplyPatch(WorkspaceEditRequest):
    """Replace one or up to 16 uniquely occurring literal text spans in an existing file."""

    old_text: str | None = Field(
        default=None, strict=True, min_length=1, max_length=65536, repr=False,
        description="Single-hunk literal text occurring exactly once; omit when using edits.",
    )
    new_text: str | None = Field(
        default=None, strict=True, max_length=65536, repr=False,
        description="Single-hunk replacement text; omit when using edits.",
    )
    edits: tuple[WorkspacePatchHunk, ...] | None = Field(
        default=None, min_length=1, max_length=16, repr=False,
        description="Up to 16 sequential unique literal replacements applied atomically to the same file.",
    )

    @field_validator("old_text", "new_text")
    @classmethod
    def check_text(cls, value: str | None) -> str | None:
        return None if value is None else _bounded_utf8(value)

    @model_validator(mode="after")
    def check_patch_mode(self) -> "WorkspaceApplyPatch":
        single = self.old_text is not None or self.new_text is not None
        multi = self.edits is not None
        if single == multi:
            raise ValueError("workspace_patch_mode_invalid")
        if single and (self.old_text is None or self.new_text is None):
            raise ValueError("workspace_patch_pair_required")
        return self

    def hunks(self) -> tuple[WorkspacePatchHunk, ...]:
        if self.edits is not None:
            return self.edits
        return (WorkspacePatchHunk(old_text=self.old_text, new_text=self.new_text),)


class WorkspaceDeleteFile(WorkspaceEditRequest):
    """Delete one existing regular file in the workspace."""


WORKSPACE_EDIT_SCHEMAS = {
    "workspace.create_file": WorkspaceCreateFile,
    "workspace.apply_patch": WorkspaceApplyPatch,
    "workspace.delete_file": WorkspaceDeleteFile,
}
