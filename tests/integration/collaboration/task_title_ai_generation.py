"""验证首次发送消息后由 AI 并发生成任务标题、三协议流式解析、防覆盖保护与异常降级。"""

from __future__ import annotations

import asyncio
from contextlib import ExitStack, contextmanager
from datetime import UTC, datetime
from functools import partial
import importlib
import json
import threading
from types import SimpleNamespace
from unittest.mock import patch

from dbos import DBOS
from fastapi.testclient import TestClient
import httpx
from pydantic import SecretStr
from sqlalchemy import select

from database.connection import create_engine_from_settings
from database.notifications import PostgresNotificationHub
from modules.agent_runtime import application
from modules.agent_runtime.model_config_application import ModelConfigApplication
from modules.agent_runtime.tables import agent_runs, agent_sessions
from modules.agent_runtime.task_title_generator import (
    clean_ai_generated_title,
    generate_task_title_via_ai,
)
from modules.collaboration.application import TaskApplication
from modules.delivery.deployment_application import DeliveryApplication
from modules.execution import engineering_registry as registry
from modules.orchestration.deployment_adoption import create_project_task
from modules.projects.tables import projects
from modules.sync.application import SyncApplication
from modules.sync.dispatch import public_stream_id, stream_head
from modules.sync.tables import dispatch_events, event_log
from modules.tasks.tables import task_declarations, tasks
from packages.contracts.agent.model_configs import ModelRequestOptions, UpsertModelConfigRequest
from packages.contracts.agent.sessions import SendSessionMessageRequest
from packages.contracts.tasks.requests import CreateProjectTask, derive_task_title_from_goal
from packages.contracts.workspaces.git import RegisteredGitSource
from tests.fixtures.agent_mock import QUEUES, _sse_text_response, _wait_until
from tests.fixtures.hub import guard, isolated_hub, services
from tests.fixtures.samples.__main__ import export, git, start
from tests.fixtures.workspace import engineering
from tests.integration.delivery.deployment_requirements import _import
from tests.integration.queries._support import API_SCHEMA, build_queries_app

AUTH_MOD = importlib.import_module("services.hub-api.auth")
PROJECT = "handbook"
MODEL_ID = "title-gen-model"


def _sse_response(events: list[dict | str]) -> httpx.Response:
    chunks: list[str] = []
    for item in events:
        if isinstance(item, str):
            chunks.append(f"data: {item}\n\n")
        else:
            chunks.append("data: " + json.dumps(item, ensure_ascii=False) + "\n\n")
    return httpx.Response(
        200,
        headers={"Content-Type": "text/event-stream"},
        content="".join(chunks).encode("utf-8"),
    )


class _ChunkedByteStream(httpx.AsyncByteStream):
    """按固定小字节块切分，测试跨 chunk UTF-8 多字节字符与增量 SSE 解析。"""

    def __init__(self, payload: bytes, chunk_size: int = 7) -> None:
        self._payload = payload
        self._chunk_size = chunk_size

    async def __aiter__(self):
        for offset in range(0, len(self._payload), self._chunk_size):
            yield self._payload[offset : offset + self._chunk_size]


