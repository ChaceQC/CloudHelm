"""阶段 A（多类型项目预览与产物核验人工测试）自动验证脚本。"""

from __future__ import annotations

import asyncio
from contextlib import closing, contextmanager
from datetime import UTC, datetime, timedelta
from functools import partial
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib
from io import BytesIO
import json
import shutil
import subprocess
import tarfile
import threading
import time
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

from dbos import DBOS, DBOSConfig, DBOSPortableJSONSerializer
from fastapi import FastAPI
from fastapi.testclient import TestClient
import httpx
from pydantic import ValidationError
from sqlalchemy import select

from database.connection import create_engine_from_settings
from database.uow import UnitOfWork
from modules.agent_runtime import application as runtime_app_module
from modules.agent_runtime.application import AgentRuntimeApplication
from modules.collaboration.development_workflow import register_development_autopilot_handlers
from modules.agent_runtime.model_config_application import ModelConfigApplication
from modules.agent_runtime.workflows import register_agent_workflows
from modules.collaboration.application import TaskApplication
from modules.collaboration.errors import TaskBoundaryError
from modules.collaboration.records import read_fact_source, read_registered_reference, register_fact_source
from modules.collaboration.tables import task_completion_reports, tasks as tasks_table
from modules.collaboration.workflows import register_task_workflows
from modules.builds.queries import build_view, read_build_intent
from modules.builds.receipts import (
    _CONTENT_PROOF, _EXECUTION_PROOF, _VerifiedBuildContent, _VerifiedBuildObservation,
    register_verified_build_content, register_verified_build_observation,
)
from modules.builds.workflows import register_build_workflows
from modules.identity.actors import AuthoritativeResource
from modules.identity.authorization import authorize_current
from modules.integration import check_execution, final_verification
from modules.integration.autopilot_handlers import register_integration_autopilot_handlers
from modules.integration.candidates import FixedCandidateApplication, _ref, archive_reference
from modules.integration.human_tests import HumanTestApplication
from modules.integration.merge_tables import merge_queue
from modules.integration.verification import (
    VerificationApplication, _append as append_verification_event,
    verification_phases, verification_scope, verification_spec,
)
from modules.integration.workflows import register_merge_workflows
from modules.projects.commands import ProjectApplication
from modules.repositories.commands import RepositoryApplication as SourceImportApplication
from modules.workflow.autopilot import AutopilotRuntime, clear_autopilot_handlers, register_autopilot_workflows
from modules.workflow.tables import autopilot_jobs
from modules.workflow.version import APPLICATION_NAME, APPLICATION_VERSION, DBOS_SCHEMA
from modules.workspaces.git_url_import import ExternalGitSourceImporter
from modules.sandboxes.preview_access import PreviewAccessApplication
from modules.sandboxes.preview_environments import PreviewEnvironmentApplication
from modules.sandboxes.preview_profiles import describe_preview_profile, resolve_preview_profile
from modules.sandboxes.preview_timing import PreviewClock
from modules.workspaces.workflows import register_workspace_workflows
from packages.contracts.agent.model_configs import UpsertModelConfigRequest
from packages.contracts.common.references import EngineeringRef
from packages.contracts.integration.candidates import FixCandidateRequest
from packages.contracts.integration.human_tests import HumanTestSession
from packages.contracts.integration.verification import FinalizeVerificationRequest, VerificationPhase
from packages.contracts.projects.descriptor import (
    ProjectDescriptor,
    ProjectMigrationConfig,
    ProjectPreviewConfig,
    ProjectPreviewEntry,
)
from packages.contracts.projects.settings import CreateProjectApiRequest
from packages.contracts.projects.sources import ImportGitSourceRequest
from packages.contracts.releases.build_records import (
    BuildArtifactRecord,
    BuildExecutionArtifact,
    BuildExecutionObservation,
)
from packages.contracts.sandboxes.preview_policy import PreviewClientRoute, PreviewProxyIdentity
from packages.contracts.sandboxes.previews import PreviewEnvironmentRecord, PreviewUpstream
from packages.contracts.tasks.facts import EnvironmentMetadata, MethodMetadata, TaskFactSource
from tests.fixtures.hub import ROOT, guard, isolated_hub, services
from tests.fixtures.workspace import TemporaryRegistry, runtime as eng_runtime_module

_HEADERS_MOD = importlib.import_module("services.hub-api.preview_headers")
_PREVIEW_NET = importlib.import_module("services.dev-runner.preview_network")
_PROXY_MOD = importlib.import_module("services.hub-api.preview_proxy")
_TRANSPORT_MOD = importlib.import_module("services.hub-api.preview_transport")

QUEUES = ("orchestration", "control", "engineering", "validation", "models", "autopilot")
_PREVIEW_COOKIE_NAME = _HEADERS_MOD.COOKIE_HTTPS.decode("ascii")


def _sse_tool_call(model: str, call_id: str, name: str, arguments: dict) -> httpx.Response:
    call = {
        "index": 0, "id": call_id, "type": "function",
        "function": {"name": name, "arguments": json.dumps(arguments, ensure_ascii=False)},
    }
    chunk = {"id": f"mock-{call_id}", "object": "chat.completion.chunk", "created": int(time.time()), "model": model}
    frames = [
        {**chunk, "choices": [{"index": 0, "delta": {"role": "assistant", "tool_calls": [call]}, "finish_reason": None}]},
        {**chunk, "choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]},
        {**chunk, "choices": [], "usage": {"prompt_tokens": 100, "completion_tokens": 25, "total_tokens": 125}},
    ]
    data = "".join("data: " + json.dumps(frame, ensure_ascii=False) + "\n\n" for frame in frames) + "data: [DONE]\n\n"
    return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, content=data)


def _extract_round_state(messages: list[dict]) -> tuple[dict, list[tuple[str, dict]]]:
    round_start = -1
    round_ctx: dict = {}
    for idx, msg in enumerate(messages):
        if msg.get("role") == "user" and isinstance(msg.get("content"), str):
            text = msg["content"]
            start = text.find("{")
            if start >= 0:
                try:
                    parsed = json.loads(text[start:])
                except json.JSONDecodeError:
                    continue
                if isinstance(parsed, dict) and "task_id" in parsed:
                    round_start = idx
                    round_ctx = parsed
    tail = messages[round_start + 1:] if round_start >= 0 else messages
    by_id: dict[str, str] = {}
    out: list[tuple[str, dict]] = []
    for msg in tail:
        for tc in msg.get("tool_calls") or ():
            by_id[tc["id"]] = tc["function"]["name"]
        if msg.get("role") == "tool":
            name = by_id.get(msg.get("tool_call_id", ""), "")
            try:
                content = json.loads(msg["content"])
            except Exception:
                content = {}
            out.append((name, content))
    return round_ctx, out


