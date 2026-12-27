"""DEV-02。在临时 Hub 中按项目任务入口检查暂停、等待和自动续跑。"""

import asyncio
from functools import partial
import json
import os
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx
from sqlalchemy import select

from modules.agent_runtime import application, sdk
from modules.agent_runtime.admission import RuntimeAdmission
from modules.agent_runtime.model_config_application import ModelConfigApplication
from modules.agent_runtime.tables import agent_runs, agent_sessions
from modules.collaboration.application import TaskApplication
from modules.collaboration.development_workflow import register_development_autopilot_handlers
from modules.projects.commands import ProjectApplication
from modules.projects.deployment_adoption import create_project_task
from modules.workflow.autopilot import AutopilotRuntime, run_autopilot_job
from modules.workflow.tables import autopilot_jobs
from packages.contracts.agent.model_configs import DeleteModelConfigRequest
from packages.contracts.agent.sessions import StartTaskAgentRequest
from packages.contracts.projects.settings import ProjectAutomationSettings, UpdateProjectAutomationRequest
from packages.contracts.tasks.requests import CancelTaskRequest, PauseTaskRequest, ResumeTaskRequest
from packages.contracts.workspaces.handoffs import (
    WorkspaceHandoffInputConfirmationRequest,
    WorkspaceHandoffRequest,
)
from tests.fixtures.task_project import PROJECT, task_project
from tests.fixtures.hub import guard, isolated_hub, services
from tests.fixtures.workspace import edit, engineering, status, workspace_guard
from tests.fixtures.agent_mock import _sse_tool_call, _tool_returns


def _dispatch(hub, task_id, reason):
    with hub.worker.normal.connect() as db:
        job = db.scalars(select(autopilot_jobs.c.workflow_id).where(
            autopilot_jobs.c.subject_id == task_id, autopilot_jobs.c.state == "queued",
        )).one()
    result = run_autopilot_job(hub.worker.normal, hub.worker.control, hub.client, job, runtime=hub.runtime)
    assert result["reason_code"] == reason, result
    assert run_autopilot_job(hub.worker.normal, hub.worker.control, hub.client, job, runtime=hub.runtime) == result


def _queued(hub, task_id, rounds):
    with hub.worker.normal.connect() as db:
        run = db.execute(select(
            agent_runs.c.run_id, agent_sessions.c.session_id, agent_sessions.c.auto_continue_rounds,
        ).join(agent_sessions).where(agent_sessions.c.task_id == task_id, agent_runs.c.state == "queued")).one()
    assert run.auto_continue_rounds == rounds
    return run


def _pause(hub, task_id, key):
    task = hub.tasks.query(hub.actor, task_id)
    paused = hub.tasks.pause(hub.actor, task_id, PauseTaskRequest(**guard(task)), idempotency_key="pause-" + key)
    assert paused.status_code == 202 and paused.body.control_revision == task.control_revision


def _resume(hub, task_id, key, reason):
    task = hub.tasks.query(hub.actor, task_id)
    result = hub.tasks.resume(hub.actor, task_id, ResumeTaskRequest(**guard(task)), idempotency_key="resume-" + key)
    assert result.status_code == 200 and result.body.control_revision == task.control_revision
    _dispatch(hub, task_id, reason)


def _check_wait(hub, task_id, executor):
    agents = hub.runtime.agent_runtime
    run = _queued(hub, task_id, 0)
    result = agents.advance_session(run.run_id)
    assert result["turn"]["reason_code"] == "agent_workspace_preparing", result["turn"]["reason_code"]
    wait, = hub.agents.summary(hub.actor, task_id).waits
    status, deletion = ModelConfigApplication(hub.api.normal, hub.api.control).delete_config(
        hub.actor, "start-check", DeleteModelConfigRequest(), project_id=PROJECT, idempotency_key="delete-waiting",
    )
    assert (status, deletion.code) == (409, "model_config_in_use")
    finish = executor.workspaces.finish_materialization

    def finish_while_paused(operation_id, store):
        _pause(hub, task_id, "wait")
        return finish(operation_id, store)

    with patch.object(executor.workspaces, "finish_materialization", finish_while_paused):
        registered = executor.workspace_operation(wait.operation_id)
    assert registered["state"] == "registered" and registered["registration"]["applicable"]
    blocked, = hub.agents.summary(hub.actor, task_id).waits
    assert blocked.resume_blocked_reason == "task_paused" and not blocked.continuation_run_id
    _resume(hub, task_id, "wait", "agent_wait_continuation_queued")
    resumed = _queued(hub, task_id, 0)
    assert resumed.session_id == run.session_id and resumed.run_id != run.run_id
    closed, = hub.agents.run_detail(hub.actor, task_id, run.run_id).waits
    assert closed.state == "closed" and closed.continuation_run_id == resumed.run_id
    assert closed.resume_blocked_reason is None
    print("等待期间不能删除模型，暂停时登记操作结果，恢复后只派发一次且不计自动续跑轮数。", flush=True)


