"""专项集成与单元验收：0006 迁移往返、去 4096 流上限与滚动清理、倒序/尾部时间线、4 MiB 上下文压缩与双口径 Token。"""

from __future__ import annotations

import asyncio
from contextlib import ExitStack
from datetime import UTC, datetime, timedelta
from functools import partial
import hashlib
import importlib
import json
from pathlib import Path
import threading
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch
from uuid import uuid4

from alembic import command
from alembic.config import Config
from dbos import DBOS
import httpx
from pydantic_ai import DeferredToolRequests
from pydantic_ai.messages import (
    DeferredToolRequestsEvent,
    ModelMessagesTypeAdapter,
    ModelRequest,
    ModelResponse,
    TextPart,
    ThinkingPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)
from pydantic_ai.models import ModelRequestParameters
from sqlalchemy import func, insert, select, text, update

from database.connection import create_engine_from_settings
from database.notifications import PostgresNotificationHub
from database.tables import BUSINESS_REVISION
from database.uow import UnitOfWork
from modules.agent_runtime import application
from modules.agent_runtime.anthropic_model import AnthropicMessagesModel
from modules.agent_runtime.billing import RuntimeBilling
from modules.agent_runtime.billing_totals import read_session_token_totals
from modules.agent_runtime.compaction import (
    COMPACTION_MARKER,
    HISTORY_HARD_LIMIT_BYTES,
    HISTORY_SOFT_LIMIT_BYTES,
    _jsonb_text_bytes,
    compact_history_if_needed,
    compact_messages_if_needed,
    strip_redundant_instructions,
)
from modules.agent_runtime.context import _build_change_notice, _format_human_changes, _format_rework_issues
from modules.agent_runtime.model_config_application import ModelConfigApplication
from modules.agent_runtime.retention import prune_archived_delta_stream_chunks_in_uow
from modules.agent_runtime.sdk_protocol import translate_stream_events
from modules.agent_runtime.session_store import append_session_turn_in_uow
from modules.agent_runtime.stream_store import (
    AgentRunStreamWriter,
    mark_archived_stream_seq_in_uow,
)
from modules.agent_runtime.tables import (
    agent_histories,
    agent_model_requests,
    agent_run_stream_chunks,
    agent_runs,
    agent_session_turns,
    agent_sessions,
)
from modules.collaboration.application import TaskApplication
from modules.execution import engineering_registry as registry
from modules.operations.retention import RetentionPolicy, cleanup_business_tables
from modules.orchestration.deployment_adoption import create_project_task
from modules.projects.commands import ProjectApplication
from modules.projects.tables import projects
from modules.queries.application import QueryApplication
from packages.contracts.agent.model_configs import UpsertModelConfigRequest
from packages.contracts.agent.sessions import SendSessionMessageRequest
from packages.contracts.tasks.requests import CreateProjectTask
from tests.fixtures.agent_mock import QUEUES, _wait_until
from tests.fixtures.database import database_fixture
from tests.fixtures.hub import guard, isolated_hub, services
from tests.fixtures.samples.__main__ import export, git, start
from tests.fixtures.workspace import engineering
from tests.integration.delivery.deployment_requirements import _import
from tests.integration.queries._support import (
    API_SCHEMA,
    iter_sse_events,
    reserve_free_port,
    start_uvicorn,
    stop_uvicorn,
)

PROJECT = "handbook"
MODEL_ID = "model-stream-ctx-tok"
REPO_ROOT = Path(__file__).resolve().parents[3]


def _alembic_config() -> Config:
    cfg = Config()
    cfg.set_main_option("script_location", str(REPO_ROOT / "database" / "migrations"))
    return cfg