class _FastDevRouter:
    """离线确定性开发路由：对首个可写文件做一次真实修改并提交候选版本。"""

    def __init__(self) -> None:
        self.seq = 0

    def _next_id(self, prefix: str) -> str:
        self.seq += 1
        return f"{prefix}-{self.seq}"

    def respond(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        model = body["model"]
        ctx, returns = _extract_round_state(body["messages"])
        workspace_id = (ctx.get("workspace") or {}).get("workspace_id")
        if not workspace_id:
            return _sse_tool_call(model, self._next_id("done-no-ws"), "final_result", {
                "reason": "continue_required", "summary": "等待工作区就绪", "next_action": "继续",
            })

        last_submit = next((c for n, c in reversed(returns) if n == "workspace_submit_candidate"), None)
        last_await = next((c for n, c in reversed(returns) if n == "await_operation"), None)
        if last_submit is not None and last_await is not None and last_await.get("operation_id") == last_submit["operation_id"]:
            return _sse_tool_call(model, self._next_id("cand-ready"), "final_result", {
                "reason": "candidate_ready",
                "summary": "已修改代码并提交候选版本。",
                "next_action": "自动入合并队列并验收合入。",
                "candidate_operation_id": last_submit["operation_id"],
            })
        if last_submit is not None:
            return _sse_tool_call(model, self._next_id("await-cand"), "await_operation", {
                "operation_id": last_submit["operation_id"],
            })

        writable = ctx.get("writable_globs") or []
        target_path = writable[0] if writable else "web/version.txt"
        last_patch = next((c for n, c in reversed(returns) if n == "workspace_apply_patch"), None)
        if last_patch is not None:
            op_id = last_patch.get("operation_id")
            if op_id and not any(n == "await_operation" and c.get("operation_id") == op_id for n, c in returns):
                return _sse_tool_call(model, self._next_id("await-patch"), "await_operation", {"operation_id": op_id})
            patch_idx = max(i for i, (n, _) in enumerate(returns) if n == "workspace_apply_patch")
            post_statuses = [c for i, (n, c) in enumerate(returns) if n == "workspace_status" and i > patch_idx]
            if post_statuses:
                st = post_statuses[-1]
                b = st["binding"]
                return _sse_tool_call(model, self._next_id("submit"), "workspace_submit_candidate", {
                    "workspace_id": b["workspace_id"],
                    "expected_workspace_revision": b["workspace_revision"],
                    "expected_write_generation": b["write_generation"],
                    "expected_manifest_digest": st["manifest_digest"],
                })
            return _sse_tool_call(model, self._next_id("status-post"), "workspace_status", {"workspace_id": workspace_id})

        last_status = next((c for n, c in reversed(returns) if n == "workspace_status"), None)
        if last_status is None:
            return _sse_tool_call(model, self._next_id("status-pre"), "workspace_status", {"workspace_id": workspace_id})
        last_read = next((c for n, c in reversed(returns) if n == "workspace_read_file"), None)
        if last_read is None:
            return _sse_tool_call(model, self._next_id("read-file"), "workspace_read_file", {
                "workspace_id": workspace_id, "path": target_path,
            })
        first_line = last_read["content"].splitlines()[0]
        b = last_status["binding"]
        return _sse_tool_call(model, self._next_id("patch"), "workspace_apply_patch", {
            "workspace_id": workspace_id,
            "path": target_path,
            "expected_workspace_revision": b["workspace_revision"],
            "expected_write_generation": b["write_generation"],
            "expected_manifest_digest": last_status["manifest_digest"],
            "expected_file_digest": last_read["digest"],
            "old_text": first_line,
            "new_text": f"{first_line}\n# stage-a-edit-{self.seq}",
        })


def _wait_until(predicate, *, timeout: float = 60.0, label: str = "condition", on_timeout=None):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.04)
    detail = on_timeout() if on_timeout is not None else ""
    raise AssertionError(f"timeout_waiting_for_{label}: {detail}")


def _task_debug(engine, task_id: str, system_engine=None) -> str:
    with UnitOfWork(engine) as uow:
        task = uow.connection.execute(select(
            tasks_table.c.state, tasks_table.c.version, tasks_table.c.completion_report_id,
        ).where(tasks_table.c.task_id == task_id)).mappings().one_or_none()
        jobs = uow.connection.execute(select(
            autopilot_jobs.c.action, autopilot_jobs.c.state, autopilot_jobs.c.reason_code,
        ).where(autopilot_jobs.c.subject_id == task_id).order_by(autopilot_jobs.c.created_at)).mappings().all()
        merges = uow.connection.execute(select(
            merge_queue.c.entry_id, merge_queue.c.state,
        ).where(merge_queue.c.task_id == task_id)).mappings().all()
    dbos_err = []
    if system_engine is not None:
        with UnitOfWork(system_engine) as suow:
            dbos_err = [
                dict(r) for r in suow.connection.exec_driver_sql(
                    "SELECT name, status, queue_name, left(coalesce(error,''), 240) AS err "
                    "FROM dbos.workflow_status WHERE status IN ('ERROR', 'PENDING', 'ENQUEUED') "
                    "ORDER BY created_at DESC LIMIT 8"
                ).mappings().all()
            ]
    return json.dumps({
        "task": dict(task) if task else None,
        "jobs": [dict(j) for j in jobs],
        "merges": [dict(m) for m in merges],
        "dbos": dbos_err,
    }, ensure_ascii=False)


def _sha(text: str) -> str:
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def _expect_validation_error(fn, *, label: str) -> None:
    try:
        fn()
    except ValidationError:
        return
    raise AssertionError(f"expected ValidationError for {label}")


