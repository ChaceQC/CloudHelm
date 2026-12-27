"""临时工程目录与工作区文件操作测试夹具。"""

from contextlib import closing, contextmanager
from importlib import import_module
from shutil import disk_usage
from types import SimpleNamespace

from modules.bootstrap_hooks import register_all_hooks
from modules.workflow.engineering_enqueuers import engineering_enqueuer

register_all_hooks()
from modules.workspaces.application import WorkspaceApplication
from modules.workspaces.file_operations import WorkspaceFileService
from modules.workspaces.handoffs import WorkspaceHandoffApplication
from packages.contracts.workspaces.candidates import workspace_runtime_scope_id
from packages.contracts.workspaces.git import WorkspaceFile
from packages.contracts.workspaces.requests import MutateWorkspaceFileRequest
from tests.fixtures.hub import guard

runtime = import_module("services.hub-worker.engineering_runtime")


class TemporaryRegistry(runtime.registry_module.EngineeringRegistry):
    """只把本次临时目录交给 Worker，不打开本机的工程存储登记。"""

    def __init__(self, directory):
        super().__init__(None)
        self.storage = SimpleNamespace(git_root=directory / "git", workspace_root=directory / "workspaces")

    @contextmanager
    def admit(self, requested_bytes):
        assert disk_usage(self.storage.workspace_root).free >= requested_bytes
        token = self._active.set(self.storage)
        try:
            with self.endpoint_context():
                yield self.storage
        finally:
            self._active.reset(token)

    def current_storage(self):
        assert self._active.get() == self.storage
        return self.storage


@contextmanager
def engineering(hub):
    queue = engineering_enqueuer(hub.client, "workspace")
    hub.spaces = WorkspaceApplication(hub.api.normal, hub.api.control, enqueue_operation=queue,
                                      runtime_scope_for=workspace_runtime_scope_id)
    hub.handoffs = WorkspaceHandoffApplication(hub.api.normal, hub.api.control, enqueue_operation=queue)
    with closing(runtime.EngineeringRuntime(hub.worker.normal, hub.worker.control,
                 TemporaryRegistry(hub.directory), client=hub.client)) as worker:
        yield worker


def workspace_guard(hub, binding, inputs):
    return dict(**guard(hub.tasks.query(hub.actor, binding.task_id)), input_set_ref=inputs,
                expected_workspace_revision=binding.workspace_revision,
                expected_write_generation=binding.write_generation)


def status(hub, workspace):
    spec = hub.spaces.read_spec(hub.actor, workspace)
    with closing(WorkspaceFileService(hub.directory / "workspaces", None, lambda _: spec)) as files:
        return files.status(spec.materialization_operation_id)


def execute(hub, worker, accepted):
    assert accepted.status_code == 202, accepted.body.code
    op = accepted.body.operation_id
    result = worker.workspace_operation(op)
    assert result["state"] == "registered", result["code"]
    saved = hub.spaces.query_operation(hub.actor, accepted.body.workspace_id, op).registration
    assert saved.applicable
    return saved.receipt


def edit(hub, worker, workspace, inputs, path, data):
    current = status(hub, workspace)
    before = next(item for item in current.files if item.path == path)
    staged = worker.stage_mutation_content(data)
    replacement = WorkspaceFile(path=path, mode=before.mode, size_bytes=len(data), content_digest=staged)
    request = MutateWorkspaceFileRequest(**workspace_guard(hub, current.binding, inputs),
        action="write", path=path, expected_manifest_digest=current.current_manifest_digest,
        expected_file=before, replacement=replacement)
    command = hub.spaces.mutate(hub.actor, workspace, request, idempotency_key="edit-" + staged)
    assert execute(hub, worker, command).outcome == "applied"