def _sse_openai_chat_response(
    model: str,
    text_body: str,
    *,
    thinking: str | None = None,
    usage: dict[str, Any] | None = None,
) -> httpx.Response:
    chunk = {"id": f"chatcmpl-{uuid4().hex[:10]}", "object": "chat.completion.chunk", "created": 1, "model": model}
    frames: list[dict[str, Any]] = []
    if thinking:
        frames.append({**chunk, "choices": [{"index": 0, "delta": {"role": "assistant", "reasoning_content": thinking}, "finish_reason": None}]})
    frames.append({**chunk, "choices": [{"index": 0, "delta": {"role": "assistant", "content": text_body}, "finish_reason": None}]})
    frames.append({**chunk, "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]})
    if usage is not None:
        frames.append({**chunk, "choices": [], "usage": usage})
    body = "".join("data: " + json.dumps(f, ensure_ascii=False) + "\n\n" for f in frames) + "data: [DONE]\n\n"
    return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, content=body.encode("utf-8"))


# ---------------------------------------------------------------------------
# 1. 纯单元验证：compaction 剥离 instructions、>256 KiB 不截断、先裁工具不动 messages[0]、迟滞压缩、缓存与去重
# ---------------------------------------------------------------------------


def _check_compaction_cache_and_protocol() -> dict[str, Any]:
    assert HISTORY_SOFT_LIMIT_BYTES == 3 * 1024 * 1024
    assert HISTORY_HARD_LIMIT_BYTES == 4 * 1024 * 1024

    # 1a. 剥离重复 instructions 且 300 KiB+ 历史不再被硬截断
    big_instructions = "STABLE_SYSTEM_INSTRUCTIONS\n" + ("规" * 2048)
    first_prompt = ModelRequest(
        parts=[UserPromptPart(content="# 任务目标\n保持前缀稳定，支持 300 KiB 以上连续上下文")],
        instructions=big_instructions,
    )
    messages_320k: list[ModelRequest | ModelResponse] = [first_prompt]
    for idx in range(22):
        cid = f"call-read-320k-{idx}"
        messages_320k.append(ModelResponse(parts=[
            ThinkingPart(content=f"思考第 {idx} 步", signature=f"sig-{idx}-" + ("S" * 1200), provider_details={"k": "v"}),
            ToolCallPart(tool_name="workspace_read_file", args={"path": f"src/mod_{idx}.py"}, tool_call_id=cid),
        ]))
        messages_320k.append(ModelRequest(
            parts=[ToolReturnPart(
                tool_name="workspace_read_file",
                tool_call_id=cid,
                content={"path": f"src/mod_{idx}.py", "content": f"# mod {idx}\n" + ("x = 1234567890\n" * 950)},
            )],
            instructions=big_instructions,
        ))
    raw_before_strip = len(ModelMessagesTypeAdapter.dump_json(messages_320k))
    slimmed = strip_redundant_instructions(messages_320k)
    assert all(m.instructions is None for m in slimmed if isinstance(m, ModelRequest))
    raw_after_strip = len(ModelMessagesTypeAdapter.dump_json(slimmed))
    assert raw_after_strip < raw_before_strip
    assert _jsonb_text_bytes(slimmed) > 300 * 1024

    packed_raw, ep_320k, did_compact_320k = compact_history_if_needed(messages_320k, (), epoch_id="ep-0")
    assert did_compact_320k is False and ep_320k == "ep-0", (did_compact_320k, ep_320k)
    restored_320k = ModelMessagesTypeAdapter.validate_json(packed_raw)
    assert all(m.instructions is None for m in restored_320k if isinstance(m, ModelRequest))
    assert len(restored_320k) == len(messages_320k)

    # 1b. 先裁旧工具输出，严格保留 messages[0] 原始前缀不被改写（保护 Prompt Cache）
    raw_l1, ep_l1, did_l1 = compact_history_if_needed(
        messages_320k, (), epoch_id="ep-0", soft_limit=120 * 1024, hard_limit=200 * 1024,
    )
    assert did_l1 is True and ep_l1 == "ep-0:e1"
    parsed_l1 = ModelMessagesTypeAdapter.validate_json(raw_l1)
    assert isinstance(parsed_l1[0], ModelRequest)
    first_part_l1 = parsed_l1[0].parts[0]
    assert isinstance(first_part_l1, UserPromptPart)
    assert first_part_l1.content == first_prompt.parts[0].content, "第 1 层压缩绝不应破坏 messages[0] 前缀"
    assert COMPACTION_MARKER not in str(first_part_l1.content)
    assert len(raw_l1) <= int(120 * 1024 * 0.65) + 4096, len(raw_l1)

    # 1c. 高上下文窗口占用（>= 80%）触发迟滞压缩：一次性压出足够余量（<= ~65% 原体积）
    compacted_win, ep_win, did_win = compact_messages_if_needed(
        messages_320k,
        epoch_id="ep-win",
        last_context_tokens=108_000,
        context_window_tokens=128_000,
    )
    assert did_win is True and ep_win == "ep-win:e1"
    win_bytes = len(ModelMessagesTypeAdapter.dump_json(compacted_win))
    assert win_bytes < int(raw_after_strip * 0.72), (win_bytes, raw_after_strip)
    # 仍应先通过裁剪旧工具返回释放空间而保住 messages[0]
    assert compacted_win[0].parts[0].content == first_prompt.parts[0].content

    # 1d. 仅当裁剪旧工具输出后仍无法满足目标时，才进入第 2 层折叠并保留语义摘要与迟滞余量
    text_heavy: list[ModelRequest | ModelResponse] = [
        ModelRequest(parts=[UserPromptPart(content="# 任务目标\n修复结算模块并补齐单测")]),
    ]
    for idx in range(25):
        text_heavy.append(ModelResponse(parts=[TextPart(content=f"详细分析轮次 {idx}：" + ("结论" * 600))]))
        text_heavy.append(ModelRequest(parts=[UserPromptPart(content=f"追问轮次 {idx}：" + ("需求" * 600))]))
    raw_l2, ep_l2, did_l2 = compact_history_if_needed(
        text_heavy, (), epoch_id="ep-l2", soft_limit=48 * 1024, hard_limit=64 * 1024,
    )
    assert did_l2 is True and ep_l2 == "ep-l2:e1"
    assert len(raw_l2) <= int(48 * 1024 * 0.65) + 4096, len(raw_l2)
    parsed_l2 = ModelMessagesTypeAdapter.validate_json(raw_l2)
    summary_l2 = json.loads(parsed_l2[0].parts[0].content)
    assert summary_l2["marker"] == COMPACTION_MARKER
    assert "修复结算模块" in summary_l2["task_goal"]

    # 1e. DeferredToolRequestsEvent 转译绝不发出缺少 tool_call_id 的 tool_result 帧
    deferred_with_calls = DeferredToolRequestsEvent(
        requests=DeferredToolRequests(calls=[
            ToolCallPart(tool_name="workspace_submit_candidate", args={}, tool_call_id="call-def-1"),
            ToolCallPart(tool_name="await_operation", args={}, tool_call_id="call-def-2"),
        ])
    )
    frames_with_calls = translate_stream_events(deferred_with_calls)
    assert len(frames_with_calls) == 2
    assert [f["tool_call_id"] for f in frames_with_calls] == ["call-def-1", "call-def-2"]
    assert all(f["kind"] == "tool_result" and f["tool_status"] == "deferred" for f in frames_with_calls)

    deferred_empty = DeferredToolRequestsEvent(requests=DeferredToolRequests(calls=[]))
    frames_empty = translate_stream_events(deferred_empty)
    assert len(frames_empty) == 1 and frames_empty[0]["kind"] == "status"

    # 1f. AnthropicMessagesModel 在 system 和最后一条历史消息上附加 ephemeral cache_control
    async def _dummy_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={})

    async def _check_anthropic() -> dict[str, Any]:
        async with httpx.AsyncClient(transport=httpx.MockTransport(_dummy_handler)) as client:
            model = AnthropicMessagesModel("claude-sonnet-4", base_url="https://api.example/v1", http_client=client)
            msgs = [
                ModelRequest(parts=[UserPromptPart(content="第一轮问题")]),
                ModelResponse(parts=[
                    ThinkingPart(content="内部思考", signature="sig-1"),
                    TextPart(content="第一轮答复"),
                ]),
                ModelRequest(parts=[UserPromptPart(content="第二轮追问")], instructions="系统稳定指令"),
            ]
            _, payload, _ = model._build_request(msgs, None, ModelRequestParameters(), stream=True)
            return payload

    anth_payload = asyncio.run(_check_anthropic())
    assert isinstance(anth_payload["system"], list) and len(anth_payload["system"]) == 1
    assert anth_payload["system"][0]["cache_control"] == {"type": "ephemeral"}
    last_msg_blocks = anth_payload["messages"][-1]["content"]
    assert last_msg_blocks[-1]["cache_control"] == {"type": "ephemeral"}
    # 早期消息不应多余标记 cache_control
    assert "cache_control" not in anth_payload["messages"][0]["content"][-1]

    # 1g. _build_change_notice 对同一 handoff_id 和 rework issue_id 去重
    handoff_ctx = {
        "handoff_id": "handoff-dedup-001",
        "change_count": 1,
        "reason": "手工修复样式",
        "changes": [{"path": "site/src/index.html"}],
        "patches": [{"path": "site/src/index.html", "patch": "@@ -1 +1 @@\n-a\n+b\n", "binary": False}],
    }
    rework_ctx = [{"issue_id": "issue-dedup-01", "title": "修复空指针", "severity": "blocking", "reason": "边界为空"}]
    ctx_map = {"human_changes": handoff_ctx, "rework": rework_ctx}
    first_notice = _build_change_notice(ctx_map, "请继续")
    assert first_notice is not None and "[handoff_id=handoff-dedup-001]" in first_notice and "[issue-dedup-01]" in first_notice
    history_with_notice = [ModelRequest(parts=[UserPromptPart(content=first_notice)])]
    second_notice = _build_change_notice(ctx_map, "第二轮消息", history=history_with_notice)
    assert second_notice == "第二轮消息", second_notice
    # 出现新 handoff_id 与新 issue_id 时会再次注入新项
    ctx_map_new = {
        "human_changes": {**handoff_ctx, "handoff_id": "handoff-dedup-002"},
        "rework": [*rework_ctx, {"issue_id": "issue-dedup-02", "title": "新增问题", "severity": "advisory", "reason": "提示"}],
    }
    third_notice = _build_change_notice(ctx_map_new, None, history=history_with_notice)
    assert third_notice is not None
    assert "[handoff_id=handoff-dedup-002]" in third_notice
    assert "[issue-dedup-02]" in third_notice and "[issue-dedup-01]" not in third_notice

    return {
        "stripped_bytes_saved": raw_before_strip - raw_after_strip,
        "uncompacted_320k_bytes": len(packed_raw),
        "layer1_preserved_prefix_bytes": len(raw_l1),
        "window_hysteresis_bytes": win_bytes,
        "layer2_fallback_bytes": len(raw_l2),
        "anthropic_cache_control": True,
        "change_notice_dedup": True,
    }


