"""通用预览代理与合并队列端到端验收脚本（WSL Ubuntu + 真实 PG/DBOS/Git/Docker/Buildx/Uvicorn PreviewProxy）。

覆盖通用预览代理、多分支合并队列与验收流转的全部核心验收要求：

Part 1 — 真实多服务交互型通用应用 `chatboard`（零旧便签/内置演示依赖）：
  - `web`（nginx:1.29-alpine SPA + 反代 /api 与 /ws）+ `api`（python:3.12.13-slim-bookworm，非 root USER 10001:10001，
    纯标准库 asyncio 真实提供 Bearer 登录/鉴权、RFC 6455 WebSocket 双向文本与二进制帧+子协议、SSE 流式事件、
    >1.5 MiB 大文件流式上传校验 SHA-256、跨源 OAuth 302、自定义 CSP/Cache-Control、参数与 env/file 密钥哈希）；
  - 导入仓库 -> 创建环境绑定与加密 env/file 密钥 -> 建任务 -> 冻结候选 v1 -> 真实 Buildx 构建 OCI 镜像；
  - 通用正式验收（故意触发 v1 失败）-> 验证 VerificationCheckResult/stdout_tail/stderr_tail 与 autopilot_rework
    通用归因（零便签硬编码）-> 通用 RequirementRevision 推进输入版本 -> 修复后构建 v2 并跑通 commands（项目内 E2E 脚本）
    + http_checks（含 json_path/json_equals）并生成可读 Markdown 验收报告；
  - 真实 CandidatePreview（拒绝部署环境绑定、按候选注入专用 env/file 测试密钥与参数、非 root 只读验证、
    binding.json 与数据库零明文泄漏）
    + 真实 Uvicorn PreviewServer & PreviewProxy（非 443 端口本机 HTTP 回环模式、双入口 web+api、URL 带票据拒绝、
    POST /__cloudhelm/redeem、并发无锁 authenticate_readonly 认证缓存零 FOR UPDATE、Bearer+X-Forwarded-* 透传、
    WebSocket 双向文本/二进制帧、SSE 流式接收、1.6 MiB 上传与超限 413、OAuth 302 与自定义 CSP 保留、
    主动 revoke 触发 SO_LINGER 强断活跃 WebSocket 并落盘物理关闭回执 revoked）；
  - 进合并队列并真实三方合入目标分支（核对真实操作人与 UTC 时间戳）。

Part 2 — Step 2.2 专项全覆盖（真实 PG + Git 裸仓）：
  - `acceptance.mode == "none"` 项目完整闭环（不生成伪造验收报告，仅凭 build_operation_id 审查合入、人工测试
    artifact_review、接受工作项并生成 TaskCompletionReport）；
  - 同项目双分支（main + release/v1）并发独立排队互不阻塞 + 多提交历史合并 + 双父合并提交 + Monorepo
    source_prefix 正常合并与外部冲突归类（git_conflict_outside_prefix）；
  - >130 条 merge_queue 游标分页（不抛 merge_queue_view_too_large）与 >130 条 verification_dependencies
    分批失效（truncated=True, total_reports > 130，不抛 verification_impact_scope_too_large）。
"""

from __future__ import annotations

import asyncio
import base64
from contextlib import ExitStack, closing, contextmanager
from datetime import UTC, datetime, timedelta
import hashlib
import importlib
import json
import os
from pathlib import Path, PurePosixPath
import secrets
from secrets import token_hex
import shutil
import socket
import struct
import subprocess
from tempfile import TemporaryDirectory
import threading
import time
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import urlsplit
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
import httpx
from pydantic import SecretStr
from sqlalchemy import event as sa_event, insert, select
import uvicorn
from websockets.asyncio.client import connect as ws_connect
from websockets.exceptions import ConnectionClosed

from database.uow import UnitOfWork
from modules.artifacts.content_store import ArtifactStore
from modules.collaboration.application import TaskApplication
from modules.common.errors import TaskBoundaryError
from modules.tasks.guards import read_declaration
from modules.tasks.guards import read_task
from modules.tasks.records import (
    contract_digest,
    read_fact_source,
    read_registered_reference,
    reference_key,
    register_fact_source,
)
from modules.tasks.tables import task_completion_reports, task_inputs, tasks as tasks_table, work_items
from modules.builds.commands import BuildApplication
from modules.builds.queries import build_view, read_build_intent
from modules.builds.receipts import (
    _CONTENT_PROOF, _EXECUTION_PROOF, _VerifiedBuildContent, _VerifiedBuildObservation,
    register_verified_build_content, register_verified_build_observation,
)
from modules.delivery.deployment_application import DeliveryApplication
from modules.compose.step_planning import SUPPORTED_STEPS
from modules.delivery.environment_secrets import create_environment_secret
from modules.delivery.target_facts import collect_target_registration, register_target
from modules.execution.docker_endpoint import use_socket
from modules.identity.actors import AuthoritativeResource
from modules.identity.authorization import authorize_current
from modules.integration import final_verification
from modules.orchestration.integration_rework import final_check_failure_details, final_check_failure_targets
from modules.integration.candidates import FixedCandidateApplication, candidate_reference, archive_reference
from modules.integration.git_merge import MergeGitStore
from modules.integration.human_tests import HumanTestApplication
from modules.integration.merge_execution import execute_merge
from modules.integration.merge_queue import MergeQueueApplication
from modules.integration.merge_records import read_attempt, read_entry
from modules.integration.merge_tables import merge_queue
from modules.integration.merge_validity import build_completion_projection
from modules.integration.tables import verification_dependencies
from modules.integration.validity import VerificationImpactApplication
from modules.integration.verification import (
    VerificationApplication, verification_phases, verification_scope, verification_spec,
)
from modules.projects.commands import ProjectApplication
from modules.orchestration.deployment_adoption import create_project_task
from modules.repositories.commands import RepositoryApplication as SourceImportApplication
from modules.repositories.tables import repositories as project_git_sources
from modules.projects.tables import projects
from modules.sync.tables import event_log
from modules.workspaces.application import WorkspaceApplication
from modules.workspaces.file_operations import WorkspaceFileService
from modules.common.git_objects import GitObjectStore, managed_repository_slot
from modules.common.git_store import write_git_object
from modules.repositories.git_url_import import ExternalGitSourceImporter
from modules.workspaces.operations import pending_workspace_operations
from modules.sandboxes.preview_access import PreviewAccessApplication
from modules.sandboxes.preview_access_tables import preview_authorizations, preview_environments
from modules.sandboxes.preview_environment_tables import preview_environment_intents
from modules.sandboxes.preview_environments import PreviewEnvironmentApplication, PreviewInstallation
from modules.builds.preview_profiles import describe_preview_profile, resolve_preview_profile
from modules.sandboxes.preview_timing import PreviewClock
from modules.workspaces.tables import workspaces
from packages.contracts.common.references import EngineeringRef
from packages.contracts.deployments.records import TargetRegistration
from packages.contracts.deployments.requests import CreateEnvironmentRequest
from packages.contracts.deployments.secrets import CreateEnvironmentSecretRequest
from packages.contracts.execution.resources import AllocationIdentity, ResourceVector
from packages.contracts.execution.storage import (
    DevelopmentStorageRef,
    DevelopmentStorageRegistration,
    DevelopmentStorageSnapshot,
)
from packages.contracts.integration.candidates import FixCandidateRequest
from packages.contracts.integration.composition import CompositionSource, CompositionView
from packages.contracts.integration.human_tests import HumanTestConclusionRequest, StartHumanTestRequest
from packages.contracts.integration.merge_queue import (
    AdvanceMergeRequest,
    EnqueueMergeRequest,
    MergeQueueEntry,
    ReviewMergeRequest,
)
from packages.contracts.integration.product_checks import FinalCheckRequest, ProductCheck
from packages.contracts.integration.verification import DependencyImpactRequest
from packages.contracts.projects.descriptor import ProjectDescriptor
from packages.contracts.projects.settings import CreateProjectApiRequest
from packages.contracts.projects.sources import ImportGitSourceRequest
from packages.contracts.releases.build_records import (
    BuildArtifactRecord,
    BuildExecutionArtifact,
    BuildExecutionObservation,
)
from packages.contracts.releases.build_requests import RequestBuildRequest
from packages.contracts.sandboxes.preview_policy import (
    EVIDENCE_GROUPS,
    PreviewClientRoute,
    PreviewEvidence,
    PreviewProxyIdentity,
)
from packages.contracts.sandboxes.previews import (
    PreviewAccessRequest,
    PreviewEnvironmentRecord,
    StartCandidatePreviewRequest,
)
from packages.contracts.tasks.facts import (
    BUILD_VERIFIED_CHECK_ID,
    EnvironmentMetadata,
    MethodMetadata,
    TaskFactSource,
)
from packages.contracts.tasks.requests import AcceptWorkItemResultRequest, CompleteTaskRequest, CreateProjectTask
from packages.contracts.tasks.work_plan import ReviseWorkPlanRequest, WorkItemChange
from packages.contracts.workspaces.candidates import workspace_runtime_scope_id
from packages.contracts.workspaces.git import RegisteredGitSource, WorkspaceFile
from packages.contracts.workspaces.requests import (
    MaterializeWorkspaceRequest,
    MutateWorkspaceFileRequest,
    SubmitWorkspaceCandidateRequest,
)
from tests.fixtures.hub import ROOT, guard, isolated_hub, services

_ENG_REGISTRY_MOD = importlib.import_module("modules.execution.engineering_registry")
_ENG_RUNTIME_MOD = importlib.import_module("services.hub-worker.engineering_runtime")
_ENG_BUILD_MOD = importlib.import_module("services.hub-worker.engineering_build")
_ENG_DEF_MOD = importlib.import_module("modules.builds.definition")
_ENG_PREVIEWS_MOD = importlib.import_module("services.hub-worker.engineering_previews")
_BUILD_RUNNER_MOD = importlib.import_module("services.dev-runner.engineering_build_runner")
_BUILD_ATTEMPT_MOD = importlib.import_module("services.dev-runner.engineering_build_attempt")
_BUILD_OBS_MOD = importlib.import_module("services.dev-runner.engineering_build_observation")
_DEV_STORAGE_MOD = importlib.import_module("modules.execution.development_storage")
_RES_CTX_MOD = importlib.import_module("services.dev-runner.resource_context")
_RES_DEV_MOD = importlib.import_module("services.dev-runner.resource_development")
_CAND_PREVIEW_MOD = importlib.import_module("services.dev-runner.candidate_preview")
_CAND_VERIFY_MOD = importlib.import_module("services.dev-runner.candidate_verification")
_PROXY_MOD = importlib.import_module("services.hub-api.preview_proxy")
_TRANSPORT_MOD = importlib.import_module("services.hub-api.preview_transport")
_HEADERS_MOD = importlib.import_module("services.hub-api.preview_headers")

PYTHON_BASE_IMAGE = "python:3.12.13-slim-bookworm"
NGINX_BASE_IMAGE = "nginx:1.29-alpine"

# ==============================================================================
# Part 1 真实通用多服务应用：chatboard（web Nginx SPA + api Python 非 root 异步服务）
# ==============================================================================

CHATBOARD_COMPOSE_YAML = """name: chatboard
services:
  api:
    build:
      context: ./api
      dockerfile: Dockerfile
    user: "10001:10001"
    networks:
      - application
    restart: unless-stopped
    environment:
      APP_GREETING: "${APP_GREETING}"
      API_SIGNING_SECRET: "${API_SIGNING_SECRET}"
  web:
    build:
      context: ./web
      dockerfile: Dockerfile
    ports:
      - "127.0.0.1:18088:8080"
    networks:
      - application
    restart: unless-stopped
    depends_on:
      - api
networks:
  application:
    driver: bridge
    internal: true
x-cloudhelm:
  contract: cloudhelm.compose-r3
  parameters:
    APP_GREETING:
      services: [api]
      target: environment.APP_GREETING
      kind: string
      default: "Hello ChatBoard Default"
  secret_refs:
    API_SIGNING_SECRET:
      services: [api]
      kind: env
      target: environment.API_SIGNING_SECRET
    tls_key:
      services: [api]
      kind: file
      target: /etc/chatboard/secrets/tls_key.pem
      mode: "0400"
"""

CHATBOARD_DESCRIPTOR_OBJ = {
    "schema_revision": "project-descriptor-r2",
    "project_kind": "generic-web",
    "compose_path": "compose.yaml",
    "entry_service": "web",
    "services": {
        "api": {
            "build": {"context": "api", "dockerfile": "Dockerfile"},
            "ports": [8000],
            "healthcheck": {"kind": "http", "path": "/health", "port": 8000},
        },
        "web": {
            "build": {"context": "web", "dockerfile": "Dockerfile"},
            "ports": [8080],
            "depends_on": ["api"],
            "healthcheck": {"kind": "http", "path": "/", "port": 8080},
        },
    },
    "preview": {
        "mode": "web_http",
        "entry_service": "web",
        "container_port": 8080,
        "health_path": "/",
        "entries": [
            {
                "name": "web",
                "service": "web",
                "container_port": 8080,
                "mode": "web_http",
                "health_path": "/",
            },
            {
                "name": "api",
                "service": "api",
                "container_port": 8000,
                "mode": "api_http",
                "health_path": "/health",
                "docs_path": "/docs",
            },
        ],
        "parameters": {"APP_GREETING": "Hello From Descriptor"},
    },
    "acceptance": {
        "mode": "commands",
        "commands": [
            {
                "id": "e2e.full_flow",
                "command": ["python3", "/app/e2e_verify.py"],
                "working_dir": ".",
                "service": "api",
                "paths": ["api", "web"],
                "timeout_seconds": 60,
            },
        ],
        "http_checks": [
            {
                "id": "web.home",
                "service": "web",
                "path": "/",
                "expected_statuses": [200],
                "body_contains": "ChatBoard SPA",
            },
            {
                "id": "api.feature_ready",
                "service": "api",
                "path": "/api/info",
                "expected_statuses": [200],
                "json_path": "$.feature.ready",
                "json_equals": True,
            },
            {
                "id": "api.service_list",
                "service": "api",
                "path": "/api/info",
                "expected_statuses": [200],
                "json_path": "services[0].name",
                "json_equals": "api",
            },
        ],
    },
    "mutable_path_globs": ["api/**", "web/**", "tests/**"],
}

API_DOCKERFILE = f"""FROM {PYTHON_BASE_IMAGE}
WORKDIR /app
RUN groupadd -g 10001 chatboard && useradd -u 10001 -g 10001 -M -s /sbin/nologin chatboard
COPY server.py /app/server.py
COPY e2e_verify.py /app/e2e_verify.py
COPY feature.json /app/feature.json
RUN chown -R 10001:10001 /app && chmod 0555 /app/server.py /app/e2e_verify.py && chmod 0444 /app/feature.json
USER 10001:10001
EXPOSE 8000
CMD ["python3", "/app/server.py"]
"""

