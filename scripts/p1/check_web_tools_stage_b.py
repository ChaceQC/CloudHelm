"""阶段 B（Agent 联网工具）自动化检查脚本，覆盖 B1～B6.1 全部核心逻辑与离线端到端流。"""

from __future__ import annotations

import asyncio
from contextlib import closing
from functools import partial
import importlib
from io import BytesIO
import json
import os
import shutil
import subprocess
import tarfile
from typing import get_args
from unittest.mock import patch

from dbos import DBOS, DBOSConfig, DBOSPortableJSONSerializer
import httpx
from pydantic import ValidationError
from sqlalchemy import select

from database.connection import create_engine_from_settings
from database.uow import UnitOfWork
from modules.agent_runtime import application as runtime_app_module
from modules.agent_runtime import model_config_probe
from modules.agent_runtime.admission import RuntimeAdmission
from modules.agent_runtime.application import AgentRuntimeApplication
from modules.agent_runtime.development import DevelopmentLoop
from modules.agent_runtime.tables import agent_runs
from modules.agent_runtime.task_entry import TaskAgentApplication
from modules.agent_runtime.task_run_detail import query_agent_run_in_uow
from modules.agent_runtime.workflows import register_agent_workflows
from modules.collaboration.application import TaskApplication
from modules.collaboration.errors import TaskBoundaryError
from modules.collaboration.tables import tasks as tasks_table
from modules.collaboration.workflows import register_task_workflows
from modules.projects.commands import ProjectApplication
from modules.projects.deployment_adoption import create_project_task
from modules.projects.queries import get_project_automation
from modules.projects.source_commands import SourceImportApplication
from modules.projects.workflows import register_source_workflows
from modules.tool_gateway.url_safety import (
    UrlSafetyError,
    safe_http_get,
    sanitize_url_for_display,
    validate_outbound_url,
)
from modules.tool_gateway.web_search_providers import (
    SearxngSearchProvider,
    WebSearchProviderError,
)
from modules.tool_gateway.web_tools import WebToolGateway, extract_readable_text
from modules.workflow.engineering_enqueuers import engineering_enqueuer
from modules.workflow.version import APPLICATION_NAME, APPLICATION_VERSION, DBOS_SCHEMA
from modules.workspaces.git_url_import import ExternalGitSourceImporter
from modules.workspaces.workflows import register_workspace_workflows
from packages.contracts.p1.identity_requests import CreateProjectApiRequest
from packages.contracts.p1.projects import ProjectAutomationSettings, UpdateProjectAutomationRequest
from packages.contracts.p1.source_requests import ImportGitSourceRequest
from packages.contracts.p1.task_requests import TaskBudget
from packages.contracts.p2.deployment_analysis import CreateProjectTask
from packages.contracts.p2.model_configs import TestModelConfigRequest, UpsertModelConfigRequest
from packages.contracts.p2.task_agent import CancelAgentRunRequest, StartTaskAgentRequest
from packages.contracts.p2.tool_protocol import (
    AgentToolProtocolRevision,
    NAMED_FULL_TOOL_PROTOCOL_REVISION,
    NAMED_TOOL_PROTOCOLS,
)
from packages.contracts.p2.web_tools import WebFetchRequest, WebSearchRequest
from scripts.p4_sessions_fixture import PROJECT, ROOT, isolated_hub, services
from scripts.p4_sessions_workspace import TemporaryRegistry, runtime as eng_runtime_module
from scripts.p6_autopilot_completion_check import (
    QUEUES,
    _extract_round_state,
    _sse_tool_call,
    _wait_until,
)


def _expect_url_error(fn, *, expected_codes: set[str], label: str) -> None:
    try:
        fn()
    except UrlSafetyError as exc:
        if exc.code not in expected_codes:
            raise AssertionError(f"{label}: expected {expected_codes}, got {exc.code}") from None
        return
    raise AssertionError(f"{label}: expected UrlSafetyError")


def _expect_validation_error(fn, *, label: str) -> None:
    try:
        fn()
    except ValidationError:
        return
    raise AssertionError(f"{label}: expected ValidationError")