# ---------------------------------------------------------------------------
# 2. 真实 PostgreSQL 0006 迁移升级 -> 数据回填 -> 回退 0005 -> 再升级 0006 往返验收
# ---------------------------------------------------------------------------


def _check_migration_0006_roundtrip() -> dict[str, Any]:
    with database_fixture() as fixture:
        engine = create_engine_from_settings(fixture.settings("migrator"), purpose="maintenance")
        try:
            cfg = _alembic_config()
            # 1) 先降级到 0005，验证 downgrade 正常可执行
            with engine.begin() as conn:
                cfg.attributes["connection"] = conn
                command.downgrade(cfg, "0005_task_title_and_pin")
                rev_after_down = conn.scalar(text("SELECT version_num FROM cloudhelm.alembic_version"))
                assert rev_after_down == "0005_task_title_and_pin", rev_after_down

            # 2) 在 0005 结构下写入存量会话、2 个终态 Run、1 个活跃会话以及旧版 stream_chunks（无 session_id/session_seq）
            with engine.begin() as conn:
                conn.execute(
                    text(
                        """
                        INSERT INTO cloudhelm.users (user_id, display_name, revision)
                        VALUES ('u-mig0006', '迁移测试用户', 1)
                        """
                    )
                )
                conn.execute(
                    text(
                        """
                        INSERT INTO cloudhelm.projects (project_id, name, owner_user_id, revision)
                        VALUES ('p-mig0006', '迁移测试项目', 'u-mig0006', 1)
                        """
                    )
                )
                conn.execute(
                    text(
                        """
                        INSERT INTO cloudhelm.audit_records (
                            decision_id, audit_session_id, authentication_source, caller_kind,
                            subject_id, project_id, scope_json, target_json, action, outcome, reason_code
                        )
                        VALUES (
                            'dec-mig', 'sess-audit-mig', 'maintenance', 'human',
                            'u-mig0006', 'p-mig0006', '{}'::jsonb, '{}'::jsonb, 'project.manage', 'allowed', 'ok'
                        )
                        """
                    )
                )
                for cid, idem in (("cmd-mig0006-1", "idem-mig0006-1"), ("cmd-mig0006-2", "idem-mig0006-2")):
                    conn.execute(
                        text(
                            """
                            INSERT INTO cloudhelm.commands (
                                command_id, caller_kind, subject_id, project_id, resource_kind, resource_id,
                                idempotency_key, request_schema_revision, request_digest, envelope_json,
                                status_code, result_json, audit_session_id, authorization_decision_id
                            )
                            VALUES (
                                :cid, 'human', 'u-mig0006', 'p-mig0006', 'project', 'p-mig0006',
                                :idem, 'seed-r1', :dg, '{}'::jsonb,
                                200, '{}'::jsonb, 'sess-audit-mig', 'dec-mig'
                            )
                            """
                        ),
                        {"cid": cid, "idem": idem, "dg": "sha256:" + "0" * 64},
                    )
                conn.execute(
                    text(
                        """
                        INSERT INTO cloudhelm.deployment_analyses (
                            analysis_id, project_id, source_ref_json, app_directory, reason,
                            command_id, budget_amount, budget_currency, created_by
                        )
                        VALUES
                            ('ana-mig-done', 'p-mig0006', '{}'::jsonb, '.', 'test', 'cmd-mig0006-1', '5', 'USD', 'u-mig0006'),
                            ('ana-mig-active', 'p-mig0006', '{}'::jsonb, '.', 'test', 'cmd-mig0006-2', '5', 'USD', 'u-mig0006')
                        """
                    )
                )
                conn.execute(
                    text(
                        """
                        INSERT INTO cloudhelm.agent_sessions (session_id, analysis_id, source_command_id, epoch_id, state)
                        VALUES
                            ('sess-mig-done', 'ana-mig-done', 'cmd-mig0006-1', 'ep-1', 'completed'),
                            ('sess-mig-active', 'ana-mig-active', 'cmd-mig0006-2', 'ep-1', 'running')
                        """
                    )
                )
                t0 = datetime.now(UTC) - timedelta(minutes=10)
                t1 = datetime.now(UTC) - timedelta(minutes=5)
                conn.execute(
                    text(
                        """
                        INSERT INTO cloudhelm.agent_runs (
                            run_id, session_id, source_command_id, workflow_id, request_digest, start_json, state, created_at
                        )
                        VALUES
                            ('run-mig-1', 'sess-mig-done', 'cmd-mig0006-1', 'wf-mig-1', :dg, '{}'::jsonb, 'succeeded', :t0),
                            ('run-mig-2', 'sess-mig-done', 'cmd-mig0006-1', 'wf-mig-2', :dg, '{}'::jsonb, 'succeeded', :t1),
                            ('run-mig-active', 'sess-mig-active', 'cmd-mig0006-2', 'wf-mig-a', :dg, '{}'::jsonb, 'running', :t1)
                        """
                    ),
                    {"dg": "sha256:" + "1" * 64, "t0": t0, "t1": t1},
                )
                conn.execute(
                    text(
                        """
                        INSERT INTO cloudhelm.agent_run_stream_chunks (run_id, seq, kind, payload_json)
                        VALUES
                            ('run-mig-1', 1, 'text_delta', '{"text":"r1-1"}'::jsonb),
                            ('run-mig-1', 2, 'text_delta', '{"text":"r1-2"}'::jsonb),
                            ('run-mig-2', 1, 'text_delta', '{"text":"r2-1"}'::jsonb),
                            ('run-mig-active', 1, 'text_delta', '{"text":"act-1"}'::jsonb),
                            ('run-mig-active', 2, 'text_delta', '{"text":"act-2"}'::jsonb)
                        """
                    )
                )

            # 3) 执行 upgrade 到 0006，验证回填准确
            with engine.begin() as conn:
                cfg.attributes["connection"] = conn
                command.upgrade(cfg, BUSINESS_REVISION)
                done_chunks = conn.execute(
                    text(
                        "SELECT run_id, seq, session_id, session_seq "
                        "FROM cloudhelm.agent_run_stream_chunks "
                        "WHERE session_id = 'sess-mig-done' ORDER BY session_seq ASC"
                    )
                ).all()
                assert [(r[0], r[1], r[2], r[3]) for r in done_chunks] == [
                    ("run-mig-1", 1, "sess-mig-done", 1),
                    ("run-mig-1", 2, "sess-mig-done", 2),
                    ("run-mig-2", 1, "sess-mig-done", 3),
                ], done_chunks

                done_sess = conn.execute(
                    text(
                        "SELECT last_stream_seq, archived_stream_seq, stream_retained_from "
                        "FROM cloudhelm.agent_sessions WHERE session_id = 'sess-mig-done'"
                    )
                ).one()
                assert tuple(done_sess) == (3, 3, 0), done_sess

                active_sess = conn.execute(
                    text(
                        "SELECT last_stream_seq, archived_stream_seq, stream_retained_from "
                        "FROM cloudhelm.agent_sessions WHERE session_id = 'sess-mig-active'"
                    )
                ).one()
                assert tuple(active_sess) == (2, 0, 0), active_sess

                # 验证 0006 解除 4096 限制以及允许 >256 KiB 的 agent_histories
                conn.execute(
                    text(
                        """
                        INSERT INTO cloudhelm.agent_run_stream_chunks (run_id, seq, session_id, session_seq, kind, payload_json)
                        VALUES ('run-mig-2', 4150, 'sess-mig-done', 4, 'text_delta', '{"text":"beyond-4096"}'::jsonb)
                        """
                    )
                )
                big_history_json = json.dumps([{"k": "v" * 350_000}])
                conn.execute(
                    text(
                        """
                        INSERT INTO cloudhelm.agent_histories (history_key, session_id, value_json)
                        VALUES (:hk, 'sess-mig-done', CAST(:val AS jsonb))
                        """
                    ),
                    {"hk": "sha256:" + "a" * 64, "val": big_history_json},
                )

            # 4) 带着 >4096 chunk 与 >256 KiB history 再次 downgrade -> 0005 并再次 upgrade -> 0006
            with engine.begin() as conn:
                cfg.attributes["connection"] = conn
                command.downgrade(cfg, "0005_task_title_and_pin")
                remaining_over_4096 = conn.scalar(
                    text("SELECT COUNT(*) FROM cloudhelm.agent_run_stream_chunks WHERE seq > 4096")
                )
                assert int(remaining_over_4096 or 0) == 0
                hist_len = conn.scalar(
                    text(
                        "SELECT octet_length(value_json::text) FROM cloudhelm.agent_histories "
                        "WHERE session_id = 'sess-mig-done'"
                    )
                )
                assert int(hist_len or 0) <= 262144
                command.upgrade(cfg, BUSINESS_REVISION)
                final_rev = conn.scalar(text("SELECT version_num FROM cloudhelm.alembic_version"))
                assert final_rev == BUSINESS_REVISION
        finally:
            engine.dispose()
    return {"roundtrip_0005_0006_0005_0006": True, "backfill_verified": True}


