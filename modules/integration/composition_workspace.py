"""将组合结果逐文件写进集成工作区，再通过工作区服务保存候选版本。"""

from contextlib import closing

from database.uow import UnitOfWork
from modules.collaboration.writable_paths import is_path_allowed
from modules.identity.actors import actor_for_command
from modules.integration.combine_files import CombinedFiles
from modules.workspaces.file_operations import WorkspaceFileService
from modules.workspaces.operations import WorkspaceError
from modules.workspaces.queries import workspace_read_spec_in_uow
from modules.workspaces.safe_paths import WorkspaceFileError
from modules.workspaces.workspace_views import FileObservation, observe
from packages.contracts.integration.composition import CompositionView
from packages.contracts.workspaces.git import CandidateSnapshot, RegisteredGitSource, content_digest
from packages.contracts.workspaces.requests import (
    MaterializeWorkspaceRequest,
    MutateWorkspaceFileRequest,
    SubmitWorkspaceCandidateRequest,
)


def _observe_workspace(engineering, plan: CompositionView) -> FileObservation:
    with UnitOfWork(engineering.engine) as uow:
        actor = actor_for_command(uow, plan.command_id)
        spec = workspace_read_spec_in_uow(uow, actor, plan.workspace_id)
    # status 只展示前 128 个文件。这里需要完整清单，读完即释放工作区锁。
    with (
        engineering.registry.admit(0) as storage,
        closing(WorkspaceFileService(storage.workspace_root, None, lambda _: spec)) as service,
        service.open_read(spec.materialization_operation_id) as (directory, _),
    ):
        return observe(directory)


def apply_files(
    engineering, plan: CompositionView, source: RegisteredGitSource, combined: CombinedFiles, submit,
) -> CandidateSnapshot:
    try:
        current = _observe_workspace(engineering, plan)
    except WorkspaceError as error:
        if error.code != "workspace_not_materialized":
            raise
        submit("checkout", MaterializeWorkspaceRequest)
        current = _observe_workspace(engineering, plan)

    existing = {item.path: item for item in current.manifest.files}
    target = {item.path: item for item in combined.files}
    changed = {path for path in existing.keys() | target.keys() if existing.get(path) != target.get(path)}
    writable_globs = tuple(pattern for item in plan.sources for pattern in item.writable_globs)
    if any(not is_path_allowed(path, writable_globs) for path in changed):
        raise WorkspaceFileError("workspace_path_not_assigned")

    # 复用集成工作区时，上次改过、本次已撤销的文件要从共同起点取回原文。
    contents = {path: data for path, data in combined.changes.items() if data is not None}
    restore = (changed & target.keys()) - contents.keys()
    if restore:
        with (
            engineering.registry.admit(0) as storage,
            engineering._git(storage, plan.project_id, plan.task_id) as git,
            git.open_commit(source, plan.base_commit) as (tree, read_file),
        ):
            contents.update((item.path, read_file(item)) for item in tree.files if item.path in restore)

    digest = current.digest
    for path in sorted(changed, key=lambda path: (path in target, path)):
        before, after = existing.get(path), target.get(path)
        if after is not None and engineering.stage_mutation_content(contents[path]) != after.content_digest:
            raise WorkspaceFileError("workspace_mutation_content_mismatch")
        receipt = submit(
            "file-" + content_digest(path.encode("utf-8"))[7:], MutateWorkspaceFileRequest,
            action="delete" if after is None else "write", path=path,
            expected_manifest_digest=digest, expected_file=before, replacement=after,
            create_parents=before is None,
        ).receipt
        if receipt.outcome != "applied":
            raise WorkspaceFileError("workspace_mutation_not_applied")
        digest = receipt.after_manifest_digest

    if changed:
        current = _observe_workspace(engineering, plan)
    if current.manifest.files != combined.files:
        raise WorkspaceFileError("workspace_manifest_mismatch")
    return submit("freeze", SubmitWorkspaceCandidateRequest, expected_manifest_digest=current.digest).receipt.snapshot
