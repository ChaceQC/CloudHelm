"""后端等待构建时中断 Hub 调用进程，恢复后让前端继续原 Run。"""

from contextlib import closing
from datetime import UTC, datetime
from importlib import import_module
import json
from multiprocessing import get_context
from pathlib import Path
import signal
import subprocess
from uuid import uuid4

from pydantic_ai.exceptions import CallDeferred
from pydantic_ai.messages import ModelMessagesTypeAdapter, ModelResponse, ToolCallPart
from sqlalchemy import select

from database.uow import UnitOfWork
from modules.agent_runtime.admission import RuntimeAdmission, current_run
from modules.agent_runtime.application import AgentRuntimeApplication
from modules.agent_runtime.operation_tables import agent_operation_waits
from modules.agent_runtime.operations import OperationGateway, load_deferred_results_in_uow
from modules.agent_runtime.tables import agent_model_requests, agent_runs
from modules.agent_runtime.workspace_builds import WorkspaceBuildGateway
from modules.agent_runtime.workspace_edits import WorkspaceEditGateway
from modules.collaboration.tables import task_wait_conditions
from modules.delivery.commands import resolve_build_operation_in_uow
from modules.delivery.tables import build_runs
from modules.workspaces.reference_seed import REFERENCE_COMMIT, REFERENCE_PREFIX
from packages.contracts.p0.engineering_contracts import EngineeringRef
from packages.contracts.p1.build_records import BuildExecutionObservation
from packages.contracts.p1.workspace_git import content_digest
from packages.contracts.p2.workspace_builds import BuildRequest, WorkspaceSubmitCandidate
from packages.contracts.p2.workspace_edits import WorkspaceApplyPatch
from scripts.p4_sessions_fixture import ROOT, create_pair, interrupt, isolated_hub, services
from scripts.p4_sessions_workspace import engineering, patched_files, status

builds = import_module("services.hub-worker.engineering_build")
attempt = import_module("services.dev-runner.engineering_build_attempt")
CALL = "await-backend-build"
ROUTE = "backend/app/routes.py"
PAGE = "frontend/src/App.tsx"
API = "frontend/src/api.ts"


def workspace_result(hub, worker, workspace, accepted):
    assert accepted["status"] == "accepted", accepted.get("code")
    operation = accepted["operation_id"]
    result = worker.workspace_operation(operation)
    assert result["state"] == "registered", result["code"]
    saved = hub.spaces.query_operation(hub.actor, workspace, operation).registration
    assert saved.applicable
    return saved.receipt


def patch(hub, worker, run, path, data):
    request, _, _ = RuntimeAdmission(hub.worker.normal, run.run_id).begin()
    item = request.context.work_item_spec
    assert request.runtime_input.session_id == run.session_id and path in item.writable_paths
    workspace = item.workspace.workspace_id
    current = status(hub, workspace)
    original = subprocess.check_output(["git", "show", f"{REFERENCE_COMMIT}:{REFERENCE_PREFIX}/{path}"], cwd=ROOT)
    query = WorkspaceApplyPatch(workspace_id=workspace, path=path, expected_file_digest=content_digest(original),
        expected_workspace_revision=current.binding.workspace_revision,
        expected_write_generation=current.binding.write_generation, expected_manifest_digest=current.current_manifest_digest,
        old_text=original.decode("utf-8"), new_text=data.decode("utf-8"))
    gateway = WorkspaceEditGateway(hub.worker.normal, hub.client, worker.read_workspace_code, worker.stage_mutation_content)
    accepted = gateway.submit(run.run_id, "edit-" + path, "workspace.apply_patch", query)
    receipt = workspace_result(hub, worker, workspace, accepted)
    assert receipt.outcome == "applied" and receipt.after_file.content_digest == content_digest(data)
    return status(hub, workspace)