def check_a1_descriptor() -> dict[str, object]:
    """校验 A1：ProjectPreviewConfig 三种模式规则及示例项目描述。"""
    web = ProjectPreviewConfig(mode="web_http", entry_service="site", container_port=8080, health_path="/")
    api_docs = ProjectPreviewConfig(
        mode="api_http", entry_service="api", container_port=8000, health_path="/health", docs_path="/docs",
    )
    api_bare = ProjectPreviewConfig(mode="api_http", entry_service="api", container_port=8000, health_path="/health")
    none_cfg = ProjectPreviewConfig(mode="none")
    web.check_services({"site"})
    api_docs.check_services({"api"})
    none_cfg.check_services({"worker"})

    _expect_validation_error(
        lambda: ProjectPreviewConfig(mode="none", entry_service="worker"), label="none_with_entry_service",
    )
    _expect_validation_error(
        lambda: ProjectPreviewConfig(mode="none", container_port=8000), label="none_with_port",
    )
    _expect_validation_error(
        lambda: ProjectPreviewConfig(mode="none", docs_path="/docs"), label="none_with_docs_path",
    )
    _expect_validation_error(
        lambda: ProjectPreviewConfig(mode="web_http", container_port=8080), label="web_missing_entry",
    )
    _expect_validation_error(
        lambda: ProjectPreviewConfig(mode="api_http", entry_service="api"), label="api_missing_port",
    )
    _expect_validation_error(
        lambda: ProjectPreviewConfig(mode="web_http", entry_service="site", container_port=8080, docs_path="/docs"),
        label="web_with_docs_path",
    )
    _expect_validation_error(
        lambda: ProjectPreviewConfig(mode="api_http", entry_service="api", container_port=8000, health_path="health"),
        label="relative_health_path",
    )
    _expect_validation_error(
        lambda: ProjectPreviewConfig(mode="api_http", entry_service="api", container_port=8000, health_path="/a/../b"),
        label="traversal_health_path",
    )
    _expect_validation_error(
        lambda: ProjectPreviewConfig(mode="api_http", entry_service="api", container_port=8000, docs_path="/docs?x=1"),
        label="query_in_docs_path",
    )
    _expect_validation_error(
        lambda: ProjectPreviewConfig(mode="api_http", entry_service="api", container_port=8000, docs_path="//other.test"),
        label="cross_origin_docs_path",
    )
    try:
        api_bare.check_services({"web"})
    except ValueError as error:
        assert "project_preview_service_missing" in str(error)
    else:
        raise AssertionError("expected project_preview_service_missing")

    assert ProjectDescriptor().preview == ProjectPreviewConfig(mode="none")

    multi = ProjectPreviewConfig.model_validate({
        "mode": "web_http",
        "entries": [
            {"name": "web", "service": "web", "container_port": 8080, "mode": "web_http", "health_path": "/"},
            {
                "name": "api", "service": "api", "container_port": 8000, "mode": "api_http",
                "health_path": "/health", "docs_path": "/docs",
            },
        ],
    })
    multi.check_services({"web", "api"})
    assert multi.entry_service == "web" and multi.container_port == 8080
    assert [item.name for item in multi.all_entries()] == ["web", "api"]

    for rel, expected_entry, expected_port in (
        ("examples/static-site/delivery/cloudhelm.project.json", "site", 8080),
        ("examples/node-pair/cloudhelm.project.json", "web", 8080),
        ("examples/renamed-notes/cloudhelm.project.json", "web", 80),
    ):
        raw = (ROOT / rel).read_text(encoding="utf-8")
        descriptor = ProjectDescriptor.model_validate_json(raw)
        assert descriptor.preview.mode == "web_http"
        assert descriptor.preview.entry_service == expected_entry
        assert descriptor.preview.container_port == expected_port

    return {"a1_descriptor": "ok"}


@contextmanager
def _mock_http_server():
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/health":
                body = b'{"status":"ok"}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
            elif self.path == "/docs":
                body = b"<!doctype html><html><body><h1>Swagger Docs</h1></body></html>"
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
            elif self.path == "/api/status":
                body = b'{"service":"custom-web"}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
            else:
                body = b"<!doctype html><html><body><h1>Custom Site Home</h1></body></html>"
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format, *args):
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_address[1]
    finally:
        server.shutdown()
        server.server_close()


class _FakeTransport:
    def get_extra_info(self, name, default=None):
        if name == "ssl_object":
            return True
        if name == "socket":
            return SimpleNamespace(family=0)
        return default

    def abort(self):
        return None


async def _call_proxy(proxy, *, host: str, path: str, cookie: str) -> tuple[int, dict[str, str], bytes]:
    loop = asyncio.get_running_loop()
    transport = _TRANSPORT_MOD.PreviewTransport(proxy.transport_owner, _FakeTransport(), loop)
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "app": proxy.app,
        "http_version": "1.1",
        "scheme": "https",
        "method": "GET",
        "path": path,
        "raw_path": path.encode("ascii"),
        "query_string": b"",
        "headers": [
            (b"host", host.encode("ascii")),
            (b"cookie", f"{_PREVIEW_COOKIE_NAME}={cookie}".encode("ascii")),
        ],
        "extensions": {_TRANSPORT_MOD.EXTENSION: transport},
    }
    sent = []
    request_sent = False
    disconnect_event = asyncio.Event()

    async def receive():
        nonlocal request_sent
        if not request_sent:
            request_sent = True
            return {"type": "http.request", "body": b"", "more_body": False}
        await disconnect_event.wait()
        return {"type": "http.disconnect"}

    async def send(message):
        sent.append(message)
        if message["type"] == "http.response.body" and not message.get("more_body", False):
            transport.lost()

    try:
        await asyncio.wait_for(proxy(scope, receive, send), timeout=10)
    finally:
        disconnect_event.set()
        transport.lost()
    start = next(m for m in sent if m["type"] == "http.response.start")
    headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in start["headers"]}
    body = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
    return start["status"], headers, body


def _make_preview_env(
    env_id: str, host: str, *, mode: str, entry: str, port: int,
    proxy_id: PreviewProxyIdentity,
    health_path: str = "/", docs_path: str | None = None,
) -> PreviewEnvironmentRecord:
    now = datetime.now(UTC)
    ref = lambda kind, oid: EngineeringRef(
        kind=kind, object_id=oid, revision="1", authority="workspaces", digest=_sha(kind + oid), digest_algorithm="sha256",
    )
    return PreviewEnvironmentRecord(
        environment_id=env_id,
        project_id="proj-preview",
        task_id="task-preview",
        purpose="candidate",
        state="ready",
        revision=1,
        actual_revision="rev-1",
        environment_ref=ref("environment", env_id),
        policy_ref=ref("policy", "pol-preview"),
        resource_reservation_id="res-" + env_id,
        entry_origin=f"https://{host}",
        management_origin="https://hub.invalid",
        client_route=PreviewClientRoute(route="tauri_windows_webview2", runtime_ref=ref("descriptor", "rt-client")),
        preview_mode=mode,
        entry_service=entry,
        health_path=health_path,
        docs_path=docs_path,
        required_proxies=(proxy_id,),
        upstreams=(PreviewUpstream(service=entry, host="127.0.0.1", port=port),),
        candidate_id="cand-" + env_id,
        candidate_ref=ref("candidate", "cand-" + env_id),
        input_set_ref=ref("input_set", "in-" + env_id),
        artifact_ref=ref("artifact", "art-" + env_id),
        expires_at=now + timedelta(hours=1),
    )


