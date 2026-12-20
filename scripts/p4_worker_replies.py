"""重复回复后中断真实 Hub Worker，核对续接、接管、候选和预算。"""

from contextlib import contextmanager
from datetime import UTC, datetime
from decimal import Decimal
from functools import partial
from importlib import import_module
import json
from multiprocessing import get_context
import os
import signal
from threading import Event
import time
from types import SimpleNamespace
from unittest.mock import patch

import httpx
from sqlalchemy import select

from modules.agent_runtime import application
from modules.agent_runtime.operation_tables import agent_operation_waits
from modules.agent_runtime.registration import WORKFLOW_NAME
from modules.agent_runtime.tables import agent_model_requests, agent_runs
from modules.collaboration.message_tables import agent_inbox_deliveries, agent_messages
from modules.collaboration.tables import task_wait_conditions
from modules.sync.tables import event_log
from modules.workflow.version import APPLICATION_VERSION
from modules.workspaces.tables import workspace_candidates
from packages.contracts.p1.task_requests import ResumeTaskRequest, TaskBudget
from packages.contracts.p1.workspace_requests import MaterializeWorkspaceRequest, SubmitWorkspaceCandidateRequest
from packages.contracts.p2.handoffs import WorkspaceHandoffRequest
from packages.contracts.p2.runtime import RuntimeStartRequest
from packages.contracts.p2.task_agent import StartTaskAgentRequest
from scripts.p4_sessions_check import CALL_ID, answer_while_paused, reserve_request, wait_for_reply
from scripts.p4_sessions_fixture import guard, isolated_hub, services
from scripts.p4_sessions_workspace import (
    TemporaryRegistry, edit, engineering, execute, patched_files, runtime, status, workspace_guard,
)


def offline_response(answer_id, request):
    """只在内存中应答 SDK，检查发给模型的工具结果。"""
    body = json.loads(request.content)
    result, = [entry for entry in body["messages"] if entry["role"] == "tool"]
    answer = json.loads(result["content"])
    assert result["tool_call_id"] == CALL_ID and answer["message_id"] == answer_id
    assert answer["body"] == "只按标题搜索。"
    handoff = {"reason": "continue_required", "summary": answer["body"], "next_action": "核对搜索框提示。"}
    function = {"name": "final_result", "arguments": json.dumps(handoff, ensure_ascii=False)}
    call = {"index": 0, "id": "search-next", "type": "function", "function": function}
    chunk = dict(id="offline-reply", object="chat.completion.chunk", created=int(time.time()), model=body["model"])
    frames = [
        dict(chunk, choices=[dict(index=0, delta=dict(role="assistant", tool_calls=[call]), finish_reason=None)]),
        dict(chunk, choices=[dict(index=0, delta={}, finish_reason="tool_calls")]),
        dict(chunk, choices=[], usage=dict(prompt_tokens=256, completion_tokens=40, total_tokens=296)),
    ]
    data = "".join("data: " + json.dumps(frame) + "\n\n" for frame in frames) + "data: [DONE]\n\n"
    return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, content=data)


def run_worker(fixture, answer_id, interrupt_run, stop):
    for name in tuple(os.environ):
        if name.startswith(("CLOUDHELM_", "DBOS_", "OPENAI_")):
            del os.environ[name]
    os.environ.update(fixture.environment_for("worker"), CLOUDHELM_STATE_ROOT=str(fixture.runtime_dir))

    def temporary_runtime(pools, client):
        return runtime.EngineeringRuntime(pools.normal, pools.control, TemporaryRegistry(fixture.runtime_dir),
                                          client=client)

    advance = application.AgentRuntimeApplication.advance_session

    def after_commit(app, run_id):
        result = advance(app, run_id)
        if run_id == interrupt_run:
            # 业务事务已提交，DBOS 步骤尚未返回。等父进程核对后强制中断。
            Event().wait()
        return result

    transport = httpx.MockTransport(partial(offline_response, answer_id))
    with patch.object(runtime, "create_engineering_runtime", temporary_runtime), \
         patch.object(application, "run_turn", partial(application.run_turn, transport=transport)), \
         patch.object(application.AgentRuntimeApplication, "advance_session", after_commit):
        import_module("services.hub-worker.runtime").run_worker(stop)


@contextmanager
def worker_process(fixture, answer_id, interrupt_run=None):
    context = get_context("spawn")
    stop = context.Event()
    process = context.Process(target=run_worker, args=(fixture, answer_id, interrupt_run, stop))
    process.start()
    try:
        yield process
        if interrupt_run:
            process.kill()
        else:
            stop.set()
        process.join(30)
        assert process.exitcode == (-signal.SIGKILL if interrupt_run else 0), process.exitcode
    finally:
        if process.is_alive():
            process.kill()
            process.join()