def prepare(hub, worker):
    task, pair = create_pair(hub)
    contexts = {}
    operations = OperationGateway(hub.worker.normal, hub.client)
    for key, run in pair.items():
        request, _, _ = RuntimeAdmission(hub.worker.normal, run.run_id).begin()
        contexts[key] = request.context
        workspace = request.context.work_item_spec.workspace.workspace_id
        accepted = operations.submit_operation(run.run_id, "checkout", workspace)
        workspace_result(hub, worker, workspace, accepted)
    files = patched_files(contexts)
    back = pair["backend"]
    for path in contexts["backend"].work_item_spec.writable_paths:
        current = patch(hub, worker, back, path, files[path])
    workspace = current.binding.workspace_id
    gateway = WorkspaceBuildGateway(hub.worker.normal, hub.client, worker.build_definition, worker.read_build_result)
    submit = WorkspaceSubmitCandidate(workspace_id=workspace, expected_workspace_revision=current.binding.workspace_revision,
        expected_write_generation=current.binding.write_generation, expected_manifest_digest=current.current_manifest_digest)
    saved = gateway.submit(back.run_id, "freeze", "workspace.submit_candidate", submit)
    candidate = workspace_result(hub, worker, workspace, saved).snapshot
    query = BuildRequest(workspace_id=workspace, candidate_id=candidate.candidate_id)
    receipt = gateway.submit(back.run_id, "build", "build.request", query)
    assert receipt["status"] == "accepted", receipt.get("code")
    with UnitOfWork(hub.worker.control) as uow:
        record = resolve_build_operation_in_uow(uow, receipt["operation_id"])
    assert record.request_digest == receipt["request_digest"] and record.fixed_inputs.candidate == candidate
    with worker.registry.admit(0) as storage:
        code = builds._workspace_candidate_bytes(worker, storage, candidate)[ROUTE]
    assert code == files[ROUTE] and record.task_id == task
    return pair, record, files


def compile_route(channel, identity, code):
    # 只编译候选源码，不执行。停在返回结果前，等待父进程注入中断。
    with channel:
        compile(code, ROUTE, "exec")
        while channel.recv() == identity:
            channel.send((identity, content_digest(code)))


class BuildProbe:
    """用本轮独立进程替代容器构建器，沿用 Worker 的结果登记和唤醒事务。"""

    recovered_stop_receipt = None
    observation = None

    def __init__(self, record, process, channel, code):
        self.record, self.process, self.channel = record, process, channel
        self.digest = content_digest(code)
        self.method = EngineeringRef(kind="method", object_id="p4-compile-probe", revision="1",
            digest=content_digest(Path(__file__).read_bytes()), digest_algorithm="sha256")

    def read_verified_build_observation(self, operation_id, *, predecessor=False):
        assert not predecessor and operation_id == self.record.operation_id
        return self.observation

    def inspect(self, worker):
        record, _ = builds._record(worker, self.record.operation_id)
        assert record == self.record
        exit_code = self.process.exitcode
        if exit_code is None:
            identity = record.operation_id, record.request_digest
            self.channel.send(identity)
            assert self.channel.poll(30) and self.channel.recv() == (identity, self.digest)
        previous = self.observation
        if previous is None or previous.exit_code is None:
            self.observation = BuildExecutionObservation(
                observation_id=uuid4().hex, operation_id=record.operation_id, request_digest=record.request_digest,
                build_input_digest=record.build_input_digest, executor_instance_id=f"compile-{self.process.pid}",
                executor_generation=1, previous_observation_id=previous.observation_id if previous else None,
                closure="running" if exit_code is None else "ended_reconciled", exit_code=exit_code,
                method_ref=self.method, observed_at=datetime.now(UTC))
        result = attempt.BuildAttemptInspection(record.accepted_at, self.observation.executor_instance_id,
                                               1, None, self.observation, None, None)
        return builds._register_inspection(worker, record, self, None, result)


