"""开发内循环增强（只读并发、同步编辑、报错线索、上下文压缩）与多 Agent 接口变更提案端到端集成测试。"""

from __future__ import annotations

from contextlib import ExitStack, contextmanager
from functools import partial
from importlib import import_module
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import time
from types import SimpleNamespace
from unittest.mock import patch

from dbos import DBOS
import httpx
from pydantic_ai.messages import (
    ModelMessagesTypeAdapter,
    ModelRequest,
    ModelResponse,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)
from sqlalchemy import select, text

from database.connection import create_engine_from_settings
from database.uow import UnitOfWork
from modules.agent_runtime import application as runtime_app_module
from modules.agent_runtime.admission import RuntimeAdmission
from modules.agent_runtime.compaction import (
    COMPACTION_MARKER,
    HISTORY_HARD_LIMIT_BYTES,
    _jsonb_text_bytes,
    compact_history_if_needed,
)
from modules.agent_runtime.context import assemble_context, read_context_spec_in_uow
from modules.agent_runtime.model_config_application import ModelConfigApplication
from modules.agent_runtime.tables import agent_runs, agent_sessions
from modules.agent_runtime.workspace_edits import WorkspaceEditGateway
from modules.agent_runtime.workspace_tools import WorkspaceCodeGateway
from modules.collaboration.application import TaskApplication
from modules.collaboration.proposal_tables import interface_change_notices
from modules.collaboration.tables import tasks as tasks_table, work_items as work_items_table
from modules.integration.composition import latest_composition
from modules.projects.commands import ProjectApplication
from modules.projects.deployment_adoption import create_project_task
from modules.repositories.commands import RepositoryApplication
from modules.sync.tables import event_log
from modules.workflow.tables import autopilot_jobs
from packages.contracts.agent.model_configs import UpsertModelConfigRequest
from packages.contracts.agent.runtime import RuntimeStartRequest
from packages.contracts.agent.sessions import StartTaskAgentRequest
from packages.contracts.agent.workspace_edits import (
    WorkspaceApplyPatch,
    WorkspaceCreateFile,
    WorkspaceDeleteFile,
    WorkspacePatchHunk,
)
from packages.contracts.agent.workspace_sandbox import SandboxCommandError, validate_sandbox_argv
from packages.contracts.agent.workspace_tools import WorkspaceReadFile
from packages.contracts.projects.settings import (
    CreateProjectApiRequest,
    DeliveryPolicy,
    ProjectAutomationSettings,
    UpdateProjectAutomationRequest,
)
from packages.contracts.projects.sources import ImportGitSourceRequest
from packages.contracts.tasks.proposals import (
    InterfaceChangeDecision,
    InterfacePathTransfer,
    InterfaceWorkItemEffect,
    ResolveInterfaceProposalRequest,
)
from packages.contracts.tasks.requests import CreateProjectTask, TaskBudget
from tests.fixtures.agent_mock import QUEUES, _extract_round_state, _sse_tool_call, _task_debug, _wait_until
from tests.fixtures.hub import guard, isolated_hub, services
from tests.fixtures.samples.__main__ import git
from tests.fixtures.task_project import PROJECT as SITE_PROJECT, task_project
from tests.fixtures.workspace import engineering, status as workspace_status

PROPOSAL_PROJECT = "collab-proposals"


def _sse_tool_calls(model: str, calls: list[tuple[str, str, dict]]) -> httpx.Response:
    """构造单轮包含多个并行 tool_calls 的 SSE 响应。"""
    encoded = [
        {
            "index": idx,
            "id": call_id,
            "type": "function",
            "function": {"name": name, "arguments": json.dumps(arguments, ensure_ascii=False)},
        }
        for idx, (call_id, name, arguments) in enumerate(calls)
    ]
    chunk = {"id": f"mock-batch-{calls[0][0]}", "object": "chat.completion.chunk", "created": int(time.time()), "model": model}
    frames = [
        {**chunk, "choices": [{"index": 0, "delta": {"role": "assistant", "tool_calls": encoded}, "finish_reason": None}]},
        {**chunk, "choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]},
        {**chunk, "choices": [], "usage": {"prompt_tokens": 180, "completion_tokens": 60, "total_tokens": 240}},
    ]
    data = "".join("data: " + json.dumps(frame, ensure_ascii=False) + "\n\n" for frame in frames) + "data: [DONE]\n\n"
    return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, content=data)


def _setup_site_run(hub, executor, *, writable_globs: tuple[str, ...]):
    """在观星手册项目下创建任务、启动开发 Run 并完成工作区物化，返回 (task_id, run_id, workspace_id)。"""
    with task_project(hub) as body:
        body = body.model_copy(update={"writable_globs": writable_globs, "human_test": "disabled"})
        created = create_project_task(hub.agents, hub.actor, SITE_PROJECT, body, "inner-loop-task")
    task_id = created.task.task_id
    tasks_app = TaskApplication(hub.worker.normal, hub.worker.control, hub.client, build_control=executor)
    assert tasks_app.run_initial(created.task.command_id).outcome == "ready"
    task = hub.tasks.query(hub.actor, task_id)
    item, = task.work_items
    code, started = hub.agents.start(
        hub.actor, task_id,
        StartTaskAgentRequest(**guard(task), work_item_id=item.work_item_id),
        idempotency_key="inner-loop-start",
    )
    assert code == 202, started.code
    agents = runtime_app_module.AgentRuntimeApplication(
        hub.worker.normal, hub.client,
        control_engine=hub.worker.control,
        source_loader=executor.load_source_context,
        code_reader=executor.read_source_code,
        handoff_loader=executor.load_handoff_context,
        workspace_reader=executor.read_workspace_code,
        workspace_editor=executor.read_workspace_code,
        stage_workspace_content=executor.stage_mutation_content,
        apply_workspace_edit=executor.apply_workspace_mutation_sync,
        candidate_reader=executor.read_candidate_code,
    )
    prep = agents.advance_session(started.run_id)
    assert prep["turn"]["reason_code"] == "agent_workspace_preparing", prep
    wait, = hub.agents.summary(hub.actor, task_id).waits
    assert executor.workspace_operation(wait.operation_id)["state"] == "registered"
    with UnitOfWork(hub.worker.normal) as uow:
        run_id = uow.connection.scalar(
            select(agent_runs.c.run_id)
            .where(agent_runs.c.session_id == started.session_id, agent_runs.c.state == "queued")
            .order_by(agent_runs.c.created_at.desc())
            .limit(1)
        )
    assert run_id is not None and run_id != started.run_id
    workspace_id = hub.agents.summary(hub.actor, task_id).work_items[0].workspace_id
    return task_id, started.session_id, run_id, workspace_id, agents


