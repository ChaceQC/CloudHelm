"""在同一临时库中核对组合候选和用户接管中断后的恢复。"""

from contextlib import closing, contextmanager
from importlib import import_module
from io import BytesIO
from pathlib import Path
from shutil import disk_usage
import subprocess
import tarfile
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from sqlalchemy import select

from database.uow import UnitOfWork
from modules.agent_runtime.tables import agent_runs
from modules.collaboration.guards import read_task
from modules.collaboration.records import contract_digest
from modules.integration.composition_runtime import execute_composition
from modules.integration.developer_candidate import read_developer_candidate
from modules.integration.tables import verification_dependencies
from modules.workflow.engineering_enqueuers import engineering_enqueuer
from modules.workspaces.application import WorkspaceApplication
from modules.workspaces.candidate_view import open_candidate_view
from modules.workspaces.file_operations import WorkspaceFileService
from modules.workspaces.handoffs import WorkspaceHandoffApplication
from modules.workspaces.reference_seed import REFERENCE_COMMIT, REFERENCE_PREFIX
from modules.workspaces.safe_paths import read_regular
from modules.workspaces.tables import workspace_candidates
from packages.contracts.p1.workspace_candidates import workspace_runtime_scope_id
from packages.contracts.p1.workspace_git import WorkspaceFile, content_digest
from packages.contracts.p1.workspace_requests import (
    MaterializeWorkspaceRequest, MutateWorkspaceFileRequest, SubmitWorkspaceCandidateRequest,
)
from packages.contracts.p2.composition import ComposeCandidatesRequest
from packages.contracts.p2.handoffs import WorkspaceHandoffRequest
from packages.contracts.p2.runtime import RuntimeStartRequest
from packages.contracts.p2.task_agent import CancelAgentRunRequest, StartTaskAgentRequest
from scripts.p4_sessions_fixture import ROOT, create_pair, guard, interrupt, isolated_hub, services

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


def patched_files(contexts):
    paths = [p for context in contexts.values() for p in context.work_item_spec.writable_paths]
    tree = f"{REFERENCE_COMMIT}:{REFERENCE_PREFIX}"
    archive = subprocess.check_output(["git", "archive", tree, *paths], cwd=ROOT)
    with TemporaryDirectory() as directory:
        with tarfile.open(fileobj=BytesIO(archive)) as source:
            source.extractall(directory, filter="data")
        for key in contexts:
            patch = ROOT / "docs/acceptance/p3/round-1" / f"{key}.patch"
            subprocess.run(["git", "apply", "--unidiff-zero", patch], cwd=directory, check=True)
        return {path: (Path(directory) / path).read_bytes() for path in paths}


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


def compose(hub):
    task, pair = create_pair(hub)
    contexts = {}
    for key, run in pair.items():
        with hub.api.normal.connect() as db:
            raw = db.scalar(select(agent_runs.c.start_json).where(agent_runs.c.run_id == run.run_id))
        contexts[key] = RuntimeStartRequest.model_validate(raw).context
        cancel = CancelAgentRunRequest(**guard(hub.tasks.query(hub.actor, task)), reason="使用已归档的搜索补丁。")
        code, result = hub.agents.cancel_run(hub.actor, task, run.run_id, cancel, idempotency_key="cancel-" + key)
        assert code == 200 and result.state == "interrupted", result.code
    files = patched_files(contexts)
    candidates = {}
    with engineering(hub) as worker:
        for key, context in contexts.items():
            item, inputs = context.work_item_spec, context.input_set_ref
            workspace = item.workspace.workspace_id
            checkout = MaterializeWorkspaceRequest(**workspace_guard(hub, item.workspace, inputs))
            execute(hub, worker, hub.spaces.materialize(hub.actor, workspace, checkout, idempotency_key="open-" + key))
            for path in item.writable_paths:
                edit(hub, worker, workspace, inputs, path, files[path])
            current = status(hub, workspace)
            freeze = SubmitWorkspaceCandidateRequest(**workspace_guard(hub, current.binding, inputs),
                                                      expected_manifest_digest=current.current_manifest_digest)
            command = hub.spaces.submit_candidate(hub.actor, workspace, freeze, idempotency_key="submit-" + key)
            candidates[key] = execute(hub, worker, command).snapshot.candidate_id
        request = ComposeCandidatesRequest(**guard(hub.tasks.query(hub.actor, task)), candidate_ids=candidates)
        queued = hub.tasks.compose_candidates(hub.actor, task, request, idempotency_key="combine")
        assert queued.status_code == 202, queued.body.code
        plan = hub.tasks.query(hub.actor, task).latest_composition
        result = execute_composition(worker, plan.operation_id)
        assert result["state"] == "ready", result["code"]
        ready = hub.tasks.query(hub.actor, task).latest_composition
        assert {source.key: source.candidate_id for source in ready.sources} == candidates
    return task, contract_digest(ready), {path: content_digest(data) for path, data in files.items()}