def check_a2_models_and_proxy() -> dict[str, object]:
    """校验 A2：非标准服务名/端口模型及真实 PreviewProxy 三类路由行为。"""
    proxy_id = PreviewProxyIdentity(proxy_id="proxy-a", boot_id="boot-1")
    sample = _make_preview_env("env-check", "check.preview.invalid", mode="web_http", entry="site", port=8080, proxy_id=proxy_id)
    base_data = sample.model_dump()
    for missing in ("preview_mode", "entry_service"):
        _expect_validation_error(
            lambda key=missing: PreviewEnvironmentRecord.model_validate({k: v for k, v in base_data.items() if k != key}),
            label="preview_env_missing_" + missing,
        )
    _expect_validation_error(
        lambda: PreviewEnvironmentRecord.model_validate(base_data | {"docs_path": "/docs"}),
        label="preview_env_web_with_docs_path",
    )
    with _mock_http_server() as port:
        web_env = _make_preview_env("env-web", "web.preview.invalid", mode="web_http", entry="site", port=port, proxy_id=proxy_id)
        api_docs_env = _make_preview_env(
            "env-api-docs", "apidocs.preview.invalid", mode="api_http",
            entry="api", port=port, proxy_id=proxy_id, health_path="/health", docs_path="/docs",
        )
        api_bare_env = _make_preview_env(
            "env-api-bare", "apibare.preview.invalid", mode="api_http",
            entry="service_api", port=port, proxy_id=proxy_id, health_path="/health", docs_path=None,
        )
        by_origin = {env.entry_origin: env for env in (web_env, api_docs_env, api_bare_env)}
        by_id = {env.environment_id: env for env in by_origin.values()}

        class _Access:
            proxy_identity = proxy_id

            def pending_revocations(self, proxy_id):
                return ()

            def environment_for_origin(self, origin_url):
                return by_origin[origin_url]

            def authenticate(self, cookie, environment_id):
                env = by_id[environment_id]
                binding = SimpleNamespace(authorization_id="auth-" + environment_id)
                return SimpleNamespace(environment=env, authorization=SimpleNamespace(binding=binding))

        inner = FastAPI()
        inner.state.runtime = SimpleNamespace(
            preview_environments=SimpleNamespace(
                installation=SimpleNamespace(management_origin="https://hub.invalid", preview_domain="preview.invalid"),
            ),
            previews=_Access(),
        )
        proxy = _PROXY_MOD.PreviewProxy(inner, clock=PreviewClock())
        proxy.transport_owner = SimpleNamespace(started=_TRANSPORT_MOD.observed_at())

        async def _exercise():
            try:
                st1, _, b1 = await _call_proxy(proxy, host="web.preview.invalid", path="/", cookie="tok1")
                assert st1 == 200 and b"Custom Site Home" in b1, (st1, b1)
                st2, h2, _ = await _call_proxy(proxy, host="apidocs.preview.invalid", path="/", cookie="tok1")
                assert st2 == 302 and h2.get("location") == "/docs", (st2, h2)
                st3, _, b3 = await _call_proxy(proxy, host="apidocs.preview.invalid", path="/docs", cookie="tok1")
                assert st3 == 200 and b"Swagger Docs" in b3, (st3, b3)
                st4, _, b4 = await _call_proxy(proxy, host="apidocs.preview.invalid", path="/health", cookie="tok1")
                assert st4 == 200 and json.loads(b4) == {"status": "ok"}, (st4, b4)
                st5, h5, b5 = await _call_proxy(proxy, host="apibare.preview.invalid", path="/", cookie="tok1")
                text5 = b5.decode("utf-8")
                assert st5 == 200 and "text/html" in h5.get("content-type", ""), (st5, h5)
                assert "service_api" in text5 and "/health" in text5 and "200" in text5, text5
            finally:
                await proxy._shutdown()

        asyncio.run(_exercise())
    return {"a2_proxy": "ok"}


def check_a3_network_rules() -> dict[str, object]:
    """校验 A3：1/2/3 服务动态 IP 分配、多入口拓扑标签编解码与 iptables 最小权限规则。"""
    network = {
        "Id": "a" * 64,
        "Driver": "bridge",
        "Internal": True,
        "EnableIPv6": False,
        "IPAM": {"Config": [{"Subnet": "172.30.10.0/28", "Gateway": "172.30.10.1"}]},
    }
    cases = [
        (("site",), (("site", 8080),), ()),
        (("api", "web"), (("web", 8080), ("api", 3000)), (("web", "api", 3000),)),
        (
            ("store", "api", "web"),
            (("web", 8080), ("api", 8000)),
            (("web", "api", 8000), ("api", "store", 5432)),
        ),
    ]
    for roles, entry_targets, edges in cases:
        addrs = _PREVIEW_NET.addresses(network, roles)
        assert list(addrs) == list(roles) and len(set(addrs.values())) == len(roles)
        encoded = _PREVIEW_NET.encode_topology(roles, entry_targets, edges)
        dec_roles, dec_entries, dec_edges = _PREVIEW_NET.decode_topology(
            {"Labels": {_PREVIEW_NET.TOPOLOGY_LABEL: encoded}},
        )
        assert (dec_roles, dec_entries, dec_edges) == (roles, entry_targets, edges)
        rules = _PREVIEW_NET.build_rules(
            addrs, "br-test1234", "system.slice/hub.service",
            entry_targets=entry_targets, internal_edges=edges,
        )
        output_accepts = [r for r in rules["OUTPUT"] if "ACCEPT" in r and "--dport" in r]
        input_accepts = [r for r in rules["INPUT"] if "ACCEPT" in r and "--sport" in r]
        assert len(output_accepts) == len(entry_targets)
        assert len(input_accepts) == len(entry_targets)
        for entry_service, entry_port in entry_targets:
            assert any(addrs[entry_service] in r and str(entry_port) in r for r in output_accepts)
            assert any(addrs[entry_service] in r and str(entry_port) in r for r in input_accepts)
        assert rules["OUTPUT"][-1][-1] == "DROP"
        assert rules["INPUT"][-1][-1] == "DROP"
        forward_new = [r for r in rules["FORWARD"] if "--dport" in r and "ACCEPT" in r]
        assert len(forward_new) == len(edges)
        for src, dst, dport in edges:
            assert any(addrs[src] in r and addrs[dst] in r and str(dport) in r for r in forward_new)
        assert rules["FORWARD"][-1][-1] == "DROP"
        if len(roles) == 3:
            assert not any(addrs["web"] in r and addrs["store"] in r for r in rules["FORWARD"])

    for bad_labels in ({}, {"cloudhelm.method": "workspace-development-r1"}):
        try:
            _PREVIEW_NET.decode_topology({"Labels": bad_labels})
        except ValueError as error:
            assert str(error) == "preview_network_topology_required", str(error)
        else:
            raise AssertionError(f"expected preview_network_topology_required for {bad_labels}")

    tiny_net = {**network, "IPAM": {"Config": [{"Subnet": "172.30.10.0/30", "Gateway": "172.30.10.1"}]}}
    try:
        _PREVIEW_NET.addresses(tiny_net, ("a", "b"))
    except Exception as error:
        assert "preview_network_address_pool_unsupported" in str(error)
    else:
        raise AssertionError("expected subnet too small failure")

    return {"a3_network_rules": "ok"}