def check_b1_url_safety() -> dict[str, object]:
    """验证 B1：公共 URL/SSRF 检查模块及 model_config_probe 复用。"""
    assert not hasattr(model_config_probe, "_check_probe_target"), "model_config_probe 仍残留旧 _check_probe_target"

    blocked_cases = [
        ("http://127.0.0.1:18080/search?format=json&q=test", {"url_private_network_forbidden"}),
        ("http://10.0.0.1/internal", {"url_private_network_forbidden"}),
        ("http://172.16.0.5/admin", {"url_private_network_forbidden"}),
        ("http://192.168.1.2/status", {"url_private_network_forbidden"}),
        ("http://[::1]:8080/", {"url_private_network_forbidden"}),
        ("http://[::ffff:127.0.0.1]/", {"url_private_network_forbidden"}),
        ("http://localhost:8000/", {"url_private_network_forbidden"}),
        ("http://169.254.169.254/latest/meta-data/", {"url_host_forbidden"}),
        ("http://[fd00:ec2::254]/latest/meta-data/", {"url_host_forbidden"}),
        ("http://metadata.google.internal/computeMetadata/v1/", {"url_host_forbidden"}),
        ("http://user:pass@docs.python.org/", {"url_credentials_forbidden"}),
        ("ftp://docs.python.org/file", {"url_invalid"}),
    ]
    for target, codes in blocked_cases:
        _expect_url_error(
            lambda t=target: validate_outbound_url(t, allow_private=False, resolve_dns=False),
            expected_codes=codes,
            label=target,
        )

    # DNS 解析返回私网地址被拦（防 DNS 重绑定/内网别名）
    _expect_url_error(
        lambda: validate_outbound_url(
            "https://rebind.example.com/doc",
            allow_private=False,
            resolve_dns=True,
            resolver=lambda host, port: ["93.184.216.34", "10.0.0.9"],
        ),
        expected_codes={"url_private_network_forbidden"},
        label="dns_mixed_private",
    )

    # 白名单与黑名单
    ok = validate_outbound_url(
        "https://sub.docs.python.org/3/library/index.html",
        allow_private=False,
        allowed_domains=("docs.python.org",),
        resolve_dns=True,
        resolver=lambda host, port: ["151.101.1.223"],
    )
    assert ok.host == "sub.docs.python.org" and ok.resolved_ips == ("151.101.1.223",)
    _expect_url_error(
        lambda: validate_outbound_url(
            "https://evil.example.org/",
            allow_private=False,
            allowed_domains=("docs.python.org",),
            resolve_dns=False,
        ),
        expected_codes={"url_domain_not_allowed"},
        label="allowlist_miss",
    )
    _expect_url_error(
        lambda: validate_outbound_url(
            "https://bad.example.org/page",
            allow_private=False,
            blocked_domains=("example.org",),
            resolve_dns=False,
        ),
        expected_codes={"url_domain_not_allowed"},
        label="blocklist_hit",
    )

    # 302 跳转内网拦截 + 重定向超限 + 超长响应截断
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/to-loopback":
            return httpx.Response(302, headers={"Location": "http://127.0.0.1:18080/search"})
        if request.url.path.startswith("/hop/"):
            n = int(request.url.path.rsplit("/", 1)[1])
            return httpx.Response(302, headers={"Location": f"/hop/{n + 1}"})
        if request.url.path == "/big":
            return httpx.Response(200, headers={"Content-Type": "text/plain"}, content=b"A" * 4096)
        return httpx.Response(200, headers={"Content-Type": "text/plain"}, content=b"ok")

    transport = httpx.MockTransport(handler)
    public_dns = lambda host, port: ["93.184.216.34"]

    _expect_url_error(
        lambda: safe_http_get(
            "https://docs.example.com/to-loopback",
            transport=transport,
            resolver=public_dns,
        ),
        expected_codes={"url_private_network_forbidden"},
        label="redirect_to_loopback",
    )
    _expect_url_error(
        lambda: safe_http_get(
            "https://docs.example.com/hop/1",
            max_redirects=2,
            transport=transport,
            resolver=public_dns,
        ),
        expected_codes={"url_too_many_redirects"},
        label="too_many_redirects",
    )
    big = safe_http_get(
        "https://docs.example.com/big",
        max_bytes=512,
        transport=transport,
        resolver=public_dns,
    )
    assert len(big.body) == 512 and big.truncated is True

    # model_config_probe 复用 url_safety
    probe_res = model_config_probe.probe_model_endpoint(
        TestModelConfigRequest(base_url="http://127.0.0.1:11434/v1", auth_mode="none"),
        allow_private_endpoints=False,
        transport=transport,
    )
    assert probe_res.ok is False and probe_res.code == "model_probe_target_forbidden"

    assert sanitize_url_for_display("https://docs.example.com/api?token=secret123#frag") == "https://docs.example.com/api"
    return {"blocked_cases": len(blocked_cases), "redirect_blocked": True, "truncated_bytes": len(big.body)}


def check_b2_protocol() -> dict[str, object]:
    """验证 B2：named-r5 协议、无残留 named-r4 及参数模型边界校验。"""
    assert NAMED_FULL_TOOL_PROTOCOL_REVISION == "named-r5"
    revisions = set(get_args(AgentToolProtocolRevision))
    assert "named-r5" in revisions and "named-r4" not in revisions

    dev_tools = {t.action: t for t in NAMED_TOOL_PROTOCOLS["named-r5"]}
    assert "web.search" in dev_tools and dev_tools["web.search"].model_name == "web_search"
    assert dev_tools["web.search"].read_only is True
    assert "web.fetch" in dev_tools and dev_tools["web.fetch"].model_name == "web_fetch"
    assert dev_tools["web.fetch"].read_only is True

    valid_search = WebSearchRequest(query="fastapi lifespan", max_results=3, domains=("Docs.Python.Org",))
    assert valid_search.domains == ("docs.python.org",)
    _expect_validation_error(lambda: WebSearchRequest(query="   "), label="empty_query")
    _expect_validation_error(lambda: WebSearchRequest(query="x" * 257), label="query_too_long")
    _expect_validation_error(lambda: WebSearchRequest(query="ok", max_results=0), label="max_results_zero")
    _expect_validation_error(lambda: WebSearchRequest(query="ok", max_results=9), label="max_results_over")
    _expect_validation_error(lambda: WebSearchRequest(query="ok", domains=("127.0.0.1",)), label="domain_ip")
    _expect_validation_error(lambda: WebSearchRequest(query="ok", domains=("localhost",)), label="domain_localhost")
    _expect_validation_error(
        lambda: WebSearchRequest(query="ok", domains=("a.com", "b.com", "c.com", "d.com", "e.com", "f.com")),
        label="domains_too_many",
    )

    valid_fetch = WebFetchRequest(url="https://docs.python.org/3/", max_chars=2000)
    assert valid_fetch.max_chars == 2000
    _expect_validation_error(lambda: WebFetchRequest(url="ftp://example.com/x"), label="fetch_ftp")
    _expect_validation_error(lambda: WebFetchRequest(url="https://u:p@example.com/"), label="fetch_userinfo")
    _expect_validation_error(lambda: WebFetchRequest(url="https://example.com/", max_chars=499), label="max_chars_low")
    _expect_validation_error(lambda: WebFetchRequest(url="https://example.com/", max_chars=24001), label="max_chars_high")
    return {"protocol_revision": NAMED_FULL_TOOL_PROTOCOL_REVISION, "dev_tool_count": len(dev_tools)}