def wait_for_build(hub, run_id, operation):
    gateway = OperationGateway(hub.worker.normal, hub.client)
    try:
        gateway.await_operation(run_id, CALL, operation)
    except CallDeferred as deferred:
        assert deferred.metadata == {"operation_id": operation}
    else:
        raise AssertionError("构建未结束，后端应继续等待")
    call = ToolCallPart("await_operation", {"operation_id": operation}, tool_call_id=CALL)
    messages = ModelMessagesTypeAdapter.dump_json([ModelResponse(parts=[call])])
    history = json.dumps(json.loads(messages), ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    runtime = AgentRuntimeApplication(hub.worker.normal, hub.client)
    turn = runtime._finish(run_id, history, None, pending=((CALL, operation),))["turn"]
    assert turn["outcome"] == "waiting_condition"
    return turn["wait_condition_refs"][0]["object_id"], turn["history_delta"]["digest"]


def check_continuation(hub, pair, wait_id, history, failed):
    with UnitOfWork(hub.worker.normal) as uow:
        db = uow.connection
        wait, state, resumed = db.execute(select(task_wait_conditions.c.wait_condition_id,
            task_wait_conditions.c.state, agent_operation_waits.c.continuation_run_id
        ).select_from(agent_operation_waits.join(task_wait_conditions))).one()
        assert (wait, state) == (wait_id, "closed") and resumed
        _, session, run, start, _ = current_run(uow, resumed)
        assert session["session_id"] == pair["backend"].session_id and run["state"] == "queued"
        assert start.runtime_input.committed_history.digest == history
        answer = load_deferred_results_in_uow(uow, run, start)[CALL]
        assert answer["registration"] == failed and failed["state"] == "failed"
        assert failed["execution"]["observation"]["exit_code"] == -signal.SIGTERM
        assert not failed["content_verified"] and failed["content"] is None
        assert db.scalars(select(build_runs.c.operation_id)).one() == answer["operation_id"]
        assert set(db.scalars(select(agent_runs.c.run_id))) == {r.run_id for r in pair.values()} | {resumed}
        assert db.scalar(select(agent_model_requests.c.request_record_id)) is None
        _, _, front, _, _ = current_run(uow, pair["frontend"].run_id)
        assert front["state"] == "running"
    assert hub.client.retrieve_workflow(run["workflow_id"]).get_status().status == "ENQUEUED"
    print("后端只续接一次", resumed, "构建进程退出码", failed["execution"]["observation"]["exit_code"])


def drill(source, pair, files, probe):
    record = probe.record
    front, back = pair["frontend"], pair["backend"]
    with services(*source) as hub, engineering(hub) as worker:
        assert probe.inspect(worker)["state"] == "running"
        current = patch(hub, worker, front, API, files[API])
        assert {item.path for item in current.changes} == {API}
    (wait_id, history), report = interrupt(source, wait_for_build, back.run_id, record.operation_id)
    wait, = report["waits"]
    assert (wait["wait_condition_id"], wait["from_run_id"], wait["operation_id"]) == (
        wait_id, back.run_id, record.operation_id)
    assert report["blockers"]["operations"] == [
        {"task_id": record.task_id, "operation_id": record.operation_id, "state": "running"}]
    queued, = (entry for entry in report["workflows"] if entry["business_kind"] == "build")
    assert queued["business_id"] == record.build_run_id and queued["workflow_id"] == "engineering-" + record.operation_id
    print("中断后保留构建和等待", record.operation_id, wait_id)
    with services(*source) as hub, engineering(hub) as worker:
        assert probe.inspect(worker)["state"] == "running"
        current = patch(hub, worker, front, PAGE, files[PAGE])
        assert {c.path: c.after.content_digest for c in current.changes} == {
            path: content_digest(files[path]) for path in (API, PAGE)}
        with hub.api.normal.connect() as db:
            assert db.scalars(select(task_wait_conditions.c.state)).one() == "waiting"
            assert db.scalars(select(agent_operation_waits.c.continuation_run_id)).one() is None
        print("原进程", probe.process.pid, "仍在，前端原 Run 已写入两个文件", front.run_id, current.current_manifest_digest)
        probe.process.terminate()
        probe.process.join()
        failed = probe.inspect(worker)
        assert probe.inspect(worker) == failed
        check_continuation(hub, pair, wait_id, history, failed)


def main():
    with isolated_hub(port=55581) as source:
        print("临时库", source[0].project_name)
        with services(*source) as hub, engineering(hub) as worker:
            pair, record, files = prepare(hub, worker)
        print("候选提交", record.fixed_inputs.candidate.candidate_commit)
        context = get_context("spawn")
        parent, child = context.Pipe()
        with parent, child, closing(context.Process(target=compile_route,
                args=(child, (record.operation_id, record.request_digest), files[ROUTE]))) as process:
            process.start()
            child.close()
            try:
                drill(source, pair, files, BuildProbe(record, process, parent, files[ROUTE]))
            finally:
                if process.is_alive():
                    process.terminate()
                    process.join()
    assert not source[0].runtime_dir.exists()
    print("已清理本轮临时库和 Git 目录", datetime.now(UTC).isoformat())


if __name__ == "__main__":
    main()
