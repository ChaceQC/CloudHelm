"""动态子 Agent 编排、隔离工作区并行、自动唤醒、三方合并与取消级联集成验证。"""

from __future__ import annotations

import asyncio
from contextlib import ExitStack, contextmanager
from decimal import Decimal
from functools import partial
from importlib import import_module
import json
import os
import re
import subprocess
import threading
import time
from types import SimpleNamespace
from unittest.mock import patch

from dbos import DBOS
import httpx
from sqlalchemy import select

from database.commands import commands as commands_table
from database.connection import create_engine_from_settings
from database.notifications import PostgresNotificationHub
from modules.agent_runtime import application
from modules.agent_runtime.model_config_application import ModelConfigApplication
from modules.agent_runtime.operation_tables import agent_operation_waits
from modules.agent_runtime.tables import agent_runs, agent_sessions
from modules.collaboration.application import TaskApplication
from modules.common.git_objects import managed_repository_slot
from modules.execution import engineering_registry as registry
from modules.integration.merge_tables import merge_queue
from modules.orchestration.deployment_adoption import create_project_task
from modules.projects.tables import projects
from modules.repositories.tables import repositories
from modules.tasks.tables import task_wait_conditions, tasks as tasks_table, work_items
from modules.workflow.tables import autopilot_jobs, workflow_bindings
from modules.workflow.version import CONTROL_WORKFLOW
from modules.workspaces.tables import current_workspaces
from packages.contracts.agent.model_configs import UpsertModelConfigRequest
from packages.contracts.agent.sessions import SendSessionMessageRequest
from packages.contracts.agent.workspace_tools import WorkspaceReadFile
from packages.contracts.tasks.requests import CancelTaskRequest, CreateProjectTask
from packages.contracts.workspaces.git import RegisteredGitSource
from tests.fixtures.agent_mock import QUEUES, _sse_text_response, _sse_tool_call, _wait_until
from tests.fixtures.hub import guard, isolated_hub, services
from tests.fixtures.samples.__main__ import export, git, start
from tests.fixtures.workspace import engineering
from tests.integration.delivery.deployment_requirements import _import

PROJECT = "handbook"
MODEL_PRIMARY = "model-dynamic-primary"

TITLE_A = "写子代理A-页面主体"
TITLE_B = "写子代理B-脚本交互"
TITLE_R = "只读审查子代理R"
TITLE_D = "写子代理D-脚本末尾更新"
TITLE_C = "写子代理C-标题冲突测试"
TITLE_E = "长阻塞写子代理E"
TITLE_F = "长阻塞写子代理F"
TITLE_G = "长阻塞只读子代理G"

_WORKSPACE_ID_RE = re.compile(r"(?m)^-\s*工作区\s*ID\s*[:：]\s*(\S+)")
_TITLE_RE = re.compile(r"(?m)^标题\s*[:：]\s*(.+)$")