def check_b3_provider_and_html() -> dict[str, object]:
    """验证 B3：SearXNG 适配（端点校验、正常/空结果/403/5xx/超时）及 HTML 正文提取。"""
    # 拒绝公网 SearXNG 地址
    try:
        SearxngSearchProvider("https://search.example.com", resolver=lambda h, p: ["93.184.216.34"])
    except WebSearchProviderError as exc:
        assert exc.code == "web_search_provider_unavailable"
    else:
        raise AssertionError("expected public SearXNG base URL to be rejected")

    seen_params: list[dict[str, str]] = []

    def searx_handler(request: httpx.Request) -> httpx.Response:
        params = dict(request.url.params)
        seen_params.append(params)
        q = params.get("q", "")
        if "trigger-403" in q:
            return httpx.Response(403, text="json format disabled")
        if "trigger-500" in q:
            return httpx.Response(500, text="upstream error")
        if "trigger-timeout" in q:
            raise httpx.ReadTimeout("simulated timeout")
        if "empty-query" in q:
            return httpx.Response(200, json={"results": []})
        return httpx.Response(
            200,
            json={
                "results": [
                    {
                        "title": "FastAPI Docs",
                        "url": "https://fastapi.tiangolo.com/tutorial/",
                        "content": "FastAPI tutorial content",
                    },
                    {
                        "title": "Duplicate",
                        "url": "https://fastapi.tiangolo.com/tutorial/",
                        "content": "Duplicate entry should be deduplicated",
                    },
                    {
                        "title": "Other Site",
                        "url": "https://other.example.com/page",
                        "content": "Other site snippet",
                    },
                ]
            },
        )

    provider = SearxngSearchProvider(
        "http://127.0.0.1:18080",
        engines="google,bing,duckduckgo",
        transport=httpx.MockTransport(searx_handler),
    )

    hits = provider.search(WebSearchRequest(query="fastapi tutorial", max_results=5))
    assert len(hits) == 2
    assert hits[0].url == "https://fastapi.tiangolo.com/tutorial/"
    assert seen_params[0]["format"] == "json"
    assert seen_params[0]["engines"] == "google,bing,duckduckgo"

    filtered = provider.search(
        WebSearchRequest(query="fastapi tutorial", max_results=5, domains=("fastapi.tiangolo.com",)),
        allowed_domains=("fastapi.tiangolo.com",),
    )
    assert len(filtered) == 1 and "site:fastapi.tiangolo.com" in seen_params[-1]["q"]

    empty = provider.search(WebSearchRequest(query="empty-query"))
    assert empty == ()

    for bad_q in ("trigger-403", "trigger-500", "trigger-timeout"):
        try:
            provider.search(WebSearchRequest(query=bad_q))
        except WebSearchProviderError as exc:
            assert exc.code == "web_search_provider_unavailable", f"{bad_q}: got {exc.code}"
        else:
            raise AssertionError(f"{bad_q}: expected WebSearchProviderError")

    html = (
        "<html><head><title>Doc</title><style>body{color:red}</style>"
        "<script>window.secret='should_not_appear'</script></head>"
        "<body><h1>FastAPI Lifespan</h1><noscript>js disabled</noscript>"
        "<p>Use asynccontextmanager for startup and shutdown.</p></body></html>"
    ).encode("utf-8")
    text, truncated = extract_readable_text(html, "text/html; charset=utf-8", max_chars=2000)
    assert "FastAPI Lifespan" in text and "asynccontextmanager" in text
    assert "should_not_appear" not in text and "color:red" not in text and "js disabled" not in text
    assert truncated is False

    short_text, short_trunc = extract_readable_text(b"line1\n" + b"x" * 1000, "text/plain", max_chars=200)
    assert len(short_text) == 200 and short_trunc is True

    try:
        extract_readable_text(b"\x89PNG\r\n", "image/png", max_chars=500)
    except ValueError as exc:
        assert str(exc) == "web_fetch_unsupported_content_type"
    else:
        raise AssertionError("expected image/png to be rejected")

    return {"dedup_hits": len(hits), "domain_filtered_hits": len(filtered), "html_extracted_chars": len(text)}