# ---------------------------------------------------------------------------
# 3. 端到端集成验收：>4096 流写入不截断、live 不写放大、滚动清理与 SSE reset、
#    /timeline tail/before/422 互斥、多 Run 双口径 Token 统计与未知 usage 计数
# ---------------------------------------------------------------------------


class _MultiRunTokenRouter(httpx.AsyncBaseTransport):
    """驱动多轮 Run，返回可控的精确 usage（含缓存读写与未知 usage 场景）。"""

    def __init__(self) -> None:
        self.call_index = 0
        self.lock = threading.Lock()

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        model = body["model"]
        with self.lock:
            self.call_index += 1
            idx = self.call_index
        if idx == 1:
            return _sse_openai_chat_response(
                model,
                "第一轮完成，已记录带缓存明细的 Token 用量。",
                thinking="第一轮推理过程。",
                usage={
                    "prompt_tokens": 1000,
                    "completion_tokens": 200,
                    "total_tokens": 1200,
                    "prompt_tokens_details": {"cached_tokens": 300, "cache_write_tokens": 150},
                },
            )
        if idx == 2:
            return _sse_openai_chat_response(
                model,
                "第二轮完成，累计 Token 必须继续累加且不回零。",
                thinking="第二轮推理过程。",
                usage={
                    "prompt_tokens": 1800,
                    "completion_tokens": 350,
                    "total_tokens": 2150,
                    "prompt_tokens_details": {"cached_tokens": 900, "cache_write_tokens": 50},
                },
            )
        return _sse_openai_chat_response(
            model,
            "第三轮未返回 usage，应计入 unknown_usage_request_count 且不自行估算。",
            usage=None,
        )


