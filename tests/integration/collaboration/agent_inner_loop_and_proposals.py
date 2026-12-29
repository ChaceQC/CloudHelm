"""开发内循环增强（只读并发、同步编辑、报错线索与上下文压缩）端到端集成测试。"""

from __future__ import annotations

from functools import partial
import json
import os
from tempfile import TemporaryDirectory
import threading
import time
from unittest.mock import patch

import httpx
from pydantic_ai.exceptions import ToolFailed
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
from modules.agent_runtime.operations import load_interrupted_tool_results_in_uow
from modules.agent_runtime.tables import agent_histories, agent_runs
from modules.agent_runtime.workspace_edits import WorkspaceEditGateway
from modules.agent_runtime.workspace_tools import WorkspaceCodeGateway
from modules.collaboration.application import TaskApplication
from modules.orchestration.deployment_adoption import create_project_task
from modules.tasks.tables import tasks as tasks_table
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
from tests.fixtures.agent_mock import _sse_text_response
from tests.fixtures.hub import guard, isolated_hub, services
from tests.fixtures.task_project import PROJECT as SITE_PROJECT, task_project
from tests.fixtures.workspace import engineering, status as workspace_status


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
    """在观星手册项目下创建任务、启动开发 Run 并完成工作区物化。"""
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
    """组 1：只读并发、同轮多文件批量写与混合批次、中断恢复及报错现场线索。"""
    task_id, session_id, run_id, workspace_id, agents = _setup_site_run(
        hub, executor, writable_globs=("site/**",),
    )

    # 1.1 通过真实 ToolGateway + run_turn 验证：
    # - 6 个只读工具真正并发；
    # - 只读 + 写文件混合批次与同路径 create -> patch -> read 按序落盘；
    # - 同轮多文件混合写（create/patch/delete + 越界写部分拒绝）版本连续递增；
    # - 写文件 + workspace_submit_candidate / await_operation 混合仍触发 ModelRetry 且不落盘；
    # - 超 8 个工具仍触发 ModelRetry。
    initial_ws = workspace_status(hub, workspace_id)
    initial_rev = initial_ws.binding.workspace_revision
    initial_gen = initial_ws.binding.write_generation

    inflight = 0
    max_inflight = 0
    inflight_lock = threading.Lock()
    concurrent_barrier = threading.Barrier(6, timeout=5.0)
    batch_state = {
        "step": 0,
        "read_write_mix_ok": False,
        "multi_write_ok": False,
        "submit_mix_retry_seen": False,
        "await_mix_retry_seen": False,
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

    def _tool_returns_by_prefix(messages: list[dict], prefix: str) -> dict[str, dict]:
        out: dict[str, dict] = {}
        for msg in messages:
            cid = msg.get("tool_call_id") or ""
            if msg.get("role") == "tool" and cid.startswith(prefix):
                out[cid] = json.loads(msg["content"])
        return out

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
            ro_results = _tool_returns_by_prefix(messages, "ro-")
            assert len(ro_results) == 6, f"应收到 6 条并发只读结果，实际 {len(ro_results)}"
            for parsed in ro_results.values():
                assert parsed.get("status") != "rejected", parsed
            batch_state["concurrent_returns"] = len(ro_results)
            # 发起只读 + 写文件混合批次，且对同一路径先 create 再 patch 再 read，验证 barrier 隔离与声明顺序生效
            return _sse_tool_calls(model, [
                ("rw-read-1", "workspace_read_file", {"workspace_id": workspace_id, "path": "site/src/index.html"}),
                ("rw-create", "workspace_create_file", {
                    "workspace_id": workspace_id,
                    "path": "site/src/batch_same.js",
                    "content_utf8": "export const version = 1;\nexport const label = 'init';\n",
                }),
                ("rw-patch", "workspace_apply_patch", {
                    "workspace_id": workspace_id,
                    "path": "site/src/batch_same.js",
                    "old_text": "export const version = 1;",
                    "new_text": "export const version = 2;",
                }),
                ("rw-read-2", "workspace_read_file", {"workspace_id": workspace_id, "path": "site/src/batch_same.js"}),
            ])
        if step == 2:
            rw_results = _tool_returns_by_prefix(messages, "rw-")
            assert len(rw_results) == 4, rw_results
            assert rw_results["rw-read-1"].get("status") != "rejected", rw_results["rw-read-1"]
            assert rw_results["rw-create"]["status"] == "applied", rw_results["rw-create"]
            assert rw_results["rw-create"]["workspace_revision"] == initial_rev + 1, rw_results["rw-create"]
            assert rw_results["rw-patch"]["status"] == "applied", rw_results["rw-patch"]
            assert rw_results["rw-patch"]["workspace_revision"] == initial_rev + 2, rw_results["rw-patch"]
            assert "export const version = 2;" in rw_results["rw-read-2"].get("content", ""), rw_results["rw-read-2"]
            batch_state["read_write_mix_ok"] = True
            # 同轮多文件混合写（不同文件 create / patch / delete + 1 个越界写部分拒绝）
            return _sse_tool_calls(model, [
                ("mw-create-del", "workspace_create_file", {
                    "workspace_id": workspace_id,
                    "path": "site/src/batch_temp.js",
                    "content_utf8": "export const temp = true;\n",
                }),
                ("mw-create-keep", "workspace_create_file", {
                    "workspace_id": workspace_id,
                    "path": "site/src/batch_keep.js",
                    "content_utf8": "export const keep = 42;\n",
                }),
                ("mw-outside", "workspace_create_file", {
                    "workspace_id": workspace_id,
                    "path": "outside_denied.txt",
                    "content_utf8": "should be denied\n",
                }),
                ("mw-patch", "workspace_apply_patch", {
                    "workspace_id": workspace_id,
                    "path": "site/src/batch_same.js",
                    "old_text": "export const label = 'init';",
                    "new_text": "export const label = 'updated';",
                }),
                ("mw-delete", "workspace_delete_file", {
                    "workspace_id": workspace_id,
                    "path": "site/src/batch_temp.js",
                }),
            ])
        if step == 3:
            mw_results = _tool_returns_by_prefix(messages, "mw-")
            assert len(mw_results) == 5, mw_results
            assert mw_results["mw-create-del"]["status"] == "applied"
            assert mw_results["mw-create-del"]["workspace_revision"] == initial_rev + 3
            assert mw_results["mw-create-keep"]["status"] == "applied"
            assert mw_results["mw-create-keep"]["workspace_revision"] == initial_rev + 4
            assert mw_results["mw-outside"]["status"] == "rejected"
            assert mw_results["mw-outside"]["code"] == "workspace_path_not_assigned"
            assert mw_results["mw-outside"]["reason"] == "outside_writable_globs"
            assert mw_results["mw-patch"]["status"] == "applied"
            assert mw_results["mw-patch"]["workspace_revision"] == initial_rev + 5
            assert mw_results["mw-delete"]["status"] == "applied"
            assert mw_results["mw-delete"]["workspace_revision"] == initial_rev + 6
            assert mw_results["mw-delete"]["file_digest"] is None
            batch_state["multi_write_ok"] = True
            # 写文件 + 提交候选混合批次 -> 仍应触发 ModelRetry 且写文件未落盘
            return _sse_tool_calls(model, [
                ("badsub-1", "workspace_create_file", {
                    "workspace_id": workspace_id,
                    "path": "site/src/should_not_exist.js",
                    "content_utf8": "export const nope = 1;\n",
                }),
                ("badsub-2", "workspace_submit_candidate", {"workspace_id": workspace_id}),
            ])
        if step == 4:
            badsub_msgs = [m for m in messages if m.get("role") == "tool" and (m.get("tool_call_id") or "").startswith("badsub-")]
            assert any("不能与其他工具合并调用" in str(m.get("content", "")) for m in badsub_msgs), badsub_msgs
            batch_state["submit_mix_retry_seen"] = True
            # 写文件 + 等待工具混合批次 -> 同样应触发 ModelRetry 且写文件未落盘
            return _sse_tool_calls(model, [
                ("badwait-1", "workspace_apply_patch", {
                    "workspace_id": workspace_id,
                    "path": "site/src/batch_same.js",
                    "old_text": "export const version = 2;",
                    "new_text": "export const version = 999; // SHOULD_NOT_APPLY",
                }),
                ("badwait-2", "await_operation", {"operation_id": "op-fake-wait"}),
            ])
        if step == 5:
            badwait_msgs = [m for m in messages if m.get("role") == "tool" and (m.get("tool_call_id") or "").startswith("badwait-")]
            assert any("不能与其他工具合并调用" in str(m.get("content", "")) for m in badwait_msgs), badwait_msgs
            batch_state["await_mix_retry_seen"] = True
            # 发起 9 个只读工具调用 -> 超过 MAX_READ_ONLY_BATCH=8 触发 ModelRetry
            return _sse_tool_calls(model, [
                (f"over-{idx}", "workspace_list_directory", {"workspace_id": workspace_id, "path": ""})
                for idx in range(9)
            ])
        if step == 6:
            over_msgs = [m for m in messages if m.get("role") == "tool" and (m.get("tool_call_id") or "").startswith("over-")]
            assert any("8" in str(m.get("content", "")) for m in over_msgs), over_msgs
            batch_state["over_limit_retry_seen"] = True
            return _sse_text_response(model, "已完成并发只读、同轮多文件批量写与批次限制核验。")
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
    assert turn_res["turn"]["reason_code"] == "agent_waiting_input", turn_res
    assert batch_state["concurrent_returns"] == 6
    assert max_inflight == 6, f"6 个只读工具未能同时并发，最大同时在途数={max_inflight}"
    assert batch_state["read_write_mix_ok"] is True
    assert batch_state["multi_write_ok"] is True
    assert batch_state["submit_mix_retry_seen"] is True
    assert batch_state["await_mix_retry_seen"] is True
    assert batch_state["over_limit_retry_seen"] is True

    # Agent 正常停止等待用户输入后，任务阶段应为 awaiting_reply 且无待处理警报
    task_waiting = hub.tasks.query(hub.actor, task_id)
    assert task_waiting.stage == "awaiting_reply" and task_waiting.attention is None, (
        task_waiting.stage, task_waiting.attention,
    )

    # 确认合法批量写已按序落盘、版本号连续递增 +6，越界与被拒混合批次里的写文件均未落盘
    ws_after_ro = workspace_status(hub, workspace_id)
    assert ws_after_ro.binding.workspace_revision == initial_rev + 6, ws_after_ro.binding
    assert ws_after_ro.binding.write_generation == initial_gen + 6, ws_after_ro.binding
    ws_paths = {item.path for item in ws_after_ro.files}
    assert "site/src/batch_same.js" in ws_paths and "site/src/batch_keep.js" in ws_paths, ws_paths
    for absent in (
        "site/src/batch_temp.js",
        "outside_denied.txt",
        "site/src/should_not_exist.js",
    ):
        assert absent not in ws_paths, absent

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
    assert hub.tasks.query(hub.actor, task_id).stage == "developing"
    RuntimeAdmission(hub.worker.normal, run2.run_id).begin()

    # 在本轮编辑推进工作项版本前组装上下文，供组 2 校验精简结构、自然文本提示词与中文系统指令
    with UnitOfWork(hub.worker.normal) as uow:
        task_row = uow.connection.execute(select(tasks_table).where(tasks_table.c.task_id == task_id)).mappings().one()
        run_row = uow.connection.execute(select(agent_runs).where(agent_runs.c.run_id == run2.run_id)).mappings().one()
        start_req = RuntimeStartRequest.model_validate(run_row["start_json"])
        spec = read_context_spec_in_uow(uow, task_row, run_row, start_req)
    context_payload, initial_prompt, instructions = assemble_context(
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
    same_after_batch = code_gw.query(
        run2.run_id, "workspace.read_file",
        WorkspaceReadFile(workspace_id=workspace_id, path="site/src/batch_same.js"),
    )
    assert "export const version = 2;" in same_after_batch["content"], same_after_batch
    assert "export const label = 'updated';" in same_after_batch["content"], same_after_batch
    assert "SHOULD_NOT_APPLY" not in same_after_batch["content"], same_after_batch

    base_rev = ws_after_ro.binding.workspace_revision
    base_gen = ws_after_ro.binding.write_generation

    # 缺父目录且显式 create_parents=False -> 返回 storage_path_unavailable + missing_parent + hint
    nested_path = "site/src/nested/sub/note.js"
    no_parent = edit_gw.submit(
        run2.run_id, "edit-no-parent", "workspace.create_file",
        WorkspaceCreateFile(workspace_id=workspace_id, path=nested_path, content_utf8="const a = 1;\n", create_parents=False),
    )
    assert no_parent["status"] == "rejected" and no_parent["code"] == "storage_path_unavailable", no_parent
    assert no_parent.get("missing_parent") == "site/src/nested/sub" and no_parent.get("hint"), no_parent

    # 默认 create_parents=True 同步创建 -> 不必显式传 create_parents，直接返回 status="applied"、行数、摘要、递增版本号
    create_req = WorkspaceCreateFile(
        workspace_id=workspace_id,
        path=nested_path,
        content_utf8="const alpha = 1;\nconst old_line = 0;\n",
    )
    assert create_req.create_parents is True and create_req.overwrite is False
    created = edit_gw.submit(run2.run_id, "edit-create-1", "workspace.create_file", create_req)
    assert created["status"] == "applied", created
    assert created["workspace_revision"] == base_rev + 1 and created["write_generation"] == base_gen + 1, created
    assert created["lines_added"] == 2 and created["lines_removed"] == 0 and created["total_lines"] == 2, created
    assert created["file_digest"].startswith("sha256:") and created["manifest_digest"].startswith("sha256:"), created

    # 相同 tool_call_id + 相同参数幂等重放 -> 返回一致结果，不再递增版本号
    replayed = edit_gw.submit(run2.run_id, "edit-create-1", "workspace.create_file", create_req)
    assert replayed["status"] == "applied", replayed
    assert replayed["operation_id"] == created["operation_id"]
    assert replayed["workspace_revision"] == created["workspace_revision"]
    assert replayed["manifest_digest"] == created["manifest_digest"]
    assert replayed["file_digest"] == created["file_digest"]

    # 写已有文件且默认 overwrite=False -> 返回 workspace_file_already_exists 并提示 apply_patch 与 overwrite=true
    exists_err = edit_gw.submit(
        run2.run_id, "edit-create-exists", "workspace.create_file",
        WorkspaceCreateFile(workspace_id=workspace_id, path=nested_path, content_utf8="const replaced = 1;\n"),
    )
    assert exists_err["status"] == "rejected" and exists_err["code"] == "workspace_file_already_exists", exists_err
    assert "workspace_apply_patch" in exists_err.get("hint", "") and "overwrite=true" in exists_err.get("hint", ""), exists_err

    # overwrite=True 且内容完全一致 -> 返回 workspace_edit_unchanged
    unchanged_err = edit_gw.submit(
        run2.run_id, "edit-overwrite-unchanged", "workspace.create_file",
        WorkspaceCreateFile(
            workspace_id=workspace_id,
            path=nested_path,
            content_utf8=create_req.content_utf8,
            overwrite=True,
        ),
    )
    assert unchanged_err["status"] == "rejected" and unchanged_err["code"] == "workspace_edit_unchanged", unchanged_err

    # overwrite=True 指向已有目录 -> 严格拒绝 workspace_path_conflict
    dir_err = edit_gw.submit(
        run2.run_id, "edit-overwrite-dir", "workspace.create_file",
        WorkspaceCreateFile(workspace_id=workspace_id, path="site/src/nested", content_utf8="nope\n", overwrite=True),
    )
    assert dir_err["status"] == "rejected" and dir_err["code"] == "workspace_path_conflict", dir_err

    # overwrite=True 覆写已有普通文件 -> 准确统计增删行数并原子落盘
    overwritten = edit_gw.submit(
        run2.run_id, "edit-overwrite-1", "workspace.create_file",
        WorkspaceCreateFile(
            workspace_id=workspace_id,
            path=nested_path,
            content_utf8="const alpha = 1;\nconst beta = 2;\nconst dup = 0;\nconst dup = 0;\n",
            overwrite=True,
        ),
    )
    assert overwritten["status"] == "applied", overwritten
    assert overwritten["workspace_revision"] == base_rev + 2 and overwritten["write_generation"] == base_gen + 2, overwritten
    assert overwritten["lines_added"] == 3 and overwritten["lines_removed"] == 1 and overwritten["total_lines"] == 4, overwritten
    assert overwritten["file_digest"] != created["file_digest"]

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
    assert single_patch["workspace_revision"] == base_rev + 3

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
    assert multi_patch["workspace_revision"] == base_rev + 4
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
    assert deleted["workspace_revision"] == base_rev + 5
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

    # 1.4 回归测试 operations.py 中断恢复路径：
    # 同轮多文件写中第 1 个已落盘注册、第 2 个未受理即中断，续跑时能正确读回已落盘注册结果而不报错。
    rec_created = edit_gw.submit(
        run2.run_id,
        "recover-write-ok",
        "workspace.create_file",
        WorkspaceCreateFile(
            workspace_id=workspace_id,
            path="site/src/recover_ok.js",
            content_utf8="export const recovered = true;\n",
        ),
    )
    assert rec_created["status"] == "applied", rec_created
    pending_calls = [
        ToolCallPart(
            tool_name="workspace_create_file",
            args={
                "workspace_id": workspace_id,
                "path": "site/src/recover_ok.js",
                "content_utf8": "export const recovered = true;\n",
            },
            tool_call_id="recover-write-ok",
        ),
        ToolCallPart(
            tool_name="workspace_apply_patch",
            args={
                "workspace_id": workspace_id,
                "path": "site/src/recover_ok.js",
                "old_text": "recovered = true",
                "new_text": "recovered = false",
            },
            tool_call_id="recover-write-unaccepted",
        ),
    ]
    with UnitOfWork(hub.worker.normal) as uow:
        prev_hist_raw = uow.connection.scalar(
            select(agent_histories.c.value_json).where(
                agent_histories.c.session_id == session_id,
                agent_histories.c.history_key == start_req.runtime_input.committed_history.digest,
            )
        )
    prev_msgs = list(ModelMessagesTypeAdapter.validate_python(prev_hist_raw or []))
    interrupted_history = ModelMessagesTypeAdapter.dump_json([*prev_msgs, ModelResponse(parts=pending_calls)])
    interrupted_res = agents._finish(run2.run_id, interrupted_history, "agent_run_cancelled")
    assert interrupted_res["state"] in {"failed", "interrupted"}, interrupted_res

    summary_after_interrupt = hub.agents.summary(hub.actor, task_id)
    sess_after_interrupt = next(s for s in summary_after_interrupt.sessions if s.session_id == session_id)
    code, run3 = hub.agents.start(
        hub.actor, task_id,
        StartTaskAgentRequest(
            **guard(summary_after_interrupt),
            work_item_id=sess_after_interrupt.work_item_id,
            session_id=sess_after_interrupt.session_id,
            expected_session_version=sess_after_interrupt.version,
        ),
        idempotency_key="inner-loop-run-3-recover",
    )
    assert code == 202, run3.code
    with UnitOfWork(hub.worker.normal) as uow:
        task_row_r3 = uow.connection.execute(select(tasks_table).where(tasks_table.c.task_id == task_id)).mappings().one()
        run3_row = uow.connection.execute(select(agent_runs).where(agent_runs.c.run_id == run3.run_id)).mappings().one()
        run3_req = RuntimeStartRequest.model_validate(run3_row["start_json"])
        recovered = load_interrupted_tool_results_in_uow(
            uow, task_row_r3, run3_row, run3_req, pending_calls, set(),
        )
    assert isinstance(recovered, dict) and set(recovered) == {"recover-write-ok", "recover-write-unaccepted"}, recovered
    ok_rec = recovered["recover-write-ok"]
    assert isinstance(ok_rec, dict) and ok_rec["status"] == "applied", ok_rec
    assert ok_rec["action"] == "workspace.create_file"
    assert ok_rec["path"] == "site/src/recover_ok.js"
    assert ok_rec["operation_id"] == rec_created["operation_id"]
    assert ok_rec["workspace_revision"] == rec_created["workspace_revision"]
    assert ok_rec["file_digest"] == rec_created["file_digest"]
    unaccepted_rec = recovered["recover-write-unaccepted"]
    assert isinstance(unaccepted_rec, ToolFailed) and "未受理即中断" in str(unaccepted_rec), unaccepted_rec

    return {
        "max_inflight_readonly": max_inflight,
        "batch_write_revision_delta": ws_after_ro.binding.workspace_revision - initial_rev,
        "sync_edit_revision_delta": deleted["workspace_revision"] - base_rev,
        "idempotent_replay_op": replayed["operation_id"],
        "recovered_write_op": ok_rec["operation_id"],
        "context_payload": context_payload,
        "initial_prompt": initial_prompt,
        "instructions": instructions,
    }


def check_history_compaction_and_context_trimming(
    hub,
    context_payload: dict,
    initial_prompt_text: str,
    instructions: str,
) -> dict[str, object]:
    """组 2：超 256 KiB 对话历史压缩保留关键信息，并校验上下文与系统指令格式。"""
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

    # 追加大量超大文件读取返回，按当前硬上限动态撑爆 HISTORY_HARD_LIMIT_BYTES
    pad_line = "value = 'padding-content-for-compaction-check'\n"
    pad_repeats = max(400, ((HISTORY_HARD_LIMIT_BYTES // 20) + 1024) // len(pad_line) + 1)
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
                "content": f"# module {idx}\n" + (pad_line * pad_repeats),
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

    # 默认硬上限下验证分层压缩能压回 HISTORY_HARD_LIMIT_BYTES 以内并保留最近摘录
    raw, effective_epoch, compacted = compact_history_if_needed(history, new_messages, epoch_id="ep-base")
    assert compacted is True and effective_epoch == "ep-base:e1", (compacted, effective_epoch)
    assert len(raw) <= HISTORY_HARD_LIMIT_BYTES, len(raw)

    # 在真实 PostgreSQL 上验证 jsonb::text 字节长度 <= HISTORY_HARD_LIMIT_BYTES
    with hub.api.control.connect() as conn:
        pg_jsonb_bytes = int(conn.scalar(text("SELECT octet_length(CAST(:raw AS jsonb)::text)"), {"raw": raw.decode("utf-8")}))
    assert pg_jsonb_bytes <= HISTORY_HARD_LIMIT_BYTES, f"PostgreSQL jsonb::text 超限：{pg_jsonb_bytes}"

    parsed_default = ModelMessagesTypeAdapter.validate_json(raw)
    latest_default_returns = [
        part for msg in parsed_default if isinstance(msg, ModelRequest)
        for part in msg.parts if isinstance(part, ToolReturnPart) and part.tool_call_id == "call-read-latest"
    ]
    assert len(latest_default_returns) == 1
    assert recent_marker in str((latest_default_returns[0].content or {}).get("content", "")), latest_default_returns[0].content

    # 在更紧预算下触发第 2 层检查点摘要折叠，验证目标、文件改动、近期报错与关键发现均完整保留
    folded_raw, folded_epoch, folded_compacted = compact_history_if_needed(
        history, new_messages, epoch_id="ep-base", soft_limit=12288, hard_limit=24576,
    )
    assert folded_compacted is True and folded_epoch == "ep-base:e1", (folded_compacted, folded_epoch)
    assert len(folded_raw) <= 24576, len(folded_raw)
    parsed_msgs = ModelMessagesTypeAdapter.validate_json(folded_raw)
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

    # 验证 assemble_context 已精简冗余字段，首轮提示词为自然中文文本，系统指令为简洁中文
    assert "tools" not in context_payload and "references" not in context_payload, sorted(context_payload.keys())
    assert "# 任务目标" in initial_prompt_text and "- 工作区 ID:" in initial_prompt_text, initial_prompt_text
    assert "只读工具" in instructions and "writable_globs" in instructions and "workspace_apply_patch" in instructions, instructions
    assert "Do not" not in instructions and "You are running" not in instructions, instructions

    return {
        "before_jsonb_bytes": before_jsonb,
        "after_raw_bytes": len(raw),
        "pg_jsonb_text_bytes": pg_jsonb_bytes,
        "effective_epoch": effective_epoch,
    }


def main() -> int:
    with TemporaryDirectory(prefix="ch-inner-loop-") as root, patch.dict(os.environ, CLOUDHELM_STATE_ROOT=root):
        with isolated_hub() as source, services(*source) as hub:
            with engineering(hub) as executor:
                group1 = check_readonly_concurrency_and_sync_edits(hub, executor)
            group2 = check_history_compaction_and_context_trimming(
                hub,
                group1.pop("context_payload"),
                group1.pop("initial_prompt"),
                group1.pop("instructions"),
            )

    print(json.dumps({
        "status": "passed",
        "readonly_concurrency_and_sync_edits": group1,
        "history_compaction_and_context": group2,
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