def _check_model_pause(hub, task_id):
    async def pause_during_request(request):
        _pause(hub, task_id, "model")
        await asyncio.sleep(5)
        raise AssertionError("模型请求没有随暂停中断")

    run = _queued(hub, task_id, 0)
    turn = partial(sdk.run_turn, transport=httpx.MockTransport(pause_during_request))
    with patch.object(application, "run_turn", turn):
        result = hub.runtime.agent_runtime.advance_session(run.run_id)
    assert (result["state"], result["turn"]["reason_code"]) == ("interrupted", "task_paused"), result["turn"]["reason_code"]
    _resume(hub, task_id, "model", "developer_continuation_queued")
    resumed = _queued(hub, task_id, 0)
    assert resumed.session_id == run.session_id and resumed.run_id != run.run_id
    # 模型轮询已看见暂停，但用户在中断结果写库前就点了恢复。
    RuntimeAdmission(hub.worker.normal, resumed.run_id).begin()
    _pause(hub, task_id, "early")
    _resume(hub, task_id, "early", "task_progress_already_active")
    stopped = hub.runtime.agent_runtime._finish(resumed.run_id, None, "task_paused")
    assert stopped["state"] == "interrupted"
    _dispatch(hub, task_id, "developer_continuation_queued")
    assert _queued(hub, task_id, 0).session_id == resumed.session_id
    print("模型请求中暂停后，开发任务在原会话中继续。", flush=True)


def _check_limit(hub, task_id, revision):
    def continue_request(request):
        messages = json.loads(request.content)["messages"]
        assert any(name == "task_read" for name, _ in _tool_returns(messages))
        assert not any(call["id"].startswith("invalid") for msg in messages for call in msg.get("tool_calls", ()))
        return _sse_tool_call("offline", f"continue-{limit}-{rounds}", "final_result", {
            "reason": "continue_required", "summary": "已读取任务要求。", "next_action": "继续更新首页。",
        })

    project = ProjectApplication(hub.api.normal)
    for limit in (1, 0):
        saved = project.update_automation(hub.actor, PROJECT, UpdateProjectAutomationRequest(
            expected_project_revision=revision, automation=ProjectAutomationSettings(max_auto_continue_rounds=limit),
        ), idempotency_key=f"limit-{limit}")
        assert saved.status_code == 200, saved.body.code
        revision = saved.body.project.revision
        for rounds in range(limit + 1):
            run = _queued(hub, task_id, rounds)
            turn = partial(sdk.run_turn, transport=httpx.MockTransport(continue_request))
            with patch.object(application, "run_turn", turn):
                result = hub.runtime.agent_runtime.advance_session(run.run_id)
            assert result["turn"]["reason_code"] == "agent_continue_required", result["turn"]["reason_code"]
            _dispatch(hub, task_id, "auto_continue_limit_reached" if rounds == limit else "developer_continuation_queued")
        summary = hub.agents.summary(hub.actor, task_id)
        session, = summary.sessions
        assert session.state == "idle" and session.session_id == run.session_id
        if limit:
            status, manual = hub.agents.start(hub.actor, task_id, StartTaskAgentRequest(
                **guard(summary), work_item_id=session.work_item_id, session_id=session.session_id,
                expected_session_version=session.version,
            ), idempotency_key="manual-continue")
            assert status == 202, manual.code
    print("自动继续上限为 1 和 0 时都能停下，手动继续清零计数。", flush=True)
    return revision