def _stub_build_record(
    *, role: str, preview: ProjectPreviewConfig | None,
    migration_config: ProjectMigrationConfig | None = None,
    output_roles: tuple[str, ...] | None = None,
):
    roles = output_roles or (role,)
    definition = SimpleNamespace(
        descriptor=SimpleNamespace(origin="candidate", path="cloudhelm.project.json", digest=_sha("desc")),
        compose=SimpleNamespace(origin="candidate", path="compose.yaml", digest=_sha("compose")),
        runtime_contract_ref=SimpleNamespace(object_id="stage-a-runtime"),
        output_roles=roles,
        entry_service=role,
        migrations=(),
        migration_config=migration_config,
        migration_chain=None,
        has_migrations=migration_config is not None,
        compose_source=None,
        preview=preview,
    )
    return SimpleNamespace(fixed_inputs=SimpleNamespace(definition=definition))


def check_a4_preview_profiles() -> dict[str, object]:
    """校验 A4：多类型与多入口 PreviewProfile 解析及 mode=none 拒绝预览。"""
    site_rec = _stub_build_record(
        role="site",
        preview=ProjectPreviewConfig(mode="web_http", entry_service="site", container_port=8080, health_path="/"),
    )
    node_rec = _stub_build_record(
        role="web", output_roles=("web", "api"),
        preview=ProjectPreviewConfig(
            mode="web_http",
            entry_service="web",
            container_port=8080,
            entries=(
                ProjectPreviewEntry(name="web", service="web", container_port=8080, mode="web_http", health_path="/"),
                ProjectPreviewEntry(
                    name="api", service="api", container_port=3000, mode="api_http",
                    health_path="/status", docs_path="/docs",
                ),
            ),
        ),
    )
    api_rec = _stub_build_record(
        role="api",
        preview=ProjectPreviewConfig(
            mode="api_http", entry_service="api", container_port=8000, health_path="/health", docs_path="/docs",
        ),
    )
    none_rec = _stub_build_record(role="cli", preview=ProjectPreviewConfig(mode="none"))
    cand = SimpleNamespace(build_operation_id="build-op-1")

    for rec, expected_mode, expected_entry, expected_port, expected_docs, expected_count in (
        (site_rec, "web_http", "site", 8080, None, 1),
        (node_rec, "web_http", "web", 8080, None, 2),
        (api_rec, "api_http", "api", 8000, "/docs", 1),
    ):
        with patch("modules.sandboxes.preview_profiles.read_build_intent", return_value=(None, rec)):
            profile = resolve_preview_profile(None, cand)
            assert profile.mode == expected_mode
            assert profile.entry_service == expected_entry
            assert profile.container_port == expected_port
            assert profile.docs_path == expected_docs
            assert len(profile.entries) == expected_count
            assert profile.test_config_ref.object_id == "candidate-preview-config-r2"
            assert profile.dataset_ref.object_id == "candidate-preview-dataset-r2"

    with patch("modules.sandboxes.preview_profiles.read_build_intent", return_value=(None, none_rec)):
        desc = describe_preview_profile(None, cand)
        assert desc.mode == "none"
        assert desc.entries == ()
        assert desc.test_config_ref.object_id == "artifact-review-config-r1"
        assert desc.dataset_ref.object_id == "artifact-review-dataset-r1"
        try:
            resolve_preview_profile(None, cand)
        except TaskBoundaryError as error:
            assert error.code == "preview_not_applicable"
        else:
            raise AssertionError("expected preview_not_applicable")

    db_rec = _stub_build_record(
        role="web", output_roles=("web", "api", "store"),
        migration_config=ProjectMigrationConfig(
            service="api", command=("alembic", "upgrade", "head"), database_service="store",
        ),
        preview=ProjectPreviewConfig(mode="web_http", entry_service="web", container_port=80, health_path="/"),
    )
    with patch("modules.sandboxes.preview_profiles.read_build_intent", return_value=(None, db_rec)):
        db_profile = resolve_preview_profile(None, cand)
        assert db_profile.mode == "web_http" and db_profile.entry_service == "web" and db_profile.container_port == 80
        assert db_profile.has_migrations is True
        assert db_profile.migration_config == db_rec.fixed_inputs.definition.migration_config
        assert db_profile.test_config_ref.object_id == "candidate-preview-config-r2"
        assert db_profile.dataset_ref.object_id == "candidate-preview-dataset-r2"

    return {"a4_preview_profiles": "ok"}


def _fast_build(engineering, operation_id: str) -> dict:
    """按当前构建定义的 output_roles 快速登记合约合法的构建制品与执行事实（无需 Docker）。"""
    with UnitOfWork(engineering.engine) as uow:
        _, record = read_build_intent(uow.connection, operation_id)
        now = datetime.now(UTC)
        artifacts = []
        exec_artifacts = []
        for role in record.fixed_inputs.definition.output_roles:
            archive_digest = _sha(f"archive:{operation_id}:{role}")
            manifest_digest = _sha(f"manifest:{operation_id}:{role}")
            config_digest = _sha(f"config:{operation_id}:{role}")
            storage_id = "oci-" + archive_digest[7:]
            content_ref = EngineeringRef(
                kind="artifact", object_id=storage_id, revision="artifact-content-r1",
                authority="artifacts", digest=archive_digest, digest_algorithm="sha256",
            )
            artifacts.append(BuildArtifactRecord(
                role=role, storage_id=storage_id, content_ref=content_ref,
                archive_digest=archive_digest, archive_bytes=2048,
                platform="linux/amd64", manifest_digest=manifest_digest,
                config_digest=config_digest, image_id=config_digest,
            ))
            exec_artifacts.append(BuildExecutionArtifact(
                role=role, storage_id=storage_id, manifest_digest=manifest_digest,
                config_digest=config_digest, loaded_image_id=config_digest,
                docker_identity_kind="oci_config", platform="linux/amd64",
            ))
        verified_content = _VerifiedBuildContent(
            operation_id=operation_id, build_input_digest=record.build_input_digest,
            artifacts=tuple(artifacts), observed_at=now, _proof=_CONTENT_PROOF,
        )
        register_verified_build_content(uow, operation_id, verified_content)
        method_ref = EngineeringRef(
            kind="method", object_id="fast-build-method", revision="1",
            authority="execution", digest=_sha("fast-build-method"), digest_algorithm="sha256",
        )
        observation = BuildExecutionObservation(
            observation_id="obs-" + uuid4().hex,
            operation_id=operation_id,
            request_digest=record.request_digest,
            build_input_digest=record.build_input_digest,
            executor_instance_id="fast-builder-1",
            executor_generation=1,
            closure="ended_reconciled",
            exit_code=0,
            artifacts=tuple(exec_artifacts),
            method_ref=method_ref,
            observed_at=now,
        )
        register_verified_build_observation(
            uow, operation_id, _VerifiedBuildObservation(observation=observation, _proof=_EXECUTION_PROOF),
        )
    return {"operation_id": operation_id, "state": "succeeded"}