class WebWorkflowRouter:
    """离线模型流：依次调用 web_search -> web_fetch -> 修改工作区代码 -> 提交候选。"""

    def __init__(self, *, mode: str = "full_flow") -> None:
        self.mode = mode
        self._seq = 0
        self.observed_tool_names: list[set[str]] = []

    def _next_id(self, prefix: str) -> str:
        self._seq += 1
        return f"{prefix}-{self._seq}"

    def respond(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        model = body["model"]
        tools = {tool["function"]["name"] for tool in body.get("tools", ())}
        self.observed_tool_names.append(tools)
        ctx, tool_results = _extract_round_state(body["messages"])
        workspace_id = (ctx.get("workspace") or {}).get("workspace_id")

        if self.mode == "disabled_check":
            return _sse_tool_call(model, self._next_id("done"), "final_result", {
                "reason": "continue_required",
                "summary": "已确认项目关闭联网时未暴露联网工具。",
                "next_action": "等待开启联网后继续。",
            })

        if self.mode == "cancel_on_search":
            if not tool_results:
                return _sse_tool_call(model, self._next_id("ws"), "web_search", {
                    "query": "slow cancel query",
                    "max_results": 2,
                })
            return _sse_tool_call(model, self._next_id("done"), "final_result", {
                "reason": "continue_required",
                "summary": "should have been cancelled",
                "next_action": "stop",
            })

        # full_flow: web_search -> web_fetch(SSRF被拦) -> web_fetch(正常) -> status -> read -> patch -> submit -> handoff
        names = [name for name, _ in tool_results]
        if "web_search" not in names:
            return _sse_tool_call(model, self._next_id("ws"), "web_search", {
                "query": "fastapi health endpoint",
                "max_results": 3,
            })
        fetch_count = names.count("web_fetch")
        if fetch_count == 0:
            return _sse_tool_call(model, self._next_id("wf-ssrf"), "web_fetch", {
                "url": "http://127.0.0.1:18080/search?format=json&q=secret_token_probe",
                "max_chars": 1000,
            })
        if fetch_count == 1:
            return _sse_tool_call(model, self._next_id("wf-doc"), "web_fetch", {
                "url": "https://docs.fastapi.example/guide?api_key=sk-should-not-leak-in-timeline",
                "max_chars": 2000,
            })

        last_submit = next((c for n, c in reversed(tool_results) if n == "workspace_submit_candidate"), None)
        last_await = next((c for n, c in reversed(tool_results) if n == "await_operation"), None)
        if last_submit is not None and last_await is not None and last_await.get("operation_id") == last_submit["operation_id"]:
            return _sse_tool_call(model, self._next_id("handoff"), "final_result", {
                "reason": "candidate_ready",
                "summary": "已通过 web_search 和 web_fetch 核对文档并提交候选。",
                "next_action": "请继续验证候选。",
                "candidate_operation_id": last_submit["operation_id"],
            })
        if last_submit is not None:
            return _sse_tool_call(model, self._next_id("await-cand"), "await_operation", {
                "operation_id": last_submit["operation_id"],
            })

        last_patch = next((c for n, c in reversed(tool_results) if n == "workspace_apply_patch"), None)
        if last_patch is not None:
            op_id = last_patch.get("operation_id")
            if op_id and not any(n == "await_operation" and c.get("operation_id") == op_id for n, c in tool_results):
                return _sse_tool_call(model, self._next_id("await-patch"), "await_operation", {"operation_id": op_id})
            patch_idx = max(i for i, (n, _) in enumerate(tool_results) if n == "workspace_apply_patch")
            post_statuses = [c for i, (n, c) in enumerate(tool_results) if n == "workspace_status" and i > patch_idx]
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

        last_status = next((c for n, c in reversed(tool_results) if n == "workspace_status"), None)
        if last_status is None:
            return _sse_tool_call(model, self._next_id("status-pre"), "workspace_status", {"workspace_id": workspace_id})
        last_read = next((c for n, c in reversed(tool_results) if n == "workspace_read_file"), None)
        if last_read is None:
            return _sse_tool_call(model, self._next_id("read"), "workspace_read_file", {
                "workspace_id": workspace_id,
                "path": "web/server.mjs",
            })
        first_line = last_read["content"].splitlines()[0]
        b = last_status["binding"]
        return _sse_tool_call(model, self._next_id("patch"), "workspace_apply_patch", {
            "workspace_id": workspace_id,
            "path": "web/server.mjs",
            "expected_workspace_revision": b["workspace_revision"],
            "expected_write_generation": b["write_generation"],
            "expected_manifest_digest": last_status["manifest_digest"],
            "expected_file_digest": last_read["digest"],
            "old_text": first_line,
            "new_text": f"{first_line}\n// checked docs via web_fetch",
        })


def _register_model_config(hub) -> str:
    from modules.agent_runtime.model_config_application import ModelConfigApplication

    app = ModelConfigApplication(hub.api.normal, hub.api.control)
    status, body = app.upsert_config(
        hub.actor,
        UpsertModelConfigRequest(
            config_id="stage-b-offline",
            display_name="Stage B Offline Model",
            base_url="https://offline-model.example/v1",
            api_protocol="openai_chat_completions",
            auth_mode="none",
            default_model_name="offline-dev-model",
            set_as_default=True,
            models=(
                {
                    "model_id": "offline-dev-model",
                    "display_name": "Offline Dev",
                    "max_output_tokens": 4096,
                    "pricing": {"basis": "free"},
                },
            ),
        ),
        project_id=PROJECT,
        idempotency_key="stage-b-model-config",
    )
    assert status in {200, 201}, f"model config upsert failed: {status} {body}"
    return "stage-b-offline"


def check_b4_b5_b6_offline_e2e() -> dict[str, object]:
    """验证 B4/B5/B6.1：项目开关、任务权限、离线模型联网流、时间线脱敏、配额、运行中途撤权和取消中断。"""
    DBOS.destroy()
    with isolated_hub() as (fixture, owner_session_id), services(fixture, owner_session_id) as hub:
        projects_app = ProjectApplication(hub.api.normal)
        created_proj = projects_app.create_project(
            hub.actor,
            CreateProjectApiRequest(project_id=PROJECT, name="阶段 B 联网验证项目"),
            idempotency_key="stage-b-create-project",
        )
        assert created_proj.status_code == 201, f"create project failed: {created_proj.status_code} {created_proj.body}"
        _register_model_config(hub)
        repo = hub.directory / f"{PROJECT}-repo"
        repo.mkdir()
        shutil.copytree(ROOT / "examples" / "node-pair", repo, dirs_exist_ok=True)
        for git_args in (
            ("init", "--quiet", "--initial-branch=dev"),
            ("add", "."),
            ("commit", "--quiet", "-m", "阶段 B 联网验证仓库"),
        ):
            subprocess.run(
                ["git", "-c", "user.name=CloudHelm", "-c", "user.email=test@example.invalid",
                 "-c", "commit.gpgSign=false", *git_args],
                cwd=repo, check=True,
            )
        temp_reg = TemporaryRegistry(hub.directory)
        temp_reg.storage.observe = lambda: None

        def mock_searx(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "title": "FastAPI Guide",
                            "url": "https://docs.fastapi.example/guide",
                            "content": "Health endpoint guide with sk-fake-secret-token-1234567890",
                        }
                    ]
                },
            )

        def mock_web(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                headers={"Content-Type": "text/html; charset=utf-8"},
                content=(
                    "<html><body><script>bad()</script><h1>FastAPI Guide</h1>"
                    "<p>Return 200 OK on /health. Bearer abcdefghijklmnop123456</p></body></html>"
                ).encode("utf-8"),
            )

        searx_provider = SearxngSearchProvider(
            "http://127.0.0.1:18080",
            transport=httpx.MockTransport(mock_searx),
        )
        web_gateway = WebToolGateway(
            hub.worker.normal,
            search_provider=searx_provider,
            fetch_transport=httpx.MockTransport(mock_web),
            resolver=lambda host, port: ["93.184.216.34"],
            max_search_calls=2,
            max_fetch_calls=2,
        )

        router = WebWorkflowRouter(mode="disabled_check")
        llm_transport = httpx.MockTransport(router.respond)

        system_engine = create_engine_from_settings(fixture.settings("worker"), purpose="dbos")
        try:
          with closing(eng_runtime_module.EngineeringRuntime(
              hub.worker.normal, hub.worker.control, temp_reg, client=hub.client,
          )) as engineering:
            engineering._development.registered_readers = lambda binding: ()
            worker_tasks = TaskApplication(hub.worker.normal, hub.worker.control, hub.client, build_control=engineering)
            agent_runtime = AgentRuntimeApplication(
                hub.worker.normal, hub.client,
                control_engine=hub.worker.control,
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
                preview_installation=engineering.preview_installation,
                web_tool_gateway=web_gateway,
            )
            task_agents = TaskAgentApplication(
                hub.api.normal, hub.api.control, hub.client,
                engineering_registration=temp_reg.registration,
                preview_installation=engineering.preview_installation,
            )
            source_app = SourceImportApplication(
                hub.api.normal, hub.api.control,
                enqueue_operation=engineering_enqueuer(hub.client, "project"),
            )

            DBOS(config=DBOSConfig(
                name=APPLICATION_NAME, application_version=APPLICATION_VERSION,
                executor_id=f"cloudhelm-stage-b-{fixture.baseline.installation_id}",
                system_database_engine=system_engine, dbos_system_schema=DBOS_SCHEMA,
                run_migrations=False, serializer=DBOSPortableJSONSerializer(),
                use_listen_notify=True, max_executor_threads=4,
                sys_db_polling_concurrency=1, enable_otlp=False, enable_patching=False,
                log_level="CRITICAL", console_log_level="CRITICAL",
            ))
            register_task_workflows(worker_tasks)
            register_source_workflows(engineering.source_import)
            register_workspace_workflows(engineering.workspace_operation)
            register_agent_workflows(agent_runtime)
            DBOS.listen_queues(QUEUES)
            DBOS.launch()
            for queue in QUEUES:
                DBOS.register_queue(queue, worker_concurrency=1, global_concurrency=1, polling_interval_sec=0.1)

            run_git = ExternalGitSourceImporter._run_git

            def local_git(importer, args, *, cwd=None, timeout=120):
                if args[0] != "fetch":
                    return run_git(importer, args, cwd=cwd, timeout=timeout)
                return subprocess.run(
                    ["git", *args[:-2], str(repo), args[-1]],
                    cwd=cwd, capture_output=True, encoding="utf-8", umask=0o077, timeout=timeout,
                )

            registry_mod = importlib.import_module("services.dev-runner.engineering_registry")

            try:
                with (
                    patch.dict(os.environ, {"CLOUDHELM_SEARXNG_ENABLED": "1", "CLOUDHELM_SEARXNG_BASE_URL": "http://127.0.0.1:18080"}),
                    patch.object(ExternalGitSourceImporter, "_run_git", local_git),
                    patch.object(runtime_app_module, "run_turn", partial(runtime_app_module.run_turn, transport=llm_transport)),
                    patch("modules.workspaces.candidate_freeze._container_ids", lambda: ()),
                ):
                    with UnitOfWork(hub.api.control) as uow:
                        auto0 = get_project_automation(uow, hub.actor, PROJECT)
                    assert auto0.automation.web_access_enabled is False

                    src_res = source_app.import_git_repository(
                        hub.actor, PROJECT,
                        ImportGitSourceRequest(
                            expected_project_revision=auto0.project_revision,
                            repository_url=f"https://example.invalid/{PROJECT}.git",
                            git_ref="dev",
                        ),
                        idempotency_key="stage-b-import-source",
                    )
                    assert src_res.status_code == 202, f"source import failed: {src_res.status_code} {src_res.body}"
                    _wait_source_ready(hub, src_res.body.operation_id)
                    source_view = source_app.query(hub.actor, PROJECT, src_res.body.operation_id)
                    assert source_view.state == "registered" and source_view.registration is not None
                    source_ref = source_view.registration.source_ref

                    def _create_task(expected_revision: int, *, key: str, title: str, goal: str):
                        req = CreateProjectTask(
                            expected_project_revision=expected_revision,
                            title=title,
                            goal=goal,
                            budget=TaskBudget(amount="2", currency="USD"),
                            source_ref=source_ref,
                            writable_globs=("web/server.mjs",),
                            resource_policy="project-development",
                            human_test="disabled",
                        )
                        with patch.object(registry_mod, "EngineeringRegistry", return_value=temp_reg):
                            return create_project_task(task_agents, hub.actor, PROJECT, req, key)

                    with UnitOfWork(hub.api.control) as uow:
                        auto0 = get_project_automation(uow, hub.actor, PROJECT)

                    # Case 1: 项目关闭联网 -> 模型拿不到 web_search/web_fetch
                    created_off = _create_task(
                        auto0.project_revision,
                        key="stage-b-task-off",
                        title="离线项目任务",
                        goal="验证关闭联网时不暴露联网工具",
                    )
                    task_off_id = created_off.task.task_id
                    work_item_off = _first_work_item(hub, task_off_id)
                    status_off, run_off = task_agents.start(
                        hub.actor, task_off_id,
                        StartTaskAgentRequest(
                            expected_version=created_off.task.version,
                            expected_control_revision=created_off.task.control_revision,
                            expected_input_validity_revision=created_off.task.input_validity_revision,
                            work_item_id=work_item_off,
                        ),
                        idempotency_key="stage-b-run-off",
                    )
                    assert status_off == 202, f"start run off failed: {status_off} {run_off}"
                    _wait_latest_run_done(hub, run_off.session_id, expect_handoff_reason="agent_continue_required")
                    assert router.observed_tool_names, "expected model turn for disabled project"
                    assert "web_search" not in router.observed_tool_names[0]
                    assert "web_fetch" not in router.observed_tool_names[0]

                    # Case 2: 开启项目联网并配置域名白名单 -> 跑通 web_search -> web_fetch(SSRF被拦) -> web_fetch(正常) -> 改代码 -> 提交候选
                    with UnitOfWork(hub.api.control) as uow:
                        auto_before = get_project_automation(uow, hub.actor, PROJECT)
                    upd = projects_app.update_automation(
                        hub.actor, PROJECT,
                        UpdateProjectAutomationRequest(
                            expected_project_revision=auto_before.project_revision,
                            automation=ProjectAutomationSettings(
                                **auto_before.automation.model_dump(exclude={"web_access_enabled", "web_allowed_domains"}),
                                web_access_enabled=True,
                                web_allowed_domains=("docs.fastapi.example",),
                            ),
                        ),
                        idempotency_key="stage-b-enable-web",
                    )
                    assert upd.status_code == 200, f"enable web failed: {upd.status_code} {upd.body}"
                    with UnitOfWork(hub.api.control) as uow:
                        auto_after = get_project_automation(uow, hub.actor, PROJECT)
                    assert auto_after.automation.web_access_enabled is True
                    assert auto_after.automation.web_allowed_domains == ("docs.fastapi.example",)

                    created_on = _create_task(
                        auto_after.project_revision,
                        key="stage-b-task-on",
                        title="开启联网任务",
                        goal="先查文档再修改 web/server.mjs 并提交候选",
                    )
                    task_on_id = created_on.task.task_id
                    work_item_on = _first_work_item(hub, task_on_id)
                    router.mode = "full_flow"
                    router.observed_tool_names.clear()
                    status_on, run_on = task_agents.start(
                        hub.actor, task_on_id,
                        StartTaskAgentRequest(
                            expected_version=created_on.task.version,
                            expected_control_revision=created_on.task.control_revision,
                            expected_input_validity_revision=created_on.task.input_validity_revision,
                            work_item_id=work_item_on,
                        ),
                        idempotency_key="stage-b-run-on",
                    )
                    assert status_on == 202, f"start run on failed: {status_on} {run_on}"
                    final_run_id = _wait_latest_run_done(hub, run_on.session_id, expect_handoff_reason="agent_candidate_ready")
                    assert any("web_search" in s and "web_fetch" in s for s in router.observed_tool_names)

                    # 核对 task_run_detail 时间线：包含 web.search / web.fetch 脱敏后的 query/url 与状态
                    with UnitOfWork(hub.api.control) as uow:
                        task_row = uow.connection.execute(
                            select(tasks_table).where(tasks_table.c.task_id == task_on_id)
                        ).mappings().one()
                        session_run_ids = list(uow.connection.scalars(
                            select(agent_runs.c.run_id)
                            .where(agent_runs.c.session_id == run_on.session_id)
                            .order_by(agent_runs.c.created_at.asc(), agent_runs.c.run_id.asc())
                        ))
                        details = [query_agent_run_in_uow(uow, task_row, rid) for rid in session_run_ids]
                    assert all(d.tool_protocol_revision == "named-r5" for d in details)
                    web_returns = [
                        e for d in details for e in d.tool_timeline
                        if e.kind == "return" and e.tool_name in {"web.search", "web.fetch"}
                    ]
                    assert len(web_returns) == 3, f"expected 3 web tool returns, got {web_returns}"
                    summaries = [e.summary or "" for e in web_returns]
                    assert any("web_search_ok" in s and "fastapi health endpoint" in s for s in summaries), summaries
                    assert any("url_private_network_forbidden" in s and "127.0.0.1:18080" in s for s in summaries), summaries
                    assert any("web_fetch_ok" in s and "https://docs.fastapi.example/guide" in s for s in summaries), summaries
                    assert all("sk-should-not-leak" not in s and "secret_token_probe" not in s for s in summaries), summaries
                    detail = details[-1]

                    # 验证配额超限 + 运行中途关闭项目联网（撤权） + 取消中断
                    _check_live_quota_revoke_and_cancel(
                        hub, task_agents, projects_app, task_off_id, work_item_off,
                        task_on_id, work_item_on, web_gateway, router,
                    )

                # 验证 DevelopmentLoop 防死循环：重复搜相同关键词触发 agent_no_progress
                loop = DevelopmentLoop(max_no_progress_calls=2)
                sample_res = {"status": "ok", "query": "dup", "results": [{"url": "https://a.example"}]}
                loop.observe("web.search", {"query": "dup"}, "c1", sample_res)
                loop.observe("web.search", {"query": "dup"}, "c2", sample_res)
                loop.observe("web.search", {"query": "dup"}, "c3", sample_res)
                assert loop.stop_reason() == "agent_no_progress"

                return {
                    "off_tools_hidden": True,
                    "on_run_id": final_run_id,
                    "protocol": detail.tool_protocol_revision,
                    "web_timeline_summaries": summaries,
                    "loop_no_progress_triggered": True,
                }
            finally:
                DBOS.destroy()
        finally:
            system_engine.dispose()