def prepare(hub, worker):
    # 旧演练只登记 18 字节请求。这里 SDK 还要发送完整的工具定义，按同一价格提高演练任务预算。
    with patch("scripts.p4_sessions_fixture.TaskBudget", return_value=TaskBudget(amount="20", currency="USD")):
        task, pair, question, wait_id, history = wait_for_reply(hub)
    back = pair["backend"]
    unknown = reserve_request(hub, back.run_id)
    for key, run in pair.items():
        with hub.api.normal.connect() as db:
            raw = db.scalar(select(agent_runs.c.start_json).where(agent_runs.c.run_id == run.run_id))
        context = RuntimeStartRequest.model_validate(raw).context
        binding, inputs = context.work_item_spec.workspace, context.input_set_ref
        checkout = MaterializeWorkspaceRequest(**workspace_guard(hub, binding, inputs))
        execute(hub, worker, hub.spaces.materialize(hub.actor, binding.workspace_id, checkout,
                                                    idempotency_key="open-" + key))
        if key == "backend":
            workspace = binding.workspace_id
            for path, data in patched_files({key: context}).items():
                edit(hub, worker, workspace, inputs, path, data)
            current = status(hub, workspace)
            freeze = SubmitWorkspaceCandidateRequest(**workspace_guard(hub, current.binding, inputs),
                                                      expected_manifest_digest=current.current_manifest_digest)
            command = hub.spaces.submit_candidate(hub.actor, workspace, freeze, idempotency_key="freeze")
            candidate = execute(hub, worker, command).snapshot
    reply, answer_id = answer_while_paused(hub, task, pair, question)
    request = ResumeTaskRequest(**guard(hub.tasks.query(hub.actor, task)))
    resumed = hub.tasks.resume(hub.actor, task, request, idempotency_key="resume")
    assert resumed.status_code == 200 and resumed.body.state == "active", resumed.body.code
    assert hub.tasks.resume(hub.actor, task, request, idempotency_key="resume") == resumed
    assert hub.inbox.send_message(back.run_id, reply)["message_id"] == answer_id
    with hub.api.normal.connect() as db:
        wait = agent_operation_waits.c
        row = db.execute(select(wait.wait_condition_id, wait.operation_id, wait.continuation_run_id,
            task_wait_conditions.c.state).select_from(agent_operation_waits.join(task_wait_conditions))).one()
        continuation = row.continuation_run_id
        assert row == (wait_id, question, continuation, "closed") and continuation
        run = db.execute(select(agent_runs).where(agent_runs.c.run_id == continuation)).one()
        assert run.session_id == pair["frontend"].session_id and run.state == "queued"
        assert run.start_json["runtime_input"]["committed_history"]["digest"] == history
    assert hub.client.retrieve_workflow(run.workflow_id).get_status().status == "ENQUEUED"
    print("重复恢复并重投原回复，续接已入队", continuation, answer_id)
    return SimpleNamespace(task=task, pair=pair, question=question, answer_id=answer_id, unknown=unknown,
                           candidate=candidate, inputs=inputs, run=run)


def wait_for_worker(process, ready):
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        assert process.is_alive(), process.exitcode
        if ready():
            return
        time.sleep(0.2)
    raise AssertionError("等待 Worker 超时")


def take_over(hub, case, process):
    # 后端原请求只有预留记录。Worker 必须先停止这一轮，接管后由用户持有写入权。
    with hub.api.normal.connect() as db:
        back = db.execute(select(agent_runs.c.state, agent_runs.c.result_json).where(
            agent_runs.c.run_id == case.pair["backend"].run_id)).one()
        assert back.state == "failed" and back.result_json["turn"]["reason_code"] == "model_request_reconciliation_required"
    workspace = case.candidate.binding.workspace_id
    current = status(hub, workspace)
    request = WorkspaceHandoffRequest(**workspace_guard(hub, current.binding, case.inputs),
        action="takeover", reason="核对后端搜索接口。", expected_manifest_digest=current.current_manifest_digest)
    taken = hub.handoffs.request(hub.actor, workspace, request, idempotency_key="takeover")
    workflow = hub.client.retrieve_workflow("engineering-workspace-handoff-takeover-" + taken.command_id)
    wait_for_worker(process, lambda: workflow.get_status().status == "SUCCESS")
    record = hub.handoffs.query(hub.actor, workspace, taken.handoff.handoff_id)
    assert record.state == "human_owned" and record.human_user_id == hub.actor.principal.subject_id
    return record


