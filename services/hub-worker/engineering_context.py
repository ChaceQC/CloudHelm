"""Bounded diffs of current workspace files and already fixed human-return snapshots."""

from modules.agent_runtime.handoff_files import handoff_patches
from modules.agent_runtime.source_context import safe_context_text, secret_context_path
from modules.workspaces.file_operations import WorkspaceFileService
from modules.workspaces.safe_paths import WorkspaceFileError


def read_workspace_diff(runtime, spec, query):
    if secret_context_path(query.path):
        raise WorkspaceFileError("workspace_code_secret_path")
    with runtime.registry.admit(0) as storage, runtime._git(storage, spec.binding.project_id, spec.binding.task_id) as git:
        service = WorkspaceFileService(storage.workspace_root, git, lambda _: spec)
        try:
            diff = service.diff(spec.materialization_operation_id, query.path,
                                expected_manifest_digest=query.expected_manifest_digest)
            result = diff.model_dump(mode="json")
            patch = safe_context_text(diff.patch).encode("utf-8")
            result.update(patch=patch[:8192].decode("utf-8", errors="ignore"),
                          truncated=diff.truncated or len(patch) > 8192)
            if len(patch) > 8192:
                result["reason_code"] = "output_limit"
            return result
        finally:
            service.close()


def read_handoff_context(runtime, handoff, source):
    record = runtime.handoffs.read_returned_record(handoff, source)
    baseline, returned = record.baseline, record.returned
    with runtime.registry.admit(0) as storage, runtime._git_for_source(storage, source) as git:
        changes, patches = handoff_patches(storage.workspace_root, git, record)
    return {"handoff_id": record.handoff_id, "baseline": baseline.snapshot.model_dump(mode="json"),
            "returned": returned.snapshot.model_dump(mode="json"), "change_count": len(record.changes),
            "reason": record.reason, "changes": [change.model_dump(mode="json") for change in changes[:32]],
            "changes_truncated": len(changes) > 32,
            "diff_ref": "/api/workspaces/" + record.workspace_id + "/handoffs/" + record.handoff_id, "patches": patches,
            "patches_truncated": len(changes) > 8, "filtered_change_count": len(record.changes) - len(changes)}
