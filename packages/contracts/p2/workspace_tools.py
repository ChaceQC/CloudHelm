"""Validated inputs for the developer's bounded workspace code tools."""

import re

from pydantic import Field, field_validator, model_validator

from packages.contracts.p0.decision_common import Contract, Digest, Identifier
from packages.contracts.p1.workspace_git import workspace_path

_NESTED_QUANTIFIER = re.compile(r"\([^)]*[+*?][^)]*\)[+*?{]")
_MULTILINE_CHARS = "\r\n\v\f\x1c\x1d\x1e\x85" + chr(0x2028) + chr(0x2029)


def _validate_search_query(value: str) -> str:
    if any(char in _MULTILINE_CHARS for char in value):
        raise ValueError("workspace_search_query_multiline")
    return value


def _validate_search_glob(value: str | None) -> str | None:
    if value is None:
        return None
    trimmed = value.strip()
    if not trimmed or trimmed.startswith("/") or "\\" in trimmed or ".." in trimmed.split("/"):
        raise ValueError("workspace_search_glob_invalid")
    return trimmed


def _validate_search_regex(query: str, use_regex: bool) -> None:
    if use_regex:
        if len(query) > 128 or _NESTED_QUANTIFIER.search(query):
            raise ValueError("workspace_search_regex_unsupported")
        try:
            re.compile(query)
        except re.error:
            raise ValueError("workspace_search_regex_invalid") from None


class WorkspaceToolRequest(Contract):
    workspace_id: Identifier
    expected_manifest_digest: Digest | None = Field(
        default=None, description="Reuse the previous result's digest when continuing a page."
    )


class WorkspacePathRequest(WorkspaceToolRequest):
    path: str = Field(default="", description="Portable path relative to the workspace; empty means its root.")

    @field_validator("path")
    @classmethod
    def check_path(cls, value: str) -> str:
        return workspace_path(value, allow_root=True)


class WorkspaceListDirectory(WorkspacePathRequest):
    """List direct children of a workspace directory."""

    offset: int = Field(default=0, strict=True, ge=0)
    max_entries: int = Field(default=64, strict=True, ge=1, le=64)


class WorkspaceReadFile(WorkspaceToolRequest):
    """Read bounded, filtered UTF-8 text from one workspace file."""

    path: str
    start_line: int = Field(default=1, strict=True, ge=1)
    start_column: int = Field(default=1, strict=True, ge=1)
    max_lines: int = Field(default=120, strict=True, ge=1, le=160)

    @field_validator("path")
    @classmethod
    def check_path(cls, value: str) -> str:
        return workspace_path(value)


class WorkspaceSearch(WorkspacePathRequest):
    """Search filtered workspace text by literal or bounded regex, optionally scoped by path or glob."""

    query: str = Field(strict=True, min_length=1, max_length=256)
    case_sensitive: bool = True
    regex: bool = False
    glob: str | None = Field(default=None, max_length=128)
    offset: int = Field(default=0, strict=True, ge=0)
    max_results: int = Field(default=32, strict=True, ge=1, le=32)

    @field_validator("query")
    @classmethod
    def check_query(cls, value: str) -> str:
        return _validate_search_query(value)

    @field_validator("glob")
    @classmethod
    def check_glob(cls, value: str | None) -> str | None:
        return _validate_search_glob(value)

    @model_validator(mode="after")
    def check_regex(self) -> "WorkspaceSearch":
        _validate_search_regex(self.query, self.regex)
        return self


class WorkspaceStatusQuery(WorkspaceToolRequest):
    """List workspace files added, modified or deleted relative to the materialized base commit."""

    paths: tuple[str, ...] = Field(default=(), max_length=32)

    @field_validator("paths")
    @classmethod
    def check_paths(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(workspace_path(item) for item in values)


class WorkspaceDiff(WorkspaceToolRequest):
    """View a bounded file diff against the materialized base commit."""

    path: str

    @field_validator("path")
    @classmethod
    def check_path(cls, value: str) -> str:
        return workspace_path(value)


class WorkspaceRepoMap(WorkspacePathRequest):
    """Inspect a bounded repository map with file digests and multi-language symbol outlines."""

    offset: int = Field(default=0, strict=True, ge=0)
    max_files: int = Field(default=32, strict=True, ge=1, le=64)
    max_symbols_per_file: int = Field(default=16, strict=True, ge=1, le=32)


class CodePathRequest(Contract):
    path: str = Field(default="", description="仓库相对路径；留空表示仓库根目录。")

    @field_validator("path")
    @classmethod
    def check_path(cls, value: str) -> str:
        return workspace_path(value, allow_root=True)


class CodeListFiles(CodePathRequest):
    """列出基准提交下指定目录的直接子目录和文件。"""

    offset: int = Field(default=0, strict=True, ge=0)
    max_entries: int = Field(default=64, strict=True, ge=1, le=64)


class CodeReadFile(Contract):
    """按行号范围只读查看基准提交中单个 UTF-8 文本文件。"""

    path: str
    start_line: int = Field(default=1, strict=True, ge=1)
    start_column: int = Field(default=1, strict=True, ge=1)
    max_lines: int = Field(default=120, strict=True, ge=1, le=160)

    @field_validator("path")
    @classmethod
    def check_path(cls, value: str) -> str:
        return workspace_path(value)


class CodeSearch(CodePathRequest):
    """按字面文本或正则表达式在基准提交源码中搜索，可按目录或 glob 过滤。"""

    query: str = Field(strict=True, min_length=1, max_length=256)
    case_sensitive: bool = True
    regex: bool = False
    glob: str | None = Field(default=None, max_length=128)
    offset: int = Field(default=0, strict=True, ge=0)
    max_results: int = Field(default=32, strict=True, ge=1, le=32)

    @field_validator("query")
    @classmethod
    def check_query(cls, value: str) -> str:
        return _validate_search_query(value)

    @field_validator("glob")
    @classmethod
    def check_glob(cls, value: str | None) -> str | None:
        return _validate_search_glob(value)

    @model_validator(mode="after")
    def check_regex(self) -> "CodeSearch":
        _validate_search_regex(self.query, self.regex)
        return self


class CodeRepoMap(CodePathRequest):
    """分页查看基准提交的仓库文件摘要和多语言符号索引。"""

    offset: int = Field(default=0, strict=True, ge=0)
    max_files: int = Field(default=32, strict=True, ge=1, le=64)
    max_symbols_per_file: int = Field(default=16, strict=True, ge=1, le=32)


WORKSPACE_TOOL_SCHEMAS = {
    "workspace.list_directory": WorkspaceListDirectory,
    "workspace.read_file": WorkspaceReadFile,
    "workspace.search": WorkspaceSearch,
    "workspace.status": WorkspaceStatusQuery,
    "workspace.diff": WorkspaceDiff,
    "workspace.repo_map": WorkspaceRepoMap,
}

CODE_TOOL_SCHEMAS = {
    "code.list_files": CodeListFiles,
    "code.read_file": CodeReadFile,
    "code.search": CodeSearch,
    "code.repo_map": CodeRepoMap,
}