def check_result(hub, case, handoff, *, recovered):
    run = case.run
    workflows = {w.workflow_id: w for w in hub.client.list_workflows(
        name=WORKFLOW_NAME, load_input=False, load_output=False)}
    assert set(workflows) == {r.workflow_id for r in case.pair.values()} | {run.workflow_id}
    workflow = workflows[run.workflow_id]
    assert workflow.app_version == APPLICATION_VERSION and workflow.queue_name == "models"
    assert (workflow.status, workflow.recovery_attempts) == (("SUCCESS", 2) if recovered else ("PENDING", 1))
    steps = hub.client.list_workflow_steps(run.workflow_id, load_output=False)
    assert [step["function_name"] for step in steps] == (["agent_runtime.advance.apply.v1"] if recovered else [])
    with hub.api.normal.connect() as db:
        rows = {row.run_id: row for row in db.execute(select(agent_runs))}
        assert set(rows) == {r.run_id for r in case.pair.values()} | {run.run_id}
        completed = rows[run.run_id]
        assert completed.state == "succeeded", completed.result_json["turn"]["reason_code"]
        assert completed.result_json["turn"]["reason_code"] == "agent_continue_required"
        assert completed.result_json["handoff"]["summary"] == "只按标题搜索。"
        assert db.scalars(select(agent_operation_waits.c.continuation_run_id)).one() == run.run_id
        assert set(db.scalars(select(agent_messages.c.message_id))) == {case.question, case.answer_id}
        assert db.scalars(select(agent_inbox_deliveries.c.state)).all() == ["processed", "processed"]
        events = db.scalars(select(event_log.c.event_type).where(event_log.c.aggregate_id == run.run_id)).all()
        assert sorted(events) == ["agent_run.finished", "agent_run.model_request_admitted",
                                  "agent_run.queued", "agent_run.started"], events
        requests = db.execute(select(agent_model_requests.c.run_id, agent_model_requests.c.request_record_id,
            agent_model_requests.c.reserved_cost).order_by(agent_model_requests.c.created_at)).all()
        assert [row.run_id for row in requests] == [case.pair["backend"].run_id, run.run_id]
        assert requests[0].request_record_id == case.unknown and requests[0].reserved_cost > 0
        assert completed.result_json["turn"]["request_records"] == [requests[1].request_record_id]
        assert db.scalars(select(workspace_candidates.c.candidate_id)).one() == case.candidate.candidate_id
    workspace = handoff.workspace_id
    assert hub.spaces.query_candidate(hub.actor, workspace, case.candidate.candidate_id).snapshot == case.candidate
    assert hub.handoffs.query(hub.actor, workspace, handoff.handoff_id) == handoff
    assert status(hub, workspace).binding.write_generation == handoff.takeover_spec.binding.write_generation + 1
    summary = hub.agents.summary(hub.actor, case.task)
    budget = summary.budget
    assert len(summary.sessions) == 2 and budget.unknown_request_count == 1
    assert Decimal(budget.unknown_reserved_cost) == requests[0].reserved_cost
    assert Decimal(budget.known_calculated_cost) == Decimal("0.0256") and budget.known_billed_cost is None
    used = requests[0].reserved_cost + Decimal("0.0256")
    assert Decimal(budget.effective_budget_cost) == used and Decimal(budget.remaining_budget) == 20 - used
    print(workflow.status, "执行次数", workflow.recovery_attempts, "步骤数", len(steps),
          "未知预留", budget.unknown_reserved_cost, "已计算", budget.known_calculated_cost,
          "剩余", budget.remaining_budget, budget.currency)
    return completed, requests, budget


def main():
    with isolated_hub() as source, services(*source) as hub, engineering(hub) as worker:
        fixture, _ = source
        print("临时库", fixture.project_name, "工作流版本", APPLICATION_VERSION)
        case = prepare(hub, worker)
        run = case.run
        with worker_process(fixture, case.answer_id, run.run_id) as process:
            def committed():
                with hub.api.normal.connect() as db:
                    return db.scalar(select(agent_runs.c.result_json).where(agent_runs.c.run_id == run.run_id))

            wait_for_worker(process, committed)
            handoff = take_over(hub, case, process)
            print("中断前后端候选提交", case.candidate.candidate_commit, "用户接管", handoff.handoff_id)
        before = check_result(hub, case, handoff, recovered=False)
        with worker_process(fixture, case.answer_id) as process:
            workflow = hub.client.retrieve_workflow(run.workflow_id)
            wait_for_worker(process, lambda: workflow.get_status().status == "SUCCESS")
        assert check_result(hub, case, handoff, recovered=True) == before
        view = hub.tasks.query(hub.actor, case.task)
        session = next(entry for entry in hub.agents.summary(hub.actor, case.task).sessions
                       if entry.session_id == case.pair["backend"].session_id)
        request = StartTaskAgentRequest(**guard(view), work_item_id=case.candidate.binding.work_item_id,
                                       session_id=session.session_id, expected_session_version=session.version)
        code, rejected = hub.agents.start(hub.actor, case.task, request, idempotency_key="retry-backend")
        assert code == 409 and rejected.code == "workspace_write_ownership_conflict", rejected.code
        print("仅续接一次，后端写入仍被拒绝", rejected.code)
    assert not fixture.runtime_dir.exists()
    print("临时库和工作区已清理", datetime.now(UTC).isoformat())


if __name__ == "__main__":
    main()