def _fast_final_verification(
    pools, actor, task_id, build_operation_id, entry_id, run_id, *, operation_id, project_actor, engineering, progress=None,
):
    """按项目描述符中的通用验收配置执行候选锁定与正式验收归档（无需启动容器）。"""
    _ = engineering, progress
    with UnitOfWork(pools.control) as uow:
        _, record = read_build_intent(uow.connection, build_operation_id)
        view = build_view(uow.connection, record)
    assert view.state == "succeeded" and view.content_verified
    project_id = record.project_id
    spec = verification_spec(record)
    if spec.acceptance_mode == "none":
        return None
    setup = MethodMetadata(description="Fast in-process formal verification harness for Stage A.")
    method_ref = _ref("method", f"{run_id}-setup", "1", "execution", setup)
    execution = TaskFactSource(
        project_id=project_id, source_id=f"{run_id}-execution",
        producer_domain="execution", authority="execution", purpose="product",
        principal=actor.principal, method_ref=method_ref, executor_ids=("fast-verifier-1",),
    )
    environment = EnvironmentMetadata(
        support_scope=verification_scope(spec),
        description=f"Fast isolated verifier for {record.operation_id}.",
    )
    env_ref = _ref("environment", f"{run_id}-environment", "1", "execution", environment)

    with UnitOfWork(pools.normal) as uow:
        resource = AuthoritativeResource(project_id, "project", project_id)
        manage = authorize_current(uow, project_actor, resource, "project.manage")
        archive = authorize_current(uow, project_actor, resource, "fact.archive")
        _, versions = final_verification._head_revisions(uow.connection, record, entry_id)
        acceptance = read_registered_reference(
            uow.connection, project_id, record.fixed_inputs.definition.acceptance_assets_ref,
        )
        source = read_fact_source(uow.connection, project_id, acceptance.source_id)
        register_fact_source(uow.connection, execution, authorization=manage.envelope)
        for ref, metadata in ((method_ref, setup), (env_ref, environment)):
            archive_reference(uow, project_id, execution.source_id, ref, metadata, ref.digest, archive)

    candidates = FixedCandidateApplication(pools.normal, pools.control)
    fixed = candidates.fix(
        actor, task_id,
        FixCandidateRequest(**versions, build_operation_id=build_operation_id, environment_ref=env_ref),
        idempotency_key=f"{run_id}-fix",
    ).body
    assert fixed.candidate_id is not None, fixed.code
    candidate = candidates.query(actor, task_id, fixed.candidate_id).record

    phase_ids: list[str] = []
    now = datetime.now(UTC)
    with UnitOfWork(pools.normal) as uow:
        task_row = uow.connection.execute(select(tasks_table).where(
            tasks_table.c.task_id == task_id,
        )).mappings().one()
        for phase_name in verification_phases(spec):
            phase_id = f"verification-phase-{run_id}-{phase_name}"
            phase_checks = spec.phase_check_ids(phase_name) or spec.expected_check_ids
            phase_obj = VerificationPhase(
                phase_id=phase_id, project_id=project_id, task_id=task_id,
                candidate_id=candidate.candidate_id, round_id=run_id, phase=phase_name,
                setup_evidence_ref=env_ref, asset_bundle_digest=spec.bundle_digest,
                passed_check_ids=tuple(phase_checks), failed_check_ids=(), integrity_errors=(),
                exit_code=0, output_digest=_sha(phase_id), observed_at=now,
            )
            append_verification_event(uow, run_id, task_row, phase_id, "verification.phase_finished", phase_obj)
            phase_ids.append(phase_id)

    verifier = VerificationApplication(pools.normal, pools.control, ROOT)
    with UnitOfWork(pools.control) as uow:
        task_row = uow.connection.execute(select(tasks_table).where(
            tasks_table.c.task_id == task_id,
        )).mappings().one()
        fin_req = FinalizeVerificationRequest(
            expected_version=task_row["version"],
            expected_control_revision=task_row["control_revision"],
            expected_input_validity_revision=task_row["input_validity_revision"],
            candidate_id=candidate.candidate_id,
            round_id=run_id,
            source_id=source.source_id,
            phase_ids=tuple(phase_ids),
        )
    report = verifier.finalize(actor, task_id, fin_req, idempotency_key=f"{run_id}-report")
    return verifier.query(actor, task_id, report.report_id)


def _import_repository(hub, project_id, repo, commit, title):
    project = ProjectApplication(hub.api.normal).create_project(
        hub.actor, CreateProjectApiRequest(project_id=project_id, name=title),
        idempotency_key=project_id + "-project")
    assert project.status_code == 201, project.body.code
    sources = SourceImportApplication(hub.api.normal, hub.api.control)
    request = ImportGitSourceRequest(
        expected_project_revision=project.body.project.revision,
        repository_url=f"https://example.invalid/{project_id}.git", git_ref="dev",
    )
    accepted = sources.import_git_repository(hub.actor, project_id, request, idempotency_key=project_id + "-source")
    assert accepted.status_code == 202, accepted.body.code
    operation = accepted.body.operation_id

    run_git = ExternalGitSourceImporter._run_git

    def local_git(importer, args, *, cwd=None, timeout=120):
        if args[0] != "fetch":
            return run_git(importer, args, cwd=cwd, timeout=timeout)
        return subprocess.run(
            ["git", *args[:-2], str(repo), args[-1]], cwd=cwd,
            capture_output=True, encoding="utf-8", umask=0o077, timeout=timeout,
        )

    with patch.object(ExternalGitSourceImporter, "_run_git", local_git):
        imported = hub.eng.source_import(operation)
    assert imported["state"] == "registered", imported["code"]
    source = sources.query(hub.actor, project_id, operation)
    assert source.registration.source_ref.revision == commit
    hub.source_ref = source.registration.source_ref
    return source