def _check_parallel_wait(hub, body, executor):
    def plan(request):
        return _sse_tool_call("offline", "parallel-plan", "final_result", {
            "reason": "plan_ready", "summary": "页面和脚本可分别修改。", "next_action": "并行开发。",
            "plan": {"contract": "页面和脚本都显示观测地点。", "developers": [
                dict(key="page", goal="更新首页", deliverable="页面", writable_globs=["site/src/index.html"]),
                dict(key="script", goal="更新脚本", deliverable="脚本", writable_globs=["site/src/app.js"]),
            ]},
        })

    created = create_project_task(hub.agents, hub.actor, PROJECT, body, "parallel")
    assert hub.runtime.tasks.run_initial(created.task.command_id).outcome == "ready"
    task_id = created.task.task_id
    _dispatch(hub, task_id, "initial_coordinator_queued")
    agents = hub.runtime.agent_runtime
    turn = partial(sdk.run_turn, transport=httpx.MockTransport(plan))
    with patch.object(application, "run_turn", turn):
        result = agents.advance_session(_queued(hub, task_id, 0).run_id)
    assert result["turn"]["reason_code"] == "agent_plan_ready", result["turn"]["reason_code"]
    _dispatch(hub, task_id, "developers_queued")
    a, b = [s for s in hub.agents.summary(hub.actor, task_id).sessions if s.state == "queued"]
    assert agents.advance_session(a.runs[0].run_id)["turn"]["reason_code"] == "agent_workspace_preparing"
    wait, = hub.agents.summary(hub.actor, task_id).waits
    _pause(hub, task_id, "pending")
    assert agents.advance_session(b.runs[0].run_id)["turn"]["reason_code"] == "task_paused"
    _resume(hub, task_id, "pending", "developers_queued")
    restarted = _queued(hub, task_id, 0)
    assert restarted.session_id == b.session_id
    finish = executor.workspaces.finish_materialization

    def pause_before_finish(operation_id, store):
        _pause(hub, task_id, "parallel")
        return finish(operation_id, store)

    with patch.object(executor.workspaces, "finish_materialization", pause_before_finish):
        assert executor.workspace_operation(wait.operation_id)["registration"]["applicable"]
    assert agents.advance_session(restarted.run_id)["turn"]["reason_code"] == "task_paused"
    _resume(hub, task_id, "parallel", "developers_queued")
    summary = hub.agents.summary(hub.actor, task_id)
    queued = {session.session_id: session.runs[0].run_id for session in summary.sessions if session.state == "queued"}
    assert set(queued) == {a.session_id, b.session_id} and not summary.waits
    closed, = hub.agents.run_detail(hub.actor, task_id, a.runs[0].run_id).waits
    assert closed.continuation_run_id == queued[a.session_id] and queued[b.session_id] != restarted.run_id
    print("并行开发时，一方等待工作区或刚收到结果，另一方都能在原会话继续。", flush=True)


def _check_history(hub, task_id):
    def invalid_handoff(request):
        messages = json.loads(request.content)["messages"]
        if not _tool_returns(messages):
            return _sse_tool_call("offline", "read", "task_read", {})
        return _sse_tool_call("offline", f"invalid-{len(messages)}", "final_result", {})

    run = _queued(hub, task_id, 0)
    turn = partial(sdk.run_turn, transport=httpx.MockTransport(invalid_handoff))
    with patch.object(application, "run_turn", turn):
        result = hub.runtime.agent_runtime.advance_session(run.run_id)
    assert result["turn"]["reason_code"] == "model_request_failed", result["turn"]["reason_code"]
    _pause(hub, task_id, "history")
    _resume(hub, task_id, "history", "developer_continuation_queued")