def _check_clean_title_rules() -> dict[str, object]:
    """验证标题清洗：<think> 剥离、多行、前缀、成对包裹符、句号与 160 字符截断。"""
    assert clean_ai_generated_title(
        "<think>先分析需求\n再提炼重点</think>\n标题：「修复任务列表分页越界问题。」\n第二行说明"
    ) == "修复任务列表分页越界问题"
    assert clean_ai_generated_title(
        "<THINK>大写思考段</THINK>\r\n\r\n  ### 1. **Title: `Optimize SQL query.` **"
    ) == "Optimize SQL query"
    assert clean_ai_generated_title("<think>未闭合的思考内容，被 max_tokens 截断") is None
    assert clean_ai_generated_title("实现增量同步流推送<think>后面突然进入思考未闭合") == "实现增量同步流推送"
    assert clean_ai_generated_title("思考文本无开标签</think>\n任务标题：《重构权限校验链路》") == "重构权限校验链路"
    assert clean_ai_generated_title("```\n标题：\n- [x]   新增   Webhook   重试队列。\n```") == "新增 Webhook 重试队列"
    assert clean_ai_generated_title('标题: ""') is None
    assert clean_ai_generated_title("   \r\n\t  ") is None
    assert clean_ai_generated_title("「前端」与「后端」联调方案") == "「前端」与「后端」联调方案"
    assert clean_ai_generated_title("『支持 Anthropic 协议』") == "支持 Anthropic 协议"
    assert clean_ai_generated_title("【部署前检查】") == "部署前检查"
    assert clean_ai_generated_title("“夜间主题样式优化。”") == "夜间主题样式优化"

    long_raw = "优化任务执行链路与缓存策略，" + ("补齐端到端验证与异常恢复逻辑，" * 20)
    truncated = clean_ai_generated_title(long_raw)
    assert truncated is not None and len(truncated) <= 160 and truncated.endswith("…"), truncated

    long_no_punct = "甲" * 200
    truncated_plain = clean_ai_generated_title(long_no_punct)
    assert truncated_plain is not None and len(truncated_plain) == 160 and truncated_plain.endswith("…")

    return {"clean_rules_verified": True, "truncated_len": len(truncated)}