def _create_gated_task(hub, http, project: str, mode: str, *, skip_allowed: bool) -> str:
    """从临时 Git 仓库导入项目，由建任务接口登记人工测试策略和可写路径。"""
    repo = hub.directory / project
    repo.mkdir()
    shutil.copytree(ROOT / "examples" / "node-pair", repo, dirs_exist_ok=True)
    descriptor = json.loads((repo / "cloudhelm.project.json").read_text(encoding="utf-8"))
    descriptor["preview"] = ({"mode": "none"} if mode == "none" else
                             {"mode": mode, "entry_service": "web", "container_port": 8080})
    (repo / "cloudhelm.project.json").write_text(json.dumps(descriptor), encoding="utf-8")

    def git(*args):
        return subprocess.check_output(["git", "-c", "user.name=CloudHelm", "-c", "user.email=test@example.invalid",
            "-c", "commit.gpgSign=false", *args], cwd=repo, encoding="utf-8").strip()

    git("init", "--quiet", "--initial-branch=dev")
    git("add", ".")
    git("commit", "--quiet", "-m", "人工测试样例")
    source = _import_repository(hub, project, repo, git("rev-parse", "HEAD"), project)
    config = UpsertModelConfigRequest(config_id=project, display_name="离线验证", auth_mode="none",
        base_url="https://offline.invalid/v1", default_model_name="offline", set_as_default=True,
        models=({"model_id": "offline", "pricing": {"basis": "free"}},))
    status, saved = ModelConfigApplication(hub.api.normal, hub.api.control).upsert_config(
        hub.actor, config, project_id=project, idempotency_key=project + "-config")
    assert status == 201, saved.code
    body = dict(title=project, goal="检查候选产物和人工测试结论", budget={"amount": "10", "currency": "USD"},
        expected_project_revision=source.accepted_project_revision, source_ref=source.registration.source_ref.model_dump(),
        writable_globs=["web/version.txt"],
        resource_policy="project-development", human_test="required")
    if skip_allowed:
        body["skip_allowed"] = True
    registry = importlib.import_module("services.dev-runner.engineering_registry")
    with patch.object(registry, "EngineeringRegistry", return_value=hub.eng.registry):
        created = http.post(f"/api/projects/{project}/project-tasks",
                            headers={"Idempotency-Key": project + "-create"}, json=body)
    assert created.status_code == 201, created.text
    return created.json()["task"]["task_id"]


def _check_human_round(hub, http, system_engine, project, mode, *, skip_allowed=False, conclusion=None):
    task_id = _create_gated_task(hub, http, project, mode, skip_allowed=skip_allowed)

    def current():
        return hub.tasks.query(hub.actor, task_id)

    def awaiting_test():
        view = current()
        if (view.state == "active" and view.stage == "needs_attention"
                and view.attention is not None and view.attention.kind == "human_test"
                and all(i.state == "accepted" for i in view.work_items if i.required)):
            return view

    def debug():
        return _task_debug(hub.api.control, task_id, system_engine)

    task = _wait_until(awaiting_test, label=project + "_human_test", on_timeout=debug)
    options = http.get(f"/api/tasks/{task_id}/human-test-options")
    assert options.status_code == 200, options.text
    opts = options.json()
    review = mode == "none"
    blocker = None if review else "formal_preview_not_registered"
    assert opts["unavailable_reason"] == blocker and opts["skip_allowed"] is skip_allowed
    candidate, = opts["candidates"]
    assert candidate["preview_mode"] == mode
    assert candidate["verification_mode"] == ("artifact_review" if review else "live_preview")
    start = http.post(f"/api/tasks/{task_id}/human-tests", headers={"Idempotency-Key": project + "-start"},
        json={**guard(task), "tester_id": opts["tester_id"], "candidate_id": candidate["candidate_id"],
              "test_config_ref": candidate["test_config_ref"], "dataset_ref": candidate["dataset_ref"]})
    if blocker and not skip_allowed:
        assert start.status_code == 409 and start.json()["code"] == blocker, start.text
        assert http.get(f"/api/tasks/{task_id}/human-tests").json() == []
        assert current().completion_report_id is None
        return
    assert start.status_code == 202, start.text
    session = start.json()["session"]
    _expect_validation_error(
        lambda: HumanTestSession.model_validate({k: v for k, v in session.items() if k != "verification_mode"}),
        label="human_test_session_missing_verification_mode",
    )
    _expect_validation_error(
        lambda: HumanTestSession.model_validate({k: v for k, v in session.items() if k != "verification_report_ref"}),
        label="human_test_session_report_mismatch",
    )
    _expect_validation_error(
        lambda: HumanTestSession.model_validate({
            k: v for k, v in session.items()
            if k not in {"verification_report_id", "verification_report_ref", "build_operation_id", "build_evidence_ref"}
        }),
        label="human_test_session_missing_both_evidences",
    )
    _expect_validation_error(
        lambda: HumanTestSession.model_validate({
            **{k: v for k, v in session.items() if k not in {"verification_report_id", "verification_report_ref"}},
            "build_operation_id": "build-op-only",
            "build_evidence_ref": None,
        }),
        label="human_test_session_build_evidence_mismatch",
    )
    build_only_session = HumanTestSession.model_validate({
        **{k: v for k, v in session.items() if k not in {"verification_report_id", "verification_report_ref"}},
        "build_operation_id": "build-op-verified",
        "build_evidence_ref": session["verification_report_ref"],
    })
    assert build_only_session.verification_report_ref is None and build_only_session.build_evidence_ref is not None
    assert session["verification_mode"] == candidate["verification_mode"]
    assert session["environment_id"] is None and session["preparation_reason"] == blocker
    assert session["verification_report_ref"] == candidate["verification_report_ref"]
    assert session["verification_report_ref"]["object_id"] == session["verification_report_id"]
    assert session["artifact_refs"] == candidate["artifact_refs"] and len(session["artifact_refs"]) == 2
    assert session["policy"]["is_completion_gate"] and session["policy"]["skip_allowed"] is skip_allowed

    def post(action, key, **payload):
        request = {**guard(current()), "expected_session_revision": session["revision"], **payload}
        return http.post(f"/api/human-tests/{session['session_id']}/{action}",
                         headers={"Idempotency-Key": project + "-" + key}, json=request)

    if review:
        assert session["state"] == "awaiting_human" and session["passed_check_ids"]
        if not skip_allowed:
            session = post("activity", "activity").json()["session"]
            assert session["state"] == "testing"
            session = post("renew", "renew").json()["session"]
            assert session["renewed_at"] is not None
            denied = post("conclusion", "deny-skip", conclusion="skipped", skip_reason="尝试跳过")
            assert denied.status_code == 409 and denied.json()["code"] == "human_skip_not_allowed", denied.text
    else:
        assert session["state"] == "preparing" and not session["passed_check_ids"]
        ready = post("ready", "deny-ready")
        assert ready.status_code == 409 and ready.json()["code"] == "human_test_not_ready", ready.text
        denied = post("conclusion", "deny-pass", conclusion="passed")
        assert denied.status_code == 409 and denied.json()["code"] == "human_test_not_active", denied.text
        assert current().completion_report_id is None

    reason = "根据项目策略跳过人工测试" if conclusion == "skipped" else None
    feedback = {"summary": "产物的输出格式需要调整"} if conclusion == "changes_requested" else None
    response = post("conclusion", "conclude", conclusion=conclusion, feedback=feedback, skip_reason=reason)
    assert response.status_code == 200, response.text
    closed = response.json()["session"]
    assert closed["state"] == "completed" and closed["conclusion"]["conclusion"] == conclusion
    if conclusion == "changes_requested":
        assert closed["feedback"]["summary"] == feedback["summary"] and current().completion_report_id is None
        return

    done = _wait_until(lambda: (view if (view := current()).state == "completed" else None),
                       label=project + "_completion", on_timeout=debug)
    report = http.get(f"/api/tasks/{task_id}/completion-report")
    assert report.status_code == 200, report.text
    with hub.api.control.connect() as connection:
        report_ids = connection.scalars(select(task_completion_reports.c.report_id).where(
            task_completion_reports.c.task_id == task_id)).all()
    assert report_ids == [done.completion_report_id] == [report.json()["report_id"]]
    basis = report.json()["basis"]
    assert basis["input_set_ref"] == session["final_input_set_ref"]
    assert session["verification_report_ref"] in basis["required_evidence_refs"]
    if review:
        assert set(session["passed_check_ids"]) == set(basis["required_check_ids"])
    fact = basis["human_test"]
    assert fact["session_id"] == session["session_id"] and fact["conclusion"] == conclusion
    assert fact["skip_reason"] == reason and fact["authorized_human_conclusion"] and fact["applicable_to_final_input"]
    return done