def _check_interrupted_wait(hub, body, executor):
    agents = hub.runtime.agent_runtime
    created = create_project_task(hub.agents, hub.actor, PROJECT, body, "interrupted-wait")
    assert hub.runtime.tasks.run_initial(created.task.command_id).outcome == "ready"
    task_id = created.task.task_id
    _dispatch(hub, task_id, "initial_developer_queued")
    prep_run = _queued(hub, task_id, 0)
    assert agents.advance_session(prep_run.run_id)["turn"]["reason_code"] == "agent_workspace_preparing"
    prep_wait, = hub.agents.summary(hub.actor, task_id).waits
    assert executor.workspace_operation(prep_wait.operation_id)["registration"]["applicable"]
    run = _queued(hub, task_id, 0)
    item, = hub.agents.summary(hub.actor, task_id).work_items

    def write_and_wait(request):
        tools = dict(_tool_returns(json.loads(request.content)["messages"]))
        if "workspace_create_file" not in tools:
            return _sse_tool_call("offline", "write", "workspace_create_file", {
                "workspace_id": item.workspace_id,
                "path": "site/src/place.js",
                "content_utf8": "export default '山顶';",
            })
        created_file = tools["workspace_create_file"]
        assert created_file["status"] == "applied", created_file
        if "workspace_submit_candidate" not in tools:
            return _sse_tool_call("offline", "submit", "workspace_submit_candidate", {
                "workspace_id": item.workspace_id,
                "expected_workspace_revision": created_file["workspace_revision"],
                "expected_write_generation": created_file["write_generation"],
                "expected_manifest_digest": created_file["manifest_digest"],
            })
        operation_id = tools["workspace_submit_candidate"]["operation_id"]
        if "await_operation" not in tools:
            return _sse_tool_call("offline", "wait", "await_operation", {"operation_id": operation_id})
        reply = tools["await_operation"]
        assert reply["operation_id"] == operation_id and reply["registration"]["applicable"]
        return _sse_tool_call("offline", "done", "final_result", {
            "reason": "continue_required", "summary": "地点已保存并冻结候选。", "next_action": "继续核对首页。",
        })

    async def pause_before_commit(**kwargs):
        output = await sdk.run_turn(**kwargs, transport=httpx.MockTransport(write_and_wait))
        assert output.deferred
        _pause(hub, task_id, "register")
        return output

    with (
        patch.object(application, "run_turn", pause_before_commit),
        patch("modules.workspaces.candidate_freeze._container_ids", lambda: ()),
    ):
        waiting = agents.advance_session(run.run_id)
    assert waiting["turn"]["outcome"] == "waiting_condition", waiting["turn"]["reason_code"]
    wait, = hub.agents.summary(hub.actor, task_id).waits
    _resume(hub, task_id, "register", "task_progress_already_active")
    executor._development.registered_readers = lambda binding: ()
    with patch("modules.workspaces.candidate_freeze._container_ids", lambda: ()):
        assert executor.workspace_operation(wait.operation_id)["registration"]["applicable"]
    continuation = _queued(hub, task_id, 0)
    _pause(hub, task_id, "queued")
    assert agents.advance_session(continuation.run_id)["turn"]["reason_code"] == "task_paused"
    _resume(hub, task_id, "queued", "developer_continuation_queued")
    resumed = _queued(hub, task_id, 0)
    assert resumed.session_id == run.session_id and resumed.run_id != continuation.run_id
    turn = partial(sdk.run_turn, transport=httpx.MockTransport(write_and_wait))
    with patch.object(application, "run_turn", turn):
        result = agents.advance_session(resumed.run_id)
    assert result["turn"]["reason_code"] == "agent_continue_required", result["turn"]["reason_code"]
    _dispatch(hub, task_id, "auto_continue_limit_reached")
    print("登记等待前、工具续跑出队前分别暂停，恢复后模型收到原候选结果，自动继续上限仍为 0。", flush=True)