async def _check_three_protocols_and_fallback_async() -> dict[str, object]:
    """验证三协议流式 SSE 解析、脱敏截断、URL 安全拦截与错误降级。"""
    captured: list[dict[str, object]] = []

    def _record(request: httpx.Request) -> dict[str, object]:
        body = json.loads(request.content.decode("utf-8"))
        item = {
            "url": str(request.url),
            "headers": {k.lower(): v for k, v in request.headers.items()},
            "body": body,
        }
        captured.append(item)
        return item

    # 1. openai_chat_completions：分片流 + reasoning_content 忽略 + 跨分片 UTF-8 + <think>
    async def _chat_handler(request: httpx.Request) -> httpx.Response:
        _record(request)
        frames = [
            {"choices": [{"delta": {"reasoning_content": "先想一下不要输出这个"}}]},
            {"choices": [{"delta": {"content": "<think>隐式思考"}}]},
            {"choices": [{"delta": {"content": "</think>\n「优化首页加载"}}]},
            {"choices": [{"delta": {"content": "速度。」"}}]},
            "[DONE]",
        ]
        raw = "".join(
            f"data: {f}\n\n" if isinstance(f, str) else "data: " + json.dumps(f, ensure_ascii=False) + "\n\n"
            for f in frames
        ).encode("utf-8")
        return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, stream=_ChunkedByteStream(raw, 5))

    chat_title = await generate_task_title_via_ai(
        model_name="gpt-test",
        base_url="https://mock.example/v1",
        api_key=SecretStr("sk-secret-chat-key"),
        auth_mode="secret_store",
        api_protocol="openai_chat_completions",
        request_options=ModelRequestOptions(reasoning_effort="high", extra_headers={"X-Trace": "chat-1"}),
        goal="帮我排查首页首屏渲染慢的问题，携带无效演示令牌 sk-1234567890abcdef123456 " + ("详" * 2400),
        transport=httpx.MockTransport(_chat_handler),
    )
    assert chat_title == "优化首页加载速度", chat_title
    req_chat = captured[-1]
    assert req_chat["url"] == "https://mock.example/v1/chat/completions"
    assert req_chat["headers"]["authorization"] == "Bearer sk-secret-chat-key"
    assert req_chat["headers"]["x-trace"] == "chat-1"
    assert req_chat["body"]["stream"] is True
    assert "reasoning_effort" not in req_chat["body"]
    user_msg = req_chat["body"]["messages"][-1]["content"]
    assert "sk-1234567890abcdef123456" not in user_msg
    assert len(user_msg) <= 2000

    # 2a. openai_responses：output_text.delta
    async def _resp_delta_handler(request: httpx.Request) -> httpx.Response:
        _record(request)
        return _sse_response([
            {"type": "response.output_text.delta", "delta": "新增"},
            {"type": "response.output_text.delta", "delta": "任务标题自动生成"},
            {"type": "response.completed", "response": {"output_text": "新增任务标题自动生成"}},
        ])

    resp_delta_title = await generate_task_title_via_ai(
        model_name="o-resp",
        base_url="https://mock.example/v1",
        api_key=SecretStr("sk-resp-key"),
        auth_mode="secret_store",
        api_protocol="openai_responses",
        request_options=ModelRequestOptions(send_openai_store=False, reasoning_effort="high"),
        goal="支持首次发消息自动生成标题",
        transport=httpx.MockTransport(_resp_delta_handler),
    )
    assert resp_delta_title == "新增任务标题自动生成", resp_delta_title
    req_resp = captured[-1]
    assert req_resp["url"] == "https://mock.example/v1/responses"
    assert req_resp["headers"]["authorization"] == "Bearer sk-resp-key"
    assert req_resp["body"]["stream"] is True
    assert req_resp["body"]["store"] is False
    assert "reasoning" not in req_resp["body"]

    # 2b. openai_responses：仅 output_text.done
    resp_done_title = await generate_task_title_via_ai(
        model_name="o-resp",
        base_url="https://mock.example/v1",
        api_key=None,
        auth_mode="none",
        api_protocol="openai_responses",
        request_options=None,
        goal="修复同步游标越界",
        transport=httpx.MockTransport(lambda _r: _sse_response([
            {"type": "response.output_text.done", "text": "《修复同步游标越界》"},
        ])),
    )
    assert resp_done_title == "修复同步游标越界", resp_done_title

    # 2c. openai_responses：仅 response.completed 内嵌 output
    resp_comp_title = await generate_task_title_via_ai(
        model_name="o-resp",
        base_url="https://mock.example/v1",
        api_key=None,
        auth_mode="none",
        api_protocol="openai_responses",
        request_options=None,
        goal="补齐数据库备份演练",
        transport=httpx.MockTransport(lambda _r: _sse_response([
            {
                "type": "response.completed",
                "response": {
                    "output": [
                        {
                            "type": "message",
                            "content": [{"type": "output_text", "text": "标题：补齐数据库备份演练。"}],
                        }
                    ]
                },
            }
        ])),
    )
    assert resp_comp_title == "补齐数据库备份演练", resp_comp_title

    # 3. anthropic_messages：忽略 thinking_delta，提取 text_delta
    async def _anthropic_handler(request: httpx.Request) -> httpx.Response:
        _record(request)
        return _sse_response([
            {"type": "message_start", "message": {"id": "msg_1", "model": "claude-test"}},
            {"type": "content_block_delta", "index": 0, "delta": {"type": "thinking_delta", "thinking": "内部思考"}},
            {"type": "content_block_delta", "index": 1, "delta": {"type": "text_delta", "text": "实现多协议"}},
            {"type": "content_block_delta", "index": 1, "delta": {"type": "text_delta", "text": "流式解析"}},
            {"type": "message_stop"},
        ])

    anth_title = await generate_task_title_via_ai(
        model_name="claude-test",
        base_url="https://mock.example",
        api_key=SecretStr("sk-ant-key"),
        auth_mode="secret_store",
        api_protocol="anthropic_messages",
        request_options=ModelRequestOptions(extra_headers={"X-Custom": "anth-1"}),
        goal="支持三种大模型流式协议",
        transport=httpx.MockTransport(_anthropic_handler),
    )
    assert anth_title == "实现多协议流式解析", anth_title
    req_anth = captured[-1]
    assert req_anth["url"] == "https://mock.example/v1/messages"
    assert req_anth["headers"]["x-api-key"] == "sk-ant-key"
    assert req_anth["headers"]["anthropic-version"] == "2023-06-01"
    assert req_anth["headers"]["x-custom"] == "anth-1"
    assert req_anth["body"]["stream"] is True

    # 4. 安全拦截与容错降级
    for reserved_url in ("https://offline.invalid/v1", "https://api.example/v1", "https://stub.test/v1"):
        res = await generate_task_title_via_ai(
            model_name="m",
            base_url=reserved_url,
            api_key=None,
            auth_mode="none",
            api_protocol="openai_chat_completions",
            request_options=None,
            goal="测试保留域名不触发外网 DNS",
            transport=None,
        )
        assert res is None

    private_blocked = await generate_task_title_via_ai(
        model_name="m",
        base_url="http://127.0.0.1:18080/v1",
        api_key=None,
        auth_mode="none",
        api_protocol="openai_chat_completions",
        request_options=None,
        goal="私网禁止时直接返回 None",
        transport=httpx.MockTransport(_chat_handler),
        allow_private_endpoints=False,
    )
    assert private_blocked is None

    http_500 = await generate_task_title_via_ai(
        model_name="m",
        base_url="https://mock.example/v1",
        api_key=None,
        auth_mode="none",
        api_protocol="openai_chat_completions",
        request_options=None,
        goal="模拟 500",
        transport=httpx.MockTransport(lambda _r: httpx.Response(500, text="internal error")),
    )
    assert http_500 is None

    def _raise_timeout(_r: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timeout")

    timed_out = await generate_task_title_via_ai(
        model_name="m",
        base_url="https://mock.example/v1",
        api_key=None,
        auth_mode="none",
        api_protocol="openai_chat_completions",
        request_options=None,
        goal="模拟超时",
        transport=httpx.MockTransport(_raise_timeout),
    )
    assert timed_out is None

    def _raise_connect(_r: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connect failed")

    conn_err = await generate_task_title_via_ai(
        model_name="m",
        base_url="https://mock.example/v1",
        api_key=None,
        auth_mode="none",
        api_protocol="openai_chat_completions",
        request_options=None,
        goal="模拟网络异常",
        transport=httpx.MockTransport(_raise_connect),
    )
    assert conn_err is None

    # 64 KiB 读取上限测试：前面大量注释行后跟有效事件，超出 64 KiB 后应安全停止
    huge_payload = (b": keepalive\n" * 6000) + (
        b'data: {"choices":[{"delta":{"content":"\xe8\xb6\x85\xe9\x99\x90\xe5\x90\x8e\xe4\xb8\x8d\xe5\xba\x94\xe8\xaf\xbb\xe5\x88\xb0"}}]}\n\n'
    )
    over_limit = await generate_task_title_via_ai(
        model_name="m",
        base_url="https://mock.example/v1",
        api_key=None,
        auth_mode="none",
        api_protocol="openai_chat_completions",
        request_options=None,
        goal="模拟超 64 KiB 响应",
        transport=httpx.MockTransport(
            lambda _r: httpx.Response(200, headers={"Content-Type": "text/event-stream"}, content=huge_payload)
        ),
    )
    assert over_limit is None

    return {
        "chat_completions_title": chat_title,
        "responses_delta_title": resp_delta_title,
        "responses_done_title": resp_done_title,
        "responses_completed_title": resp_comp_title,
        "anthropic_title": anth_title,
        "fallbacks_verified": True,
    }


class _TitleTransportController(httpx.AsyncBaseTransport):
    """可控的标题生成异步 Mock Transport，支持成功、阻塞等待人工改名、500 与空响应场景。"""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.calls: list[dict[str, object]] = []
        self.mode = "ok"
        self.title_text = "AI 生成的优化任务标题"
        self.request_arrived = threading.Event()
        self.release_response = threading.Event()
        self.release_response.set()

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        with self.lock:
            self.calls.append({"url": str(request.url), "body": body})
            mode = self.mode
            title_text = self.title_text
        self.request_arrived.set()
        if not self.release_response.is_set():
            await asyncio.to_thread(self.release_response.wait, 15.0)
        if mode == "error_500":
            return httpx.Response(500, text="upstream failed")
        if mode == "empty_think":
            return _sse_response([
                {"choices": [{"delta": {"content": "<think>未闭合思考被截断"}}]},
                "[DONE]",
            ])
        return _sse_response([
            {"choices": [{"delta": {"reasoning_content": "草稿思考"}}]},
            {"choices": [{"delta": {"content": f"「{title_text}。」"}}]},
            "[DONE]",
        ])


class _MainTurnTransport(httpx.AsyncBaseTransport):
    """主会话模型 Mock Transport：允许配置短延迟以确保与并发标题请求重叠。"""

    def __init__(self) -> None:
        self.delay_seconds = 0.08
        self.hold_event: threading.Event | None = None

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        if self.hold_event is not None:
            await asyncio.to_thread(self.hold_event.wait, 15.0)
        elif self.delay_seconds > 0:
            await asyncio.sleep(self.delay_seconds)
        return _sse_text_response(
            body["model"],
            "首轮主会话回复已完成，等待下一步指令。",
            prompt_tokens=180,
            completion_tokens=28,
        )


def _setup_project(hub) -> RegisteredGitSource:
    repo = hub.directory / "title-site"
    export(repo, "static-site", "site")
    export(repo, "static-site/delivery")
    start(repo)
    git(repo, "branch", "dev", "main")
    source = _import(hub, repo)
    config = UpsertModelConfigRequest(
        config_id="title-ai-cfg",
        display_name="AI 标题离线测试配置",
        api_protocol="openai_chat_completions",
        auth_mode="none",
        base_url="https://offline.invalid/v1",
        default_model_name=MODEL_ID,
        set_as_default=True,
        models=(
            {
                "model_id": MODEL_ID,
                "context_window_tokens": 100_000,
                "max_output_tokens": 8192,
                "pricing": {"basis": "free"},
            },
        ),
    )
    code, saved = ModelConfigApplication(hub.api.normal, hub.api.control).upsert_config(
        hub.actor, config, project_id=PROJECT, idempotency_key="cfg-title-ai",
    )
    assert code == 201, saved.code
    return source.source_ref


def _build_client(hub) -> TestClient:
    delivery_app = DeliveryApplication(
        hub.api.normal, hub.api.control, enqueue_deployment=lambda *_a, **_k: None, autopilot_client=hub.client,
    )
    app = build_queries_app(hub, delivery_app=delivery_app, sync_epoch="task-title-ai-epoch")
    app.dependency_overrides[AUTH_MOD.normal_actor] = lambda: hub.actor
    app.dependency_overrides[AUTH_MOD.control_actor] = lambda: hub.actor
    return TestClient(app, headers={"X-CloudHelm-Api-Schema": API_SCHEMA})


def _create_task_without_title(hub, source_ref, *, goal: str, key: str):
    with hub.api.normal.connect() as db:
        rev = db.scalar(select(projects.c.revision).where(projects.c.project_id == PROJECT))
    body = CreateProjectTask(
        goal=goal,
        budget={"amount": "2", "currency": "USD"},
        expected_project_revision=rev,
        source_ref=source_ref,
        resource_policy="project-development",
        human_test="disabled",
    )
    return create_project_task(hub.agents, hub.actor, PROJECT, body, key)


@contextmanager
def _worker(fixture, hub, main_transport: _MainTurnTransport, title_transport: _TitleTransportController):
    runtime = importlib.import_module("services.hub-worker.runtime")
    notifier = PostgresNotificationHub(
        fixture.settings("worker").url.get_secret_value(),
        application_name="cloudhelm_test_title_ai_notify",
    )
    with engineering(hub) as executor, ExitStack() as stack:
        stack.callback(notifier.close)
        system = create_engine_from_settings(fixture.settings("worker"), purpose="dbos")
        stack.callback(system.dispose)
        executor.registry.storage.observe = lambda: None
        executor._development.registered_readers = lambda binding: ()
        executor.resources._configuration = lambda: (SimpleNamespace(executor_instance_id="title-ai-check"), None)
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
            title_transport=title_transport,
        )
        turn = partial(application.run_turn, transport=main_transport)
        stack.enter_context(patch.object(application, "run_turn", turn))
        stack.enter_context(patch("modules.execution.process_inventory._container_ids", lambda: ()))
        stack.enter_context(patch.multiple(runtime, WORKER_QUEUES=QUEUES, MAINTENANCE_SCHEDULES={}))
        stack.enter_context(patch.object(hub.agents, "engineering_registration", executor.registry.registration))
        stack.enter_context(patch.object(registry, "EngineeringRegistry", return_value=executor.registry))
        stack.callback(DBOS.destroy, destroy_registry=True, workflow_completion_timeout_sec=5)
        stack.callback(title_transport.release_response.set)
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


def _check_e2e_integration() -> dict[str, object]:
    """在真实 PostgreSQL 与 DBOS Worker 上验证自动生成、同步事件、防覆盖保护与失败降级。"""
    main_transport = _MainTurnTransport()
    title_transport = _TitleTransportController()

    with isolated_hub() as (fixture, session_id), services(fixture, session_id) as hub:
        source_ref = _setup_project(hub)
        client = _build_client(hub)
        sync_app = SyncApplication(hub.api.normal, "task-title-ai-epoch")
        try:
            with _worker(fixture, hub, main_transport, title_transport):
                # ---- 场景 1：首次运行由 AI 自动生成标题 + 同步事件 + declaration 不可变 + version 不抬高 ----
                goal_1 = (
                    "请帮我全面排查并优化项目任务列表分页查询性能，避免在大数据量翻页时出现重复或漏项问题。"
                )
                expected_fallback_1 = derive_task_title_from_goal(goal_1)
                title_transport.mode = "ok"
                title_transport.title_text = "优化任务列表分页查询"
                title_transport.request_arrived.clear()
                title_transport.release_response.clear()

                created_1 = _create_task_without_title(hub, source_ref, goal=goal_1, key="ai-title-happy-1")
                tid_1 = created_1.task.task_id
                with hub.api.control.connect() as db:
                    decl_before_1 = db.execute(
                        select(task_declarations.c.declaration_json, task_declarations.c.declaration_digest)
                        .select_from(tasks.join(
                            task_declarations, task_declarations.c.declaration_id == tasks.c.declaration_id,
                        ))
                        .where(tasks.c.task_id == tid_1)
                    ).mappings().one()

                assert title_transport.request_arrived.wait(timeout=35.0), "首次主会话未并发触发 AI 标题生成请求"
                with hub.api.control.connect() as db:
                    row_before_ai_save = db.execute(
                        select(tasks.c.display_title, tasks.c.version).where(tasks.c.task_id == tid_1)
                    ).mappings().one()
                assert row_before_ai_save["display_title"] is None
                version_before_ai_save = int(row_before_ai_save["version"])

                title_transport.release_response.set()
                sid_1 = _wait_primary_session(hub, tid_1)
                session_row_1 = _wait_session_waiting_input(hub, sid_1, min_version=1)

                with hub.api.control.connect() as db:
                    row_after_1 = db.execute(select(tasks).where(tasks.c.task_id == tid_1)).mappings().one()
                    decl_after_1 = db.execute(
                        select(task_declarations.c.declaration_json, task_declarations.c.declaration_digest)
                        .where(task_declarations.c.declaration_id == row_after_1["declaration_id"])
                    ).mappings().one()

                assert row_after_1["display_title"] == "优化任务列表分页查询", dict(row_after_1)
                assert int(row_after_1["version"]) == version_before_ai_save, (
                    version_before_ai_save, row_after_1["version"],
                )
                assert decl_after_1["declaration_json"] == decl_before_1["declaration_json"]
                assert decl_after_1["declaration_digest"] == decl_before_1["declaration_digest"]

                view_1 = client.get(f"/api/tasks/{tid_1}").json()
                assert view_1["title"] == "优化任务列表分页查询", view_1
                assert view_1["declaration"]["title"] == expected_fallback_1, view_1

                listed_1 = client.get(f"/api/projects/{PROJECT}/tasks", params={"limit": 20}).json()["items"]
                summary_1 = next(item for item in listed_1 if item["task_id"] == tid_1)
                assert summary_1["title"] == "优化任务列表分页查询", summary_1

                # 验证同步事件写入 sync_dispatch_events 且影响 tasks 域
                sync_app.drain_project(PROJECT)
                with hub.api.control.connect() as db:
                    dispatched_rows = db.execute(
                        select(
                            dispatch_events.c.cursor,
                            event_log.c.event_id,
                            event_log.c.aggregate_kind,
                            event_log.c.aggregate_id,
                            event_log.c.event_type,
                            event_log.c.payload,
                        )
                        .select_from(dispatch_events.join(event_log, dispatch_events.c.event_id == event_log.c.event_id))
                        .where(
                            dispatch_events.c.project_id == PROJECT,
                            event_log.c.aggregate_id == tid_1,
                            event_log.c.event_type == "task.title_generated",
                        )
                    ).mappings().all()
                assert len(dispatched_rows) == 1, dispatched_rows
                ev_row = dispatched_rows[0]
                assert ev_row["aggregate_kind"] == "task"
                assert ev_row["payload"] == {"task_id": tid_1, "title": "优化任务列表分页查询"}
                with hub.api.control.connect() as db:
                    head = stream_head(db, PROJECT, lock=False)
                    stream_id = public_stream_id(head, "task-title-ai-epoch")
                batch = sync_app.poll(
                    hub.actor,
                    PROJECT,
                    stream_id=stream_id,
                    after=int(ev_row["cursor"]) - 1,
                    permission_revision=_current_permission_revision(hub, PROJECT),
                )
                matched_sync = [e for e in batch.events if e.event_type == "task.title_generated" and e.aggregate_id == tid_1]
                assert len(matched_sync) == 1 and "tasks" in matched_sync[0].affected_domains, matched_sync

                # 第二轮续聊不应再次触发标题生成
                calls_before_followup = len(title_transport.calls)
                task_view_1 = hub.tasks.query(hub.actor, tid_1)
                st_code, st_res = hub.agents.send_message(
                    hub.actor,
                    tid_1,
                    sid_1,
                    SendSessionMessageRequest(**guard(task_view_1), content="补充说明：保留兼容旧游标报错。", mode="queue"),
                    idempotency_key="ai-title-followup-1",
                )
                assert st_code == 202 and st_res.state == "started"
                _wait_session_waiting_input(hub, sid_1, min_version=session_row_1["version"] + 1)
                assert len(title_transport.calls) == calls_before_followup

                # ---- 场景 2：用户在 AI 写库前手动 PATCH 改名，AI 绝不覆盖 ----
                goal_2 = "实现一个带审核流的工单导出模块，支持按项目和时间范围过滤。"
                title_transport.mode = "ok"
                title_transport.title_text = "AI 迟到生成的标题"
                title_transport.request_arrived.clear()
                title_transport.release_response.clear()
                hold_main = threading.Event()
                main_transport.hold_event = hold_main

                created_2 = _create_task_without_title(hub, source_ref, goal=goal_2, key="ai-title-race-2")
                tid_2 = created_2.task.task_id
                assert title_transport.request_arrived.wait(timeout=35.0), "防覆盖测试未触发标题请求"

                # 用户抢先通过 PATCH /api/tasks/{task_id} 手动改名
                v2_before = client.get(f"/api/tasks/{tid_2}").json()
                patch_resp = client.patch(
                    f"/api/tasks/{tid_2}",
                    headers={"Idempotency-Key": "manual-rename-before-ai"},
                    json={"expected_version": v2_before["version"], "title": "用户手动定制标题"},
                )
                assert patch_resp.status_code == 200, (patch_resp.status_code, patch_resp.text)

                # 放行 AI 标题生成与主会话
                title_transport.release_response.set()
                hold_main.set()
                main_transport.hold_event = None
                sid_2 = _wait_primary_session(hub, tid_2)
                _wait_session_waiting_input(hub, sid_2, min_version=1)

                view_2 = client.get(f"/api/tasks/{tid_2}").json()
                assert view_2["title"] == "用户手动定制标题", view_2
                listed_2 = client.get(f"/api/projects/{PROJECT}/tasks", params={"limit": 20}).json()["items"]
                summary_2 = next(item for item in listed_2 if item["task_id"] == tid_2)
                assert summary_2["title"] == "用户手动定制标题", summary_2
                with hub.api.control.connect() as db:
                    ai_ev_2 = db.scalar(
                        select(event_log.c.event_id).where(
                            event_log.c.aggregate_id == tid_2,
                            event_log.c.event_type == "task.title_generated",
                        )
                    )
                assert ai_ev_2 is None, "手动改名后不应生成 task.title_generated 事件"

                # ---- 场景 3a：模型返回 500 时降级保留占位标题，主会话正常完成 ----
                goal_3 = "修复夜间模式下侧边栏滚动条颜色对比度过低的问题，并核对高缩放比表现。"
                expected_fallback_3 = derive_task_title_from_goal(goal_3)
                title_transport.mode = "error_500"
                title_transport.request_arrived.clear()
                title_transport.release_response.set()

                created_3 = _create_task_without_title(hub, source_ref, goal=goal_3, key="ai-title-500-3")
                tid_3 = created_3.task.task_id
                sid_3 = _wait_primary_session(hub, tid_3)
                _wait_session_waiting_input(hub, sid_3, min_version=1)
                assert title_transport.request_arrived.is_set()

                with hub.api.control.connect() as db:
                    display_3 = db.scalar(select(tasks.c.display_title).where(tasks.c.task_id == tid_3))
                assert display_3 is None
                view_3 = client.get(f"/api/tasks/{tid_3}").json()
                assert view_3["title"] == expected_fallback_3, view_3

                # ---- 场景 3b：模型仅返回未闭合思考空文本时降级保留占位标题 ----
                goal_4 = "为部署回滚链路增加幂等键校验与超时日志说明。"
                expected_fallback_4 = derive_task_title_from_goal(goal_4)
                title_transport.mode = "empty_think"
                title_transport.request_arrived.clear()
                title_transport.release_response.set()

                created_4 = _create_task_without_title(hub, source_ref, goal=goal_4, key="ai-title-empty-4")
                tid_4 = created_4.task.task_id
                sid_4 = _wait_primary_session(hub, tid_4)
                _wait_session_waiting_input(hub, sid_4, min_version=1)
                assert title_transport.request_arrived.is_set()

                with hub.api.control.connect() as db:
                    display_4 = db.scalar(select(tasks.c.display_title).where(tasks.c.task_id == tid_4))
                assert display_4 is None
                view_4 = client.get(f"/api/tasks/{tid_4}").json()
                assert view_4["title"] == expected_fallback_4, view_4

                return {
                    "ai_generated_title": view_1["title"],
                    "version_unchanged": True,
                    "declaration_immutable": True,
                    "sync_tasks_domain_dispatched": True,
                    "followup_did_not_regenerate": True,
                    "manual_rename_protected": view_2["title"],
                    "fallback_on_500_title": view_3["title"],
                    "fallback_on_empty_title": view_4["title"],
                }
        finally:
            client.close()


def _current_permission_revision(hub, project_id: str) -> int:
    from modules.identity.tables import project_policies

    with hub.api.control.connect() as db:
        return int(
            db.scalar(
                select(project_policies.c.authorization_revision).where(
                    project_policies.c.project_id == project_id,
                )
            )
        )


def main() -> int:
    started_at = datetime.now(UTC).isoformat()
    clean_report = _check_clean_title_rules()
    protocol_report = asyncio.run(_check_three_protocols_and_fallback_async())
    e2e_report = _check_e2e_integration()
    print(
        json.dumps(
            {
                "status": "passed",
                "method": "task-title-ai-generation-r1",
                "started_at": started_at,
                "finished_at": datetime.now(UTC).isoformat(),
                "clean_title_unit": clean_report,
                "three_protocols_unit": protocol_report,
                "e2e_integration": e2e_report,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
