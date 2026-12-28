"""连续会话、运行中引导（steer）、流式打断、排队编辑/撤回/转引导与多会话并发集成验证。"""

from __future__ import annotations

import asyncio
from contextlib import ExitStack, contextmanager
from functools import partial
from importlib import import_module
import json
import os
import threading
import time
from types import SimpleNamespace
from unittest.mock import patch

from dbos import DBOS
import httpx
from sqlalchemy import select

from database.connection import create_engine_from_settings
from database.notifications import PostgresNotificationHub
from modules.agent_runtime import application
from modules.agent_runtime.model_config_application import ModelConfigApplication
from modules.execution import engineering_registry as registry
from modules.agent_runtime.tables import (
    agent_run_stream_chunks,
    agent_runs,
    agent_session_inputs,
    agent_session_turns,
    agent_sessions,
)
from modules.collaboration.application import TaskApplication
from modules.orchestration.deployment_adoption import create_project_task
from modules.projects.tables import projects
from modules.repositories.tables import repositories
from packages.contracts.agent.model_configs import UpsertModelConfigRequest
from packages.contracts.agent.sessions import (
    DeleteSessionMessageRequest,
    SendSessionMessageRequest,
    SessionModelOverride,
    UpdateSessionMessageRequest,
)
from packages.contracts.tasks.requests import CreateProjectTask
from packages.contracts.workspaces.git import RegisteredGitSource
from tests.fixtures.agent_mock import QUEUES, _sse_text_response, _sse_tool_call, _wait_until
from tests.fixtures.hub import guard, isolated_hub, services
from tests.fixtures.samples.__main__ import export, git, start
from tests.fixtures.workspace import engineering
from tests.integration.delivery.deployment_requirements import _import

PROJECT = "handbook"
MODEL_ALPHA = "model-alpha"
MODEL_BETA = "model-beta"


def _flatten_user_texts(messages: list[dict]) -> list[str]:
    texts: list[str] = []
    for msg in messages:
        if msg.get("role") != "user":
            continue
        content = msg.get("content")
        if isinstance(content, str):
            texts.append(content)
        elif isinstance(content, list):
            parts = [item.get("text", "") for item in content if isinstance(item, dict) and item.get("text")]
            if parts:
                texts.append("\n".join(parts))
    return texts


def _tool_result_count(messages: list[dict]) -> int:
    return sum(1 for msg in messages if msg.get("role") == "tool")


def _check_no_consecutive_user_roles(messages: list[dict]) -> None:
    prev_role = None
    for msg in messages:
        role = msg.get("role")
        assert not (role == "user" and prev_role == "user"), f"出现连续 user 消息：{messages}"
        prev_role = role