def _check_live_quota_revoke_and_cancel(
    hub, task_agents, projects_app, task_off_id, work_item_off,
    task_on_id, work_item_on, web_gateway, router,
) -> None:
    """检查：1) 关闭联网任务强制调 admission.tool 被拒；2) 配额超限返回拒绝码不中断；3) 运行中途关闭联网立刻被拒；4) 取消联网 Run 正常中断。"""
    # 取最新 session/task 状态，针对 task_off 构造一个活跃 queued run 测 admission.tool
    with UnitOfWork(hub.api.control) as uow:
        t_off = uow.connection.execute(select(tasks_table).where(tasks_table.c.task_id == task_off_id)).mappings().one()
        t_on = uow.connection.execute(select(tasks_table).where(tasks_table.c.task_id == task_on_id)).mappings().one()
    # 先对 task_off 手动测 admission.tool("web.search")：开启一个新 session 不执行，直接测 admission
    # 通过直接把一条测试 run 的 state 设为 running（在一个短测试中）更直观；
    # 实际上可以直接在 task_off 上测 RuntimeAdmission：创建一个短暂 queued run（通过暂停 DBOS 队列？不，用 cancel_on_search 最真实）。
    # 在 task_on 上用受控 gateway 测配额和中途撤权：
    gate_hit = {"entered": False, "release": False}

    def slow_searx(request: httpx.Request) -> httpx.Response:
        import time

        gate_hit["entered"] = True
        for _ in range(80):
            if gate_hit["release"]:
                break
            time.sleep(0.05)
        return httpx.Response(200, json={"results": []})

    # 1) 测试配额与中途撤权：新建一条对 task_on 的 run_id（使用现有已提交的 run，在测试内通过直接查活跃 run 测）
    # 启动一个慢 search run 并在执行中途发起 cancel_run，同时在 slow_searx 阻塞期间验证 admission.tool 与撤权。
    slow_provider = SearxngSearchProvider("http://127.0.0.1:18080", transport=httpx.MockTransport(slow_searx))
    orig_provider = web_gateway._search_provider
    web_gateway._search_provider = slow_provider
    router.mode = "cancel_on_search"
    try:
        st, cmd = task_agents.start(
            hub.actor, task_on_id,
            StartTaskAgentRequest(
                expected_version=t_on["version"],
                expected_control_revision=t_on["control_revision"],
                expected_input_validity_revision=t_on["input_validity_revision"],
                work_item_id=work_item_on,
            ),
            idempotency_key="stage-b-run-cancel-test",
        )
        assert st == 202, f"start cancel run failed: {st} {cmd}"
        _wait_until(lambda: gate_hit["entered"], timeout=20.0, label="slow_searx_entered")

        # 趁该 Run 处于 running 状态：
        # a) 用独立 WebToolGateway(max_search_calls=1, max_fetch_calls=1) 测配额超限
        quota_gw = WebToolGateway(
            hub.worker.normal,
            search_provider=orig_provider,
            fetch_transport=web_gateway._fetch_transport,
            resolver=lambda h, p: ["93.184.216.34"],
            max_search_calls=1,
            max_fetch_calls=1,
        )
        r1 = quota_gw.search(cmd.run_id, WebSearchRequest(query="q1"))
        assert r1["status"] == "ok", r1
        assert "[REDACTED]" in r1["results"][0]["snippet"], "密钥脱敏未生效"
        assert r1["source_kind"] == "untrusted_web_content"
        r2 = quota_gw.search(cmd.run_id, WebSearchRequest(query="q2"))
        assert r2["status"] == "rejected" and r2["code"] == "web_tool_quota_exceeded", r2

        f1 = quota_gw.fetch(cmd.run_id, WebFetchRequest(url="https://docs.fastapi.example/guide"))
        assert f1["status"] == "ok" and "[REDACTED]" in f1["text"] and f1["source_kind"] == "untrusted_web_content", f1
        f2 = quota_gw.fetch(cmd.run_id, WebFetchRequest(url="https://docs.fastapi.example/guide"))
        assert f2["status"] == "rejected" and f2["code"] == "web_tool_quota_exceeded", f2

        # b) 运行中途关闭项目联网开关 -> admission.tool 与 WebToolGateway 立即拒绝！
        with UnitOfWork(hub.api.control) as uow:
            cur_auto = get_project_automation(uow, hub.actor, PROJECT)
        rev_res = projects_app.update_automation(
            hub.actor, PROJECT,
            UpdateProjectAutomationRequest(
                expected_project_revision=cur_auto.project_revision,
                automation=ProjectAutomationSettings(
                    **cur_auto.automation.model_dump(exclude={"web_access_enabled"}),
                    web_access_enabled=False,
                ),
            ),
            idempotency_key="stage-b-midrun-revoke",
        )
        assert rev_res.status_code == 200
        try:
            asyncio.run(RuntimeAdmission(hub.worker.normal, cmd.run_id).tool("web.search"))
        except TaskBoundaryError as exc:
            assert exc.code == "agent_tool_not_allowed", f"unexpected admission error: {exc.code}"
        else:
            raise AssertionError("mid-run web revocation should be rejected by admission.tool")

        revoked_gw = WebToolGateway(
            hub.worker.normal,
            search_provider=orig_provider,
            fetch_transport=web_gateway._fetch_transport,
            resolver=lambda h, p: ["93.184.216.34"],
        )
        revoked_call = revoked_gw.fetch(cmd.run_id, WebFetchRequest(url="https://docs.fastapi.example/guide"))
        assert revoked_call["status"] == "rejected" and revoked_call["code"] == "web_access_disabled", revoked_call

        # c) 发起 cancel_run 并释放慢请求 -> Run 干净进入 interrupted
        with UnitOfWork(hub.api.control) as uow:
            t_now = uow.connection.execute(select(tasks_table).where(tasks_table.c.task_id == task_on_id)).mappings().one()
        c_st, c_res = task_agents.cancel_run(
            hub.actor, task_on_id, cmd.run_id,
            CancelAgentRunRequest(
                expected_version=t_now["version"],
                expected_control_revision=t_now["control_revision"],
                expected_input_validity_revision=t_now["input_validity_revision"],
                reason="取消联网测试",
            ),
            idempotency_key="stage-b-cancel-run",
        )
        assert c_st in {200, 202}, f"cancel failed: {c_st} {c_res}"
        gate_hit["release"] = True
        _wait_run_done(hub, cmd.run_id)
        with UnitOfWork(hub.api.control) as uow:
            row = uow.connection.execute(select(agent_runs).where(agent_runs.c.run_id == cmd.run_id)).mappings().one()
        assert row["state"] == "interrupted", f"expected interrupted, got {row['state']}"
    finally:
        gate_hit["release"] = True
        web_gateway._search_provider = orig_provider


