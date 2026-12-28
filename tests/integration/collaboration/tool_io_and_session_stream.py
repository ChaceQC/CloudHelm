"""工具完整 IO 落盘、敏感脱敏、时间线分页、会话级 SSE 与定期清理集成验收测试。"""

from __future__ import annotations

import asyncio
from contextlib import ExitStack, contextmanager
from datetime import UTC, datetime, timedelta
from functools import partial
import hashlib
from importlib import import_module
import json
import os
from pathlib import Path
import re
import threading
import time
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch
from uuid import uuid4

from dbos import DBOS
import httpx
from pydantic import SecretStr
from sqlalchemy import insert, select, update

from database.connection import create_engine_from_settings
from database.notifications import PostgresNotificationHub
from database.uow import UnitOfWork
from modules.agent_runtime import application
from modules.agent_runtime.model_config_application import ModelConfigApplication
from modules.agent_runtime.tables import (
    agent_run_stream_chunks,
    agent_runs,
    agent_session_turns,
    agent_sessions,
    agent_tool_io,
)
from modules.agent_runtime.tool_io_store import record_tool_call_io_in_uow
from modules.collaboration.application import TaskApplication
from modules.execution import engineering_registry as registry
from modules.identity.bootstrap import IdentityMaintenance
from modules.operations.retention import RetentionPolicy, cleanup_business_tables
from modules.orchestration.deployment_adoption import create_project_task
from modules.projects.commands import ProjectApplication
from modules.projects.tables import projects
from modules.queries.application import QueryApplication
from modules.sandboxes.development_tables import workspace_development_environments
from modules.workspaces.tables import current_workspaces
from packages.contracts.agent.model_configs import UpsertModelConfigRequest
from packages.contracts.execution.storage import DevelopmentStorageRef
from packages.contracts.identity.sessions import (
    CreateUserRequest,
    GrantProjectRoleRequest,
    IssueSessionRequest,
    RevokeProjectRoleRequest,
)
from packages.contracts.sandboxes.development import (
    WorkspaceDevelopmentEnvironmentObservation,
    WorkspaceDevelopmentRunnerIdentity,
    WorkspaceDevelopmentRuntimeFact,
)
from packages.contracts.tasks.requests import CreateProjectTask
from packages.contracts.workspaces.git import RegisteredGitSource, WorkspaceBinding
from packages.contracts.workspaces.records import workspace_metadata_digest
from tests.fixtures.agent_mock import QUEUES, _sse_text_response, _sse_tool_call, _wait_until
from tests.fixtures.hub import _save_seed_command, guard, isolated_hub, services
from tests.fixtures.samples.__main__ import export, git, start
from tests.fixtures.workspace import engineering, status as workspace_status
from tests.integration.delivery.deployment_requirements import _import
from tests.integration.queries._support import (
    API_SCHEMA,
    iter_sse_events,
    reserve_free_port,
    start_uvicorn,
    stop_uvicorn,
)

PROJECT = "handbook"
MODEL_PRIMARY = "model-step4-primary"
SYNC_EPOCH = "step4-test-epoch"
MAX_STREAM_CHUNKS = 4096

_WORKSPACE_ID_RE = re.compile(r"(?m)^-\s*工作区\s*ID\s*[:：]\s*(\S+)")
_BARE_DOTENV_RE = re.compile(r"(?<![A-Za-z0-9_.-])\.env(?![A-Za-z0-9_.-])")

# 场景一使用的稳定工具调用 ID，方便直接通过 HTTP 接口精准核对
CALL_CREATE_NOTES = "call-step4-create-notes"
CALL_PATCH_INDEX = "call-step4-patch-index"
CALL_SANDBOX_MULTILINE = "call-step4-sandbox-multi"
CALL_SANDBOX_HUGE = "call-step4-sandbox-huge"

# 场景二敏感脱敏验证使用的稳定工具调用 ID
CALL_REDACT_SANDBOX = "call-step4-redact-sandbox"
CALL_REDACT_CREATE_DOTENV = "call-step4-redact-dotenv"
CALL_REDACT_CREATE_PROD = "call-step4-redact-prod"
CALL_REDACT_CREATE_SSH = "call-step4-redact-ssh"
CALL_REDACT_CREATE_SECRETS = "call-step4-redact-secrets"
CALL_REDACT_CREATE_EXAMPLE = "call-step4-redact-example"
CALL_REDACT_HTTP_PROBE = "call-step4-redact-probe"

_SENSITIVE_MARKERS = (
    "sk-testSecretKey1234567890",
    "SuperSecretPass!99",
    "mypass",
    "tok1234567890",
    "EnvRawApiKey_998877",
    "EnvRawPass_998877",
    "RawApiKeyField_112233",
    "RawPasswordField_112233",
    "RawTokenField_112233",
    "RawAuthField_112233",
    "RawCookieField_112233",
    "HeaderAuthSecret_445566",
    "HeaderCookieSecret_445566",
    "InlineBearerSecret_778899",
    "InlineCookieSecret_778899",
    "ProbeHeaderSecret_889900",
    "ProbeCookieSecret_889900",
    "ROOT_ENV_SECRET_BODY_A1",
    "PROD_ENV_SECRET_BODY_B2",
    "SSH_PRIVATE_KEY_BODY_C3",
    "CONFIG_SECRETS_JSON_BODY_D4",
    "PROD_DOTENV_CREATE_SECRET_E5",
    "ED25519_CREATE_SECRET_F6",
    "SECRETS_JSON_CREATE_SECRET_G7",
    "DOTENV_CREATE_SECRET_H8",
    ".env.production",
    "id_ed25519",
    "secrets.json",
)


def _auth_headers(bearer: SecretStr, *, idempotency_key: str | None = None) -> dict[str, str]:
    headers = {
        "Authorization": "Bearer " + bearer.get_secret_value(),
        "X-CloudHelm-Api-Schema": API_SCHEMA,
    }
    if idempotency_key is not None:
        headers["Idempotency-Key"] = idempotency_key
    return headers


def _message_text(msg: dict[str, Any]) -> str:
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


def _parse_messages(messages: list[dict[str, Any]]) -> dict[str, Any]:
    system_prompt = "\n\n".join(
        text for m in messages if m.get("role") in {"system", "developer"} and (text := _message_text(m))
    )
    user_indices = [idx for idx, m in enumerate(messages) if m.get("role") == "user"]
    user_texts = [_message_text(messages[idx]) for idx in user_indices]
    first_user = user_texts[0] if user_texts else ""
    ws_match = _WORKSPACE_ID_RE.search(first_user)

    def _collect(slice_msgs: list[dict[str, Any]]) -> dict[str, tuple[str, dict[str, Any]]]:
        by_id: dict[str, str] = {}
        out: dict[str, tuple[str, dict[str, Any]]] = {}
        for msg in slice_msgs:
            for tc in msg.get("tool_calls") or ():
                by_id[tc["id"]] = tc["function"]["name"]
            if msg.get("role") == "tool":
                cid = msg.get("tool_call_id", "")
                name = by_id.get(cid, "")
                try:
                    parsed = json.loads(msg["content"])
                except Exception:
                    parsed = {"raw": msg.get("content")}
                out[cid] = (name, parsed if isinstance(parsed, dict) else {"value": parsed})
        return out

    last_user_idx = user_indices[-1] if user_indices else -1
    round_by_id = _collect(messages[last_user_idx + 1 :]) if last_user_idx >= 0 else {}
    return {
        "is_subagent": "你是主会话派发的只读子 Agent" in system_prompt or "你是主会话派发的写代码子 Agent" in system_prompt,
        "user_texts": user_texts,
        "last_user": user_texts[-1] if user_texts else "",
        "workspace_id": ws_match.group(1).strip() if ws_match else None,
        "round_by_id": round_by_id,
    }


