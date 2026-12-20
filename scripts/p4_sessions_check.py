"""中断三次开发会话进程，检查等待、回信、续接和费用。不会调用模型。"""

import asyncio
from hashlib import sha256
import json

from pydantic_ai.exceptions import CallDeferred
from pydantic_ai.messages import ModelMessagesTypeAdapter, ModelResponse, ToolCallPart
from sqlalchemy import select

from database.uow import UnitOfWork
from modules.agent_runtime.admission import RuntimeAdmission, current_run
from modules.agent_runtime.application import AgentRuntimeApplication
from modules.agent_runtime.billing import model_request_cost, model_request_unknown
from modules.agent_runtime.context import read_context_spec_in_uow
from modules.agent_runtime.operation_tables import agent_operation_waits
from modules.agent_runtime.operations import load_deferred_results_in_uow
from modules.agent_runtime.tables import agent_histories, agent_model_requests, agent_runs
from modules.collaboration.errors import TaskBoundaryError
from modules.collaboration.message_tables import agent_messages
from modules.collaboration.tables import task_wait_conditions
from packages.contracts.p1.task_requests import PauseTaskRequest, ResumeTaskRequest
from packages.contracts.p2.messages import SendMessage
from packages.contracts.p2.tool_protocol import NAMED_TOOL_ACTIONS
from scripts.p4_sessions_fixture import create_pair, guard, interrupt, isolated_hub, services

CALL_ID = "await-search"