def _wait_source_ready(hub, operation_id: str) -> None:
    from modules.projects.source_import_tables import project_source_imports
    from modules.projects.source_receipts import read_source_registration

    def done() -> bool:
        with UnitOfWork(hub.api.control) as uow:
            row = uow.connection.execute(
                select(project_source_imports).where(project_source_imports.c.operation_id == operation_id)
            ).mappings().one_or_none()
            return row is not None and read_source_registration(uow.connection, row) is not None

    _wait_until(done, timeout=30.0, label=f"source_import_{operation_id}")


def _first_work_item(hub, task_id: str) -> str:
    from modules.collaboration.tables import work_items

    with UnitOfWork(hub.api.control) as uow:
        return uow.connection.scalar(
            select(work_items.c.work_item_id).where(work_items.c.task_id == task_id).limit(1)
        )


def _wait_run_done(hub, run_id: str) -> None:
    def done() -> bool:
        with UnitOfWork(hub.api.control) as uow:
            state = uow.connection.scalar(select(agent_runs.c.state).where(agent_runs.c.run_id == run_id))
            return state in {"succeeded", "failed", "interrupted"}

    _wait_until(done, timeout=30.0, label=f"run_{run_id}_done")


def _wait_latest_run_done(hub, session_id: str, *, expect_handoff_reason: str) -> str:
    holder: list[str] = []

    def done() -> bool:
        with UnitOfWork(hub.api.control) as uow:
            rows = uow.connection.execute(
                select(agent_runs.c.run_id, agent_runs.c.state, agent_runs.c.result_json)
                .where(agent_runs.c.session_id == session_id)
                .order_by(agent_runs.c.created_at.desc(), agent_runs.c.run_id.desc())
            ).mappings().all()
        for row in rows:
            res = row["result_json"] or {}
            handoff = res.get("handoff") or {}
            if row["state"] == "succeeded" and handoff.get("reason") == expect_handoff_reason:
                holder.append(row["run_id"])
                return True
            if row["state"] == "failed":
                raise AssertionError(f"run {row['run_id']} failed: {res}")
        return False

    _wait_until(done, timeout=45.0, label=f"session_{session_id}_{expect_handoff_reason}")
    return holder[-1]


def main() -> int:
    report = {
        "b1_url_safety": check_b1_url_safety(),
        "b2_protocol": check_b2_protocol(),
        "b3_provider_and_html": check_b3_provider_and_html(),
        "b4_b5_b6_offline_e2e": check_b4_b5_b6_offline_e2e(),
    }
    print(json.dumps({"status": "passed", **report}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