def check_readonly_concurrency_and_sync_edits(hub, executor) -> dict[str, object]:
    """组 1：只读并发、同步单文件编辑（含幂等）及报错现场线索。"""
    task_id, session_id, run_id, workspace_id, agents = _setup_site_run(
        hub, executor, writable_globs=("site/**",),
    )

    # 1.1 通过真实 ToolGateway + run_turn 验证：6 个只读工具真正并发、混合写工具被 ModelRetry 拒绝、超 8 个只读被拒绝
    inflight = 0
    max_inflight = 0
    inflight_lock = threading.Lock()
    concurrent_barrier = threading.Barrier(6, timeout=5.0)
    batch_state = {
        "step": 0,
        "mixed_retry_seen": False,
        "over_limit_retry_seen": False,
        "concurrent_returns": 0,
    }

    orig_read_ws = executor.read_workspace_code

    def timed_read_ws(spec, name, query):
        nonlocal inflight, max_inflight
        is_readonly = name in {"workspace.list_directory", "workspace.read_file", "workspace.search"}
        if is_readonly:
            with inflight_lock:
                inflight += 1
                if inflight > max_inflight:
                    max_inflight = inflight
            # 6 个只读工具必须全部同时到达屏障，证明真正并发且无锁冲突
            if batch_state["step"] == 1:
                concurrent_barrier.wait()
        try:
            return orig_read_ws(spec, name, query)
        finally:
            if is_readonly:
                with inflight_lock:
                    inflight -= 1

    def concurrency_router(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        model = body["model"]
        messages = body["messages"]
        step = batch_state["step"]
        batch_state["step"] += 1

        if step == 0:
            # 一次并发 6 个只读工具调用
            return _sse_tool_calls(model, [
                ("ro-1", "workspace_list_directory", {"workspace_id": workspace_id, "path": "site/src"}),
                ("ro-2", "workspace_read_file", {"workspace_id": workspace_id, "path": "site/src/index.html"}),
                ("ro-3", "workspace_read_file", {"workspace_id": workspace_id, "path": "site/src/app.js"}),
                ("ro-4", "workspace_search", {"workspace_id": workspace_id, "query": "观星"}),
                ("ro-5", "workspace_list_directory", {"workspace_id": workspace_id, "path": ""}),
                ("ro-6", "workspace_search", {"workspace_id": workspace_id, "query": "h1", "case_sensitive": False}),
            ])
        if step == 1:
            # 核对 6 个只读返回全部成功
            tool_msgs = [m for m in messages if m.get("role") == "tool" and (m.get("tool_call_id") or "").startswith("ro-")]
            assert len(tool_msgs) == 6, f"应收到 6 条并发只读结果，实际 {len(tool_msgs)}"
            for msg in tool_msgs:
                parsed = json.loads(msg["content"])
                assert parsed.get("status") != "rejected", parsed
            batch_state["concurrent_returns"] = len(tool_msgs)
            # 发起只读 + 写混合批次 -> 预期触发 ModelRetry 且写工具未落盘
            return _sse_tool_calls(model, [
                ("mix-1", "workspace_read_file", {"workspace_id": workspace_id, "path": "site/src/index.html"}),
                ("mix-2", "workspace_create_file", {
                    "workspace_id": workspace_id,
                    "path": "site/src/should_not_exist.js",
                    "content_utf8": "export const nope = 1;\n",
                }),
            ])
        if step == 2:
            mix_msgs = [m for m in messages if m.get("role") == "tool" and (m.get("tool_call_id") or "").startswith("mix-")]
            assert any("写操作" in str(m.get("content", "")) for m in mix_msgs), mix_msgs
            batch_state["mixed_retry_seen"] = True
            # 发起 9 个只读工具调用 -> 超过 MAX_READ_ONLY_BATCH=8 触发 ModelRetry
            return _sse_tool_calls(model, [
                (f"over-{idx}", "workspace_list_directory", {"workspace_id": workspace_id, "path": ""})
                for idx in range(9)
            ])
        if step == 3:
            over_msgs = [m for m in messages if m.get("role") == "tool" and (m.get("tool_call_id") or "").startswith("over-")]
            assert any("8" in str(m.get("content", "")) for m in over_msgs), over_msgs
            batch_state["over_limit_retry_seen"] = True
            return _sse_tool_call(model, "finish-ro", "final_result", {
                "reason": "continue_required",
                "summary": "已完成并发只读与批次限制核验。",
                "next_action": "继续检查同步编辑与报错线索。",
            })
        raise AssertionError(f"意外的模型请求轮次 step={step}")

    agents.workspace_reader = timed_read_ws
    try:
        with patch.object(
            runtime_app_module, "run_turn",
            partial(runtime_app_module.run_turn, transport=httpx.MockTransport(concurrency_router)),
        ):
            turn_res = agents.advance_session(run_id)
    finally:
        agents.workspace_reader = executor.read_workspace_code

    assert turn_res["state"] == "succeeded", turn_res
    assert batch_state["concurrent_returns"] == 6
    assert max_inflight == 6, f"6 个只读工具未能同时并发，最大同时在途数={max_inflight}"
    assert batch_state["mixed_retry_seen"] is True
    assert batch_state["over_limit_retry_seen"] is True

    # 确认混合批次里的写文件并未落盘
    ws_after_ro = workspace_status(hub, workspace_id)
    assert all(item.path != "site/src/should_not_exist.js" for item in ws_after_ro.files)

    # 1.2 启动一个新的活跃 Run 供直接测试 WorkspaceEditGateway / WorkspaceCodeGateway 与上下文检查
    summary = hub.agents.summary(hub.actor, task_id)
    sess = next(s for s in summary.sessions if s.session_id == session_id)
    code, run2 = hub.agents.start(
        hub.actor, task_id,
        StartTaskAgentRequest(
            **guard(summary),
            work_item_id=sess.work_item_id,
            session_id=sess.session_id,
            expected_session_version=sess.version,
        ),
        idempotency_key="inner-loop-run-2",
    )
    assert code == 202, run2.code
    RuntimeAdmission(hub.worker.normal, run2.run_id).begin()

    # 在本轮编辑推进工作项版本前组装上下文，供组 2 校验精简结构与中文指令
    with UnitOfWork(hub.worker.normal) as uow:
        task_row = uow.connection.execute(select(tasks_table).where(tasks_table.c.task_id == task_id)).mappings().one()
        run_row = uow.connection.execute(select(agent_runs).where(agent_runs.c.run_id == run2.run_id)).mappings().one()
        start_req = RuntimeStartRequest.model_validate(run_row["start_json"])
        spec = read_context_spec_in_uow(uow, task_row, run_row, start_req)
    context_payload, _, instructions = assemble_context(
        spec, executor.load_source_context, executor.load_handoff_context, executor.read_candidate_code,
        code_reader=executor.read_source_code,
    )

    edit_gw = WorkspaceEditGateway(
        hub.worker.normal,
        hub.client,
        executor.read_workspace_code,
        executor.stage_mutation_content,
        apply_edit=executor.apply_workspace_mutation_sync,
    )
    code_gw = WorkspaceCodeGateway(hub.worker.normal, executor.read_workspace_code)

    base_rev = ws_after_ro.binding.workspace_revision
    base_gen = ws_after_ro.binding.write_generation

    # 缺父目录且 create_parents=False -> 返回 storage_path_unavailable + missing_parent + hint
    nested_path = "site/src/nested/sub/note.js"
    no_parent = edit_gw.submit(
        run2.run_id, "edit-no-parent", "workspace.create_file",
        WorkspaceCreateFile(workspace_id=workspace_id, path=nested_path, content_utf8="const a = 1;\n", create_parents=False),
    )
    assert no_parent["status"] == "rejected" and no_parent["code"] == "storage_path_unavailable", no_parent
    assert no_parent.get("missing_parent") == "site/src/nested/sub" and no_parent.get("hint"), no_parent

    # 带 create_parents=True 同步创建 -> 直接返回 status="applied"、行数、摘要、递增版本号
    create_req = WorkspaceCreateFile(
        workspace_id=workspace_id,
        path=nested_path,
        content_utf8="const alpha = 1;\nconst beta = 2;\nconst dup = 0;\nconst dup = 0;\n",
        create_parents=True,
    )
    created = edit_gw.submit(run2.run_id, "edit-create-1", "workspace.create_file", create_req)
    assert created["status"] == "applied", created
    assert created["workspace_revision"] == base_rev + 1 and created["write_generation"] == base_gen + 1, created
    assert created["lines_added"] == 4 and created["lines_removed"] == 0 and created["total_lines"] == 4, created
    assert created["file_digest"].startswith("sha256:") and created["manifest_digest"].startswith("sha256:"), created

    # 相同 tool_call_id + 相同参数幂等重放 -> 返回一致结果，不再递增版本号
    replayed = edit_gw.submit(run2.run_id, "edit-create-1", "workspace.create_file", create_req)
    assert replayed["status"] == "applied", replayed
    assert replayed["operation_id"] == created["operation_id"]
    assert replayed["workspace_revision"] == created["workspace_revision"]
    assert replayed["manifest_digest"] == created["manifest_digest"]
    assert replayed["file_digest"] == created["file_digest"]

    # 单 hunk 补丁
    single_patch = edit_gw.submit(
        run2.run_id, "edit-patch-single", "workspace.apply_patch",
        WorkspaceApplyPatch(
            workspace_id=workspace_id,
            path=nested_path,
            old_text="const alpha = 1;",
            new_text="const alpha = 10;\nconst gamma = 3;",
        ),
    )
    assert single_patch["status"] == "applied", single_patch
    assert single_patch["hunks_applied"] == 1
    assert single_patch["lines_added"] == 2 and single_patch["lines_removed"] == 1 and single_patch["total_lines"] == 5
    assert single_patch["workspace_revision"] == base_rev + 2

    # 多 hunk 补丁（2 处原子替换）
    multi_patch = edit_gw.submit(
        run2.run_id, "edit-patch-multi", "workspace.apply_patch",
        WorkspaceApplyPatch(
            workspace_id=workspace_id,
            path=nested_path,
            edits=(
                WorkspacePatchHunk(old_text="const alpha = 10;", new_text="const alpha = 100;"),
                WorkspacePatchHunk(old_text="const beta = 2;", new_text="const beta = 20;"),
            ),
        ),
    )
    assert multi_patch["status"] == "applied", multi_patch
    assert multi_patch["hunks_applied"] == 2
    assert multi_patch["workspace_revision"] == base_rev + 3
    read_back = code_gw.query(run2.run_id, "workspace.read_file", WorkspaceReadFile(workspace_id=workspace_id, path=nested_path))
    assert "const alpha = 100;" in read_back["content"] and "const beta = 20;" in read_back["content"]

    # 1.3 各类报错现场线索验证
    # a) workspace_patch_no_match -> hunk_index + nearest_match
    no_match = edit_gw.submit(
        run2.run_id, "err-no-match", "workspace.apply_patch",
        WorkspaceApplyPatch(
            workspace_id=workspace_id,
            path=nested_path,
            edits=(
                WorkspacePatchHunk(old_text="const alpha = 100;", new_text="const alpha = 101;"),
                WorkspacePatchHunk(old_text="const beta = 999;", new_text="const beta = 200;"),
            ),
        ),
    )
    assert no_match["status"] == "rejected" and no_match["code"] == "workspace_patch_no_match", no_match
    assert no_match["hunk_index"] == 1, no_match
    nearest = no_match.get("nearest_match")
    assert isinstance(nearest, dict) and nearest.get("start_line") >= 1 and "const beta = 20;" in nearest.get("snippet", ""), no_match

    # b) workspace_patch_ambiguous -> match_lines + match_count
    ambiguous = edit_gw.submit(
        run2.run_id, "err-ambiguous", "workspace.apply_patch",
        WorkspaceApplyPatch(
            workspace_id=workspace_id,
            path=nested_path,
            old_text="const dup = 0;",
            new_text="const dup = 1;",
        ),
    )
    assert ambiguous["status"] == "rejected" and ambiguous["code"] == "workspace_patch_ambiguous", ambiguous
    assert ambiguous["match_count"] == 2 and len(ambiguous["match_lines"]) == 2, ambiguous

    # c) workspace_path_not_assigned -> 区分受保护路径与越界路径并带回 writable_globs
    denied_protected = edit_gw.submit(
        run2.run_id, "err-protected", "workspace.create_file",
        WorkspaceCreateFile(workspace_id=workspace_id, path="site/.env", content_utf8="A=1\n"),
    )
    assert denied_protected["status"] == "rejected" and denied_protected["code"] == "workspace_path_not_assigned", denied_protected
    assert denied_protected["reason"] == "protected_path" and denied_protected["writable_globs"] == ["site/**"], denied_protected

    denied_outside = edit_gw.submit(
        run2.run_id, "err-outside", "workspace.apply_patch",
        WorkspaceApplyPatch(workspace_id=workspace_id, path="compose.yaml", old_text="services:", new_text="services:\n"),
    )
    assert denied_outside["status"] == "rejected" and denied_outside["code"] == "workspace_path_not_assigned", denied_outside
    assert denied_outside["reason"] == "outside_writable_globs" and denied_outside["writable_globs"] == ["site/**"], denied_outside

    # d) workspace_code_line_out_of_range -> 带回 total_lines
    out_of_range = code_gw.query(
        run2.run_id, "workspace.read_file",
        WorkspaceReadFile(workspace_id=workspace_id, path=nested_path, start_line=999),
    )
    assert out_of_range["status"] == "rejected" and out_of_range["code"] == "workspace_code_line_out_of_range", out_of_range
    assert out_of_range["total_lines"] == 5 and out_of_range["requested_start_line"] == 999, out_of_range

    # e) 同步删除文件
    deleted = edit_gw.submit(
        run2.run_id, "edit-delete-1", "workspace.delete_file",
        WorkspaceDeleteFile(workspace_id=workspace_id, path=nested_path),
    )
    assert deleted["status"] == "applied" and deleted["file_digest"] is None and deleted["size_bytes"] == 0, deleted
    assert deleted["workspace_revision"] == base_rev + 4
    missing_after_del = code_gw.query(
        run2.run_id, "workspace.read_file",
        WorkspaceReadFile(workspace_id=workspace_id, path=nested_path),
    )
    assert missing_after_del["status"] == "rejected" and missing_after_del["code"] == "workspace_code_file_not_found"
    assert isinstance(missing_after_del.get("nearby_files"), list)

    # f) 沙箱 SandboxCommandError 线索（放行 awk/bash/env，拒绝黑名单与未在白名单程序）
    assert validate_sandbox_argv(("awk", "{print $1}", "index.html")) == ("awk", "{print $1}", "index.html")
    assert validate_sandbox_argv(("bash", "-c", "echo ok | wc -l")) == ("bash", "-c", "echo ok | wc -l")
    assert validate_sandbox_argv(("env", "MODE=test", "echo", "hi")) == ("env", "MODE=test", "echo", "hi")

    for forbidden in (("curl", "https://example.com"), ("sudo", "id"), ("docker", "ps"), ("bash", "-c", "curl http://x")):
        try:
            validate_sandbox_argv(forbidden)
        except SandboxCommandError as err:
            assert err.code == "sandbox_exec_executable_not_allowed", err.code
            assert err.details.get("reason") == "forbidden" and err.details.get("hint"), err.details
        else:
            raise AssertionError(f"黑名单命令 {forbidden} 应当抛出 SandboxCommandError")

    try:
        validate_sandbox_argv(("perl", "-e", "print 1"))
    except SandboxCommandError as err:
        assert err.code == "sandbox_exec_executable_not_allowed", err.code
        assert err.details.get("reason") == "not_in_allowlist"
        allowed_exes = err.details.get("allowed_executables") or []
        assert {"awk", "bash", "env", "pytest", "node"} <= set(allowed_exes)
        assert "curl" not in allowed_exes and err.details.get("hint")
    else:
        raise AssertionError("未在白名单中的 perl 应当抛出 SandboxCommandError")

    return {
        "max_inflight_readonly": max_inflight,
        "sync_edit_revision_delta": deleted["workspace_revision"] - base_rev,
        "idempotent_replay_op": replayed["operation_id"],
        "context_payload": context_payload,
        "instructions": instructions,
    }


def check_history_compaction_and_context_trimming(hub, context_payload: dict, instructions: str) -> dict[str, object]:
    """组 2：超 256 KiB 对话历史压缩保留关键信息 + assemble_context 精简验证。"""
    initial_prompt = json.dumps({
        "task_id": "task-compaction-check",
        "task_goal": "实现观星站点检索接口并修复分页边界条件",
        "work_item_goal": "补齐后端查询参数校验与单测",
    }, ensure_ascii=False)
    history: list[ModelRequest | ModelResponse] = [
        ModelRequest(parts=[UserPromptPart(content=initial_prompt)]),
        # 修改文件记录
        ModelResponse(parts=[
            TextPart(content="先修改 routes.py 加上分页参数校验并运行单元测试定位报错。"),
            ToolCallPart(
                tool_name="workspace_apply_patch",
                args={"workspace_id": "ws-1", "path": "backend/app/routes.py", "old_text": "limit=10", "new_text": "limit=20"},
                tool_call_id="call-edit-1",
            ),
        ]),
        ModelRequest(parts=[ToolReturnPart(
            tool_name="workspace_apply_patch",
            tool_call_id="call-edit-1",
            content={
                "status": "applied",
                "path": "backend/app/routes.py",
                "file_digest": "sha256:" + "a" * 64,
                "lines_added": 4,
                "lines_removed": 1,
            },
        )]),
        # 带较长 stderr 的测试失败记录
        ModelResponse(parts=[ToolCallPart(
            tool_name="workspace_run_test",
            args={"workspace_id": "ws-1", "environment_id": "env-1", "suite_id": "unit"},
            tool_call_id="call-test-fail",
        )]),
        ModelRequest(parts=[ToolReturnPart(
            tool_name="workspace_run_test",
            tool_call_id="call-test-fail",
            content={
                "status": "failed",
                "exit_code": 1,
                "stderr": ("traceback filler line\n" * 60) + "AssertionError: expected page_size <= 100, got 250",
                "stdout": "FAILED tests/test_routes.py::test_pagination_limit",
            },
        )]),
    ]

    # 追加大量超大文件读取返回，撑爆 256 KiB 上限（超过 420 KiB）
    for idx in range(24):
        call_id = f"call-read-{idx}"
        history.append(ModelResponse(parts=[ToolCallPart(
            tool_name="workspace_read_file",
            args={"workspace_id": "ws-1", "path": f"backend/app/module_{idx}.py"},
            tool_call_id=call_id,
        )]))
        history.append(ModelRequest(parts=[ToolReturnPart(
            tool_name="workspace_read_file",
            tool_call_id=call_id,
            content={
                "path": f"backend/app/module_{idx}.py",
                "content": f"# module {idx}\n" + ("value = 'padding-content-for-compaction-check'\n" * 400),
            },
        )]))

    # 最近一轮工具返回应保留正文摘录
    recent_marker = "RECENT_EXCERPT_KEEP_ME_42"
    new_messages: list[ModelRequest | ModelResponse] = [
        ModelResponse(parts=[ToolCallPart(
            tool_name="workspace_read_file",
            args={"workspace_id": "ws-1", "path": "backend/app/routes.py"},
            tool_call_id="call-read-latest",
        )]),
        ModelRequest(parts=[ToolReturnPart(
            tool_name="workspace_read_file",
            tool_call_id="call-read-latest",
            content={
                "path": "backend/app/routes.py",
                "content": f"def clamp_page_size(n):\n    # {recent_marker}\n    return min(max(n, 1), 100)\n" + ("# tail\n" * 100),
            },
        )]),
    ]

    before_jsonb = _jsonb_text_bytes([*history, *new_messages])
    assert before_jsonb > HISTORY_HARD_LIMIT_BYTES, f"构造历史体积不足：{before_jsonb}"

    raw, effective_epoch, compacted = compact_history_if_needed(history, new_messages, epoch_id="ep-base")
    assert compacted is True and effective_epoch == "ep-base:e1", (compacted, effective_epoch)
    assert len(raw) <= HISTORY_HARD_LIMIT_BYTES, len(raw)

    # 在真实 PostgreSQL 上验证 jsonb::text 字节长度 <= 262144
    with hub.api.control.connect() as conn:
        pg_jsonb_bytes = int(conn.scalar(text("SELECT octet_length(CAST(:raw AS jsonb)::text)"), {"raw": raw.decode("utf-8")}))
    assert pg_jsonb_bytes <= HISTORY_HARD_LIMIT_BYTES, f"PostgreSQL jsonb::text 超限：{pg_jsonb_bytes}"

    parsed_msgs = ModelMessagesTypeAdapter.validate_json(raw)
    first_prompt = parsed_msgs[0].parts[0]
    assert isinstance(first_prompt, UserPromptPart) and isinstance(first_prompt.content, str)
    summary = json.loads(first_prompt.content)
    assert summary["marker"] == COMPACTION_MARKER
    assert "实现观星站点检索接口" in summary["task_goal"], summary["task_goal"]
    assert any(item.get("path") == "backend/app/routes.py" and item.get("action") == "modified" for item in summary["modified_files"]), summary["modified_files"]
    assert any(
        err.get("tool") == "workspace_run_test"
        and "expected page_size <= 100, got 250" in str(err.get("stderr_tail", ""))
        for err in summary["recent_errors"]
    ), summary["recent_errors"]
    assert any(item.get("kind") == "check" and item.get("tool") == "workspace_run_test" for item in summary["key_findings"]), summary["key_findings"]

    # 确认最近工具返回保留了正文摘录
    latest_returns = [
        part for msg in parsed_msgs if isinstance(msg, ModelRequest)
        for part in msg.parts if isinstance(part, ToolReturnPart) and part.tool_call_id == "call-read-latest"
    ]
    assert len(latest_returns) == 1
    latest_content = latest_returns[0].content
    assert isinstance(latest_content, dict) and recent_marker in str(latest_content.get("content", "")), latest_content

    # 验证 assemble_context 已精简冗余 tools / references 且指令风格为简洁中文
    assert "tools" not in context_payload and "references" not in context_payload, sorted(context_payload.keys())
    assert set(context_payload["context"].keys()) == {"input_validity_revision"}, context_payload["context"]
    assert "同步落盘" in instructions and "只读工具" in instructions and "writable_globs" in instructions, instructions
    assert "Do not" not in instructions and "You are running" not in instructions, instructions

    return {
        "before_jsonb_bytes": before_jsonb,
        "after_raw_bytes": len(raw),
        "pg_jsonb_text_bytes": pg_jsonb_bytes,
        "effective_epoch": effective_epoch,
    }


def _init_proposal_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    files = {
        "README.md": "# Multi-Agent Collaboration Sample\n",
        "backend/api.py": "def get_items():\n    return {'items': []}\n",
        "frontend/app.js": "export function renderItems(data) {\n  return data.items.length;\n}\n",
        "frontend/styles.css": "body { margin: 0; }\n",
        "shared/README.md": "# Shared schema directory\n",
    }
    for rel, content in files.items():
        target = repo / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8", newline="\n")
    git(repo, "init", "--initial-branch=main")
    git(repo, "add", ".")
    git(repo, "commit", "-m", "init multi-agent proposal repo")


class ProposalFlowRouter:
    """离线双开发者 + 协调者路由：按任务场景驱动批准、拒绝与路径抢占升级闭环。"""

    def __init__(self, scenario_by_task: dict[str, str]) -> None:
        self.scenario_by_task = scenario_by_task
        self.seq = 0
        self.observations: dict[str, dict[str, object]] = {
            "approve": {
                "coordinator_listed_proposals": False,
                "coordinator_used_peer_diff": False,
                "backend_wrote_shared_path": False,
                "frontend_saw_notices": [],
                "frontend_run_count": 0,
            },
            "reject": {
                "backend_saw_rejected": False,
                "frontend_run_count": 0,
            },
            "escalate": {
                "backend_saw_escalated": False,
                "frontend_wrote_before_transfer": False,
            },
        }
        self._frontend_first_submitted: set[str] = set()

    def _next_id(self, prefix: str) -> str:
        self.seq += 1
        return f"{prefix}-{self.seq}"

    def respond(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        model = body["model"]
        ctx, returns = _extract_round_state(body["messages"])
        task_id = str(ctx.get("task_id") or "")
        scenario = self.scenario_by_task[task_id]
        tool_names = {tool["function"]["name"] for tool in body.get("tools", ())}
        is_coordinator = "workspace_submit_candidate" not in tool_names

        if is_coordinator:
            return self._respond_coordinator(model, scenario, ctx, returns)
        assignment = ctx.get("assignment") or {}
        dev_key = assignment.get("key")
        workspace_id = (ctx.get("workspace") or {}).get("workspace_id")
        if dev_key == "backend":
            return self._respond_backend(model, task_id, scenario, workspace_id, ctx, returns)
        if dev_key == "frontend":
            return self._respond_frontend(model, task_id, scenario, workspace_id, ctx, returns)
        raise AssertionError(f"未知开发项：{dev_key}")

    def _respond_coordinator(self, model: str, scenario: str, ctx: dict, returns: list[tuple[str, dict]]) -> httpx.Response:
        work_plan = ctx.get("work_plan") or {}
        proposals = work_plan.get("interface_proposals") or []
        open_props = [p for p in proposals if p.get("state") in {"open", "reviewing"}]

        # 无待复核提案 -> 输出初始分工
        if not open_props:
            return _sse_tool_call(model, self._next_id("plan"), "final_result", {
                "reason": "plan_ready",
                "summary": "拆分为 backend 与 frontend 两个并行开发项。",
                "next_action": "保存分工并启动双开发者。",
                "plan": {
                    "contract": "v1: GET /api/items 返回 {items: []}",
                    "developers": [
                        {
                            "key": "backend",
                            "goal": "实现后端 items 接口",
                            "deliverable": "backend/api.py",
                            "writable_globs": ["backend/**"],
                            "depends_on": [],
                        },
                        {
                            "key": "frontend",
                            "goal": "实现前端 items 展示",
                            "deliverable": "frontend/app.js 与样式",
                            "writable_globs": ["frontend/app.js", "frontend/styles.css"],
                            "depends_on": [],
                        },
                    ],
                },
            })

        target_prop = open_props[0]
        prop_id = target_prop["proposal_id"]

        if scenario == "approve":
            listed = next((c for n, c in reversed(returns) if n == "proposal_list"), None)
            if listed is None:
                return _sse_tool_call(model, self._next_id("prop-list"), "proposal_list", {"state": "open"})
            assert any(p["proposal_id"] == prop_id for p in listed.get("proposals", ())), listed
            self.observations["approve"]["coordinator_listed_proposals"] = True

            submitted_candidates = work_plan.get("submitted_candidates") or {}
            fe_cand = submitted_candidates.get("frontend")
            if fe_cand and not any(n == "peer_diff" for n, _ in returns):
                return _sse_tool_call(model, self._next_id("peer-diff"), "peer_diff", {"candidate_id": fe_cand})
            if any(n == "peer_diff" for n, _ in returns):
                self.observations["approve"]["coordinator_used_peer_diff"] = True

            return _sse_tool_call(model, self._next_id("prop-approve"), "final_result", {
                "reason": "proposal_decided",
                "summary": "批准新增 shared/schema.json 并将契约升级为 v2。",
                "next_action": "backend 补充共享 schema 与接口，frontend 适配新响应字段 version。",
                "proposal_decision": {
                    "proposal_id": prop_id,
                    "outcome": "approved",
                    "updated_contract": "v2: GET /api/items 返回 {items: [], version: 2}，共享结构定义于 shared/schema.json",
                    "path_grants": [
                        {"work_item_key": "backend", "globs": ["shared/**"]},
                    ],
                    "path_transfers": [],
                    "work_item_effects": [
                        {"key": "backend", "effect": "modify", "guidance": "创建 shared/schema.json 并更新 backend/api.py 返回 version=2"},
                        {"key": "frontend", "effect": "modify", "guidance": "更新 frontend/app.js 展示 data.version"},
                    ],
                    "summary": "批准升级到 v2 契约并授予 backend 写 shared/** 权限。",
                    "next_action": "前后端分别按 v2 契约完成适配并重新提交候选。",
                },
            })

        if scenario == "reject":
            return _sse_tool_call(model, self._next_id("prop-reject"), "final_result", {
                "reason": "proposal_decided",
                "summary": "驳回不必要的公共接口变更，保持 v1 契约稳定。",
                "next_action": "请 backend 沿用 v1 契约完成实现。",
                "proposal_decision": {
                    "proposal_id": prop_id,
                    "outcome": "rejected",
                    "updated_contract": None,
                    "path_grants": [],
                    "path_transfers": [],
                    "work_item_effects": [],
                    "summary": "无需改动 v1 契约，现有返回字段已满足前端需求。",
                    "next_action": "在 backend/** 内按原契约完成实现并提交候选。",
                },
            })

        if scenario == "escalate":
            # Coordinator 尝试批准把 frontend 已写过的 frontend/app.js 移交给 backend -> 服务端自动拦截升级为 escalated
            return _sse_tool_call(model, self._next_id("prop-try-transfer"), "final_result", {
                "reason": "proposal_decided",
                "summary": "尝试将 frontend/app.js 移交给 backend 统一改造。",
                "next_action": "移交后由 backend 更新 frontend/app.js。",
                "proposal_decision": {
                    "proposal_id": prop_id,
                    "outcome": "approved",
                    "updated_contract": "v2: 由 backend 直接维护 frontend/app.js 渲染逻辑",
                    "path_grants": [],
                    "path_transfers": [
                        {"from_key": "frontend", "to_key": "backend", "pattern": "frontend/app.js"},
                    ],
                    "work_item_effects": [
                        {"key": "backend", "effect": "modify", "guidance": "直接修改 frontend/app.js"},
                        {"key": "frontend", "effect": "unchanged", "guidance": ""},
                    ],
                    "summary": "批准移交 frontend/app.js 给 backend。",
                    "next_action": "由 backend 修改该文件。",
                },
            })

        raise AssertionError(f"未知场景：{scenario}")

    def _respond_frontend(
        self, model: str, task_id: str, scenario: str, workspace_id: str, ctx: dict, returns: list[tuple[str, dict]],
    ) -> httpx.Response:
        if not returns:
            if scenario == "approve":
                self.observations["approve"]["frontend_run_count"] += 1
            elif scenario == "reject":
                self.observations["reject"]["frontend_run_count"] += 1

        notices = ctx.get("interface_change_notices") or []
        if notices and scenario == "approve":
            self.observations["approve"]["frontend_saw_notices"].extend(notices)

        last_submit = next((c for n, c in reversed(returns) if n == "workspace_submit_candidate"), None)
        last_await = next((c for n, c in reversed(returns) if n == "await_operation"), None)
        if last_submit is not None and last_await is not None and last_await.get("operation_id") == last_submit["operation_id"]:
            self._frontend_first_submitted.add(task_id)
            return _sse_tool_call(model, self._next_id("fe-ready"), "final_result", {
                "reason": "candidate_ready",
                "summary": "前端代码已更新并提交候选。",
                "next_action": "等待集成组合。",
                "candidate_operation_id": last_submit["operation_id"],
            })
        if last_submit is not None:
            return _sse_tool_call(model, self._next_id("fe-await"), "await_operation", {
                "operation_id": last_submit["operation_id"],
            })

        last_patch = next((c for n, c in reversed(returns) if n == "workspace_apply_patch"), None)
        if last_patch is not None:
            assert last_patch.get("status") == "applied", last_patch
            if scenario == "escalate":
                self.observations["escalate"]["frontend_wrote_before_transfer"] = True
            return _sse_tool_call(model, self._next_id("fe-submit"), "workspace_submit_candidate", {
                "workspace_id": workspace_id,
                "expected_workspace_revision": last_patch["workspace_revision"],
                "expected_write_generation": last_patch["write_generation"],
                "expected_manifest_digest": last_patch["manifest_digest"],
            })

        writable = list(ctx.get("writable_globs") or ())
        target_path = "frontend/app.js" if "frontend/app.js" in writable else "frontend/styles.css"

        last_read = next((c for n, c in reversed(returns) if n == "workspace_read_file"), None)
        if last_read is None:
            return _sse_tool_call(model, self._next_id("fe-read"), "workspace_read_file", {
                "workspace_id": workspace_id, "path": target_path,
            })

        content = last_read["content"]
        if target_path == "frontend/styles.css":
            old_line = "body { margin: 0; }"
            new_line = "body { margin: 0; padding: 0; }"
        elif notices:
            old_line = next(line for line in content.splitlines() if "return " in line)
            new_line = "  return `${data.version}:${data.items.length}`;"
        else:
            old_line = "  return data.items.length;"
            new_line = "  return data.items.length; // v1-ready"
        return _sse_tool_call(model, self._next_id("fe-patch"), "workspace_apply_patch", {
            "workspace_id": workspace_id,
            "path": target_path,
            "old_text": old_line,
            "new_text": new_line,
        })

    def _respond_backend(
        self, model: str, task_id: str, scenario: str, workspace_id: str, ctx: dict, returns: list[tuple[str, dict]],
    ) -> httpx.Response:
        # 批准与升级场景需要等 frontend 先把初版改动落盘/提交后再发提案，确保 peer_diff / 已写冲突必定触发
        if scenario in {"approve", "escalate"} and task_id not in self._frontend_first_submitted:
            deadline = time.monotonic() + 15.0
            while task_id not in self._frontend_first_submitted and time.monotonic() < deadline:
                time.sleep(0.05)

        last_submit = next((c for n, c in reversed(returns) if n == "workspace_submit_candidate"), None)
        last_await = next((c for n, c in reversed(returns) if n == "await_operation"), None)
        if last_submit is not None and last_await is not None and last_await.get("operation_id") == last_submit["operation_id"]:
            return _sse_tool_call(model, self._next_id("be-ready"), "final_result", {
                "reason": "candidate_ready",
                "summary": "后端代码已更新并提交候选。",
                "next_action": "等待集成组合。",
                "candidate_operation_id": last_submit["operation_id"],
            })
        if last_submit is not None:
            return _sse_tool_call(model, self._next_id("be-await-cand"), "await_operation", {
                "operation_id": last_submit["operation_id"],
            })

        prop_submit = next((c for n, c in reversed(returns) if n == "proposal_submit"), None)
        prop_await = next((c for n, c in reversed(returns) if n == "proposal_await"), None)

        if prop_submit is None:
            if scenario == "approve":
                return _sse_tool_call(model, self._next_id("be-prop"), "proposal_submit", {
                    "proposal_key": "add-shared-schema-v2",
                    "title": "新增 shared/schema.json 并在 items 接口补充 version 字段",
                    "rationale": "前后端需要统一响应版本号字段，避免字段漂移。",
                    "proposed_contract_delta": "GET /api/items 增加 version: 2，由 shared/schema.json 定义结构。",
                    "requested_writable_globs": ["shared/**"],
                    "affected_keys": ["backend", "frontend"],
                    "breaking_change": False,
                })
            if scenario == "reject":
                return _sse_tool_call(model, self._next_id("be-prop"), "proposal_submit", {
                    "proposal_key": "rename-items-key",
                    "title": "将 items 字段更名为 records",
                    "rationale": "偏好更通用的字段名。",
                    "proposed_contract_delta": "GET /api/items 的 items 改名为 records。",
                    "requested_writable_globs": [],
                    "affected_keys": ["frontend"],
                    "breaking_change": True,
                })
            if scenario == "escalate":
                return _sse_tool_call(model, self._next_id("be-prop"), "proposal_submit", {
                    "proposal_key": "take-frontend-app",
                    "title": "申请移交 frontend/app.js 给 backend 统一修改",
                    "rationale": "想直接改前端入口文件。",
                    "proposed_contract_delta": "将 frontend/app.js 写权限从 frontend 移交给 backend。",
                    "requested_writable_globs": [],
                    "requested_path_transfers": [
                        {"from_key": "frontend", "to_key": "backend", "pattern": "frontend/app.js"},
                    ],
                    "affected_keys": ["frontend"],
                    "breaking_change": False,
                })

        if prop_await is None:
            return _sse_tool_call(model, self._next_id("be-prop-await"), "proposal_await", {
                "proposal_id": prop_submit["proposal_id"],
            })

        prop_state = prop_await.get("state")
        if scenario == "escalate" and prop_state == "escalated":
            self.observations["escalate"]["backend_saw_escalated"] = True
            return _sse_tool_call(model, self._next_id("be-wait-human"), "final_result", {
                "reason": "human_decision_required",
                "summary": "路径移交提案已自动升级等待人工裁决。",
                "next_action": "请管理员调用接口变更提案裁决接口决定是否移交路径。",
            })

        if scenario == "reject":
            assert prop_state == "rejected", prop_await
            self.observations["reject"]["backend_saw_rejected"] = True

        # 批准场景：确认获得了 shared/** 权限和 v2 契约，直接同步创建 shared/schema.json
        if scenario == "approve":
            assert prop_state == "approved", prop_await
            assert "shared/**" in (ctx.get("writable_globs") or ()), ctx.get("writable_globs")
            assert (ctx.get("assignment") or {}).get("contract_revision", 0) >= 2, ctx.get("assignment")
            created_schema = next((c for n, c in reversed(returns) if n == "workspace_create_file"), None)
            if created_schema is None:
                return _sse_tool_call(model, self._next_id("be-create-schema"), "workspace_create_file", {
                    "workspace_id": workspace_id,
                    "path": "shared/schema.json",
                    "content_utf8": json.dumps({"version": 2, "fields": ["items", "version"]}, indent=2) + "\n",
                })
            assert created_schema.get("status") == "applied", created_schema
            self.observations["approve"]["backend_wrote_shared_path"] = True

        last_patch = next((c for n, c in reversed(returns) if n == "workspace_apply_patch"), None)
        if last_patch is not None:
            assert last_patch.get("status") == "applied", last_patch
            return _sse_tool_call(model, self._next_id("be-submit"), "workspace_submit_candidate", {
                "workspace_id": workspace_id,
                "expected_workspace_revision": last_patch["workspace_revision"],
                "expected_write_generation": last_patch["write_generation"],
                "expected_manifest_digest": last_patch["manifest_digest"],
            })

        new_line = "    return {'items': [], 'version': 2}" if scenario == "approve" else "    return {'items': ['v1']}"
        return _sse_tool_call(model, self._next_id("be-patch"), "workspace_apply_patch", {
            "workspace_id": workspace_id,
            "path": "backend/api.py",
            "old_text": "    return {'items': []}",
            "new_text": new_line,
        })


@contextmanager
def _proposal_worker(fixture, hub, router: ProposalFlowRouter):
    runtime_mod = import_module("services.hub-worker.runtime")
    with engineering(hub) as executor, ExitStack() as stack:
        system = create_engine_from_settings(fixture.settings("worker"), purpose="dbos")
        stack.callback(system.dispose)
        executor.registry.storage.observe = lambda: None
        executor._development.registered_readers = lambda binding: ()
        executor.resources._configuration = lambda: (SimpleNamespace(executor_instance_id="proposal-check"), None)
        tasks_app = TaskApplication(hub.worker.normal, hub.worker.control, hub.client, build_control=executor)
        agents = runtime_app_module.AgentRuntimeApplication(
            hub.worker.normal, hub.client,
            control_engine=hub.worker.control,
            source_loader=executor.load_source_context,
            code_reader=executor.read_source_code,
            handoff_loader=executor.load_handoff_context,
            workspace_reader=executor.read_workspace_code,
            workspace_editor=executor.read_workspace_code,
            stage_workspace_content=executor.stage_mutation_content,
            apply_workspace_edit=executor.apply_workspace_mutation_sync,
            candidate_reader=executor.read_candidate_code,
            development_application=executor.development,
            sync_workspace_environment=executor._development.sync_workspace_development_source,
        )
        turn = partial(runtime_app_module.run_turn, transport=httpx.MockTransport(router.respond))
        stack.enter_context(patch.object(runtime_app_module, "run_turn", turn))
        stack.enter_context(patch("modules.workspaces.candidate_freeze._container_ids", lambda: ()))
        stack.enter_context(patch.multiple(runtime_mod, WORKER_QUEUES=QUEUES, MAINTENANCE_SCHEDULES={}))
        stack.callback(DBOS.destroy, destroy_registry=True, workflow_completion_timeout_sec=5)
        runtime_mod._start_dbos(
            tasks_app, system, fixture.baseline.installation_id, executor, agents,
            experimental_parallel_models=True,
        )
        # 组 3 聚焦提案复核、唤醒适配与组合，组合就绪后不再推进合并与构建阶段
        from modules.collaboration.autopilot import admit_task
        from modules.workflow.autopilot import AutopilotOutcome, register_autopilot_handler

        register_autopilot_handler(
            "task.after_composition",
            lambda _ctx: AutopilotOutcome("completed", "composition_verified"),
            admit_task,
        )
        yield executor


def check_interface_proposals_lifecycle(fixture, hub) -> dict[str, object]:
    """组 3：多 Agent 接口变更提案（批准+增量扩权+通知唤醒防死循环 / 拒绝 / 抢占冲突自动升级+人工裁决）。"""
    projects_app = ProjectApplication(hub.api.normal)
    created_proj = projects_app.create_project(
        hub.actor,
        CreateProjectApiRequest(project_id=PROPOSAL_PROJECT, name="多人接口提案测试项目"),
        idempotency_key="prop-create-project",
    )
    assert created_proj.status_code == 201, created_proj.body

    # 配置无需验收检查（测试聚焦多 Agent 提案与组合阶段，不拉起外部镜像构建）
    upd = projects_app.update_automation(
        hub.actor, PROPOSAL_PROJECT,
        UpdateProjectAutomationRequest(
            expected_project_revision=created_proj.body.project.revision,
            automation=ProjectAutomationSettings(
                delivery_policy=DeliveryPolicy(acceptance="project", release="manual", target_branch="main"),
            ),
        ),
        idempotency_key="prop-delivery-policy",
    )
    assert upd.status_code == 200, upd.body

    code, cfg = ModelConfigApplication(hub.api.normal, hub.api.control).upsert_config(
        hub.actor,
        UpsertModelConfigRequest(
            config_id="proposal-offline",
            display_name="提案测试离线模型",
            base_url="https://offline.invalid/v1",
            api_protocol="openai_chat_completions",
            auth_mode="none",
            default_model_name="offline-dev",
            set_as_default=True,
            models=({"model_id": "offline-dev", "max_output_tokens": 4096, "pricing": {"basis": "free"}},),
        ),
        project_id=PROPOSAL_PROJECT,
        idempotency_key="prop-model-config",
    )
    assert code == 201, cfg

    repo = hub.directory / "proposal-repo"
    _init_proposal_repo(repo)
    registry_mod = import_module("services.dev-runner.engineering_registry")
    from modules.workspaces.git_url_import import ExternalGitSourceImporter

    run_git = ExternalGitSourceImporter._run_git

    def local_git(importer, args, *, cwd=None, timeout=120):
        if args[0] != "fetch":
            return run_git(importer, args, cwd=cwd, timeout=timeout)
        return __import__("subprocess").run(
            ["git", *args[:-2], str(repo), args[-1]],
            cwd=cwd, capture_output=True, encoding="utf-8", umask=0o077, timeout=timeout,
        )

    scenario_by_task: dict[str, str] = {}
    router = ProposalFlowRouter(scenario_by_task)

    with (
        patch.object(ExternalGitSourceImporter, "_run_git", local_git),
        _proposal_worker(fixture, hub, router) as executor,
    ):
        from modules.workflow.engineering_enqueuers import engineering_enqueuer

        source_app = RepositoryApplication(
            hub.api.normal, hub.api.control,
            enqueue_operation=engineering_enqueuer(hub.client, "project"),
        )
        rev = upd.body.project.revision
        imported = source_app.import_git_repository(
            hub.actor, PROPOSAL_PROJECT,
            ImportGitSourceRequest(
                expected_project_revision=rev,
                repository_url="https://example.invalid/proposal-repo.git",
                git_ref="main",
            ),
            idempotency_key="prop-import-repo",
        )
        assert imported.status_code == 202, imported.body

        def _source_ready():
            view = source_app.query(hub.actor, PROPOSAL_PROJECT, imported.body.operation_id)
            return view.registration.source_ref if view.state == "registered" and view.registration else None

        source_ref = _wait_until(_source_ready, timeout=30.0, label="proposal_repo_import")

        def _create_multi_task(scenario_name: str, key: str) -> str:
            with hub.api.control.connect() as db:
                from modules.projects.tables import projects as projects_table
                proj_rev = db.scalar(select(projects_table.c.revision).where(projects_table.c.project_id == PROPOSAL_PROJECT))
            req = CreateProjectTask(
                expected_project_revision=proj_rev,
                title=f"提案协作场景-{scenario_name}",
                goal=f"验证接口变更提案闭环（{scenario_name}）",
                budget=TaskBudget(amount="2", currency="USD"),
                source_ref=source_ref,
                writable_globs=("**/*",),
                collaboration_mode="multi",
                resource_policy="project-development",
                human_test="disabled",
            )
            with patch.object(registry_mod, "EngineeringRegistry", return_value=executor.registry):
                created = create_project_task(hub.agents, hub.actor, PROPOSAL_PROJECT, req, key)
            scenario_by_task[created.task.task_id] = scenario_name
            return created.task.task_id

        # ------------------------------------------------------------------
        # 场景 3.1：提案批准 -> 增量扩权写 shared/schema.json -> frontend 收到通知适配 -> 组合成功且不死循环
        # ------------------------------------------------------------------
        approve_task_id = _create_multi_task("approve", "task-prop-approve")

        def _approve_composed():
            with UnitOfWork(hub.api.control) as uow:
                trow = uow.connection.execute(select(tasks_table).where(tasks_table.c.task_id == approve_task_id)).mappings().one()
                comp = latest_composition(uow.connection, trow)
                if comp is not None and comp.state == "ready":
                    return comp
            return None

        comp_approve = _wait_until(
            _approve_composed,
            timeout=60.0,
            label="approve_composition_ready",
            on_timeout=lambda: _task_debug(hub.api.control, approve_task_id),
        )
        # 稍等片刻确认不会因残留未确认通知再次唤醒 frontend 造成死循环
        time.sleep(0.5)
        obs_approve = router.observations["approve"]
        assert obs_approve["coordinator_listed_proposals"] is True
        assert obs_approve["coordinator_used_peer_diff"] is True
        assert obs_approve["backend_wrote_shared_path"] is True
        assert len(obs_approve["frontend_saw_notices"]) >= 1
        assert obs_approve["frontend_run_count"] == 2, f"frontend 应精确运行 2 轮（初版 + 收到通知适配），实际 {obs_approve['frontend_run_count']}"

        assert set(comp_approve.file_owners.keys()) == {"shared/schema.json", "backend/api.py", "frontend/app.js"}, comp_approve.file_owners
        assert comp_approve.file_owners["shared/schema.json"] == "backend"
        assert comp_approve.file_owners["backend/api.py"] == "backend"
        assert comp_approve.file_owners["frontend/app.js"] == "frontend"

        listed_approve = hub.tasks.list_interface_proposals(hub.actor, approve_task_id)
        assert len(listed_approve.proposals) == 1 and listed_approve.proposals[0].state == "approved"
        with hub.api.control.connect() as db:
            notice_states = list(db.scalars(
                select(interface_change_notices.c.state).where(interface_change_notices.c.task_id == approve_task_id)
            ))
            assert notice_states and all(st == "acknowledged" for st in notice_states), notice_states

        # ------------------------------------------------------------------
        # 场景 3.2：Coordinator 拒绝提案 -> 唤醒 backend 继续按原契约实现并组合成功，frontend 不被误打扰
        # ------------------------------------------------------------------
        reject_task_id = _create_multi_task("reject", "task-prop-reject")

        def _reject_composed():
            with UnitOfWork(hub.api.control) as uow:
                trow = uow.connection.execute(select(tasks_table).where(tasks_table.c.task_id == reject_task_id)).mappings().one()
                comp = latest_composition(uow.connection, trow)
                if comp is not None and comp.state == "ready":
                    return comp
            return None

        comp_reject = _wait_until(
            _reject_composed,
            timeout=60.0,
            label="reject_composition_ready",
            on_timeout=lambda: _task_debug(hub.api.control, reject_task_id),
        )
        assert router.observations["reject"]["backend_saw_rejected"] is True
        assert router.observations["reject"]["frontend_run_count"] == 1
        listed_reject = hub.tasks.list_interface_proposals(hub.actor, reject_task_id)
        assert len(listed_reject.proposals) == 1 and listed_reject.proposals[0].state == "rejected"
        assert set(comp_reject.file_owners.keys()) == {"backend/api.py", "frontend/app.js"}

        # ------------------------------------------------------------------
        # 场景 3.3：申请抢占对方已写路径 -> 自动升级 escalated -> 人工 resolve_interface_proposal 拍板生效
        # ------------------------------------------------------------------
        escalate_task_id = _create_multi_task("escalate", "task-prop-escalate")

        def _escalated_done():
            proposals = hub.tasks.list_interface_proposals(hub.actor, escalate_task_id).proposals
            if proposals and proposals[0].state == "escalated" and router.observations["escalate"]["backend_saw_escalated"]:
                return proposals[0]
            return None

        escalated_prop = _wait_until(
            _escalated_done,
            timeout=60.0,
            label="proposal_escalated",
            on_timeout=lambda: _task_debug(hub.api.control, escalate_task_id),
        )
        assert router.observations["escalate"]["frontend_wrote_before_transfer"] is True

        with hub.api.control.connect() as db:
            esc_event = db.execute(
                select(event_log.c.payload).where(
                    event_log.c.aggregate_id == escalate_task_id,
                    event_log.c.event_type == "task.interface_proposal_escalated",
                )
            ).scalar_one()
        assert esc_event["escalation_reason"] == "interface_proposal_written_path_conflict", esc_event

        # 等待 backend 的 human_decision_required Run 写完状态后，由人工调用 resolve_interface_proposal 裁决批准路径移交
        def _backend_paused():
            with hub.api.control.connect() as db:
                active = db.scalar(
                    select(agent_runs.c.run_id)
                    .join(agent_sessions, agent_sessions.c.session_id == agent_runs.c.session_id)
                    .where(agent_sessions.c.task_id == escalate_task_id, agent_runs.c.state.in_(("queued", "running")))
                    .limit(1)
                )
                return active is None

        _wait_until(_backend_paused, timeout=30.0, label="escalate_runs_settled")

        task_before_resolve = hub.tasks.query(hub.actor, escalate_task_id)
        resolve_req = ResolveInterfaceProposalRequest(
            **guard(task_before_resolve),
            decision=InterfaceChangeDecision(
                proposal_id=escalated_prop.proposal_id,
                outcome="approved",
                updated_contract="v2-human: 管理员批准由 backend 接管 frontend/app.js",
                path_grants=(),
                path_transfers=(
                    InterfacePathTransfer(from_key="frontend", to_key="backend", pattern="frontend/app.js"),
                ),
                work_item_effects=(
                    InterfaceWorkItemEffect(key="backend", effect="modify", guidance="管理员已批准接管 frontend/app.js"),
                    InterfaceWorkItemEffect(key="frontend", effect="recheck", guidance="确认样式文件兼容"),
                ),
                summary="管理员核对冲突改动后批准移交 frontend/app.js 给 backend。",
                next_action="backend 与 frontend 按人工裁决继续收尾。",
            ),
        )
        resolved = hub.tasks.resolve_interface_proposal(
            hub.actor, escalate_task_id, escalated_prop.proposal_id, resolve_req,
            idempotency_key="human-resolve-escalated",
        )
        assert resolved.status_code == 200, resolved.body
        assert resolved.body.code == "interface_proposal_approved", resolved.body

        after_props = hub.tasks.list_interface_proposals(hub.actor, escalate_task_id).proposals
        assert after_props[0].state == "approved"
        with hub.api.control.connect() as db:
            rows = db.execute(
                select(work_items_table.c.run_requirements_json).where(
                    work_items_table.c.task_id == escalate_task_id,
                    work_items_table.c.state != "cancelled",
                )
            ).scalars().all()
            by_key = {
                r["assignment"]["key"]: r["assignment"]
                for r in rows
                if isinstance(r, dict) and r.get("assignment")
            }
            assert "frontend/app.js" in by_key["backend"]["writable_globs"], by_key["backend"]
            assert "frontend/app.js" not in by_key["frontend"]["writable_globs"], by_key["frontend"]
            assert by_key["backend"]["contract_revision"] == 2
            resume_job = db.scalar(
                select(autopilot_jobs.c.action).where(
                    autopilot_jobs.c.subject_id == escalate_task_id,
                    autopilot_jobs.c.action == "task.resume_progress",
                    autopilot_jobs.c.related_object_id == escalated_prop.proposal_id,
                ).limit(1)
            )
            assert resume_job == "task.resume_progress"

    return {
        "approve_file_owners": comp_approve.file_owners,
        "approve_frontend_runs": obs_approve["frontend_run_count"],
        "reject_proposal_state": listed_reject.proposals[0].state,
        "escalate_reason": esc_event["escalation_reason"],
        "human_resolved_state": after_props[0].state,
    }


def main() -> int:
    with TemporaryDirectory(prefix="ch-inner-loop-") as root, patch.dict(os.environ, CLOUDHELM_STATE_ROOT=root):
        with isolated_hub() as source, services(*source) as hub:
            with engineering(hub) as executor:
                group1 = check_readonly_concurrency_and_sync_edits(hub, executor)
            group2 = check_history_compaction_and_context_trimming(
                hub, group1.pop("context_payload"), group1.pop("instructions"),
            )
            group3 = check_interface_proposals_lifecycle(source[0], hub)

    print(json.dumps({
        "status": "passed",
        "readonly_concurrency_and_sync_edits": group1,
        "history_compaction_and_context": group2,
        "interface_proposals_lifecycle": group3,
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