def check_a5_artifact_review_e2e() -> dict[str, object]:
    """临时 PostgreSQL、DBOS 和托管 Git 运行真实任务。离线替代模型、构建和自动检查的执行器。"""
    with isolated_hub() as (fixture, owner_session_id), services(fixture, owner_session_id) as hub:
        previews = PreviewEnvironmentApplication(hub.api.normal, hub.api.control, load_installation=False)
        prepare = Mock(side_effect=AssertionError("产物核验和预览受阻的轮次都不应申请预览"))
        human_tests = HumanTestApplication(hub.api.normal, hub.api.control,
            prepare=prepare, readiness=previews.readiness, stop=None, can_renew=None, create_repair=None,
            preview_blocker=previews.start_blocker, client=hub.client)
        app = importlib.import_module("services.hub-api.app").create_app()
        app.state.runtime = SimpleNamespace(
            pools=hub.api, client=hub.client, tasks=hub.tasks, agents=hub.agents, human_tests=human_tests,
            preview_environments=previews, previews=PreviewAccessApplication(hub.api.normal, hub.api.control),
        )
        auth = importlib.import_module("services.hub-api.auth")
        app.dependency_overrides[auth.normal_actor] = app.dependency_overrides[auth.control_actor] = lambda: hub.actor
        system_engine = create_engine_from_settings(fixture.settings("worker"), purpose="dbos")
        temp_reg = TemporaryRegistry(hub.directory)
        temp_reg.storage.observe = lambda: None
        with closing(TestClient(app)) as http, closing(eng_runtime_module.EngineeringRuntime(
            hub.worker.normal, hub.worker.control, temp_reg, client=hub.client,
        )) as engineering:
            hub.eng = engineering
            engineering._development.registered_readers = lambda binding: ()
            worker_tasks = TaskApplication(hub.worker.normal, hub.worker.control, hub.client, build_control=engineering)
            worker_agents = AgentRuntimeApplication(
                hub.worker.normal, hub.client, control_engine=hub.worker.control,
                source_loader=engineering.load_source_context,
                handoff_loader=engineering.load_handoff_context,
                workspace_reader=engineering.read_workspace_code,
                workspace_editor=engineering.read_workspace_code,
                stage_workspace_content=engineering.stage_mutation_content,
                development_application=engineering.development,
                environment_log_reader=engineering._development.read_logs,
                build_definition_loader=engineering.build_definition,
                build_result_reader=engineering.read_build_result,
                workspace_sandbox_runner=engineering._development.run_sandbox_tool,
                candidate_reader=engineering.read_candidate_code,
                engineering_registration=temp_reg.registration,
            )
            router = _FastDevRouter()
            transport = httpx.MockTransport(router.respond)

            clear_autopilot_handlers()
            try:
                with (
                    patch.object(runtime_app_module, "run_turn", partial(runtime_app_module.run_turn, transport=transport)),
                    patch.object(final_verification, "run_final_verification", side_effect=_fast_final_verification),
                    patch("modules.workspaces.candidate_freeze._container_ids", lambda: ()),
                ):
                    DBOS(config=DBOSConfig(
                        name=APPLICATION_NAME, application_version=APPLICATION_VERSION,
                        executor_id=f"cloudhelm-stage-a-{fixture.baseline.installation_id}",
                        system_database_engine=system_engine, dbos_system_schema=DBOS_SCHEMA,
                        run_migrations=False, serializer=DBOSPortableJSONSerializer(),
                        use_listen_notify=True, max_executor_threads=4, sys_db_polling_concurrency=1,
                        enable_otlp=False, enable_patching=False,
                        log_level="CRITICAL", console_log_level="CRITICAL",
                    ))
                    check_op = partial(check_execution.execute_check, engineering)
                    build_op = partial(_fast_build, engineering)
                    register_task_workflows(worker_tasks)
                    register_workspace_workflows(engineering.workspace_operation)
                    register_build_workflows(build_op)
                    register_agent_workflows(worker_agents)
                    register_merge_workflows(engineering.merge_operation, check_op, lambda op: None)
                    register_development_autopilot_handlers()
                    register_integration_autopilot_handlers()
                    register_autopilot_workflows(AutopilotRuntime(
                        engine=hub.worker.normal, control_engine=hub.worker.control, client=hub.client,
                        tasks=worker_tasks, engineering=engineering, agent_runtime=worker_agents,
                    ))
                    DBOS.listen_queues(QUEUES)
                    DBOS.launch()
                    for q in QUEUES:
                        DBOS.register_queue(q, worker_concurrency=1, global_concurrency=1, polling_interval_sec=0.1)

                    check_round = partial(_check_human_round, hub, http, system_engine)
                    done = check_round("a5-pass", "none", conclusion="passed")
                    check_round("a5-skip", "none", skip_allowed=True, conclusion="skipped")
                    check_round("a5-blocked", "web_http")
                    check_round("a5-web-skip", "web_http", skip_allowed=True, conclusion="skipped")
                    check_round("a5-rework", "none", skip_allowed=True, conclusion="changes_requested")
                    prepare.assert_not_called()
                    return {
                        "a5_artifact_review_e2e": "ok", "a5_blocked_preview": "ok",
                        "completed_task_id": done.task_id, "completion_report_id": done.completion_report_id,
                        "prepare_called": prepare.call_count,
                    }
            finally:
                DBOS.destroy(destroy_registry=True)
                clear_autopilot_handlers()
                system_engine.dispose()


def main() -> None:
    results = {}
    results.update(check_a1_descriptor())
    results.update(check_a2_models_and_proxy())
    results.update(check_a3_network_rules())
    results.update(check_a4_preview_profiles())
    results.update(check_a5_artifact_review_e2e())
    print(json.dumps(results, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
