"""Bounded text from a registered, immutable Git source."""

from modules.common.errors import WorkspaceFileError
from modules.common.text_safety import (
    BARE_SECRET_TOKEN_RE,
    has_high_entropy_secret,
    safe_context_text,
    secret_context_path,
)
from packages.contracts.workspaces.git import RegisteredGitSource, content_digest

_FILE_LIMIT = 64 * 1024
_TEXT_LIMIT = 32 * 1024
_PRIORITY_SOURCE_FILES = frozenset({
    "cloudhelm.project.json",
    "compose.yaml",
    "compose.yml",
    "docker-compose.yml",
    "docker-compose.yaml",
})


def read_source_context(git, source: RegisteredGitSource, commit: str, reads) -> dict:
    """Read selected files and inherited rules from the verified source commit."""
    reads = tuple(reads)
    with git.open_commit(source, commit) as (tree, read_file):
        files = {item.path: item for item in tree.files}
        rules = {"AGENTS.md"}
        for read in reads:
            if secret_context_path(read.path):
                raise WorkspaceFileError("source_context_secret_path")
            entry = files.get(read.path)
            if entry is None:
                raise WorkspaceFileError("source_context_file_not_found")
            if read.digest is not None and entry.content_digest != read.digest:
                raise WorkspaceFileError("source_context_digest_mismatch")
            parts = read.path.split("/")[:-1]
            rules.update("/".join(parts[:depth] + ["AGENTS.md"]) for depth in range(1, len(parts) + 1))

        rule_paths = sorted((path for path in rules if path in files), key=lambda path: (path.count("/"), path))
        selected = [(files[path], "repository_rules", 1, 160) for path in rule_paths]
        selected.extend((files[read.path], read.purpose, read.start_line, read.max_lines) for read in reads)
        relevant = rules | {read.path for read in reads}
        safe_files = sorted(
            (item for item in tree.files if not secret_context_path(item.path)),
            key=lambda item: (item.path not in relevant, item.path not in _PRIORITY_SOURCE_FILES, item.path),
        )
        paths = [{"path": item.path, "digest": item.content_digest, "size_bytes": item.size_bytes}
                 for item in safe_files[:64]]
        documents = []
        text_bytes = 0
        for entry, purpose, start_line, max_lines in selected:
            if entry.size_bytes > _FILE_LIMIT:
                raise WorkspaceFileError("source_context_file_too_large")
            data = read_file(entry)
            try:
                text = data.decode("utf-8")
            except UnicodeDecodeError:
                raise WorkspaceFileError("source_context_not_text") from None
            if "\x00" in text:
                raise WorkspaceFileError("source_context_not_text")
            lines = safe_context_text(text).splitlines(keepends=True)
            total_lines = len(lines)
            if start_line > max(total_lines, 1):
                raise WorkspaceFileError("source_context_line_out_of_range")
            content_lines = lines[start_line - 1:start_line - 1 + max_lines]
            content = "".join(content_lines)
            text_bytes += len(content.encode("utf-8"))
            if text_bytes > _TEXT_LIMIT:
                raise WorkspaceFileError("source_context_output_limit")
            end_line = start_line - 1 + len(content_lines)
            documents.append({
                "path": entry.path, "purpose": purpose, "digest": content_digest(data),
                "start_line": start_line, "end_line": end_line, "total_lines": total_lines,
                "content": content, "truncated": start_line > 1 or end_line < total_lines,
                "next_start_line": end_line + 1 if end_line < total_lines else None,
            })
        return {
            "commit": tree.commit, "manifest_digest": tree.manifest_digest, "paths": paths,
            "paths_truncated": len(safe_files) > len(paths), "documents": documents,
        }


__all__ = [
    "BARE_SECRET_TOKEN_RE",
    "has_high_entropy_secret",
    "read_source_context",
    "safe_context_text",
    "secret_context_path",
]