def _setup_project_and_task(hub) -> tuple[str, str]:
    repo = hub.directory / "sct-site"
    export(repo, "static-site", "site")
    export(repo, "static-site/delivery")
    start(repo)
    git(repo, "branch", "dev", "main")
    source = _import(hub, repo)
    config = UpsertModelConfigRequest(
        config_id="sct-models",
        display_name="流与双口径测试模型",
        api_protocol="openai_chat_completions",
        auth_mode="none",
        base_url="https://offline.invalid/v1",
        default_model_name=MODEL_ID,
        set_as_default=True,
        models=({
            "model_id": MODEL_ID,
            "context_window_tokens": 128_000,
            "max_output_tokens": 8192,
            "pricing": {"basis": "free"},
        },),
    )
    code, saved = ModelConfigApplication(hub.api.normal, hub.api.control).upsert_config(
        hub.actor, config, project_id=PROJECT, idempotency_key="cfg-sct",
    )
    assert code == 201, saved.code
    with hub.api.normal.connect() as db:
        rev = db.scalar(select(projects.c.revision).where(projects.c.project_id == PROJECT))
    created = create_project_task(
        hub.agents,
        hub.actor,
        PROJECT,
        CreateProjectTask(
            title="流与上下文与双口径Token验证",
            goal="验证多轮流游标、倒序时间线与双口径 Token 统计。",
            budget={"amount": "5", "currency": "USD"},
            expected_project_revision=rev,
            source_ref=source.source_ref,
            resource_policy="project-development",
            human_test="disabled",
        ),
        "task-sct-1",
    )
    return created.task.task_id, source.source_ref.object_id


def _wait_session_waiting(hub, session_id: str, *, min_version: int) -> dict[str, Any]:
    def _check():
        with hub.api.control.connect() as db:
            row = db.execute(select(agent_sessions).where(agent_sessions.c.session_id == session_id)).mappings().one_or_none()
            active = db.scalar(select(agent_runs.c.run_id).where(
                agent_runs.c.session_id == session_id,
                agent_runs.c.state.in_(("queued", "running")),
            ).limit(1))
        if row is not None and active is None and row["state"] == "waiting_input" and row["version"] >= min_version:
            return dict(row)
        return None

    return _wait_until(_check, timeout=45.0, label=f"wait_session_{session_id}_v{min_version}")