def verify_and_take_over(hub, task, expected, digests):
    view = hub.tasks.query(hub.actor, task)
    plan = view.latest_composition
    assert plan.state == "ready" and contract_digest(plan) == expected
    item = next(item for item in view.work_items if item.assignment.key == "integration")
    assert item.state == "submitted" and item.submitted_candidate_id == plan.candidate_id
    assert item.dependency_candidates == {source.key: source.candidate_id for source in plan.sources}
    with engineering(hub) as worker:
        assert execute_composition(worker, plan.operation_id)["state"] == "ready"
        with UnitOfWork(hub.worker.normal) as uow:
            db = uow.connection
            snapshot, source, inputs = read_developer_candidate(db, read_task(db, task), plan.candidate_id)
            assert inputs == plan.input_set_ref and snapshot.candidate_commit == plan.candidate_commit
            assert len(db.scalars(select(workspace_candidates.c.candidate_id)).all()) == 3
            assert db.scalar(select(verification_dependencies.c.report_id)) is None
        with worker.registry.admit(0) as storage, worker._git_for_source(storage, source) as git:
            with open_candidate_view(git, source, snapshot, include_baseline=True) as candidate:
                changed = {path: content_digest(candidate.read_file(path, file.size_bytes))
                           for path, file in candidate.files.items() if candidate.baseline[path].blob_id != file.blob_id}
                assert len(candidate.files) == 32 and changed == digests
        print("组合输入和 4 份改动文件已复核，仍待验收。组合提交", plan.candidate_commit, flush=True)
        front = next(entry for entry in plan.sources if entry.key == "frontend")
        current = status(hub, front.workspace_id)
        request = WorkspaceHandoffRequest(**workspace_guard(hub, current.binding, inputs),
            action="takeover", reason="调整搜索框提示。", expected_manifest_digest=current.current_manifest_digest)
        taken = hub.handoffs.request(hub.actor, front.workspace_id, request, idempotency_key="takeover")
        registered = worker.workspace_operation("workspace-handoff-takeover-" + taken.command_id)
        assert registered["ownership"] == "human_owned"
        return front.workspace_id, taken.handoff.handoff_id, front.owner_session_id, current.binding.write_generation


def check_ownership(hub, workspace, handoff, session_id, generation):
    with engineering(hub) as worker:
        record = hub.handoffs.query(hub.actor, workspace, handoff)
        assert record.state == "human_owned" and record.human_user_id == hub.actor.principal.subject_id
        current = status(hub, workspace)
        assert current.binding.write_generation == generation + 1
        view = hub.tasks.query(hub.actor, record.task_id)
        sessions = hub.agents.summary(hub.actor, record.task_id).sessions
        session = next(entry for entry in sessions if entry.session_id == session_id)
        request = StartTaskAgentRequest(**guard(view), work_item_id=current.binding.work_item_id,
                                       session_id=session_id, expected_session_version=session.version)
        code, rejected = hub.agents.start(hub.actor, record.task_id, request, idempotency_key="resume")
        assert code == 409 and rejected.code == "workspace_write_ownership_conflict", rejected.code
        path = "frontend/src/App.tsx"
        spec = hub.spaces.read_spec(hub.actor, workspace)
        with closing(WorkspaceFileService(hub.directory / "workspaces", None, lambda _: spec)) as files:
            with files.open_read(spec.materialization_operation_id) as (directory, _):
                page = read_regular(directory, path, 1024 * 1024)
        updated = page.replace('placeholder="按标题搜索"'.encode("utf-8"), 'placeholder="输入便签标题"'.encode("utf-8"))
        assert updated != page
        edit(hub, worker, workspace, view.latest_composition.input_set_ref, path, updated)
        changed = next(item for item in status(hub, workspace).files if item.path == path)
        assert changed.content_digest == content_digest(updated)
        print("接管后仍归原用户，Agent 续接被拒，用户修改已保存。", handoff)


if __name__ == "__main__":
    with isolated_hub() as source:
        combined, report = interrupt(source, compose)
        assert not report["workspace_handoffs"]
        ownership, report = interrupt(source, verify_and_take_over, *combined)
        assert report["workspace_handoffs"] == [
            {"handoff_id": ownership[1], "task_id": combined[0], "state": "human_owned"}]
        assert all(op["operation_id"] != ownership[1] for op in report["blockers"].get("operations", []))
        with services(*source) as hub:
            check_ownership(hub, *ownership)