class _HoldableStream(httpx.AsyncByteStream):
    """先推送首段流式文本，随后挂起等待放行事件或取消信号。"""

    def __init__(
        self,
        model: str,
        first_text: str,
        tail_text: str,
        started_event: threading.Event,
        release_event: threading.Event,
        cancelled_event: threading.Event,
    ) -> None:
        self._model = model
        self._first_text = first_text
        self._tail_text = tail_text
        self._started = started_event
        self._release = release_event
        self._cancelled = cancelled_event

    async def __aiter__(self):
        chunk = {
            "id": f"hold-stream-{int(time.time() * 1000)}",
            "object": "chat.completion.chunk",
            "created": int(time.time()),
            "model": self._model,
        }
        first_frame = {
            **chunk,
            "choices": [{"index": 0, "delta": {"role": "assistant", "content": self._first_text}, "finish_reason": None}],
        }
        yield ("data: " + json.dumps(first_frame, ensure_ascii=False) + "\n\n").encode("utf-8")
        self._started.set()
        try:
            deadline = time.monotonic() + 25.0
            while time.monotonic() < deadline and not self._release.is_set():
                await asyncio.sleep(0.05)
        except asyncio.CancelledError:
            self._cancelled.set()
            raise
        tail_frames = [
            {**chunk, "choices": [{"index": 0, "delta": {"content": self._tail_text}, "finish_reason": None}]},
            {**chunk, "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
            {**chunk, "choices": [], "usage": {"prompt_tokens": 180, "completion_tokens": 30, "total_tokens": 210}},
        ]
        for frame in tail_frames:
            yield ("data: " + json.dumps(frame, ensure_ascii=False) + "\n\n").encode("utf-8")
        yield b"data: [DONE]\n\n"

    async def aclose(self) -> None:
        self._cancelled.set()


class _Step4ScenarioRouter:
    """驱动全部 6 组集成测试的可控模拟流式模型路由器。"""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.dev_env_id: str | None = None
        self.seq = 0
        self.run2_started = threading.Event()
        self.run2_release = threading.Event()
        self.run2_cancelled = threading.Event()
        self.stop_run_started = threading.Event()
        self.stop_run_release = threading.Event()
        self.stop_run_cancelled = threading.Event()
        self.retention_run_started = threading.Event()
        self.retention_run_release = threading.Event()
        self.retention_run_cancelled = threading.Event()

    def _next_id(self, prefix: str) -> str:
        with self.lock:
            self.seq += 1
            return f"{prefix}-{self.seq}"

    async def handle_async(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        model = body["model"]
        parsed = _parse_messages(body["messages"])
        if parsed["is_subagent"]:
            return _sse_text_response(model, "只读子代理已核对仓库结构，无异常。", prompt_tokens=100, completion_tokens=20)

        last_user = parsed["last_user"]
        ws_id = parsed["workspace_id"]
        done_ids = parsed["round_by_id"]

        if "执行场景六活跃清理保护" in last_user:
            return httpx.Response(
                200,
                headers={"Content-Type": "text/event-stream"},
                stream=_HoldableStream(
                    model,
                    "保持运行以验证活跃清理保护……",
                    "活跃保护测试结束。",
                    self.retention_run_started,
                    self.retention_run_release,
                    self.retention_run_cancelled,
                ),
            )
        if "执行场景四停止会话测试" in last_user:
            return httpx.Response(
                200,
                headers={"Content-Type": "text/event-stream"},
                stream=_HoldableStream(
                    model,
                    "正在运行可被外部停止的回合……",
                    "未预期地自然结束了。",
                    self.stop_run_started,
                    self.stop_run_release,
                    self.stop_run_cancelled,
                ),
            )
        if "执行场景四第二轮衔接" in last_user:
            return httpx.Response(
                200,
                headers={"Content-Type": "text/event-stream"},
                stream=_HoldableStream(
                    model,
                    "第二轮开始处理，请稍候……",
                    "第二轮全部处理完毕。",
                    self.run2_started,
                    self.run2_release,
                    self.run2_cancelled,
                ),
            )
        if "执行场景三派生只读子代理" in last_user:
            return self._handle_spawn_readonly_round(model, done_ids)
        if "执行场景二脱敏验证" in last_user:
            return self._handle_redaction_round(model, ws_id, done_ids)
        if "执行场景一工具IO验证" in last_user:
            return self._handle_tool_io_round(model, ws_id, done_ids)

        await asyncio.sleep(0.05)
        return _sse_text_response(
            model,
            "首轮初始化完成，当前工作区已就绪。",
            thinking="确认工作区与任务上下文状态。",
            prompt_tokens=160,
            completion_tokens=28,
        )

    def _handle_tool_io_round(self, model: str, ws_id: str | None, done_ids: dict[str, Any]) -> httpx.Response:
        assert ws_id and self.dev_env_id, (ws_id, self.dev_env_id)
        if CALL_CREATE_NOTES not in done_ids:
            content = "\n".join([
                "export const MODULE_NAME = 'step4-notes';",
                "export function formatNote(title, body) {",
                "  return `[${title}] ${body}`;",
                "}",
                "export const DEFAULT_LIMIT = 20;",
                "export const READY = true;",
            ]) + "\n"
            return _sse_tool_call(model, CALL_CREATE_NOTES, "workspace_create_file", {
                "workspace_id": ws_id,
                "path": "site/src/notes.js",
                "content_utf8": content,
            })
        if CALL_PATCH_INDEX not in done_ids:
            return _sse_tool_call(model, CALL_PATCH_INDEX, "workspace_apply_patch", {
                "workspace_id": ws_id,
                "path": "site/src/index.html",
                "edits": [{
                    "old_text": "    <main>\n      <h2></h2>\n      <p></p>",
                    "new_text": (
                        "    <main>\n"
                        "      <h2>步骤四验收：工具完整 IO 与流式时间线</h2>\n"
                        "      <p>第一行多行补丁正文</p>\n"
                        "      <p>第二行多行补丁新增段落</p>"
                    ),
                }],
            })
        if CALL_SANDBOX_MULTILINE not in done_ids:
            return _sse_tool_call(model, CALL_SANDBOX_MULTILINE, "sandbox_exec", {
                "workspace_id": ws_id,
                "environment_id": self.dev_env_id,
                "argv": ["python3", "-m", "pytest", "-q", "site/tests/test_notes.py"],
                "working_dir": ".",
            })
        if CALL_SANDBOX_HUGE not in done_ids:
            return _sse_tool_call(model, CALL_SANDBOX_HUGE, "sandbox_exec", {
                "workspace_id": ws_id,
                "environment_id": self.dev_env_id,
                "argv": ["python3", "-m", "unittest", "-v"],
                "working_dir": ".",
            })
        return _sse_text_response(
            model,
            "场景一工具调用已全部执行完毕，文件改动与沙箱输出均已记录。",
            thinking="核对创建文件、多行补丁、多行命令与超长输出全部完成。",
            prompt_tokens=320,
            completion_tokens=42,
        )

    def _handle_redaction_round(self, model: str, ws_id: str | None, done_ids: dict[str, Any]) -> httpx.Response:
        assert ws_id and self.dev_env_id, (ws_id, self.dev_env_id)
        if CALL_REDACT_SANDBOX not in done_ids:
            return _sse_tool_call(model, CALL_REDACT_SANDBOX, "sandbox_exec", {
                "workspace_id": ws_id,
                "environment_id": self.dev_env_id,
                "argv": [
                    "echo",
                    "--password", "mypass",
                    "--token=tok1234567890",
                    ".env",
                    ".env.production",
                    ".ssh/id_ed25519",
                    "config/secrets.json",
                    ".env.example",
                ],
                "env": {
                    "API_KEY": "EnvRawApiKey_998877",
                    "PASSWORD": "EnvRawPass_998877",
                    "MAX_OUTPUT_TOKENS": "8192",
                },
                "working_dir": ".",
            })
        if CALL_REDACT_CREATE_DOTENV not in done_ids:
            return _sse_tool_call(model, CALL_REDACT_CREATE_DOTENV, "workspace_create_file", {
                "workspace_id": ws_id,
                "path": ".env",
                "content_utf8": "ROOT_KEY=DOTENV_CREATE_SECRET_H8\n",
            })
        if CALL_REDACT_CREATE_PROD not in done_ids:
            return _sse_tool_call(model, CALL_REDACT_CREATE_PROD, "workspace_create_file", {
                "workspace_id": ws_id,
                "path": ".env.production",
                "content_utf8": "PROD_KEY=PROD_DOTENV_CREATE_SECRET_E5\n",
            })
        if CALL_REDACT_CREATE_SSH not in done_ids:
            return _sse_tool_call(model, CALL_REDACT_CREATE_SSH, "workspace_create_file", {
                "workspace_id": ws_id,
                "path": ".ssh/id_ed25519",
                "content_utf8": "ED25519_CREATE_SECRET_F6\n",
                "create_parents": True,
            })
        if CALL_REDACT_CREATE_SECRETS not in done_ids:
            return _sse_tool_call(model, CALL_REDACT_CREATE_SECRETS, "workspace_create_file", {
                "workspace_id": ws_id,
                "path": "config/secrets.json",
                "content_utf8": '{"secret":"SECRETS_JSON_CREATE_SECRET_G7"}\n',
                "create_parents": True,
            })
        if CALL_REDACT_CREATE_EXAMPLE not in done_ids:
            return _sse_tool_call(model, CALL_REDACT_CREATE_EXAMPLE, "workspace_create_file", {
                "workspace_id": ws_id,
                "path": ".env.example",
                "content_utf8": "EXAMPLE_KEEP_LINE=ok\nAPP_PORT=8080\n",
            })
        if CALL_REDACT_HTTP_PROBE not in done_ids:
            return _sse_tool_call(model, CALL_REDACT_HTTP_PROBE, "workspace_http_probe", {
                "workspace_id": ws_id,
                "environment_id": self.dev_env_id,
                "service": "web",
                "method": "GET",
                "path": "/health",
                "headers": {
                    "Authorization": "Bearer ProbeHeaderSecret_889900",
                    "Cookie": "sid=ProbeCookieSecret_889900",
                    "X-Request-Id": "req-probe-visible-2026",
                },
            })
        return _sse_text_response(
            model,
            "场景二敏感脱敏工具调用已全部结束。",
            thinking="核对全部脱敏探针调用返回完成。",
            prompt_tokens=360,
            completion_tokens=36,
        )

    def _handle_spawn_readonly_round(self, model: str, done_ids: dict[str, Any]) -> httpx.Response:
        spawned = next((res for name, res in done_ids.values() if name == "agent_spawn"), None)
        if spawned is None:
            return _sse_tool_call(model, self._next_id("spawn-ro"), "agent_spawn", {
                "title": "只读核验子代理",
                "goal": "只读复核当前项目目录并汇报结论。",
                "access_mode": "read_only",
                "base_from": "parent_current",
            })
        waited = next((res for name, res in done_ids.values() if name == "agent_wait"), None)
        if waited is None:
            return _sse_tool_call(model, self._next_id("wait-ro"), "agent_wait", {
                "child_session_ids": [spawned["child_session_id"]],
                "mode": "all",
            })
        return _sse_text_response(model, "只读子代理已执行完毕并汇总结论。", prompt_tokens=220, completion_tokens=28)


class _AsyncMockTransport(httpx.AsyncBaseTransport):
    def __init__(self, router: _Step4ScenarioRouter) -> None:
        self._router = router

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        return await self._router.handle_async(request)


def _mock_sandbox_runner(spec, name: str, query, *, expected_manifest_digest: str | None = None) -> dict[str, Any]:
    del spec, expected_manifest_digest
    assert name == "sandbox.exec", name
    argv = list(query.argv)
    if argv[:3] == ["python3", "-m", "pytest"]:
        stdout_lines = [f"stdout-line-{idx:02d}: test_case_{idx} PASSED" for idx in range(1, 15)]
        stderr_lines = [f"stderr-warn-{idx:02d}: deprecation notice {idx}" for idx in range(1, 5)]
        return {
            "status": "ok",
            "exit_code": 0,
            "argv": argv,
            "stdout": "\n".join(stdout_lines) + "\n",
            "stderr": "\n".join(stderr_lines) + "\n",
        }
    if argv[:3] == ["python3", "-m", "unittest"]:
        huge_stdout = "".join(f"huge-stdout-row-{i:04d}: {'A' * 64}\n" for i in range(950))
        huge_stderr = "".join(f"huge-stderr-row-{i:04d}: {'B' * 48}\n" for i in range(200))
        assert len(huge_stdout.encode("utf-8")) > 70_000
        return {
            "status": "ok",
            "exit_code": 0,
            "argv": argv,
            "stdout": huge_stdout,
            "stderr": huge_stderr,
        }
    if argv and argv[0] == "echo":
        return {
            "status": "ok",
            "exit_code": 0,
            "api_key": "RawApiKeyField_112233",
            "password": "RawPasswordField_112233",
            "token": "RawTokenField_112233",
            "authorization": "Bearer RawAuthField_112233",
            "cookie": "sid=RawCookieField_112233",
            "max_output_tokens": 8192,
            "headers": {
                "Authorization": "Bearer HeaderAuthSecret_445566",
                "Cookie": "sessionid=HeaderCookieSecret_445566",
                "X-Request-Id": "req-keep-visible-2026",
            },
            "files": [".env", ".env.production", ".ssh/id_ed25519", "config/secrets.json", ".env.example"],
            "env_file": {"path": ".env", "content": "ROOT_ENV_SECRET_BODY_A1"},
            "prod_env_file": {"path": ".env.production", "content_utf8": "PROD_ENV_SECRET_BODY_B2"},
            "ssh_key_file": {"path": ".ssh/id_ed25519", "content": "SSH_PRIVATE_KEY_BODY_C3"},
            "secrets_json_file": {"path": "config/secrets.json", "content": "CONFIG_SECRETS_JSON_BODY_D4"},
            "example_file": {"path": ".env.example", "content": "APP_PORT=8080\nPUBLIC_MODE=true"},
            "stdout": (
                "connecting with sk-testSecretKey1234567890\n"
                "login password=SuperSecretPass!99\n"
                "template=.env.example\n"
                "max_output_tokens=8192\n"
            ),
            "stderr": (
                "Authorization: Bearer InlineBearerSecret_778899\n"
                "Cookie: sid=InlineCookieSecret_778899\n"
            ),
        }
    raise AssertionError(f"未预期的 sandbox_exec 命令：{argv}")


def _build_dev_env_observation(
    *,
    environment_id: str,
    binding: WorkspaceBinding,
    storage_ref: DevelopmentStorageRef,
    manifest_digest: str,
) -> WorkspaceDevelopmentEnvironmentObservation:
    obs_id = uuid4().hex
    runner = WorkspaceDevelopmentRunnerIdentity(
        runner_id="step4-test-runner",
        runner_generation=1,
        observation_id=obs_id,
        observation_digest="sha256:" + hashlib.sha256(obs_id.encode("ascii")).hexdigest(),
        observed_at=datetime.now(UTC),
    )
    runtime_fact = WorkspaceDevelopmentRuntimeFact(
        status="running",
        process_id="proc-step4-sandbox-1",
        runner=runner,
        binding=binding,
        source_manifest_digest=manifest_digest,
    )
    return WorkspaceDevelopmentEnvironmentObservation(
        environment_id=environment_id,
        operation_id="workspace-dev-env-prepare-" + uuid4().hex,
        request_digest="sha256:" + hashlib.sha256(environment_id.encode("ascii")).hexdigest(),
        profile_revision="container-dev-r1",
        binding=binding,
        storage_ref=storage_ref,
        source_manifest_digest=manifest_digest,
        state="ready",
        runtime_fact=runtime_fact,
    )


def _seed_ready_dev_environment(admin_engine, hub, task_id: str, session_id: str) -> str:
    """为主工作区写入一条满足全部表约束的 ready 开发环境记录，供 sandbox_exec 真实走完网关链路。"""
    with hub.api.control.connect() as db:
        work_item_id = db.scalar(select(agent_sessions.c.work_item_id).where(agent_sessions.c.session_id == session_id))
        ws_id = db.scalar(select(current_workspaces.c.workspace_id).where(
            current_workspaces.c.task_id == task_id,
            current_workspaces.c.work_item_id == work_item_id,
        ))
    assert ws_id is not None, f"未找到工作区：{task_id}"
    ws_stat = workspace_status(hub, ws_id)
    binding = ws_stat.binding
    manifest_digest = ws_stat.current_manifest_digest
    storage_ref = DevelopmentStorageRef(
        storage_id="dev-storage-" + uuid4().hex,
        instance_revision=uuid4().hex,
        purpose="workspace",
    )
    env_id = "dev-env-" + uuid4().hex
    obs = _build_dev_env_observation(
        environment_id=env_id,
        binding=binding,
        storage_ref=storage_ref,
        manifest_digest=manifest_digest,
    )
    with UnitOfWork(admin_engine) as uow:
        cmd_env, auth_env = _save_seed_command(uow, hub.actor, PROJECT, "seed-dev-env-r1", env_id)
        uow.connection.execute(insert(workspace_development_environments).values(
            environment_id=env_id,
            project_id=binding.project_id,
            task_id=binding.task_id,
            workspace_id=binding.workspace_id,
            work_item_id=binding.work_item_id,
            owner_user_id=binding.owner_user_id,
            source_id=binding.source_id,
            source_revision=binding.source_revision,
            workspace_revision=binding.workspace_revision,
            write_generation=binding.write_generation,
            binding_json=binding.model_dump(mode="json"),
            binding_digest=workspace_metadata_digest(binding),
            profile_revision="container-dev-r1",
            storage_ref_json=storage_ref.model_dump(mode="json"),
            source_manifest_digest=manifest_digest,
            data_generation=0,
            environment_revision=1,
            state="ready",
            runtime_fact_json=obs.runtime_fact.model_dump(mode="json"),
            created_by_command_id=cmd_env.command_id,
            authorization_decision_id=auth_env.decision_id,
        ))
    return env_id


def _setup_project(hub) -> RegisteredGitSource:
    repo = hub.directory / "step4-site"
    export(repo, "static-site", "site")
    export(repo, "static-site/delivery")
    start(repo)
    git(repo, "branch", "dev", "main")
    source = _import(hub, repo)
    config = UpsertModelConfigRequest(
        config_id="step4-models",
        display_name="步骤四集成测试模型",
        auth_mode="none",
        base_url="https://offline.invalid/v1",
        default_model_name=MODEL_PRIMARY,
        set_as_default=True,
        models=({
            "model_id": MODEL_PRIMARY,
            "context_window_tokens": 128_000,
            "max_output_tokens": 8192,
            "pricing": {"basis": "free"},
        },),
    )
    code, saved = ModelConfigApplication(hub.api.normal, hub.api.control).upsert_config(
        hub.actor, config, project_id=PROJECT, idempotency_key="cfg-step4-models",
    )
    assert code == 201, saved.code
    return source.source_ref


def _create_task(hub, source_ref, *, title: str, goal: str, key: str):
    with hub.api.normal.connect() as db:
        rev = db.scalar(select(projects.c.revision).where(projects.c.project_id == PROJECT))
    body = CreateProjectTask(
        title=title,
        goal=goal,
        budget={"amount": "5", "currency": "USD"},
        expected_project_revision=rev,
        source_ref=source_ref,
        resource_policy="project-development",
        human_test="disabled",
    )
    return create_project_task(hub.agents, hub.actor, PROJECT, body, key)


@contextmanager
def _running_stack(fixture, hub, router: _Step4ScenarioRouter):
    """启动真实 Hub Worker（DBOS + 工程执行器）与真实 Hub API（Uvicorn + PostgresNotificationHub）。"""
    runtime = import_module("services.hub-worker.runtime")
    worker_notifier = PostgresNotificationHub(
        fixture.settings("worker").url.get_secret_value(),
        application_name="cloudhelm_step4_worker_notify",
    )
    api_notifier = PostgresNotificationHub(
        fixture.settings("api").url.get_secret_value(),
        application_name="cloudhelm_step4_api_notify",
    )

    def _sync_dev_env(spec, environment: dict[str, Any]) -> WorkspaceDevelopmentEnvironmentObservation:
        ws_stat = workspace_status(hub, spec.binding.workspace_id)
        return _build_dev_env_observation(
            environment_id=environment["environment_id"],
            binding=spec.binding,
            storage_ref=DevelopmentStorageRef.model_validate(environment["storage_ref_json"]),
            manifest_digest=ws_stat.current_manifest_digest,
        )

    with engineering(hub) as executor, ExitStack() as stack:
        stack.callback(worker_notifier.close)
        stack.callback(api_notifier.close)
        system = create_engine_from_settings(fixture.settings("worker"), purpose="dbos")
        stack.callback(system.dispose)
        executor.registry.storage.observe = lambda: None
        executor._development.registered_readers = lambda binding: ()
        executor.resources._configuration = lambda: (SimpleNamespace(executor_instance_id="step4-check"), None)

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
            workspace_sandbox_runner=_mock_sandbox_runner,
            sync_workspace_environment=_sync_dev_env,
            engineering_registration=executor.registry.registration,
            notification_hub=worker_notifier,
            subagent_bridge=executor.subagent_bridge(),
        )
        turn = partial(application.run_turn, transport=_AsyncMockTransport(router))
        stack.enter_context(patch.object(application, "run_turn", turn))
        stack.enter_context(patch("modules.execution.process_inventory._container_ids", lambda: ()))
        stack.enter_context(patch.multiple(runtime, WORKER_QUEUES=QUEUES, MAINTENANCE_SCHEDULES={}))
        stack.enter_context(patch.object(hub.agents, "engineering_registration", executor.registry.registration))
        stack.enter_context(patch.object(registry, "EngineeringRegistry", return_value=executor.registry))
        stack.callback(DBOS.destroy, destroy_registry=True, workflow_completion_timeout_sec=5)
        stack.callback(router.run2_release.set)
        stack.callback(router.stop_run_release.set)
        stack.callback(router.retention_run_release.set)
        runtime._start_dbos(tasks_app, system, fixture.baseline.installation_id, executor, agents)

        hub_port = reserve_free_port()
        app = import_module("services.hub-api.app").create_app()
        app.state.runtime = SimpleNamespace(
            pools=hub.api,
            client=hub.client,
            projects=ProjectApplication(hub.api.normal),
            tasks=hub.tasks,
            agents=hub.agents,
            queries=QueryApplication(hub.api.normal, SYNC_EPOCH),
            notifier=api_notifier,
            sync_epoch=SYNC_EPOCH,
            preview_environments=SimpleNamespace(
                installation=SimpleNamespace(
                    management_origin=f"http://127.0.0.1:{hub_port}",
                    preview_domain="preview.invalid",
                ),
            ),
        )
        base_url, _, server, server_thread = start_uvicorn(app, port=hub_port)
        stack.callback(stop_uvicorn, server, server_thread)
        yield base_url, executor


def _wait_primary_session(hub, task_id: str, timeout: float = 45.0) -> str:
    def _check():
        with hub.api.control.connect() as db:
            return db.scalar(select(agent_sessions.c.session_id).where(
                agent_sessions.c.task_id == task_id,
                agent_sessions.c.session_kind == "primary",
                agent_sessions.c.deleted_at.is_(None),
            ).limit(1))

    return _wait_until(_check, timeout=timeout, label=f"primary_session_{task_id}")


def _wait_session_state(
    hub,
    session_id: str,
    *,
    expected_state: str = "waiting_input",
    min_version: int = 1,
    timeout: float = 45.0,
) -> dict[str, Any]:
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
            if row["state"] == expected_state and row["version"] >= min_version:
                return dict(row)
            if row["state"] == "failed" and expected_state != "failed":
                raise AssertionError(f"session_{session_id}_failed: {_diag()}")
        return None

    return _wait_until(_check, timeout=timeout, label=f"session_{session_id}_{expected_state}", on_timeout=_diag)


def _http_task_guard(http: httpx.Client, task_id: str, bearer: SecretStr) -> dict[str, int]:
    resp = http.get(f"/api/tasks/{task_id}", headers=_auth_headers(bearer))
    assert resp.status_code == 200, (resp.status_code, resp.text)
    body = resp.json()
    return {
        "expected_version": body["version"],
        "expected_control_revision": body["control_revision"],
        "expected_input_validity_revision": body["input_validity_revision"],
    }


def _http_send_message(
    http: httpx.Client,
    task_id: str,
    session_id: str,
    bearer: SecretStr,
    *,
    content: str,
    mode: str = "queue",
    key: str,
) -> tuple[int, dict[str, Any]]:
    payload = {**_http_task_guard(http, task_id, bearer), "content": content, "mode": mode}
    resp = http.post(
        f"/api/tasks/{task_id}/agent-sessions/{session_id}/messages",
        headers=_auth_headers(bearer, idempotency_key=key),
        json=payload,
    )
    return resp.status_code, resp.json()


def _collect_all_timeline_pages(
    http: httpx.Client, task_id: str, session_id: str, bearer: SecretStr, *, limit: int = 2,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], int]:
    """按游标分页完整拉取时间线，返回 (全部记录, 最后一页 pending_inputs, 翻页次数)。"""
    items: list[dict[str, Any]] = []
    pending_inputs: list[dict[str, Any]] = []
    after = 0
    pages = 0
    while True:
        resp = http.get(
            f"/api/tasks/{task_id}/agent-sessions/{session_id}/timeline",
            headers=_auth_headers(bearer),
            params={"after": after, "limit": limit},
        )
        assert resp.status_code == 200, (resp.status_code, resp.text)
        body = resp.json()
        pages += 1
        page_items = body["items"]
        items.extend(page_items)
        pending_inputs = body["pending_inputs"]
        if not body["has_more"]:
            assert body["next_cursor"] is None, body
            break
        assert body["next_cursor"] is not None and page_items, body
        assert body["next_cursor"] == page_items[-1]["turn_seq"], body
        after = body["next_cursor"]
        assert pages <= 200, "时间线分页循环超出预期上限"
    return items, pending_inputs, pages