def _sse_tool_calls(
    model: str,
    calls: list[tuple[str, str, dict]],
    *,
    prompt_tokens: int = 180,
    completion_tokens: int = 45,
) -> httpx.Response:
    """在单次流式助手回复中发出多个工具调用，验证同轮批量派发。"""
    chunk = {
        "id": f"mock-batch-{int(time.time() * 1000)}",
        "object": "chat.completion.chunk",
        "created": int(time.time()),
        "model": model,
    }
    frames: list[dict] = []
    for idx, (call_id, name, arguments) in enumerate(calls):
        delta: dict[str, object] = {
            "tool_calls": [{
                "index": idx,
                "id": call_id,
                "type": "function",
                "function": {
                    "name": name,
                    "arguments": json.dumps(arguments, ensure_ascii=False),
                },
            }],
        }
        if idx == 0:
            delta["role"] = "assistant"
        frames.append({**chunk, "choices": [{"index": 0, "delta": delta, "finish_reason": None}]})
    frames.append({**chunk, "choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]})
    frames.append({
        **chunk,
        "choices": [],
        "usage": {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": prompt_tokens + completion_tokens,
        },
    })
    data = "".join("data: " + json.dumps(frame, ensure_ascii=False) + "\n\n" for frame in frames) + "data: [DONE]\n\n"
    return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, content=data)


def _message_text(msg: dict) -> str:
    content = msg.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(
            item.get("text", "")
            for item in content
            if isinstance(item, dict) and isinstance(item.get("text"), str)
        )
    return ""


def _parse_messages(messages: list[dict]) -> dict:
    system_texts = [_message_text(m) for m in messages if m.get("role") in {"system", "developer"}]
    system_prompt = "\n\n".join(t for t in system_texts if t)
    user_indices = [idx for idx, m in enumerate(messages) if m.get("role") == "user"]
    user_texts = [_message_text(messages[idx]) for idx in user_indices]
    first_user = user_texts[0] if user_texts else ""

    if "你是主会话派发的写代码子 Agent" in system_prompt:
        role_kind = "subagent_write"
    elif "你是主会话派发的只读子 Agent" in system_prompt:
        role_kind = "subagent_readonly"
    else:
        role_kind = "primary"

    ws_match = _WORKSPACE_ID_RE.search(first_user)
    title_match = _TITLE_RE.search(first_user)

    def _collect_returns(slice_msgs: list[dict]) -> list[tuple[str, dict]]:
        by_id: dict[str, str] = {}
        out: list[tuple[str, dict]] = []
        for msg in slice_msgs:
            for tc in msg.get("tool_calls") or ():
                by_id[tc["id"]] = tc["function"]["name"]
            if msg.get("role") == "tool":
                name = by_id.get(msg.get("tool_call_id", ""), "")
                try:
                    parsed = json.loads(msg["content"])
                except Exception:
                    parsed = {"raw": msg.get("content")}
                out.append((name, parsed if isinstance(parsed, dict) else {"value": parsed}))
        return out

    all_returns = _collect_returns(messages)
    last_user_idx = user_indices[-1] if user_indices else -1
    round_returns = _collect_returns(messages[last_user_idx + 1 :]) if last_user_idx >= 0 else all_returns

    return {
        "system_prompt": system_prompt,
        "role_kind": role_kind,
        "first_user": first_user,
        "user_texts": user_texts,
        "workspace_id": ws_match.group(1).strip() if ws_match else None,
        "title": title_match.group(1).strip() if title_match else None,
        "all_returns": all_returns,
        "round_returns": round_returns,
    }


class _SlowInterruptibleStream(httpx.AsyncByteStream):
    """先发出首段流式文本分片，随后阻塞等待被取消或测试退出释放。"""

    def __init__(
        self,
        model: str,
        started_event: threading.Event,
        cancelled_event: threading.Event,
        *,
        tag: str,
        release_event: threading.Event,
    ) -> None:
        self._model = model
        self._started_event = started_event
        self._cancelled_event = cancelled_event
        self._tag = tag
        self._release_event = release_event

    async def __aiter__(self):
        chunk = {
            "id": f"slow-{self._tag}-{int(time.time() * 1000)}",
            "object": "chat.completion.chunk",
            "created": int(time.time()),
            "model": self._model,
        }
        first_frame = {
            **chunk,
            "choices": [{
                "index": 0,
                "delta": {"role": "assistant", "content": f"正在长耗时执行 {self._tag}……"},
                "finish_reason": None,
            }],
        }
        yield ("data: " + json.dumps(first_frame, ensure_ascii=False) + "\n\n").encode("utf-8")
        self._started_event.set()
        try:
            deadline = time.monotonic() + 30.0
            while time.monotonic() < deadline and not self._release_event.is_set():
                await asyncio.sleep(0.1)
        except asyncio.CancelledError:
            self._cancelled_event.set()
            raise
        final_frames = [
            {**chunk, "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
            {**chunk, "choices": [], "usage": {"prompt_tokens": 100, "completion_tokens": 16, "total_tokens": 116}},
        ]
        for frame in final_frames:
            yield ("data: " + json.dumps(frame, ensure_ascii=False) + "\n\n").encode("utf-8")
        yield b"data: [DONE]\n\n"

    async def aclose(self) -> None:
        self._cancelled_event.set()


class _SubagentScenarioRouter:
    """可控异步流式模型路由器，驱动全部 5 个动态子 Agent 验证场景并记录观测事实。"""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.scenario = "simple_primary_direct"
        self.seq = 0
        self.simple_requests: list[dict] = []
        self.subagent_a_round2_requests: list[dict] = []
        self.events: dict[str, object] = {}
        self.subagent_in_flight = 0
        self.subagent_max_in_flight = 0
        self.subagent_timings: list[dict] = []
        self.parallel_delay = 0.6
        self.release_streams = threading.Event()
        self.subagent_e_started = threading.Event()
        self.subagent_e_cancelled = threading.Event()
        self.primary_cascade_started = threading.Event()
        self.primary_cascade_cancelled = threading.Event()
        self.subagent_f_started = threading.Event()
        self.subagent_f_cancelled = threading.Event()
        self.subagent_g_started = threading.Event()
        self.subagent_g_cancelled = threading.Event()

    def _next_call_id(self, prefix: str) -> str:
        with self.lock:
            self.seq += 1
            return f"{prefix}-{self.seq}"

    def _record_event(self, key: str, value: object) -> None:
        with self.lock:
            self.events[key] = value

    async def _sleep_parallel_subagent(self, title: str) -> None:
        t0 = time.monotonic()
        with self.lock:
            self.subagent_in_flight += 1
            cur = self.subagent_in_flight
            self.subagent_max_in_flight = max(self.subagent_max_in_flight, cur)
        try:
            await asyncio.sleep(self.parallel_delay)
        finally:
            t1 = time.monotonic()
            with self.lock:
                self.subagent_in_flight -= 1
                self.subagent_timings.append({
                    "title": title,
                    "enter": round(t0, 3),
                    "exit": round(t1, 3),
                    "in_flight_at_enter": cur,
                })

    async def handle_async(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        model = body["model"]
        messages = body["messages"]
        parsed = _parse_messages(messages)
        with self.lock:
            mode = self.scenario

        if mode == "simple_primary_direct":
            return self._handle_simple_primary(model, messages, parsed)
        if mode == "parallel_and_reintegrate":
            return await self._handle_parallel_and_reintegrate(model, messages, parsed)
        if mode == "merge_and_conflict":
            return await self._handle_merge_and_conflict(model, parsed)
        if mode == "cancel_single":
            return await self._handle_cancel_single(model, parsed)
        if mode == "cancel_task_cascade":
            return self._handle_cancel_task_cascade(model, parsed)
        return _sse_text_response(model, "默认完成。", prompt_tokens=100, completion_tokens=20)

    def _handle_simple_primary(self, model: str, messages: list[dict], parsed: dict) -> httpx.Response:
        with self.lock:
            self.simple_requests.append({
                "system_prompt": parsed["system_prompt"],
                "first_user": parsed["first_user"],
                "messages": messages,
            })
        patch_res = next((res for name, res in parsed["round_returns"] if name == "workspace_apply_patch"), None)
        if patch_res is None:
            return _sse_tool_call(model, self._next_call_id("simple-patch"), "workspace_apply_patch", {
                "workspace_id": parsed["workspace_id"],
                "path": "site/src/index.html",
                "old_text": "<h1>观星手册</h1>",
                "new_text": "<h1>观星手册 · 简洁版</h1>",
            })
        assert patch_res.get("status") == "applied", patch_res
        return _sse_text_response(
            model,
            "已直接修改 `site/src/index.html`，将页面主标题更新为「观星手册 · 简洁版」。",
            prompt_tokens=200,
            completion_tokens=36,
        )

    async def _handle_parallel_and_reintegrate(self, model: str, messages: list[dict], parsed: dict) -> httpx.Response:
        role_kind = parsed["role_kind"]
        if role_kind == "primary":
            return self._handle_collab_primary(model, parsed)
        if parsed["title"] == TITLE_A:
            return await self._handle_subagent_a(model, messages, parsed)
        if parsed["title"] == TITLE_B:
            return await self._handle_subagent_b(model, parsed)
        if parsed["title"] == TITLE_R:
            return await self._handle_subagent_r(model, parsed)
        raise AssertionError(f"未预期的子会话请求：{parsed['title']} ({role_kind})")

    def _handle_collab_primary(self, model: str, parsed: dict) -> httpx.Response:
        round_returns = parsed["round_returns"]
        if any("冻结候选并验证忽略子代理工作项入队" in text for text in parsed["user_texts"]):
            cand_res = next((res for name, res in round_returns if name == "workspace_submit_candidate"), None)
            if cand_res is None:
                return _sse_tool_call(model, self._next_call_id("submit-cand"), "workspace_submit_candidate", {
                    "workspace_id": parsed["workspace_id"],
                })
            await_res = next((res for name, res in round_returns if name == "await_operation"), None)
            if await_res is None:
                wait_ref = cand_res.get("wait_ref") or {}
                return _sse_tool_call(model, self._next_call_id("await-cand"), "await_operation", {
                    "operation_id": wait_ref.get("object_id") or cand_res.get("operation_id"),
                })
            return _sse_text_response(
                model,
                "候选版本已冻结并提交合并队列。",
                prompt_tokens=360,
                completion_tokens=24,
            )

        if any("触发二次续聊与增量合并" in text for text in parsed["user_texts"]):
            all_spawned = {
                res["title"]: res
                for name, res in parsed["all_returns"]
                if name == "agent_spawn" and res.get("status") == "spawned"
            }
            id_a = all_spawned[TITLE_A]["child_session_id"]
            send_res = next((res for name, res in round_returns if name == "agent_send"), None)
            if send_res is None:
                return _sse_tool_call(model, self._next_call_id("send-a"), "agent_send", {
                    "child_session_id": id_a,
                    "content": "请在页脚追加版权说明",
                    "mode": "queue",
                })
            self._record_event("send_a", send_res)
            wait_res = next((res for name, res in round_returns if name == "agent_wait"), None)
            if wait_res is None:
                return _sse_tool_call(model, self._next_call_id("wait-a-r2"), "agent_wait", {
                    "child_session_ids": [id_a],
                    "mode": "all",
                })
            self._record_event("wait_a_round2", wait_res)
            integrate_res = next((res for name, res in round_returns if name == "agent_integrate"), None)
            if integrate_res is None:
                return _sse_tool_call(model, self._next_call_id("reint-a"), "agent_integrate", {
                    "child_session_id": id_a,
                })
            self._record_event("reintegrate_a", integrate_res)
            return _sse_text_response(
                model,
                "已复用写子代理A完成页脚版权说明补充，并完成无冲突增量二次合并。",
                prompt_tokens=340,
                completion_tokens=40,
            )

        patch_res = next((res for name, res in round_returns if name == "workspace_apply_patch"), None)
        if patch_res is None:
            return _sse_tool_call(model, self._next_call_id("parent-pre"), "workspace_apply_patch", {
                "workspace_id": parsed["workspace_id"],
                "path": "site/src/index.html",
                "old_text": "<title>观星手册</title>",
                "new_text": "<title>观星手册</title>\n    <!-- parent-pre-spawn-marker -->",
            })
        assert patch_res.get("status") == "applied", patch_res

        spawned = {
            res["title"]: res
            for name, res in round_returns
            if name == "agent_spawn" and res.get("status") == "spawned"
        }
        if not spawned:
            return _sse_tool_calls(model, [
                (self._next_call_id("spawn-a"), "agent_spawn", {
                    "title": TITLE_A,
                    "goal": "更新 site/src/index.html 的主内容区标题，修改前先校验可写范围边界。",
                    "access_mode": "write_isolated",
                    "writable_globs": ["site/src/index.html"],
                    "base_from": "parent_current",
                }),
                (self._next_call_id("spawn-b"), "agent_spawn", {
                    "title": TITLE_B,
                    "goal": "在 site/src/app.js 末尾补充版本横幅注释。",
                    "access_mode": "write_isolated",
                    "writable_globs": ["site/src/app.js"],
                    "base_from": "parent_current",
                }),
                (self._next_call_id("spawn-r"), "agent_spawn", {
                    "title": TITLE_R,
                    "goal": "只读审查主工作区 site/src/index.html 并给出带文件路径和行号的审查结论。",
                    "access_mode": "read_only",
                    "base_from": "parent_current",
                }),
            ])
        assert {TITLE_A, TITLE_B, TITLE_R} <= set(spawned), spawned
        self._record_event("spawned_parallel", spawned)
        id_a = spawned[TITLE_A]["child_session_id"]
        id_b = spawned[TITLE_B]["child_session_id"]
        id_r = spawned[TITLE_R]["child_session_id"]

        wait_res = next((res for name, res in round_returns if name == "agent_wait"), None)
        if wait_res is None:
            return _sse_tool_call(model, self._next_call_id("wait-all"), "agent_wait", {
                "child_session_ids": [id_a, id_b, id_r],
                "mode": "all",
            })
        self._record_event("wait_all", wait_res)

        status_res = next((res for name, res in round_returns if name == "agent_status"), None)
        if status_res is None:
            return _sse_tool_call(model, self._next_call_id("status-all"), "agent_status", {})
        self._record_event("status_all", status_res)

        integrated = {
            res.get("child_session_id"): res
            for name, res in round_returns
            if name == "agent_integrate"
        }
        if id_a not in integrated:
            return _sse_tool_call(model, self._next_call_id("int-a"), "agent_integrate", {
                "child_session_id": id_a,
            })
        self._record_event("integrate_a", integrated[id_a])
        if id_b not in integrated:
            return _sse_tool_call(model, self._next_call_id("int-b"), "agent_integrate", {
                "child_session_id": id_b,
            })
        self._record_event("integrate_b", integrated[id_b])
        return _sse_text_response(
            model,
            "三名子代理已并行执行完成，已先后合并子代理A与子代理B的代码改动并汇总只读审查结论。",
            prompt_tokens=420,
            completion_tokens=48,
        )

    async def _handle_subagent_a(self, model: str, messages: list[dict], parsed: dict) -> httpx.Response:
        round_returns = parsed["round_returns"]
        if any("请在页脚追加版权说明" in text for text in parsed["user_texts"]):
            with self.lock:
                self.subagent_a_round2_requests.append({
                    "messages": messages,
                    "user_texts": parsed["user_texts"],
                })
            patch_res = next((res for name, res in round_returns if name == "workspace_apply_patch"), None)
            if patch_res is None:
                await asyncio.sleep(0.35)
                return _sse_tool_call(model, self._next_call_id("sub-a-footer"), "workspace_apply_patch", {
                    "workspace_id": parsed["workspace_id"],
                    "path": "site/src/index.html",
                    "old_text": "    </main>\n  </body>",
                    "new_text": "    </main>\n    <footer>© 2026 CloudHelm 观星手册</footer>\n  </body>",
                })
            assert patch_res.get("status") == "applied", patch_res
            return _sse_text_response(
                model,
                "已在 `site/src/index.html` 页脚追加版权说明。",
                prompt_tokens=300,
                completion_tokens=32,
            )

        await self._sleep_parallel_subagent(TITLE_A)
        if not round_returns:
            return _sse_tool_call(model, self._next_call_id("sub-a-oob"), "workspace_apply_patch", {
                "workspace_id": parsed["workspace_id"],
                "path": "site/src/app.js",
                "old_text": "const isHelp",
                "new_text": "const isHelpOutOfScope",
            })

        self._record_event("subagent_a_out_of_scope", round_returns[0][1])
        read_res = next((res for name, res in round_returns if name == "workspace_read_file"), None)
        if read_res is None:
            return _sse_tool_call(model, self._next_call_id("sub-a-read"), "workspace_read_file", {
                "workspace_id": parsed["workspace_id"],
                "path": "site/src/index.html",
                "start_line": 1,
                "max_lines": 80,
            })
        self._record_event("subagent_a_read_index", read_res)

        applied = next(
            (res for name, res in round_returns if name == "workspace_apply_patch" and res.get("status") == "applied"),
            None,
        )
        if applied is None:
            return _sse_tool_call(model, self._next_call_id("sub-a-patch"), "workspace_apply_patch", {
                "workspace_id": parsed["workspace_id"],
                "path": "site/src/index.html",
                "old_text": "      <h2></h2>",
                "new_text": "      <h2>子代理A更新的观测面板</h2>",
            })
        return _sse_text_response(
            model,
            "子代理A已完成 `site/src/index.html` 主体标题更新。",
            prompt_tokens=240,
            completion_tokens=36,
        )

    async def _handle_subagent_b(self, model: str, parsed: dict) -> httpx.Response:
        round_returns = parsed["round_returns"]
        await self._sleep_parallel_subagent(TITLE_B)
        if not round_returns:
            return _sse_tool_call(model, self._next_call_id("sub-b-patch"), "workspace_apply_patch", {
                "workspace_id": parsed["workspace_id"],
                "path": "site/src/app.js",
                "old_text": 'document.querySelector("main small").textContent = edition;',
                "new_text": 'document.querySelector("main small").textContent = edition;\n// subagent-b-feature-banner',
            })
        assert round_returns[-1][1].get("status") == "applied", round_returns[-1]
        return _sse_text_response(
            model,
            "子代理B已完成 `site/src/app.js` 功能标记补充。",
            prompt_tokens=210,
            completion_tokens=30,
        )

    async def _handle_subagent_r(self, model: str, parsed: dict) -> httpx.Response:
        round_returns = parsed["round_returns"]
        await self._sleep_parallel_subagent(TITLE_R)
        if not round_returns:
            return _sse_tool_call(model, self._next_call_id("sub-r-read"), "workspace_read_file", {
                "workspace_id": parsed["workspace_id"],
                "path": "site/src/index.html",
                "start_line": 1,
                "max_lines": 80,
            })
        read_res = round_returns[-1][1]
        self._record_event("subagent_r_read_index", read_res)
        content = str(read_res.get("content", ""))
        marker_line = next(
            (idx for idx, line in enumerate(content.splitlines(), start=1) if "parent-pre-spawn-marker" in line),
            None,
        )
        assert marker_line is not None, f"只读子代理未能读到主工作区派发前改动：{content}"
        return _sse_text_response(
            model,
            f"只读审查结论：已核对 `site/src/index.html:{marker_line}` 的前置标记与页面结构，未发现阻断问题。",
            prompt_tokens=190,
            completion_tokens=34,
        )

    async def _handle_merge_and_conflict(self, model: str, parsed: dict) -> httpx.Response:
        role_kind = parsed["role_kind"]
        round_returns = parsed["round_returns"]
        if role_kind == "primary":
            if any("验证同行冲突回报" in text for text in parsed["user_texts"]):
                spawn_c = next((res for name, res in round_returns if name == "agent_spawn"), None)
                if spawn_c is None:
                    return _sse_tool_call(model, self._next_call_id("spawn-c"), "agent_spawn", {
                        "title": TITLE_C,
                        "goal": "将 site/src/index.html 的 h1 标题修改为子代理C版本。",
                        "access_mode": "write_isolated",
                        "writable_globs": ["site/src/index.html"],
                        "base_from": "parent_current",
                    })
                id_c = spawn_c["child_session_id"]
                patch_parent = next((res for name, res in round_returns if name == "workspace_apply_patch"), None)
                if patch_parent is None:
                    return _sse_tool_call(model, self._next_call_id("parent-conflict-h1"), "workspace_apply_patch", {
                        "workspace_id": parsed["workspace_id"],
                        "path": "site/src/index.html",
                        "old_text": "<h1>观星手册</h1>",
                        "new_text": "<h1>主会话定稿标题</h1>",
                    })
                assert patch_parent.get("status") == "applied", patch_parent
                wait_c = next((res for name, res in round_returns if name == "agent_wait"), None)
                if wait_c is None:
                    return _sse_tool_call(model, self._next_call_id("wait-c"), "agent_wait", {
                        "child_session_ids": [id_c],
                        "mode": "all",
                    })
                int_c = next((res for name, res in round_returns if name == "agent_integrate"), None)
                if int_c is None:
                    return _sse_tool_call(model, self._next_call_id("int-c"), "agent_integrate", {
                        "child_session_id": id_c,
                    })
                self._record_event("integrate_c", int_c)
                return _sse_text_response(
                    model,
                    "合并子代理C时检测到 `site/src/index.html` 同行冲突，主工作区原内容未被覆盖。",
                    prompt_tokens=260,
                    completion_tokens=36,
                )

            spawn_d = next((res for name, res in round_returns if name == "agent_spawn"), None)
            if spawn_d is None:
                return _sse_tool_call(model, self._next_call_id("spawn-d"), "agent_spawn", {
                    "title": TITLE_D,
                    "goal": "在 site/src/app.js 末尾追加遥测注释。",
                    "access_mode": "write_isolated",
                    "writable_globs": ["site/src/app.js"],
                    "base_from": "parent_current",
                })
            id_d = spawn_d["child_session_id"]
            patch_parent = next((res for name, res in round_returns if name == "workspace_apply_patch"), None)
            if patch_parent is None:
                return _sse_tool_call(model, self._next_call_id("parent-app-head"), "workspace_apply_patch", {
                    "workspace_id": parsed["workspace_id"],
                    "path": "site/src/app.js",
                    "old_text": 'import { edition, tip, help } from "./edition.js";',
                    "new_text": '// parent-head-line-edit\nimport { edition, tip, help } from "./edition.js";',
                })
            assert patch_parent.get("status") == "applied", patch_parent
            wait_d = next((res for name, res in round_returns if name == "agent_wait"), None)
            if wait_d is None:
                return _sse_tool_call(model, self._next_call_id("wait-d"), "agent_wait", {
                    "child_session_ids": [id_d],
                    "mode": "all",
                })
            int_d = next((res for name, res in round_returns if name == "agent_integrate"), None)
            if int_d is None:
                return _sse_tool_call(model, self._next_call_id("int-d"), "agent_integrate", {
                    "child_session_id": id_d,
                })
            self._record_event("integrate_d", int_d)
            return _sse_text_response(
                model,
                "已完成 `site/src/app.js` 首行与末尾行的自动三方合并。",
                prompt_tokens=250,
                completion_tokens=32,
            )

        if parsed["title"] == TITLE_D:
            if not round_returns:
                await asyncio.sleep(0.25)
                return _sse_tool_call(model, self._next_call_id("sub-d-tail"), "workspace_apply_patch", {
                    "workspace_id": parsed["workspace_id"],
                    "path": "site/src/app.js",
                    "old_text": 'document.querySelector("main small").textContent = edition;',
                    "new_text": 'document.querySelector("main small").textContent = edition;\n// subagent-d-tail-line-edit',
                })
            assert round_returns[-1][1].get("status") == "applied", round_returns[-1]
            return _sse_text_response(model, "子代理D已在 `site/src/app.js` 末尾追加注释。", prompt_tokens=180, completion_tokens=24)

        if parsed["title"] == TITLE_C:
            if not round_returns:
                await asyncio.sleep(0.25)
                return _sse_tool_call(model, self._next_call_id("sub-c-h1"), "workspace_apply_patch", {
                    "workspace_id": parsed["workspace_id"],
                    "path": "site/src/index.html",
                    "old_text": "<h1>观星手册</h1>",
                    "new_text": "<h1>子代理C冲突标题</h1>",
                })
            assert round_returns[-1][1].get("status") == "applied", round_returns[-1]
            return _sse_text_response(model, "子代理C已修改 `site/src/index.html` 的主标题。", prompt_tokens=180, completion_tokens=24)

        raise AssertionError(f"未预期的合并场景子会话：{parsed['title']}")

    async def _handle_cancel_single(self, model: str, parsed: dict) -> httpx.Response:
        if parsed["role_kind"] == "primary":
            if any("确认主会话仍可继续处理新指令" in text for text in parsed["user_texts"]):
                return _sse_text_response(
                    model,
                    "主会话正常运行，已承接并完成新的用户指令。",
                    prompt_tokens=200,
                    completion_tokens=26,
                )
            round_returns = parsed["round_returns"]
            spawn_e = next((res for name, res in round_returns if name == "agent_spawn"), None)
            if spawn_e is None:
                return _sse_tool_call(model, self._next_call_id("spawn-e"), "agent_spawn", {
                    "title": TITLE_E,
                    "goal": "执行长耗时任务等待单项取消。",
                    "access_mode": "write_isolated",
                    "writable_globs": ["site/src/index.html"],
                    "base_from": "parent_current",
                })
            self._record_event("spawn_e", spawn_e)
            cancel_e = next((res for name, res in round_returns if name == "agent_cancel"), None)
            if cancel_e is None:
                started = await asyncio.to_thread(self.subagent_e_started.wait, 20.0)
                assert started, "长阻塞写子代理E未进入流式运行状态"
                return _sse_tool_call(model, self._next_call_id("cancel-e"), "agent_cancel", {
                    "child_session_id": spawn_e["child_session_id"],
                    "reason": "不再需要",
                })
            self._record_event("cancel_e", cancel_e)
            return _sse_text_response(
                model,
                "已取消写子代理E，主会话继续保持正常运行。",
                prompt_tokens=220,
                completion_tokens=28,
            )

        if parsed["title"] == TITLE_E:
            return httpx.Response(
                200,
                headers={"Content-Type": "text/event-stream"},
                stream=_SlowInterruptibleStream(
                    model, self.subagent_e_started, self.subagent_e_cancelled,
                    tag="subagent-e", release_event=self.release_streams,
                ),
            )
        raise AssertionError(f"未预期的单取消场景子会话：{parsed['title']}")

    def _handle_cancel_task_cascade(self, model: str, parsed: dict) -> httpx.Response:
        if parsed["role_kind"] == "primary":
            round_returns = parsed["round_returns"]
            spawned = {
                res["title"]: res
                for name, res in round_returns
                if name == "agent_spawn" and res.get("status") == "spawned"
            }
            if not spawned:
                return _sse_tool_calls(model, [
                    (self._next_call_id("spawn-f"), "agent_spawn", {
                        "title": TITLE_F,
                        "goal": "长阻塞写子代理F，验证任务级联停止。",
                        "access_mode": "write_isolated",
                        "writable_globs": ["site/src/index.html"],
                        "base_from": "parent_current",
                    }),
                    (self._next_call_id("spawn-g"), "agent_spawn", {
                        "title": TITLE_G,
                        "goal": "长阻塞只读子代理G，验证任务级联停止。",
                        "access_mode": "read_only",
                        "base_from": "parent_current",
                    }),
                ])
            self._record_event("cascade_spawned", spawned)
            return httpx.Response(
                200,
                headers={"Content-Type": "text/event-stream"},
                stream=_SlowInterruptibleStream(
                    model, self.primary_cascade_started, self.primary_cascade_cancelled,
                    tag="primary-cascade", release_event=self.release_streams,
                ),
            )

        if parsed["title"] == TITLE_F:
            return httpx.Response(
                200,
                headers={"Content-Type": "text/event-stream"},
                stream=_SlowInterruptibleStream(
                    model, self.subagent_f_started, self.subagent_f_cancelled,
                    tag="subagent-f", release_event=self.release_streams,
                ),
            )
        if parsed["title"] == TITLE_G:
            return httpx.Response(
                200,
                headers={"Content-Type": "text/event-stream"},
                stream=_SlowInterruptibleStream(
                    model, self.subagent_g_started, self.subagent_g_cancelled,
                    tag="subagent-g", release_event=self.release_streams,
                ),
            )
        raise AssertionError(f"未预期的级联取消场景子会话：{parsed['title']}")


class _AsyncMockTransport(httpx.AsyncBaseTransport):
    def __init__(self, router: _SubagentScenarioRouter) -> None:
        self._router = router

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        return await self._router.handle_async(request)


def _setup_project(hub) -> RegisteredGitSource:
    repo = hub.directory / "subagent-site"
    export(repo, "static-site", "site")
    export(repo, "static-site/delivery")
    start(repo)
    git(repo, "branch", "dev", "main")
    source = _import(hub, repo)
    config = UpsertModelConfigRequest(
        config_id="dynamic-subagent-models",
        display_name="动态子代理离线测试模型",
        auth_mode="none",
        base_url="https://offline.invalid/v1",
        default_model_name=MODEL_PRIMARY,
        set_as_default=True,
        models=(
            {
                "model_id": MODEL_PRIMARY,
                "context_window_tokens": 128_000,
                "max_output_tokens": 8192,
                "pricing": {
                    "basis": "custom",
                    "currency": "USD",
                    "token_unit": 1_000_000,
                    "short": {"input_rate": "1", "output_rate": "2"},
                },
            },
        ),
    )
    code, saved = ModelConfigApplication(hub.api.normal, hub.api.control).upsert_config(
        hub.actor, config, project_id=PROJECT, idempotency_key="cfg-dynamic-subagent-models",
    )
    assert code == 201, saved.code
    return source.source_ref


def _create_task(hub, source_ref, *, title: str, goal: str, key: str):
    assert "collaboration_mode" not in CreateProjectTask.model_fields
    with hub.api.normal.connect() as db:
        rev = db.scalar(select(projects.c.revision).where(projects.c.project_id == PROJECT))
    body = CreateProjectTask(
        title=title,
        goal=goal,
        budget={"amount": "10", "currency": "USD"},
        expected_project_revision=rev,
        source_ref=source_ref,
        resource_policy="project-development",
        human_test="disabled",
    )
    return create_project_task(hub.agents, hub.actor, PROJECT, body, key)


@contextmanager
def _worker(fixture, hub, router: _SubagentScenarioRouter):
    runtime = import_module("services.hub-worker.runtime")
    notifier = PostgresNotificationHub(
        fixture.settings("worker").url.get_secret_value(),
        application_name="cloudhelm_test_subagent_worker_notify",
    )
    with engineering(hub) as executor, ExitStack() as stack:
        stack.callback(notifier.close)
        system = create_engine_from_settings(fixture.settings("worker"), purpose="dbos")
        stack.callback(system.dispose)
        executor.registry.storage.observe = lambda: None
        executor._development.registered_readers = lambda binding: ()
        executor.resources._configuration = lambda: (SimpleNamespace(executor_instance_id="subagent-check"), None)
        tasks_app = TaskApplication(hub.worker.normal, hub.worker.control, hub.client, build_control=executor)
        agents = application.AgentRuntimeApplication(
            hub.worker.normal,
            hub.client,
            control_engine=hub.worker.control,
            source_loader=executor.load_source_context,
            code_reader=executor.read_source_code,
            workspace_reader=executor.read_workspace_code,
            workspace_editor=executor.read_workspace_code,
            stage_workspace_content=executor.stage_mutation_content,
            apply_workspace_edit=executor.apply_workspace_mutation_sync,
            development_application=executor.development,
            sync_workspace_environment=executor._development.sync_workspace_development_source,
            engineering_registration=executor.registry.registration,
            notification_hub=notifier,
            subagent_bridge=executor.subagent_bridge(),
        )
        turn = partial(application.run_turn, transport=_AsyncMockTransport(router))
        stack.enter_context(patch.object(application, "run_turn", turn))
        stack.enter_context(patch("modules.execution.process_inventory._container_ids", lambda: ()))
        stack.enter_context(patch.multiple(runtime, WORKER_QUEUES=QUEUES, MAINTENANCE_SCHEDULES={}))
        stack.enter_context(patch.object(hub.agents, "engineering_registration", executor.registry.registration))
        stack.enter_context(patch.object(registry, "EngineeringRegistry", return_value=executor.registry))
        stack.callback(DBOS.destroy, destroy_registry=True, workflow_completion_timeout_sec=5)
        stack.callback(router.release_streams.set)
        runtime._start_dbos(tasks_app, system, fixture.baseline.installation_id, executor, agents)
        yield executor


def _wait_primary_session(hub, task_id: str, timeout: float = 45.0) -> str:
    def _check():
        with hub.api.control.connect() as db:
            return db.scalar(select(agent_sessions.c.session_id).where(
                agent_sessions.c.task_id == task_id,
                agent_sessions.c.session_kind == "primary",
                agent_sessions.c.deleted_at.is_(None),
            ).limit(1))

    return _wait_until(_check, timeout=timeout, label=f"primary_session_{task_id}")


def _wait_session_waiting_input(hub, session_id: str, *, min_version: int = 1, timeout: float = 45.0) -> dict:
    def _diag() -> str:
        with hub.api.control.connect() as db:
            row = db.execute(select(agent_sessions).where(agent_sessions.c.session_id == session_id)).mappings().one_or_none()
            runs = db.execute(
                select(agent_runs.c.run_id, agent_runs.c.state, agent_runs.c.result_json)
                .where(agent_runs.c.session_id == session_id)
                .order_by(agent_runs.c.created_at.asc())
            ).mappings().all()
            return json.dumps({
                "session": {k: str(v) for k, v in dict(row).items()} if row else None,
                "runs": [{"run_id": r["run_id"], "state": r["state"], "result": r["result_json"]} for r in runs],
            }, ensure_ascii=False)

    def _check():
        with hub.api.control.connect() as db:
            row = db.execute(select(agent_sessions).where(
                agent_sessions.c.session_id == session_id,
            )).mappings().one_or_none()
            active = db.scalar(select(agent_runs.c.run_id).where(
                agent_runs.c.session_id == session_id,
                agent_runs.c.state.in_(("queued", "running")),
            ).limit(1))
        if row is not None and active is None:
            if row["state"] == "waiting_input" and row["version"] >= min_version:
                return dict(row)
            if row["state"] == "failed":
                raise AssertionError(f"session_{session_id}_failed: {_diag()}")
        return None

    return _wait_until(_check, timeout=timeout, label=f"session_{session_id}_waiting_input", on_timeout=_diag)


def _send_msg(hub, task_id: str, session_id: str, *, content: str, mode: str = "queue", key: str):
    task_view = hub.tasks.query(hub.actor, task_id)
    req = SendSessionMessageRequest(**guard(task_view), content=content, mode=mode)
    return hub.agents.send_message(hub.actor, task_id, session_id, req, idempotency_key=key)


def _primary_workspace_id(hub, task_id: str, primary_session_id: str) -> str:
    with hub.api.control.connect() as db:
        work_item_id = db.scalar(select(agent_sessions.c.work_item_id).where(
            agent_sessions.c.session_id == primary_session_id,
        ))
        ws_id = db.scalar(select(current_workspaces.c.workspace_id).where(
            current_workspaces.c.task_id == task_id,
            current_workspaces.c.work_item_id == work_item_id,
        ))
    assert ws_id is not None, f"未找到主工作区：{task_id}"
    return ws_id


def _read_workspace_file(hub, executor, workspace_id: str, path: str) -> str:
    spec = hub.spaces.read_spec(hub.actor, workspace_id)
    res = executor.read_workspace_code(
        spec,
        "workspace.read_file",
        WorkspaceReadFile(workspace_id=workspace_id, path=path, start_line=1, max_lines=160),
    )
    assert not res.get("truncated"), res
    return str(res["content"])


def _list_subagent_bare_refs(hub) -> set[str]:
    with hub.api.control.connect() as db:
        raw_source = db.scalar(
            select(repositories.c.source_json)
            .where(repositories.c.project_id == PROJECT)
            .order_by(repositories.c.registered_at.desc(), repositories.c.repository_id.desc())
            .limit(1)
        )
    source = RegisteredGitSource.model_validate(raw_source)
    bare_dir = hub.directory / "git" / managed_repository_slot(source)
    output = subprocess.check_output(
        ["git", "--git-dir", str(bare_dir), "for-each-ref", "--format=%(refname)", "refs/heads/cloudhelm/subagent/"],
        encoding="utf-8",
    )
    return {line.strip() for line in output.splitlines() if line.strip()}


def _verify_simple_primary_direct(hub, executor, source_ref, router: _SubagentScenarioRouter) -> None:
    router.scenario = "simple_primary_direct"
    created = _create_task(
        hub, source_ref,
        title="简单直出主任务",
        goal="直接将观星手册首页标题更新为简洁版，无需派发子代理。",
        key="task-simple-primary",
    )
    task_id = created.task.task_id
    primary_sid = _wait_primary_session(hub, task_id)
    session_row = _wait_session_waiting_input(hub, primary_sid, min_version=1)
    assert session_row["state"] == "waiting_input", session_row

    with router.lock:
        reqs = list(router.simple_requests)
    assert len(reqs) >= 2, reqs
    first_sys = reqs[0]["system_prompt"]
    assert first_sys and "开发主 Agent" in first_sys, first_sys
    for forbidden in ("input_validity_revision", "control_revision", "expected_session_version", task_id, primary_sid):
        assert forbidden not in first_sys, f"系统提示词不应包含动态字段 {forbidden}：{first_sys}"
    assert reqs[1]["system_prompt"] == first_sys, "同一会话多步调用间系统提示词应保持字节稳定"

    first_user = reqs[0]["first_user"]
    assert not first_user.lstrip().startswith('{"task_id":'), first_user
    assert not first_user.lstrip().startswith("{"), first_user
    assert "# 任务目标" in first_user and "任务 ID:" in first_user, first_user

    with hub.api.control.connect() as db:
        sessions = db.execute(select(agent_sessions.c.session_id, agent_sessions.c.parent_session_id).where(
            agent_sessions.c.task_id == task_id,
            agent_sessions.c.deleted_at.is_(None),
        )).mappings().all()
        latest_run_state = db.scalar(
            select(agent_runs.c.state)
            .where(agent_runs.c.session_id == primary_sid)
            .order_by(agent_runs.c.created_at.desc(), agent_runs.c.run_id.desc())
            .limit(1)
        )
    assert len(sessions) == 1 and sessions[0]["parent_session_id"] is None, sessions
    assert latest_run_state == "succeeded", latest_run_state

    ws_id = _primary_workspace_id(hub, task_id, primary_sid)
    html = _read_workspace_file(hub, executor, ws_id, "site/src/index.html")
    assert "<h1>观星手册 · 简洁版</h1>" in html, html


def _verify_parallel_subagents_and_integrate(
    hub, executor, source_ref, router: _SubagentScenarioRouter,
) -> tuple[str, str, int, str, str]:
    router.scenario = "parallel_and_reintegrate"
    router.subagent_in_flight = 0
    router.subagent_max_in_flight = 0

    created = _create_task(
        hub, source_ref,
        title="并行子代理协作任务",
        goal="主会话前置修改首页后并行派发双写子代理与单只读审查子代理，等待唤醒并合并改动。",
        key="task-parallel-subagents",
    )
    task_id = created.task.task_id
    primary_sid = _wait_primary_session(hub, task_id)
    # 主会话先经历物化等待（v1），首轮调用 agent_wait 挂起（v2），自动唤醒合并完成回到 waiting_input（v3）。
    session_row = _wait_session_waiting_input(hub, primary_sid, min_version=3, timeout=60.0)
    assert session_row["state"] == "waiting_input", session_row

    assert router.subagent_max_in_flight >= 3, (
        f"3 个子 Agent 未真正并行执行，模型并发峰值仅 {router.subagent_max_in_flight}，"
        f"时序记录：{router.subagent_timings}"
    )

    spawned = router.events.get("spawned_parallel")
    assert isinstance(spawned, dict), router.events
    id_a = spawned[TITLE_A]["child_session_id"]
    id_b = spawned[TITLE_B]["child_session_id"]
    id_r = spawned[TITLE_R]["child_session_id"]
    branch_a = spawned[TITLE_A]["branch"]
    branch_b = spawned[TITLE_B]["branch"]
    assert branch_a.startswith("cloudhelm/subagent/") and branch_b.startswith("cloudhelm/subagent/"), spawned
    assert "branch" not in spawned[TITLE_R], spawned[TITLE_R]

    oob = router.events.get("subagent_a_out_of_scope")
    assert isinstance(oob, dict) and oob.get("status") == "rejected" and oob.get("code") == "workspace_path_not_assigned", oob

    read_a = router.events.get("subagent_a_read_index")
    assert isinstance(read_a, dict) and "<!-- parent-pre-spawn-marker -->" in str(read_a.get("content", "")), read_a
    read_r = router.events.get("subagent_r_read_index")
    assert isinstance(read_r, dict) and "<!-- parent-pre-spawn-marker -->" in str(read_r.get("content", "")), read_r

    bare_refs = _list_subagent_bare_refs(hub)
    assert f"refs/heads/{branch_a}" in bare_refs, bare_refs
    assert f"refs/heads/{branch_b}" in bare_refs, bare_refs
    assert len(bare_refs) == 2, f"只读子代理不应创建裸仓分支引用：{bare_refs}"

    with hub.api.control.connect() as db:
        primary_wi = db.scalar(select(agent_sessions.c.work_item_id).where(agent_sessions.c.session_id == primary_sid))
        child_rows = {
            row["session_id"]: dict(row)
            for row in db.execute(select(agent_sessions).where(
                agent_sessions.c.parent_session_id == primary_sid,
            )).mappings().all()
        }
        r_owned_items = db.execute(select(work_items.c.work_item_id).where(
            work_items.c.task_id == task_id,
            work_items.c.owner_session_id == id_r,
        )).all()
        task_ws_work_items = set(db.scalars(select(current_workspaces.c.work_item_id).where(
            current_workspaces.c.task_id == task_id,
        )).all())
        sub_waits = db.execute(
            select(
                agent_operation_waits.c.operation_id,
                agent_operation_waits.c.continuation_run_id,
                task_wait_conditions.c.state,
            )
            .join(task_wait_conditions, task_wait_conditions.c.wait_condition_id == agent_operation_waits.c.wait_condition_id)
            .where(
                agent_operation_waits.c.session_id == primary_sid,
                agent_operation_waits.c.operation_id.startswith("subagent-wait-"),
            )
        ).mappings().all()

    assert child_rows[id_r]["session_kind"] == "subagent_readonly"
    assert child_rows[id_r]["work_item_id"] == primary_wi
    assert not r_owned_items, f"只读子代理不应拥有独立写工作项：{r_owned_items}"
    assert task_ws_work_items == {primary_wi, child_rows[id_a]["work_item_id"], child_rows[id_b]["work_item_id"]}, task_ws_work_items
    assert len(sub_waits) == 1 and sub_waits[0]["continuation_run_id"] is not None and sub_waits[0]["state"] == "closed", sub_waits

    wait_all = router.events.get("wait_all")
    assert isinstance(wait_all, dict) and wait_all.get("status") == "ready" and wait_all.get("mode") == "all", wait_all
    assert set(wait_all.get("ready_session_ids") or ()) == {id_a, id_b, id_r}, wait_all
    wait_by_id = {item["session_id"]: item for item in wait_all.get("subagents") or ()}
    assert wait_by_id[id_a]["changed_files"] == ["site/src/index.html"], wait_by_id[id_a]
    assert wait_by_id[id_b]["changed_files"] == ["site/src/app.js"], wait_by_id[id_b]
    assert wait_by_id[id_r]["changed_files"] == [], wait_by_id[id_r]
    for cid in (id_a, id_b, id_r):
        assert wait_by_id[cid].get("last_summary"), wait_by_id[cid]

    status_all = router.events.get("status_all")
    assert isinstance(status_all, dict), status_all
    status_by_id = {item["session_id"]: item for item in status_all.get("subagents") or ()}
    assert set(status_by_id) == {id_a, id_b, id_r}, status_by_id
    for cid, expected_mode, expected_files in (
        (id_a, "write_isolated", ["site/src/index.html"]),
        (id_b, "write_isolated", ["site/src/app.js"]),
        (id_r, "read_only", []),
    ):
        snap = status_by_id[cid]
        assert snap["access_mode"] == expected_mode and snap["state"] == "waiting_input", snap
        assert snap["changed_files"] == expected_files, snap
        assert snap["known_calculated_cost"] is not None and Decimal(snap["known_calculated_cost"]) > 0, snap
        assert snap["effective_budget_cost"] is not None and Decimal(snap["effective_budget_cost"]) > 0, snap
    assert status_by_id[id_r]["workspace_id"] is None, status_by_id[id_r]

    int_a = router.events.get("integrate_a")
    int_b = router.events.get("integrate_b")
    assert isinstance(int_a, dict) and int_a.get("merged") is True and int_a.get("conflicts") == [], int_a
    assert isinstance(int_b, dict) and int_b.get("merged") is True and int_b.get("conflicts") == [], int_b

    parent_ws_id = _primary_workspace_id(hub, task_id, primary_sid)
    merged_html = _read_workspace_file(hub, executor, parent_ws_id, "site/src/index.html")
    merged_js = _read_workspace_file(hub, executor, parent_ws_id, "site/src/app.js")
    assert "<!-- parent-pre-spawn-marker -->" in merged_html, merged_html
    assert "<h2>子代理A更新的观测面板</h2>" in merged_html, merged_html
    assert "// subagent-b-feature-banner" in merged_js, merged_js

    return task_id, primary_sid, session_row["version"], id_a, parent_ws_id


def _verify_agent_send_continue_and_reintegrate(
    hub,
    executor,
    router: _SubagentScenarioRouter,
    *,
    task_id: str,
    primary_sid: str,
    prev_primary_version: int,
    child_a_id: str,
    parent_ws_id: str,
) -> None:
    with hub.api.control.connect() as db:
        runs_before = db.execute(
            select(agent_runs.c.run_id, agent_runs.c.state)
            .where(agent_runs.c.session_id == child_a_id)
            .order_by(agent_runs.c.created_at.asc())
        ).mappings().all()
        child_state_before = db.scalar(select(agent_sessions.c.state).where(
            agent_sessions.c.session_id == child_a_id,
        ))
    assert child_state_before == "waiting_input" and len(runs_before) == 1, (child_state_before, runs_before)

    code, res = _send_msg(
        hub, task_id, primary_sid,
        content="请触发二次续聊与增量合并：通知子代理A追加页脚版权说明。",
        mode="queue",
        key="msg-reintegrate-a",
    )
    assert code == 202 and res.state == "started", (code, res)
    # 主会话发 agent_send + agent_wait 挂起（+1），自动唤醒后执行二次 agent_integrate 收尾（+2）。
    _wait_session_waiting_input(hub, primary_sid, min_version=prev_primary_version + 2, timeout=60.0)

    send_a = router.events.get("send_a")
    assert isinstance(send_a, dict) and send_a.get("status") == "started" and send_a.get("child_session_id") == child_a_id, send_a
    assert send_a.get("run_id") and send_a.get("run_id") != runs_before[0]["run_id"], send_a

    with hub.api.control.connect() as db:
        runs_after = db.execute(
            select(agent_runs.c.run_id, agent_runs.c.state)
            .where(agent_runs.c.session_id == child_a_id)
            .order_by(agent_runs.c.created_at.asc())
        ).mappings().all()
        sub_waits = db.execute(
            select(agent_operation_waits.c.continuation_run_id, task_wait_conditions.c.state)
            .join(task_wait_conditions, task_wait_conditions.c.wait_condition_id == agent_operation_waits.c.wait_condition_id)
            .where(
                agent_operation_waits.c.session_id == primary_sid,
                agent_operation_waits.c.operation_id.startswith("subagent-wait-"),
            )
        ).mappings().all()
    assert len(runs_after) == 2 and all(r["state"] == "succeeded" for r in runs_after), runs_after
    assert len(sub_waits) == 2 and all(w["continuation_run_id"] is not None and w["state"] == "closed" for w in sub_waits), sub_waits

    with router.lock:
        r2_reqs = list(router.subagent_a_round2_requests)
    assert r2_reqs, "未捕获到子代理A第二轮续聊模型请求"
    first_r2_msgs = r2_reqs[0]["messages"]
    assert any(
        msg.get("role") == "assistant" and "子代理A已完成" in _message_text(msg)
        for msg in first_r2_msgs
    ), f"子代理A第二轮续聊未携带首轮对话历史：{first_r2_msgs}"
    assert any("请在页脚追加版权说明" in text for text in r2_reqs[0]["user_texts"]), r2_reqs[0]["user_texts"]

    reint_a = router.events.get("reintegrate_a")
    assert isinstance(reint_a, dict) and reint_a.get("merged") is True and reint_a.get("conflicts") == [], reint_a
    assert reint_a.get("changed_files") == ["site/src/index.html"], reint_a

    final_html = _read_workspace_file(hub, executor, parent_ws_id, "site/src/index.html")
    assert "<!-- parent-pre-spawn-marker -->" in final_html, final_html
    assert "<h2>子代理A更新的观测面板</h2>" in final_html, final_html
    assert "<footer>© 2026 CloudHelm 观星手册</footer>" in final_html, final_html

    # 回归验证：存在未取消的写子代理工作项（required=False）时，主会话提交候选仍能直接进入合并队列。
    with hub.api.control.connect() as db:
        non_cancelled = db.execute(
            select(work_items.c.work_item_id, work_items.c.required, work_items.c.state)
            .where(work_items.c.task_id == task_id, work_items.c.state != "cancelled")
        ).mappings().all()
    assert len(non_cancelled) == 3, f"预期 1 个主工作项 + 2 个写子代理工作项：{non_cancelled}"
    assert sum(1 for row in non_cancelled if row["required"]) == 1, non_cancelled

    code, res = _send_msg(
        hub, task_id, primary_sid,
        content="请冻结候选并验证忽略子代理工作项入队。",
        mode="queue",
        key="msg-submit-candidate-with-subagents",
    )
    assert code == 202 and res.state == "started", (code, res)

    def _enqueued():
        with hub.api.control.connect() as db:
            entry = db.execute(
                select(merge_queue.c.entry_id, merge_queue.c.state)
                .where(merge_queue.c.task_id == task_id, merge_queue.c.state != "withdrawn")
                .limit(1)
            ).mappings().one_or_none()
            stuck = db.scalar(
                select(autopilot_jobs.c.reason_code)
                .where(
                    autopilot_jobs.c.subject_id == task_id,
                    autopilot_jobs.c.reason_code == "composition_sources_not_ready",
                )
                .limit(1)
            )
            assert stuck is None, "主候选被可选子代理工作项阻塞为 composition_sources_not_ready"
            return dict(entry) if entry is not None else None

    entry = _wait_until(_enqueued, timeout=45.0, label="primary_candidate_enqueued_with_subagents")
    assert entry["entry_id"], entry


def _verify_integrate_auto_merge_and_conflict(hub, executor, source_ref, router: _SubagentScenarioRouter) -> None:
    router.scenario = "merge_and_conflict"
    created = _create_task(
        hub, source_ref,
        title="三方合并与冲突回报任务",
        goal="验证同文件不同行自动三方合并，以及同行冲突回报且不污染主工作区。",
        key="task-merge-and-conflict",
    )
    task_id = created.task.task_id
    primary_sid = _wait_primary_session(hub, task_id)
    row = _wait_session_waiting_input(hub, primary_sid, min_version=3, timeout=60.0)
    parent_ws_id = _primary_workspace_id(hub, task_id, primary_sid)

    int_d = router.events.get("integrate_d")
    assert isinstance(int_d, dict) and int_d.get("merged") is True and int_d.get("conflicts") == [], int_d
    assert int_d.get("changed_files") == ["site/src/app.js"], int_d

    merged_js = _read_workspace_file(hub, executor, parent_ws_id, "site/src/app.js")
    assert "// parent-head-line-edit" in merged_js, merged_js
    assert "// subagent-d-tail-line-edit" in merged_js, merged_js

    code, res = _send_msg(
        hub, task_id, primary_sid,
        content="请派生写子代理C并验证同行冲突回报。",
        mode="queue",
        key="msg-trigger-conflict",
    )
    assert code == 202 and res.state == "started", (code, res)
    _wait_session_waiting_input(hub, primary_sid, min_version=row["version"] + 2, timeout=60.0)

    int_c = router.events.get("integrate_c")
    assert isinstance(int_c, dict) and int_c.get("merged") is False and int_c.get("changed_files") == [], int_c
    conflicts = int_c.get("conflicts") or []
    assert len(conflicts) == 1 and conflicts[0]["path"] == "site/src/index.html", conflicts
    excerpt = conflicts[0]["excerpt"]
    assert "<<<<<<<" in excerpt and "=======" in excerpt and ">>>>>>>" in excerpt, excerpt
    assert "主会话定稿标题" in excerpt and "子代理C冲突标题" in excerpt, excerpt

    parent_html = _read_workspace_file(hub, executor, parent_ws_id, "site/src/index.html")
    assert "<h1>主会话定稿标题</h1>" in parent_html, parent_html
    assert "子代理C冲突标题" not in parent_html, parent_html
    assert "<<<<<<<" not in parent_html, parent_html


def _verify_cancel_single_and_task_cascade(hub, source_ref, router: _SubagentScenarioRouter) -> None:
    # 1. 单子会话取消：主会话运行中取消写子代理E，E 停在 paused，子工作项释放为 cancelled，主会话继续正常。
    router.scenario = "cancel_single"
    created_single = _create_task(
        hub, source_ref,
        title="单子代理取消任务",
        goal="派生写子代理E并在其运行中通过 agent_cancel 停止，验证主会话仍正常。",
        key="task-cancel-single",
    )
    single_tid = created_single.task.task_id
    single_primary_sid = _wait_primary_session(hub, single_tid)
    single_row = _wait_session_waiting_input(hub, single_primary_sid, min_version=2, timeout=60.0)

    spawn_e = router.events.get("spawn_e")
    cancel_e = router.events.get("cancel_e")
    assert isinstance(spawn_e, dict) and isinstance(cancel_e, dict), (spawn_e, cancel_e)
    id_e = spawn_e["child_session_id"]
    wi_e = spawn_e["work_item_id"]
    assert cancel_e.get("status") in {"cancel_requested", "cancelled"}, cancel_e

    def _e_settled():
        with hub.api.control.connect() as db:
            sess = db.execute(select(agent_sessions).where(agent_sessions.c.session_id == id_e)).mappings().one()
            run = db.execute(
                select(agent_runs).where(agent_runs.c.session_id == id_e)
                .order_by(agent_runs.c.created_at.desc()).limit(1)
            ).mappings().one()
            wi = db.execute(select(work_items).where(work_items.c.work_item_id == wi_e)).mappings().one()
        if sess["state"] == "paused" and run["state"] == "interrupted" and wi["state"] == "cancelled":
            return dict(sess), dict(run), dict(wi)
        return None

    sess_e, run_e, wi_e_row = _wait_until(_e_settled, timeout=20.0, label="subagent_e_cancelled")
    assert router.subagent_e_cancelled.is_set(), "子代理E的活跃流未被中止"
    assert sess_e["state"] == "paused", sess_e
    assert run_e["state"] == "interrupted", run_e
    assert wi_e_row["required"] is False and wi_e_row["state"] == "cancelled" and wi_e_row["owner_session_id"] is None, wi_e_row

    # 发送一条续聊消息确认主会话未受影响、仍可正常运行。
    code, res = _send_msg(
        hub, single_tid, single_primary_sid,
        content="确认主会话仍可继续处理新指令。",
        mode="queue",
        key="msg-after-cancel-e",
    )
    assert code == 202 and res.state == "started", (code, res)
    _wait_session_waiting_input(hub, single_primary_sid, min_version=single_row["version"] + 1, timeout=30.0)

    # 2. 任务级联取消：主会话与 2 个子会话（1 写 + 1 只读）同时处于 running，外部调用 hub.tasks.cancel。
    router.scenario = "cancel_task_cascade"
    created_cascade = _create_task(
        hub, source_ref,
        title="任务级联取消测试",
        goal="派生1写1只读两个长阻塞子代理并验证 tasks.cancel 级联停止全部会话。",
        key="task-cancel-cascade",
    )
    cascade_tid = created_cascade.task.task_id
    cascade_primary_sid = _wait_primary_session(hub, cascade_tid)

    assert router.primary_cascade_started.wait(timeout=30.0), "级联取消测试主会话未进入流式运行"
    assert router.subagent_f_started.wait(timeout=30.0), "写子代理F未进入流式运行"
    assert router.subagent_g_started.wait(timeout=30.0), "只读子代理G未进入流式运行"

    cascade_spawned = router.events.get("cascade_spawned")
    assert isinstance(cascade_spawned, dict), router.events
    id_f = cascade_spawned[TITLE_F]["child_session_id"]
    id_g = cascade_spawned[TITLE_G]["child_session_id"]
    wi_f = cascade_spawned[TITLE_F]["work_item_id"]

    with hub.api.control.connect() as db:
        active_before = db.execute(
            select(agent_runs.c.run_id, agent_runs.c.session_id, agent_runs.c.state)
            .join(agent_sessions, agent_sessions.c.session_id == agent_runs.c.session_id)
            .where(
                agent_sessions.c.task_id == cascade_tid,
                agent_runs.c.state.in_(("queued", "running")),
            )
        ).mappings().all()
    active_by_session = {row["session_id"]: row["run_id"] for row in active_before}
    assert set(active_by_session) == {cascade_primary_sid, id_f, id_g}, active_before

    task_view = hub.tasks.query(hub.actor, cascade_tid)
    cancelled = hub.tasks.cancel(
        hub.actor,
        cascade_tid,
        CancelTaskRequest(
            expected_version=task_view.version,
            expected_control_revision=task_view.control_revision,
            cancel_reason="user_cascade_stop",
        ),
        idempotency_key="cancel-cascade-task",
    )
    assert cancelled.status_code == 202 and cancelled.body.outcome == "cancellation_requested", cancelled

    def _runs_stopped():
        with hub.api.control.connect() as db:
            rows = db.execute(
                select(agent_runs.c.run_id, agent_runs.c.session_id, agent_runs.c.state)
                .join(agent_sessions, agent_sessions.c.session_id == agent_runs.c.session_id)
                .where(agent_sessions.c.task_id == cascade_tid)
            ).mappings().all()
        remaining = [r for r in rows if r["state"] in {"queued", "running"}]
        states_by_run = {r["run_id"]: r["state"] for r in rows}
        if not remaining and all(states_by_run.get(rid) == "interrupted" for rid in active_by_session.values()):
            return states_by_run
        return None

    _wait_until(_runs_stopped, timeout=20.0, label="cascade_runs_interrupted")
    assert router.primary_cascade_cancelled.is_set(), "主会话活跃流未被级联中止"
    assert router.subagent_f_cancelled.is_set(), "写子代理F活跃流未被级联中止"
    assert router.subagent_g_cancelled.is_set(), "只读子代理G活跃流未被级联中止"

    def _task_cancelled_diag() -> str:
        with hub.api.control.connect() as db:
            t = db.execute(
                select(tasks_table.c.state, tasks_table.c.version, tasks_table.c.control_revision, tasks_table.c.cancel_requested_at)
                .where(tasks_table.c.task_id == cascade_tid)
            ).mappings().one()
            runs = db.execute(
                select(agent_runs.c.run_id, agent_runs.c.session_id, agent_runs.c.state)
                .join(agent_sessions, agent_sessions.c.session_id == agent_runs.c.session_id)
                .where(agent_sessions.c.task_id == cascade_tid)
            ).mappings().all()
            controls = db.execute(
                select(
                    workflow_bindings.c.workflow_id,
                    workflow_bindings.c.command_id,
                    commands_table.c.result_json,
                )
                .outerjoin(
                    commands_table,
                    (commands_table.c.resource_kind == "workflow_binding")
                    & (commands_table.c.resource_id == workflow_bindings.c.workflow_id),
                )
                .where(
                    workflow_bindings.c.business_id == cascade_tid,
                    workflow_bindings.c.workflow_name == CONTROL_WORKFLOW,
                )
            ).mappings().all()
            return json.dumps({
                "task": {k: str(v) for k, v in dict(t).items()},
                "runs": [dict(r) for r in runs],
                "controls": [dict(c) for c in controls],
            }, ensure_ascii=False)

    def _task_cancelled():
        with hub.api.control.connect() as db:
            state = db.scalar(select(tasks_table.c.state).where(tasks_table.c.task_id == cascade_tid))
        return state == "cancelled"

    _wait_until(_task_cancelled, timeout=20.0, label="cascade_task_cancelled", on_timeout=_task_cancelled_diag)

    with hub.api.control.connect() as db:
        leftover_active = db.scalar(
            select(agent_runs.c.run_id)
            .join(agent_sessions, agent_sessions.c.session_id == agent_runs.c.session_id)
            .where(
                agent_sessions.c.task_id == cascade_tid,
                agent_runs.c.state.in_(("queued", "running")),
            )
            .limit(1)
        )
        wi_f_row = db.execute(select(work_items).where(work_items.c.work_item_id == wi_f)).mappings().one()
    assert leftover_active is None, leftover_active
    assert wi_f_row["state"] == "cancelled" and wi_f_row["owner_session_id"] is None, dict(wi_f_row)


def main() -> int:
    prev_env = os.environ.get("CLOUDHELM_WORKER_MODEL_CONCURRENCY")
    os.environ["CLOUDHELM_WORKER_MODEL_CONCURRENCY"] = "4"
    try:
        with isolated_hub() as (fixture, session_id), services(fixture, session_id) as hub:
            source_ref = _setup_project(hub)
            router = _SubagentScenarioRouter()
            with _worker(fixture, hub, router) as executor:
                _verify_simple_primary_direct(hub, executor, source_ref, router)
                task_id, primary_sid, ver, child_a_id, parent_ws_id = _verify_parallel_subagents_and_integrate(
                    hub, executor, source_ref, router,
                )
                _verify_agent_send_continue_and_reintegrate(
                    hub, executor, router,
                    task_id=task_id,
                    primary_sid=primary_sid,
                    prev_primary_version=ver,
                    child_a_id=child_a_id,
                    parent_ws_id=parent_ws_id,
                )
                _verify_integrate_auto_merge_and_conflict(hub, executor, source_ref, router)
                _verify_cancel_single_and_task_cascade(hub, source_ref, router)

        print(json.dumps({
            "status": "passed",
            "scenarios": [
                "simple_primary_direct",
                "parallel_subagents_and_integrate",
                "agent_send_continue_and_reintegrate",
                "integrate_auto_merge_and_conflict",
                "cancel_single_and_task_cascade",
            ],
            "subagent_max_in_flight": router.subagent_max_in_flight,
        }, ensure_ascii=False))
        return 0
    finally:
        if prev_env is None:
            os.environ.pop("CLOUDHELM_WORKER_MODEL_CONCURRENCY", None)
        else:
            os.environ["CLOUDHELM_WORKER_MODEL_CONCURRENCY"] = prev_env


if __name__ == "__main__":
    raise SystemExit(main())