API_SERVER_PY = r'''"""ChatBoard 通用多协议异步服务端（纯 Python 3.12 标准库，非 root 运行）。"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
from pathlib import Path
import struct

WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
SECRET_FILE_PATH = Path("/etc/chatboard/secrets/tls_key.pem")
FEATURE_PATH = Path("/app/feature.json")
ACTIVE_WS_WRITERS: set[asyncio.StreamWriter] = set()


def _sha256_bytes(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


async def _write_http_response(
    writer: asyncio.StreamWriter,
    status: int,
    reason: str,
    headers: list[tuple[str, str]],
    body: bytes = b"",
) -> None:
    lines = [f"HTTP/1.1 {status} {reason}"]
    has_len = any(k.lower() == "content-length" for k, _ in headers)
    for k, v in headers:
        lines.append(f"{k}: {v}")
    if not has_len:
        lines.append(f"Content-Length: {len(body)}")
    lines.append("Connection: close")
    raw = ("\r\n".join(lines) + "\r\n\r\n").encode("latin-1") + body
    writer.write(raw)
    await writer.drain()


async def _write_json(
    writer: asyncio.StreamWriter,
    payload: dict,
    *,
    status: int = 200,
    reason: str = "OK",
    extra_headers: list[tuple[str, str]] | None = None,
) -> None:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    hdrs = [("Content-Type", "application/json; charset=utf-8"), *(extra_headers or ())]
    await _write_http_response(writer, status, reason, hdrs, body)


async def _read_body_stream(
    reader: asyncio.StreamReader,
    headers: dict[str, str],
) -> tuple[int, str, bytes]:
    hasher = hashlib.sha256()
    total = 0
    prefix = bytearray()

    def _feed(chunk: bytes) -> None:
        nonlocal total
        if not chunk:
            return
        total += len(chunk)
        hasher.update(chunk)
        if len(prefix) < 16:
            prefix.extend(chunk[: 16 - len(prefix)])

    te = headers.get("transfer-encoding", "").lower()
    if "chunked" in te:
        while True:
            size_line = await reader.readline()
            if not size_line:
                break
            size_str = size_line.split(b";", 1)[0].strip()
            if not size_str:
                continue
            chunk_len = int(size_str, 16)
            if chunk_len == 0:
                while True:
                    trailer = await reader.readline()
                    if not trailer or trailer in (b"\r\n", b"\n"):
                        break
                break
            remaining = chunk_len
            while remaining > 0:
                piece = await reader.readexactly(min(remaining, 65536))
                _feed(piece)
                remaining -= len(piece)
            await reader.readexactly(2)
    else:
        content_length = int(headers.get("content-length", "0") or "0")
        remaining = content_length
        while remaining > 0:
            piece = await reader.read(min(remaining, 65536))
            if not piece:
                break
            _feed(piece)
            remaining -= len(piece)

    return total, "sha256:" + hasher.hexdigest(), bytes(prefix)


async def _read_body_bytes(reader: asyncio.StreamReader, headers: dict[str, str], limit: int = 1024 * 1024) -> bytes:
    content_length = int(headers.get("content-length", "0") or "0")
    if content_length > limit:
        return b""
    if content_length > 0:
        return await reader.readexactly(content_length)
    return b""


def _ws_encode_frame(opcode: int, payload: bytes) -> bytes:
    first = 0x80 | (opcode & 0x0F)
    length = len(payload)
    if length < 126:
        header = struct.pack("!BB", first, length)
    elif length < 65536:
        header = struct.pack("!BBH", first, 126, length)
    else:
        header = struct.pack("!BBQ", first, 127, length)
    return header + payload


async def _ws_read_frame(reader: asyncio.StreamReader) -> tuple[int, bytes] | None:
    try:
        head = await reader.readexactly(2)
    except asyncio.IncompleteReadError:
        return None
    b1, b2 = head[0], head[1]
    opcode = b1 & 0x0F
    masked = bool(b2 & 0x80)
    length = b2 & 0x7F
    if length == 126:
        length = struct.unpack("!H", await reader.readexactly(2))[0]
    elif length == 127:
        length = struct.unpack("!Q", await reader.readexactly(8))[0]
    mask = await reader.readexactly(4) if masked else b""
    payload = bytearray(await reader.readexactly(length))
    if masked:
        for i in range(length):
            payload[i] ^= mask[i & 3]
    return opcode, bytes(payload)


async def _handle_websocket(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    headers: dict[str, str],
) -> None:
    key = headers.get("sec-websocket-key", "").strip()
    if not key:
        await _write_http_response(writer, 400, "Bad Request", [], b"missing websocket key")
        return
    accept = base64.b64encode(hashlib.sha1((key + WS_GUID).encode("ascii")).digest()).decode("ascii")
    resp_headers = [
        "HTTP/1.1 101 Switching Protocols",
        "Upgrade: websocket",
        "Connection: Upgrade",
        f"Sec-WebSocket-Accept: {accept}",
    ]
    offered = [item.strip() for item in headers.get("sec-websocket-protocol", "").split(",") if item.strip()]
    selected_proto = "chat.v1" if "chat.v1" in offered else (offered[0] if offered else None)
    if selected_proto:
        resp_headers.append(f"Sec-WebSocket-Protocol: {selected_proto}")
    writer.write(("\r\n".join(resp_headers) + "\r\n\r\n").encode("latin-1"))
    await writer.drain()

    ACTIVE_WS_WRITERS.add(writer)
    try:
        while True:
            frame = await _ws_read_frame(reader)
            if frame is None:
                break
            opcode, payload = frame
            if opcode == 0x8:  # close
                writer.write(_ws_encode_frame(0x8, b""))
                await writer.drain()
                break
            if opcode == 0x9:  # ping
                writer.write(_ws_encode_frame(0xA, payload))
                await writer.drain()
            elif opcode == 0x1:  # text
                text = payload.decode("utf-8", errors="replace")
                reply = f"echo[{selected_proto or 'none'}]:{text}".encode("utf-8")
                writer.write(_ws_encode_frame(0x1, reply))
                await writer.drain()
            elif opcode == 0x2:  # binary
                writer.write(_ws_encode_frame(0x2, b"BIN:" + payload))
                await writer.drain()
    except (OSError, ConnectionError, asyncio.IncompleteReadError):
        pass
    finally:
        ACTIVE_WS_WRITERS.discard(writer)


async def _handle_sse(writer: asyncio.StreamWriter) -> None:
    head = (
        "HTTP/1.1 200 OK\r\n"
        "Content-Type: text/event-stream; charset=utf-8\r\n"
        "Cache-Control: no-cache\r\n"
        "Connection: close\r\n\r\n"
    ).encode("latin-1")
    writer.write(head)
    await writer.drain()
    for seq in (1, 2, 3):
        msg = f"id: {seq}\nevent: tick\ndata: {json.dumps({'seq': seq, 'source': 'chatboard-api'})}\n\n"
        writer.write(msg.encode("utf-8"))
        await writer.drain()
        await asyncio.sleep(0.05)


async def _handle_client(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        req_line = await asyncio.wait_for(reader.readline(), timeout=15)
        if not req_line:
            return
        parts = req_line.decode("latin-1").strip().split(" ")
        if len(parts) < 2:
            await _write_http_response(writer, 400, "Bad Request", [])
            return
        method, raw_target = parts[0].upper(), parts[1]
        path = raw_target.split("?", 1)[0]

        headers: dict[str, str] = {}
        while True:
            line = await asyncio.wait_for(reader.readline(), timeout=15)
            if not line or line in (b"\r\n", b"\n"):
                break
            decoded = line.decode("latin-1").rstrip("\r\n")
            if ":" in decoded:
                k, v = decoded.split(":", 1)
                lk = k.strip().lower()
                headers[lk] = (headers[lk] + ", " + v.strip()) if lk in headers else v.strip()

        if path == "/ws/chat" and headers.get("upgrade", "").lower() == "websocket":
            await _handle_websocket(reader, writer, headers)
            return

        if method == "GET" and path == "/health":
            await _write_json(writer, {"status": "ok", "service": "api"})
        elif method == "GET" and path == "/docs":
            html = b"<!doctype html><html><head><title>ChatBoard API Docs</title></head><body><h1>ChatBoard API Docs</h1></body></html>"
            await _write_http_response(writer, 200, "OK", [("Content-Type", "text/html; charset=utf-8")], html)
        elif method == "GET" and path == "/api/info":
            feature = json.loads(FEATURE_PATH.read_text(encoding="utf-8"))
            await _write_json(writer, {
                "app": "chatboard",
                "feature": feature,
                "services": [{"name": "api", "port": 8000}, {"name": "web", "port": 8080}],
            })
        elif method == "POST" and path == "/api/login":
            raw = await _read_body_bytes(reader, headers)
            payload = json.loads(raw.decode("utf-8") or "{}")
            username = str(payload.get("username") or "guest")
            token = f"chatboard-bearer-{username}-v1"
            await _write_json(writer, {"token": token, "user": username})
        elif method == "GET" and path == "/api/me":
            auth = headers.get("authorization", "")
            if not auth.startswith("Bearer chatboard-bearer-"):
                await _write_json(writer, {"error": "unauthorized"}, status=401, reason="Unauthorized")
                return
            token = auth.removeprefix("Bearer ").strip()
            cookie_hdr = headers.get("cookie", "")
            leaked = ("ch_preview_session" in cookie_hdr) or ("__Host-ch-preview" in cookie_hdr)
            await _write_json(writer, {
                "user": token.removeprefix("chatboard-bearer-").removesuffix("-v1"),
                "authorization": auth,
                "x_forwarded_proto": headers.get("x-forwarded-proto"),
                "x_forwarded_host": headers.get("x-forwarded-host"),
                "x_forwarded_for": headers.get("x-forwarded-for"),
                "preview_cookie_leaked": leaked,
            })
        elif method == "GET" and path == "/api/events":
            await _handle_sse(writer)
        elif method == "POST" and path == "/api/upload":
            total, digest, prefix = await _read_body_stream(reader, headers)
            await _write_json(writer, {
                "bytes": total,
                "sha256": digest,
                "magic_png": prefix.startswith(b"\x89PNG\r\n\x1a\n"),
            })
        elif method == "GET" and path == "/api/oauth/start":
            await _write_http_response(
                writer, 302, "Found",
                [("Location", "https://idp.example.test/oauth/authorize?client_id=chatboard&response_type=code")],
                b"",
            )
        elif method == "GET" and path == "/api/csp-check":
            custom_csp = "default-src 'self'; script-src 'self' 'unsafe-inline'; connect-src 'self' ws: wss:"
            await _write_json(
                writer,
                {"csp": "custom-preserved"},
                extra_headers=[
                    ("Content-Security-Policy", custom_csp),
                    ("Cache-Control", "public, max-age=120"),
                ],
            )
        elif method == "GET" and path == "/api/runtime-info":
            greeting = os.environ.get("APP_GREETING", "")
            env_secret = os.environ.get("API_SIGNING_SECRET", "")
            file_present = SECRET_FILE_PATH.is_file()
            file_sha = None
            file_bytes = 0
            file_readonly = False
            if file_present:
                content = SECRET_FILE_PATH.read_bytes()
                file_sha = _sha256_bytes(content)
                file_bytes = len(content)
                try:
                    with open(SECRET_FILE_PATH, "ab"):
                        file_readonly = False
                except OSError:
                    file_readonly = True
            await _write_json(writer, {
                "uid": os.getuid(),
                "gid": os.getgid(),
                "greeting": greeting,
                "env_secret_present": bool(env_secret),
                "env_secret_sha256": _sha256_bytes(env_secret.encode("utf-8")) if env_secret else None,
                "file_secret_present": file_present,
                "file_secret_sha256": file_sha,
                "file_secret_bytes": file_bytes,
                "file_secret_readonly": file_readonly,
            })
        else:
            await _write_json(writer, {"error": "not_found", "path": path}, status=404, reason="Not Found")
    except Exception:
        pass
    finally:
        try:
            writer.close()
            await writer.wait_closed()
        except Exception:
            pass


async def _main() -> None:
    server = await asyncio.start_server(_handle_client, "0.0.0.0", 8000)
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    asyncio.run(_main())
'''

WEB_DOCKERFILE = f"""FROM {NGINX_BASE_IMAGE}
COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY index.html /usr/share/nginx/html/index.html
EXPOSE 8080
"""

WEB_NGINX_CONF = """server {
    listen 8080;
    server_name _;
    client_max_body_size 32m;

    location /api/ {
        proxy_pass http://api:8000;
        proxy_http_version 1.1;
        proxy_buffering off;
        proxy_request_buffering off;
        proxy_set_header Host $http_host;
        proxy_set_header X-Forwarded-Proto $http_x_forwarded_proto;
        proxy_set_header X-Forwarded-Host $http_x_forwarded_host;
        proxy_set_header X-Forwarded-For $http_x_forwarded_for;
    }

    location /ws/ {
        proxy_pass http://api:8000;
        proxy_http_version 1.1;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection "upgrade";
        proxy_set_header Host $http_host;
        proxy_read_timeout 60s;
    }

    location / {
        root /usr/share/nginx/html;
        index index.html;
        try_files $uri /index.html;
    }
}
"""

WEB_INDEX_HTML = """<!doctype html>
<html lang="zh-CN">
<head><meta charset="utf-8"><title>ChatBoard SPA</title></head>
<body>
  <h1>ChatBoard SPA</h1>
  <p>通用多服务交互型应用前端入口</p>
</body>
</html>
"""

E2E_VERIFY_PY = r'''"""ChatBoard 项目自带的通用 E2E 验收脚本（运行于隔离候选网络）。"""

from __future__ import annotations

import base64
import hashlib
from http.client import HTTPConnection
import json
import os
import secrets
import socket
import struct
import sys
from urllib.parse import urlsplit


def _http_req(base_url: str, method: str, path: str, *, headers: dict | None = None, body: bytes | None = None):
    parsed = urlsplit(base_url)
    conn = HTTPConnection(parsed.hostname, parsed.port or 80, timeout=15)
    try:
        conn.request(method, path, body=body, headers=headers or {})
        resp = conn.getresponse()
        return resp.status, dict(resp.getheaders()), resp.read()
    finally:
        conn.close()


def _ws_exchange(base_url: str, path: str) -> None:
    parsed = urlsplit(base_url)
    sock = socket.create_connection((parsed.hostname, parsed.port or 80), timeout=10)
    try:
        key = base64.b64encode(secrets.token_bytes(16)).decode("ascii")
        req = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {parsed.netloc}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n"
            "Sec-WebSocket-Protocol: chat.v1\r\n\r\n"
        ).encode("latin-1")
        sock.sendall(req)
        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = sock.recv(4096)
            if not chunk:
                raise RuntimeError("ws handshake EOF")
            buf += chunk
        head_text = buf.split(b"\r\n\r\n", 1)[0].decode("latin-1")
        assert "101 Switching Protocols" in head_text, head_text
        assert "sec-websocket-protocol: chat.v1" in head_text.lower(), head_text

        def _send_masked(opcode: int, payload: bytes) -> None:
            mask = secrets.token_bytes(4)
            first = 0x80 | opcode
            n = len(payload)
            if n < 126:
                hdr = struct.pack("!BB", first, 0x80 | n)
            elif n < 65536:
                hdr = struct.pack("!BBH", first, 0x80 | 126, n)
            else:
                hdr = struct.pack("!BBQ", first, 0x80 | 127, n)
            masked = bytes(payload[i] ^ mask[i & 3] for i in range(n))
            sock.sendall(hdr + mask + masked)

        def _recv_exact(n: int) -> bytes:
            out = bytearray()
            while len(out) < n:
                chunk = sock.recv(n - len(out))
                if not chunk:
                    raise RuntimeError("ws frame EOF")
                out.extend(chunk)
            return bytes(out)

        def _recv_frame() -> tuple[int, bytes]:
            b1, b2 = _recv_exact(2)
            op = b1 & 0x0F
            length = b2 & 0x7F
            if length == 126:
                length = struct.unpack("!H", _recv_exact(2))[0]
            elif length == 127:
                length = struct.unpack("!Q", _recv_exact(8))[0]
            return op, _recv_exact(length)

        _send_masked(0x1, b"hello-e2e")
        op1, data1 = _recv_frame()
        assert op1 == 0x1 and data1 == b"echo[chat.v1]:hello-e2e", (op1, data1)

        bin_payload = b"\x00\x01\x02preview-binary-payload\xff"
        _send_masked(0x2, bin_payload)
        op2, data2 = _recv_frame()
        assert op2 == 0x2 and data2 == b"BIN:" + bin_payload, (op2, data2)
    finally:
        sock.close()


def main() -> int:
    base_url = os.environ.get("CLOUDHELM_BASE_URL", "http://web:8080")
    print(f"[E2E] base_url={base_url}", flush=True)

    # 1. SPA 首页
    st, _, body = _http_req(base_url, "GET", "/")
    assert st == 200 and b"ChatBoard SPA" in body, (st, body[:120])

    # 2. 登录 + Bearer /api/me
    st, _, body = _http_req(
        base_url, "POST", "/api/login",
        headers={"Content-Type": "application/json"},
        body=json.dumps({"username": "e2e-bot"}).encode("utf-8"),
    )
    assert st == 200, (st, body)
    token = json.loads(body)["token"]
    st, _, body = _http_req(base_url, "GET", "/api/me", headers={"Authorization": f"Bearer {token}"})
    assert st == 200 and json.loads(body)["user"] == "e2e-bot", (st, body)

    # 3. 经 Nginx 反代的真实 WebSocket 双向文本与二进制帧
    _ws_exchange(base_url, "/ws/chat")

    # 4. >1.5 MiB 图片/二进制上传校验 SHA-256
    upload_data = b"\x89PNG\r\n\x1a\n" + (b"CHATBOARD_IMG_BLOCK_" * 85_000)
    assert len(upload_data) > 1_572_864
    expected_sha = "sha256:" + hashlib.sha256(upload_data).hexdigest()
    st, _, body = _http_req(
        base_url, "POST", "/api/upload",
        headers={"Content-Type": "application/octet-stream"},
        body=upload_data,
    )
    assert st == 200, (st, body)
    up_json = json.loads(body)
    assert up_json["bytes"] == len(upload_data) and up_json["sha256"] == expected_sha and up_json["magic_png"], up_json

    # 5. API 功能就绪断言（候选 v1 故意为 False 以触发验收失败与自动返工归因）
    st, _, body = _http_req(base_url, "GET", "/api/info")
    assert st == 200, (st, body)
    info = json.loads(body)
    if not info.get("feature", {}).get("ready"):
        print(f"[E2E ERROR] feature.ready is False in /api/info: {info}", file=sys.stderr, flush=True)
        return 1
    print("[E2E] all assertions passed!", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
'''


# ==============================================================================
# 资源清理与测试夹具（零残留）
# ==============================================================================

class _PreviewDockerCleaner:
    """记录本次实测新创建的容器、网络与镜像摘要，退出时彻底清理且不误删既有基础镜像。"""

    def __init__(self) -> None:
        self.baseline_image_ids = self._current_image_ids()
        self.operation_ids: set[str] = set()
        self.containers: set[str] = set()
        self.networks: set[str] = set()
        self.image_digests: set[str] = set()

    @staticmethod
    def _current_image_ids() -> set[str]:
        proc = subprocess.run(["docker", "images", "-q", "--no-trunc"], capture_output=True, text=True, check=False)
        return {line.strip() for line in proc.stdout.splitlines() if line.strip()}

    def track_loaded_digest(self, digest: str) -> None:
        if digest and digest not in self.baseline_image_ids:
            self.image_digests.add(digest)

    def cleanup(self) -> dict[str, int]:
        removed_containers = 0
        removed_networks = 0
        removed_images = 0

        for op_id in list(self.operation_ids):
            for cid in subprocess.run(
                ["docker", "ps", "-aq", "--no-trunc", "--filter", f"label=cloudhelm.operation_id={op_id}"],
                capture_output=True, text=True, check=False,
            ).stdout.splitlines():
                if cid.strip():
                    self.containers.add(cid.strip())
            for nid in subprocess.run(
                ["docker", "network", "ls", "-q", "--no-trunc", "--filter", f"label=cloudhelm.operation_id={op_id}"],
                capture_output=True, text=True, check=False,
            ).stdout.splitlines():
                if nid.strip():
                    self.networks.add(nid.strip())

        for cid in list(self.containers):
            if subprocess.run(["docker", "container", "inspect", cid], capture_output=True, check=False).returncode == 0:
                if subprocess.run(["docker", "rm", "-f", "-v", cid], capture_output=True, check=False).returncode == 0:
                    removed_containers += 1
        for nid in list(self.networks):
            if subprocess.run(["docker", "network", "rm", nid], capture_output=True, check=False).returncode == 0:
                removed_networks += 1
        for digest in list(self.image_digests):
            if digest in self.baseline_image_ids:
                continue
            if subprocess.run(["docker", "image", "rm", "-f", digest], capture_output=True, check=False).returncode == 0:
                removed_images += 1
        return {
            "removed_containers": removed_containers,
            "removed_networks": removed_networks,
            "removed_images": removed_images,
        }