class _SlowInterruptibleStream(httpx.AsyncByteStream):
    """先发出首段文本分片，随后挂起等待被取消或超时释放。"""

    def __init__(self, model: str, started_event: threading.Event, cancelled_event: threading.Event) -> None:
        self._model = model
        self._started_event = started_event
        self._cancelled_event = cancelled_event

    async def __aiter__(self):
        chunk = {"id": "slow-stream-1", "object": "chat.completion.chunk", "created": int(time.time()), "model": self._model}
        first_frame = {
            **chunk,
            "choices": [{"index": 0, "delta": {"role": "assistant", "content": "正在输出旧方案……"}, "finish_reason": None}],
        }
        yield ("data: " + json.dumps(first_frame, ensure_ascii=False) + "\n\n").encode("utf-8")
        self._started_event.set()
        try:
            await asyncio.sleep(15.0)
        except asyncio.CancelledError:
            self._cancelled_event.set()
            raise
        final_frames = [
            {**chunk, "choices": [{"index": 0, "delta": {"content": "旧方案结束"}, "finish_reason": None}]},
            {**chunk, "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
            {**chunk, "choices": [], "usage": {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120}},
        ]
        for frame in final_frames:
            yield ("data: " + json.dumps(frame, ensure_ascii=False) + "\n\n").encode("utf-8")
        yield b"data: [DONE]\n\n"

    async def aclose(self) -> None:
        self._cancelled_event.set()


class _ScenarioRouter:
    """可控异步流式模型路由器，支持多场景同步点、并发统计与请求历史记录。"""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.requests: list[dict] = []
        self.scenario = "idle_chat"
        self.seq = 0
        self.tool_call_started = threading.Event()
        self.allow_tool_step = threading.Event()
        self.slow_stream_started = threading.Event()
        self.slow_stream_cancelled = threading.Event()
        self.slow_stream_served = False
        self.queue_hold_started = threading.Event()
        self.queue_release = threading.Event()
        self.queue_tool_called = False
        self.in_flight = 0
        self.max_in_flight = 0
        self.parallel_delay = 1.0

    def _next_call_id(self, prefix: str) -> str:
        with self.lock:
            self.seq += 1
            return f"{prefix}-{self.seq}"

    async def handle_async(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        model = body["model"]
        messages = body["messages"]
        _check_no_consecutive_user_roles(messages)
        with self.lock:
            self.requests.append({
                "scenario": self.scenario,
                "model": model,
                "reasoning_effort": body.get("reasoning_effort"),
                "messages": messages,
                "user_texts": _flatten_user_texts(messages),
                "tool_results": _tool_result_count(messages),
            })
            mode = self.scenario

        if mode == "idle_chat":
            await asyncio.sleep(0.05)
            user_texts = _flatten_user_texts(messages)
            if any("切到模型 B" in text for text in user_texts):
                return _sse_text_response(
                    model,
                    "已承接首轮上下文并切换至模型 B 完成回复。",
                    thinking="检查历史上下文并按新模型回答。",
                    prompt_tokens=320,
                    completion_tokens=48,
                )
            return _sse_text_response(
                model,
                "首轮自然 Markdown 回复完成，请告诉我下一步需求。",
                thinking="先总结现状并等待用户进一步说明。",
                prompt_tokens=200,
                completion_tokens=40,
            )

        if mode == "steer_between_steps":
            user_texts = _flatten_user_texts(messages)
            if any("改用方案 S" in text for text in user_texts):
                return _sse_text_response(
                    model,
                    "已收到步间引导，立刻按方案 S 输出结果。",
                    prompt_tokens=260,
                    completion_tokens=36,
                )
            self.tool_call_started.set()
            await asyncio.to_thread(self.allow_tool_step.wait, 15.0)
            return _sse_tool_call(model, self._next_call_id("list"), "workspace_list_directory", {})

        if mode == "interrupt_streaming":
            user_texts = _flatten_user_texts(messages)
            if any("改做新方案 X" in text for text in user_texts):
                return _sse_text_response(
                    model,
                    "已中断旧方案并直接完成新方案 X。",
                    prompt_tokens=280,
                    completion_tokens=38,
                )
            with self.lock:
                first_slow = not self.slow_stream_served
                self.slow_stream_served = True
            if first_slow:
                return httpx.Response(
                    200,
                    headers={"Content-Type": "text/event-stream"},
                    stream=_SlowInterruptibleStream(model, self.slow_stream_started, self.slow_stream_cancelled),
                )
            return _sse_text_response(model, "默认完成。", prompt_tokens=150, completion_tokens=20)

        if mode == "queue_lifecycle":
            user_texts = _flatten_user_texts(messages)
            if any("修改后的排队指令 Q1" in text for text in user_texts):
                return _sse_text_response(
                    model,
                    "已原地自动续跑并完成修改后的排队指令 Q1。",
                    prompt_tokens=350,
                    completion_tokens=42,
                )
            if any("紧急纠偏 Q3" in text for text in user_texts):
                return _sse_text_response(
                    model,
                    "已先在步间响应由排队转为引导的 Q3。",
                    prompt_tokens=310,
                    completion_tokens=34,
                )
            with self.lock:
                should_call_tool = not self.queue_tool_called
                self.queue_tool_called = True
            if should_call_tool:
                self.queue_hold_started.set()
                await asyncio.to_thread(self.queue_release.wait, 15.0)
                return _sse_tool_call(model, self._next_call_id("status"), "workspace_status", {})
            return _sse_text_response(model, "本轮基础回复结束。", prompt_tokens=220, completion_tokens=24)

        if mode == "queue_model_switch":
            if model == MODEL_ALPHA:
                return _sse_text_response(
                    model,
                    "已通过收尾续跑切回模型 A 并处理排队消息。",
                    prompt_tokens=300,
                    completion_tokens=32,
                )
            self.queue_hold_started.set()
            await asyncio.to_thread(self.queue_release.wait, 15.0)
            return _sse_text_response(
                model,
                "模型 B 本轮完成，交由新 Run 切换模型 A。",
                prompt_tokens=240,
                completion_tokens=28,
            )

        if mode == "parallel_sessions":
            with self.lock:
                self.in_flight += 1
                self.max_in_flight = max(self.max_in_flight, self.in_flight)
            try:
                await asyncio.sleep(self.parallel_delay)
            finally:
                with self.lock:
                    self.in_flight -= 1
            return _sse_text_response(model, "并发会话执行完成。", prompt_tokens=160, completion_tokens=24)

        return _sse_text_response(model, "默认完成。", prompt_tokens=120, completion_tokens=20)


class _AsyncMockTransport(httpx.AsyncBaseTransport):
    def __init__(self, router: _ScenarioRouter) -> None:
        self._router = router

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        return await self._router.handle_async(request)


def _setup_project(hub) -> RegisteredGitSource:
    repo = hub.directory / "chat-site"
    export(repo, "static-site", "site")
    export(repo, "static-site/delivery")
    start(repo)
    git(repo, "branch", "dev", "main")
    source = _import(hub, repo)
    config = UpsertModelConfigRequest(
        config_id="harness-models",
        display_name="双模型离线测试",
        auth_mode="none",
        base_url="https://offline.invalid/v1",
        default_model_name=MODEL_ALPHA,
        set_as_default=True,
        models=(
            {
                "model_id": MODEL_ALPHA,
                "context_window_tokens": 100_000,
                "max_output_tokens": 8192,
                "pricing": {"basis": "free"},
            },
            {
                "model_id": MODEL_BETA,
                "context_window_tokens": 200_000,
                "max_output_tokens": 16384,
                "pricing": {"basis": "free"},
            },
        ),
    )
    code, saved = ModelConfigApplication(hub.api.normal, hub.api.control).upsert_config(
        hub.actor, config, project_id=PROJECT, idempotency_key="cfg-harness-models",
    )
    assert code == 201, saved.code
    return source.source_ref


def _create_task(hub, source_ref, *, title: str, goal: str, key: str):
    with hub.api.normal.connect() as db:
        rev = db.scalar(select(projects.c.revision).where(projects.c.project_id == PROJECT))
    body = CreateProjectTask(
        title=title,
        goal=goal,
        budget={"amount": "2", "currency": "USD"},
        expected_project_revision=rev,
        source_ref=source_ref,
        resource_policy="project-development",
        human_test="disabled",
    )
    return create_project_task(hub.agents, hub.actor, PROJECT, body, key)


@contextmanager
def _worker(fixture, hub, router: _ScenarioRouter):
    runtime = import_module("services.hub-worker.runtime")
    notifier = PostgresNotificationHub(
        fixture.settings("worker").url.get_secret_value(),
        application_name="cloudhelm_test_worker_notify",
    )
    with engineering(hub) as executor, ExitStack() as stack:
        stack.callback(notifier.close)
        system = create_engine_from_settings(fixture.settings("worker"), purpose="dbos")
        stack.callback(system.dispose)
        executor.registry.storage.observe = lambda: None
        executor._development.registered_readers = lambda binding: ()
        executor.resources._configuration = lambda: (SimpleNamespace(executor_instance_id="harness-check"), None)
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
            notification_hub=notifier,
        )
        turn = partial(application.run_turn, transport=_AsyncMockTransport(router))
        stack.enter_context(patch.object(application, "run_turn", turn))
        stack.enter_context(patch("modules.execution.process_inventory._container_ids", lambda: ()))
        stack.enter_context(patch.multiple(runtime, WORKER_QUEUES=QUEUES, MAINTENANCE_SCHEDULES={}))
        stack.enter_context(patch.object(hub.agents, "engineering_registration", executor.registry.registration))
        stack.enter_context(patch.object(registry, "EngineeringRegistry", return_value=executor.registry))
        stack.callback(DBOS.destroy, destroy_registry=True, workflow_completion_timeout_sec=5)
        stack.callback(router.allow_tool_step.set)
        runtime._start_dbos(tasks_app, system, fixture.baseline.installation_id, executor, agents)
        yield executor


def _wait_session_waiting_input(hub, session_id: str, *, min_version: int = 1, timeout: float = 45.0) -> dict:
    def _check():
        with hub.api.control.connect() as db:
            row = db.execute(select(agent_sessions).where(
                agent_sessions.c.session_id == session_id,
            )).mappings().one_or_none()
            active = db.scalar(select(agent_runs.c.run_id).where(
                agent_runs.c.session_id == session_id,
                agent_runs.c.state.in_(("queued", "running")),
            ).limit(1))
        if row is not None and row["state"] == "waiting_input" and row["version"] >= min_version and active is None:
            return dict(row)
        return None

    return _wait_until(_check, timeout=timeout, label=f"session_{session_id}_waiting_input")


def _wait_primary_session(hub, task_id: str, timeout: float = 45.0) -> str:
    def _check():
        with hub.api.control.connect() as db:
            return db.scalar(select(agent_sessions.c.session_id).where(
                agent_sessions.c.task_id == task_id,
                agent_sessions.c.session_kind == "primary",
                agent_sessions.c.deleted_at.is_(None),
            ).limit(1))

    return _wait_until(_check, timeout=timeout, label=f"primary_session_{task_id}")


def _send_msg(hub, task_id: str, session_id: str, *, content: str, mode: str = "queue",
              interrupt_streaming: bool = False, model_override: SessionModelOverride | None = None, key: str):
    task_view = hub.tasks.query(hub.actor, task_id)
    req = SendSessionMessageRequest(
        **guard(task_view),
        content=content,
        mode=mode,
        interrupt_streaming=interrupt_streaming,
        model_override=model_override,
    )
    return hub.agents.send_message(hub.actor, task_id, session_id, req, idempotency_key=key)


def _verify_idle_chat_and_model_switch(hub, task_id: str, session_id: str, router: _ScenarioRouter) -> dict:
    # 1. 首轮自然回复停在 waiting_input，回写上下文占用与 TPS 指标，并落盘 turns。
    session_row = _wait_session_waiting_input(hub, session_id, min_version=1)
    assert session_row["last_context_tokens"] == 240, session_row
    assert session_row["last_context_window_tokens"] == 100_000, session_row
    assert session_row["last_output_tps"] is not None and float(session_row["last_output_tps"]) > 0, session_row

    with hub.api.control.connect() as db:
        turns = db.execute(select(agent_session_turns.c.kind, agent_session_turns.c.payload_json).where(
            agent_session_turns.c.session_id == session_id,
        ).order_by(agent_session_turns.c.turn_seq.asc())).all()
        metric_chunks = db.execute(select(agent_run_stream_chunks.c.payload_json).where(
            agent_run_stream_chunks.c.kind == "metrics",
        )).scalars().all()
    turn_kinds = [row.kind for row in turns]
    assert "user_message" in turn_kinds and "thinking" in turn_kinds and "assistant_text" in turn_kinds, turn_kinds
    assert any(
        isinstance(c.get("metrics"), dict) and c["metrics"].get("context_tokens") == 240
        for c in metric_chunks
    ), metric_chunks

    # 2. 空闲续聊并在同一会话切换模型与推理强度。
    prev_version = session_row["version"]
    status, res = _send_msg(
        hub, task_id, session_id,
        content="请切到模型 B 并补充总结。",
        mode="queue",
        model_override=SessionModelOverride(model_name=MODEL_BETA, reasoning_effort="high"),
        key="msg-idle-switch-beta",
    )
    assert status == 202 and res.state == "started" and res.run_id is not None, (status, res)
    session_row = _wait_session_waiting_input(hub, session_id, min_version=prev_version + 1)
    assert session_row["last_context_tokens"] == 368, session_row
    assert session_row["last_context_window_tokens"] == 200_000, session_row

    with router.lock:
        beta_reqs = [r for r in router.requests if r["model"] == MODEL_BETA]
    assert beta_reqs, router.requests
    last_beta = beta_reqs[-1]
    assert last_beta["reasoning_effort"] == "high", last_beta
    assert any("请切到模型 B 并补充总结。" in t for t in last_beta["user_texts"]), last_beta["user_texts"]
    assert len(last_beta["messages"]) >= 3, "空闲续聊必须携带原会话历史上下文"
    return session_row


def _verify_steer_between_steps(hub, task_id: str, session_id: str, router: _ScenarioRouter, prev_version: int) -> dict:
    router.scenario = "steer_between_steps"
    router.tool_call_started.clear()
    router.allow_tool_step.clear()
    status, res = _send_msg(hub, task_id, session_id, content="先按默认方案查看目录。", key="msg-steer-base")
    assert status == 202 and res.state == "started", (status, res)
    run_id = res.run_id
    assert router.tool_call_started.wait(timeout=20.0), "未触发步间工具调用前置点"

    # 运行中写入 steer 引导消息，随后放行工具返回。
    st_code, st_res = _send_msg(
        hub, task_id, session_id,
        content="立刻停用旧思路，改用方案 S。",
        mode="steer",
        interrupt_streaming=False,
        key="msg-steer-mid",
    )
    assert st_code == 202 and st_res.state == "queued" and st_res.input_id is not None, (st_code, st_res)
    router.allow_tool_step.set()

    session_row = _wait_session_waiting_input(hub, session_id, min_version=prev_version + 1)
    with hub.api.control.connect() as db:
        inp = db.execute(select(agent_session_inputs).where(
            agent_session_inputs.c.input_id == st_res.input_id,
        )).mappings().one()
        steer_turns = db.execute(select(agent_session_turns.c.kind, agent_session_turns.c.payload_json).where(
            agent_session_turns.c.session_id == session_id,
            agent_session_turns.c.run_id == run_id,
        ).order_by(agent_session_turns.c.turn_seq.asc())).all()
    assert inp["state"] == "injected" and inp["consumed_by_run_id"] == run_id, dict(inp)
    assert any(t.kind == "steer_message" and "改用方案 S" in t.payload_json.get("text", "") for t in steer_turns), steer_turns
    assert any(t.kind == "tool_call" for t in steer_turns), steer_turns
    return session_row


def _verify_interrupt_streaming(hub, task_id: str, session_id: str, router: _ScenarioRouter, prev_version: int) -> dict:
    router.scenario = "interrupt_streaming"
    router.slow_stream_started.clear()
    router.slow_stream_cancelled.clear()
    router.slow_stream_served = False

    status, res = _send_msg(hub, task_id, session_id, content="请开始输出较长的旧方案。", key="msg-interrupt-base")
    assert status == 202 and res.state == "started", (status, res)
    run_id = res.run_id
    assert router.slow_stream_started.wait(timeout=20.0), "慢速流式输出未启动"

    t0 = time.monotonic()
    st_code, st_res = _send_msg(
        hub, task_id, session_id,
        content="立刻停止旧方案，改做新方案 X。",
        mode="steer",
        interrupt_streaming=True,
        key="msg-interrupt-steer",
    )
    assert st_code == 202 and st_res.state == "queued" and st_res.input_id is not None, (st_code, st_res)
    session_row = _wait_session_waiting_input(hub, session_id, min_version=prev_version + 1, timeout=12.0)
    elapsed = time.monotonic() - t0
    assert elapsed < 6.0, f"流式打断未实时生效，耗时 {elapsed:.2f}s"
    assert router.slow_stream_cancelled.is_set(), "旧流式响应未被中止"

    with hub.api.control.connect() as db:
        inp = db.execute(select(agent_session_inputs).where(
            agent_session_inputs.c.input_id == st_res.input_id,
        )).mappings().one()
    assert inp["state"] == "injected" and inp["consumed_by_run_id"] == run_id, dict(inp)

    with router.lock:
        interrupt_reqs = [r for r in router.requests if r["scenario"] == "interrupt_streaming"]
    assert len(interrupt_reqs) >= 2, interrupt_reqs
    assert any("改做新方案 X" in t for t in interrupt_reqs[-1]["user_texts"]), interrupt_reqs[-1]
    assert not any(
        msg.get("role") == "assistant" and "正在输出旧方案" in str(msg.get("content", ""))
        for msg in interrupt_reqs[-1]["messages"]
    ), "残缺旧响应不应残留在重发历史中"
    return session_row


def _verify_queue_edit_delete_promote_and_continue(
    hub, task_id: str, session_id: str, router: _ScenarioRouter, prev_version: int,
) -> dict:
    router.scenario = "queue_lifecycle"
    router.queue_hold_started.clear()
    router.queue_release.clear()
    router.queue_tool_called = False

    status, res = _send_msg(hub, task_id, session_id, content="启动排队测试主回合。", key="msg-queue-base")
    assert status == 202 and res.state == "started", (status, res)
    run_id = res.run_id
    assert router.queue_hold_started.wait(timeout=20.0), "排队测试首轮未到达挂起点"

    # 发送 3 条排队消息：Q1 编辑、Q2 撤回、Q3 原地转为引导（steer）。
    c1, q1 = _send_msg(hub, task_id, session_id, content="草稿 Q1", mode="queue", key="msg-q1")
    c2, q2 = _send_msg(hub, task_id, session_id, content="误发消息 Q2", mode="queue", key="msg-q2")
    c3, q3 = _send_msg(hub, task_id, session_id, content="原本排队的紧急纠偏 Q3", mode="queue", key="msg-q3")
    assert (c1, c2, c3) == (202, 202, 202) and q1.input_id and q2.input_id and q3.input_id

    # 编辑 Q1 内容
    t_view = hub.tasks.query(hub.actor, task_id)
    u1_code, u1_res = hub.agents.update_message(
        hub.actor, task_id, session_id, q1.input_id,
        UpdateSessionMessageRequest(**guard(t_view), content="修改后的排队指令 Q1"),
        idempotency_key="msg-q1-edit",
    )
    assert u1_code == 200 and u1_res.state == "updated" and u1_res.input.content == "修改后的排队指令 Q1"

    # 撤回 Q2
    t_view = hub.tasks.query(hub.actor, task_id)
    d2_code, d2_res = hub.agents.delete_message(
        hub.actor, task_id, session_id, q2.input_id,
        DeleteSessionMessageRequest(**guard(t_view)),
        idempotency_key="msg-q2-del",
    )
    assert d2_code == 200 and d2_res.state == "cancelled"

    # 将 Q3 从 queue 原地转为 steer
    t_view = hub.tasks.query(hub.actor, task_id)
    u3_code, u3_res = hub.agents.update_message(
        hub.actor, task_id, session_id, q3.input_id,
        UpdateSessionMessageRequest(**guard(t_view), mode="steer"),
        idempotency_key="msg-q3-promote",
    )
    assert u3_code == 200 and u3_res.state == "updated" and u3_res.input.mode == "steer"

    # 放行工具调用：应在同一 Run 内先步间注入 Q3，再原地自动续跑 Q1，彻底忽略 Q2。
    router.queue_release.set()
    session_row = _wait_session_waiting_input(hub, session_id, min_version=prev_version + 1)

    with hub.api.control.connect() as db:
        rows = {
            row["input_id"]: dict(row)
            for row in db.execute(select(agent_session_inputs).where(
                agent_session_inputs.c.input_id.in_((q1.input_id, q2.input_id, q3.input_id)),
            )).mappings().all()
        }
    assert rows[q3.input_id]["state"] == "injected" and rows[q3.input_id]["consumed_by_run_id"] == run_id, rows[q3.input_id]
    assert rows[q1.input_id]["state"] == "consumed" and rows[q1.input_id]["consumed_by_run_id"] == run_id, rows[q1.input_id]
    assert rows[q2.input_id]["state"] == "cancelled" and rows[q2.input_id]["consumed_by_run_id"] is None, rows[q2.input_id]

    with router.lock:
        q_reqs = [r for r in router.requests if r["scenario"] == "queue_lifecycle"]
    all_texts = [t for req in q_reqs for t in req["user_texts"]]
    assert any("紧急纠偏 Q3" in t for t in all_texts), all_texts
    assert any("修改后的排队指令 Q1" in t for t in all_texts), all_texts
    assert not any("草稿 Q1" in t or "误发消息 Q2" in t for t in all_texts), all_texts
    return session_row


def _verify_queue_model_switch_continuation(
    hub, task_id: str, session_id: str, router: _ScenarioRouter, prev_version: int,
) -> dict:
    router.scenario = "queue_model_switch"
    router.queue_hold_started.clear()
    router.queue_release.clear()

    status, res = _send_msg(hub, task_id, session_id, content="先用当前模型 B 跑完本轮。", key="msg-switch-q-base")
    assert status == 202 and res.state == "started", (status, res)
    first_run_id = res.run_id
    assert router.queue_hold_started.wait(timeout=20.0), "切模型排队测试未到达挂起点"

    q_code, q_res = _send_msg(
        hub, task_id, session_id,
        content="下一轮切回模型 A 复核。",
        mode="queue",
        model_override=SessionModelOverride(model_name=MODEL_ALPHA),
        key="msg-switch-q-alpha",
    )
    assert q_code == 202 and q_res.state == "queued" and q_res.input_id is not None, (q_code, q_res)
    router.queue_release.set()

    # 需要经历两次 Run 提交：原 Run (model-beta) 结束 + 收尾兜底新 Run (model-alpha) 结束。
    session_row = _wait_session_waiting_input(hub, session_id, min_version=prev_version + 2)
    with hub.api.control.connect() as db:
        inp = db.execute(select(agent_session_inputs).where(
            agent_session_inputs.c.input_id == q_res.input_id,
        )).mappings().one()
    assert inp["state"] == "consumed" and inp["consumed_by_run_id"] not in {None, first_run_id}, dict(inp)
    assert session_row["last_context_window_tokens"] == 100_000, session_row
    return session_row


def _verify_parallel_models_concurrency(hub, source_ref, router: _ScenarioRouter) -> None:
    router.scenario = "parallel_sessions"
    router.in_flight = 0
    router.max_in_flight = 0
    router.parallel_delay = 1.0

    # 先把 3 个任务建好并跑完首次空闲初始化，确保各自工作区物化完毕，再同时发 3 路并发续聊精确测模型并发耗时。
    sessions: list[tuple[str, str, int]] = []
    router.scenario = "idle_chat"
    for idx in range(3):
        created = _create_task(hub, source_ref, title=f"并发任务 {idx}", goal=f"执行并发任务 {idx}", key=f"parallel-task-{idx}")
        tid = created.task.task_id
        sid = _wait_primary_session(hub, tid)
        srow = _wait_session_waiting_input(hub, sid, min_version=1)
        sessions.append((tid, sid, srow["version"]))

    router.scenario = "parallel_sessions"
    t0 = time.monotonic()
    for idx, (tid, sid, _ver) in enumerate(sessions):
        code, res = _send_msg(hub, tid, sid, content=f"并发执行第 {idx} 路推理。", key=f"parallel-go-{idx}")
        assert code == 202 and res.state == "started", (code, res)
    for tid, sid, prev_ver in sessions:
        _wait_session_waiting_input(hub, sid, min_version=prev_ver + 1, timeout=20.0)
    elapsed = time.monotonic() - t0

    assert router.max_in_flight >= 3, f"models 队列未真正并发，峰值仅 {router.max_in_flight}"
    assert elapsed < 2.6, f"3 路各 1.0s 并发执行耗时过长：{elapsed:.2f}s（疑似退化为串行）"


def main() -> int:
    prev_env = os.environ.get("CLOUDHELM_WORKER_MODEL_CONCURRENCY")
    os.environ["CLOUDHELM_WORKER_MODEL_CONCURRENCY"] = "4"
    try:
        with isolated_hub() as (fixture, session_id), services(fixture, session_id) as hub:
            source_ref = _setup_project(hub)
            router = _ScenarioRouter()
            with _worker(fixture, hub, router):
                created = _create_task(hub, source_ref, title="连续会话主任务", goal="测试连续对话与运行中插话", key="main-chat-task")
                task_id = created.task.task_id
                primary_session_id = _wait_primary_session(hub, task_id)

                row = _verify_idle_chat_and_model_switch(hub, task_id, primary_session_id, router)
                row = _verify_steer_between_steps(hub, task_id, primary_session_id, router, row["version"])
                row = _verify_interrupt_streaming(hub, task_id, primary_session_id, router, row["version"])
                row = _verify_queue_edit_delete_promote_and_continue(hub, task_id, primary_session_id, router, row["version"])
                _verify_queue_model_switch_continuation(hub, task_id, primary_session_id, router, row["version"])
                _verify_parallel_models_concurrency(hub, source_ref, router)

        print(json.dumps({
            "status": "passed",
            "scenarios": [
                "idle_chat_and_model_switch",
                "steer_between_steps",
                "interrupt_streaming",
                "queue_edit_delete_promote_and_auto_continue",
                "queue_model_switch_continuation",
                "parallel_models_concurrency",
            ],
            "max_in_flight": router.max_in_flight,
        }, ensure_ascii=False))
        return 0
    finally:
        if prev_env is None:
            os.environ.pop("CLOUDHELM_WORKER_MODEL_CONCURRENCY", None)
        else:
            os.environ["CLOUDHELM_WORKER_MODEL_CONCURRENCY"] = prev_env


if __name__ == "__main__":
    raise SystemExit(main())
