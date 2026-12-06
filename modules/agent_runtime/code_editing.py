"""Prepare bounded text edits and deletions under the caller's workspace authorization."""

from modules.agent_runtime.source_context import safe_context_text, secret_context_path
from modules.workspaces.safe_paths import WorkspaceFileError, exists_at, read_regular
from modules.workspaces.workspace_views import file_parent, observe
from packages.contracts.p1.workspace_git import WorkspaceBinding, WorkspaceFile, content_digest
from packages.contracts.p2.workspace_edits import WorkspaceApplyPatch, WorkspaceCreateFile, WorkspaceDeleteFile


def prepare_workspace_edit(
    files: int, binding: WorkspaceBinding, name: str,
    request: WorkspaceCreateFile | WorkspaceApplyPatch | WorkspaceDeleteFile,
) -> tuple[WorkspaceFile | None, WorkspaceFile | None, bytes | None]:
    """Return existing metadata, replacement metadata and bytes; never write the workspace."""
    if name not in {"workspace.create_file", "workspace.apply_patch", "workspace.delete_file"}:
        raise WorkspaceFileError("workspace_edit_tool_unknown")
    if request.workspace_id != binding.workspace_id:
        raise WorkspaceFileError("workspace_binding_mismatch")
    if request.expected_workspace_revision != binding.workspace_revision:
        raise WorkspaceFileError("workspace_revision_conflict")
    if request.expected_write_generation != binding.write_generation:
        raise WorkspaceFileError("workspace_write_generation_conflict")
    if secret_context_path(request.path):
        raise WorkspaceFileError("workspace_code_secret_path")
    if request.path.split("/")[-1].casefold() in {".gitmodules", ".lfsconfig"}:
        raise WorkspaceFileError("git_extension_unsupported")
    observed = observe(files)
    if request.expected_manifest_digest != observed.digest:
        raise WorkspaceFileError("workspace_manifest_mismatch")
    entry = next((item for item in observed.manifest.files if item.path == request.path), None)
    if name == "workspace.delete_file":
        if entry is None:
            raise WorkspaceFileError("workspace_code_file_not_found")
        if request.expected_file_digest != entry.content_digest:
            raise WorkspaceFileError("workspace_file_digest_mismatch")
        return entry, None, None
    if name == "workspace.create_file":
        create_parents = bool(getattr(request, "create_parents", False))
        if create_parents:
            existing_files = {item.path.casefold() for item in observed.manifest.files}
            prefix = ""
            for part in request.path.split("/")[:-1]:
                prefix = f"{prefix}/{part}" if prefix else part
                if prefix.casefold() in existing_files:
                    raise WorkspaceFileError("workspace_path_conflict")
            exists = entry is not None
            if not exists:
                try:
                    with file_parent(files, request.path) as (parent, leaf):
                        exists = exists_at(parent, leaf)
                except WorkspaceFileError as error:
                    if error.code != "storage_path_unavailable":
                        raise
                except OSError:
                    raise WorkspaceFileError("workspace_file_unavailable") from None
        else:
            with file_parent(files, request.path) as (parent, leaf):
                try:
                    exists = entry is not None or exists_at(parent, leaf)
                except OSError:
                    raise WorkspaceFileError("workspace_file_unavailable") from None
        if exists:
            raise WorkspaceFileError("workspace_file_already_exists")
        text = request.content_utf8
        mode = request.mode
        max_result_bytes = 131072
    else:
        if entry is None:
            raise WorkspaceFileError("workspace_code_file_not_found")
        if request.expected_file_digest != entry.content_digest:
            raise WorkspaceFileError("workspace_file_digest_mismatch")
        if entry.size_bytes > 262144:
            raise WorkspaceFileError("workspace_code_file_too_large")
        with file_parent(files, request.path) as (parent, leaf):
            original = read_regular(parent, leaf, 262144)
        if content_digest(original) != entry.content_digest:
            raise WorkspaceFileError("workspace_file_changed")
        try:
            text = original.decode("utf-8")
        except UnicodeDecodeError:
            raise WorkspaceFileError("workspace_code_not_text") from None
        if "\x00" in text:
            raise WorkspaceFileError("workspace_code_not_text")
        if safe_context_text(text) != text:
            raise WorkspaceFileError("workspace_edit_secret_content")
        for hunk in request.hunks():
            start = text.find(hunk.old_text)
            if start < 0:
                raise WorkspaceFileError("workspace_patch_no_match")
            if text.find(hunk.old_text, start + 1) >= 0:
                raise WorkspaceFileError("workspace_patch_ambiguous")
            text = text[:start] + hunk.new_text + text[start + len(hunk.old_text):]
        mode = entry.mode
        max_result_bytes = 262144
    if safe_context_text(text) != text:
        raise WorkspaceFileError("workspace_edit_secret_content")
    data = text.encode("utf-8")
    if len(data) > max_result_bytes:
        raise WorkspaceFileError("workspace_edit_text_too_large")
    replacement = WorkspaceFile(path=request.path, mode=mode, size_bytes=len(data), content_digest=content_digest(data))
    if replacement == entry:
        raise WorkspaceFileError("workspace_edit_unchanged")
    return entry, replacement, data