def _check_live_stack_stream_timeline_and_tokens() -> dict[str, Any]:
    router = _MultiRunTokenRouter()
    runtime_mod = importlib.import_module("services.hub-worker.runtime")
    auth_mod = importlib.import_module("services.hub-api.auth")

    with isolated_hub() as (fixture, session_id_auth), services(fixture, session_id_auth) as hub:
        worker_notifier = PostgresNotificationHub(
            fixture.settings("worker").url.get_secret_value(),
            application_name="cloudhelm_sct_worker",
        )
        api_notifier = PostgresNotificationHub(
            fixture.settings("api").url.get_secret_value(),
            application_name="cloudhelm_sct_api",
        )
        with engineering(hub) as executor, ExitStack() as stack:
            stack.callback(worker_notifier.close)
            stack.callback(api_notifier.close)
            system = create_engine_from_settings(fixture.settings("worker"), purpose="dbos")
            stack.callback(system.dispose)
            executor.registry.storage.observe = lambda: None
            executor._development.registered_readers = lambda binding: ()
            executor.resources._configuration = lambda: (SimpleNamespace(executor_instance_id="sct-check"), None)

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
                engineering_registration=executor.registry.registration,
                notification_hub=worker_notifier,
                subagent_bridge=executor.subagent_bridge(),
            )
            stack.enter_context(patch.object(application, "run_turn", partial(application.run_turn, transport=router)))
            stack.enter_context(patch("modules.execution.process_inventory._container_ids", lambda: ()))
            stack.enter_context(patch.multiple(runtime_mod, WORKER_QUEUES=QUEUES, MAINTENANCE_SCHEDULES={}))
            stack.enter_context(patch.object(hub.agents, "engineering_registration", executor.registry.registration))
            stack.enter_context(patch.object(registry, "EngineeringRegistry", return_value=executor.registry))
            stack.callback(DBOS.destroy, destroy_registry=True, workflow_completion_timeout_sec=5)
            runtime_mod._start_dbos(tasks_app, system, fixture.baseline.installation_id, executor, agents)

            hub_port = reserve_free_port()
            app = importlib.import_module("services.hub-api.app").create_app()
            app.state.runtime = SimpleNamespace(
                pools=hub.api,
                client=hub.client,
                projects=ProjectApplication(hub.api.normal),
                tasks=hub.tasks,
                agents=hub.agents,
                queries=QueryApplication(hub.api.normal, "sct-sync-epoch"),
                notifier=api_notifier,
                sync_epoch="sct-sync-epoch",
                preview_environments=SimpleNamespace(
                    installation=SimpleNamespace(
                        management_origin=f"http://127.0.0.1:{hub_port}",
                        preview_domain="preview.invalid",
                    ),
                ),
            )
            app.dependency_overrides[auth_mod.normal_actor] = lambda: hub.actor
            app.dependency_overrides[auth_mod.control_actor] = lambda: hub.actor
            base_url, _, server, server_thread = start_uvicorn(app, port=hub_port)
            stack.callback(stop_uvicorn, server, server_thread)

            task_id, _ = _setup_project_and_task(hub)

            def _primary_sid():
                with hub.api.control.connect() as db:
                    return db.scalar(select(agent_sessions.c.session_id).where(
                        agent_sessions.c.task_id == task_id,
                        agent_sessions.c.session_kind == "primary",
                    ).limit(1))

            sid = _wait_until(_primary_sid, timeout=45.0, label="primary_session")
            s1 = _wait_session_waiting(hub, sid, min_version=1)
            assert s1["last_input_tokens"] == 1000
            assert s1["last_cached_input_tokens"] == 300
            assert s1["last_cache_write_tokens"] == 150
            assert s1["last_output_tokens"] == 200
            assert s1["archived_stream_seq"] == s1["last_stream_seq"] and s1["last_stream_seq"] > 0

            # Run 2：续聊，验证累计 Token 跨 Run 累加且不回零
            tv = hub.tasks.query(hub.actor, task_id)
            st2, res2 = hub.agents.send_message(
                hub.actor, task_id, sid,
                SendSessionMessageRequest(**guard(tv), content="第二轮继续", mode="queue"),
                idempotency_key="sct-run-2",
            )
            assert st2 == 202 and res2.state == "started"
            s2 = _wait_session_waiting(hub, sid, min_version=s1["version"] + 1)
            assert s2["last_input_tokens"] == 1800
            assert s2["last_cached_input_tokens"] == 900
            assert s2["last_cache_write_tokens"] == 50
            assert s2["last_output_tokens"] == 350
            assert s2["archived_stream_seq"] == s2["last_stream_seq"] > s1["last_stream_seq"]

            # Run 3：供应商未返回 usage -> 计入 unknown_usage_request_count，不估算
            tv = hub.tasks.query(hub.actor, task_id)
            st3, res3 = hub.agents.send_message(
                hub.actor, task_id, sid,
                SendSessionMessageRequest(**guard(tv), content="第三轮无usage", mode="queue"),
                idempotency_key="sct-run-3",
            )
            assert st3 == 202 and res3.state == "started"
            s3 = _wait_session_waiting(hub, sid, min_version=s2["version"] + 1)
            run3_id = res3.run_id
            assert run3_id is not None

            headers = {"X-CloudHelm-Api-Schema": API_SCHEMA}
            with httpx.Client(base_url=base_url, timeout=20.0, trust_env=False) as http:
                # ---- 3a. 双口径 Token 聚合校验（DB、/agent-summary、SSE status 帧与 metrics chunk）----
                summary_resp = http.get(f"/api/tasks/{task_id}/agent-summary", headers=headers)
                assert summary_resp.status_code == 200, summary_resp.text
                sess_sum = next(s for s in summary_resp.json()["sessions"] if s["session_id"] == sid)
                cum = sess_sum["cumulative_usage"]
                assert cum == {
                    "request_count": 3,
                    "known_usage_request_count": 2,
                    "unknown_usage_request_count": 1,
                    "input_tokens": 2800,
                    "cached_input_tokens": 1200,
                    "cache_write_tokens": 200,
                    "output_tokens": 550,
                    "total_tokens": 3350,
                }, cum
                assert sess_sum["last_metrics"]["session_usage"] == cum

                # 校验 thinking/assistant_text turns 与流帧携带 request_sequence 与 part_index
                with hub.api.control.connect() as db:
                    turn_rows = db.execute(
                        select(agent_session_turns.c.kind, agent_session_turns.c.payload_json)
                        .where(agent_session_turns.c.session_id == sid)
                        .order_by(agent_session_turns.c.turn_seq.asc())
                    ).all()
                    metric_chunks = db.execute(
                        select(agent_run_stream_chunks.c.payload_json)
                        .where(
                            agent_run_stream_chunks.c.session_id == sid,
                            agent_run_stream_chunks.c.kind == "metrics",
                        )
                        .order_by(agent_run_stream_chunks.c.session_seq.asc())
                    ).scalars().all()
                    delta_chunks = db.execute(
                        select(agent_run_stream_chunks.c.kind, agent_run_stream_chunks.c.payload_json)
                        .where(
                            agent_run_stream_chunks.c.session_id == sid,
                            agent_run_stream_chunks.c.kind.in_(("thinking_delta", "text_delta")),
                        )
                    ).all()
                assert all(
                    isinstance(t.payload_json.get("request_sequence"), int) and isinstance(t.payload_json.get("part_index"), int)
                    for t in turn_rows
                    if t.kind in {"thinking", "assistant_text"}
                ), turn_rows
                assert all(
                    isinstance(c.payload_json.get("request_sequence"), int) and isinstance(c.payload_json.get("part_index"), int)
                    for c in delta_chunks
                ), delta_chunks
                # 不存在任何 live=True 的 metrics 落库行，且 live=False 保留在载荷内
                assert metric_chunks and all(c["metrics"].get("live") is False for c in metric_chunks), metric_chunks
                assert any(c["metrics"].get("cache_write_tokens") == 150 for c in metric_chunks), metric_chunks
                assert metric_chunks[-1]["metrics"]["session_usage"]["request_count"] == 3

                # ---- 3b. /timeline 的 tail=true、before=...、stream_cursor、latest_turn_seq 与 422 互斥校验 ----
                # 补充足够多条 turn 验证多页倒序翻页
                with UnitOfWork(hub.worker.normal) as uow:
                    for idx in range(1, 9):
                        append_session_turn_in_uow(
                            uow.connection,
                            session_id=sid,
                            kind="assistant_text",
                            run_id=run3_id,
                            payload={"text": f"补充历史记录-{idx}", "request_sequence": 1, "part_index": 0},
                        )

                # 互斥参数 422
                for bad_params in (
                    {"after": 1, "before": 5},
                    {"after": 0, "tail": "true"},
                    {"before": 5, "tail": "true"},
                ):
                    bad = http.get(f"/api/tasks/{task_id}/agent-sessions/{sid}/timeline", headers=headers, params=bad_params)
                    assert bad.status_code == 422, (bad_params, bad.status_code, bad.text)

                # 尾部查询 + 连续 before 倒序翻页直到头部
                tail_resp = http.get(
                    f"/api/tasks/{task_id}/agent-sessions/{sid}/timeline",
                    headers=headers,
                    params={"tail": "true", "limit": 4},
                )
                assert tail_resp.status_code == 200, tail_resp.text
                tail_body = tail_resp.json()
                assert tail_body["has_older"] is True and tail_body["has_more"] is False
                assert tail_body["latest_turn_seq"] == tail_body["items"][-1]["turn_seq"]
                assert tail_body["prev_cursor"] == tail_body["items"][0]["turn_seq"]
                assert tail_body["stream_cursor"] == s3["last_stream_seq"]

                collected_desc_pages = [tail_body["items"]]
                cursor_before = tail_body["prev_cursor"]
                while cursor_before is not None:
                    prev_resp = http.get(
                        f"/api/tasks/{task_id}/agent-sessions/{sid}/timeline",
                        headers=headers,
                        params={"before": cursor_before, "limit": 4},
                    )
                    assert prev_resp.status_code == 200, prev_resp.text
                    pb = prev_resp.json()
                    assert [it["turn_seq"] for it in pb["items"]] == sorted(it["turn_seq"] for it in pb["items"])
                    assert pb["items"][-1]["turn_seq"] < cursor_before
                    collected_desc_pages.append(pb["items"])
                    if not pb["has_older"]:
                        assert pb["prev_cursor"] is None
                        break
                    cursor_before = pb["prev_cursor"]

                reconstructed = [it["turn_seq"] for page in reversed(collected_desc_pages) for it in page]
                fwd_resp = http.get(
                    f"/api/tasks/{task_id}/agent-sessions/{sid}/timeline",
                    headers=headers,
                    params={"limit": 256},
                )
                assert fwd_resp.status_code == 200
                fwd_seqs = [it["turn_seq"] for it in fwd_resp.json()["items"]]
                assert reconstructed == fwd_seqs, (reconstructed, fwd_seqs)

                # ---- 3c. >4096 帧写入不截断 + live=True 不打断 delta 聚合、不写库 ----
                async def _test_writer_over_4096() -> tuple[int, int, dict[str, Any] | None]:
                    writer = AgentRunStreamWriter(hub.worker.control, run3_id, session_id=sid)
                    await writer.emit({"kind": "text_delta", "text": "PART-A-", "request_sequence": 9, "part_index": 0})
                    # 插入多次 live=True metrics：绝不打断缓冲，也绝不写入 DB
                    for tps in (12.5, 18.0, 24.5):
                        await writer.emit({"kind": "metrics", "metrics": {"live": True, "output_tps": tps, "ttft_ms": 120}})
                    await writer.emit({"kind": "text_delta", "text": "PART-B", "request_sequence": 9, "part_index": 0})
                    live_cached = writer.latest_live_metrics()
                    await writer.flush()

                    # 批量写入 4150 帧状态，验证突破原 4096 硬上限且零 truncated 帧
                    items = [("text_delta", {"text": f"line-{i}", "request_sequence": 10, "part_index": 0}) for i in range(4150)]
                    await writer._append_batch_locked(items)
                    await writer.close()
                    return writer._seq, len(items), live_cached

                final_run_seq, batch_count, live_cached = asyncio.run(_test_writer_over_4096())
                assert final_run_seq > 4150, final_run_seq
                assert live_cached is not None and live_cached.get("live") is True and live_cached.get("output_tps") == 24.5

                with hub.api.control.connect() as db:
                    truncated_cnt = db.scalar(
                        select(func.count()).select_from(agent_run_stream_chunks).where(
                            agent_run_stream_chunks.c.session_id == sid,
                            agent_run_stream_chunks.c.kind == "truncated",
                        )
                    )
                    assert int(truncated_cnt or 0) == 0, "去除 4096 上限后绝不应产生 truncated 帧"
                    merged_rows = db.execute(
                        select(agent_run_stream_chunks.c.payload_json).where(
                            agent_run_stream_chunks.c.session_id == sid,
                            agent_run_stream_chunks.c.kind == "text_delta",
                            agent_run_stream_chunks.c.payload_json["request_sequence"].as_integer() == 9,
                        )
                    ).scalars().all()
                    assert len(merged_rows) == 1 and merged_rows[0]["text"] == "PART-A-PART-B", merged_rows

                    # 验证 live=True 没有产生额外 metrics chunk
                    live_metrics_in_db = db.scalar(
                        select(func.count()).select_from(agent_run_stream_chunks).where(
                            agent_run_stream_chunks.c.session_id == sid,
                            agent_run_stream_chunks.c.kind == "metrics",
                            agent_run_stream_chunks.c.payload_json["metrics"]["live"].astext == "true",
                        )
                    )
                    assert int(live_metrics_in_db or 0) == 0

                # ---- 3d. 验证活跃 Run 时 stream_cursor 取 archived_stream_seq，以及滚动清理推进 stream_retained_from + SSE reset ----
                admin_engine = create_engine_from_settings(fixture.settings("migrator"), purpose="maintenance")
                stack.callback(admin_engine.dispose)

                # 先验证：当有未归档 chunk 且存在活跃 Run 时，/timeline 返回 stream_cursor == archived_stream_seq (< last_stream_seq)
                with UnitOfWork(admin_engine) as uow:
                    uow.connection.execute(
                        update(agent_runs).where(agent_runs.c.run_id == run3_id).values(state="running")
                    )
                try:
                    tl_active = http.get(
                        f"/api/tasks/{task_id}/agent-sessions/{sid}/timeline",
                        headers=headers,
                        params={"tail": "true", "limit": 5},
                    )
                    assert tl_active.status_code == 200, tl_active.text
                    tl_active_body = tl_active.json()
                    assert tl_active_body["stream_cursor"] == s3["archived_stream_seq"] < final_run_seq
                finally:
                    with UnitOfWork(admin_engine) as uow:
                        uow.connection.execute(
                            update(agent_runs).where(agent_runs.c.run_id == run3_id).values(state="succeeded")
                        )

                with UnitOfWork(hub.worker.normal) as uow:
                    archived_seq = mark_archived_stream_seq_in_uow(uow.connection, sid)
                with UnitOfWork(admin_engine) as uow:
                    old_ts = datetime.now(UTC) - timedelta(hours=3)
                    uow.connection.execute(
                        update(agent_run_stream_chunks)
                        .where(
                            agent_run_stream_chunks.c.session_id == sid,
                            agent_run_stream_chunks.c.session_seq <= 50,
                        )
                        .values(created_at=old_ts)
                    )
                ret_summary = cleanup_business_tables(
                    hub.worker.normal,
                    now=datetime.now(UTC),
                    policy=RetentionPolicy(archived_delta_chunks_minutes=60, batch_size=500, max_batches_per_table=10),
                )
                assert ret_summary["agent_run_stream_chunks"] > 0, ret_summary
                with hub.api.control.connect() as db:
                    retained_from = int(
                        db.scalar(
                            select(agent_sessions.c.stream_retained_from).where(agent_sessions.c.session_id == sid)
                        )
                        or 0
                    )
                assert retained_from > 0, retained_from

                # 用早于 retained_from 的旧游标订阅 SSE -> 必须收到 reset 事件
                reset_events: list[tuple[str, dict[str, Any]]] = []
                with http.stream(
                    "GET",
                    f"/api/tasks/{task_id}/agent-sessions/{sid}/stream",
                    headers=headers,
                    params={"after": 0},
                ) as sse_resp:
                    assert sse_resp.status_code == 200
                    for ev_name, ev_data in iter_sse_events(sse_resp):
                        reset_events.append((ev_name, ev_data))
                assert len(reset_events) == 1 and reset_events[0][0] == "reset", reset_events
                assert reset_events[0][1]["code"] == "stream_cursor_expired", reset_events[0][1]

                # 用有效新游标订阅 SSE -> 正常返回 chunk 与带完整双口径指标的 status
                with http.stream(
                    "GET",
                    f"/api/tasks/{task_id}/agent-sessions/{sid}/stream",
                    headers=headers,
                    params={"after": archived_seq - 2},
                ) as sse_resp2:
                    assert sse_resp2.status_code == 200
                    got_chunks: list[dict[str, Any]] = []
                    got_status: dict[str, Any] | None = None
                    for ev_name, ev_data in iter_sse_events(sse_resp2):
                        if ev_name == "chunk":
                            got_chunks.append(ev_data)
                        elif ev_name == "status":
                            got_status = ev_data
                            break
                assert len(got_chunks) == 2 and got_chunks[-1]["seq"] == archived_seq, got_chunks
                assert got_status is not None
                assert got_status["metrics"]["session_usage"] == cum

            return {
                "final_run_seq_over_4096": final_run_seq,
                "batch_inserted": batch_count,
                "timeline_pages_desc": len(collected_desc_pages),
                "retained_from": retained_from,
                "reset_event_verified": True,
                "cumulative_usage": cum,
            }


def main() -> int:
    started_at = datetime.now(UTC).isoformat()
    unit_report = _check_compaction_cache_and_protocol()
    migration_report = _check_migration_0006_roundtrip()
    stack_report = _check_live_stack_stream_timeline_and_tokens()
    print(
        json.dumps(
            {
                "status": "passed",
                "method": "stream-context-and-tokens-r1",
                "started_at": started_at,
                "finished_at": datetime.now(UTC).isoformat(),
                "unit_compaction_cache_protocol": unit_report,
                "migration_0006_roundtrip": migration_report,
                "live_stack_stream_timeline_tokens": stack_report,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
