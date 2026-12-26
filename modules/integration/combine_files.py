"""按共同起点组合各工作项的文件改动，不改变工作区或 Git 引用。"""

from collections.abc import Sequence
from dataclasses import dataclass, field

from modules.collaboration.writable_paths import DEFAULT_PROTECTED_GLOBS, is_path_allowed
from modules.workspaces.candidate_view import open_candidate_view
from modules.workspaces.git_objects import GitObjectStore, GitTreeEntry
from modules.workspaces.safe_paths import WorkspaceFileError
from packages.contracts.workspaces.git import (
    CandidateSnapshot,
    GitFile,
    RegisteredGitSource,
    WorkspaceFile,
    WorkspaceManifest,
)


@dataclass(frozen=True, slots=True)
class CombinedFiles:
    files: tuple[WorkspaceFile, ...]
    changes: dict[str, bytes | None] = field(repr=False)
    owners: dict[str, str]


class CombineFilesError(WorkspaceFileError):
    """按工作项别名关联候选版本，报告中可用 candidate.diff 查看双方差异。"""

    def __init__(self, code: str, path: str | None = None, baseline: GitTreeEntry | None = None,
                 variants: dict[str, GitFile | None] | None = None):
        super().__init__(code)
        self.path = path
        self.baseline = baseline
        self.variants = variants or {}
        self.owners = tuple(self.variants)


def combine_files(
    git: GitObjectStore, source: RegisteredGitSource,
    selections: dict[str, tuple[CandidateSnapshot, tuple[str, ...]]],
    *,
    protected_globs: Sequence[str] = DEFAULT_PROTECTED_GLOBS,
) -> CombinedFiles:
    if not selections:
        raise CombineFilesError("candidate_selection_missing")
    parent = next(iter(selections.values()))[0].parent_commit
    if any(snapshot.parent_commit != parent or snapshot.binding.base_commit != parent
           for snapshot, _ in selections.values()):
        raise CombineFilesError("candidate_base_mismatch")
    files: dict[str, GitFile] = {}
    changes: dict[str, bytes | None] = {}
    variants: dict[str, dict[str, GitFile | None]] = {}
    denied = set()

    # 一次只打开一个候选。先记下各方的改法，避免越界错误掩盖同一文件的冲突。
    for key, (snapshot, writable) in sorted(selections.items()):
        with open_candidate_view(git, source, snapshot, include_baseline=True) as view:
            baseline = view.baseline
            for path in sorted(baseline.keys() | view.files.keys()):
                before, after = baseline.get(path), view.files.get(path)
                if before and after and (before.mode, before.blob_id) == (after.mode, after.blob_id):
                    files[path] = after
                    continue
                variants.setdefault(path, {})[key] = after
                if not is_path_allowed(path, writable, protected_globs):
                    denied.add(path)
                elif path not in changes:
                    changes[path] = view.read_file(path, after.size_bytes) if after else None

    owners = {}
    for path, versions in sorted(variants.items()):
        if len({(file.mode, file.blob_id) if file else None for file in versions.values()}) > 1:
            raise CombineFilesError("candidate_file_conflict", path, baseline.get(path), versions)
        if path in denied:
            raise CombineFilesError("candidate_path_not_allowed", path, baseline.get(path), versions)
        key, after = next(iter(versions.items()))
        owners[path] = key
        if after is None:
            files.pop(path, None)
        else:
            files[path] = after

    ordered = tuple(
        WorkspaceFile.model_construct(**files[path].model_dump(exclude={"blob_id"}))
        for path in sorted(files, key=lambda path: path.encode("utf-8"))
    )
    try:
        manifest = WorkspaceManifest(files=ordered)
    except ValueError:
        raise WorkspaceFileError("workspace_source_limit_or_path_conflict") from None
    return CombinedFiles(manifest.files, changes, owners)