def _read_initial_stream_snapshot(
    http: httpx.Client, task_id: str, session_id: str, bearer: SecretStr, *, after: int = 0,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """读取会话 SSE 初始快照（首轮 chunk 帧与首条 status 帧）。"""
    chunks: list[dict[str, Any]] = []
    status_frame: dict[str, Any] | None = None
    with http.stream(
        "GET",
        f"/api/tasks/{task_id}/agent-sessions/{session_id}/stream",
        headers=_auth_headers(bearer),
        params={"after": after},
    ) as resp:
        assert resp.status_code == 200, resp.status_code
        for ev_name, payload in iter_sse_events(resp):
            if ev_name == "chunk":
                chunks.append(payload)
            elif ev_name == "status":
                status_frame = payload
                break
    assert status_frame is not None, "未能从会话 SSE 读取首条 status 帧"
    return chunks, status_frame


def _verify_group1_tool_io(
    http: httpx.Client,
    hub,
    admin_engine,
    router: _Step4ScenarioRouter,
    task_id: str,
    session_id: str,
    owner_bearer: SecretStr,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """场景 1：工具完整 IO 落盘、改文件 Diff、命令多行 stdout/stderr 与超长裁剪。"""
    session_row = _wait_session_state(hub, session_id, min_version=1)
    router.dev_env_id = _seed_ready_dev_environment(admin_engine, hub, task_id, session_id)

    code, res = _http_send_message(
        http, task_id, session_id, owner_bearer,
        content="执行场景一工具IO验证",
        key="step4-g1-send",
    )
    assert code == 202 and res["state"] == "started", (code, res)
    session_row = _wait_session_state(hub, session_id, min_version=session_row["version"] + 1)

    def _get_tool(call_id: str) -> dict[str, Any]:
        resp = http.get(
            f"/api/tasks/{task_id}/agent-sessions/{session_id}/tools/{call_id}",
            headers=_auth_headers(owner_bearer),
        )
        assert resp.status_code == 200, (call_id, resp.status_code, resp.text)
        return resp.json()

    # 1a. workspace_create_file -> display_kind="diff"
    create_io = _get_tool(CALL_CREATE_NOTES)
    assert create_io["display_kind"] == "diff", create_io
    assert create_io["action"] == "workspace.create_file" and create_io["ok"] is True, create_io
    assert create_io["truncated"] is False, create_io
    assert create_io["arguments"]["path"] == "site/src/notes.js", create_io["arguments"]
    assert "export function formatNote(title, body)" in create_io["arguments"]["content_utf8"], create_io["arguments"]
    assert create_io["output"]["status"] == "applied", create_io["output"]
    assert create_io["output"]["lines_added"] == 6 and create_io["output"]["lines_removed"] == 0, create_io["output"]

    # 1b. workspace_apply_patch -> display_kind="diff"
    patch_io = _get_tool(CALL_PATCH_INDEX)
    assert patch_io["display_kind"] == "diff", patch_io
    assert patch_io["action"] == "workspace.apply_patch" and patch_io["ok"] is True, patch_io
    assert patch_io["truncated"] is False, patch_io
    assert patch_io["arguments"]["path"] == "site/src/index.html", patch_io["arguments"]
    edits = patch_io["arguments"]["edits"]
    assert isinstance(edits, list) and len(edits) == 1, edits
    assert "    <main>\n      <h2></h2>\n      <p></p>" in edits[0]["old_text"], edits
    assert "第二行多行补丁新增段落" in edits[0]["new_text"], edits
    assert patch_io["output"]["status"] == "applied", patch_io["output"]
    assert patch_io["output"]["lines_added"] > 0 and patch_io["output"]["lines_removed"] > 0, patch_io["output"]

    # 1c. sandbox_exec 多行 stdout（14 行）与多行 stderr（4 行）
    multi_io = _get_tool(CALL_SANDBOX_MULTILINE)
    assert multi_io["display_kind"] == "terminal", multi_io
    assert multi_io["action"] == "sandbox.exec" and multi_io["ok"] is True, multi_io
    assert multi_io["truncated"] is False, multi_io
    assert multi_io["arguments"]["argv"] == ["python3", "-m", "pytest", "-q", "site/tests/test_notes.py"], multi_io
    stdout_lines = multi_io["output"]["stdout"].strip().splitlines()
    stderr_lines = multi_io["output"]["stderr"].strip().splitlines()
    assert len(stdout_lines) == 14 and stdout_lines[-1].startswith("stdout-line-14:"), stdout_lines
    assert len(stderr_lines) == 4 and stderr_lines[-1].startswith("stderr-warn-04:"), stderr_lines

    # 1d. 超长 > 64 KiB 输出 -> truncated=True 且正常落盘与读取
    huge_io = _get_tool(CALL_SANDBOX_HUGE)
    assert huge_io["display_kind"] == "terminal" and huge_io["truncated"] is True, huge_io
    assert huge_io["ok"] is True, huge_io
    assert len(huge_io["output"]["stdout"]) > 1000 and len(huge_io["output"]["stderr"]) > 200, huge_io["output"]

    # 1e. 核对时间线与流式帧中的工具事件均携带 has_full_io == True
    timeline_items, _, _ = _collect_all_timeline_pages(http, task_id, session_id, owner_bearer, limit=50)
    tool_turns = {
        item["tool_call_id"]: item for item in timeline_items if item["kind"] == "tool_call" and item["tool_call_id"]
    }
    expected_calls = (CALL_CREATE_NOTES, CALL_PATCH_INDEX, CALL_SANDBOX_MULTILINE, CALL_SANDBOX_HUGE)
    for cid in expected_calls:
        assert cid in tool_turns, f"时间线缺少工具调用 {cid}"
        assert tool_turns[cid]["payload"].get("has_full_io") is True, tool_turns[cid]

    stream_chunks, _ = _read_initial_stream_snapshot(http, task_id, session_id, owner_bearer, after=0)
    for cid in expected_calls:
        call_frames = [
            f for f in stream_chunks
            if f["kind"] == "tool_call" and f.get("tool_call_id") == cid and f.get("tool_status") == "executing"
        ]
        result_frames = [
            f for f in stream_chunks
            if f["kind"] == "tool_result" and f.get("tool_call_id") == cid
        ]
        assert call_frames and all(f.get("has_full_io") is True for f in call_frames), (cid, call_frames)
        assert result_frames and all(f.get("has_full_io") is True for f in result_frames), (cid, result_frames)

    return session_row, {
        "create_lines_added": create_io["output"]["lines_added"],
        "patch_lines_added": patch_io["output"]["lines_added"],
        "patch_lines_removed": patch_io["output"]["lines_removed"],
        "terminal_stdout_lines": len(stdout_lines),
        "terminal_stderr_lines": len(stderr_lines),
        "huge_truncated": huge_io["truncated"],
    }


def _assert_no_secret_leaks(source_name: str, serialized_text: str) -> None:
    for marker in _SENSITIVE_MARKERS:
        assert marker not in serialized_text, f"{source_name} 泄露了敏感明文或路径：{marker}"
    # 排除 workspace_edits.py 固定提示语中的举例字样，仅校验真实路径或输入输出中的裸 .env。
    filtered = serialized_text.replace("（如 .env、密钥或受保护配置）", "")
    match = _BARE_DOTENV_RE.search(filtered)
    assert match is None, (
        f"{source_name} 泄露了独立 .env 路径：{filtered[max(0, match.start() - 40): match.end() + 40]}"
    )


def _verify_group2_redaction(
    http: httpx.Client,
    hub,
    task_id: str,
    session_id: str,
    owner_bearer: SecretStr,
    prev_version: int,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """场景 2：API Key、密码、Token、Cookie、Headers、CLI argv 与敏感路径负向脱敏 + 白名单保护。"""
    code, res = _http_send_message(
        http, task_id, session_id, owner_bearer,
        content="执行场景二脱敏验证",
        key="step4-g2-send",
    )
    assert code == 202 and res["state"] == "started", (code, res)
    session_row = _wait_session_state(hub, session_id, min_version=prev_version + 1)

    redaction_call_ids = (
        CALL_REDACT_SANDBOX,
        CALL_REDACT_CREATE_DOTENV,
        CALL_REDACT_CREATE_PROD,
        CALL_REDACT_CREATE_SSH,
        CALL_REDACT_CREATE_SECRETS,
        CALL_REDACT_CREATE_EXAMPLE,
        CALL_REDACT_HTTP_PROBE,
    )
    tool_views: dict[str, dict[str, Any]] = {}
    for cid in redaction_call_ids:
        resp = http.get(
            f"/api/tasks/{task_id}/agent-sessions/{session_id}/tools/{cid}",
            headers=_auth_headers(owner_bearer),
        )
        assert resp.status_code == 200, (cid, resp.status_code, resp.text)
        tool_views[cid] = resp.json()

    # 1) 全量 HTTP 接口面脱敏校验：/tools/{id}、/timeline、/stream
    _assert_no_secret_leaks("HTTP /tools", json.dumps(tool_views, ensure_ascii=False))
    timeline_items, pending_inputs, _ = _collect_all_timeline_pages(http, task_id, session_id, owner_bearer, limit=100)
    _assert_no_secret_leaks(
        "HTTP /timeline",
        json.dumps({"items": timeline_items, "pending_inputs": pending_inputs}, ensure_ascii=False),
    )
    stream_chunks, stream_status = _read_initial_stream_snapshot(http, task_id, session_id, owner_bearer, after=0)
    _assert_no_secret_leaks(
        "HTTP /stream",
        json.dumps({"chunks": stream_chunks, "status": stream_status}, ensure_ascii=False),
    )

    # 2) 全量数据库三表脱敏校验：agent_tool_io、agent_session_turns、agent_run_stream_chunks
    with hub.api.control.connect() as db:
        io_rows = [
            dict(r) for r in db.execute(select(agent_tool_io).where(
                agent_tool_io.c.session_id == session_id,
            )).mappings().all()
        ]
        turn_rows = [
            dict(r) for r in db.execute(select(agent_session_turns).where(
                agent_session_turns.c.session_id == session_id,
            )).mappings().all()
        ]
        run_ids = list(db.scalars(select(agent_runs.c.run_id).where(agent_runs.c.session_id == session_id)).all())
        chunk_rows = [
            dict(r) for r in db.execute(select(agent_run_stream_chunks).where(
                agent_run_stream_chunks.c.run_id.in_(run_ids),
            )).mappings().all()
        ]
    _assert_no_secret_leaks("DB agent_tool_io", json.dumps(io_rows, ensure_ascii=False, default=str))
    _assert_no_secret_leaks("DB agent_session_turns", json.dumps(turn_rows, ensure_ascii=False, default=str))
    _assert_no_secret_leaks("DB agent_run_stream_chunks", json.dumps(chunk_rows, ensure_ascii=False, default=str))

    # 3) 正向校验：合法非敏感字段完整保留不被误杀，敏感字段明确替换为脱敏标记
    sb_view = tool_views[CALL_REDACT_SANDBOX]
    sb_args = sb_view["arguments"]
    sb_out = sb_view["output"]
    assert sb_args["argv"] == [
        "echo",
        "--password", "[REDACTED]",
        "--token=[REDACTED]",
        "[REDACTED_PATH]",
        "[REDACTED_PATH]",
        "[REDACTED_PATH]",
        "[REDACTED_PATH]",
        ".env.example",
    ], sb_args["argv"]
    assert sb_args["env"]["API_KEY"] == "[REDACTED]" and sb_args["env"]["PASSWORD"] == "[REDACTED]", sb_args["env"]
    assert sb_args["env"]["MAX_OUTPUT_TOKENS"] == "8192", sb_args["env"]

    for secret_key in ("api_key", "password", "token", "authorization", "cookie"):
        assert sb_out[secret_key] == "[REDACTED]", (secret_key, sb_out[secret_key])
    assert sb_out["max_output_tokens"] == 8192, sb_out
    assert sb_out["headers"]["Authorization"] == "[REDACTED]", sb_out["headers"]
    assert sb_out["headers"]["Cookie"] == "[REDACTED]", sb_out["headers"]
    assert sb_out["headers"]["X-Request-Id"] == "req-keep-visible-2026", sb_out["headers"]
    assert sb_out["files"] == [
        "[REDACTED_PATH]", "[REDACTED_PATH]", "[REDACTED_PATH]", "[REDACTED_PATH]", ".env.example",
    ], sb_out["files"]
    assert sb_out["env_file"] == {"path": "[REDACTED_PATH]", "content": "[REDACTED]"}, sb_out["env_file"]
    assert sb_out["prod_env_file"] == {"path": "[REDACTED_PATH]", "content_utf8": "[REDACTED]"}, sb_out["prod_env_file"]
    assert sb_out["ssh_key_file"] == {"path": "[REDACTED_PATH]", "content": "[REDACTED]"}, sb_out["ssh_key_file"]
    assert sb_out["secrets_json_file"] == {"path": "[REDACTED_PATH]", "content": "[REDACTED]"}, sb_out["secrets_json_file"]
    assert sb_out["example_file"]["path"] == ".env.example", sb_out["example_file"]
    assert sb_out["example_file"]["content"] == "APP_PORT=8080\nPUBLIC_MODE=true", sb_out["example_file"]
    assert ".env.example" in sb_out["stdout"] and "max_output_tokens=8192" in sb_out["stdout"], sb_out["stdout"]

    for sensitive_cid in (
        CALL_REDACT_CREATE_DOTENV,
        CALL_REDACT_CREATE_PROD,
        CALL_REDACT_CREATE_SSH,
        CALL_REDACT_CREATE_SECRETS,
    ):
        view = tool_views[sensitive_cid]
        assert view["arguments"]["path"] == "[REDACTED_PATH]", (sensitive_cid, view["arguments"])
        assert view["arguments"]["content_utf8"] == "[REDACTED]", (sensitive_cid, view["arguments"])

    example_view = tool_views[CALL_REDACT_CREATE_EXAMPLE]
    assert example_view["arguments"]["path"] == ".env.example", example_view["arguments"]
    assert "EXAMPLE_KEEP_LINE=ok" in example_view["arguments"]["content_utf8"], example_view["arguments"]

    probe_view = tool_views[CALL_REDACT_HTTP_PROBE]
    assert probe_view["arguments"]["headers"]["Authorization"] == "[REDACTED]", probe_view["arguments"]
    assert probe_view["arguments"]["headers"]["Cookie"] == "[REDACTED]", probe_view["arguments"]
    assert probe_view["arguments"]["headers"]["X-Request-Id"] == "req-probe-visible-2026", probe_view["arguments"]

    return session_row, {
        "checked_tool_calls": len(redaction_call_ids),
        "db_tool_io_rows": len(io_rows),
        "db_turn_rows": len(turn_rows),
        "db_chunk_rows": len(chunk_rows),
        "preserved_whitelist": ["max_output_tokens", ".env.example", "X-Request-Id"],
    }


def _verify_group3_timeline_routes_and_task_summary(
    http: httpx.Client,
    hub,
    task_id: str,
    session_id: str,
    owner_bearer: SecretStr,
    prev_version: int,
) -> dict[str, Any]:
    """场景 3：旧路由下线、时间线游标分页以及项目任务列表变更统计与子代理计数回填。"""
    # 3a. 派生一个真实只读子代理，确保 TaskSummaryItem.subagent_count >= 1
    code, res = _http_send_message(
        http, task_id, session_id, owner_bearer,
        content="执行场景三派生只读子代理",
        key="step4-g3-spawn-sub",
    )
    assert code == 202 and res["state"] == "started", (code, res)
    # 主会话发 agent_wait 挂起（+1），子代理结束后自动唤醒收尾（+2）
    _wait_session_state(hub, session_id, min_version=prev_version + 2, timeout=60.0)

    # 3b. 旧路由下线校验
    with hub.api.control.connect() as db:
        any_run_id = db.scalar(
            select(agent_runs.c.run_id).where(agent_runs.c.session_id == session_id).limit(1)
        )
    assert any_run_id is not None
    guard_body = _http_task_guard(http, task_id, owner_bearer)
    old_start = http.post(
        f"/api/tasks/{task_id}/agent-runs",
        headers=_auth_headers(owner_bearer, idempotency_key="legacy-start"),
        json={**guard_body, "work_item_id": "wi-dummy"},
    )
    old_cancel = http.post(
        f"/api/tasks/{task_id}/agent-runs/{any_run_id}/cancel",
        headers=_auth_headers(owner_bearer, idempotency_key="legacy-cancel"),
        json=guard_body,
    )
    old_stream = http.get(
        f"/api/tasks/{task_id}/agent-runs/{any_run_id}/stream",
        headers=_auth_headers(owner_bearer),
    )
    assert old_start.status_code in {404, 405}, (old_start.status_code, old_start.text)
    assert old_cancel.status_code in {404, 405}, (old_cancel.status_code, old_cancel.text)
    assert old_stream.status_code in {404, 405}, (old_stream.status_code, old_stream.text)

    # 3c. 时间线游标分页（limit=2 连续翻到底部）
    paged_items, paged_pending, page_count = _collect_all_timeline_pages(
        http, task_id, session_id, owner_bearer, limit=2,
    )
    full_resp = http.get(
        f"/api/tasks/{task_id}/agent-sessions/{session_id}/timeline",
        headers=_auth_headers(owner_bearer),
        params={"after": 0, "limit": 256},
    )
    assert full_resp.status_code == 200, full_resp.text
    full_items = full_resp.json()["items"]
    seqs = [item["turn_seq"] for item in paged_items]
    assert page_count >= 5, page_count
    assert seqs == sorted(seqs) and len(seqs) == len(set(seqs)), seqs
    assert seqs == [item["turn_seq"] for item in full_items], "分页拼接结果与单页全量结果不一致"
    kinds = {item["kind"] for item in paged_items}
    assert {"user_message", "thinking", "tool_call", "assistant_text"} <= kinds, kinds
    assert isinstance(paged_pending, list), paged_pending

    # 3d. 项目任务列表回填 changed_files_count / lines_added / lines_removed / subagent_count
    tasks_resp = http.get(f"/api/projects/{PROJECT}/tasks", headers=_auth_headers(owner_bearer))
    assert tasks_resp.status_code == 200, (tasks_resp.status_code, tasks_resp.text)
    task_items = tasks_resp.json()["items"]
    summary_item = next((item for item in task_items if item["task_id"] == task_id), None)
    assert summary_item is not None, task_items
    assert summary_item["changed_files_count"] >= 2, summary_item
    assert summary_item["lines_added"] > 0, summary_item
    assert summary_item["lines_removed"] > 0, summary_item
    assert summary_item["subagent_count"] >= 1, summary_item
    assert summary_item["active_subagent_count"] == 0, summary_item

    return {
        "legacy_statuses": {
            "post_agent_runs": old_start.status_code,
            "post_cancel": old_cancel.status_code,
            "get_run_stream": old_stream.status_code,
        },
        "timeline_pages": page_count,
        "timeline_total_items": len(paged_items),
        "task_summary": {
            "changed_files_count": summary_item["changed_files_count"],
            "lines_added": summary_item["lines_added"],
            "lines_removed": summary_item["lines_removed"],
            "subagent_count": summary_item["subagent_count"],
        },
    }


def _verify_group4_session_sse_and_stop(
    base_url: str,
    http: httpx.Client,
    hub,
    source_ref: RegisteredGitSource,
    router: _Step4ScenarioRouter,
    owner_bearer: SecretStr,
) -> tuple[str, str, dict[str, Any]]:
    """场景 4：单条会话级 SSE 跨 Run 衔接、输入队列双频道实时唤醒与停止会话接口。"""
    created = _create_task(
        hub, source_ref,
        title="会话流跨 Run 衔接任务",
        goal="验证单条会话级 SSE 跨越多个 Run 持续推送、输入队列变更实时唤醒以及停止会话。",
        key="step4-task-stream",
    )
    task_id = created.task.task_id
    session_id = _wait_primary_session(hub, task_id)

    # 先等 Run 1 完成进入 waiting_input，再从 after=0 打开会话级 SSE：
    # 立即回放 Run 1 的 chunk 帧与 status(waiting_input)，确认不发 done 且保持长连接。
    srow_r1 = _wait_session_state(hub, session_id, min_version=1)
    with hub.api.control.connect() as db:
        r1_runs = list(db.scalars(
            select(agent_runs.c.run_id)
            .where(agent_runs.c.session_id == session_id)
            .order_by(agent_runs.c.created_at.asc(), agent_runs.c.run_id.asc())
        ).all())
    assert r1_runs, "首轮 Run 未落库"
    run1_id = r1_runs[-1]

    sse_events: list[tuple[str, dict[str, Any], float]] = []
    sse_lock = threading.Lock()
    saw_r1_waiting = threading.Event()
    saw_q_added = threading.Event()
    saw_q_updated = threading.Event()
    saw_q_deleted = threading.Event()
    saw_r2_waiting = threading.Event()
    stop_consume = threading.Event()
    expected_q_id: list[str | None] = [None]
    expected_run2_id: list[str | None] = [None]
    sse_error: list[BaseException] = []

    def _consume_session_sse() -> None:
        try:
            with httpx.Client(base_url=base_url, timeout=30.0, trust_env=False) as s_http:
                with s_http.stream(
                    "GET",
                    f"/api/tasks/{task_id}/agent-sessions/{session_id}/stream",
                    headers=_auth_headers(owner_bearer),
                    params={"after": 0},
                ) as resp:
                    assert resp.status_code == 200, resp.status_code
                    for ev_name, payload in iter_sse_events(resp):
                        now = time.perf_counter()
                        with sse_lock:
                            sse_events.append((ev_name, payload, now))
                        if ev_name == "status":
                            if payload.get("state") == "waiting_input" and payload.get("run_id") == run1_id:
                                saw_r1_waiting.set()
                            pending = payload.get("pending_inputs") or []
                            qid = expected_q_id[0]
                            if qid is not None:
                                match = next((item for item in pending if item.get("input_id") == qid), None)
                                if match is not None and match.get("content") == "排队原消息-v1":
                                    saw_q_added.set()
                                if match is not None and match.get("content") == "排队修改后消息-v2":
                                    saw_q_updated.set()
                                if saw_q_updated.is_set() and match is None and payload.get("pending_input_count") == 0:
                                    saw_q_deleted.set()
                            r2id = expected_run2_id[0]
                            if r2id is not None and payload.get("run_id") == r2id and payload.get("state") == "waiting_input":
                                saw_r2_waiting.set()
                                break
                        if stop_consume.is_set():
                            break
        except BaseException as exc:
            sse_error.append(exc)

    sse_thread = threading.Thread(target=_consume_session_sse, daemon=True)
    sse_thread.start()
    assert saw_r1_waiting.wait(timeout=8.0), f"未收到 Run 1 waiting_input 状态帧：{sse_events}"
    # 停顿确认停在 waiting_input 后不会收到 done 且连接持续打开
    time.sleep(0.35)
    assert sse_thread.is_alive(), f"Run 1 进入 waiting_input 后 SSE 连接被意外中断：{sse_events}"
    with sse_lock:
        assert not any(ev == "done" for ev, _, _ in sse_events), f"waiting_input 时绝不应发送 done：{sse_events}"

    # 在同一条 SSE 连接保持打开期间发送第二轮消息触发 Run 2
    router.run2_started.clear()
    router.run2_release.clear()
    router.run2_cancelled.clear()
    r2_code, r2_res = _http_send_message(
        http, task_id, session_id, owner_bearer,
        content="执行场景四第二轮衔接",
        key="step4-g4-run2",
    )
    assert r2_code == 202 and r2_res["state"] == "started" and r2_res["run_id"] != run1_id, (r2_code, r2_res)
    run2_id = r2_res["run_id"]
    expected_run2_id[0] = run2_id
    assert router.run2_started.wait(timeout=15.0), "Run 2 流式挂起点未触发"

    # 在 Run 2 运行中依次执行 POST(queue) -> PATCH(改内容) -> DELETE(撤回)，验证 AGENT_INPUTS_CHANNEL 实时唤醒
    t_post = time.perf_counter()
    q_code, q_res = _http_send_message(
        http, task_id, session_id, owner_bearer,
        content="排队原消息-v1",
        mode="queue",
        key="step4-g4-queue-add",
    )
    assert q_code == 202 and q_res["state"] == "queued" and q_res["input_id"], (q_code, q_res)
    input_id = q_res["input_id"]
    expected_q_id[0] = input_id
    assert saw_q_added.wait(timeout=4.0), f"POST queue 后 SSE 未及时推送 pending_inputs：{sse_events}"
    add_wake_s = time.perf_counter() - t_post

    # 顺便通过 HTTP GET /timeline 验证运行中也返回 pending_inputs
    tl_mid = http.get(
        f"/api/tasks/{task_id}/agent-sessions/{session_id}/timeline",
        headers=_auth_headers(owner_bearer),
        params={"after": 0, "limit": 20},
    )
    assert tl_mid.status_code == 200
    assert any(item["input_id"] == input_id for item in tl_mid.json()["pending_inputs"]), tl_mid.json()

    t_patch = time.perf_counter()
    patch_resp = http.patch(
        f"/api/tasks/{task_id}/agent-sessions/{session_id}/messages/{input_id}",
        headers=_auth_headers(owner_bearer, idempotency_key="step4-g4-queue-patch"),
        json={**_http_task_guard(http, task_id, owner_bearer), "content": "排队修改后消息-v2"},
    )
    assert patch_resp.status_code == 200 and patch_resp.json()["state"] == "updated", (patch_resp.status_code, patch_resp.text)
    assert saw_q_updated.wait(timeout=4.0), f"PATCH 后 SSE 未及时推送更新后的 pending_inputs：{sse_events}"
    patch_wake_s = time.perf_counter() - t_patch

    t_del = time.perf_counter()
    del_resp = http.request(
        "DELETE",
        f"/api/tasks/{task_id}/agent-sessions/{session_id}/messages/{input_id}",
        headers=_auth_headers(owner_bearer, idempotency_key="step4-g4-queue-del"),
        json=_http_task_guard(http, task_id, owner_bearer),
    )
    assert del_resp.status_code == 200 and del_resp.json()["state"] == "cancelled", (del_resp.status_code, del_resp.text)
    assert saw_q_deleted.wait(timeout=4.0), f"DELETE 后 SSE 未及时推送清空后的 pending_inputs：{sse_events}"
    del_wake_s = time.perf_counter() - t_del

    # 放行 Run 2 正常收尾，验证同一条 SSE 连续收到 Run 2 的 chunk 与 waiting_input 状态
    router.run2_release.set()
    assert saw_r2_waiting.wait(timeout=15.0), f"Run 2 完成后 SSE 未推送新状态：{sse_events}"
    stop_consume.set()
    sse_thread.join(timeout=5.0)
    assert not sse_error, sse_error

    with sse_lock:
        snapshot_events = list(sse_events)
    assert not any(ev == "done" for ev, _, _ in snapshot_events), snapshot_events
    chunk_frames = [payload for ev, payload, _ in snapshot_events if ev == "chunk"]
    r1_chunks = [c for c in chunk_frames if c.get("run_id") == run1_id]
    r2_chunks = [c for c in chunk_frames if c.get("run_id") == run2_id]
    assert r1_chunks and r2_chunks, (len(r1_chunks), len(r2_chunks))
    all_seqs = [int(c["seq"]) for c in chunk_frames]
    assert all_seqs == sorted(all_seqs) and len(all_seqs) == len(set(all_seqs)), all_seqs
    assert all(int(c["seq"]) > MAX_STREAM_CHUNKS for c in r2_chunks), r2_chunks
    assert max(int(c["seq"]) for c in r1_chunks) < min(int(c["seq"]) for c in r2_chunks), (r1_chunks, r2_chunks)

    # 4b. 测试 POST /stop：运行中返回 202 stop_requested，空闲时返回 200 already_idle
    srow_r2 = _wait_session_state(hub, session_id, min_version=srow_r1["version"] + 1)
    router.stop_run_started.clear()
    router.stop_run_release.clear()
    router.stop_run_cancelled.clear()
    r3_code, r3_res = _http_send_message(
        http, task_id, session_id, owner_bearer,
        content="执行场景四停止会话测试",
        key="step4-g4-run3-stop",
    )
    assert r3_code == 202 and r3_res["state"] == "started", (r3_code, r3_res)
    run3_id = r3_res["run_id"]
    assert router.stop_run_started.wait(timeout=15.0), "停止测试的 Run 3 未进入运行态"

    stop_busy = http.post(
        f"/api/tasks/{task_id}/agent-sessions/{session_id}/stop",
        headers=_auth_headers(owner_bearer, idempotency_key="step4-g4-stop-busy"),
        json={**_http_task_guard(http, task_id, owner_bearer), "reason": "用户手动停止"},
    )
    assert stop_busy.status_code == 202, (stop_busy.status_code, stop_busy.text)
    busy_body = stop_busy.json()
    assert busy_body["state"] == "stop_requested" and busy_body["run_id"] == run3_id, busy_body

    _wait_session_state(hub, session_id, expected_state="paused", min_version=srow_r2["version"] + 1, timeout=15.0)
    assert router.stop_run_cancelled.is_set(), "Run 3 的底层流式响应未被停止"
    with hub.api.control.connect() as db:
        run3_state = db.scalar(select(agent_runs.c.state).where(agent_runs.c.run_id == run3_id))
    assert run3_state == "interrupted", run3_state

    stop_idle = http.post(
        f"/api/tasks/{task_id}/agent-sessions/{session_id}/stop",
        headers=_auth_headers(owner_bearer, idempotency_key="step4-g4-stop-idle"),
        json={**_http_task_guard(http, task_id, owner_bearer), "reason": "空闲重复停止检查"},
    )
    assert stop_idle.status_code == 200, (stop_idle.status_code, stop_idle.text)
    idle_body = stop_idle.json()
    assert idle_body["state"] == "already_idle" and idle_body["run_id"] is None, idle_body

    return task_id, session_id, {
        "run1_chunks": len(r1_chunks),
        "run2_chunks": len(r2_chunks),
        "run2_min_seq": min(int(c["seq"]) for c in r2_chunks),
        "queue_wake_seconds": {
            "post": round(add_wake_s, 3),
            "patch": round(patch_wake_s, 3),
            "delete": round(del_wake_s, 3),
        },
        "stop_busy_status": stop_busy.status_code,
        "stop_idle_status": stop_idle.status_code,
    }


def _verify_group5_revoke_disconnects_sse(
    fixture,
    admin_engine,
    base_url: str,
    http: httpx.Client,
    task_id: str,
    session_id: str,
    owner_bearer: SecretStr,
) -> dict[str, Any]:
    """场景 5：撤销项目成员权限后，活跃会话级 SSE 立刻收到 access_revoked 并断开，重连返回 403。"""
    maintenance = IdentityMaintenance(admin_engine)
    maintenance.create_user(CreateUserRequest(user_id="step4-observer", display_name="会话只读观察员"))
    obs_cred = fixture.runtime_dir / "step4-observer-session"
    maintenance.issue_session(IssueSessionRequest(user_id="step4-observer", credential_file=str(obs_cred)))
    observer_bearer = SecretStr(Path(obs_cred).read_text(encoding="utf-8").strip())

    proj_resp = http.get(f"/api/projects/{PROJECT}", headers=_auth_headers(owner_bearer))
    assert proj_resp.status_code == 200, proj_resp.text
    proj_view = proj_resp.json()

    grant_resp = http.post(
        f"/api/projects/{PROJECT}/role-bindings",
        headers=_auth_headers(owner_bearer, idempotency_key="step4-g5-grant"),
        json=GrantProjectRoleRequest(
            expected_project_revision=proj_view["revision"],
            expected_permission_revision=proj_view["permission_revision"],
            user_id="step4-observer",
            role="developer",
            actions=("resource.read", "operation.query"),
        ).model_dump(mode="json"),
    )
    assert grant_resp.status_code == 200, (grant_resp.status_code, grant_resp.text)
    granted = grant_resp.json()
    binding_id = granted["role_binding"]["binding_id"]

    received: list[tuple[str, dict[str, Any]]] = []
    ready_ev = threading.Event()
    sse_err: list[BaseException] = []

    def _observer_sse() -> None:
        try:
            with httpx.Client(base_url=base_url, timeout=20.0, trust_env=False) as o_http:
                with o_http.stream(
                    "GET",
                    f"/api/tasks/{task_id}/agent-sessions/{session_id}/stream",
                    headers=_auth_headers(observer_bearer),
                    params={"after": 0},
                ) as resp:
                    assert resp.status_code == 200, resp.status_code
                    for ev_name, payload in iter_sse_events(resp):
                        received.append((ev_name, payload))
                        if ev_name == "status":
                            ready_ev.set()
                        elif ev_name == "access_revoked":
                            break
        except BaseException as exc:
            sse_err.append(exc)

    obs_thread = threading.Thread(target=_observer_sse, daemon=True)
    obs_thread.start()
    assert ready_ev.wait(timeout=6.0), f"观察员 SSE 首帧未到达：{received}"

    t0 = time.perf_counter()
    revoke_resp = http.post(
        f"/api/projects/{PROJECT}/role-bindings/revoke",
        headers=_auth_headers(owner_bearer, idempotency_key="step4-g5-revoke"),
        json=RevokeProjectRoleRequest(
            expected_project_revision=granted["project"]["revision"],
            expected_permission_revision=granted["project"]["permission_revision"],
            binding_id=binding_id,
        ).model_dump(mode="json"),
    )
    assert revoke_resp.status_code == 200, (revoke_resp.status_code, revoke_resp.text)

    obs_thread.join(timeout=5.0)
    revoke_elapsed_s = time.perf_counter() - t0
    assert not obs_thread.is_alive(), "撤权后观察员 SSE 连接未立即关闭"
    assert not sse_err, sse_err
    assert revoke_elapsed_s < 3.5, f"撤权唤醒过慢，疑似未走 auth 通知频道：{revoke_elapsed_s:.2f}s"
    revoked_frames = [(ev, data) for ev, data in received if ev == "access_revoked"]
    assert len(revoked_frames) == 1 and revoked_frames[0][1].get("code") == "authorization_changed", received

    reconnect = http.get(
        f"/api/tasks/{task_id}/agent-sessions/{session_id}/stream",
        headers=_auth_headers(observer_bearer),
    )
    assert reconnect.status_code == 403, (reconnect.status_code, reconnect.text)

    return {
        "revoke_disconnect_seconds": round(revoke_elapsed_s, 3),
        "access_revoked_event": revoked_frames[0][1],
        "reconnect_http_status": reconnect.status_code,
    }


def _verify_group6_retention(
    http: httpx.Client,
    hub,
    admin_engine,
    router: _Step4ScenarioRouter,
    *,
    terminal_session_id: str,
    active_task_id: str,
    active_session_id: str,
    owner_bearer: SecretStr,
) -> dict[str, Any]:
    """场景 6：定期清理按保留窗口删除过期终态 agent_tool_io，保留窗口内与活跃 Run 记录。"""
    # 1) 在场景 1 的终态会话中选出 2 条过期标记记录 + 其余保留窗口内记录
    expired_terminal_ids = (CALL_CREATE_NOTES, CALL_PATCH_INDEX)
    fresh_terminal_id = CALL_SANDBOX_MULTILINE
    now = datetime.now(UTC)
    expired_ts = now - timedelta(days=10)

    # 2) 在场景 4 的会话启动一个真实运行中的活跃 Run，并为其落盘一条超龄 agent_tool_io 记录
    router.retention_run_started.clear()
    router.retention_run_release.clear()
    router.retention_run_cancelled.clear()
    r_code, r_res = _http_send_message(
        http, active_task_id, active_session_id, owner_bearer,
        content="执行场景六活跃清理保护",
        key="step4-g6-active-run",
    )
    assert r_code == 202 and r_res["state"] == "started", (r_code, r_res)
    active_run_id = r_res["run_id"]
    assert router.retention_run_started.wait(timeout=15.0), "清理保护测试的活跃 Run 未进入运行态"

    active_expired_call_id = "call-step4-retention-active-old"
    try:
        with UnitOfWork(hub.worker.control) as uow:
            stored, _ = record_tool_call_io_in_uow(
                uow.connection,
                session_id=active_session_id,
                run_id=active_run_id,
                task_id=active_task_id,
                tool_call_id=active_expired_call_id,
                tool_name="workspace_status",
                action="workspace.status",
                display_kind="json",
                arguments={"workspace_id": "ws-active-protect"},
            )
            assert stored is True

        with UnitOfWork(admin_engine) as uow:
            uow.connection.execute(
                update(agent_tool_io)
                .where(
                    agent_tool_io.c.session_id == terminal_session_id,
                    agent_tool_io.c.tool_call_id.in_(expired_terminal_ids),
                )
                .values(created_at=expired_ts)
            )
            uow.connection.execute(
                update(agent_tool_io)
                .where(
                    agent_tool_io.c.session_id == active_session_id,
                    agent_tool_io.c.tool_call_id == active_expired_call_id,
                )
                .values(created_at=expired_ts)
            )

        # 使用最小权限 worker 引擎执行真实定期清理入口
        summary = cleanup_business_tables(
            hub.worker.normal,
            now=now,
            policy=RetentionPolicy(tool_io_days=7),
        )
        assert summary.get("agent_tool_io", 0) == len(expired_terminal_ids), summary

        with hub.api.control.connect() as db:
            remaining_terminal_ids = set(db.scalars(
                select(agent_tool_io.c.tool_call_id).where(agent_tool_io.c.session_id == terminal_session_id)
            ).all())
            active_still_exists = db.scalar(
                select(agent_tool_io.c.tool_call_id).where(
                    agent_tool_io.c.session_id == active_session_id,
                    agent_tool_io.c.tool_call_id == active_expired_call_id,
                )
            )
        for deleted_id in expired_terminal_ids:
            assert deleted_id not in remaining_terminal_ids, f"过期终态记录未被清理：{deleted_id}"
        assert fresh_terminal_id in remaining_terminal_ids, f"保留窗口内的记录被误删：{fresh_terminal_id}"
        assert active_still_exists == active_expired_call_id, "关联活跃 Run 的记录被误删"
    finally:
        router.retention_run_release.set()

    _wait_session_state(hub, active_session_id, expected_state="waiting_input", min_version=1, timeout=15.0)
    return {
        "deleted_agent_tool_io": summary["agent_tool_io"],
        "fresh_terminal_preserved": True,
        "active_run_record_preserved": True,
    }


def main() -> int:
    prev_env = os.environ.get("CLOUDHELM_WORKER_MODEL_CONCURRENCY")
    os.environ["CLOUDHELM_WORKER_MODEL_CONCURRENCY"] = "4"
    try:
        with isolated_hub() as (fixture, session_id), services(fixture, session_id) as hub:
            admin_engine = create_engine_from_settings(fixture.settings("migrator"), purpose="maintenance")
            owner_bearer = SecretStr((fixture.runtime_dir / "owner-session").read_text(encoding="utf-8").strip())
            try:
                source_ref = _setup_project(hub)
                router = _Step4ScenarioRouter()
                with _running_stack(fixture, hub, router) as (base_url, _executor):
                    with httpx.Client(base_url=base_url, timeout=30.0, trust_env=False) as http:
                        created_main = _create_task(
                            hub, source_ref,
                            title="步骤四工具IO与脱敏主任务",
                            goal="验证工具完整 IO 落盘、脱敏、时间线分页和任务变更统计。",
                            key="step4-task-main",
                        )
                        task1_id = created_main.task.task_id
                        session1_id = _wait_primary_session(hub, task1_id)

                        srow1, g1 = _verify_group1_tool_io(
                            http, hub, admin_engine, router, task1_id, session1_id, owner_bearer,
                        )
                        srow1, g2 = _verify_group2_redaction(
                            http, hub, task1_id, session1_id, owner_bearer, srow1["version"],
                        )
                        g3 = _verify_group3_timeline_routes_and_task_summary(
                            http, hub, task1_id, session1_id, owner_bearer, srow1["version"],
                        )
                        task2_id, session2_id, g4 = _verify_group4_session_sse_and_stop(
                            base_url, http, hub, source_ref, router, owner_bearer,
                        )
                        g5 = _verify_group5_revoke_disconnects_sse(
                            fixture, admin_engine, base_url, http, task2_id, session2_id, owner_bearer,
                        )
                        g6 = _verify_group6_retention(
                            http, hub, admin_engine, router,
                            terminal_session_id=session1_id,
                            active_task_id=task2_id,
                            active_session_id=session2_id,
                            owner_bearer=owner_bearer,
                        )
            finally:
                admin_engine.dispose()

        print(json.dumps({
            "status": "passed",
            "group1_tool_io": g1,
            "group2_redaction": g2,
            "group3_timeline_and_summary": g3,
            "group4_session_sse_and_stop": g4,
            "group5_revoke_disconnect": g5,
            "group6_retention": g6,
        }, ensure_ascii=False, indent=2))
        return 0
    finally:
        if prev_env is None:
            os.environ.pop("CLOUDHELM_WORKER_MODEL_CONCURRENCY", None)
        else:
            os.environ["CLOUDHELM_WORKER_MODEL_CONCURRENCY"] = prev_env


if __name__ == "__main__":
    raise SystemExit(main())