def _make_real_storage_admission(workspace_dir: Path, storage_ref: DevelopmentStorageRef):
    """构造真实 StorageAdmission 实例（满足 CandidateStackLifecycle 的精确类型校验）。"""
    workspace_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    ws_fd = os.open(workspace_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    total = 8 * 1024**3
    free = min(shutil.disk_usage(workspace_dir).free, total)
    now = datetime.now(UTC)
    reg = DevelopmentStorageRegistration(
        storage_id=storage_ref.storage_id,
        instance_revision=storage_ref.instance_revision,
        filesystem_uuid=str(uuid4()),
        backing_file_bytes=total,
        backing_device=1,
        backing_inode=1,
        created_at=now,
        scope="local_controlled_development",
        allowed_purposes=("git", "workspace", "candidate", "cache", "archive"),
    )
    snap = DevelopmentStorageSnapshot(
        registration=reg,
        observed_at=now,
        purpose=storage_ref.purpose,
        mount_id=1,
        mount_source="/dev/loop0",
        mount_device="7:0",
        mount_namespace="mnt:[1]",
        mount_options=("nodev", "noexec", "nosuid", "rw"),
        source_directory=str(workspace_dir),
        backing_allocated_bytes=total,
        accounted_backing_bytes=total,
        filesystem_capacity_bytes=total,
        filesystem_free_bytes=free,
        filesystem_available_bytes=free,
        retained_bytes_including_metadata=total - free,
        admission_safety_bytes=1024**2,
        allocatable_bytes=max(0, free - 1024**2),
    )
    return _DEV_STORAGE_MOD.StorageAdmission(
        directory_fd=ws_fd,
        snapshot=snap,
        directory=workspace_dir,
        _instance_fd=ws_fd,
        _data_fd=ws_fd,
        _image_fd=ws_fd,
    )


class _PreviewRegistry(_ENG_REGISTRY_MOD.EngineeringRegistry):
    def __init__(self, base_dir: Path) -> None:
        self.storage_ref = DevelopmentStorageRef(
            storage_id="dev-storage-" + token_hex(16),
            instance_revision=token_hex(16),
            purpose="workspace",
        )
        super().__init__(_ENG_REGISTRY_MOD.EngineeringRegistration(storage=self.storage_ref))
        self.data_root = base_dir / "eng-data"
        self.data_root.mkdir(mode=0o700, exist_ok=True)
        for sub in ("git", "workspace", "cache", "archive"):
            (self.data_root / sub).mkdir(mode=0o700, exist_ok=True)
        self._admission = _make_real_storage_admission(self.data_root / "workspace", self.storage_ref)
        self.storage = _ENG_REGISTRY_MOD.EngineeringStorage(
            admission=self._admission,
            git_root=self.data_root / "git",
            workspace_root=self.data_root / "workspace",
            cache_root=self.data_root / "cache",
            archive_root=self.data_root / "archive",
        )

    @contextmanager
    def _storage(self, requested_bytes: int, *, build_pin: bool, shared: bool | None = None):
        _ = shared
        assert shutil.disk_usage(self.storage.workspace_root).free >= requested_bytes
        previous = self._active.get()
        if previous is self.storage:
            yield self.storage
            return
        token = self._active.set(self.storage)
        try:
            yield self.storage
        finally:
            self._active.reset(token)

    def current_storage(self):
        storage = self._active.get()
        if storage is None:
            raise _ENG_REGISTRY_MOD.EngineeringRegistryError("engineering_storage_admission_required")
        return storage

    def close(self) -> None:
        os.close(self._admission.directory_fd)


class _PreviewBoundGroup:
    """为 WSL 非 root 真实容器栈提供符合 ENVELOPE / PREVIEW_ENVELOPE 契约的绑定组。"""

    def __init__(
        self,
        storage_ref: DevelopmentStorageRef,
        *,
        label: str,
        preview: bool = False,
        operation_id: str | None = None,
    ) -> None:
        token = token_hex(20)
        self.binding = f"resource-{token}"
        self.unit = f"cloudhelmpreview{label}{token[:8]}.slice"
        self.path = Path("/sys/fs/cgroup") / self.unit
        self.socket = Path("/var/run/docker.sock")
        self.stopped = False
        self.registration = SimpleNamespace(storage=storage_ref)
        envelope = _RES_DEV_MOD.PREVIEW_ENVELOPE if preview else _RES_DEV_MOD.ENVELOPE
        self.request = SimpleNamespace(
            resources=SimpleNamespace(
                identity=SimpleNamespace(
                    reservation_id="res-" + token[:16],
                    operation_id=operation_id,
                ),
                request_vector=envelope,
                accounted_vector=envelope,
                hard_limits=envelope,
            ),
            expires_at_utc=datetime.now(UTC) + timedelta(hours=6),
        )

    @contextmanager
    def context(self):
        token = _RES_CTX_MOD._GROUP.set(self)
        try:
            with use_socket(self.socket):
                yield self
        finally:
            _RES_CTX_MOD._GROUP.reset(token)

    def observe(self):
        return {"unit": self.unit}

    def authorize_network(self, network_id: str) -> None:
        return None

    def stop(self) -> None:
        self.stopped = True


def _sha(text: str) -> str:
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def _git(repo: Path, *args: str) -> str:
    return subprocess.check_output(
        [
            "git",
            "-c", "user.name=CloudHelm Preview",
            "-c", "user.email=preview@example.invalid",
            "-c", "commit.gpgSign=false",
            *args,
        ],
        cwd=repo,
        encoding="utf-8",
    ).strip()


def _patch_local_git_fetch(repo: Path):
    orig_run_git = ExternalGitSourceImporter._run_git

    def local_git(importer, args, *, cwd=None, timeout=120, credential=None):
        if args and args[0] == "fetch":
            rewritten = list(args)
            rewritten[-2] = str(repo)
            return subprocess.run(
                ["git", "-c", "core.hooksPath=/dev/null", "-c", "core.symlinks=false", *rewritten],
                cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                umask=0o077, timeout=timeout, check=False,
            )
        return orig_run_git(importer, args, cwd=cwd, timeout=timeout, credential=credential)

    return patch.object(ExternalGitSourceImporter, "_run_git", local_git)


def _project_revision(engine, project_id: str) -> int:
    with engine.connect() as db:
        return int(db.scalar(select(projects.c.revision).where(projects.c.project_id == project_id)))


def _verified_client_route() -> PreviewClientRoute:
    runtime_ref = EngineeringRef(
        kind="descriptor", object_id="local-dev-browser-rt", revision="1",
        authority="workspaces", digest=_sha("local-dev-browser-rt"), digest_algorithm="sha256",
    )
    evidence = tuple(
        PreviewEvidence(
            group=group,
            client_route="local_dev_browser",
            runtime_ref=runtime_ref,
            evidence_ref=EngineeringRef(
                kind="evidence", object_id=f"ev-{group}", revision="1",
                authority="workspaces", digest=_sha(f"ev-{group}"), digest_algorithm="sha256",
            ),
        )
        for group in sorted(EVIDENCE_GROUPS)
    )
    return PreviewClientRoute(
        route="local_dev_browser",
        runtime_ref=runtime_ref,
        cookie_same_site="Lax",
        dns_tls_verified=True,
        isolation_evidence=evidence,
    )


def _create_ready_task(hub, project_id: str, request: CreateProjectTask, key: str):
    created = create_project_task(hub.agents, hub.actor, project_id, request, key)
    worker_tasks = TaskApplication(hub.worker.normal, hub.worker.control, hub.client)
    initial = worker_tasks.run_initial(created.task.command_id)
    assert initial.outcome == "ready", initial.code
    return created


def _materialize_and_edit_candidate(
    hub,
    worker,
    registry: _PreviewRegistry,
    task_id: str,
    input_set_ref: EngineeringRef,
    edits: dict[str, bytes],
    *,
    tag: str,
    workspace_id: str | None = None,
):
    """物化或复用工作区，按正式 Mutate 接口写入文件并冻结不可变候选快照。"""
    task_view = hub.tasks.query(hub.actor, task_id)
    work_item = task_view.work_items[0]

    if workspace_id is None:
        from database.commands import save_result
        from modules.workspaces.commands import create_workspace_in_uow, _guard, _prepare
        from packages.contracts.workspaces.requests import CreateWorkspaceRequest

        create_req = CreateWorkspaceRequest(
            **guard(hub.tasks.query(hub.actor, task_id)),
            input_set_ref=input_set_ref,
            goal=work_item.goal,
        )
        with UnitOfWork(hub.api.normal) as uow:
            ctx, _, _ = _prepare(uow, hub.actor, task_id, None, create_req, f"create-ws-{tag}")
            reg = _guard(ctx, create_req, None)
            wi_row = uow.connection.execute(select(work_items).where(
                work_items.c.work_item_id == work_item.work_item_id,
            ).with_for_update()).mappings().one()
            assert wi_row["state"] == "ready"
            created_ws, status_code = create_workspace_in_uow(ctx, create_req, reg, work_item=wi_row)
            save_result(uow.connection, ctx.envelope, created_ws, status_code=status_code,
                        authorization=ctx.authorization.envelope)
            workspace_id = created_ws.workspace_id
            ws_rev = created_ws.binding.workspace_revision
            ws_gen = created_ws.binding.write_generation
        mat_req = MaterializeWorkspaceRequest(
            **guard(hub.tasks.query(hub.actor, task_id)),
            input_set_ref=input_set_ref,
            expected_workspace_revision=ws_rev,
            expected_write_generation=ws_gen,
        )
        mat_acc = hub.spaces.materialize(hub.actor, workspace_id, mat_req, idempotency_key=f"mat-{tag}")
        assert mat_acc.status_code == 202, mat_acc.body
        mat_res = worker.workspace_operation(mat_acc.body.operation_id)
        assert mat_res["state"] == "registered", mat_res

    def _ws_status():
        spec = hub.spaces.read_spec(hub.actor, workspace_id)
        with closing(WorkspaceFileService(registry.storage.workspace_root, None, lambda _: spec)) as files:
            return files.status(spec.materialization_operation_id)

    for rel_path, content in edits.items():
        current = _ws_status()
        before = next((item for item in current.files if item.path == rel_path), None)
        staged = worker.stage_mutation_content(content)
        replacement = WorkspaceFile(
            path=rel_path,
            mode=before.mode if before is not None else "100644",
            size_bytes=len(content),
            content_digest=staged,
        )
        mut_req = MutateWorkspaceFileRequest(
            **guard(hub.tasks.query(hub.actor, task_id)),
            input_set_ref=input_set_ref,
            expected_workspace_revision=current.binding.workspace_revision,
            expected_write_generation=current.binding.write_generation,
            action="write",
            path=rel_path,
            expected_manifest_digest=current.current_manifest_digest,
            expected_file=before,
            replacement=replacement,
        )
        mut_acc = hub.spaces.mutate(hub.actor, workspace_id, mut_req, idempotency_key=f"mut-{tag}-{rel_path}")
        assert mut_acc.status_code == 202, mut_acc.body
        mut_res = worker.workspace_operation(mut_acc.body.operation_id)
        assert mut_res["state"] == "registered", mut_res

    current = _ws_status()
    freeze_req = SubmitWorkspaceCandidateRequest(
        **guard(hub.tasks.query(hub.actor, task_id)),
        input_set_ref=input_set_ref,
        expected_workspace_revision=current.binding.workspace_revision,
        expected_write_generation=current.binding.write_generation,
        expected_manifest_digest=current.current_manifest_digest,
    )
    freeze_acc = hub.spaces.submit_candidate(hub.actor, workspace_id, freeze_req, idempotency_key=f"sub-{tag}")
    assert freeze_acc.status_code == 202, freeze_acc.body
    freeze_res = worker.workspace_operation(freeze_acc.body.operation_id)
    assert freeze_res["state"] == "registered", freeze_res
    saved = hub.spaces.query_operation(hub.actor, workspace_id, freeze_acc.body.operation_id).registration
    assert saved.applicable and saved.receipt.snapshot is not None
    snapshot = saved.receipt.snapshot

    # 由工作区提交更新工作项。只有已分工的工作项还会记录供下游使用的候选编号。
    submitted = hub.tasks.query(hub.actor, task_id).work_items[0]
    assert submitted.work_item_id == snapshot.binding.work_item_id == work_item.work_item_id
    assert submitted.state == "submitted" and submitted.revision > work_item.revision
    if submitted.assignment is not None:
        assert submitted.submitted_candidate_id == snapshot.candidate_id

    return workspace_id, snapshot


def _real_build_integration_snapshot(
    hub,
    worker,
    registry: _PreviewRegistry,
    cleaner: _PreviewDockerCleaner,
    task_id: str,
    entry: MergeQueueEntry,
    input_set_ref: EngineeringRef,
    acceptance_assets_ref: EngineeringRef,
    *,
    tag: str,
) -> tuple[str, object]:
    """用真实通用 BuildKit 构建引擎对集成快照构建全部服务 OCI 镜像，并向控制面登记构建制品与观测。"""
    from modules.integration.merge_builds import read_snapshot_bytes

    with UnitOfWork(hub.api.control) as uow:
        attempt = read_attempt(uow.connection, entry.attempt_id)
    assert attempt is not None and attempt.snapshot is not None

    with registry.admit(0) as storage:
        files = read_snapshot_bytes(worker, storage, entry, attempt.snapshot)

    prepared = _ENG_DEF_MOD.prepare_build(
        files,
        acceptance_assets_ref,
        platform="linux/amd64",
        network_mode="online_cached",
    )
    builds_app = BuildApplication(hub.api.normal, hub.api.control)
    task_view = hub.tasks.query(hub.actor, task_id)
    build_req = RequestBuildRequest(
        source_kind="candidate",
        task_id=task_id,
        **guard(task_view),
        candidate_id=attempt.snapshot.candidate_id,
        input_set_ref=input_set_ref,
        definition=prepared.definition,
    )
    accepted = builds_app.request(hub.actor, task_view.project_id, build_req, idempotency_key=f"build-{tag}")
    assert accepted.status_code == 202, accepted.body
    build_op_id = accepted.body.operation_id
    with UnitOfWork(hub.api.control) as uow:
        _, build_record = read_build_intent(uow.connection, build_op_id)

    build_group = _PreviewBoundGroup(registry.storage_ref, label="bld", operation_id=build_op_id)
    with (
        registry.pin() as storage,
        build_group.context(),
        patch.object(_DEV_STORAGE_MOD.StorageAdmission, "observe", lambda self: self.snapshot),
    ):
        with closing(_BUILD_RUNNER_MOD.ControlledBuildRunner(storage, build_record, storage.observe)) as runner:
            runner._open(create=True)
            attempt_intent = _BUILD_ATTEMPT_MOD.BuildAttemptIntent(
                record=build_record,
                resource=_BUILD_ATTEMPT_MOD.BuildAttemptResource(
                    identity=AllocationIdentity(
                        reservation_id="res-" + build_record.command_id,
                        operation_id=build_record.operation_id,
                        resource_group_id="grp-" + build_record.command_id,
                        resource_group_digest="sha256:" + "a" * 64,
                        host_resource_pool_id="pool-preview",
                        executor_instance_id="runner-preview",
                        hub_incarnation="inc-preview",
                        resource_generation=1,
                        conflict_keys=(),
                        cpu_period_us=100000,
                    ),
                    request_digest="sha256:" + "b" * 64,
                    process_binding=build_group.binding,
                ),
                accepted_at=datetime.now(UTC),
            )
            runner._write("intent.json", attempt_intent.model_dump(mode="json"))
            runner._execute(prepared)
            result_json = runner._read("result.json")
            assert result_json["closure"] == "ended_reconciled" and result_json["exit_code"] == 0, result_json
            for loaded_info in result_json["loaded"].values():
                cleaner.track_loaded_digest(loaded_info["actual_image_id"])

            from packages.contracts.releases.build_records import build_artifact_record

            exec_artifacts = _BUILD_OBS_MOD.verify_build_artifacts(
                runner.root.fd, result_json, runner.store, prepared.definition,
            )
            verified_artifacts = tuple(
                build_artifact_record(art.role, runner.store.query(art.storage_id))
                for art in exec_artifacts
            )

    now = datetime.now(UTC)
    with UnitOfWork(hub.worker.normal) as uow:
        register_verified_build_content(
            uow,
            build_op_id,
            _VerifiedBuildContent(
                operation_id=build_op_id,
                build_input_digest=build_record.build_input_digest,
                artifacts=tuple(verified_artifacts),
                observed_at=now,
                _proof=_CONTENT_PROOF,
            ),
        )
        method_ref = EngineeringRef(
            kind="method", object_id="preview-build-method", revision="1",
            authority="execution", digest=_sha("preview-build-method"), digest_algorithm="sha256",
        )
        observation = BuildExecutionObservation(
            observation_id="obs-" + uuid4().hex,
            operation_id=build_op_id,
            request_digest=build_record.request_digest,
            build_input_digest=build_record.build_input_digest,
            executor_instance_id="runner-preview",
            executor_generation=1,
            closure="ended_reconciled",
            exit_code=0,
            artifacts=exec_artifacts,
            method_ref=method_ref,
            observed_at=now,
        )
        register_verified_build_observation(
            uow, build_op_id, _VerifiedBuildObservation(observation=observation, _proof=_EXECUTION_PROOF),
        )

    bview = builds_app.query(hub.actor, task_view.project_id, build_op_id)
    assert bview.state == "succeeded" and bview.content_verified
    return build_op_id, bview


def _run_real_candidate_verification(
    hub,
    worker,
    registry: _PreviewRegistry,
    cleaner: _PreviewDockerCleaner,
    task_id: str,
    build_op_id: str,
    bview,
    entry: MergeQueueEntry,
    *,
    run_id: str,
):
    """锁定候选并启动真实隔离 CandidateVerification 容器栈，执行全部通用验收阶段与报告归档。"""
    from packages.contracts.common.primitives import delivery_digest
    from modules.integration.merge_builds import read_snapshot_bytes
    from packages.contracts.common.references import EvidenceRecord
    from packages.contracts.tasks.facts import EvidenceMetadata
    from packages.contracts.integration.verification import FinalizeVerificationRequest, VerificationPhaseRequest

    record = bview.record
    definition = record.fixed_inputs.definition
    spec = verification_spec(definition)
    project_id = record.project_id

    setup = MethodMetadata(description=f"通用预览容器栈正式验收 ({run_id})")
    method_ref = candidate_reference("method", f"{run_id}-setup", "1", "execution", setup)
    execution = TaskFactSource(
        project_id=project_id,
        source_id=f"{run_id}-execution",
        producer_domain="execution",
        authority="execution",
        purpose="product",
        principal=hub.actor.principal,
        method_ref=method_ref,
        executor_ids=("preview-verifier",),
    )
    environment = EnvironmentMetadata(
        support_scope=verification_scope(spec),
        description=f"通用预览隔离候选容器栈 {build_op_id}",
    )
    env_ref = candidate_reference("environment", f"{run_id}-environment", "1", "execution", environment)

    with UnitOfWork(hub.api.normal) as uow:
        resource = AuthoritativeResource(project_id, "project", project_id)
        manage = authorize_current(uow, hub.actor, resource, "project.manage")
        archive = authorize_current(uow, hub.actor, resource, "fact.archive")
        _, versions = final_verification.merge_head_revisions(uow.connection, record, entry.entry_id)
        acceptance = read_registered_reference(uow.connection, project_id, definition.acceptance_assets_ref)
        source = read_fact_source(uow.connection, project_id, acceptance.source_id)
        register_fact_source(uow.connection, execution, authorization=manage.envelope)
        for ref, meta in ((method_ref, setup), (env_ref, environment)):
            archive_reference(uow, project_id, execution.source_id, ref, meta, ref.digest, archive)

    candidates = FixedCandidateApplication(hub.api.normal, hub.api.control)
    fixed = candidates.fix(
        hub.actor, task_id,
        FixCandidateRequest(**versions, build_operation_id=build_op_id, environment_ref=env_ref),
        idempotency_key=f"{run_id}-fix",
    ).body
    assert fixed.candidate_id is not None, fixed.code
    candidate = candidates.query(hub.actor, task_id, fixed.candidate_id).record

    op_id = _CAND_VERIFY_MOD.CandidateVerification.operation_prefix + token_hex(16)
    cleaner.operation_ids.add(op_id)
    verify_group = _PreviewBoundGroup(registry.storage_ref, label="ver", preview=False, operation_id=op_id)

    verifier = VerificationApplication(hub.api.normal, hub.api.control, ROOT)
    binding = dict(candidate_id=candidate.candidate_id, round_id=run_id, source_id=source.source_id)
    subject = candidate_reference("candidate", candidate.candidate_id, candidate.schema_revision, "integration", candidate)
    inputs_ref = candidate_reference(
        "input_set", candidate.input_set.input_set_id, candidate.schema_revision, "integration", candidate.input_set,
    )
    phase_ids: list[str] = []

    ephemeral_probe = None
    with (
        registry.admit(0) as storage,
        verify_group.context(),
        ArtifactStore(storage.archive_root / "artifacts") as store,
        patch.object(_DEV_STORAGE_MOD.StorageAdmission, "observe", lambda self: self.snapshot),
        patch.dict(os.environ, {"CLOUDHELM_ACCEPTANCE_TEST_IMAGE": PYTHON_BASE_IMAGE}),
    ):
        candidate_files = read_snapshot_bytes(worker, storage, entry, record.fixed_inputs.candidate)
        instance = _CAND_VERIFY_MOD.CandidateVerification(
            operation_id=op_id,
            candidate=candidate,
            build=bview,
            store=store,
            admission=storage.admission,
            start_gate=lambda: None,
            candidate_files=candidate_files,
        )
        with instance.serve() as runtime_info:
            if run_id.endswith("-v2"):
                ephemeral_probe = instance.run_ephemeral_command(["python3", "tests/e2e_verify.py"], ".", 30)
            origin = final_verification._origin_for_runtime(runtime_info, definition)
            for phase in verification_phases(spec):
                facts_digest = delivery_digest(instance.prepare_phase(phase))
                observed = datetime.now(UTC)
                identity = f"{run_id}-{phase}"
                ev = EvidenceRecord(
                    evidence_id=identity,
                    subject_ref=subject,
                    input_set_ref=inputs_ref,
                    method_ref=execution.method_ref,
                    environment_ref=candidate.environment_ref,
                    result="passed",
                    observed_at=observed,
                    support_scope=(phase,),
                )
                meta = EvidenceMetadata(
                    evidence=ev,
                    role="operation_closure",
                    fact_digest=delivery_digest({
                        "base_url": origin,
                        "phase": phase,
                        "candidate_id": candidate.candidate_id,
                        "input_set_digest": candidate.input_set.set_digest,
                    }),
                )
                setup_ref = candidate_reference("evidence", identity, "1", "execution", meta)
                with UnitOfWork(hub.api.normal) as uow:
                    proj_res = AuthoritativeResource(project_id, "project", project_id)
                    arch = authorize_current(uow, hub.actor, proj_res, "fact.archive")
                    _, versions = final_verification.merge_head_revisions(uow.connection, record, entry.entry_id)
                    archive_reference(uow, project_id, execution.source_id, setup_ref, meta, f"{identity}-{facts_digest}", arch)
                phase_req = VerificationPhaseRequest(**versions, **binding, phase=phase, setup_evidence_ref=setup_ref)
                phase_res = verifier.run_phase(
                    hub.actor, task_id, phase_req, base_url=origin, idempotency_key=identity, instance=instance,
                )
                phase_ids.append(phase_res.phase_id)

    with UnitOfWork(hub.api.control) as uow:
        _, versions = final_verification.merge_head_revisions(uow.connection, record, entry.entry_id)
    fin_req = FinalizeVerificationRequest(**versions, **binding, phase_ids=tuple(phase_ids))
    publication = verifier.generate_report(hub.actor, task_id, fin_req, idempotency_key=f"{run_id}-report")
    return candidate, publication, ephemeral_probe


# ==============================================================================
# Part 1：真实多服务交互型应用闭环（构建 + 预览/代理 + 验收/返工/需求变更 + 合并）
# ==============================================================================

def _create_chatboard_repo(repo: Path) -> str:
    files = {
        "compose.yaml": CHATBOARD_COMPOSE_YAML,
        "cloudhelm.project.json": json.dumps(CHATBOARD_DESCRIPTOR_OBJ, ensure_ascii=False, indent=2) + "\n",
        "api/Dockerfile": API_DOCKERFILE,
        "api/server.py": API_SERVER_PY,
        "api/e2e_verify.py": E2E_VERIFY_PY,
        "api/feature.json": json.dumps({"ready": True, "version": "1.0.0-base"}, indent=2) + "\n",
        "web/Dockerfile": WEB_DOCKERFILE,
        "web/nginx.conf": WEB_NGINX_CONF,
        "web/index.html": WEB_INDEX_HTML,
        "tests/e2e_verify.py": E2E_VERIFY_PY,
    }
    for rel, content in files.items():
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8", newline="\n")
    _git(repo, "init", "--quiet", "--initial-branch=main")
    _git(repo, "add", ".")
    _git(repo, "commit", "--quiet", "-m", "feat: init chatboard universal multi-service app")
    return _git(repo, "rev-parse", "HEAD")


def _run_live_preview_verification(
    hub,
    worker,
    registry: _PreviewRegistry,
    cleaner: _PreviewDockerCleaner,
    project_id: str,
    task_id: str,
    candidate,
    bview,
    deployment_binding_id: str,
) -> dict:
    """启动真实 CandidatePreview + 真实 Uvicorn PreviewServer/PreviewProxy，实测全部现代 Web 代理能力与强断撤销。"""
    clock = PreviewClock()
    proxy_identity = PreviewProxyIdentity(proxy_id="preview-proxy", boot_id="boot-" + token_hex(6))
    access_app = PreviewAccessApplication(
        hub.api.normal, hub.api.control, proxy_identity=proxy_identity, clock=clock,
    )

    # 预先申请本机非 443 回环端口，构造本机 HTTP 模式 PreviewInstallation
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind(("127.0.0.1", 0))
    listen_port = listener.getsockname()[1]

    installation = PreviewInstallation(
        management_origin=f"http://127.0.0.1:{listen_port}",
        preview_domain="preview.localhost",
        port=listen_port,
        scheme="http",
        client_route=_verified_client_route(),
    )
    enqueued_ops: list[str] = []
    preview_env_app = PreviewEnvironmentApplication(
        hub.api.normal,
        hub.api.control,
        enqueue=lambda uow, op_id, *args: enqueued_ops.append(op_id),
        proxy_identity=proxy_identity,
        load_installation=False,
        clock=clock,
    )
    preview_env_app.installation = installation
    preview_env_app.start_blocker = lambda _uow: None

    # 1. 拒绝读取部署环境，再仅带普通参数启动预览。
    custom_greeting = "Hello ChatBoard Preview Live"
    start_req = StartCandidatePreviewRequest(
        **guard(hub.tasks.query(hub.actor, task_id)),
        candidate_id=candidate.candidate_id,
        parameters={"APP_GREETING": custom_greeting},
    )
    try:
        preview_env_app.start(
            hub.actor, task_id, start_req.model_copy(update={"binding_id": deployment_binding_id}),
            idempotency_key="preview-reject-deployment-binding",
        )
    except TaskBoundaryError as error:
        assert error.status_code == 422 and error.code == "preview_environment_binding_forbidden"
    else:
        raise AssertionError("预览不应接受部署环境绑定")
    assert not enqueued_ops
    started = preview_env_app.start(hub.actor, task_id, start_req, idempotency_key="preview-start-preview")
    env_id = started.environment.environment_id
    assert enqueued_ops == [env_id]
    cleaner.operation_ids.add(env_id)

    with UnitOfWork(hub.api.control) as uow:
        intent_row = uow.connection.execute(select(preview_environment_intents).where(
            preview_environment_intents.c.operation_id == env_id,
        )).mappings().one()
        env_row = uow.connection.execute(select(preview_environments.c.record_json).where(
            preview_environments.c.environment_id == env_id,
        )).scalar_one()
        env_record = PreviewEnvironmentRecord.model_validate(env_row)
        profile = resolve_preview_profile(uow.connection, candidate)

    # 2. 使用只属于该项目和候选的测试文件，槽名与部署环境相同，内容独立。
    assert "binding_id" not in intent_row["request_json"]
    env_secret_plain = "preview-signing-" + token_hex(24)
    file_secret_plain = ("preview-tls-" + token_hex(24)).encode("utf-8")
    with TemporaryDirectory(dir=hub.directory) as directory:
        folder = Path(directory)
        index = folder / "inputs.json"
        (folder / "signing.txt").write_text(env_secret_plain, encoding="utf-8")
        (folder / "tls_key.pem").write_bytes(file_secret_plain)
        index.write_text(json.dumps({
            project_id: {candidate.candidate_id: {
                "secrets": {"API_SIGNING_SECRET": "signing.txt", "tls_key": "tls_key.pem"},
            }},
        }), encoding="utf-8")
        with patch.dict(os.environ, CLOUDHELM_PREVIEW_TEST_INPUTS_FILE=str(index)):
            resolved = _ENG_PREVIEWS_MOD._resolve_preview_inputs(
                worker, env_record, dict(intent_row), bview, materialize_secrets=True,
            )
    assert resolved["test_inputs"] == {"secrets": {
        "API_SIGNING_SECRET": hashlib.sha256(env_secret_plain.encode("utf-8")).hexdigest(),
        "tls_key": hashlib.sha256(file_secret_plain).hexdigest(),
    }}
    assert resolved["runtime_env"]["api"]["APP_GREETING"] == custom_greeting
    assert resolved["runtime_env"]["api"]["API_SIGNING_SECRET"] == env_secret_plain
    assert resolved["secret_files"]["api"][0]["content"] == file_secret_plain

    preview_group = _PreviewBoundGroup(registry.storage_ref, label="prv", preview=True, operation_id=env_id)
    runner_inst = None
    try:
        with (
            registry.admit(0) as storage,
            preview_group.context(),
            ArtifactStore(storage.archive_root / "artifacts") as store,
            patch.object(_DEV_STORAGE_MOD.StorageAdmission, "observe", lambda self: self.snapshot),
        ):
            runner_inst = _CAND_PREVIEW_MOD.CandidatePreview(
                operation_id=env_id,
                candidate=candidate,
                build=bview,
                store=store,
                admission=storage.admission,
                start_gate=lambda: None,
                preview_entries=profile.entries,
                runtime_env=resolved["runtime_env"],
                secret_files=resolved["secret_files"],
                config_files=resolved["config_files"],
                resource_limits=resolved["resource_limits"],
                default_resource_limit=resolved["default_resource_limit"],
                seed_command=resolved["seed_command"],
                config_digest=resolved["config_digest"],
            )
            observed = runner_inst.prepare()
            assert observed["state"] == "ready" and observed["host_ports_published"] is False, observed
            assert set(observed["entry_targets"]) == {"web", "api"}, observed["entry_targets"]

            # 校验 binding.json、execution.json 及数据库记录中绝无明文密钥泄漏
            env_secret_str = env_secret_plain
            file_secret_str = file_secret_plain.decode("utf-8")
            for fname in ("binding.json", "execution.json"):
                raw_text = (runner_inst.directory / fname).read_text(encoding="utf-8")
                assert env_secret_str not in raw_text, f"{fname} 泄漏了 env 密钥明文！"
                assert file_secret_str not in raw_text, f"{fname} 泄漏了 file 密钥明文！"

            targets, entry_targets, upstreams = _ENG_PREVIEWS_MOD._build_upstreams(
                observed["targets"], observed["entry_targets"],
            )
            obs_payload = {
                "ready": True,
                "state": "ready",
                "actual_revision": bview.record.fixed_inputs.candidate.candidate_commit,
                "reservation_id": preview_group.request.resources.identity.reservation_id,
                "targets": targets,
                "entry_targets": entry_targets,
                "upstreams": upstreams,
                "resource_deadline": (datetime.now(UTC) + timedelta(hours=6)).isoformat(),
            }
            _ENG_PREVIEWS_MOD._save(worker, env_id, obs_payload, "preview_ready")
            env_view = preview_env_app.query(hub.actor, env_id)
            assert env_view.state == "ready", env_view
            assert len(env_view.entries) == 2, env_view.entries

            # 核对数据库三张表中无密钥明文泄漏
            with hub.api.control.connect() as db:
                for tbl in (preview_environments, preview_environment_intents, event_log):
                    dump = json.dumps([dict(r) for r in db.execute(select(tbl)).mappings().all()], default=str)
                    assert env_secret_str not in dump, f"表 {tbl.name} 泄漏 env 密钥明文！"
                    assert file_secret_str not in dump, f"表 {tbl.name} 泄漏 file 密钥明文！"

            web_entry = next(e for e in env_view.entries if e.name == "web")
            api_entry = next(e for e in env_view.entries if e.name == "api")
            web_host = urlsplit(web_entry.entry_origin).netloc
            api_host = urlsplit(api_entry.entry_origin).netloc
            assert web_entry.entry_origin == f"http://{env_id}.preview.localhost:{listen_port}"
            assert api_entry.entry_origin == f"http://api--{env_id}.preview.localhost:{listen_port}"

            # 3. 签发一次性预览票据
            with UnitOfWork(hub.api.control) as uow:
                ready_rec = PreviewEnvironmentRecord.model_validate(
                    uow.connection.scalar(select(preview_environments.c.record_json).where(
                        preview_environments.c.environment_id == env_id,
                    )),
                )
            issue_req = PreviewAccessRequest(
                **guard(hub.tasks.query(hub.actor, task_id)),
                expected_environment_revision=ready_rec.revision,
                expires_at=ready_rec.expires_at,
            )
            issued = access_app.issue(
                hub.actor, env_id, issue_req, "preview-issue-ticket", installation.management_origin,
            )
            assert issued.ticket is not None
            ticket_value = issued.ticket.get_secret_value()
            auth_id = issued.authorization.binding.authorization_id

            # 4. 追踪 authenticate_readonly 的 DB 调用次数与零 FOR UPDATE 验证
            auth_db_calls = 0
            for_update_sql_count = 0
            orig_auth_readonly = access_app.authenticate_readonly

            def _counting_auth_readonly(cookie, environment_id):
                nonlocal auth_db_calls, for_update_sql_count
                auth_db_calls += 1

                def _sql_spy(conn, cursor, statement, parameters, context, executemany):
                    nonlocal for_update_sql_count
                    if "FOR UPDATE" in statement.upper():
                        for_update_sql_count += 1

                sa_event.listen(hub.api.control, "before_cursor_execute", _sql_spy)
                try:
                    return orig_auth_readonly(cookie, environment_id)
                finally:
                    sa_event.remove(hub.api.control, "before_cursor_execute", _sql_spy)

            access_app.authenticate_readonly = _counting_auth_readonly

            # 5. 启动真实 Uvicorn PreviewServer + PreviewProxy（2 MiB 请求体上限，用于实测 1.6 MiB 成功与 2.2 MiB 413）
            app = FastAPI()
            app.state.runtime = SimpleNamespace(previews=access_app, preview_environments=preview_env_app)
            proxy_holder: dict[str, object] = {}

            def _build_proxy(inner_app, *, clock):
                p = _PROXY_MOD.PreviewProxy(inner_app, clock=clock, max_body_bytes=2 * 1024 * 1024, auth_cache_ttl=2.0)
                proxy_holder["proxy"] = p
                return p

            app.add_middleware(_build_proxy, clock=clock)
            server = _TRANSPORT_MOD.PreviewServer(
                uvicorn.Config(app, log_level="error", access_log=False, proxy_headers=False, lifespan="off"),
            )

            async def _exercise_live_proxy() -> dict:
                nonlocal listener
                serving = asyncio.create_task(server.serve(sockets=[listener]))
                try:
                    async with asyncio.timeout(10):
                        while not server.started and not serving.done():
                            await asyncio.sleep(0.02)

                    # 触发首个请求前绑定进程内撤销失效钩子
                    async with httpx.AsyncClient(
                        base_url=f"http://127.0.0.1:{listen_port}",
                        trust_env=False,
                        follow_redirects=False,
                        timeout=15.0,
                    ) as client:
                        # (a) URL 带票据 GET 必须被拒（403）
                        r_url_ticket = await client.get(
                            f"/__cloudhelm/redeem?ticket={ticket_value}",
                            headers={"Host": web_host, "Origin": installation.management_origin},
                        )
                        assert r_url_ticket.status_code == 403, r_url_ticket.status_code
                        r_root_ticket = await client.get(f"/?ticket={ticket_value}", headers={"Host": web_host})
                        assert r_root_ticket.status_code == 403, r_root_ticket.status_code

                        # 此时中间件已实例化，注册主动撤销失效钩子（与 services/hub-api/app.py 一致）
                        proxy_inst = proxy_holder["proxy"]
                        access_app.register_invalidation_hook(
                            on_authorization=proxy_inst.invalidate_authorization,
                            on_environment=proxy_inst.invalidate_environment,
                        )
                        preview_env_app.register_invalidation_hook(proxy_inst.invalidate_environment)

                        # (b) POST /__cloudhelm/redeem 正确兑换本地 HTTP Cookie（ch_preview_session）
                        r_redeem = await client.post(
                            "/__cloudhelm/redeem",
                            headers={
                                "Host": web_host,
                                "Origin": installation.management_origin,
                                "Content-Type": "application/x-www-form-urlencoded",
                            },
                            content=f"ticket={ticket_value}".encode("ascii"),
                        )
                        assert r_redeem.status_code == 200, (r_redeem.status_code, r_redeem.text)
                        cookie_name = _HEADERS_MOD.COOKIE_LOCAL_HTTP.decode("ascii")
                        session_cookie = r_redeem.cookies.get(cookie_name)
                        assert session_cookie, r_redeem.headers

                        # 同一一次性票据二次兑换必须被拒
                        r_replay = await client.post(
                            "/__cloudhelm/redeem",
                            headers={
                                "Host": web_host,
                                "Origin": installation.management_origin,
                                "Content-Type": "application/x-www-form-urlencoded",
                            },
                            content=f"ticket={ticket_value}".encode("ascii"),
                        )
                        assert r_replay.status_code == 403, r_replay.status_code

                        cookie_header = f"{cookie_name}={session_cookie}"

                        # (c) 双入口访问：web SPA 主入口 + api 文档附加入口
                        r_web = await client.get("/", headers={"Host": web_host, "Cookie": cookie_header})
                        assert r_web.status_code == 200 and "ChatBoard SPA" in r_web.text, (r_web.status_code, r_web.text)

                        r_api_root = await client.get("/", headers={"Host": api_host, "Cookie": cookie_header})
                        assert r_api_root.status_code == 302 and r_api_root.headers.get("location") == "/docs", r_api_root.headers
                        r_api_docs = await client.get("/docs", headers={"Host": api_host, "Cookie": cookie_header})
                        assert r_api_docs.status_code == 200 and "ChatBoard API Docs" in r_api_docs.text
                        r_api_health = await client.get("/health", headers={"Host": api_host, "Cookie": cookie_header})
                        assert r_api_health.status_code == 200 and r_api_health.json()["status"] == "ok"

                        # (d) 高并发请求验证无锁只读认证缓存生效（零 FOR UPDATE 阻塞）
                        # 注：先用 24 并发压测 api_host '/'（直接命中代理鉴权与缓存，不受上游每请求新建 httpx.AsyncClient 阻塞影响）
                        calls_before_burst = auth_db_calls
                        burst = await asyncio.gather(*[
                            client.get("/", headers={"Host": api_host, "Cookie": cookie_header})
                            for _ in range(24)
                        ])
                        assert all(resp.status_code == 302 for resp in burst)
                        burst_db_calls = auth_db_calls - calls_before_burst
                        assert burst_db_calls == 0, f"认证缓存未生效，24 并发命中 DB {burst_db_calls} 次"
                        assert for_update_sql_count == 0, f"authenticate_readonly 出现 FOR UPDATE: {for_update_sql_count}"

                        # 再用 24 并发压测真实上游 /health，验证复用的上游 client 低延迟且 Keep-Alive 请求结束后连接追踪清零
                        t_up_burst = time.perf_counter()
                        calls_before_up = auth_db_calls
                        up_burst = await asyncio.gather(*[
                            client.get("/health", headers={"Host": api_host, "Cookie": cookie_header})
                            for _ in range(24)
                        ])
                        up_burst_ms = round((time.perf_counter() - t_up_burst) * 1000, 1)
                        assert all(resp.status_code == 200 for resp in up_burst)
                        up_burst_db_calls = auth_db_calls - calls_before_up
                        assert up_burst_db_calls == 0, f"24 并发上游请求命中 DB {up_burst_db_calls} 次"
                        assert up_burst_ms < 1500, f"24 并发上游请求过慢 ({up_burst_ms}ms)，疑似阻塞事件循环"
                        await asyncio.sleep(0.05)
                        idle_tracked_conns = len(proxy_inst.connections.get(auth_id, ()))
                        assert idle_tracked_conns == 0, f"Keep-Alive 请求完成后仍有 {idle_tracked_conns} 个连接滞留！"
                        assert len(proxy_inst.idle_transports.get(auth_id, ())) >= 1, "空闲 Keep-Alive TCP 未纳入撤销追踪！"

                        # (e) Bearer 登录与 X-Forwarded-* 透传 + 预览 Cookie 绝不泄露给上游
                        r_login = await client.post(
                            "/api/login",
                            headers={"Host": web_host, "Cookie": cookie_header, "Content-Type": "application/json"},
                            json={"username": "alice"},
                        )
                        assert r_login.status_code == 200, r_login.text
                        bearer = r_login.json()["token"]
                        r_me = await client.get(
                            "/api/me",
                            headers={
                                "Host": web_host,
                                "Cookie": cookie_header,
                                "Authorization": f"Bearer {bearer}",
                            },
                        )
                        assert r_me.status_code == 200, r_me.text
                        me_json = r_me.json()
                        assert me_json["user"] == "alice"
                        assert me_json["authorization"] == f"Bearer {bearer}"
                        assert me_json["x_forwarded_proto"] == "http"
                        assert me_json["x_forwarded_host"] == web_host
                        assert me_json["x_forwarded_for"] == "127.0.0.1"
                        assert me_json["preview_cookie_leaked"] is False

                        # (f) 真实 SSE 流式接收
                        sse_chunks: list[str] = []
                        async with client.stream(
                            "GET", "/api/events", headers={"Host": web_host, "Cookie": cookie_header},
                        ) as sse_resp:
                            assert sse_resp.status_code == 200
                            assert "text/event-stream" in sse_resp.headers.get("content-type", "")
                            async for line in sse_resp.aiter_lines():
                                if line.startswith("data: "):
                                    sse_chunks.append(line.removeprefix("data: "))
                        assert len(sse_chunks) == 3 and json.loads(sse_chunks[-1])["seq"] == 3, sse_chunks

                        # (g) 真实 1.6 MiB 图片流式上传校验 SHA-256 + 超限 2.2 MiB 返回 413
                        img_payload = b"\x89PNG\r\n\x1a\n" + (b"PREVIEW_LIVE_PREVIEW_IMG_" * 70_000)
                        assert len(img_payload) > 1_572_864
                        expected_img_sha = "sha256:" + hashlib.sha256(img_payload).hexdigest()
                        r_up = await client.post(
                            "/api/upload",
                            headers={
                                "Host": web_host,
                                "Cookie": cookie_header,
                                "Content-Type": "application/octet-stream",
                            },
                            content=img_payload,
                        )
                        assert r_up.status_code == 200, (r_up.status_code, r_up.text)
                        up_data = r_up.json()
                        assert up_data["bytes"] == len(img_payload)
                        assert up_data["sha256"] == expected_img_sha
                        assert up_data["magic_png"] is True

                        oversize_payload = b"X" * (2 * 1024 * 1024 + 131072)
                        r_413 = await client.post(
                            "/api/upload",
                            headers={
                                "Host": web_host,
                                "Cookie": cookie_header,
                                "Content-Type": "application/octet-stream",
                            },
                            content=oversize_payload,
                        )
                        assert r_413.status_code == 413, (r_413.status_code, r_413.text)

                        # (h) 跨源 OAuth 302 放行 + 自定义 CSP 与 Cache-Control 保留
                        r_oauth = await client.get("/api/oauth/start", headers={"Host": web_host, "Cookie": cookie_header})
                        assert r_oauth.status_code == 302
                        assert r_oauth.headers.get("location") == (
                            "https://idp.example.test/oauth/authorize?client_id=chatboard&response_type=code"
                        )
                        r_csp = await client.get("/api/csp-check", headers={"Host": web_host, "Cookie": cookie_header})
                        assert r_csp.status_code == 200
                        assert "'unsafe-inline'" in r_csp.headers.get("content-security-policy", "")
                        assert "wss:" in r_csp.headers.get("content-security-policy", "")
                        assert r_csp.headers.get("cache-control") == "public, max-age=120"

                        # (i) 非 root 容器参数与 env/file 密钥哈希核验
                        r_rt = await client.get("/api/runtime-info", headers={"Host": web_host, "Cookie": cookie_header})
                        assert r_rt.status_code == 200, r_rt.text
                        rt_info = r_rt.json()
                        assert rt_info["uid"] == 10001 and rt_info["gid"] == 10001, rt_info
                        assert rt_info["greeting"] == custom_greeting, rt_info
                        assert rt_info["env_secret_sha256"] == _sha(env_secret_plain), rt_info
                        assert rt_info["file_secret_present"] is True and rt_info["file_secret_readonly"] is True, rt_info
                        assert rt_info["file_secret_sha256"] == (
                            "sha256:" + hashlib.sha256(file_secret_plain).hexdigest()
                        ), rt_info
                        assert env_secret_str not in r_rt.text and file_secret_str not in r_rt.text

                        # (j) 真实 WebSocket 双向收发文本/二进制帧 + 主动 revoke 瞬间强断并落盘物理关闭回执
                        ws_url = f"ws://{web_host}/ws/chat"
                        ws_headers = {"Cookie": cookie_header}
                        async with ws_connect(
                            ws_url,
                            host="127.0.0.1",
                            port=listen_port,
                            additional_headers=ws_headers,
                            subprotocols=["chat.v1"],
                            proxy=None,
                            open_timeout=5,
                        ) as ws:
                            assert ws.subprotocol == "chat.v1", ws.subprotocol
                            await ws.send("hello-live-ws")
                            txt_reply = await asyncio.wait_for(ws.recv(), timeout=5)
                            assert txt_reply == "echo[chat.v1]:hello-live-ws", txt_reply

                            bin_msg = b"\x00\xde\xad\xbe\xefpreview-ws-bin"
                            await ws.send(bin_msg)
                            bin_reply = await asyncio.wait_for(ws.recv(), timeout=5)
                            assert bin_reply == b"BIN:" + bin_msg, bin_reply

                            # 保持 WebSocket 处于活跃连接状态，主动发起 revoke
                            revoke_t0 = time.perf_counter()
                            rev_res = await asyncio.to_thread(
                                access_app.revoke, hub.actor, auth_id, "preview-revoke-live-ws",
                            )
                            assert rev_res.state in {"revoking", "revoked"}, rev_res

                            # 活跃 WebSocket 必须在极短时间内被 SO_LINGER 强断
                            ws_forced_closed = False
                            try:
                                await asyncio.wait_for(ws.recv(), timeout=3.0)
                            except (ConnectionClosed, OSError):
                                ws_forced_closed = True
                            ws_kill_ms = round((time.perf_counter() - revoke_t0) * 1000, 1)
                            assert ws_forced_closed, "revoke 后活跃 WebSocket 未被强制断开！"

                        # 等待物理关闭回执上报并落盘为 revoked
                        deadline = time.monotonic() + 6.0
                        final_auth = None
                        while time.monotonic() < deadline:
                            final_auth = await asyncio.to_thread(access_app.query, hub.actor, auth_id)
                            if final_auth.state == "revoked":
                                break
                            await asyncio.sleep(0.05)
                        assert final_auth is not None and final_auth.state == "revoked", final_auth
                        assert len(final_auth.local_closures) == 1
                        closure = final_auth.local_closures[0]
                        assert closure.transport_receipt_digest is not None
                        assert closure.client_connections == 0 and closure.upstream_connections == 0

                        # 撤销后旧 Cookie 访问必须被拒绝
                        r_after = await client.get("/", headers={"Host": web_host, "Cookie": cookie_header})
                        assert r_after.status_code == 403, r_after.status_code

                        return {
                            "listen_port": listen_port,
                            "entries": [e.entry_origin for e in env_view.entries],
                            "concurrent_24_db_calls": burst_db_calls,
                            "upstream_24_burst_ms": up_burst_ms,
                            "upstream_24_burst_db_calls": up_burst_db_calls,
                            "idle_keepalive_tracked_conns": idle_tracked_conns,
                            "for_update_sql_count": for_update_sql_count,
                            "sse_events": len(sse_chunks),
                            "upload_bytes": up_data["bytes"],
                            "oversize_413": r_413.status_code,
                            "oauth_302": True,
                            "custom_csp_preserved": True,
                            "non_root_uid": rt_info["uid"],
                            "ws_subprotocol": "chat.v1",
                            "ws_kill_ms": ws_kill_ms,
                            "revoked_state": final_auth.state,
                            "receipt_digest": closure.transport_receipt_digest[:24],
                        }
                finally:
                    server.should_exit = True
                    await serving
                    listener.close()

            return asyncio.run(_exercise_live_proxy())
    finally:
        if runner_inst is not None:
            try:
                with (
                    registry.admit(0),
                    preview_group.context(),
                    patch.object(_DEV_STORAGE_MOD.StorageAdmission, "observe", lambda self: self.snapshot),
                ):
                    runner_inst.stop()
            except Exception:
                pass


def _run_part1(hub, worker, registry: _PreviewRegistry, cleaner: _PreviewDockerCleaner, runtime_dir: Path) -> dict:
    t0 = time.perf_counter()
    project_id = "chatboard"
    repo = runtime_dir / "chatboard-origin"
    repo.mkdir(mode=0o700)
    initial_commit = _create_chatboard_repo(repo)

    # 1. 创建项目、交付主密钥、环境绑定与真实加密 env/file 密钥
    created_proj = ProjectApplication(hub.api.normal).create_project(
        hub.actor, CreateProjectApiRequest(project_id=project_id, name="ChatBoard 通用多服务交互应用"),
        idempotency_key="pv-proj-chatboard",
    )
    assert created_proj.status_code == 201, created_proj.body

    delivery_key_file = runtime_dir / "delivery_master_key"
    fd = os.open(delivery_key_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(secrets.token_urlsafe(48))

    delivery_app = DeliveryApplication(hub.api.normal, hub.api.control, enqueue_deployment=lambda *a, **kw: None)
    reg_target = TargetRegistration(
        target_id="target-prev", installation_id="inst-prev", executor_instance="exec-prev",
        physical_host_id="host-prev",
        generation=1, docker_identity_kind="oci_config", supported_steps=SUPPORTED_STEPS,
        capacity=ResourceVector(memory_mib=1024, cpu_millicores=2000, disk_bytes=4 * 1024**3, pids=256),
    )
    hub.register_target_hosts(reg_target)
    with UnitOfWork(hub.api.normal) as uow:
        register_target(
            uow, project_id, collect_target_registration(SimpleNamespace(read_registration=lambda: reg_target)),
            allow_api_bootstrap=True,
        )
    env_binding_id = delivery_app.command(
        hub.actor, project_id,
        CreateEnvironmentRequest(environment_id="preview-staging", target_id="target-prev", installation_id="inst-prev"),
        idempotency_key="pv-env-binding",
    ).body.object_id

    with patch.dict(os.environ, CLOUDHELM_DELIVERY_SECRET_KEY_FILE=str(delivery_key_file)):
        create_environment_secret(
            hub.api.normal, hub.actor, project_id, env_binding_id,
            CreateEnvironmentSecretRequest(name="API_SIGNING_SECRET", kind="env", value=SecretStr(token_hex(24))),
        )
        create_environment_secret(
            hub.api.normal, hub.actor, project_id, env_binding_id,
            CreateEnvironmentSecretRequest(
                name="tls_key", kind="file",
                content_base64=SecretStr(base64.b64encode(secrets.token_bytes(48)).decode("ascii")),
                filename="tls_key.pem",
            ),
        )

    # 2. 导入源码仓库并建任务
    sources = SourceImportApplication(hub.api.normal, hub.api.control)
    imp_acc = sources.import_git_repository(
        hub.actor, project_id,
        ImportGitSourceRequest(
            expected_project_revision=_project_revision(hub.api.normal, project_id),
            repository_url="https://example.invalid/chatboard.git",
            git_ref="main",
            target_branch="refs/heads/main",
        ),
        idempotency_key="pv-import-chatboard",
    )
    assert imp_acc.status_code == 202
    with _patch_local_git_fetch(repo):
        imp_res = worker.source_import(imp_acc.body.operation_id)
    assert imp_res["state"] == "registered", imp_res
    source_reg = sources.query(hub.actor, project_id, imp_acc.body.operation_id).registration
    assert source_reg.source_ref.revision == initial_commit

    hub.agents.engineering_registration = registry.registration
    with patch.object(_ENG_REGISTRY_MOD, "EngineeringRegistry", return_value=registry):
        task_res = _create_ready_task(
            hub, project_id,
            CreateProjectTask(
                title="ChatBoard 交互升级与通用验收",
                goal="升级 ChatBoard 接口就绪状态并通过自定义 E2E 与 HTTP 验收",
                budget={"amount": "10", "currency": "USD"},
                expected_project_revision=_project_revision(hub.api.normal, project_id),
                source_ref=source_reg.source_ref,
                writable_globs=("api/**", "web/**", "tests/**"),
                resource_policy="project-development",
                human_test="disabled",
            ),
            "pv-task-chatboard",
        )
    task_id = task_res.task.task_id
    input_v1 = task_res.input_set_ref
    with UnitOfWork(hub.api.control) as uow:
        decl_v1 = read_declaration(uow.connection, read_task(uow.connection, task_id))
    acceptance_assets_ref = decl_v1.acceptance_assets_ref

    # 3. 候选 v1：故意设置 feature.ready = false，真实构建并跑通用验收，验证结构化失败 + 通用返工归因
    broken_feature = json.dumps({"ready": False, "version": "1.0.0-broken"}, indent=2).encode("utf-8") + b"\n"
    ws_id, snap_v1 = _materialize_and_edit_candidate(
        hub, worker, registry, task_id, input_v1,
        {"api/feature.json": broken_feature},
        tag="cb-v1",
    )
    merges = hub.merges
    entry_v1 = merges.enqueue(
        hub.actor, task_id,
        EnqueueMergeRequest(**guard(hub.tasks.query(hub.actor, task_id)), candidate_id=snap_v1.candidate_id),
        idempotency_key="pv-enq-v1",
    )
    prep_v1 = execute_merge(worker, "merge-prepare-" + entry_v1.attempt_id)
    assert prep_v1["state"] == "awaiting_evidence", prep_v1
    entry_v1 = merges.query(hub.actor, entry_v1.entry_id).entry

    build_v1_id, bview_v1 = _real_build_integration_snapshot(
        hub, worker, registry, cleaner, task_id, entry_v1, input_v1, acceptance_assets_ref, tag="cb-v1",
    )
    _, pub_v1, _ = _run_real_candidate_verification(
        hub, worker, registry, cleaner, task_id, build_v1_id, bview_v1, entry_v1, run_id="pv-ver-v1",
    )
    rep_v1 = pub_v1.view.report
    assert rep_v1.evidence.result == "failed", rep_v1
    assert "e2e.full_flow" in rep_v1.failed_check_ids and "api.feature_ready" in rep_v1.failed_check_ids, rep_v1.failed_check_ids
    assert "web.home" in rep_v1.passed_check_ids and "api.service_list" in rep_v1.passed_check_ids, rep_v1.passed_check_ids

    # 检查结构化 VerificationCheckResult + stdout_tail / stderr_tail
    all_checks_v1 = {c.check_id: c for p in rep_v1.phases for c in p.checks}
    e2e_chk = all_checks_v1["e2e.full_flow"]
    assert e2e_chk.kind == "command" and e2e_chk.status == "failed", e2e_chk
    assert e2e_chk.stderr_tail and "feature.ready is False" in e2e_chk.stderr_tail, e2e_chk
    assert all_checks_v1["api.feature_ready"].kind == "http" and all_checks_v1["api.feature_ready"].status == "failed", all_checks_v1["api.feature_ready"]
    assert "$.feature.ready" in all_checks_v1["api.feature_ready"].summary, all_checks_v1["api.feature_ready"]

    # 验证 autopilot_rework 通用归因（同时核对多工作项精确归因到 api 且零便签硬编码）
    fake_check = ProductCheck(
        command_id="chk-v1", operation_id="candidate-verification-chk-v1", project_id=project_id, task_id=task_id,
        subject_id=entry_v1.attempt_id, sequence=1, stage="reporting", state="failed",
        request=FinalCheckRequest(expected_version=1, entry_id=entry_v1.entry_id, attempt_id=entry_v1.attempt_id),
        build_operation_id=build_v1_id, report_id=rep_v1.report_id,
    )
    with UnitOfWork(hub.api.control) as uow:
        task_row_v1 = read_task(uow.connection, task_id)
        rework_details = final_check_failure_details(uow.connection, entry_v1, rep_v1, fake_check)
        # 模拟双分工（api 负责 api/**，web 负责 web/**）校验通用归因精准命中 api 而不误伤 web
        mock_comp = CompositionView(
            operation_id="comp-attr", command_id="cmd-comp-attr", project_id=project_id, task_id=task_id,
            version=task_row_v1["version"], work_item_id="wi-int",
            workspace_id=ws_id, control_revision=task_row_v1["control_revision"],
            input_validity_revision=task_row_v1["input_validity_revision"],
            contract_revision=1, input_set_ref=input_v1, base_commit=initial_commit,
            sources=(
                CompositionSource(
                    key="api", work_item_id="wi-api", workspace_id="ws-api",
                    owner_session_id="sess-api", plan_revision=1, contract_revision=1,
                    candidate_id="cand-api", candidate_commit=entry_v1.candidate.candidate_commit,
                    writable_globs=("api/**",),
                ),
                CompositionSource(
                    key="web", work_item_id="wi-web", workspace_id="ws-web",
                    owner_session_id="sess-web", plan_revision=1, contract_revision=1,
                    candidate_id="cand-web", candidate_commit=entry_v1.candidate.candidate_commit,
                    writable_globs=("web/**",),
                ),
            ),
            state="ready", code="composition_ready", candidate_id=entry_v1.candidate.candidate_id,
            candidate_commit=entry_v1.candidate.candidate_commit,
        )
        with patch("modules.orchestration.integration_rework.latest_composition", return_value=mock_comp):
            # 1) 完整失败报告同时包含跨服务 e2e.full_flow（paths=['api','web']）与 api.feature_ready（service='api'），应归因到 api 与 web
            attributed_all = final_check_failure_targets(uow.connection, task_row_v1, entry_v1, rep_v1, fake_check)
            # 2) 单服务 HTTP 检查 api.feature_ready 失败时，应精准仅归因到 api 工作项而不误伤 web
            api_only_rep = rep_v1.model_copy(update={"failed_check_ids": ("api.feature_ready",)})
            attributed_targets = final_check_failure_targets(uow.connection, task_row_v1, entry_v1, api_only_rep, fake_check)
    assert attributed_all == ("wi-api", "wi-web"), f"跨服务 E2E + API 失败归因异常，实际={attributed_all}"
    assert attributed_targets == ("wi-api",), f"单服务 API 失败归因应仅命中 api 工作项，实际={attributed_targets}"
    details_joined = "\n".join(rework_details)
    assert "api.feature_ready" in details_joined and "e2e.full_flow" in details_joined
    assert "api/feature.json" in details_joined and "日志片段：" in details_joined
    assert "backend/app/routes.py" not in details_joined and "P3-search" not in details_joined

    # 4. 撤回 v1 合并队列记录并执行通用 RequirementRevision（无 profile，带 summary 与 affected_paths）
    withdrawn = merges.advance(
        hub.actor, entry_v1.entry_id,
        AdvanceMergeRequest(
            **guard(hub.tasks.query(hub.actor, task_id)),
            attempt_id=entry_v1.attempt_id,
            action="withdraw",
        ),
        idempotency_key="pv-withdraw-v1",
    )
    assert withdrawn.state == "withdrawn"

    rev_req = ReviseWorkPlanRequest(
        **guard(hub.tasks.query(hub.actor, task_id)),
        goal="修复 api/feature.json 就绪标志，确保全部自定义 E2E 与 JSON 路径验收通过",
        contract="保持 /api/info 返回 feature.ready=true 且 WebSocket/SSE/上传全部正常",
        summary="根据首轮验收失败结果调整 API 功能就绪需求",
        affected_paths=("api/feature.json",),
        changes=(
            WorkItemChange(
                key="solo",
                action="modify",
                goal="更新 api/feature.json 使 feature.ready 为 true",
            ),
        ),
    )
    rev_res = hub.tasks.revise_work_plan(hub.actor, task_id, rev_req, idempotency_key="pv-revise-req")
    assert rev_res.status_code == 200, rev_res.body
    task_after_rev = hub.tasks.query(hub.actor, task_id)
    assert task_after_rev.input_validity_revision == 2, task_after_rev.input_validity_revision

    with UnitOfWork(hub.api.control) as uow:
        input_key_v2 = uow.connection.scalar(select(task_inputs.c.input_set_key).where(
            task_inputs.c.task_id == task_id,
            task_inputs.c.input_validity_revision == 2,
        ))
        input_v2 = read_registered_reference(uow.connection, project_id, input_key_v2).reference
        decl_v2 = read_declaration(uow.connection, read_task(uow.connection, task_id))

    # 5. 候选 v2：修复 api/feature.json -> 真实构建 -> 全部自定义验收通过 + 生成 Markdown 报告
    fixed_feature = json.dumps({"ready": True, "version": "1.0.1-fixed"}, indent=2).encode("utf-8") + b"\n"
    _, snap_v2 = _materialize_and_edit_candidate(
        hub, worker, registry, task_id, input_v2,
        {"api/feature.json": fixed_feature},
        tag="cb-v2",
        workspace_id=ws_id,
    )
    entry_v2 = merges.enqueue(
        hub.actor, task_id,
        EnqueueMergeRequest(**guard(hub.tasks.query(hub.actor, task_id)), candidate_id=snap_v2.candidate_id),
        idempotency_key="pv-enq-v2",
    )
    prep_v2 = execute_merge(worker, "merge-prepare-" + entry_v2.attempt_id)
    assert prep_v2["state"] == "awaiting_evidence", prep_v2
    entry_v2 = merges.query(hub.actor, entry_v2.entry_id).entry

    build_v2_id, bview_v2 = _real_build_integration_snapshot(
        hub, worker, registry, cleaner, task_id, entry_v2, input_v2, decl_v2.acceptance_assets_ref, tag="cb-v2",
    )
    cand_v2, pub_v2, ephemeral_probe = _run_real_candidate_verification(
        hub, worker, registry, cleaner, task_id, build_v2_id, bview_v2, entry_v2, run_id="pv-ver-v2",
    )
    rep_v2 = pub_v2.view.report
    assert pub_v2.view.usable and rep_v2.evidence.result == "passed", rep_v2
    assert set(rep_v2.passed_check_ids) == {"e2e.full_flow", "web.home", "api.feature_ready", "api.service_list"}
    assert "# 正式验收报告" in pub_v2.markdown
    assert "`e2e.full_flow`" in pub_v2.markdown and "`api.feature_ready`" in pub_v2.markdown

    # 6. 真实预览启动 + 现代 Web 反代全链路实测（WebSocket/SSE/1.6MiB上传/413/OAuth302/CSP/非root密钥/revoke强断）
    preview_summary = _run_live_preview_verification(
        hub, worker, registry, cleaner, project_id, task_id, cand_v2, bview_v2,
        env_binding_id,
    )

    # 7. 审查并合入目标分支 refs/heads/main，校验真实三方合并提交的作者与真实 UTC 时间戳
    review_v2 = merges.review(
        hub.actor, entry_v2.entry_id,
        ReviewMergeRequest(
            **guard(hub.tasks.query(hub.actor, task_id)),
            attempt_id=entry_v2.attempt_id,
            verification_report_id=rep_v2.report_id,
            conclusion="approved",
            reason="全部通用自定义验收与现代 Web 预览联调通过",
        ),
        idempotency_key="pv-review-v2",
    )
    assert review_v2.conclusion == "approved"
    adv_v2 = merges.advance(
        hub.actor, entry_v2.entry_id,
        AdvanceMergeRequest(
            **guard(hub.tasks.query(hub.actor, task_id)),
            attempt_id=entry_v2.attempt_id,
            action="merge",
            verification_report_id=rep_v2.report_id,
        ),
        idempotency_key="pv-merge-v2",
    )
    assert adv_v2.state == "applying"
    applied_v2 = execute_merge(worker, "merge-apply-" + entry_v2.attempt_id)
    assert applied_v2["state"] == "merged", applied_v2

    # 核对托管裸仓合并提交的真实作者与真实 UTC 时间戳（非 1970 年 0 +0000）
    with registry.admit(0) as storage, worker._git_for_source(storage, entry_v2.source) as git:
        new_tip = MergeGitStore(git).current_tip(entry_v2.source)
        bare_path = storage.git_root / managed_repository_slot(entry_v2.source)
    raw_commit = subprocess.check_output(["git", "cat-file", "-p", new_tip], cwd=bare_path, encoding="utf-8")
    parents = [line for line in raw_commit.splitlines() if line.startswith("parent ")]
    author_line = next(line for line in raw_commit.splitlines() if line.startswith("author "))
    assert len(parents) == 2, parents
    author_ts = int(author_line.rsplit(" ", 2)[1])
    now_ts = int(datetime.now(UTC).timestamp())
    assert abs(now_ts - author_ts) < 300, f"合入提交时间戳不是真实 UTC 时间: {author_line}"
    assert "@users.cloudhelm.local" in author_line, author_line

    # 确认临时测试容器 run_ephemeral_command 正常读取 /workspace 并跑通 E2E（Bug 1 回归断言）
    assert ephemeral_probe is not None and ephemeral_probe.get("returncode") == 0, (
        f"run_ephemeral_command 失败: rc={ephemeral_probe.get('returncode') if ephemeral_probe else None}, "
        f"stderr={(ephemeral_probe.get('stderr') or b'').decode('utf-8', errors='replace') if ephemeral_probe else ''}"
    )

    # 确认 ProjectPreviewConfig 支持直接传入 ProjectPreviewEntry 模型实例构造（Bug 5 回归断言）
    from packages.contracts.projects.descriptor import ProjectPreviewConfig, ProjectPreviewEntry
    cfg_from_obj = ProjectPreviewConfig(
        mode="web_http",
        entries=(ProjectPreviewEntry(name="web", service="web", container_port=8080, mode="web_http"),),
    )
    assert cfg_from_obj.entry_service == "web" and cfg_from_obj.container_port == 8080

    return {
        "elapsed_s": round(time.perf_counter() - t0, 2),
        "v1_failed_checks": list(rep_v1.failed_check_ids),
        "rework_attributed_targets": list(attributed_targets),
        "input_validity_revision_after_change": task_after_rev.input_validity_revision,
        "v2_passed_checks": list(rep_v2.passed_check_ids),
        "markdown_report_bytes": len(pub_v2.markdown.encode("utf-8")),
        "ephemeral_command_passed": True,
        "preview": preview_summary,
        "merged_commit": new_tip[:12],
        "merged_author_ts": author_ts,
    }


# ==============================================================================
# Part 2：Step 2.2 专项全覆盖（acceptance=none / 双分支 / 多提交 / Monorepo / 分页与分批失效）
# ==============================================================================

def _register_fast_build(hub, task_id: str, entry: MergeQueueEntry, input_set_ref, acceptance_assets_ref, *, tag: str):
    """为 Step 2.2 流程登记契约合法的构建意图、制品内容与执行观测（聚焦控制面与 Git 逻辑，无需重复拉起 Buildx）。"""
    from modules.integration.merge_builds import read_snapshot_bytes

    with UnitOfWork(hub.api.control) as uow:
        attempt = read_attempt(uow.connection, entry.attempt_id)
    assert attempt is not None and attempt.snapshot is not None
    with hub.eng.registry.admit(0) as storage:
        files = read_snapshot_bytes(hub.eng, storage, entry, attempt.snapshot)
    definition = _ENG_DEF_MOD.definition_for_candidate(files, acceptance_assets_ref, platform="linux/amd64")

    builds_app = BuildApplication(hub.api.normal, hub.api.control)
    task_view = hub.tasks.query(hub.actor, task_id)
    acc = builds_app.request(
        hub.actor, task_view.project_id,
        RequestBuildRequest(
            source_kind="candidate",
            task_id=task_id,
            **guard(task_view),
            candidate_id=attempt.snapshot.candidate_id,
            input_set_ref=input_set_ref,
            definition=definition,
        ),
        idempotency_key=f"fast-build-{tag}",
    )
    assert acc.status_code == 202, acc.body
    op_id = acc.body.operation_id
    with UnitOfWork(hub.worker.normal) as uow:
        _, record = read_build_intent(uow.connection, op_id)
        now = datetime.now(UTC)
        artifacts = []
        exec_artifacts = []
        for role in record.fixed_inputs.definition.output_roles:
            arch_dig = _sha(f"arch:{op_id}:{role}")
            man_dig = _sha(f"man:{op_id}:{role}")
            cfg_dig = _sha(f"cfg:{op_id}:{role}")
            sid = "oci-" + arch_dig[7:]
            artifacts.append(BuildArtifactRecord(
                role=role, storage_id=sid,
                content_ref=EngineeringRef(
                    kind="artifact", object_id=sid, revision="artifact-content-r1",
                    authority="artifacts", digest=arch_dig, digest_algorithm="sha256",
                ),
                archive_digest=arch_dig, archive_bytes=1024, platform="linux/amd64",
                manifest_digest=man_dig, config_digest=cfg_dig, image_id=cfg_dig,
            ))
            exec_artifacts.append(BuildExecutionArtifact(
                role=role, storage_id=sid, manifest_digest=man_dig,
                config_digest=cfg_dig, loaded_image_id=cfg_dig,
                docker_identity_kind="oci_config", platform="linux/amd64",
            ))
        register_verified_build_content(
            uow, op_id,
            _VerifiedBuildContent(
                operation_id=op_id, build_input_digest=record.build_input_digest,
                artifacts=tuple(artifacts), observed_at=now, _proof=_CONTENT_PROOF,
            ),
        )
        mref = EngineeringRef(
            kind="method", object_id="fast-s22-method", revision="1",
            authority="execution", digest=_sha("fast-s22-method"), digest_algorithm="sha256",
        )
        register_verified_build_observation(
            uow, op_id,
            _VerifiedBuildObservation(
                observation=BuildExecutionObservation(
                    observation_id="obs-" + uuid4().hex,
                    operation_id=op_id,
                    request_digest=record.request_digest,
                    build_input_digest=record.build_input_digest,
                    executor_instance_id="fast-s22",
                    executor_generation=1,
                    closure="ended_reconciled",
                    exit_code=0,
                    artifacts=tuple(exec_artifacts),
                    method_ref=mref,
                    observed_at=now,
                ),
                _proof=_EXECUTION_PROOF,
            ),
        )
    return op_id, builds_app.query(hub.actor, task_view.project_id, op_id)


def _part2_acceptance_none_lifecycle(hub, worker, registry: _PreviewRegistry, runtime_dir: Path) -> dict:
    """验收 acceptance.mode == 'none' 项目完整闭环（零伪造验收报告，仅凭 build_operation_id 完结全链路）。"""
    project_id = "worker-cli"
    repo = runtime_dir / "worker-cli-origin"
    repo.mkdir(mode=0o700)
    compose = """name: worker-cli
services:
  worker:
    build: ./worker
    networks: [application]
    restart: unless-stopped
networks:
  application:
    internal: true
"""
    descriptor = {
        "schema_revision": "project-descriptor-r2",
        "project_kind": "cli-worker",
        "compose_path": "compose.yaml",
        "entry_service": "worker",
        "services": {
            "worker": {
                "build": {"context": "worker", "dockerfile": "Dockerfile"},
                "ports": [],
            },
        },
        "preview": {"mode": "none"},
        "acceptance": {"mode": "none"},
        "mutable_path_globs": ["worker/**"],
    }
    (repo / "compose.yaml").write_text(compose, encoding="utf-8", newline="\n")
    (repo / "cloudhelm.project.json").write_text(json.dumps(descriptor, indent=2) + "\n", encoding="utf-8", newline="\n")
    (repo / "worker").mkdir()
    (repo / "worker" / "Dockerfile").write_text(
        f"FROM {PYTHON_BASE_IMAGE}\nWORKDIR /app\nCOPY main.py /app/main.py\nCMD [\"python3\", \"/app/main.py\"]\n",
        encoding="utf-8", newline="\n",
    )
    (repo / "worker" / "main.py").write_text("print('worker v1')\n", encoding="utf-8", newline="\n")
    _git(repo, "init", "--quiet", "--initial-branch=main")
    _git(repo, "add", ".")
    _git(repo, "commit", "--quiet", "-m", "feat: init acceptance-none worker project")

    ProjectApplication(hub.api.normal).create_project(
        hub.actor, CreateProjectApiRequest(project_id=project_id, name="无独立验收 Worker 项目"),
        idempotency_key="s22-proj-none",
    )
    sources = SourceImportApplication(hub.api.normal, hub.api.control)
    imp = sources.import_git_repository(
        hub.actor, project_id,
        ImportGitSourceRequest(
            expected_project_revision=_project_revision(hub.api.normal, project_id),
            repository_url="https://example.invalid/worker-cli.git",
            git_ref="main",
            target_branch="refs/heads/main",
        ),
        idempotency_key="s22-imp-none",
    )
    with _patch_local_git_fetch(repo):
        assert worker.source_import(imp.body.operation_id)["state"] == "registered"
    source_ref = sources.query(hub.actor, project_id, imp.body.operation_id).registration.source_ref

    with patch.object(_ENG_REGISTRY_MOD, "EngineeringRegistry", return_value=registry):
        created = _create_ready_task(
            hub, project_id,
            CreateProjectTask(
                title="Worker 升级（acceptance.mode=none）",
                goal="更新 worker/main.py 输出版本，不生成伪造验收报告直接走人测产物核验并完成任务",
                budget={"amount": "5", "currency": "USD"},
                expected_project_revision=_project_revision(hub.api.normal, project_id),
                source_ref=source_ref,
                writable_globs=("worker/**",),
                resource_policy="project-development",
                human_test="required",
            ),
            "s22-task-none",
        )
    task_id = created.task.task_id
    input_ref = created.input_set_ref
    with UnitOfWork(hub.api.control) as uow:
        decl = read_declaration(uow.connection, read_task(uow.connection, task_id))

    _, snap = _materialize_and_edit_candidate(
        hub, worker, registry, task_id, input_ref,
        {"worker/main.py": b"print('worker v2 upgraded')\n"},
        tag="s22-none",
    )
    merges = hub.merges
    entry = merges.enqueue(
        hub.actor, task_id,
        EnqueueMergeRequest(**guard(hub.tasks.query(hub.actor, task_id)), candidate_id=snap.candidate_id),
        idempotency_key="s22-enq-none",
    )
    assert entry.acceptance_mode == "none"
    assert execute_merge(worker, "merge-prepare-" + entry.attempt_id)["state"] == "awaiting_evidence"
    entry = merges.query(hub.actor, entry.entry_id).entry

    build_op_id, bview = _register_fast_build(
        hub, task_id, entry, input_ref, decl.acceptance_assets_ref, tag="s22-none",
    )
    qview = merges.query(hub.actor, entry.entry_id)
    assert qview.eligible_report_ids == () and build_op_id in qview.eligible_build_operation_ids

    # 仅凭 build_operation_id 审查并合入
    rev = merges.review(
        hub.actor, entry.entry_id,
        ReviewMergeRequest(
            **guard(hub.tasks.query(hub.actor, task_id)),
            attempt_id=entry.attempt_id,
            build_operation_id=build_op_id,
            conclusion="approved",
            reason="acceptance.mode=none 凭构建证据批准合入",
        ),
        idempotency_key="s22-rev-none",
    )
    assert rev.verification_report_id is None and rev.build_operation_id == build_op_id

    adv = merges.advance(
        hub.actor, entry.entry_id,
        AdvanceMergeRequest(
            **guard(hub.tasks.query(hub.actor, task_id)),
            attempt_id=entry.attempt_id,
            action="merge",
            build_operation_id=build_op_id,
        ),
        idempotency_key="s22-merge-none",
    )
    assert adv.state == "applying"
    assert execute_merge(worker, "merge-apply-" + entry.attempt_id)["state"] == "merged"
    merged_entry = merges.query(hub.actor, entry.entry_id).entry

    # 确认全库对该任务零 verification.reported 伪造验收报告
    with hub.api.control.connect() as db:
        fake_reports = db.scalars(select(event_log.c.event_id).where(
            event_log.c.project_id == project_id,
            event_log.c.event_type == "verification.reported",
            event_log.c.payload["task_id"].astext == task_id,
        )).all()
    assert fake_reports == [], f"acceptance.mode=none 不应生成任何验收报告: {fake_reports}"

    # 验证 HTTP GET /api/tasks/{task_id}/human-test-options 在 acceptance.mode=none 下返回可测候选（Bug 2 回归断言）
    api_app = importlib.import_module("services.hub-api.app").create_app()
    previews_stub = PreviewEnvironmentApplication(hub.api.normal, hub.api.control, load_installation=False)
    human_tests = HumanTestApplication(
        hub.api.normal, hub.api.control,
        prepare=None, readiness=previews_stub.readiness, stop=None,
        can_renew=None, create_repair=None, preview_blocker=previews_stub.start_blocker,
    )
    api_app.state.runtime = SimpleNamespace(
        pools=hub.api, client=hub.client, tasks=hub.tasks, agents=hub.agents,
        human_tests=human_tests, preview_environments=previews_stub,
        previews=PreviewAccessApplication(hub.api.normal, hub.api.control),
    )
    auth_mod = importlib.import_module("services.hub-api.auth")
    api_app.dependency_overrides[auth_mod.normal_actor] = api_app.dependency_overrides[auth_mod.control_actor] = lambda: hub.actor
    with closing(TestClient(api_app)) as http:
        opt_resp = http.get(f"/api/tasks/{task_id}/human-test-options")
        assert opt_resp.status_code == 200, opt_resp.text
        opt_json = opt_resp.json()
        assert opt_json["unavailable_reason"] is None, opt_json
        assert len(opt_json["candidates"]) == 1, opt_json
        opt_cand = opt_json["candidates"][0]
        assert opt_cand["candidate_id"] == bview.record.fixed_inputs.candidate.candidate_id, opt_cand
        assert opt_cand["build_operation_id"] == build_op_id, opt_cand
        assert opt_cand["verification_report_ref"] is None, opt_cand
        assert opt_cand["verification_mode"] == "artifact_review", opt_cand

    # 直接通过 HumanTestApplication.start 走通 artifact_review 人工测试 -> conclude(passed)
    with UnitOfWork(hub.api.control) as uow:
        profile = describe_preview_profile(uow.connection, SimpleNamespace(build_operation_id=build_op_id))
        acceptance_reg = read_registered_reference(uow.connection, project_id, decl.acceptance_assets_ref)
        proj = build_completion_projection(bview, merged_entry, acceptance_reg)
    assert profile.mode == "none"

    ht_start = human_tests.start(
        hub.actor, task_id,
        StartHumanTestRequest(
            **guard(hub.tasks.query(hub.actor, task_id)),
            candidate_id=bview.record.fixed_inputs.candidate.candidate_id,
            tester_id=hub.actor.principal.subject_id,
            test_config_ref=profile.test_config_ref,
            dataset_ref=profile.dataset_ref,
        ),
        idempotency_key="s22-ht-start",
    )
    sess = ht_start.session
    assert sess.verification_mode == "artifact_review"
    assert sess.verification_report_ref is None and sess.build_evidence_ref == proj.evidence_ref
    assert sess.passed_check_ids == (BUILD_VERIFIED_CHECK_ID,)

    ht_done = human_tests.conclude(
        hub.actor, sess.session_id,
        HumanTestConclusionRequest(
            **guard(hub.tasks.query(hub.actor, task_id)),
            expected_session_revision=sess.revision,
            conclusion="passed",
        ),
        idempotency_key="s22-ht-pass",
    )
    assert ht_done.session.state == "completed" and ht_done.session.conclusion.conclusion == "passed"

    # 接受工作项（仅凭 build_operation_id）并完成任务生成 TaskCompletionReport
    tview = hub.tasks.query(hub.actor, task_id)
    wi = tview.work_items[0]
    acc_wi = hub.tasks.accept_work_item(
        hub.actor, task_id,
        AcceptWorkItemResultRequest(
            **guard(tview),
            work_item_id=wi.work_item_id,
            expected_work_item_revision=wi.revision,
            expected_candidate_id=snap.candidate_id,
            report_id=None,
            build_operation_id=build_op_id,
            input_set_ref=proj.input_set_ref,
        ),
        idempotency_key="s22-accept-wi",
    )
    assert acc_wi.status_code == 200, acc_wi.body

    comp = hub.tasks.complete(
        hub.actor, task_id,
        CompleteTaskRequest(**guard(hub.tasks.query(hub.actor, task_id))),
        idempotency_key="s22-complete",
    )
    assert comp.status_code == 200, comp.body
    done_view = hub.tasks.query(hub.actor, task_id)
    assert done_view.state == "completed" and done_view.completion_report_id is not None
    report = hub.tasks.report(hub.actor, task_id)
    assert report.basis.required_check_ids == (BUILD_VERIFIED_CHECK_ID,)
    assert report.basis.human_test.conclusion == "passed"
    assert proj.evidence_ref in report.basis.required_evidence_refs

    return {
        "task_id": task_id,
        "completion_report_id": done_view.completion_report_id,
        "fake_verification_reports": 0,
        "human_test_mode": sess.verification_mode,
        "http_options_returned_candidate": True,
    }


def _part2_dual_branch_multi_commit_monorepo(hub, worker, registry: _PreviewRegistry, runtime_dir: Path) -> dict:
    """验证同项目双分支并发排队、多提交历史合并、双父合并提交与 Monorepo source_prefix 合并/外部冲突归类。"""
    # --- A. 同项目双分支（main + release/v1）并发独立排队 ---
    project_id = "dual-branch-app"
    repo = runtime_dir / "dual-branch-origin"
    repo.mkdir(mode=0o700)
    compose = """name: dual-branch
services:
  app:
    build: ./app
    networks: [application]
    restart: unless-stopped
networks:
  application:
    internal: true
"""
    descriptor = {
        "schema_revision": "project-descriptor-r2",
        "project_kind": "cli-worker",
        "compose_path": "compose.yaml",
        "entry_service": "app",
        "services": {"app": {"build": {"context": "app", "dockerfile": "Dockerfile"}}},
        "preview": {"mode": "none"},
        "acceptance": {"mode": "none"},
        "mutable_path_globs": ["app/**"],
    }
    (repo / "compose.yaml").write_text(compose, encoding="utf-8", newline="\n")
    (repo / "cloudhelm.project.json").write_text(json.dumps(descriptor, indent=2) + "\n", encoding="utf-8", newline="\n")
    (repo / "app").mkdir()
    (repo / "app" / "Dockerfile").write_text(f"FROM {PYTHON_BASE_IMAGE}\nCMD [\"python3\", \"-c\", \"pass\"]\n", encoding="utf-8")
    (repo / "app" / "main.py").write_text("VERSION = '1.0'\n", encoding="utf-8", newline="\n")
    _git(repo, "init", "--quiet", "--initial-branch=main")
    _git(repo, "add", ".")
    _git(repo, "commit", "--quiet", "-m", "init dual branch repo")
    base_commit = _git(repo, "rev-parse", "HEAD")

    ProjectApplication(hub.api.normal).create_project(
        hub.actor, CreateProjectApiRequest(project_id=project_id, name="双分支并发队列项目"),
        idempotency_key="s22-proj-dual",
    )
    sources = SourceImportApplication(hub.api.normal, hub.api.control)
    imp = sources.import_git_repository(
        hub.actor, project_id,
        ImportGitSourceRequest(
            expected_project_revision=_project_revision(hub.api.normal, project_id),
            repository_url="https://example.invalid/dual-branch.git",
            git_ref="main",
            target_branch="refs/heads/main",
        ),
        idempotency_key="s22-imp-dual",
    )
    with _patch_local_git_fetch(repo):
        assert worker.source_import(imp.body.operation_id)["state"] == "registered"
    src_reg = sources.query(hub.actor, project_id, imp.body.operation_id).registration
    source_obj = src_reg.source_record.source

    # 在托管裸仓同时创建 refs/heads/release/v1 指向同一初始提交
    with registry.admit(0) as storage:
        bare_path = storage.git_root / managed_repository_slot(source_obj)
        subprocess.run(["git", "update-ref", "refs/heads/release/v1", base_commit], cwd=bare_path, check=True)

    with patch.object(_ENG_REGISTRY_MOD, "EngineeringRegistry", return_value=registry):
        task_main = _create_ready_task(
            hub, project_id,
            CreateProjectTask(
                title="Main 分支任务", goal="更新 main 分支版本",
                budget={"amount": "2", "currency": "USD"},
                expected_project_revision=_project_revision(hub.api.normal, project_id),
                source_ref=src_reg.source_ref, writable_globs=("app/**",),
                resource_policy="project-development", human_test="disabled",
                target_branch="refs/heads/main",
            ),
            "s22-task-main",
        )
        task_rel = _create_ready_task(
            hub, project_id,
            CreateProjectTask(
                title="Release/v1 分支任务", goal="更新 release/v1 分支版本",
                budget={"amount": "2", "currency": "USD"},
                expected_project_revision=_project_revision(hub.api.normal, project_id),
                source_ref=src_reg.source_ref, writable_globs=("app/**",),
                resource_policy="project-development", human_test="disabled",
                target_branch="refs/heads/release/v1",
            ),
            "s22-task-rel",
        )

    _, snap_main = _materialize_and_edit_candidate(
        hub, worker, registry, task_main.task.task_id, task_main.input_set_ref,
        {"app/main.py": b"VERSION = '2.0-main'\n"}, tag="dual-main",
    )
    _, snap_rel = _materialize_and_edit_candidate(
        hub, worker, registry, task_rel.task.task_id, task_rel.input_set_ref,
        {"app/main.py": b"VERSION = '1.1-release'\n"}, tag="dual-rel",
    )

    merges = hub.merges

    entry_main = merges.enqueue(
        hub.actor, task_main.task.task_id,
        EnqueueMergeRequest(
            **guard(hub.tasks.query(hub.actor, task_main.task.task_id)),
            candidate_id=snap_main.candidate_id,
        ),
        idempotency_key="s22-enq-main",
    )
    entry_rel = merges.enqueue(
        hub.actor, task_rel.task.task_id,
        EnqueueMergeRequest(
            **guard(hub.tasks.query(hub.actor, task_rel.task.task_id)),
            candidate_id=snap_rel.candidate_id,
        ),
        idempotency_key="s22-enq-rel",
    )
    # 两个分支各自都是 #1 队首，互不阻塞！
    q_main = merges.query(hub.actor, entry_main.entry_id)
    q_rel = merges.query(hub.actor, entry_rel.entry_id)
    assert q_main.queue_rank == 1 and q_main.is_head is True, q_main
    assert q_rel.queue_rank == 1 and q_rel.is_head is True, q_rel
    assert entry_main.source.target_branch == "refs/heads/main"
    assert entry_rel.source.target_branch == "refs/heads/release/v1"

    # 先对 release/v1 准备并合入，完全不需等待 main 出队
    assert execute_merge(worker, "merge-prepare-" + entry_rel.attempt_id)["state"] == "awaiting_evidence"
    entry_rel = merges.query(hub.actor, entry_rel.entry_id).entry
    with UnitOfWork(hub.api.control) as uow:
        decl_rel = read_declaration(uow.connection, read_task(uow.connection, task_rel.task.task_id))
    bld_rel, _ = _register_fast_build(
        hub, task_rel.task.task_id, entry_rel, task_rel.input_set_ref, decl_rel.acceptance_assets_ref, tag="dual-rel",
    )
    merges.advance(
        hub.actor, entry_rel.entry_id,
        AdvanceMergeRequest(
            **guard(hub.tasks.query(hub.actor, task_rel.task.task_id)),
            attempt_id=entry_rel.attempt_id, action="merge", build_operation_id=bld_rel,
        ),
        idempotency_key="s22-apply-rel",
    )
    assert execute_merge(worker, "merge-apply-" + entry_rel.attempt_id)["state"] == "merged"

    # 再合入 main
    assert execute_merge(worker, "merge-prepare-" + entry_main.attempt_id)["state"] == "awaiting_evidence"
    entry_main = merges.query(hub.actor, entry_main.entry_id).entry
    with UnitOfWork(hub.api.control) as uow:
        decl_main = read_declaration(uow.connection, read_task(uow.connection, task_main.task.task_id))
    bld_main, _ = _register_fast_build(
        hub, task_main.task.task_id, entry_main, task_main.input_set_ref, decl_main.acceptance_assets_ref, tag="dual-main",
    )
    merges.advance(
        hub.actor, entry_main.entry_id,
        AdvanceMergeRequest(
            **guard(hub.tasks.query(hub.actor, task_main.task.task_id)),
            attempt_id=entry_main.attempt_id, action="merge", build_operation_id=bld_main,
        ),
        idempotency_key="s22-apply-main",
    )
    assert execute_merge(worker, "merge-apply-" + entry_main.attempt_id)["state"] == "merged"

    main_content = subprocess.check_output(["git", "show", "refs/heads/main:app/main.py"], cwd=bare_path, encoding="utf-8")
    rel_content = subprocess.check_output(["git", "show", "refs/heads/release/v1:app/main.py"], cwd=bare_path, encoding="utf-8")
    assert "2.0-main" in main_content and "1.1-release" in rel_content

    # --- B. 多提交历史合并（3 连提交）+ 双父合并提交 ---
    git_dir = runtime_dir / "s22-bare-git"
    git_dir.mkdir(mode=0o700)
    work = runtime_dir / "s22-work"
    work.mkdir(mode=0o700)
    (work / "README.md").write_text("root\n", encoding="utf-8")
    (work / "shared").mkdir()
    (work / "shared" / "outside.txt").write_text("outside-v1\n", encoding="utf-8")
    (work / "packages" / "app").mkdir(parents=True)
    (work / "packages" / "app" / "core.py").write_text("VAL = 1\n", encoding="utf-8")
    (work / "packages" / "app" / "extra.py").write_text("EXTRA = 'a'\n", encoding="utf-8")
    _git(work, "init", "--quiet", "--initial-branch=main")
    _git(work, "add", ".")
    _git(work, "commit", "--quiet", "-m", "base")
    root_base = _git(work, "rev-parse", "HEAD")

    # 1) 多提交链：base -> c1 -> c2 -> c3
    _git(work, "checkout", "-q", "-b", "multi-commit", root_base)
    for idx in (1, 2, 3):
        (work / "packages" / "app" / f"step_{idx}.py").write_text(f"STEP = {idx}\n", encoding="utf-8")
        _git(work, "add", ".")
        _git(work, "commit", "--quiet", "-m", f"step {idx}")
    multi_commit_tip = _git(work, "rev-parse", "HEAD")

    # 2) 双父合并提交：side_a + side_b -> merge_commit (2 parents)
    _git(work, "checkout", "-q", "-b", "side-a", root_base)
    (work / "packages" / "app" / "side_a.py").write_text("A = 1\n", encoding="utf-8")
    _git(work, "add", ".")
    _git(work, "commit", "--quiet", "-m", "side a")
    side_a = _git(work, "rev-parse", "HEAD")

    _git(work, "checkout", "-q", "-b", "side-b", root_base)
    (work / "packages" / "app" / "side_b.py").write_text("B = 2\n", encoding="utf-8")
    _git(work, "add", ".")
    _git(work, "commit", "--quiet", "-m", "side b")
    _git(work, "merge", "--quiet", "--no-ff", "-m", "merge side-a into side-b", side_a)
    two_parent_commit = _git(work, "rev-parse", "HEAD")
    parent_list = _git(work, "rev-list", "--parents", "-n", "1", two_parent_commit).split()[1:]
    assert len(parent_list) == 2, parent_list

    # 3) Monorepo source_prefix 内部冲突与外部冲突分支
    _git(work, "checkout", "-q", "main")
    (work / "shared" / "outside.txt").write_text("outside-main-edit\n", encoding="utf-8")
    (work / "packages" / "app" / "core.py").write_text("VAL = 99\n", encoding="utf-8")
    _git(work, "add", ".")
    _git(work, "commit", "--quiet", "-m", "main diverged")
    main_diverged = _git(work, "rev-parse", "HEAD")

    _git(work, "checkout", "-q", "-b", "mono-clean", main_diverged)
    (work / "packages" / "app" / "extra.py").write_text("EXTRA = 'mono-clean'\n", encoding="utf-8")
    _git(work, "add", ".")
    _git(work, "commit", "--quiet", "-m", "mono clean change")
    mono_clean_commit = _git(work, "rev-parse", "HEAD")

    _git(work, "checkout", "-q", "-b", "mono-inside-conflict", root_base)
    (work / "packages" / "app" / "core.py").write_text("VAL = 777\n", encoding="utf-8")
    _git(work, "add", ".")
    _git(work, "commit", "--quiet", "-m", "inside prefix conflict")
    mono_inside_conflict = _git(work, "rev-parse", "HEAD")

    _git(work, "checkout", "-q", "-b", "mono-outside-conflict", root_base)
    (work / "shared" / "outside.txt").write_text("outside-cand-conflict\n", encoding="utf-8")
    (work / "packages" / "app" / "extra.py").write_text("EXTRA = 'from-outside-conflict'\n", encoding="utf-8")
    _git(work, "add", ".")
    _git(work, "commit", "--quiet", "-m", "outside prefix conflict")
    mono_outside_conflict = _git(work, "rev-parse", "HEAD")

    # 将该仓库镜像到 GitObjectStore 托管裸仓，并用 MergeGitStore 直接核验
    def _seed_managed_bare(dest: Path, src_repo: Path) -> None:
        dest.mkdir(mode=0o700, parents=True, exist_ok=True)
        subprocess.run(["git", "init", "--quiet", "--bare", str(dest)], check=True)
        subprocess.run(
            ["git", "fetch", "--quiet", str(src_repo), "refs/heads/*:refs/heads/*"],
            cwd=dest, check=True,
        )
        (dest / "config").write_text(
            "[core]\n\trepositoryformatversion = 0\n\tfilemode = true\n\tbare = true\n",
            encoding="utf-8",
            newline="\n",
        )
        for p in [dest, *dest.rglob("*")]:
            if p.is_symlink():
                continue
            p.chmod(0o700 if p.is_dir() else 0o600)

    with closing(GitObjectStore(git_dir)) as git_store:
        root_source = RegisteredGitSource(
            project_id="git-s22", source_id="src-root", source_revision=1,
            kind="managed_bare", object_format="sha1",
            target_branch="refs/heads/main", source_prefix="", access_mode="read_write",
        )
        mono_source = RegisteredGitSource(
            project_id="git-s22", source_id="src-mono", source_revision=1,
            kind="managed_bare", object_format="sha1",
            target_branch="refs/heads/main", source_prefix="packages/app", access_mode="read_write",
        )
        root_bare = git_dir / managed_repository_slot(root_source)
        mono_bare = git_dir / managed_repository_slot(mono_source)
        for src, dest in ((root_source, root_bare), (mono_source, mono_bare)):
            _seed_managed_bare(dest, work)
            git_store.register_source(src)

        merge_git = MergeGitStore(git_store)
        # 校验多提交历史合并（3 连提交）
        p_multi = merge_git.prepare(root_source, "op-multi-commit", multi_commit_tip)
        assert p_multi.state == "prepared" and p_multi.integrated_commit is not None, p_multi
        assert merge_git.apply(root_source, "op-multi-commit", p_multi.base_commit, p_multi.integrated_commit) == "merged"
        for idx in (1, 2, 3):
            out = subprocess.check_output(
                ["git", "show", f"refs/heads/main:packages/app/step_{idx}.py"],
                cwd=root_bare, encoding="utf-8",
            )
            assert f"STEP = {idx}" in out

        # 校验双父合并提交合并
        p_two = merge_git.prepare(root_source, "op-two-parent", two_parent_commit)
        assert p_two.state == "prepared" and p_two.integrated_commit is not None, p_two
        assert merge_git.apply(root_source, "op-two-parent", p_two.base_commit, p_two.integrated_commit) == "merged"
        assert "A = 1" in subprocess.check_output(
            ["git", "show", "refs/heads/main:packages/app/side_a.py"],
            cwd=root_bare, encoding="utf-8",
        )
        assert "B = 2" in subprocess.check_output(
            ["git", "show", "refs/heads/main:packages/app/side_b.py"],
            cwd=root_bare, encoding="utf-8",
        )

        # 校验 Monorepo source_prefix 正常合并 + 内部冲突 + 外部冲突归类
        p_mono_ok = merge_git.prepare(mono_source, "op-mono-ok", mono_clean_commit)
        assert p_mono_ok.state == "prepared" and p_mono_ok.integrated_commit is not None, p_mono_ok
        assert merge_git.apply(mono_source, "op-mono-ok", p_mono_ok.base_commit, p_mono_ok.integrated_commit) == "merged"
        assert "outside-main-edit" in subprocess.check_output(
            ["git", "show", "refs/heads/main:shared/outside.txt"],
            cwd=mono_bare, encoding="utf-8",
        )

        p_mono_in = merge_git.prepare(mono_source, "op-mono-in", mono_inside_conflict)
        assert p_mono_in.state == "conflict" and p_mono_in.reason_code == "git_conflict", p_mono_in
        assert p_mono_in.conflict_paths == ("core.py",), p_mono_in.conflict_paths

        p_mono_out = merge_git.prepare(mono_source, "op-mono-out", mono_outside_conflict)
        assert p_mono_out.state == "conflict" and p_mono_out.reason_code == "git_conflict_outside_prefix", p_mono_out

    return {
        "dual_branch_both_head": True,
        "multi_commit_merged": True,
        "two_parent_merged": True,
        "monorepo_clean_merged": True,
        "monorepo_inside_conflict": p_mono_in.reason_code,
        "monorepo_outside_conflict": p_mono_out.reason_code,
    }


def _part2_pagination_and_batched_invalidation(hub, registry: _PreviewRegistry, runtime_dir: Path) -> dict:
    """插入 >130 条 merge_queue 与 >130 条 verification_dependencies，验证游标分页与分批失效无硬上限崩溃。"""
    # 借用已存在的 chatboard 项目与任务
    project_id = "chatboard"
    with UnitOfWork(hub.api.control) as uow:
        existing_entry_raw = uow.connection.scalar(select(merge_queue.c.record_json).where(
            merge_queue.c.project_id == project_id,
        ).limit(1))
        task_id = uow.connection.scalar(select(tasks_table.c.task_id).where(
            tasks_table.c.project_id == project_id,
        ).limit(1))
        decl = read_declaration(uow.connection, read_task(uow.connection, task_id))
    base_entry = MergeQueueEntry.model_validate(existing_entry_raw)

    # 1. 插入 135 条合并队列记录 -> 游标分页全量拉取（不抛 merge_queue_view_too_large）
    extra_count = 135
    with UnitOfWork(hub.api.normal) as uow:
        rows_to_insert = []
        for idx in range(extra_count):
            eid = f"merge-entry-page-{idx:03d}-{token_hex(4)}"
            cloned = base_entry.model_copy(update={
                "entry_id": eid,
                "attempt_id": f"merge-attempt-page-{idx:03d}-{token_hex(4)}",
                "state": "withdrawn",
            })
            rows_to_insert.append(dict(
                entry_id=eid,
                project_id=project_id,
                source_id=cloned.source.source_id,
                target_branch=cloned.source.target_branch,
                task_id=task_id,
                state="withdrawn",
                record_json=cloned.model_dump(mode="json"),
            ))
        uow.connection.execute(insert(merge_queue), rows_to_insert)

    merges = MergeQueueApplication(hub.api.normal, hub.api.control)
    collected_ids: list[str] = []
    page_sizes: list[int] = []
    cursor = None
    expected_total = None
    while True:
        page = merges.list(hub.actor, project_id, state="all", cursor=cursor, limit=50)
        if expected_total is None:
            expected_total = page.total
        assert page.total == expected_total and page.total >= extra_count
        page_sizes.append(len(page.items))
        collected_ids.extend(item.entry_id for item in page.items)
        if not page.has_more:
            assert page.next_cursor is None
            break
        assert page.next_cursor is not None
        cursor = page.next_cursor
    assert len(collected_ids) == expected_total and len(set(collected_ids)) == expected_total
    assert expected_total > 130 and len(page_sizes) >= 3

    # 2. 插入 135 条 verification_dependencies -> invalidate 分批全部失效且 truncated=True
    producer_ref = EngineeringRef(
        kind="artifact", object_id="shared-base-lib", revision="1",
        authority="artifacts", digest=_sha("shared-base-lib-v1"), digest_algorithm="sha256",
    )
    change_ref = decl.source_ref
    producer_key = reference_key(project_id, producer_ref)
    dep_count = 135
    with UnitOfWork(hub.api.normal) as uow:
        seed_event = uow.connection.execute(select(event_log).where(
            event_log.c.project_id == project_id,
            event_log.c.event_type == "verification.reported",
        ).limit(1)).mappings().one()
        ev_rows = []
        dep_rows = []
        for idx in range(dep_count):
            rid = f"verification-batch-{idx:03d}-{token_hex(4)}"
            payload_copy = dict(seed_event["payload"])
            payload_copy["report_id"] = rid
            ev_rows.append(dict(
                event_id=rid,
                command_id=seed_event["command_id"],
                project_id=project_id,
                aggregate_kind=seed_event["aggregate_kind"],
                aggregate_id=rid,
                aggregate_version=seed_event["aggregate_version"],
                event_type="verification.reported",
                schema_version=seed_event["schema_version"],
                payload=payload_copy,
            ))
            dep_rows.append(dict(
                report_id=rid,
                producer_key=producer_key,
                task_id=task_id,
                applicability="valid",
            ))
        uow.connection.execute(insert(event_log), ev_rows)
        uow.connection.execute(insert(verification_dependencies), dep_rows)

    impact_app = VerificationImpactApplication(hub.api.normal)
    impact = impact_app.invalidate(
        hub.actor, project_id,
        DependencyImpactRequest(
            producer_ref=producer_ref,
            change_ref=change_ref,
            reason="upstream_base_image_updated",
        ),
        idempotency_key="s22-batch-invalidate",
    )
    assert impact.truncated is True, impact
    assert impact.total_reports == dep_count, impact
    assert len(impact.report_ids) == 128, len(impact.report_ids)
    with hub.api.control.connect() as db:
        remaining_valid = db.scalars(select(verification_dependencies.c.report_id).where(
            verification_dependencies.c.producer_key == producer_key,
            verification_dependencies.c.applicability != "needs_review",
        )).all()
    assert remaining_valid == [], f"仍有未失效记录: {len(remaining_valid)}"

    return {
        "merge_queue_total_paginated": expected_total,
        "merge_queue_page_sizes": page_sizes,
        "invalidation_total_reports": impact.total_reports,
        "invalidation_sample_len": len(impact.report_ids),
        "invalidation_truncated": impact.truncated,
        "invalidation_remaining_valid": len(remaining_valid),
    }


def main() -> None:
    total_t0 = time.perf_counter()
    cleaner = _PreviewDockerCleaner()
    report: dict[str, object] = {}

    try:
        with (
            patch.object(_DEV_STORAGE_MOD.StorageAdmission, "observe", lambda self: self.snapshot),
            isolated_hub() as (fixture, session),
            services(fixture, session) as hub,
        ):
            registry = _PreviewRegistry(fixture.runtime_dir)
            queue_mod = importlib.import_module("modules.workflow.engineering_enqueuers")
            hub.spaces = WorkspaceApplication(
                hub.api.normal, hub.api.control,
                enqueue_operation=queue_mod.engineering_enqueuer(hub.client, "workspace"),
                runtime_scope_for=workspace_runtime_scope_id,
            )
            hub.merges = MergeQueueApplication(
                hub.api.normal, hub.api.control,
                enqueue_operation=queue_mod.engineering_enqueuer(hub.client, "integration"),
                client=hub.client,
            )
            worker = _ENG_RUNTIME_MOD.EngineeringRuntime(
                hub.worker.normal, hub.worker.control, registry, client=hub.client,
            )
            hub.eng = worker
            try:
                print("[预览与合并验收 / Part 1] 真实多服务交互应用（构建 + 验收失败/归因/需求变更/通过 + 现代 Web 预览代理 + 合入）...", flush=True)
                part_preview = _run_part1(hub, worker, registry, cleaner, fixture.runtime_dir)
                report["part_1_universal_e2e"] = part_preview
                print("  -> PASS", json.dumps(part_preview, ensure_ascii=False), flush=True)

                print("[预览与合并验收 / Part 2.1] acceptance.mode == 'none' 零伪造验收报告全闭环...", flush=True)
                part_none_mode = _part2_acceptance_none_lifecycle(hub, worker, registry, fixture.runtime_dir)
                report["part_2_acceptance_none"] = part_none_mode
                print("  -> PASS", json.dumps(part_none_mode, ensure_ascii=False), flush=True)

                print("[预览与合并验收 / Part 2.2] 双分支并发排队 + 多提交/双父合并 + Monorepo source_prefix...", flush=True)
                part_multi_branch = _part2_dual_branch_multi_commit_monorepo(hub, worker, registry, fixture.runtime_dir)
                report["part_2_git_and_branches"] = part_multi_branch
                print("  -> PASS", json.dumps(part_multi_branch, ensure_ascii=False), flush=True)

                print("[预览与合并验收 / Part 2.3] >130 条合并队列游标分页与 >130 条依赖分批失效...", flush=True)
                part_queue_scale = _part2_pagination_and_batched_invalidation(hub, registry, fixture.runtime_dir)
                report["part_2_scale"] = part_queue_scale
                print("  -> PASS", json.dumps(part_queue_scale, ensure_ascii=False), flush=True)
            finally:
                worker.close()
                registry.close()
                if registry.data_root.exists():
                    for path in [registry.data_root, *sorted(registry.data_root.rglob("*"), reverse=True)]:
                        try:
                            if path.is_dir() and not path.is_symlink():
                                path.chmod(0o700)
                        except OSError:
                            pass
    finally:
        cleanup_summary = cleaner.cleanup()
        report["cleanup"] = cleanup_summary
        report["total_elapsed_s"] = round(time.perf_counter() - total_t0, 2)
        print("[Cleanup]", json.dumps(cleanup_summary, ensure_ascii=False), flush=True)

    print("\n=== 通用预览代理与合并队列端到端验收全部通过 ===")
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