def wait_for_reply(hub):
    task, pair = create_pair(hub)
    front, back = pair["frontend"], pair["backend"]
    for run in (front, back):
        RuntimeAdmission(hub.worker.normal, run.run_id).begin()
    question = hub.inbox.send_message(front.run_id, SendMessage(
        message_id="field", recipient_key="backend", body="按标题还是正文搜索？"))["message_id"]
    try:
        hub.inbox.await_answer(front.run_id, question)
    except CallDeferred as deferred:
        assert deferred.metadata == {"operation_id": question}
    else:
        raise AssertionError("未收到回复就结束了等待")
    tool = next(name for name, action in NAMED_TOOL_ACTIONS.items() if action == "message.await")
    call = ToolCallPart(tool, {"question_id": question}, tool_call_id=CALL_ID)
    messages = ModelMessagesTypeAdapter.dump_json([ModelResponse(parts=[call])])
    history = json.dumps(json.loads(messages), ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    runtime = AgentRuntimeApplication(hub.worker.normal, hub.client)
    turn = runtime._finish(front.run_id, history, None, pending=((CALL_ID, question),))["turn"]
    assert turn["outcome"] == "waiting_condition" and turn["history_delta"]["digest"] == "sha256:" + sha256(history).hexdigest()
    return task, pair, question, turn["wait_condition_refs"][0]["object_id"], turn["history_delta"]["digest"]


def answer_while_paused(hub, task, pair, question):
    back = pair["backend"]
    incoming, = hub.inbox.read_inbox(back.run_id)
    assert incoming["message_id"] == question and incoming["sender_session_id"] == pair["frontend"].session_id
    hub.inbox.mark_processed(back.run_id, question)
    request = PauseTaskRequest(**guard(hub.tasks.query(hub.actor, task)))
    paused = hub.tasks.pause(hub.actor, task, request, idempotency_key="pause")
    assert paused.status_code == 202 and paused.body.state == "paused", paused.body.code
    reply = SendMessage(message_id="answer", recipient_key="frontend", reply_to=question, body="只按标题搜索。")
    saved = hub.inbox.send_message(back.run_id, reply)
    assert saved["state"] == "queued" and saved["recipient_session_id"] == pair["frontend"].session_id
    return reply, saved["message_id"]


def reserve_request(hub, run_id):
    # 只调用请求前的登记事务，不创建网络客户端，也不写 usage 或账单。
    with UnitOfWork(hub.worker.normal) as uow:
        task, _, run, request, _ = current_run(uow, run_id)
        spec = read_context_spec_in_uow(uow, task, run, request)
    body = b'{"input":"search"}'
    admission = RuntimeAdmission(hub.worker.normal, run_id)
    return asyncio.run(admission.model_request("sha256:" + sha256(body).hexdigest(), len(body), read_spec=spec))


def resume_and_reserve(hub, task, pair, history, reply, answer_id):
    with hub.api.normal.connect() as db:
        assert db.scalars(select(agent_messages.c.message_id).where(agent_messages.c.kind == "answer")).one() == answer_id
    paused = hub.tasks.query(hub.actor, task)
    assert paused.state == "paused"
    request = ResumeTaskRequest(**guard(paused))
    resumed = hub.tasks.resume(hub.actor, task, request, idempotency_key="resume")
    assert resumed.status_code == 200 and resumed.body.state == "active", resumed.body.code
    assert hub.tasks.resume(hub.actor, task, request, idempotency_key="resume") == resumed
    assert hub.inbox.send_message(pair["backend"].run_id, reply)["message_id"] == answer_id
    with UnitOfWork(hub.worker.normal) as uow:
        state, continuation = uow.connection.execute(select(
            task_wait_conditions.c.state, agent_operation_waits.c.continuation_run_id
        ).select_from(agent_operation_waits.join(task_wait_conditions))).one()
        assert state == "closed" and continuation
        _, session, run, start, _ = current_run(uow, continuation)
        assert session["session_id"] == pair["frontend"].session_id and run["state"] == "queued"
        assert start.runtime_input.committed_history.digest == history
        stored = uow.connection.scalar(select(agent_histories.c.value_json).where(
            agent_histories.c.session_id == session["session_id"], agent_histories.c.history_key == history))
        assert stored[0]["parts"][0]["tool_call_id"] == CALL_ID
        answer = load_deferred_results_in_uow(uow, run, start)[CALL_ID]
        assert answer["message_id"] == answer_id and answer["body"] == reply.body
    RuntimeAdmission(hub.worker.normal, continuation).begin()
    return continuation, reserve_request(hub, continuation)


def check_unknown_cost(hub, pair, continuation, record):
    try:
        RuntimeAdmission(hub.worker.normal, continuation).begin()
    except TaskBoundaryError as error:
        assert error.code == "model_request_reconciliation_required", error.code
    else:
        raise AssertionError("重复执行了费用未知的请求")
    try:
        reserve_request(hub, pair["backend"].run_id)
    except TaskBoundaryError as error:
        assert error.code == "model_budget_exhausted", error.code
    else:
        raise AssertionError("未扣除前端已预留的费用")
    with hub.api.normal.connect() as db:
        requests = agent_model_requests.c
        row = db.execute(select(requests.request_record_id, requests.run_id, requests.reserved_cost,
                                model_request_cost(), model_request_unknown())).one()
        assert row[:2] == (record, continuation) and row[4] and row[2] == row[3] > 0
        assert set(db.scalars(select(agent_runs.c.run_id))) == {r.run_id for r in pair.values()} | {continuation}
        assert len(db.scalars(select(agent_messages.c.message_id)).all()) == 2
        print("登记 1 次，usage 未知，预算仍扣除预留的", row[2], "USD，重复开始和超预算申请均被拒。")


def main():
    with isolated_hub() as source:
        (task, pair, question, wait_id, history), first = interrupt(source, wait_for_reply)
        wait, = first["waits"]
        front = pair["frontend"]
        assert (wait["wait_condition_id"], wait["session_id"], wait["from_run_id"], wait["operation_id"]) == (
            wait_id, front.session_id, front.run_id, question)
        assert wait["continuation_run_id"] is None and len(first["agent_sessions"]) == 2
        states = {row["session_id"]: row["state"] for row in first["agent_sessions"]}
        assert states == {front.session_id: "idle", pair["backend"].session_id: "running"}
        print("中断后等待仍在，原问题", question, flush=True)
        (reply, answer_id), second = interrupt(source, answer_while_paused, task, pair, question)
        assert second["waits"] == [wait] and all(s["task_state"] == "paused" for s in second["agent_sessions"])
        queued = {item["workflow_id"] for item in second["workflows"] if item["queue"] == "models"}
        assert queued == {r.workflow_id for r in pair.values()}
        print("暂停时回复已保存，未续接。", flush=True)
        (continuation, record), last = interrupt(source, resume_and_reserve, task, pair, history, reply, answer_id)
        assert not last["waits"] and last["unknown_model_costs"] == [record]
        assert front.session_id in last["blockers"]["sessions"]
        workflows = {item["workflow_id"]: item["business_id"] for item in last["workflows"] if item["queue"] == "models"}
        assert len(workflows) == 3 and queued < workflows.keys()
        assert set(workflows.values()) == {front.run_id, pair["backend"].run_id, continuation}
        print("重试恢复和投递后，原前端会话只新增一次续接", continuation, flush=True)
        with services(*source) as hub:
            check_unknown_cost(hub, pair, continuation, record)


if __name__ == "__main__":
    main()