def _check_handoff(hub, task_id, executor, inputs):
    _pause(hub, task_id, "takeover")
    _resume(hub, task_id, "takeover", "developer_continuation_queued")
    run = _queued(hub, task_id, 0)
    request, _, _ = RuntimeAdmission(hub.worker.normal, run.run_id).begin()
    workspace = request.context.work_item_spec.workspace.workspace_id
    hub.handoffs.client = hub.client

    def transfer(action, handoff_id=None):
        current = status(hub, workspace)
        body = WorkspaceHandoffRequest(**workspace_guard(hub, current.binding, inputs),
            action=action, handoff_id=handoff_id, reason="核对首页文案", expected_manifest_digest=current.current_manifest_digest)
        accepted = hub.handoffs.request(hub.actor, workspace, body, idempotency_key=action)
        registered = executor.workspace_operation(f"workspace-handoff-{action}-{accepted.command_id}")
        assert registered["state"] == "registered", registered["code"]
        return hub.handoffs.query(hub.actor, workspace, accepted.handoff.handoff_id)

    taken = transfer("takeover")
    assert taken.state == "human_owned"
    interrupted = hub.runtime.agent_runtime._finish(run.run_id, None, None, handoff={"reason": "agent_continue_required"})
    assert interrupted["turn"]["reason_code"] == "workspace_handoff_active"
    path = "site/src/index.html"
    original = (hub.directory / "static-site" / path).read_bytes()
    edit(hub, executor, workspace, inputs, path, original + "\n<!-- 已核对首页 -->\n".encode("utf-8"))
    returned = transfer("return", taken.handoff_id)
    assert returned.state == "agent_owned" and [change.path for change in returned.changes] == [path]
    task = hub.tasks.query(hub.actor, task_id)
    assert task.input_status == "needs_review"
    confirmed = hub.handoffs.confirm_input(hub.actor, workspace, taken.handoff_id,
        WorkspaceHandoffInputConfirmationRequest(**guard(task), returned_snapshot=returned.returned.snapshot),
        idempotency_key="confirm")
    _dispatch(hub, task_id, "developer_continuation_queued")
    resumed = _queued(hub, task_id, 0)
    request, _, _ = RuntimeAdmission(hub.worker.normal, resumed.run_id).begin()
    assert resumed.session_id == run.session_id and request.context.work_item_spec.handoff.handoff_id == taken.handoff_id
    assert request.runtime_input.expected_input_validity_revision == confirmed.input_validity_revision
    print("人工接管、修改和交还后，原会话使用已确认的工作区变更和新输入版本。", flush=True)
    return resumed.run_id


def _check_cancel(hub, task_id, run_id):
    task = hub.tasks.query(hub.actor, task_id)
    result = hub.tasks.cancel(hub.actor, task_id, CancelTaskRequest(
        expected_version=task.version, expected_control_revision=task.control_revision, cancel_reason="user_stopped",
    ), idempotency_key="stop")
    assert result.status_code == 202 and result.body.control_revision == task.control_revision + 1
    late = hub.runtime.agent_runtime._finish(run_id, None, None, handoff={"reason": "agent_continue_required"})
    assert late["state"] == "interrupted" and late["fenced_control_revision"] == result.body.control_revision
    with hub.worker.normal.connect() as db:
        assert not db.scalar(select(autopilot_jobs.c.workflow_id).where(autopilot_jobs.c.state == "queued"))
        assert not db.scalar(select(agent_runs.c.run_id).where(agent_runs.c.state.in_(("queued", "running"))))
    print("取消后的迟到回报没有派发新 Run 或自动任务。")


if __name__ == "__main__":
    register_development_autopilot_handlers()
    with TemporaryDirectory(prefix="ch-dev02-") as root, patch.dict(os.environ, CLOUDHELM_STATE_ROOT=root):
        with isolated_hub() as source, services(*source) as hub, task_project(hub) as body, engineering(hub) as executor:
            agents = application.AgentRuntimeApplication(hub.worker.normal, hub.client, control_engine=hub.worker.control,
                source_loader=executor.load_source_context, code_reader=executor.read_source_code,
                workspace_reader=executor.read_workspace_code,
                workspace_editor=executor.read_workspace_code, stage_workspace_content=executor.stage_mutation_content,
                apply_workspace_edit=executor.apply_workspace_mutation_sync,
                sync_workspace_environment=executor._development.sync_workspace_development_source)
            tasks = TaskApplication(hub.worker.normal, hub.worker.control, hub.client)
            hub.runtime = AutopilotRuntime(hub.worker.normal, hub.worker.control, hub.client, tasks, executor, agents)
            created = create_project_task(hub.agents, hub.actor, PROJECT, body, "dev02")
            assert tasks.run_initial(created.task.command_id).outcome == "ready"
            task_id = created.task.task_id
            _dispatch(hub, task_id, "initial_developer_queued")
            _check_wait(hub, task_id, executor)
            _check_model_pause(hub, task_id)
            _check_history(hub, task_id)
            revision = _check_limit(hub, task_id, body.expected_project_revision)
            print("final_result 校验失败后能继续发出模型请求，历史中保留了 task_read 的结果。")
            run_id = _check_handoff(hub, task_id, executor, created.input_set_ref)
            _check_cancel(hub, task_id, run_id)
            _check_parallel_wait(hub, body.model_copy(update={
                "expected_project_revision": revision, "collaboration_mode": "multi",
            }), executor)
            _check_interrupted_wait(hub, body.model_copy(update={
                "expected_project_revision": revision,
            }), executor)
