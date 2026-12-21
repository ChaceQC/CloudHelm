"""P5-15a 双节点演练使用的 Git 输入和登记写操作。"""

import subprocess
from base64 import b64decode, b64encode
from contextlib import closing, contextmanager
from uuid import uuid4

from modules.workspaces.file_operations import WorkspaceFileService
from modules.workspaces.git_objects import GitObjectStore, managed_repository_slot
from modules.workspaces.safe_paths import WorkspaceFileError
from modules.workspaces.workfiles import WorkfileStore
from packages.contracts.p1.workspace_git import (
    RegisteredGitSource, WorkspaceBinding, WorkspaceFiles, WorkspaceMutationSpec, WorkspaceReadSpec,
)
from scripts.p1.check_workspace_git import _FIXTURE_ENV, _commit, _git, _tree
from scripts.p4_runner_live import CHECK

SOURCE = RegisteredGitSource(
    project_id="p5-project", source_id="p5-source", source_revision=1, kind="managed_bare",
    target_branch="refs/heads/main", object_format="sha1", access_mode="read_only",
)


def repository(root, incoming):
    repositories = root / "repositories"
    repositories.mkdir()
    repo = repositories / managed_repository_slot(SOURCE)
    subprocess.run(["/usr/bin/git", "init", "-q", "--bare", "--initial-branch=main", "--template=", repo],
                   env=_FIXTURE_ENV, check=True)
    if incoming is None:
        tree = _tree(repo, {"version.txt": ("100644", b"locked-v1\n"), "deps.lock": ("100644", b"demo==1\n")})
        binding = WorkspaceBinding(
            workspace_id="workspace-" + uuid4().hex, project_id=SOURCE.project_id, task_id="p5-task",
            work_item_id="p5-item", owner_user_id="p5-owner", source_id=SOURCE.source_id,
            source_revision=1, base_commit=_commit(repo, tree), workspace_revision=1, write_generation=1,
        )
        # 只打包锁定提交可达的对象。在创建可写目录之前就保存好，不从工作区读取。
        objects = subprocess.check_output(
            ["/usr/bin/git", f"--git-dir={repo}", "pack-objects", "--stdout", "--revs"],
            input=(binding.base_commit + "\n").encode("ascii"), env=_FIXTURE_ENV,
        )
    else:
        previous = WorkspaceFiles.model_validate(incoming["workspace"])
        binding = previous.binding.model_copy(update={
            "workspace_revision": incoming["last_revision"] + 1,
            "write_generation": previous.binding.write_generation + 1,
        })
        objects = b64decode(incoming["objects"], validate=True)
        _git(repo, "unpack-objects", "-q", data=objects)
    head = _commit(repo, _tree(repo, {"version.txt": ("100644", b"later-v2\n")}), binding.base_commit)
    _git(repo, "update-ref", SOURCE.target_branch, head)
    print("工作区", binding.workspace_id, "锁定提交", binding.base_commit, "当前分支", head,
          "传输对象字节", len(objects), "工作区修订", binding.workspace_revision, "写入版本", binding.write_generation)
    return binding, objects


@contextmanager
def workspace(root, incoming):
    binding, objects = repository(root, incoming)
    views = root / "views"
    views.mkdir()
    operation = "create-" + uuid4().hex
    registered = {operation: binding}
    with closing(GitObjectStore(root / "repositories")) as git:
        git.register_source(SOURCE)
        locked = git.inspect_commit(SOURCE, binding.base_commit)
        if incoming is not None:
            CHECK.assertEqual(locked.manifest_digest, incoming["workspace"]["manifest_digest"])
        with closing(WorkfileStore(views, git, registered.__getitem__)) as store:
            created = store.materialize(binding, operation)
        registered["read"] = WorkspaceReadSpec(binding=binding, materialization_operation_id=operation)
        with closing(WorkspaceFileService(views, git, registered.__getitem__)) as service:
            status = service.status("read")
            CHECK.assertEqual(status.current_manifest_digest, locked.manifest_digest)
            CHECK.assertEqual((status.change_count, status.unresolved_operations), (0, 0))
            CHECK.assertEqual([item.path for item in status.files], ["deps.lock", "version.txt"])
            print("重读实际文件", status.file_count, "清单", status.current_manifest_digest)
            yield service, registered, status, {
                "workspace": created.model_dump(mode="json"), "objects": b64encode(objects).decode("ascii"),
            }


def exercise_writer(service, registered, status, *, destination):
    binding = status.binding
    edit = WorkspaceMutationSpec(
        binding=binding, materialization_operation_id=status.materialization_operation_id,
        action="write", path="version.txt", expected_file=status.files[1],
        expected_manifest_digest=status.current_manifest_digest,
        content=b"destination-only\n" if destination else b"uncommitted-source-only\n",
    )
    if destination:
        stale = binding.model_copy(update={"write_generation": binding.write_generation - 1})
        registered["stale"] = edit.model_copy(update={"binding": stale})
        with CHECK.assertRaisesRegex(WorkspaceFileError, "workspace_generation_stale"):
            service.apply("stale")
        registered.pop("stale")
        print("旧写入版本被拒绝 workspace_generation_stale")
    registered["edit"] = edit
    receipt = service.apply("edit")
    CHECK.assertEqual(receipt.outcome, "applied")
    CHECK.assertEqual(service.query("edit").receipt, receipt)
    CHECK.assertNotEqual(receipt.after_manifest_digest, status.current_manifest_digest)
    updated = binding.model_copy(update={"workspace_revision": binding.workspace_revision + 1})
    registered["read"] = registered["read"].model_copy(update={"binding": updated})
    CHECK.assertEqual(service.status("read").current_manifest_digest, receipt.after_manifest_digest)
    print("试写成功，当前清单", receipt.after_manifest_digest)


def surrender(service, registered):
    # 当前演练只有一个文件写入方。持有相同的工作区锁时撤掉本端登记，再实测迟到的写请求。
    with service.open_read("read"):
        registered.pop("edit")
    with CHECK.assertRaisesRegex(WorkspaceFileError, "workspace_operation_unregistered"):
        service.apply("edit")
    current = service.status("read")
    CHECK.assertEqual((current.unresolved_operations, current.change_count), (0, 1))
    print("旧端已交还写入权，重试被拒绝 workspace_operation_unregistered，未决写操作 0")
    return current.binding.workspace_revision
