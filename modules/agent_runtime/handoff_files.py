"""用接手和交还时保存的两份代码生成差异，供原会话和桌面端共同读取。"""

from modules.common.text_safety import safe_context_text, secret_context_path
from modules.workspaces.candidate_freeze import CandidateFreezeController
from modules.workspaces.candidate_store import CandidateStore
from modules.common.errors import WorkspaceFileError
from modules.common.safe_paths import read_regular
from modules.workspaces.workspace_views import diff_result, file_parent, file_state


def handoff_patches(workspace_root, git, record):
    baseline, returned = record.baseline, record.returned
    specs = {baseline.operation_id: record.takeover_spec, returned.operation_id: record.return_spec}
    changes = tuple(change for change in record.changes if not secret_context_path(change.path))
    patches, total = [], 0
    # This reader has no registered writer scopes and can only resolve the two recorded operations.
    store = CandidateStore(workspace_root, git, specs.__getitem__, CandidateFreezeController({}.__getitem__))
    try:
        for change in changes[:8]:
            contents, entries = [], []
            for receipt in (baseline, returned):
                with store.open_candidate(receipt.operation_id) as (actual, files):
                    if actual != receipt:
                        raise WorkspaceFileError("agent_context_handoff_snapshot_mismatch")
                    entry, _ = file_state(files, change.path)
                    entries.append(entry)
                    if entry is None:
                        contents.append(b"")
                    elif entry.size_bytes > 65536:
                        contents.append(None)
                    else:
                        with file_parent(files, change.path) as (parent, name):
                            contents.append(read_regular(parent, name, 65536))
            if entries != [change.before, change.after]:
                raise WorkspaceFileError("agent_context_handoff_change_mismatch")
            diff = diff_result(returned.snapshot.binding, change.path,
                               entries[0], entries[1], contents[0], contents[1])
            patch = safe_context_text(diff.patch)
            encoded = patch.encode("utf-8")
            remaining = max(0, 8192 - total)
            patches.append({"path": change.path, "before": change.before.model_dump(mode="json") if change.before else None,
                            "after": change.after.model_dump(mode="json") if change.after else None,
                            "patch": encoded[:remaining].decode("utf-8", errors="ignore"),
                            "binary": diff.binary, "truncated": diff.truncated or len(encoded) > remaining})
            total += min(len(encoded), remaining)
    finally:
        store.close()
    return changes, patches
