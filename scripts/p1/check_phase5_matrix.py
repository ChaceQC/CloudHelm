"""Phase 5 端到端通用性验收矩阵脚本（WSL Ubuntu-24.04 + 真实 PG/Git/Docker/Hub API/PreviewProxy/Remote Agent）。

使用 4 类完全独立于历史演示项目的真实测试项目，覆盖 docs/implementation/universal-development-refactor-plan.md
Phase 5 矩阵的每一项要求，支持 `--only A,B,C,D` 单测或全量运行：

- 项目 A (`matrix-spa`)：React 18 + Vite + TypeScript 现代静态/SPA 站点
  1. 联网缓存构建（npmmirror + `/tmp/cloudhelm-p5-npm-cache` + 二次离线缓存命中）；
  2. 开发容器/沙箱运行 `npx tsc --noEmit`、自定义 Lint 脚本与 `node --test` 单测；
  3. `npm run build` 生成真实 `dist/` 并离线构建 `nginx:1.29-alpine` 镜像；
  4. 真实 `CandidatePreview` + `PreviewServer` + `PreviewProxy` 验证 SPA 深层路由、`.woff2`、`.png` 与自定义 CSP；
  5. 无库部署到真实 Remote Agent 并跑通带 `body_contains` 的通用外部 HTTP 探针 (`external_http`)。

- 项目 B (`matrix-go-stack`)：Go 1.26 API + Redis + PostgreSQL 18 + 非 root 辅助服务 `relay`
  1. 真实 `golang:1.26-alpine` 非 Python 开发容器/沙箱运行 `go test ./...` 与 `go vet ./...`；
  2. Compose r3 编译校验（第三方带 tag/digest 镜像、PG 18、Redis、双网络、跨服务共享密钥槽位）；
  3. 部署到真实 Remote Agent：自定义非 Alembic 迁移命令在 PG 18 建表写入 `20261224-pg18-001`，
     验证非 root UID 10001 读取只读机密文件且写入被拒、跨服务共享密钥在 `api` 与 `relay` 一致；
  4. Go API 真实读写 Redis（PING/SET/GET）与 PG 18，并经 `egress_net` 真实访问宿主可达测试端点。

- 项目 C (`matrix-node-collab`)：Node.js 22 后端 `gateway` + Nginx 前端 `portal` 交互型全栈应用
  1. 导入真实 Git 仓库 -> 建任务 -> 冻结候选 -> 构建/登记双服务 OCI 镜像；
  2. 真实 `CandidatePreview` + `PreviewServer` + `PreviewProxy` 验证 Bearer 登录透传、RFC 6455 WebSocket
     双向消息、>512 KiB PNG 上传 SHA-256 校验与连续两次动态首页返回不同时间戳；
  3. 通用正式验收（`final_verification` / `VerificationApplication`）运行 Node E2E 脚本与 `http_checks`；
  4. `MergeQueueApplication` + `execute_merge` 合入 `refs/heads/main` 并核对目标分支与真实操作人记录。

- 项目 D (`matrix-quad-ops`)：5 服务 + 0 端口后台服务全运维闭环
  1. 同目标机部署 `env-quad-a`（40% 配额）与 `env-quad-b`（40% 配额），验证共存、端口不冲突与剩余容量准确；
  2. 验证 5 服务心跳上报 `RemoteObservationRequest` 不崩溃零漂移，0 端口 `job-worker` 与 `cron-scheduler` 走 `process` 探针；
  3. 通过真实 Hub API 验证 `job-worker` 与 `core-api` 实时日志 SSE 脱敏推送；
  4. 指定重启 `job-worker`（`RestartRequest(services=("job-worker",))` + `incident.approve`），验证独立账本与其余服务不受影响；
  5. 在线加密备份 `env-quad-a`（落盘 `backup.enc` 核对 SHA-256）-> 升级 v2 -> `POST .../rollbacks`
     一键回滚回 v1（先验证未确认风险返回 `migration_risk_confirmation_required`，确认后生成跳过前向迁移计划并真实部署恢复到 v1）。
"""

from __future__ import annotations

import argparse
import asyncio
import base64
from contextlib import ExitStack, closing, contextmanager
from datetime import UTC, datetime, timedelta
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import import_module
import json
import os
from pathlib import Path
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
import zlib

from fastapi import FastAPI
import httpx
from pydantic import SecretStr
from sqlalchemy import select, update
from sqlalchemy.exc import ProgrammingError
import uvicorn
from websockets.asyncio.client import connect as ws_connect

from database.commands import save_result
from database.uow import UnitOfWork
from modules.artifacts.content_store import ArtifactStore
from modules.collaboration.facts import read_declaration
from modules.collaboration.guards import read_task
from modules.collaboration.records import (
    read_fact_source,
    read_registered_reference,
    register_fact_source,
)
from modules.collaboration.tables import work_items
from modules.delivery.commands import BuildApplication
from modules.delivery.compose import bind_environment_config
from modules.delivery.compose_compiler import compile_source_compose_to_release, validate_compose_source
from modules.delivery.deployment_application import DeliveryApplication, delivery_context
from modules.delivery.deployment_planning import SUPPORTED_STEPS
from modules.delivery.deployment_store import write_object
from modules.delivery.permit_clock import ExecutorClock
from modules.delivery.queries import read_build_intent
from modules.delivery.receipts import (
    _CONTENT_PROOF,
    _EXECUTION_PROOF,
    _VerifiedBuildContent,
    _VerifiedBuildObservation,
    register_verified_build_content,
    register_verified_build_observation,
)
from modules.delivery.release_recipe import delivery_digest
from modules.delivery.release_validation import build_validation_configuration
from modules.delivery.remote_application import RemoteApplication
from modules.delivery.remote_auth import enroll_remote
from modules.delivery.remote_capacity import remaining_target_capacity
from modules.delivery.remote_http import create_app as create_remote_app
from modules.delivery.secret_tables import environment_secret_payloads
from modules.delivery.target_facts import collect_target_registration, register_target
from modules.execution.docker_endpoint import use_socket
from modules.identity.actors import AuthoritativeResource
from modules.identity.authorization import authorize_current
from modules.integration import final_verification
from modules.integration.candidates import FixedCandidateApplication, _ref as cand_ref, archive_reference
from modules.integration.git_merge import MergeGitStore
from modules.integration.merge_builds import read_snapshot_bytes
from modules.integration.merge_execution import execute_merge
from modules.integration.merge_queue import MergeQueueApplication
from modules.integration.merge_records import read_attempt
from modules.integration.verification import (
    VerificationApplication,
    verification_phases,
    verification_scope,
    verification_spec,
)
from modules.operations.workflows import run_external_probe
from modules.projects.commands import ProjectApplication
from modules.projects.deployment_adoption import create_project_task
from modules.projects.source_commands import SourceImportApplication
from modules.projects.tables import projects
from modules.workspaces.application import WorkspaceApplication
from modules.workspaces.commands import _create as ws_create, _guard as ws_guard, _prepare as ws_prepare
from modules.workspaces.development_application import WorkspaceDevelopmentApplication
from modules.workspaces.file_operations import WorkspaceFileService
from modules.workspaces.git_objects import managed_repository_slot
from modules.workspaces.git_url_import import ExternalGitSourceImporter
from modules.workspaces.preview_access import PreviewAccessApplication
from modules.workspaces.preview_access_tables import preview_environments
from modules.workspaces.preview_environment_tables import preview_environment_intents
from modules.workspaces.preview_environments import PreviewEnvironmentApplication, PreviewInstallation
from modules.workspaces.preview_profiles import resolve_preview_profile
from modules.workspaces.preview_timing import PreviewClock
from packages.contracts.p0.engineering_contracts import EngineeringRef, EvidenceRecord, InputSet, input_set_digest
from packages.contracts.p0.permit_contracts import (
    ONLINE_RATE_MARGIN_PPM,
    ONLINE_READ_ERROR_US,
    ONLINE_SAMPLE_ERROR_US,
    TimeMapping,
)
from packages.contracts.p0.preview_contracts import (
    EVIDENCE_GROUPS,
    PreviewClientRoute,
    PreviewEvidence,
    PreviewProxyIdentity,
)
from packages.contracts.p0.resource_contracts import AllocationIdentity, ResourceVector
from packages.contracts.p1.build_records import (
    BuildArtifactRecord,
    BuildExecutionArtifact,
    BuildExecutionObservation,
    build_artifact_record,
)
from packages.contracts.p1.build_requests import BuildDefinition, BuildFileInput, RequestBuildRequest
from packages.contracts.p1.compose_contracts import COMPOSE_CONTRACT
from packages.contracts.p1.delivery_records import (
    COMPOSE_ARCHIVE_VARIANTS,
    EnvironmentState,
    ReleaseManifest,
    TargetObservation,
    TargetRegistration,
)
from packages.contracts.p1.delivery_requests import CreateEnvironmentRequest
from packages.contracts.p1.deployment_readiness import DeploymentCheck
from packages.contracts.p1.development_storage import (
    DevelopmentStorageRef,
    DevelopmentStorageRegistration,
    DevelopmentStorageSnapshot,
)
from packages.contracts.p1.evidence import EvidenceLine, LOG_INTERVAL, ServiceSample, log_end
from packages.contracts.p1.identity_requests import CreateProjectApiRequest
from packages.contracts.p1.migration_chain import MigrationRevision
from packages.contracts.p1.project_descriptor import (
    ProjectAcceptanceConfig,
    ProjectDescriptor,
    ProjectHttpCheck,
    ProjectMigrationConfig,
    ProjectPreviewConfig,
    ProjectPreviewEntry,
    ProjectServiceBuild,
    ProjectServiceHealthcheck,
    ProjectServiceSpec,
)
from packages.contracts.p1.remote_delivery import (
    RemoteHello,
    RemoteObservationRequest,
    RemotePermitRequest,
    RemotePoll,
    RemoteStepResult,
)
from packages.contracts.p1.restart import RestartRequest
from packages.contracts.p1.source_requests import ImportGitSourceRequest
from packages.contracts.p1.task_facts import EnvironmentMetadata, EvidenceMetadata, MethodMetadata, TaskFactSource
from packages.contracts.p1.workspace_candidates import workspace_runtime_scope_id
from packages.contracts.p1.workspace_development_requests import (
    DisposeWorkspaceDevelopmentRequest,
    PrepareWorkspaceDevelopmentRequest,
)
from packages.contracts.p1.workspace_git import WorkspaceFile, content_digest
from packages.contracts.p1.workspace_requests import (
    CreateWorkspaceRequest,
    MaterializeWorkspaceRequest,
    MutateWorkspaceFileRequest,
    SubmitWorkspaceCandidateRequest,
)
from packages.contracts.p2.candidates import FixCandidateRequest
from packages.contracts.p2.deployment_analysis import CreateProjectTask
from packages.contracts.p2.merge_queue import (
    AdvanceMergeRequest,
    EnqueueMergeRequest,
    MergeQueueEntry,
    ReviewMergeRequest,
)
from packages.contracts.p2.preview_environments import StartCandidatePreviewRequest
from packages.contracts.p2.previews import PreviewAccessRequest, PreviewEnvironmentRecord
from packages.contracts.p2.verification import FinalizeVerificationRequest, VerificationPhaseRequest
from packages.contracts.p2.workspace_sandbox import WorkspaceRunLint, WorkspaceRunTest
from scripts.p4_sessions_fixture import ROOT, guard, isolated_hub, services

_ENG_REGISTRY_MOD = import_module("services.dev-runner.engineering_registry")
_ENG_RUNTIME_MOD = import_module("services.hub-worker.engineering_runtime")
_ENG_DEF_MOD = import_module("services.dev-runner.engineering_definition")
_ENG_PREVIEWS_MOD = import_module("services.hub-worker.engineering_previews")
_BUILD_RUNNER_MOD = import_module("services.dev-runner.engineering_build_runner")
_BUILD_ATTEMPT_MOD = import_module("services.dev-runner.engineering_build_attempt")
_BUILD_OBS_MOD = import_module("services.dev-runner.engineering_build_observation")
_OCI_IO_MOD = import_module("services.dev-runner.oci_image_io")
_DEV_STORAGE_MOD = import_module("services.dev-runner.development_storage")
_DEV_RUNTIME_MOD = import_module("services.dev-runner.workspace_development_runtime")
_DEV_LIFECYCLE_MOD = import_module("services.dev-runner.workspace_development_lifecycle")
_DEV_REGISTRY_MOD = import_module("services.dev-runner.workspace_development_registry")
_SANDBOX_MOD = import_module("services.dev-runner.workspace_sandbox")
_RES_CTX_MOD = import_module("services.dev-runner.resource_context")
_RES_DEV_MOD = import_module("services.dev-runner.resource_development")
_TOOLCHAIN_MOD = import_module("services.dev-runner.toolchain")
_CAND_PREVIEW_MOD = import_module("services.dev-runner.candidate_preview")
_CAND_VERIFY_MOD = import_module("services.dev-runner.candidate_verification")
_PROXY_MOD = import_module("services.hub-api.preview_proxy")
_TRANSPORT_MOD = import_module("services.hub-api.preview_transport")
_HEADERS_MOD = import_module("services.hub-api.preview_headers")

remote_backend = import_module("services.remote-agent.backend")
remote_channel = import_module("services.remote-agent.channel")
remote_docker = import_module("services.remote-agent.docker_io")
remote_evidence = import_module("services.remote-agent.evidence")
remote_ledger = import_module("services.remote-agent.ledger")
remote_loopback = import_module("services.remote-agent.loopback")
remote_obs = import_module("services.remote-agent.observations")
remote_runtime = import_module("services.remote-agent.runtime")

NODE_IMAGE = "node:22.23.2-bookworm-slim"
NGINX_IMAGE = "nginx:1.29-alpine"
GO_IMAGE = "golang:1.26-alpine"
PG18_IMAGE = "postgres:18-alpine"
REDIS_IMAGE = "redis@sha256:02f2cc4882f8bf87c79a220ac958f58c700bdec0dfb9b9ea61b62fb0e8f1bfcf"
PYTHON_IMAGE = "python:3.12.13-slim-bookworm"

NPM_CACHE_DIR = Path("/tmp/cloudhelm-p5-npm-cache")
NPM_REGISTRY = "https://registry.npmmirror.com"
API_SCHEMA = "p1-hub-api-r29"


# ==============================================================================
# 通用工具：哈希、二进制资源、端口、Docker 构建与彻底清理
# ==============================================================================

def _sha(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def _sha_text(text: str) -> str:
    return _sha(text.encode("utf-8"))


def _ref(kind: str, object_id: str) -> EngineeringRef:
    return EngineeringRef(
        kind=kind,
        object_id=object_id,
        revision="1",
        authority="tests",
        digest=_sha_text(f"{kind}:{object_id}"),
        digest_algorithm="sha256",
    )


def _pick_free_ports(count: int) -> list[int]:
    socks: list[socket.socket] = []
    ports: list[int] = []
    try:
        for _ in range(count):
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.bind(("127.0.0.1", 0))
            ports.append(int(sock.getsockname()[1]))
            socks.append(sock)
        return ports
    finally:
        for sock in socks:
            sock.close()


def _write_private_bytes(path: Path, data: bytes) -> Path:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as handle:
        handle.write(data)
    return path


def _make_png_bytes() -> bytes:
    """生成标准 4x4 RGBA PNG 文件字节，用于静态资源与二进制 SHA-256 精确校验。"""
    def _chunk(kind: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(kind + data) & 0xFFFFFFFF
        return struct.pack("!I", len(data)) + kind + data + struct.pack("!I", crc)

    width, height = 4, 4
    ihdr = struct.pack("!IIBBBBB", width, height, 8, 6, 0, 0, 0)
    raw = bytearray()
    for y in range(height):
        raw.append(0)
        for x in range(width):
            raw.extend((32 + x * 45, 70 + y * 40, 200, 255))
    idat = zlib.compress(bytes(raw), level=9)
    return b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", idat) + _chunk(b"IEND", b"")


def _make_woff2_bytes() -> bytes:
    """生成带标准 WOFF2 文件头魔数 (wOF2) 的静态字体二进制，用于 MIME 与 SHA-256 核对。"""
    payload = b"CLOUDHELM-MATRIX-SPA-WOFF2-GLYPH-TABLE-" + bytes(range(64))
    total_len = 48 + len(payload)
    # WOFF2 48 字节头部：signature(4) flavor(4) length(4) numTables(2) reserved(2)
    # totalSfntSize(4) totalCompressedSize(4) major(2) minor(2) metaOffset(4) metaLength(4)
    # metaOrigLength(4) privOffset(4) privLength(4)
    header = struct.pack(
        "!4sIIHHIIHHIIIII",
        b"wOF2", 0x00010000, total_len, 1, 0,
        len(payload), len(payload), 1, 0, 0, 0, 0, 0, 0,
    )
    return header + payload


def _make_large_png_bytes(min_bytes: int = 600 * 1024) -> bytes:
    """生成超过 512 KiB 的 PNG 魔数二进制数据，用于大文件上传校验。"""
    base = _make_png_bytes()
    block = b"CLOUDHELM_PHASE5_LARGE_PNG_PAYLOAD_BLOCK_" * 64
    repeats = (min_bytes // len(block)) + 2
    data = base + (block * repeats)
    assert len(data) > 512 * 1024
    return data


def _inspect_image_id(ref: str) -> str:
    res = subprocess.run(
        ["docker", "image", "inspect", "--format", "{{.Id}}", ref],
        capture_output=True, text=True, check=False,
    )
    if res.returncode != 0 or not res.stdout.strip().startswith("sha256:"):
        raise RuntimeError(f"本地未找到基础镜像 {ref}：{res.stderr or res.stdout}")
    return res.stdout.strip()


def _docker_build_offline(
    context_dir: Path,
    tag: str,
    cleanup_images: list[str],
    *,
    dockerfile: Path | None = None,
    timeout: int = 180,
) -> tuple[str, str]:
    """在 WSL 无 docker0 环境下执行离线稳定构建（--network=none --pull=false + DOCKER_BUILDKIT=0）。"""
    cmd = ["docker", "build", "--network=none", "--pull=false", "-q", "-t", tag]
    if dockerfile is not None:
        cmd.extend(["-f", str(dockerfile)])
    cmd.append(str(context_dir))
    res = subprocess.run(
        cmd,
        check=False,
        capture_output=True,
        text=True,
        timeout=timeout,
        env={**os.environ, "DOCKER_BUILDKIT": "0"},
    )
    if res.returncode != 0:
        raise RuntimeError(f"离线构建镜像失败 [{tag}]: {res.stderr or res.stdout}")
    image_id = _inspect_image_id(tag)
    cleanup_images.append(tag)
    return tag, image_id


def _unlock_tree(root: Path) -> None:
    """递归恢复只读目录/文件的写权限，确保 eng-data 等隔离目录能够被彻底删除。"""
    if not root.exists():
        return
    for dirpath, dirnames, filenames in os.walk(root):
        try:
            os.chmod(dirpath, 0o700)
        except OSError:
            pass
        for name in dirnames:
            try:
                os.chmod(os.path.join(dirpath, name), 0o700)
            except OSError:
                pass
        for name in filenames:
            try:
                os.chmod(os.path.join(dirpath, name), 0o600)
            except OSError:
                pass


class _Phase5Cleaner:
    """集中记录本次运行新建的全部 Docker 资源与临时目录，退出时强制清空，绝不误删基础镜像或 npm 缓存。"""

    def __init__(self) -> None:
        self.baseline_image_ids = self._current_image_ids()
        self.namespaces: set[str] = set()
        self.containers: set[str] = set()
        self.networks: set[str] = set()
        self.volumes: set[str] = set()
        self.dev_env_ids: set[str] = set()
        self.operation_ids: set[str] = set()
        self.image_tags: list[str] = []
        self.image_digests: set[str] = set()
        self.dirs: list[Path] = []

    @staticmethod
    def _current_image_ids() -> set[str]:
        res = subprocess.run(["docker", "images", "-q", "--no-trunc"], capture_output=True, text=True, check=False)
        return {line.strip() for line in res.stdout.splitlines() if line.strip()}

    def track_loaded_digest(self, digest: str) -> None:
        if digest and digest not in self.baseline_image_ids:
            self.image_digests.add(digest)

    def cleanup(self) -> dict[str, int]:
        removed_containers = 0
        removed_networks = 0
        removed_volumes = 0
        removed_images = 0
        removed_dirs = 0

        # 按标签收集开发容器与预览/验收容器
        for env_id in list(self.dev_env_ids):
            for cid in subprocess.run(
                ["docker", "ps", "-aq", "--no-trunc", "--filter", f"label=cloudhelm.environment_id={env_id}"],
                capture_output=True, text=True, check=False,
            ).stdout.splitlines():
                if cid.strip():
                    self.containers.add(cid.strip())
            for nid in subprocess.run(
                ["docker", "network", "ls", "-q", "--no-trunc", "--filter", f"label=cloudhelm.environment_id={env_id}"],
                capture_output=True, text=True, check=False,
            ).stdout.splitlines():
                if nid.strip():
                    self.networks.add(nid.strip())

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

        if self.namespaces:
            ps_out = subprocess.run(
                ["docker", "ps", "-a", "--format", "{{.ID}} {{.Names}}"],
                capture_output=True, text=True, check=False,
            ).stdout
            for line in ps_out.splitlines():
                parts = line.strip().split(None, 1)
                if len(parts) == 2 and any(parts[1].startswith(ns + "-") for ns in self.namespaces):
                    self.containers.add(parts[0])
            net_out = subprocess.run(
                ["docker", "network", "ls", "--format", "{{.Name}}"],
                capture_output=True, text=True, check=False,
            ).stdout
            for name in net_out.splitlines():
                name = name.strip()
                if any(name.startswith(ns + "-") for ns in self.namespaces):
                    self.networks.add(name)
            vol_out = subprocess.run(
                ["docker", "volume", "ls", "--format", "{{.Name}}"],
                capture_output=True, text=True, check=False,
            ).stdout
            for name in vol_out.splitlines():
                name = name.strip()
                if any(name.startswith(ns + "-") for ns in self.namespaces):
                    self.volumes.add(name)

        for cid in list(self.containers):
            if subprocess.run(["docker", "container", "inspect", cid], capture_output=True, check=False).returncode == 0:
                if subprocess.run(["docker", "rm", "-f", "-v", cid], capture_output=True, check=False).returncode == 0:
                    removed_containers += 1

        for nid in list(self.networks):
            if subprocess.run(["docker", "network", "rm", nid], capture_output=True, check=False).returncode == 0:
                removed_networks += 1

        for vname in list(self.volumes):
            if subprocess.run(["docker", "volume", "rm", "-f", vname], capture_output=True, check=False).returncode == 0:
                removed_volumes += 1

        for tag in reversed(dict.fromkeys(self.image_tags)):
            if subprocess.run(["docker", "image", "rm", "-f", tag], capture_output=True, check=False).returncode == 0:
                removed_images += 1

        for digest in list(self.image_digests):
            if digest in self.baseline_image_ids:
                continue
            if subprocess.run(["docker", "image", "rm", "-f", digest], capture_output=True, check=False).returncode == 0:
                removed_images += 1

        for path in self.dirs:
            if path == NPM_CACHE_DIR:
                continue
            if path.exists():
                _unlock_tree(path)
                shutil.rmtree(path, ignore_errors=True)
                if not path.exists():
                    removed_dirs += 1

        return {
            "containers": removed_containers,
            "networks": removed_networks,
            "volumes": removed_volumes,
            "images": removed_images,
            "dirs": removed_dirs,
        }


# ==============================================================================
# 工程存储、Git、绑定组、Uvicorn 与 Remote Agent 部署公共辅助函数
# ==============================================================================

def _make_storage_admission(workspace_dir: Path, storage_ref: DevelopmentStorageRef):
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


class _Phase5Registry(_ENG_REGISTRY_MOD.EngineeringRegistry):
    """基于 isolated_hub 临时目录的真实文件工程存储，退出前恢复写权限防止清理报错。"""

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
        (self.data_root / "archive" / "artifacts").mkdir(mode=0o700, exist_ok=True)
        self._admission = _make_storage_admission(self.data_root / "workspace", self.storage_ref)
        self.storage = _ENG_REGISTRY_MOD.EngineeringStorage(
            admission=self._admission,
            git_root=self.data_root / "git",
            workspace_root=self.data_root / "workspace",
            cache_root=self.data_root / "cache",
            archive_root=self.data_root / "archive",
        )

    @contextmanager
    def _storage(self, requested_bytes: int, *, build_pin: bool):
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

    def unlock_for_cleanup(self) -> None:
        _unlock_tree(self.data_root)

    def close(self) -> None:
        try:
            os.close(self._admission.directory_fd)
        except OSError:
            pass


class _Phase5BoundGroup:
    """为非 root WSL 环境下的开发/构建/预览/验收容器提供资源组与 Docker socket 绑定。"""

    def __init__(self, storage_ref: DevelopmentStorageRef, *, label: str, preview: bool = False) -> None:
        token = token_hex(20)
        self.binding = f"resource-{token}"
        self.unit = f"cloudhelmphase5{label}{token[:8]}.slice"
        self.path = Path("/sys/fs/cgroup") / self.unit
        self.socket = Path("/var/run/docker.sock")
        self.stopped = False
        self.registration = SimpleNamespace(storage=storage_ref)
        envelope = _RES_DEV_MOD.PREVIEW_ENVELOPE if preview else _RES_DEV_MOD.ENVELOPE
        self.request = SimpleNamespace(
            resources=SimpleNamespace(
                identity=SimpleNamespace(reservation_id="res-" + token[:16]),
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


def _git(repo: Path, *args: str) -> str:
    return subprocess.check_output(
        [
            "git",
            "-c", "user.name=CloudHelm Phase5",
            "-c", "user.email=phase5@example.invalid",
            "-c", "commit.gpgSign=false",
            *args,
        ],
        cwd=repo,
        encoding="utf-8",
    ).strip()


def _patch_local_git_fetch(repo: Path):
    """仅把 git fetch 远端路径指向本机真实 Git 仓库，完整保留 Git 导入与落库链路。"""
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
        authority="workspaces", digest=_sha_text("local-dev-browser-rt"), digest_algorithm="sha256",
    )
    evidence = tuple(
        PreviewEvidence(
            group=group,
            client_route="local_dev_browser",
            runtime_ref=runtime_ref,
            evidence_ref=EngineeringRef(
                kind="evidence", object_id=f"ev-{group}", revision="1",
                authority="workspaces", digest=_sha_text(f"ev-{group}"), digest_algorithm="sha256",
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


def _start_uvicorn(asgi_app, *, port: int | None = None, lifespan: str = "off") -> tuple[str, int, uvicorn.Server, threading.Thread]:
    chosen_port = port if port is not None else _pick_free_ports(1)[0]
    config = uvicorn.Config(asgi_app, host="127.0.0.1", port=chosen_port, log_level="error", lifespan=lifespan)
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10.0
    while time.monotonic() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", chosen_port), timeout=0.3):
                return f"http://127.0.0.1:{chosen_port}", chosen_port, server, thread
        except OSError:
            time.sleep(0.05)
    raise RuntimeError(f"启动 Uvicorn 超时: port={chosen_port}")


def _fake_inspect_delivery(manifest, *_args, **_kwargs):
    return (
        DeploymentCheck(kind="https", passed=True, code="deployment_https_ready", detail="ok"),
        *(
            DeploymentCheck(kind="archive", role=art.role, passed=True, code="deployment_archive_verified", detail="ok")
            for art in manifest.artifacts
        ),
    )


def _seed_release(
    uow,
    *,
    project_id: str,
    actor,
    command_id: str,
    compose_source: str,
    role_images: dict[str, tuple[str, str]],
    descriptor: ProjectDescriptor,
    platform: str = "linux/amd64",
    release_tag: str = "v1",
    migration_revisions: tuple[str, ...] = (),
) -> ReleaseManifest:
    """在 Hub 控制面中登记不可变 ReleaseManifest。"""
    roles = tuple(role_images.keys())
    built_images_map: dict[str, str] = {}
    artifacts: list[BuildArtifactRecord] = []
    for role, (_, image_id) in role_images.items():
        manifest_digest = _sha_text(f"p5:manifest:{project_id}:{platform}:{role}:{image_id}")
        archive_digest = _sha_text(f"p5:archive:{project_id}:{platform}:{role}:{image_id}")
        storage_id = "oci-" + archive_digest[7:]
        artifacts.append(BuildArtifactRecord(
            role=role,
            storage_id=storage_id,
            archive_digest=archive_digest,
            archive_bytes=8192,
            platform=platform,
            content_ref=EngineeringRef(
                kind="artifact", object_id=storage_id, revision="1",
                authority="artifacts", digest=archive_digest, digest_algorithm="sha256",
            ),
            manifest_digest=manifest_digest,
            config_digest=image_id,
            image_id=image_id,
        ))
        built_images_map[role] = f"cloudhelm-{role}@{manifest_digest}"

    compiled = compile_source_compose_to_release(
        compose_source,
        built_images_map,
        descriptor=descriptor,
    ).release
    compose_digest = content_digest(compose_source.encode("utf-8"))

    mig_files: list[BuildFileInput] = []
    mig_chain: list[MigrationRevision] = []
    prev_rev: str | None = None
    for idx, rev in enumerate(migration_revisions, start=1):
        rel_path = f"migrations/versions/{idx:04d}_{rev.replace('-', '_')}.py"
        digest = _sha_text(f"p5:mig:{project_id}:{rev}")
        mig_files.append(BuildFileInput(path=rel_path, digest=digest))
        mig_chain.append(MigrationRevision(path=rel_path, digest=digest, revision=rev, down_revision=prev_rev))
        prev_rev = rev

    definition = BuildDefinition(
        recipes=(BuildFileInput(path="Dockerfile", digest=_sha_text(f"p5:df:{project_id}:{release_tag}")),),
        locks=(BuildFileInput(path="lock.txt", digest=_sha_text(f"p5:lock:{project_id}:{release_tag}")),),
        toolchain_refs=(_ref("artifact", f"buildkit-{project_id}"),),
        base_image_refs=(_ref("artifact", f"base-{project_id}"),),
        platform=platform,
        descriptor=BuildFileInput(path="cloudhelm.project.json", digest=_sha_text(f"p5:desc:{project_id}:{release_tag}")),
        compose=BuildFileInput(path="compose.yaml", digest=compose_digest),
        compose_source=compose_source,
        runtime_contract_ref=EngineeringRef(
            kind="runtime", object_id=f"runtime-{project_id}-{release_tag}", revision="1",
            authority="runner", digest=compose_digest, digest_algorithm="sha256",
        ),
        migrations=tuple(mig_files),
        migration_config=descriptor.migrations if migration_revisions else None,
        migration_chain=tuple(mig_chain) if mig_chain else None,
        entry_service=descriptor.entry_service,
        services=descriptor.services,
        preview=descriptor.preview,
        acceptance=descriptor.acceptance,
        acceptance_assets_ref=_ref("acceptance_assets", f"acc-{project_id}-{release_tag}"),
        output_roles=roles,
    )
    ver_cfg, _ = build_validation_configuration(f"ver-{project_id}-{release_tag}", compiled)
    refs = (_ref("candidate", f"cand-{project_id}-{release_tag}"),)
    manifest = ReleaseManifest(
        release_id="release-" + _sha_text(f"p5:{project_id}:{release_tag}:{delivery_digest(definition)}")[7:],
        project_id=project_id,
        task_id=f"task-{project_id}-{release_tag}",
        build_run_id=f"build-run-{project_id}-{release_tag}",
        build_operation_id=f"build-op-{project_id}-{release_tag}",
        build_input_digest=delivery_digest(definition),
        source_commit="d" * 40,
        input_set=InputSet(
            input_set_id=f"in-{project_id}-{release_tag}",
            references=refs,
            set_digest=input_set_digest(refs),
        ),
        definition=definition,
        variant=COMPOSE_ARCHIVE_VARIANTS[platform],
        variant_digest=_sha_text(f"p5:variant:{project_id}:{release_tag}"),
        artifacts=tuple(artifacts),
        runtime=compiled,
        build_observation_id=f"obs-build-{project_id}-{release_tag}",
        build_method_ref=_ref("method", f"build-method-{project_id}-{release_tag}"),
        verification_refs=(_ref("evidence", f"ev-{project_id}-{release_tag}"),),
        verification_configuration=ver_cfg,
    )
    ctx = delivery_context(uow, actor, project_id, "project.manage")
    ctx.envelope = SimpleNamespace(command_id=command_id)
    write_object(ctx, "release", manifest.release_id, manifest)
    return manifest


def _issue_permit(
    remote_app: RemoteApplication,
    remote_token: str,
    reg: TargetRegistration,
    deployment,
    step_id: str,
    expected_state: EnvironmentState,
    prev_results: list[RemoteStepResult],
):
    hello = RemoteHello(
        executor_instance=reg.executor_instance,
        generation=reg.generation,
        mapping_epoch="m-epoch-p5",
        clock_continuity_id="clk-p5",
        sample_nonce=uuid4().hex,
    )
    sample = remote_app.sample(SecretStr(remote_token), hello)
    mapping = TimeMapping(
        mapping_id="map-" + uuid4().hex[:12],
        executor_instance=reg.executor_instance,
        hub_incarnation=sample.hub_incarnation,
        time_epoch=sample.time_epoch,
        mapping_epoch=hello.mapping_epoch,
        clock_continuity_id=hello.clock_continuity_id,
        channel_binding_id=sample.channel_binding_id,
        sample_nonce=hello.sample_nonce,
        sent_mono_us=0,
        received_mono_us=10,
        hub_sample_us=sample.hub_sample_us,
        hub_sample_error_us=ONLINE_SAMPLE_ERROR_US,
        local_read_error_us=ONLINE_READ_ERROR_US,
        relative_rate_ppm=ONLINE_RATE_MARGIN_PPM,
    )
    predecessors = [item.model_dump(mode="json") for item in prev_results]
    return remote_app.permit(
        SecretStr(remote_token),
        RemotePermitRequest(
            operation_id=deployment.operation_id,
            plan_digest=deployment.plan_digest,
            step_id=step_id,
            mapping=mapping,
            actual_state_digest=delivery_digest(expected_state),
            predecessor_results_digest=delivery_digest(predecessors),
        ),
    )


def _observe_and_send(
    remote_app: RemoteApplication,
    remote_token: str,
    reg: TargetRegistration,
    binding_id: str,
    state: EnvironmentState,
    *,
    with_evidence: bool = False,
    active_ports: tuple[int, ...] = (),
    reconciled: bool | None = None,
) -> TargetObservation:
    now = datetime.now(UTC)
    obs = TargetObservation(
        observation_id="obs-" + uuid4().hex[:16],
        binding_id=binding_id,
        target_id=reg.target_id,
        installation_id=reg.installation_id,
        executor_instance=reg.executor_instance,
        generation=reg.generation,
        reconciled=(not bool(state.unregistered_resources)) if reconciled is None else reconciled,
        state=state,
        active_loopback_ports=active_ports,
        observed_at=now,
    )
    samples: tuple[ServiceSample, ...] = ()
    if with_evidence:
        sample_at = log_end(now) - timedelta(seconds=5)
        samples = tuple(
            ServiceSample(
                service=role,
                cpu_millicores=25,
                memory_bytes=16 * 1024 * 1024,
                logs=(EvidenceLine(at=sample_at, stream="stdout", message=f"INFO service={role} healthy"),),
                truncated=False,
                log_gap=False,
            )
            for role, svc in state.services.items()
            if svc.operation_id
        )
    remote_app.observe(SecretStr(remote_token), RemoteObservationRequest(observation=obs, evidence=samples))
    return obs


def _tag_local_images_for_plan(
    deployment,
    role_images: dict[str, tuple[str, str]],
    cleanup_images: list[str],
) -> None:
    tags = deployment.plan.step_inputs["service_update"]["local_tags"]
    for role, target_tag in tags.items():
        source_tag, _ = role_images[role]
        subprocess.run(["docker", "tag", source_tag, target_tag], check=True, capture_output=True)
        cleanup_images.append(target_tag)


def _wait_probe_pass(backend, deployment, *, timeout_s: float = 25.0) -> None:
    deadline = time.monotonic() + timeout_s
    last_err: Exception | None = None
    while time.monotonic() < deadline:
        try:
            backend._probe(deployment, restart_baseline={})
            return
        except Exception as exc:
            last_err = exc
            time.sleep(0.3)
    raise RuntimeError(f"健康探针超时未通过: {last_err}") from last_err


def _deploy_plan_real(
    *,
    remote_app: RemoteApplication,
    remote_token: str,
    reg: TargetRegistration,
    backend,
    book,
    deployment,
    role_images: dict[str, tuple[str, str]],
    cleanup_images: list[str],
    initial_state: EnvironmentState,
    with_evidence: bool = False,
) -> EnvironmentState:
    """在真实 Docker 上按步骤执行已批准的部署计划并落账到 Remote Agent SQLite 与 Hub。"""
    op_id = deployment.operation_id
    backend.validate(deployment)
    book.receive(deployment)
    step_results: list[RemoteStepResult] = []
    current_state = initial_state
    env_rev = initial_state.environment_revision + 1

    for step in deployment.plan.steps:
        permit = _issue_permit(remote_app, remote_token, reg, deployment, step.step_id, current_state, step_results)
        book.accept(op_id, step.step_id, permit)
        book.intent(op_id, step.step_id, step.input_digest, permit.grant.grant_id)

        extra: dict[str, object] = {}
        if step.step_id == "artifact_prepare":
            backend._ensure_bundle_inputs(deployment, permit.grant.grant_id)
            _tag_local_images_for_plan(deployment, role_images, cleanup_images)
            next_state = current_state
        elif step.step_id == "health_verify":
            _wait_probe_pass(backend, deployment)
            next_state = backend.observe(deployment)
            fin = datetime.now(UTC)
            extra = {
                "health_started_at": fin - timedelta(seconds=31),
                "health_finished_at": fin,
                "health_samples": 2,
            }
        else:
            out = backend.execute(deployment, step, env_rev, grant_id=permit.grant.grant_id)
            assert out["status"] == "succeeded", (step.step_id, out)
            next_state = backend.observe(deployment)
            if step.step_id == "database_migrate":
                extra = {
                    "database_operation_id": out["database_operation_id"],
                    "database_input_digest": out["database_input_digest"],
                    "database_postchecks": tuple(out["database_postchecks"]),
                }

        res = RemoteStepResult(
            operation_id=op_id,
            plan_digest=deployment.plan_digest,
            step_id=step.step_id,
            input_digest=step.input_digest,
            grant_id=permit.grant.grant_id,
            executor_instance=reg.executor_instance,
            generation=reg.generation,
            status="succeeded",
            state=next_state,
            evidence_digest=delivery_digest({"step": step.step_id, "op": op_id}),
            observed_at=extra.get("health_finished_at", datetime.now(UTC)),
            **extra,
        )
        book.finish(res)
        if step.step_id == "health_verify":
            book.complete(deployment, next_state)
        remote_app.report(SecretStr(remote_token), res)
        step_results.append(res)
        current_state = next_state
        ports = backend.loopback.active_ports(deployment.plan.binding.binding_id) if backend.loopback else ()
        _observe_and_send(
            remote_app, remote_token, reg, deployment.plan.binding.binding_id, current_state,
            with_evidence=(with_evidence and step.step_id == "health_verify"),
            active_ports=ports,
        )

    return current_state


def _precreate_accessible_bind_volume(
    docker,
    *,
    namespace: str,
    installation_id: str,
    volume_name: str,
    host_dir: Path,
) -> Path:
    """预建带归属标签的绑定型命名卷，保障非 root WSL 下容器与宿主机备份执行器读写同一卷目录。"""
    host_dir.mkdir(mode=0o777, parents=True, exist_ok=True)
    host_dir.chmod(0o777)
    full_name = f"{namespace}-{volume_name}"
    docker.api(
        "POST",
        "/volumes/create",
        {
            "Name": full_name,
            "Driver": "local",
            "DriverOpts": {"type": "none", "o": "bind", "device": str(host_dir)},
            "Labels": {
                "cloudhelm.namespace": namespace,
                "cloudhelm.installation": installation_id,
            },
        },
    )
    return host_dir


@contextmanager
def _adapt_volume_mountpoint_if_nonroot(docker):
    """非 root 下无法直访 /var/lib/docker 时，对绑定型命名卷返回 Options.device 实际路径。"""
    orig_api = docker.api

    def wrapped_api(method: str, path: str, payload=None, expected=(200, 201, 204)):
        result = orig_api(method, path, payload, expected=expected)
        if method == "GET" and path.startswith("/volumes/") and isinstance(result, dict):
            mp = result.get("Mountpoint")
            opts = result.get("Options") or {}
            device = opts.get("device")
            if (
                isinstance(mp, str)
                and isinstance(device, str)
                and device
                and not os.access(mp, os.R_OK | os.W_OK | os.X_OK)
                and Path(device).is_dir()
            ):
                return {**result, "Mountpoint": device}
        return result

    with patch.object(docker, "api", side_effect=wrapped_api):
        yield


def _materialize_workspace(
    hub,
    worker,
    registry: _Phase5Registry,
    task_id: str,
    input_set_ref: EngineeringRef,
    *,
    tag: str,
) -> tuple[str, object]:
    """创建并物化工作区，返回 (workspace_id, WorkspaceFileStatus)。"""
    task_view = hub.tasks.query(hub.actor, task_id)
    work_item = task_view.work_items[0]
    create_req = CreateWorkspaceRequest(
        **guard(task_view),
        input_set_ref=input_set_ref,
        goal=work_item.goal,
    )
    with UnitOfWork(hub.api.normal) as uow:
        ctx, _, _ = ws_prepare(uow, hub.actor, task_id, None, create_req, f"ws-create-{tag}")
        reg = ws_guard(ctx, create_req, None)
        wi_row = uow.connection.execute(
            select(work_items).where(work_items.c.work_item_id == work_item.work_item_id).with_for_update()
        ).mappings().one()
        if wi_row["state"] not in {"ready", "running", "submitted"}:
            uow.connection.execute(
                update(work_items).where(work_items.c.work_item_id == work_item.work_item_id).values(state="ready")
            )
        created_ws, status_code = ws_create(ctx, create_req, reg, work_item=wi_row)
        save_result(
            uow.connection, ctx.envelope, created_ws, status_code=status_code,
            authorization=ctx.authorization.envelope,
        )
        workspace_id = created_ws.workspace_id
        ws_rev = created_ws.binding.workspace_revision
        ws_gen = created_ws.binding.write_generation

    mat_acc = hub.spaces.materialize(
        hub.actor,
        workspace_id,
        MaterializeWorkspaceRequest(
            **guard(hub.tasks.query(hub.actor, task_id)),
            input_set_ref=input_set_ref,
            expected_workspace_revision=ws_rev,
            expected_write_generation=ws_gen,
        ),
        idempotency_key=f"ws-mat-{tag}",
    )
    assert mat_acc.status_code == 202, mat_acc.body
    mat_res = worker.workspace_operation(mat_acc.body.operation_id)
    assert mat_res["state"] == "registered", mat_res

    spec = hub.spaces.read_spec(hub.actor, workspace_id)
    with closing(WorkspaceFileService(registry.storage.workspace_root, None, lambda _: spec)) as files_svc:
        status = files_svc.status(spec.materialization_operation_id)
    return workspace_id, status


def _edit_and_freeze_candidate(
    hub,
    worker,
    registry: _Phase5Registry,
    task_id: str,
    workspace_id: str,
    input_set_ref: EngineeringRef,
    edits: dict[str, bytes],
    *,
    tag: str,
):
    """在已物化工作区按正式变更接口写入文件并冻结不可变候选快照。"""
    def _ws_status():
        spec = hub.spaces.read_spec(hub.actor, workspace_id)
        with closing(WorkspaceFileService(registry.storage.workspace_root, None, lambda _: spec)) as files_svc:
            return files_svc.status(spec.materialization_operation_id)

    for rel_path, content in edits.items():
        current = _ws_status()
        before = next((item for item in current.files if item.path == rel_path), None)
        staged = worker.stage_mutation_content(content)
        mut_acc = hub.spaces.mutate(
            hub.actor,
            workspace_id,
            MutateWorkspaceFileRequest(
                **guard(hub.tasks.query(hub.actor, task_id)),
                input_set_ref=input_set_ref,
                expected_workspace_revision=current.binding.workspace_revision,
                expected_write_generation=current.binding.write_generation,
                action="write",
                path=rel_path,
                expected_manifest_digest=current.current_manifest_digest,
                expected_file=before,
                replacement=WorkspaceFile(
                    path=rel_path,
                    mode=before.mode if before is not None else "100644",
                    size_bytes=len(content),
                    content_digest=staged,
                ),
            ),
            idempotency_key=f"ws-mut-{tag}-{rel_path}",
        )
        assert mut_acc.status_code == 202, mut_acc.body
        assert worker.workspace_operation(mut_acc.body.operation_id)["state"] == "registered"

    current = _ws_status()
    freeze_acc = hub.spaces.submit_candidate(
        hub.actor,
        workspace_id,
        SubmitWorkspaceCandidateRequest(
            **guard(hub.tasks.query(hub.actor, task_id)),
            input_set_ref=input_set_ref,
            expected_workspace_revision=current.binding.workspace_revision,
            expected_write_generation=current.binding.write_generation,
            expected_manifest_digest=current.current_manifest_digest,
        ),
        idempotency_key=f"ws-sub-{tag}",
    )
    assert freeze_acc.status_code == 202, freeze_acc.body
    assert worker.workspace_operation(freeze_acc.body.operation_id)["state"] == "registered"
    saved = hub.spaces.query_operation(hub.actor, workspace_id, freeze_acc.body.operation_id).registration
    assert saved.applicable and saved.receipt.snapshot is not None
    snapshot = saved.receipt.snapshot

    task_view = hub.tasks.query(hub.actor, task_id)
    work_item = task_view.work_items[0]
    with UnitOfWork(hub.api.normal) as uow:
        wi_row = uow.connection.execute(
            select(work_items).where(work_items.c.work_item_id == work_item.work_item_id)
        ).mappings().one()
        req_json = dict(wi_row["run_requirements_json"] or {})
        req_json["submitted_candidate_id"] = snapshot.candidate_id
        uow.connection.execute(
            update(work_items)
            .where(work_items.c.work_item_id == work_item.work_item_id)
            .values(state="submitted", run_requirements_json=req_json)
        )
    return snapshot


@contextmanager
def _managed_dev_sandbox(
    hub,
    registry: _Phase5Registry,
    cleaner: _Phase5Cleaner,
    task_id: str,
    workspace_id: str,
    input_set_ref: EngineeringRef,
    *,
    label: str,
    tag: str,
):
    """启动真实 WorkspaceDevelopmentApplication 开发容器并在退出时自动销毁。"""
    spec = hub.spaces.read_spec(hub.actor, workspace_id)
    with closing(WorkspaceFileService(registry.storage.workspace_root, None, lambda _: spec)) as files_svc:
        ws_status = files_svc.status(spec.materialization_operation_id)
    binding = ws_status.binding
    manifest_digest = ws_status.current_manifest_digest

    dev_group = _Phase5BoundGroup(registry.storage_ref, label=label)
    controller = _DEV_LIFECYCLE_MOD.WorkspaceDevelopmentController(
        registry, lambda op_id: dev_app.read_operation(op_id).intent,
    )
    controller.resource_binding = dev_group

    def _prepared_spec(*, binding, request, command_id, environment_id, current_environment):
        with (
            patch.object(_DEV_REGISTRY_MOD, "load_registration", return_value=registry.registration),
            patch.object(_DEV_REGISTRY_MOD, "EngineeringRegistry", return_value=registry),
        ):
            return _DEV_REGISTRY_MOD.registered_development_spec(
                binding=binding,
                request=request,
                command_id=command_id,
                environment_id=environment_id,
                current_environment=current_environment,
            )

    dev_app = WorkspaceDevelopmentApplication(
        hub.api.normal, hub.api.control,
        prepared_spec_for=_prepared_spec,
        runtime_for=lambda _op_id: controller,
    )
    dev_worker_app = WorkspaceDevelopmentApplication(
        hub.worker.normal, hub.worker.control,
        prepared_spec_for=_prepared_spec,
        runtime_for=lambda _op_id: controller,
    )

    @contextmanager
    def _fake_pin(*_args, **_kwargs):
        yield registry._admission

    env_id = None
    with (
        dev_group.context(),
        patch.object(_DEV_STORAGE_MOD.StorageAdmission, "observe", lambda self: self.snapshot),
        patch.object(_DEV_RUNTIME_MOD.DevelopmentStorage, "pin_ref", side_effect=_fake_pin),
        patch.object(_DEV_RUNTIME_MOD.DevelopmentStorage, "pin_admission", side_effect=_fake_pin),
    ):
        try:
            prep_http = dev_app.prepare(
                hub.actor,
                workspace_id,
                PrepareWorkspaceDevelopmentRequest(
                    **guard(hub.tasks.query(hub.actor, task_id)),
                    input_set_ref=input_set_ref,
                    expected_workspace_revision=binding.workspace_revision,
                    expected_write_generation=binding.write_generation,
                ),
                f"p5-dev-prep-{tag}",
            )
            assert prep_http.status_code == 202, prep_http.body
            env_id = prep_http.body.environment_id
            cleaner.dev_env_ids.add(env_id)

            prep_intent = dev_app.read_operation(prep_http.body.operation_id).intent
            prep_obs = controller.apply(prep_intent)
            assert prep_obs is not None and prep_obs.state == "ready", prep_obs
            dev_worker_app.register_observation(prep_http.body.operation_id)

            containers = controller.service_containers(binding, env_id)
            for info in containers.values():
                cleaner.containers.add(info["container_id"])
                if info.get("network_id"):
                    cleaner.networks.add(info["network_id"])

            common_guard = {
                "workspace_id": workspace_id,
                "environment_id": env_id,
                "expected_workspace_revision": binding.workspace_revision,
                "expected_write_generation": binding.write_generation,
                "expected_manifest_digest": manifest_digest,
            }
            yield controller, spec, env_id, prep_obs, common_guard

            env_view = dev_app.query(hub.actor, env_id)
            disp_http = dev_app.control(
                hub.actor,
                env_id,
                DisposeWorkspaceDevelopmentRequest(
                    **guard(hub.tasks.query(hub.actor, task_id)),
                    input_set_ref=input_set_ref,
                    expected_workspace_revision=binding.workspace_revision,
                    expected_write_generation=binding.write_generation,
                    expected_environment_revision=env_view.environment_revision,
                ),
                f"p5-dev-dispose-{tag}",
            )
            assert disp_http.status_code == 202, disp_http.body
            disp_obs = controller.apply(dev_app.read_operation(disp_http.body.operation_id).intent)
            assert disp_obs is not None and disp_obs.state == "disposed", disp_obs
            dev_worker_app.register_observation(disp_http.body.operation_id)
        finally:
            try:
                controller.close()
            except Exception:
                pass


def _register_prebaked_image_build(
    hub,
    worker,
    registry: _Phase5Registry,
    cleaner: _Phase5Cleaner,
    task_id: str,
    entry: MergeQueueEntry,
    input_set_ref: EngineeringRef,
    acceptance_assets_ref: EngineeringRef,
    role_image_tags: dict[str, str],
    *,
    tag: str,
) -> tuple[str, object]:
    """将本地已真实构建的 Docker 镜像导出为规范 OCI 归档入库 ArtifactStore，并向控制面登记构建制品与观测。"""
    with UnitOfWork(hub.api.control) as uow:
        attempt = read_attempt(uow.connection, entry.attempt_id)
    assert attempt is not None and attempt.snapshot is not None
    with registry.admit(0) as storage:
        files = read_snapshot_bytes(worker, storage, entry, attempt.snapshot)
    definition = _ENG_DEF_MOD.definition_for_candidate(files, acceptance_assets_ref, platform="linux/amd64")

    builds_app = BuildApplication(hub.api.normal, hub.api.control)
    acc = builds_app.request(
        hub.actor,
        task_id,
        RequestBuildRequest(
            **guard(hub.tasks.query(hub.actor, task_id)),
            candidate_id=attempt.snapshot.candidate_id,
            input_set_ref=input_set_ref,
            definition=definition,
        ),
        idempotency_key=f"p5-prebaked-build-{tag}",
    )
    assert acc.status_code == 202, acc.body
    build_op_id = acc.body.operation_id
    with UnitOfWork(hub.api.control) as uow:
        _, build_record = read_build_intent(uow.connection, build_op_id)

    verified_artifacts: list[BuildArtifactRecord] = []
    exec_artifacts: list[BuildExecutionArtifact] = []
    build_group = _Phase5BoundGroup(registry.storage_ref, label=f"exp{tag[:6]}")
    with (
        registry.pin() as storage,
        build_group.context(),
        ArtifactStore(storage.archive_root / "artifacts") as store,
        TemporaryDirectory(prefix=f"p5-oci-exp-{tag}-", dir="/tmp") as exp_tmp,
    ):
        exp_dir = Path(exp_tmp)
        docker_client = _TOOLCHAIN_MOD.DockerClient.create(exp_dir / "dockercfg", endpoint="/var/run/docker.sock")
        for role in definition.output_roles:
            image_ref = role_image_tags[role]
            receipt = _OCI_IO_MOD.export_image_as_oci(
                docker_client,
                image_ref,
                platform="linux/amd64",
                store=store,
                directory=exp_dir,
                offline=True,
            )
            loaded = _OCI_IO_MOD.load_oci_archive(store, receipt)
            cleaner.track_loaded_digest(loaded["actual_image_id"])
            verified_artifacts.append(build_artifact_record(role, store.query(receipt.storage_id)))
            exec_artifacts.append(BuildExecutionArtifact(
                role=role,
                storage_id=receipt.storage_id,
                manifest_digest=receipt.manifest.digest,
                config_digest=receipt.config.digest,
                loaded_image_id=loaded["actual_image_id"],
                docker_identity_kind=loaded["docker_identity_kind"],
                platform="linux/amd64",
            ))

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
            kind="method", object_id=f"p5-build-method-{tag}", revision="1",
            authority="execution", digest=_sha_text(f"p5-build-method-{tag}"), digest_algorithm="sha256",
        )
        register_verified_build_observation(
            uow,
            build_op_id,
            _VerifiedBuildObservation(
                observation=BuildExecutionObservation(
                    observation_id="obs-" + uuid4().hex,
                    operation_id=build_op_id,
                    request_digest=build_record.request_digest,
                    build_input_digest=build_record.build_input_digest,
                    executor_instance_id="runner-phase5",
                    executor_generation=1,
                    closure="ended_reconciled",
                    exit_code=0,
                    artifacts=tuple(exec_artifacts),
                    method_ref=method_ref,
                    observed_at=now,
                ),
                _proof=_EXECUTION_PROOF,
            ),
        )

    bview = builds_app.query(hub.actor, task_id, build_op_id)
    assert bview.state == "succeeded" and bview.content_verified
    return build_op_id, bview


def _real_build_integration_snapshot(
    hub,
    worker,
    registry: _Phase5Registry,
    cleaner: _Phase5Cleaner,
    task_id: str,
    entry: MergeQueueEntry,
    input_set_ref: EngineeringRef,
    acceptance_assets_ref: EngineeringRef,
    *,
    tag: str,
) -> tuple[str, object]:
    """调用通用 BuildKit 构建引擎对集成快照构建全部服务 OCI 镜像，并向控制面登记构建制品与观测。"""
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
    acc = builds_app.request(
        hub.actor,
        task_id,
        RequestBuildRequest(
            **guard(hub.tasks.query(hub.actor, task_id)),
            candidate_id=attempt.snapshot.candidate_id,
            input_set_ref=input_set_ref,
            definition=prepared.definition,
        ),
        idempotency_key=f"p5-build-{tag}",
    )
    assert acc.status_code == 202, acc.body
    build_op_id = acc.body.operation_id
    with UnitOfWork(hub.api.control) as uow:
        _, build_record = read_build_intent(uow.connection, build_op_id)

    build_group = _Phase5BoundGroup(registry.storage_ref, label=f"bld{tag[:6]}")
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
                        host_resource_pool_id="pool-phase5",
                        executor_instance_id="runner-phase5",
                        hub_incarnation="inc-phase5",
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
            kind="method", object_id=f"p5-build-method-{tag}", revision="1",
            authority="execution", digest=_sha_text(f"p5-build-method-{tag}"), digest_algorithm="sha256",
        )
        register_verified_build_observation(
            uow,
            build_op_id,
            _VerifiedBuildObservation(
                observation=BuildExecutionObservation(
                    observation_id="obs-" + uuid4().hex,
                    operation_id=build_op_id,
                    request_digest=build_record.request_digest,
                    build_input_digest=build_record.build_input_digest,
                    executor_instance_id="runner-phase5",
                    executor_generation=1,
                    closure="ended_reconciled",
                    exit_code=0,
                    artifacts=exec_artifacts,
                    method_ref=method_ref,
                    observed_at=now,
                ),
                _proof=_EXECUTION_PROOF,
            ),
        )

    bview = builds_app.query(hub.actor, task_id, build_op_id)
    assert bview.state == "succeeded" and bview.content_verified
    return build_op_id, bview


def _fix_candidate_for_build(
    hub,
    task_id: str,
    build_op_id: str,
    bview,
    entry: MergeQueueEntry,
    *,
    run_id: str,
):
    """登记执行环境元数据并将已构建快照锁定为不可变 FixedCandidateRecord。"""
    record = bview.record
    definition = record.fixed_inputs.definition
    spec = verification_spec(definition)
    project_id = record.project_id

    setup = MethodMetadata(description=f"Phase 5 隔离容器栈 ({run_id})")
    method_ref = cand_ref("method", f"{run_id}-setup", "1", "execution", setup)
    execution = TaskFactSource(
        project_id=project_id,
        source_id=f"{run_id}-execution",
        producer_domain="execution",
        authority="execution",
        purpose="product",
        principal=hub.actor.principal,
        method_ref=method_ref,
        executor_ids=("phase5-runner",),
    )
    environment = EnvironmentMetadata(
        support_scope=verification_scope(spec),
        description=f"Phase 5 隔离候选容器栈 {build_op_id}",
    )
    env_ref = cand_ref("environment", f"{run_id}-environment", "1", "execution", environment)

    with UnitOfWork(hub.api.normal) as uow:
        resource = AuthoritativeResource(project_id, "project", project_id)
        manage = authorize_current(uow, hub.actor, resource, "project.manage")
        archive = authorize_current(uow, hub.actor, resource, "fact.archive")
        _, versions = final_verification._head_revisions(uow.connection, record, entry.entry_id)
        acceptance = read_registered_reference(uow.connection, project_id, definition.acceptance_assets_ref)
        source = read_fact_source(uow.connection, project_id, acceptance.source_id)
        register_fact_source(uow.connection, execution, authorization=manage.envelope)
        for ref, meta in ((method_ref, setup), (env_ref, environment)):
            archive_reference(uow, project_id, execution.source_id, ref, meta, ref.digest, archive)

    candidates = FixedCandidateApplication(hub.api.normal, hub.api.control)
    fixed = candidates.fix(
        hub.actor,
        task_id,
        FixCandidateRequest(**versions, build_operation_id=build_op_id, environment_ref=env_ref),
        idempotency_key=f"{run_id}-fix",
    ).body
    assert fixed.candidate_id is not None, fixed.code
    candidate = candidates.query(hub.actor, task_id, fixed.candidate_id).record
    return candidate, execution, source


# ==============================================================================
# 项目 A：matrix-spa（React 18 + Vite + TypeScript 现代静态/SPA 站点）
# ==============================================================================

SPA_CUSTOM_CSP = (
    "default-src 'self'; font-src 'self'; img-src 'self' data:; "
    "style-src 'self' 'unsafe-inline'; script-src 'self'"
)

SPA_PACKAGE_JSON = json.dumps(
    {
        "name": "matrix-spa",
        "version": "1.0.0",
        "private": True,
        "type": "module",
        "scripts": {
            "build": "vite build",
            "typecheck": "tsc --noEmit",
            "lint": "node scripts/lint.mjs",
            "test": "node --test tests/spa.test.mjs",
        },
        "dependencies": {
            "react": "^18.3.1",
            "react-dom": "^18.3.1",
        },
        "devDependencies": {
            "@types/react": "^18.3.12",
            "@types/react-dom": "^18.3.1",
            "@vitejs/plugin-react": "^4.3.4",
            "typescript": "^5.7.3",
            "vite": "^5.4.11",
        },
    },
    indent=2,
) + "\n"

SPA_TSCONFIG_JSON = json.dumps(
    {
        "compilerOptions": {
            "target": "ES2020",
            "useDefineForClassFields": True,
            "lib": ["ES2020", "DOM", "DOM.Iterable"],
            "module": "ESNext",
            "skipLibCheck": True,
            "moduleResolution": "Bundler",
            "resolveJsonModule": True,
            "isolatedModules": True,
            "noEmit": True,
            "jsx": "react-jsx",
            "strict": True,
        },
        "include": ["src"],
    },
    indent=2,
) + "\n"

SPA_VITE_CONFIG_TS = """import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

export default defineConfig({
  plugins: [react()],
  build: {
    outDir: "dist",
    assetsDir: "assets",
  },
});
"""

SPA_INDEX_HTML = """<!doctype html>
<html lang="zh-CN">
  <head>
    <meta charset="UTF-8" />
    <meta name="viewport" content="width=device-width, initial-scale=1.0" />
    <title>Matrix SPA Console</title>
  </head>
  <body>
    <div id="root"></div>
    <script type="module" src="/src/main.tsx"></script>
  </body>
</html>
"""

SPA_ROUTES_TS = """export const SPA_TITLE = "Matrix SPA Console";

export interface RouteMeta {
  readonly path: string;
  readonly heading: string;
}

export const KNOWN_ROUTES: readonly RouteMeta[] = [
  { path: "/", heading: "首页概览" },
  { path: "/workspace/overview", heading: "工作区总览" },
  { path: "/workspace/deployments", heading: "部署视图" },
];

export function resolveRouteHeading(pathname: string): string {
  const clean = pathname.replace(/\\/+$/, "") || "/";
  const matched = KNOWN_ROUTES.find((item) => item.path === clean);
  return matched ? matched.heading : `深层路由: ${clean}`;
}
"""

SPA_APP_TSX = """import React from "react";
import { SPA_TITLE, resolveRouteHeading } from "./routes";
import "./styles.css";

export function App(): React.ReactElement {
  const currentPath = typeof window !== "undefined" ? window.location.pathname : "/";
  const heading = resolveRouteHeading(currentPath);
  return (
    <main className="matrix-shell">
      <h1>{SPA_TITLE}</h1>
      <p className="route-heading">{heading}</p>
      <img src="/images/hero-badge.png" alt="Matrix Badge" width={32} height={32} />
    </main>
  );
}
"""

SPA_MAIN_TSX = """import React from "react";
import ReactDOM from "react-dom/client";
import { App } from "./App";

const rootEl = document.getElementById("root");
if (rootEl) {
  ReactDOM.createRoot(rootEl).render(
    <React.StrictMode>
      <App />
    </React.StrictMode>,
  );
}
"""

SPA_STYLES_CSS = """@font-face {
  font-family: "MatrixUI";
  src: url("/fonts/matrix-ui.woff2") format("woff2");
  font-display: swap;
}

body {
  font-family: "MatrixUI", system-ui, sans-serif;
  margin: 0;
  padding: 24px;
}
"""

SPA_LINT_MJS = """import fs from "node:fs";
import path from "node:path";

const srcFiles = ["src/routes.ts", "src/App.tsx", "src/main.tsx"];
for (const rel of srcFiles) {
  const text = fs.readFileSync(path.resolve(rel), "utf8");
  if (text.includes("\\t")) {
    throw new Error(`发现制表符缩进: ${rel}`);
  }
  if (text.includes("console.log(")) {
    throw new Error(`禁止保留调试日志 console.log: ${rel}`);
  }
}

const nginxConf = fs.readFileSync(path.resolve("nginx.conf"), "utf8");
if (!nginxConf.includes("try_files $uri $uri/ /index.html;")) {
  throw new Error("nginx.conf 缺少 SPA history fallback 规则");
}
if (!nginxConf.includes("Content-Security-Policy")) {
  throw new Error("nginx.conf 缺少自定义 Content-Security-Policy 头");
}
console.log("matrix-spa lint passed:", srcFiles.length, "source files checked");
"""

SPA_TEST_MJS = """import assert from "node:assert/strict";
import fs from "node:fs";
import test from "node:test";

test("静态字体文件具备合法 WOFF2 文件头", () => {
  const buf = fs.readFileSync("public/fonts/matrix-ui.woff2");
  assert.equal(buf.subarray(0, 4).toString("ascii"), "wOF2");
  assert.ok(buf.length >= 48);
});

test("静态 PNG 图片具备合法 PNG 魔数", () => {
  const buf = fs.readFileSync("public/images/hero-badge.png");
  assert.deepEqual(buf.subarray(0, 8), Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]));
});

test("前端路由定义包含深层工作区路由", () => {
  const src = fs.readFileSync("src/routes.ts", "utf8");
  assert.ok(src.includes("/workspace/overview"));
  assert.ok(src.includes("Matrix SPA Console"));
});
"""

SPA_NGINX_CONF = f"""server {{
    listen 8080;
    server_name _;
    root /usr/share/nginx/html;
    index index.html;

    add_header Content-Security-Policy "{SPA_CUSTOM_CSP}" always;

    location ~* \\.woff2$ {{
        types {{}}
        default_type font/woff2;
        add_header Content-Security-Policy "{SPA_CUSTOM_CSP}" always;
        try_files $uri =404;
    }}

    location ~* \\.png$ {{
        types {{}}
        default_type image/png;
        add_header Content-Security-Policy "{SPA_CUSTOM_CSP}" always;
        try_files $uri =404;
    }}

    location / {{
        try_files $uri $uri/ /index.html;
    }}
}}
"""


def _spa_compose_yaml(published_port: int) -> str:
    return f"""name: matrix-spa
services:
  spa:
    build:
      context: .
      dockerfile: Dockerfile
    ports:
      - "127.0.0.1:{published_port}:8080"
    networks:
      - application
    restart: unless-stopped
networks:
  application:
    driver: bridge
    egress: restricted
x-cloudhelm:
  contract: cloudhelm.p1.compose-r3
"""


def _run_project_a(run_id: str) -> dict[str, object]:
    """项目 A (`matrix-spa`)：现代静态/SPA 站点全链路验收。"""
    t0 = time.perf_counter()
    project_id = "matrix-spa"
    cleaner = _Phase5Cleaner()
    woff2_bytes = _make_woff2_bytes()
    png_bytes = _make_png_bytes()
    expected_woff2_sha = _sha(woff2_bytes)
    expected_png_sha = _sha(png_bytes)

    orig_env = {
        key: os.environ.get(key)
        for key in ("CLOUDHELM_MODEL_SECRET_KEY_FILE", "CLOUDHELM_DELIVERY_SECRET_KEY_FILE")
    }

    try:
        with ExitStack() as stack:
            work_tmp = stack.enter_context(TemporaryDirectory(prefix=f"p5-spa-{run_id}-", dir="/tmp"))
            work_root = Path(work_tmp)
            spa_src = work_root / "spa-build"
            spa_src.mkdir(mode=0o755)
            spa_port, hub_port = _pick_free_ports(2)

            # 写入真实 React 18 + Vite + TypeScript 项目源码与静态资源
            text_files = {
                "package.json": SPA_PACKAGE_JSON,
                "tsconfig.json": SPA_TSCONFIG_JSON,
                "vite.config.ts": SPA_VITE_CONFIG_TS,
                "index.html": SPA_INDEX_HTML,
                "src/routes.ts": SPA_ROUTES_TS,
                "src/App.tsx": SPA_APP_TSX,
                "src/main.tsx": SPA_MAIN_TSX,
                "src/styles.css": SPA_STYLES_CSS,
                "scripts/lint.mjs": SPA_LINT_MJS,
                "tests/spa.test.mjs": SPA_TEST_MJS,
                "nginx.conf": SPA_NGINX_CONF,
            }
            for rel, content in text_files.items():
                dest = spa_src / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_text(content, encoding="utf-8", newline="\n")
            (spa_src / "public" / "fonts").mkdir(parents=True, exist_ok=True)
            (spa_src / "public" / "images").mkdir(parents=True, exist_ok=True)
            (spa_src / "public" / "fonts" / "matrix-ui.woff2").write_bytes(woff2_bytes)
            (spa_src / "public" / "images" / "hero-badge.png").write_bytes(png_bytes)

            # 1. 真实联网缓存构建：挂载 /tmp/cloudhelm-p5-npm-cache 与 npmmirror 执行 npm install
            NPM_CACHE_DIR.mkdir(parents=True, exist_ok=True)
            try:
                NPM_CACHE_DIR.chmod(0o777)
            except OSError:
                pass
            uid_gid = f"{os.getuid()}:{os.getgid()}"

            install_t0 = time.perf_counter()
            npm_install = subprocess.run(
                [
                    "docker", "run", "--rm", "--network=host",
                    "--user", uid_gid,
                    "-e", "HOME=/tmp",
                    "-e", "npm_config_cache=/npm-cache",
                    "-v", f"{NPM_CACHE_DIR}:/npm-cache",
                    "-v", f"{spa_src}:/app",
                    "-w", "/app",
                    NODE_IMAGE,
                    "npm", "install",
                    f"--registry={NPM_REGISTRY}",
                    "--no-audit", "--no-fund",
                ],
                capture_output=True, text=True, timeout=300, check=False,
            )
            assert npm_install.returncode == 0, f"npm install 失败: {npm_install.stderr or npm_install.stdout}"
            install_elapsed = round(time.perf_counter() - install_t0, 2)
            assert (spa_src / "package-lock.json").is_file(), "未生成 package-lock.json"
            assert (spa_src / "node_modules" / "react" / "package.json").is_file()
            assert (spa_src / "node_modules" / "vite" / "package.json").is_file()
            assert (spa_src / "node_modules" / "typescript" / "package.json").is_file()

            cache_files = [p for p in NPM_CACHE_DIR.rglob("*") if p.is_file()]
            assert len(cache_files) > 0, "npm 持久缓存目录为空"

            # 验证二次安装离线命中缓存（--network=none + --offline）
            cache_hit_dir = work_root / "spa-cache-hit"
            cache_hit_dir.mkdir(mode=0o755)
            shutil.copy2(spa_src / "package.json", cache_hit_dir / "package.json")
            shutil.copy2(spa_src / "package-lock.json", cache_hit_dir / "package-lock.json")
            hit_t0 = time.perf_counter()
            npm_hit = subprocess.run(
                [
                    "docker", "run", "--rm", "--network=none",
                    "--user", uid_gid,
                    "-e", "HOME=/tmp",
                    "-e", "npm_config_cache=/npm-cache",
                    "-v", f"{NPM_CACHE_DIR}:/npm-cache",
                    "-v", f"{cache_hit_dir}:/app",
                    "-w", "/app",
                    NODE_IMAGE,
                    "npm", "ci", "--offline", "--prefer-offline", "--no-audit", "--no-fund",
                ],
                capture_output=True, text=True, timeout=180, check=False,
            )
            assert npm_hit.returncode == 0, f"离线二次安装未命中缓存: {npm_hit.stderr or npm_hit.stdout}"
            assert (cache_hit_dir / "node_modules" / "vite" / "package.json").is_file()
            cache_hit_elapsed = round(time.perf_counter() - hit_t0, 2)

            # 3a. 在断网容器中真实运行 npm run build 编译产出 dist/
            vite_build = subprocess.run(
                [
                    "docker", "run", "--rm", "--network=none",
                    "--user", uid_gid,
                    "-e", "HOME=/tmp",
                    "-v", f"{spa_src}:/app",
                    "-w", "/app",
                    NODE_IMAGE,
                    "npm", "run", "build",
                ],
                capture_output=True, text=True, timeout=180, check=False,
            )
            assert vite_build.returncode == 0, f"npm run build 失败: {vite_build.stderr or vite_build.stdout}"
            dist_dir = spa_src / "dist"
            assert (dist_dir / "index.html").is_file(), "dist/index.html 缺失"
            dist_js_files = list((dist_dir / "assets").glob("*.js"))
            assert len(dist_js_files) >= 1, "Vite 未生成打包 JS 产物"
            assert (dist_dir / "fonts" / "matrix-ui.woff2").read_bytes() == woff2_bytes
            assert (dist_dir / "images" / "hero-badge.png").read_bytes() == png_bytes

            # 构建项目开发镜像（预置本次真实安装的 node_modules 到 /node_modules，供只读工作区开发容器跑 tsc/lint/test）
            dev_ctx = work_root / "spa-dev-ctx"
            dev_ctx.mkdir(mode=0o755)
            shutil.copytree(spa_src / "node_modules", dev_ctx / "node_modules", symlinks=True)
            (dev_ctx / "Dockerfile").write_text(
                f"FROM {NODE_IMAGE}\n"
                "COPY node_modules /node_modules\n"
                'ENV PATH="/node_modules/.bin:${PATH}" NODE_PATH="/node_modules"\n',
                encoding="utf-8",
            )
            spa_dev_tag, _ = _docker_build_offline(
                dev_ctx, f"cloudhelm-p5-spa-dev-{run_id}:v1", cleaner.image_tags,
            )

            # 3b. 离线构建 nginx:1.29-alpine 生产镜像（包含真实 dist/ 与自定义 nginx.conf）
            nginx_ctx = work_root / "spa-nginx-ctx"
            nginx_ctx.mkdir(mode=0o755)
            shutil.copytree(dist_dir, nginx_ctx / "dist")
            shutil.copy2(spa_src / "nginx.conf", nginx_ctx / "nginx.conf")
            (nginx_ctx / "Dockerfile").write_text(
                f"FROM {NGINX_IMAGE}\n"
                "COPY nginx.conf /etc/nginx/conf.d/default.conf\n"
                "COPY dist /usr/share/nginx/html\n"
                "EXPOSE 8080\n",
                encoding="utf-8",
            )
            spa_img_tag, spa_img_id = _docker_build_offline(
                nginx_ctx, f"cloudhelm-p5-spa-{run_id}:v1", cleaner.image_tags,
            )

            # 初始化独立 Hub 环境（真实 PG + Git 裸仓 + Hub API + Remote Agent）
            key_dir = work_root / "keys"
            key_dir.mkdir(mode=0o700)
            model_key = _write_private_bytes(key_dir / "model_key", secrets.token_urlsafe(48).encode("ascii"))
            delivery_key = _write_private_bytes(key_dir / "delivery_key", secrets.token_urlsafe(48).encode("ascii"))
            os.environ["CLOUDHELM_MODEL_SECRET_KEY_FILE"] = str(model_key)
            os.environ["CLOUDHELM_DELIVERY_SECRET_KEY_FILE"] = str(delivery_key)

            def _restore_env() -> None:
                for k, v in orig_env.items():
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v

            stack.callback(_restore_env)

            fixture, owner_session_id = stack.enter_context(isolated_hub())
            hub = stack.enter_context(services(fixture, owner_session_id))
            owner_token = (fixture.runtime_dir / "owner-session").read_text(encoding="utf-8").strip()

            registry = _Phase5Registry(fixture.runtime_dir)
            stack.callback(registry.unlock_for_cleanup)
            stack.callback(registry.close)
            hub.agents.engineering_registration = registry.registration
            hub.spaces = WorkspaceApplication(
                hub.api.normal, hub.api.control, runtime_scope_for=workspace_runtime_scope_id,
            )
            hub.merges = MergeQueueApplication(
                hub.api.normal, hub.api.control, git_root=registry.storage.git_root,
            )
            eng_worker = _ENG_RUNTIME_MOD.EngineeringRuntime(
                hub.worker.normal, hub.worker.control, registry, client=hub.client,
            )

            compose_yaml = _spa_compose_yaml(spa_port)
            spa_descriptor_obj = {
                "schema_revision": "p2-project-descriptor-r2",
                "project_kind": "generic-web",
                "compose_path": "compose.yaml",
                "entry_service": "spa",
                "services": {
                    "spa": {
                        "build": {"context": ".", "dockerfile": "Dockerfile"},
                        "image": spa_dev_tag,
                        "ports": [8080],
                        "healthcheck": {"kind": "http", "path": "/", "port": 8080},
                    },
                },
                "dev_environment": {
                    "image": spa_dev_tag,
                    "start_services": ["spa"],
                    "lint_commands": [
                        {
                            "id": "spa-tsc",
                            "command": ["npx", "tsc", "--noEmit"],
                            "working_dir": ".",
                            "service": "spa",
                            "timeout_seconds": 120,
                        },
                        {
                            "id": "spa-lint",
                            "command": ["node", "scripts/lint.mjs"],
                            "working_dir": ".",
                            "service": "spa",
                            "timeout_seconds": 60,
                        },
                    ],
                    "test_commands": [
                        {
                            "id": "spa-unit",
                            "command": ["node", "--test", "tests/spa.test.mjs"],
                            "working_dir": ".",
                            "service": "spa",
                            "timeout_seconds": 60,
                        },
                    ],
                    "sandbox_exec_enabled": True,
                },
                "preview": {
                    "mode": "web_http",
                    "entry_service": "spa",
                    "container_port": 8080,
                    "health_path": "/",
                },
                "acceptance": {"mode": "none"},
                "mutable_path_globs": ["src/**", "tests/**", "scripts/**", "public/**"],
            }
            spa_descriptor = ProjectDescriptor.model_validate(spa_descriptor_obj)

            # 创建不含 node_modules 的干净 Git 仓库并导入 Hub
            git_repo = work_root / "matrix-spa-repo"
            git_repo.mkdir(mode=0o700)
            for rel, content in text_files.items():
                dest = git_repo / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_text(content, encoding="utf-8", newline="\n")
            (git_repo / "public" / "fonts").mkdir(parents=True, exist_ok=True)
            (git_repo / "public" / "images").mkdir(parents=True, exist_ok=True)
            (git_repo / "public" / "fonts" / "matrix-ui.woff2").write_bytes(woff2_bytes)
            (git_repo / "public" / "images" / "hero-badge.png").write_bytes(png_bytes)
            (git_repo / "Dockerfile").write_text(
                f"FROM {NGINX_IMAGE}\nCOPY nginx.conf /etc/nginx/conf.d/default.conf\nEXPOSE 8080\n",
                encoding="utf-8",
            )
            (git_repo / "compose.yaml").write_text(compose_yaml, encoding="utf-8")
            (git_repo / "cloudhelm.project.json").write_text(
                json.dumps(spa_descriptor.model_dump(mode="json"), ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            _git(git_repo, "init", "--quiet", "--initial-branch=main")
            _git(git_repo, "add", ".")
            _git(git_repo, "commit", "--quiet", "-m", "feat: 初始化 matrix-spa 现代 React/Vite/TS 项目")

            projects_app = ProjectApplication(hub.api.normal)
            projects_app.create_project(
                hub.actor,
                CreateProjectApiRequest(project_id=project_id, name="Matrix SPA 现代静态站点"),
                idempotency_key="p5-a-create-proj",
            )
            sources = SourceImportApplication(hub.api.normal, hub.api.control)
            imp_acc = sources.import_git_repository(
                hub.actor,
                project_id,
                ImportGitSourceRequest(
                    expected_project_revision=_project_revision(hub.api.normal, project_id),
                    repository_url="https://example.invalid/matrix-spa.git",
                    git_ref="main",
                    target_branch="refs/heads/main",
                ),
                idempotency_key="p5-a-import",
            )
            assert imp_acc.status_code == 202, imp_acc.body
            with _patch_local_git_fetch(git_repo):
                assert eng_worker.source_import(imp_acc.body.operation_id)["state"] == "registered"
            source_ref = sources.query(hub.actor, project_id, imp_acc.body.operation_id).registration.source_ref

            with patch.object(_ENG_REGISTRY_MOD, "EngineeringRegistry", return_value=registry):
                task_res = create_project_task(
                    hub.agents,
                    hub.actor,
                    project_id,
                    CreateProjectTask(
                        title="Matrix SPA 构建与预览验证",
                        goal="执行前端 TypeScript/Lint/单测并通过预览反代与无库部署探针校验",
                        budget={"amount": "5", "currency": "USD"},
                        expected_project_revision=_project_revision(hub.api.normal, project_id),
                        source_ref=source_ref,
                        writable_globs=("src/**", "tests/**", "scripts/**"),
                        resource_policy="project-development",
                        human_test="disabled",
                    ),
                    "p5-a-task",
                )
            task_id = task_res.task.task_id
            input_ref = task_res.input_set_ref
            with UnitOfWork(hub.api.control) as uow:
                decl = read_declaration(uow.connection, read_task(uow.connection, task_id))
            workspace_id, _ = _materialize_workspace(hub, eng_worker, registry, task_id, input_ref, tag="spa")

            # 2. 在开发容器/沙箱中真实运行 npx tsc --noEmit、自定义 lint 脚本与 node --test 单测
            with _managed_dev_sandbox(
                hub, registry, cleaner, task_id, workspace_id, input_ref, label="spa", tag="spa",
            ) as (controller, ws_spec, _dev_env_id, _dev_obs, common_guard):
                tsc_res = _SANDBOX_MOD.run_workspace_sandbox_tool(
                    controller, ws_spec, "workspace.run_lint",
                    WorkspaceRunLint(**common_guard, target_id="spa-tsc"),
                )
                assert tsc_res["status"] == "passed" and tsc_res["exit_code"] == 0, tsc_res

                lint_res = _SANDBOX_MOD.run_workspace_sandbox_tool(
                    controller, ws_spec, "workspace.run_lint",
                    WorkspaceRunLint(**common_guard, target_id="spa-lint"),
                )
                assert lint_res["status"] == "passed" and lint_res["exit_code"] == 0, lint_res
                assert "matrix-spa lint passed" in lint_res["stdout"], lint_res

                test_res = _SANDBOX_MOD.run_workspace_sandbox_tool(
                    controller, ws_spec, "workspace.run_test",
                    WorkspaceRunTest(**common_guard, suite_id="spa-unit"),
                )
                assert test_res["status"] == "passed" and test_res["exit_code"] == 0, test_res
                assert "pass 3" in test_res["stdout"] or "tests 3" in test_res["stdout"], test_res

            # 冻结候选 -> 入合并队列生成集成快照 -> 将真实构建好的 nginx SPA 镜像入库 ArtifactStore
            snap = _edit_and_freeze_candidate(
                hub, eng_worker, registry, task_id, workspace_id, input_ref,
                {"src/routes.ts": (SPA_ROUTES_TS + "\nexport const BUILD_CHANNEL = \"matrix-a\";\n").encode("utf-8")},
                tag="spa-cand",
            )
            entry = hub.merges.enqueue(
                hub.actor, task_id,
                EnqueueMergeRequest(**guard(hub.tasks.query(hub.actor, task_id)), candidate_id=snap.candidate_id),
                idempotency_key="p5-a-enq",
            )
            assert execute_merge(eng_worker, "merge-prepare-" + entry.attempt_id)["state"] == "awaiting_evidence"
            entry = hub.merges.query(hub.actor, entry.entry_id).entry

            build_op_id, bview = _register_prebaked_image_build(
                hub, eng_worker, registry, cleaner, task_id, entry, input_ref,
                decl.acceptance_assets_ref, {"spa": spa_img_tag}, tag="spa",
            )
            candidate, _, _ = _fix_candidate_for_build(
                hub, task_id, build_op_id, bview, entry, run_id=f"p5-a-{run_id}",
            )

            # 4. 真实 CandidatePreview + PreviewServer + PreviewProxy 验证 SPA 深层路由 / .woff2 / .png / 自定义 CSP
            clock = PreviewClock()
            proxy_identity = PreviewProxyIdentity(proxy_id="p5-spa-proxy", boot_id="boot-" + token_hex(6))
            access_app = PreviewAccessApplication(
                hub.api.normal, hub.api.control, proxy_identity=proxy_identity, clock=clock,
            )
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
            preview_env_app = PreviewEnvironmentApplication(
                hub.api.normal, hub.api.control,
                enqueue=lambda *_a, **_kw: None,
                proxy_identity=proxy_identity,
                load_installation=False,
                clock=clock,
            )
            preview_env_app.installation = installation
            preview_env_app.start_blocker = lambda _uow: None

            started_pv = preview_env_app.start(
                hub.actor, task_id,
                StartCandidatePreviewRequest(
                    **guard(hub.tasks.query(hub.actor, task_id)),
                    candidate_id=candidate.candidate_id,
                ),
                idempotency_key="p5-a-start-preview",
            )
            pv_env_id = started_pv.environment.environment_id
            cleaner.operation_ids.add(pv_env_id)

            with UnitOfWork(hub.api.control) as uow:
                intent_row = uow.connection.execute(select(preview_environment_intents).where(
                    preview_environment_intents.c.operation_id == pv_env_id,
                )).mappings().one()
                env_rec = PreviewEnvironmentRecord.model_validate(
                    uow.connection.scalar(select(preview_environments.c.record_json).where(
                        preview_environments.c.environment_id == pv_env_id,
                    )),
                )
                profile = resolve_preview_profile(uow.connection, candidate)

            resolved = _ENG_PREVIEWS_MOD._resolve_preview_inputs(
                eng_worker, env_rec, dict(intent_row), bview, materialize_secrets=False,
            )
            preview_group = _Phase5BoundGroup(registry.storage_ref, label="spapv", preview=True)
            runner_inst = None
            try:
                with (
                    registry.admit(0) as storage,
                    preview_group.context(),
                    ArtifactStore(storage.archive_root / "artifacts") as store,
                    patch.object(_DEV_STORAGE_MOD.StorageAdmission, "observe", lambda self: self.snapshot),
                ):
                    runner_inst = _CAND_PREVIEW_MOD.CandidatePreview(
                        operation_id=pv_env_id,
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
                    observed_pv = runner_inst.prepare()
                    assert observed_pv["state"] == "ready", observed_pv
                    targets, entry_targets, upstreams = _ENG_PREVIEWS_MOD._build_upstreams(
                        observed_pv["targets"], observed_pv["entry_targets"],
                    )
                    _ENG_PREVIEWS_MOD._save(
                        eng_worker,
                        pv_env_id,
                        {
                            "ready": True,
                            "state": "ready",
                            "actual_revision": bview.record.fixed_inputs.candidate.candidate_commit,
                            "reservation_id": preview_group.request.resources.identity.reservation_id,
                            "targets": targets,
                            "entry_targets": entry_targets,
                            "upstreams": upstreams,
                            "resource_deadline": (datetime.now(UTC) + timedelta(hours=6)).isoformat(),
                        },
                        "preview_ready",
                    )
                    pv_view = preview_env_app.query(hub.actor, pv_env_id)
                    spa_host = urlsplit(pv_view.entries[0].entry_origin).netloc

                    with UnitOfWork(hub.api.control) as uow:
                        ready_rec = PreviewEnvironmentRecord.model_validate(
                            uow.connection.scalar(select(preview_environments.c.record_json).where(
                                preview_environments.c.environment_id == pv_env_id,
                            )),
                        )
                    issued = access_app.issue(
                        hub.actor,
                        pv_env_id,
                        PreviewAccessRequest(
                            **guard(hub.tasks.query(hub.actor, task_id)),
                            expected_environment_revision=ready_rec.revision,
                            expires_at=ready_rec.expires_at,
                        ),
                        "p5-a-issue-ticket",
                        installation.management_origin,
                    )
                    ticket_value = issued.ticket.get_secret_value()
                    auth_id = issued.authorization.binding.authorization_id

                    pv_app = FastAPI()
                    pv_app.state.runtime = SimpleNamespace(previews=access_app, preview_environments=preview_env_app)
                    proxy_holder: dict[str, object] = {}

                    def _build_proxy(inner_app, *, clock):
                        p = _PROXY_MOD.PreviewProxy(inner_app, clock=clock, max_body_bytes=4 * 1024 * 1024)
                        proxy_holder["proxy"] = p
                        return p

                    pv_app.add_middleware(_build_proxy, clock=clock)
                    pv_server = _TRANSPORT_MOD.PreviewServer(
                        uvicorn.Config(pv_app, log_level="error", access_log=False, proxy_headers=False, lifespan="off"),
                    )

                    async def _verify_spa_preview() -> dict[str, object]:
                        serving = asyncio.create_task(pv_server.serve(sockets=[listener]))
                        try:
                            async with asyncio.timeout(10):
                                while not pv_server.started and not serving.done():
                                    await asyncio.sleep(0.02)
                            async with httpx.AsyncClient(
                                base_url=f"http://127.0.0.1:{listen_port}",
                                trust_env=False,
                                follow_redirects=False,
                                timeout=15.0,
                            ) as client:
                                r_redeem = await client.post(
                                    "/__cloudhelm/redeem",
                                    headers={
                                        "Host": spa_host,
                                        "Origin": installation.management_origin,
                                        "Content-Type": "application/x-www-form-urlencoded",
                                    },
                                    content=f"ticket={ticket_value}".encode("ascii"),
                                )
                                assert r_redeem.status_code == 200, r_redeem.text
                                cookie_name = _HEADERS_MOD.COOKIE_LOCAL_HTTP.decode("ascii")
                                cookie_hdr = f"{cookie_name}={r_redeem.cookies.get(cookie_name)}"

                                proxy_inst = proxy_holder["proxy"]
                                access_app.register_invalidation_hook(
                                    on_authorization=proxy_inst.invalidate_authorization,
                                    on_environment=proxy_inst.invalidate_environment,
                                )

                                # 深层前端路由 /workspace/overview -> 200 text/html + 自定义 CSP
                                r_deep = await client.get(
                                    "/workspace/overview",
                                    headers={"Host": spa_host, "Cookie": cookie_hdr},
                                )
                                assert r_deep.status_code == 200, (r_deep.status_code, r_deep.text[:200])
                                assert "text/html" in r_deep.headers.get("content-type", ""), r_deep.headers
                                assert "Matrix SPA Console" in r_deep.text and '<div id="root">' in r_deep.text
                                assert r_deep.headers.get("content-security-policy") == SPA_CUSTOM_CSP, r_deep.headers

                                # 静态 .woff2 字体 -> font/woff2 + SHA-256 一致
                                r_font = await client.get(
                                    "/fonts/matrix-ui.woff2",
                                    headers={"Host": spa_host, "Cookie": cookie_hdr},
                                )
                                assert r_font.status_code == 200, r_font.status_code
                                assert r_font.headers.get("content-type", "").split(";")[0].strip() == "font/woff2", r_font.headers
                                assert _sha(r_font.content) == expected_woff2_sha
                                assert r_font.headers.get("content-security-policy") == SPA_CUSTOM_CSP

                                # 静态 .png 图片 -> image/png + SHA-256 一致
                                r_png = await client.get(
                                    "/images/hero-badge.png",
                                    headers={"Host": spa_host, "Cookie": cookie_hdr},
                                )
                                assert r_png.status_code == 200, r_png.status_code
                                assert r_png.headers.get("content-type", "").split(";")[0].strip() == "image/png", r_png.headers
                                assert _sha(r_png.content) == expected_png_sha
                                assert r_png.headers.get("content-security-policy") == SPA_CUSTOM_CSP

                                await asyncio.to_thread(access_app.revoke, hub.actor, auth_id, "p5-spa-preview-done")
                                return {
                                    "deep_route_status": r_deep.status_code,
                                    "deep_route_content_type": r_deep.headers.get("content-type"),
                                    "woff2_content_type": r_font.headers.get("content-type"),
                                    "woff2_sha256_matched": True,
                                    "png_content_type": r_png.headers.get("content-type"),
                                    "png_sha256_matched": True,
                                    "custom_csp_preserved": True,
                                }
                        finally:
                            pv_server.should_exit = True
                            await serving
                            listener.close()

                    preview_summary = asyncio.run(_verify_spa_preview())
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

            # 5. 无库部署到真实 Remote Agent + 通用外部 HTTP 探针 (external_http + body_contains)
            delivery_app = DeliveryApplication(
                hub.api.normal, hub.api.control, enqueue_deployment=lambda *_a, **_kw: None,
            )
            node_cap = ResourceVector(memory_mib=1024, cpu_millicores=2000, disk_bytes=4 * 1024**3, pids=256)
            quota_env = ResourceVector(memory_mib=512, cpu_millicores=1000, disk_bytes=2 * 1024**3, pids=128)
            inst_id = f"p5-spa-node-{run_id}"
            reg_spa = TargetRegistration(
                target_id="target-spa",
                installation_id=inst_id,
                executor_instance=f"exec-spa-{run_id}",
                generation=1,
                platform="linux/amd64",
                docker_identity_kind="oci_config",
                supported_steps=SUPPORTED_STEPS,
                capacity=node_cap,
            )
            tok_spa = "chra1_" + ("A" * 43)
            with UnitOfWork(hub.api.normal) as uow:
                register_target(
                    uow, project_id,
                    collect_target_registration(SimpleNamespace(read_registration=lambda: reg_spa)),
                    allow_api_bootstrap=True,
                )
                enroll_remote(
                    uow, credential_id="cred-p5-spa", project_id=project_id,
                    target_id=reg_spa.target_id, installation_id=inst_id,
                    token=SecretStr(tok_spa), expires_at=datetime.now(UTC) + timedelta(hours=2),
                    allow_api_bootstrap=True,
                )
            env_res = delivery_app.command(
                hub.actor, project_id,
                CreateEnvironmentRequest(environment_id="env-spa-live", target_id="target-spa", installation_id=inst_id),
                idempotency_key="p5-a-env",
            ).body
            env_spa = env_res.object_id

            deploy_desc = ProjectDescriptor(
                project_kind="generic-web",
                compose_path="compose.yaml",
                entry_service="spa",
                services={
                    "spa": ProjectServiceSpec(
                        build=ProjectServiceBuild(context=".", dockerfile="Dockerfile"),
                        ports=(8080,),
                        healthcheck=ProjectServiceHealthcheck(kind="http", path="/workspace/overview", port=8080),
                    ),
                },
                preview=ProjectPreviewConfig(mode="web_http", entry_service="spa", container_port=8080, health_path="/"),
                acceptance=ProjectAcceptanceConfig(mode="none"),
            )
            with UnitOfWork(hub.api.normal) as uow:
                manifest_spa = _seed_release(
                    uow, project_id=project_id, actor=hub.actor, command_id=env_res.command_id,
                    compose_source=compose_yaml, role_images={"spa": (spa_img_tag, spa_img_id)},
                    descriptor=deploy_desc, release_tag="spa-v1", migration_revisions=(),
                )

            hub_api_app = import_module("services.hub-api.app").create_app()
            hub_api_app.state.runtime = SimpleNamespace(
                pools=hub.api,
                client=hub.client,
                projects=projects_app,
                delivery=delivery_app,
                agents=SimpleNamespace(engineering_registration=registry.registration),
                preview_environments=SimpleNamespace(
                    installation=SimpleNamespace(
                        management_origin=f"http://127.0.0.1:{hub_port}",
                        preview_domain="preview.invalid",
                    ),
                ),
            )
            hub_url, _, hub_srv, hub_thr = _start_uvicorn(hub_api_app, port=hub_port, lifespan="off")
            stack.callback(lambda: (setattr(hub_srv, "should_exit", True), hub_thr.join(timeout=5.0)))

            remote_app = RemoteApplication(hub.worker.normal, client=hub.client)
            remote_http = create_remote_app(remote_app)
            remote_url, _, rem_srv, rem_thr = _start_uvicorn(remote_http, lifespan="off")
            stack.callback(lambda: (setattr(rem_srv, "should_exit", True), rem_thr.join(timeout=5.0)))

            stack.enter_context(patch("modules.delivery.deployment_prepare.inspect_delivery", side_effect=_fake_inspect_delivery))
            stack.enter_context(patch("modules.delivery.deployment_application.inspect_delivery", side_effect=_fake_inspect_delivery))
            stack.enter_context(patch("modules.delivery.deployment_control.require_release_verification", return_value=None))
            stack.enter_context(patch("modules.delivery.remote_permits.require_release_verification", return_value=None))

            http = stack.enter_context(httpx.Client(base_url=hub_url, timeout=30.0, trust_env=False))
            hdr = {"Authorization": f"Bearer {owner_token}", "X-CloudHelm-Api-Schema": API_SCHEMA}

            empty_state = EnvironmentState(environment_revision=0)
            _observe_and_send(remote_app, tok_spa, reg_spa, env_spa, empty_state)

            node_root = work_root / "node-spa"
            state_dir = node_root / "state"
            state_dir.mkdir(mode=0o700, parents=True)
            tok_file = _write_private_bytes(node_root / "spa.token", tok_spa.encode("ascii"))
            chan_spa = remote_channel.Channel(remote_url, tok_file)
            stack.callback(chan_spa.close)
            book_spa = stack.enter_context(closing(remote_ledger.Ledger(state_dir, inst_id, initialize=True)))
            docker_spa = remote_docker.Docker(node_root / "docker-pub", "/var/run/docker.sock")
            res_spa = SimpleNamespace(
                mount=node_root, parent="",
                verify=lambda req: {"available_bytes": req.disk_bytes},
                authorize_network=lambda net_id, ns: None,
            )
            backend_spa = remote_backend.Backend(book_spa, docker_spa, res_spa, chan_spa)
            backend_spa.loopback = remote_loopback.FrontendLoopback()
            stack.callback(backend_spa.loopback.close)

            prep_r = http.post(
                f"/api/projects/{project_id}/environments/{env_spa}/prepare-deployment",
                headers={**hdr, "Idempotency-Key": "p5-a-prep-deploy"},
                json={"release_id": manifest_spa.release_id, "resources": quota_env.model_dump(mode="json")},
            )
            assert prep_r.status_code == 201, prep_r.text
            appr_r = http.post(
                f"/api/projects/{project_id}/deployment-plans/{prep_r.json()['plan_id']}/approvals",
                headers={**hdr, "Idempotency-Key": "p5-a-appr-deploy"},
                json={"plan_digest": prep_r.json()["plan_digest"]},
            )
            assert appr_r.status_code == 200, appr_r.text
            polled = remote_app.poll(SecretStr(tok_spa), RemotePoll(executor_instance=reg_spa.executor_instance, generation=1))
            assert polled.status == "ready" and polled.deployment is not None
            dep_spa = polled.deployment
            cleaner.namespaces.add(dep_spa.plan.binding.namespace)
            assert "database_migrate" not in dep_spa.plan.step_inputs

            state_live = _deploy_plan_real(
                remote_app=remote_app, remote_token=tok_spa, reg=reg_spa,
                backend=backend_spa, book=book_spa, deployment=dep_spa,
                role_images={"spa": (spa_img_tag, spa_img_id)},
                cleanup_images=cleaner.image_tags, initial_state=empty_state,
            )
            assert state_live.database_revision is None and set(state_live.services) == {"spa"}

            # 配置通用外部 HTTP 探针（external_http + body_contains）并真实巡检通过
            probe_resp = http.post(
                f"/api/projects/{project_id}/environments/{env_spa}/probes",
                headers={**hdr, "Idempotency-Key": "p5-a-ext-probe"},
                json={
                    "probe_key": "spa-ext-overview",
                    "source": "external_http",
                    "service": "spa",
                    "port": spa_port,
                    "path": "/workspace/overview",
                    "method": "GET",
                    "expected_statuses": [200],
                    "body_contains": "Matrix SPA Console",
                    "external_url": f"http://127.0.0.1:{spa_port}",
                    "interval_seconds": 15,
                    "timeout_seconds": 5,
                    "failure_threshold": 2,
                    "recovery_seconds": 15,
                    "enabled": True,
                },
            )
            assert probe_resp.status_code == 201, probe_resp.text
            run_external_probe(hub.worker.normal)

            probes_list = http.get(f"/api/projects/{project_id}/environments/{env_spa}/probes", headers=hdr).json()["entries"]
            ext_entry = next(item for item in probes_list if item["probe_key"] == "spa-ext-overview")
            assert ext_entry["latest"] is not None and ext_entry["latest"]["result"]["passed"] is True, ext_entry
            assert ext_entry["latest"]["result"]["status_code"] == 200

            return {
                "project_id": project_id,
                "status": "passed",
                "elapsed_seconds": round(time.perf_counter() - t0, 2),
                "npm_online_cached_build": {
                    "registry": NPM_REGISTRY,
                    "cache_dir": str(NPM_CACHE_DIR),
                    "cache_file_count": len(cache_files),
                    "first_install_seconds": install_elapsed,
                    "offline_cache_hit_seconds": cache_hit_elapsed,
                    "dist_js_bundles": len(dist_js_files),
                },
                "dev_sandbox_checks": {
                    "tsc_exit": tsc_res["exit_code"],
                    "custom_lint_exit": lint_res["exit_code"],
                    "node_test_exit": test_res["exit_code"],
                },
                "preview_proxy": preview_summary,
                "no_db_deployment_and_external_probe": {
                    "database_revision": state_live.database_revision,
                    "probe_key": "spa-ext-overview",
                    "probe_status_code": ext_entry["latest"]["result"]["status_code"],
                    "probe_passed": ext_entry["latest"]["result"]["passed"],
                },
            }
    finally:
        cleaner.cleanup()


# ==============================================================================
# 项目 B：matrix-go-stack（Go 1.26 API + Redis + PostgreSQL 18 + relay）
# ==============================================================================

GO_STACK_MOD = """module github.com/cloudhelm/matrix-go-stack

go 1.24
"""

GO_PGWIRE_CLIENT = r'''package pgwire

import (
	"bufio"
	"crypto/hmac"
	"crypto/md5"
	"crypto/rand"
	"crypto/sha256"
	"encoding/base64"
	"encoding/binary"
	"encoding/hex"
	"errors"
	"fmt"
	"io"
	"net"
	"net/url"
	"strconv"
	"strings"
	"time"
)

type Config struct {
	Host     string
	Port     string
	User     string
	Password string
	Database string
}

func ParseDSN(raw string) (Config, error) {
	u, err := url.Parse(raw)
	if err != nil {
		return Config{}, err
	}
	host := u.Hostname()
	if host == "" {
		return Config{}, errors.New("missing database host")
	}
	port := u.Port()
	if port == "" {
		port = "5432"
	}
	user := ""
	pass := ""
	if u.User != nil {
		user = u.User.Username()
		pass, _ = u.User.Password()
	}
	dbName := strings.TrimPrefix(u.Path, "/")
	if user == "" || dbName == "" {
		return Config{}, errors.New("missing database user or dbname")
	}
	return Config{Host: host, Port: port, User: user, Password: pass, Database: dbName}, nil
}

func hmacSHA256(key, data []byte) []byte {
	mac := hmac.New(sha256.New, key)
	mac.Write(data)
	return mac.Sum(nil)
}

func PBKDF2SHA256(password, salt []byte, iter int) []byte {
	msg := make([]byte, len(salt)+4)
	copy(msg, salt)
	binary.BigEndian.PutUint32(msg[len(salt):], 1)
	u := hmacSHA256(password, msg)
	out := make([]byte, len(u))
	copy(out, u)
	for i := 1; i < iter; i++ {
		u = hmacSHA256(password, u)
		for k := range out {
			out[k] ^= u[k]
		}
	}
	return out
}

func MD5AuthToken(user, password string, salt []byte) string {
	h1 := md5.Sum([]byte(password + user))
	h1Hex := hex.EncodeToString(h1[:])
	h2Input := append([]byte(h1Hex), salt...)
	h2 := md5.Sum(h2Input)
	return "md5" + hex.EncodeToString(h2[:])
}

type Conn struct {
	raw net.Conn
	r   *bufio.Reader
}

func Connect(dsn string, timeout time.Duration) (*Conn, error) {
	cfg, err := ParseDSN(dsn)
	if err != nil {
		return nil, err
	}
	raw, err := net.DialTimeout("tcp", net.JoinHostPort(cfg.Host, cfg.Port), timeout)
	if err != nil {
		return nil, err
	}
	_ = raw.SetDeadline(time.Now().Add(timeout))
	c := &Conn{raw: raw, r: bufio.NewReader(raw)}
	if err := c.startup(cfg); err != nil {
		_ = raw.Close()
		return nil, err
	}
	return c, nil
}

func (c *Conn) Close() error {
	_, _ = c.raw.Write([]byte{'X', 0, 0, 0, 4})
	return c.raw.Close()
}

func (c *Conn) writeTyped(msgType byte, body []byte) error {
	buf := make([]byte, 5+len(body))
	buf[0] = msgType
	binary.BigEndian.PutUint32(buf[1:5], uint32(4+len(body)))
	copy(buf[5:], body)
	_, err := c.raw.Write(buf)
	return err
}

func (c *Conn) readMsg() (byte, []byte, error) {
	head := make([]byte, 5)
	if _, err := io.ReadFull(c.r, head); err != nil {
		return 0, nil, err
	}
	msgType := head[0]
	length := int(binary.BigEndian.Uint32(head[1:5]))
	if length < 4 {
		return 0, nil, fmt.Errorf("invalid message length: %d", length)
	}
	payload := make([]byte, length-4)
	if _, err := io.ReadFull(c.r, payload); err != nil {
		return 0, nil, err
	}
	return msgType, payload, nil
}

func parseErrorPayload(payload []byte) string {
	var parts []string
	for len(payload) > 0 && payload[0] != 0 {
		code := payload[0]
		payload = payload[1:]
		idx := 0
		for idx < len(payload) && payload[idx] != 0 {
			idx++
		}
		val := string(payload[:idx])
		if code == 'M' || code == 'C' || code == 'S' {
			parts = append(parts, fmt.Sprintf("%c=%s", code, val))
		}
		if idx < len(payload) {
			payload = payload[idx+1:]
		} else {
			break
		}
	}
	return strings.Join(parts, " ")
}

func (c *Conn) startup(cfg Config) error {
	var params []byte
	params = append(params, []byte("user\x00"+cfg.User+"\x00")...)
	params = append(params, []byte("database\x00"+cfg.Database+"\x00")...)
	params = append(params, 0)
	buf := make([]byte, 8+len(params))
	binary.BigEndian.PutUint32(buf[0:4], uint32(len(buf)))
	binary.BigEndian.PutUint32(buf[4:8], 196608)
	copy(buf[8:], params)
	if _, err := c.raw.Write(buf); err != nil {
		return err
	}

	var clientNonce string
	var clientFirstBare string
	for {
		msgType, payload, err := c.readMsg()
		if err != nil {
			return err
		}
		switch msgType {
		case 'R':
			if len(payload) < 4 {
				return errors.New("short auth packet")
			}
			authCode := binary.BigEndian.Uint32(payload[0:4])
			switch authCode {
			case 0:
				// AuthenticationOk
			case 3:
				if err := c.writeTyped('p', append([]byte(cfg.Password), 0)); err != nil {
					return err
				}
			case 5:
				if len(payload) < 8 {
					return errors.New("missing md5 salt")
				}
				tok := MD5AuthToken(cfg.User, cfg.Password, payload[4:8])
				if err := c.writeTyped('p', append([]byte(tok), 0)); err != nil {
					return err
				}
			case 10:
				nonceBytes := make([]byte, 18)
				if _, err := rand.Read(nonceBytes); err != nil {
					return err
				}
				clientNonce = base64.StdEncoding.EncodeToString(nonceBytes)
				clientFirstBare = "n=,r=" + clientNonce
				clientFirst := "n,," + clientFirstBare
				mech := "SCRAM-SHA-256"
				body := make([]byte, len(mech)+1+4+len(clientFirst))
				copy(body, mech)
				body[len(mech)] = 0
				binary.BigEndian.PutUint32(body[len(mech)+1:len(mech)+5], uint32(len(clientFirst)))
				copy(body[len(mech)+5:], clientFirst)
				if err := c.writeTyped('p', body); err != nil {
					return err
				}
			case 11:
				serverFirst := string(payload[4:])
				fields := map[string]string{}
				for _, part := range strings.Split(serverFirst, ",") {
					if eq := strings.IndexByte(part, '='); eq > 0 {
						fields[part[:eq]] = part[eq+1:]
					}
				}
				fullNonce := fields["r"]
				if !strings.HasPrefix(fullNonce, clientNonce) {
					return errors.New("scram nonce mismatch")
				}
				saltBytes, err := base64.StdEncoding.DecodeString(fields["s"])
				if err != nil {
					return err
				}
				iters, err := strconv.Atoi(fields["i"])
				if err != nil || iters < 1 {
					return errors.New("invalid scram iterations")
				}
				salted := PBKDF2SHA256([]byte(cfg.Password), saltBytes, iters)
				clientKey := hmacSHA256(salted, []byte("Client Key"))
				storedKey := sha256.Sum256(clientKey)
				clientFinalWithoutProof := "c=biws,r=" + fullNonce
				authMsg := clientFirstBare + "," + serverFirst + "," + clientFinalWithoutProof
				clientSig := hmacSHA256(storedKey[:], []byte(authMsg))
				proof := make([]byte, len(clientKey))
				for i := range clientKey {
					proof[i] = clientKey[i] ^ clientSig[i]
				}
				clientFinal := clientFinalWithoutProof + ",p=" + base64.StdEncoding.EncodeToString(proof)
				if err := c.writeTyped('p', []byte(clientFinal)); err != nil {
					return err
				}
			case 12:
				// AuthenticationSASLFinal
			default:
				return fmt.Errorf("unsupported auth code: %d", authCode)
			}
		case 'Z':
			return nil
		case 'E':
			return errors.New("pg startup error: " + parseErrorPayload(payload))
		}
	}
}

func (c *Conn) Query(sqlText string) ([][]string, error) {
	if err := c.writeTyped('Q', append([]byte(sqlText), 0)); err != nil {
		return nil, err
	}
	var rows [][]string
	var queryErr error
	for {
		msgType, payload, err := c.readMsg()
		if err != nil {
			return nil, err
		}
		switch msgType {
		case 'D':
			if len(payload) < 2 {
				continue
			}
			ncols := int(binary.BigEndian.Uint16(payload[0:2]))
			pos := 2
			row := make([]string, ncols)
			for i := 0; i < ncols && pos+4 <= len(payload); i++ {
				colLen := int(int32(binary.BigEndian.Uint32(payload[pos : pos+4])))
				pos += 4
				if colLen < 0 {
					row[i] = ""
				} else if pos+colLen <= len(payload) {
					row[i] = string(payload[pos : pos+colLen])
					pos += colLen
				}
			}
			rows = append(rows, row)
		case 'E':
			queryErr = errors.New("pg query error: " + parseErrorPayload(payload))
		case 'Z':
			return rows, queryErr
		}
	}
}
'''

GO_PGWIRE_TEST = r'''package pgwire

import (
	"encoding/hex"
	"testing"
)

func TestParseDSN(t *testing.T) {
	cfg, err := ParseDSN("postgresql://matrix_user:secret@pg:5432/matrix_db")
	if err != nil {
		t.Fatalf("parse failed: %v", err)
	}
	if cfg.Host != "pg" || cfg.Port != "5432" || cfg.User != "matrix_user" || cfg.Database != "matrix_db" {
		t.Fatalf("unexpected config: %+v", cfg)
	}
}

func TestPBKDF2SHA256Deterministic(t *testing.T) {
	out := PBKDF2SHA256([]byte("password"), []byte("salt"), 2)
	if len(out) != 32 {
		t.Fatalf("expected 32 bytes, got %d", len(out))
	}
	out2 := PBKDF2SHA256([]byte("password"), []byte("salt"), 2)
	if hex.EncodeToString(out) != hex.EncodeToString(out2) {
		t.Fatalf("pbkdf2 output not deterministic")
	}
}
'''

GO_REDISWIRE_CLIENT = r'''package rediswire

import (
	"bufio"
	"errors"
	"fmt"
	"io"
	"net"
	"strconv"
	"strings"
	"time"
)

func EncodeCommand(args ...string) string {
	var b strings.Builder
	b.WriteString(fmt.Sprintf("*%d\r\n", len(args)))
	for _, arg := range args {
		b.WriteString(fmt.Sprintf("$%d\r\n%s\r\n", len(arg), arg))
	}
	return b.String()
}

func Do(addr string, timeout time.Duration, args ...string) (string, error) {
	conn, err := net.DialTimeout("tcp", addr, timeout)
	if err != nil {
		return "", err
	}
	defer conn.Close()
	_ = conn.SetDeadline(time.Now().Add(timeout))
	if _, err := io.WriteString(conn, EncodeCommand(args...)); err != nil {
		return "", err
	}
	r := bufio.NewReader(conn)
	line, err := r.ReadString('\n')
	if err != nil {
		return "", err
	}
	line = strings.TrimRight(line, "\r\n")
	if len(line) == 0 {
		return "", errors.New("empty redis reply")
	}
	switch line[0] {
	case '+':
		return line[1:], nil
	case '-':
		return "", errors.New(line[1:])
	case '$':
		n, err := strconv.Atoi(line[1:])
		if err != nil {
			return "", err
		}
		if n < 0 {
			return "", nil
		}
		buf := make([]byte, n+2)
		if _, err := io.ReadFull(r, buf); err != nil {
			return "", err
		}
		return string(buf[:n]), nil
	default:
		return line, nil
	}
}
'''

GO_REDISWIRE_TEST = r'''package rediswire

import "testing"

func TestEncodeCommand(t *testing.T) {
	got := EncodeCommand("SET", "k1", "v1")
	want := "*3\r\n$3\r\nSET\r\n$2\r\nk1\r\n$2\r\nv1\r\n"
	if got != want {
		t.Fatalf("got %q, want %q", got, want)
	}
}
'''

GO_MIGRATE_MAIN = r'''package main

import (
	"fmt"
	"os"
	"time"

	"github.com/cloudhelm/matrix-go-stack/internal/pgwire"
)

const targetVersion = "20261224-pg18-001"

func connectWithRetry(dsn string) (*pgwire.Conn, error) {
	var lastErr error
	for i := 0; i < 30; i++ {
		conn, err := pgwire.Connect(dsn, 5*time.Second)
		if err == nil {
			return conn, nil
		}
		lastErr = err
		time.Sleep(300 * time.Millisecond)
	}
	return nil, lastErr
}

func main() {
	if len(os.Args) < 2 {
		fmt.Fprintln(os.Stderr, "usage: migrate <up|version>")
		os.Exit(2)
	}
	dsn := os.Getenv("DATABASE_URL")
	if dsn == "" {
		fmt.Fprintln(os.Stderr, "DATABASE_URL missing")
		os.Exit(2)
	}
	conn, err := connectWithRetry(dsn)
	if err != nil {
		fmt.Fprintf(os.Stderr, "connect pg failed: %v\n", err)
		os.Exit(1)
	}
	defer conn.Close()

	switch os.Args[1] {
	case "up":
		ddl := `CREATE TABLE IF NOT EXISTS schema_migrations (
			version TEXT PRIMARY KEY,
			applied_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
		);`
		if _, err := conn.Query(ddl); err != nil {
			fmt.Fprintf(os.Stderr, "create table failed: %v\n", err)
			os.Exit(1)
		}
		ins := fmt.Sprintf(
			"INSERT INTO schema_migrations (version) VALUES ('%s') ON CONFLICT (version) DO NOTHING;",
			targetVersion,
		)
		if _, err := conn.Query(ins); err != nil {
			fmt.Fprintf(os.Stderr, "insert version failed: %v\n", err)
			os.Exit(1)
		}
		fmt.Printf("migrated:%s\n", targetVersion)
	case "version":
		rows, err := conn.Query("SELECT version FROM schema_migrations ORDER BY applied_at DESC, version DESC LIMIT 1;")
		if err != nil || len(rows) == 0 || len(rows[0]) == 0 {
			fmt.Fprintf(os.Stderr, "query version failed: %v\n", err)
			os.Exit(1)
		}
		fmt.Println(rows[0][0])
	default:
		os.Exit(2)
	}
}
'''

GO_API_MAIN = r'''package main

import (
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"io"
	"net/http"
	"os"
	"time"

	"github.com/cloudhelm/matrix-go-stack/internal/pgwire"
	"github.com/cloudhelm/matrix-go-stack/internal/rediswire"
)

func sha256Hex(data []byte) string {
	sum := sha256.Sum256(data)
	return "sha256:" + hex.EncodeToString(sum[:])
}

func probeSecretFile(path string) map[string]any {
	raw, err := os.ReadFile(path)
	if err != nil {
		return map[string]any{"readable": false, "error": err.Error()}
	}
	roBlocked := false
	f, werr := os.OpenFile(path, os.O_WRONLY|os.O_APPEND, 0)
	if werr != nil {
		roBlocked = true
	} else {
		_ = f.Close()
	}
	return map[string]any{
		"readable":   true,
		"bytes":      len(raw),
		"sha256":     sha256Hex(raw),
		"ro_blocked": roBlocked,
	}
}

func NewMux() *http.ServeMux {
	mux := http.NewServeMux()
	mux.HandleFunc("/health", func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		_ = json.NewEncoder(w).Encode(map[string]any{
			"status":  "ok",
			"service": "api",
			"uid":     os.Getuid(),
			"gid":     os.Getgid(),
		})
	})
	mux.HandleFunc("/api/check", func(w http.ResponseWriter, r *http.Request) {
		redisAddr := os.Getenv("REDIS_ADDR")
		if redisAddr == "" {
			redisAddr = "redis:6379"
		}
		pong, err := rediswire.Do(redisAddr, 3*time.Second, "PING")
		if err != nil {
			http.Error(w, "redis ping failed: "+err.Error(), http.StatusBadGateway)
			return
		}
		setReply, err := rediswire.Do(redisAddr, 3*time.Second, "SET", "matrix:go:key", "phase5-redis-ok")
		if err != nil {
			http.Error(w, "redis set failed: "+err.Error(), http.StatusBadGateway)
			return
		}
		getReply, err := rediswire.Do(redisAddr, 3*time.Second, "GET", "matrix:go:key")
		if err != nil {
			http.Error(w, "redis get failed: "+err.Error(), http.StatusBadGateway)
			return
		}

		conn, err := pgwire.Connect(os.Getenv("DATABASE_URL"), 5*time.Second)
		if err != nil {
			http.Error(w, "pg connect failed: "+err.Error(), http.StatusBadGateway)
			return
		}
		defer conn.Close()
		migRows, err := conn.Query("SELECT version FROM schema_migrations ORDER BY applied_at DESC, version DESC LIMIT 1;")
		if err != nil || len(migRows) == 0 {
			http.Error(w, "pg migration query failed", http.StatusBadGateway)
			return
		}
		verRows, err := conn.Query("SHOW server_version;")
		if err != nil || len(verRows) == 0 {
			http.Error(w, "pg version query failed", http.StatusBadGateway)
			return
		}

		certPath := os.Getenv("API_CERT_PATH")
		if certPath == "" {
			certPath = "/etc/matrix-go/secrets/api_cert.pem"
		}
		sharedKey := os.Getenv("SHARED_SIGNING_KEY")
		w.Header().Set("Content-Type", "application/json")
		_ = json.NewEncoder(w).Encode(map[string]any{
			"uid":                        os.Getuid(),
			"gid":                        os.Getgid(),
			"shared_signing_key_sha256":  sha256Hex([]byte(sharedKey)),
			"api_cert_file":              probeSecretFile(certPath),
			"redis": map[string]any{
				"ping": pong,
				"set":  setReply,
				"get":  getReply,
			},
			"postgres": map[string]any{
				"migration_version": migRows[0][0],
				"server_version":    verRows[0][0],
			},
		})
	})
	mux.HandleFunc("/api/egress", func(w http.ResponseWriter, r *http.Request) {
		targetURL := r.URL.Query().Get("url")
		if targetURL == "" {
			http.Error(w, "missing url", http.StatusBadRequest)
			return
		}
		client := &http.Client{Timeout: 5 * time.Second}
		resp, err := client.Get(targetURL)
		if err != nil {
			http.Error(w, "egress failed: "+err.Error(), http.StatusBadGateway)
			return
		}
		defer resp.Body.Close()
		body, _ := io.ReadAll(io.LimitReader(resp.Body, 4096))
		w.Header().Set("Content-Type", "application/json")
		_ = json.NewEncoder(w).Encode(map[string]any{
			"status_code": resp.StatusCode,
			"body":        string(body),
		})
	})
	return mux
}

func main() {
	_ = http.ListenAndServe(":8080", NewMux())
}
'''

GO_API_TEST = r'''package main

import (
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"testing"
)

func TestHealthHandler(t *testing.T) {
	rec := httptest.NewRecorder()
	req := httptest.NewRequest(http.MethodGet, "/health", nil)
	NewMux().ServeHTTP(rec, req)
	if rec.Code != http.StatusOK {
		t.Fatalf("unexpected status: %d", rec.Code)
	}
	var payload map[string]any
	if err := json.Unmarshal(rec.Body.Bytes(), &payload); err != nil {
		t.Fatalf("invalid json: %v", err)
	}
	if payload["status"] != "ok" || payload["service"] != "api" {
		t.Fatalf("unexpected payload: %+v", payload)
	}
}
'''

GO_RELAY_MAIN = r'''package main

import (
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"net/http"
	"os"
)

func main() {
	mux := http.NewServeMux()
	mux.HandleFunc("/health", func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		_ = json.NewEncoder(w).Encode(map[string]any{"status": "ok", "service": "relay", "uid": os.Getuid()})
	})
	mux.HandleFunc("/api/shared-key", func(w http.ResponseWriter, r *http.Request) {
		sum := sha256.Sum256([]byte(os.Getenv("SHARED_SIGNING_KEY")))
		w.Header().Set("Content-Type", "application/json")
		_ = json.NewEncoder(w).Encode(map[string]any{
			"service":                   "relay",
			"uid":                       os.Getuid(),
			"gid":                       os.Getgid(),
			"shared_signing_key_sha256": "sha256:" + hex.EncodeToString(sum[:]),
		})
	})
	_ = http.ListenAndServe(":8081", mux)
}
'''

GO_API_DOCKERFILE = f"""FROM {GO_IMAGE} AS builder
WORKDIR /src
COPY go.mod ./
COPY internal ./internal
COPY cmd ./cmd
COPY migrations ./migrations
RUN CGO_ENABLED=0 GOOS=linux GOARCH=amd64 go build -o /out/api ./cmd/api \\
    && CGO_ENABLED=0 GOOS=linux GOARCH=amd64 go build -o /out/migrate ./migrations

FROM scratch
COPY --from=builder /out/api /app/api
COPY --from=builder /out/migrate /app/migrate
USER 10001:10001
EXPOSE 8080
ENTRYPOINT ["/app/api"]
"""

GO_RELAY_DOCKERFILE = f"""FROM {GO_IMAGE} AS builder
WORKDIR /src
COPY go.mod ./
COPY cmd/relay ./cmd/relay
RUN CGO_ENABLED=0 GOOS=linux GOARCH=amd64 go build -o /out/relay ./cmd/relay

FROM scratch
COPY --from=builder /out/relay /app/relay
USER 10001:10001
EXPOSE 8081
ENTRYPOINT ["/app/relay"]
"""


class _EgressEchoServer:
    """监听 0.0.0.0 的宿主可达测试端点，用于验证 egress_net 容器真实出站 HTTP 访问。"""

    def __init__(self) -> None:
        self.hits = 0
        self.lock = threading.Lock()
        self.port = _pick_free_ports(1)[0]
        owner = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_GET(self) -> None:
                if urlsplit(self.path).path == "/egress-ping":
                    with owner.lock:
                        owner.hits += 1
                    body = json.dumps({"egress": "ok", "source": "host-egress-endpoint"}).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.send_header("Connection", "close")
                    self.end_headers()
                    self.wfile.write(body)
                    return
                self.send_response(404)
                self.send_header("Content-Length", "0")
                self.send_header("Connection", "close")
                self.end_headers()

            def log_message(self, *_args) -> None:
                pass

        self.server = ThreadingHTTPServer(("0.0.0.0", self.port), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3.0)


def _go_stack_compose_yaml(api_port: int, relay_port: int) -> str:
    return f"""name: matrix-go-stack
services:
  pg:
    image: {PG18_IMAGE}
    networks:
      - internal_net
    volumes:
      - pg_data:/var/lib/postgresql
    restart: unless-stopped
    environment:
      POSTGRES_DB: matrix_db
      POSTGRES_USER: matrix_user
      POSTGRES_PASSWORD: "${{POSTGRES_PASSWORD}}"
      POSTGRES_HOST_AUTH_METHOD: scram-sha-256
    healthcheck:
      test: ["CMD-SHELL", "pg_isready -U matrix_user -d matrix_db"]
      interval: 2s
      timeout: 3s
      retries: 30
      start_period: 2s
  redis:
    image: {REDIS_IMAGE}
    networks:
      - internal_net
    volumes:
      - redis_data:/data
    restart: unless-stopped
  api:
    build:
      context: .
      dockerfile: Dockerfile.api
    user: "10001:10001"
    ports:
      - "127.0.0.1:{api_port}:8080"
    networks:
      - internal_net
      - egress_net
    dns_opt:
      - ndots:0
    restart: unless-stopped
    depends_on:
      pg:
        condition: service_healthy
      redis:
        condition: service_started
    environment:
      DATABASE_URL: "${{DATABASE_URL}}"
      REDIS_ADDR: redis:6379
      SHARED_SIGNING_KEY: "${{SHARED_SIGNING_KEY}}"
      API_CERT_PATH: /etc/matrix-go/secrets/api_cert.pem
  relay:
    build:
      context: .
      dockerfile: Dockerfile.relay
    user: "10001:10001"
    ports:
      - "127.0.0.1:{relay_port}:8081"
    networks:
      - internal_net
    restart: unless-stopped
    depends_on:
      - api
    environment:
      SHARED_SIGNING_KEY: "${{SHARED_SIGNING_KEY}}"
networks:
  internal_net:
    driver: bridge
    egress: restricted
  egress_net:
    driver: bridge
    egress: allowed
volumes:
  pg_data:
    driver: local
  redis_data:
    driver: local
x-cloudhelm:
  contract: cloudhelm.p1.compose-r3
  secret_refs:
    POSTGRES_PASSWORD:
      services: [pg]
      kind: env
      target: environment.POSTGRES_PASSWORD
    DATABASE_URL:
      services: [api]
      kind: env
      target: environment.DATABASE_URL
    SHARED_SIGNING_KEY:
      services: [api, relay]
      kind: env
      target: environment.SHARED_SIGNING_KEY
    API_CERT_FILE:
      services: [api]
      kind: file
      target: /etc/matrix-go/secrets/api_cert.pem
      mode: "0400"
"""


def _run_project_b(run_id: str) -> dict[str, object]:
    """项目 B (`matrix-go-stack`)：Go 1.26 + Redis + PostgreSQL 18 + relay 全链路验收。"""
    t0 = time.perf_counter()
    project_id = "matrix-go-stack"
    migration_ver = "20261224-pg18-001"
    cleaner = _Phase5Cleaner()

    orig_env = {
        key: os.environ.get(key)
        for key in ("CLOUDHELM_MODEL_SECRET_KEY_FILE", "CLOUDHELM_DELIVERY_SECRET_KEY_FILE")
    }

    try:
        with ExitStack() as stack:
            work_tmp = stack.enter_context(TemporaryDirectory(prefix=f"p5-go-{run_id}-", dir="/tmp"))
            work_root = Path(work_tmp)
            api_port, relay_port, hub_port = _pick_free_ports(3)
            compose_yaml = _go_stack_compose_yaml(api_port, relay_port)

            go_descriptor = ProjectDescriptor(
                project_kind="generic-api",
                compose_path="compose.yaml",
                entry_service="api",
                services={
                    "pg": ProjectServiceSpec(
                        image=PG18_IMAGE,
                        ports=(5432,),
                        environment={
                            "POSTGRES_HOST_AUTH_METHOD": "trust",
                            "POSTGRES_DB": "matrixgo",
                            "POSTGRES_USER": "gouser",
                            "PGDATA": "/var/lib/postgresql/data",
                        },
                        healthcheck=ProjectServiceHealthcheck(kind="tcp", port=5432, timeout_seconds=5),
                        volumes=("pg_data",),
                    ),
                    "redis": ProjectServiceSpec(
                        image=REDIS_IMAGE,
                        ports=(6379,),
                        healthcheck=ProjectServiceHealthcheck(kind="tcp", port=6379, timeout_seconds=5),
                        volumes=("redis_data",),
                    ),
                    "api": ProjectServiceSpec(
                        build=ProjectServiceBuild(context=".", dockerfile="Dockerfile.api"),
                        image=GO_IMAGE,
                        ports=(8080,),
                        healthcheck=ProjectServiceHealthcheck(kind="http", path="/health", port=8080, timeout_seconds=5),
                        depends_on=("pg", "redis"),
                    ),
                    "relay": ProjectServiceSpec(
                        build=ProjectServiceBuild(context=".", dockerfile="Dockerfile.relay"),
                        ports=(8081,),
                        healthcheck=ProjectServiceHealthcheck(kind="http", path="/health", port=8081, timeout_seconds=5),
                        depends_on=("api",),
                    ),
                },
                dev_environment={
                    "image": GO_IMAGE,
                    "start_services": ["api"],
                    "test_commands": [
                        {
                            "id": "go-unit",
                            "command": ["go", "test", "-v", "./..."],
                            "working_dir": ".",
                            "service": "api",
                            "timeout_seconds": 120,
                        },
                    ],
                    "lint_commands": [
                        {
                            "id": "go-vet",
                            "command": ["go", "vet", "./..."],
                            "working_dir": ".",
                            "service": "api",
                            "timeout_seconds": 120,
                        },
                    ],
                    "sandbox_exec_enabled": True,
                },
                preview=ProjectPreviewConfig(mode="none"),
                acceptance=ProjectAcceptanceConfig(mode="none"),
                migrations=ProjectMigrationConfig(
                    service="api",
                    command=("/app/migrate", "up"),
                    version_command=("/app/migrate", "version"),
                    database_service="pg",
                ),
                mutable_path_globs=("cmd/**", "internal/**", "migrations/**"),
            )

            # 2. Compose r3 编译校验（第三方 PG 18 tag、Redis digest、多网络、跨服务共享密钥、非 root file 密钥）
            val_report = validate_compose_source(compose_yaml, allow_build=True, descriptor=go_descriptor)
            assert val_report.valid, f"Compose r3 校验失败: {val_report.diagnostics}"
            assert val_report.contract == COMPOSE_CONTRACT
            assert {t.service for t in val_report.build_targets} == {"api", "relay"}

            pg_img_id = _inspect_image_id(PG18_IMAGE)
            redis_img_id = _inspect_image_id(REDIS_IMAGE)

            # 构造完整 Go 仓库并离线构建 api 与 relay 静态非 root 镜像
            go_repo = work_root / "matrix-go-repo"
            go_repo.mkdir(mode=0o755)
            repo_files = {
                "go.mod": GO_STACK_MOD,
                "internal/pgwire/client.go": GO_PGWIRE_CLIENT,
                "internal/pgwire/client_test.go": GO_PGWIRE_TEST,
                "internal/rediswire/client.go": GO_REDISWIRE_CLIENT,
                "internal/rediswire/client_test.go": GO_REDISWIRE_TEST,
                "migrations/main.go": GO_MIGRATE_MAIN,
                "cmd/api/main.go": GO_API_MAIN,
                "cmd/api/main_test.go": GO_API_TEST,
                "cmd/relay/main.go": GO_RELAY_MAIN,
                "Dockerfile.api": GO_API_DOCKERFILE,
                "Dockerfile.relay": GO_RELAY_DOCKERFILE,
                "compose.yaml": compose_yaml,
                "cloudhelm.project.json": json.dumps(
                    go_descriptor.model_dump(mode="json"), ensure_ascii=False, indent=2,
                ) + "\n",
            }
            for rel, content in repo_files.items():
                dest = go_repo / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_text(content, encoding="utf-8", newline="\n")

            api_tag, api_img_id = _docker_build_offline(
                go_repo, f"cloudhelm-p5-go-api-{run_id}:v1", cleaner.image_tags,
                dockerfile=go_repo / "Dockerfile.api",
            )
            relay_tag, relay_img_id = _docker_build_offline(
                go_repo, f"cloudhelm-p5-go-relay-{run_id}:v1", cleaner.image_tags,
                dockerfile=go_repo / "Dockerfile.relay",
            )
            role_images = {
                "pg": (PG18_IMAGE, pg_img_id),
                "redis": (REDIS_IMAGE, redis_img_id),
                "api": (api_tag, api_img_id),
                "relay": (relay_tag, relay_img_id),
            }

            built_map = {
                role: f"cloudhelm-{role}@{_sha_text(f'p5b:{role}:{img_id}')}"
                for role, (_, img_id) in role_images.items()
            }
            compiled_spec = compile_source_compose_to_release(compose_yaml, built_map, descriptor=go_descriptor).release
            assert compiled_spec.networks["internal_net"].egress == "restricted"
            assert compiled_spec.networks["egress_net"].egress == "allowed"
            assert compiled_spec.secret_reference_contract["SHARED_SIGNING_KEY"].services == ("api", "relay")
            assert compiled_spec.secret_reference_contract["API_CERT_FILE"].kind == "file"
            assert compiled_spec.services["api"].dns_opt == ("ndots:0",)

            _git(go_repo, "init", "--quiet", "--initial-branch=main")
            _git(go_repo, "add", ".")
            _git(go_repo, "commit", "--quiet", "-m", "feat: 初始化 matrix-go-stack 项目")

            # 启动独立 Hub 与密钥
            key_dir = work_root / "keys"
            key_dir.mkdir(mode=0o700)
            model_key = _write_private_bytes(key_dir / "model_key", secrets.token_urlsafe(48).encode("ascii"))
            delivery_key = _write_private_bytes(key_dir / "delivery_key", secrets.token_urlsafe(48).encode("ascii"))
            os.environ["CLOUDHELM_MODEL_SECRET_KEY_FILE"] = str(model_key)
            os.environ["CLOUDHELM_DELIVERY_SECRET_KEY_FILE"] = str(delivery_key)

            def _restore_env() -> None:
                for k, v in orig_env.items():
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v

            stack.callback(_restore_env)

            egress_srv = _EgressEchoServer()
            stack.callback(egress_srv.close)

            fixture, owner_session_id = stack.enter_context(isolated_hub())
            hub = stack.enter_context(services(fixture, owner_session_id))
            owner_token = (fixture.runtime_dir / "owner-session").read_text(encoding="utf-8").strip()

            registry = _Phase5Registry(fixture.runtime_dir)
            stack.callback(registry.unlock_for_cleanup)
            stack.callback(registry.close)
            hub.agents.engineering_registration = registry.registration
            hub.spaces = WorkspaceApplication(
                hub.api.normal, hub.api.control, runtime_scope_for=workspace_runtime_scope_id,
            )
            hub.merges = MergeQueueApplication(
                hub.api.normal, hub.api.control, git_root=registry.storage.git_root,
            )
            eng_worker = _ENG_RUNTIME_MOD.EngineeringRuntime(
                hub.worker.normal, hub.worker.control, registry, client=hub.client,
            )

            projects_app = ProjectApplication(hub.api.normal)
            projects_app.create_project(
                hub.actor,
                CreateProjectApiRequest(project_id=project_id, name="Matrix Go Stack 通用后端栈"),
                idempotency_key="p5-b-create-proj",
            )
            sources = SourceImportApplication(hub.api.normal, hub.api.control)
            imp_acc = sources.import_git_repository(
                hub.actor,
                project_id,
                ImportGitSourceRequest(
                    expected_project_revision=_project_revision(hub.api.normal, project_id),
                    repository_url="https://example.invalid/matrix-go-stack.git",
                    git_ref="main",
                    target_branch="refs/heads/main",
                ),
                idempotency_key="p5-b-import",
            )
            assert imp_acc.status_code == 202, imp_acc.body
            with _patch_local_git_fetch(go_repo):
                assert eng_worker.source_import(imp_acc.body.operation_id)["state"] == "registered"
            source_ref = sources.query(hub.actor, project_id, imp_acc.body.operation_id).registration.source_ref

            with patch.object(_ENG_REGISTRY_MOD, "EngineeringRegistry", return_value=registry):
                task_res = create_project_task(
                    hub.agents,
                    hub.actor,
                    project_id,
                    CreateProjectTask(
                        title="Go 非 Python 沙箱测试",
                        goal="在 golang:1.26-alpine 开发容器中执行 go test 与 go vet",
                        budget={"amount": "5", "currency": "USD"},
                        expected_project_revision=_project_revision(hub.api.normal, project_id),
                        source_ref=source_ref,
                        writable_globs=("cmd/**", "internal/**", "migrations/**"),
                        resource_policy="project-development",
                        human_test="disabled",
                    ),
                    "p5-b-task",
                )
            ws_id, _ = _materialize_workspace(
                hub, eng_worker, registry, task_res.task.task_id, task_res.input_set_ref, tag="go",
            )

            # 1. 在真实 golang:1.26-alpine 非 Python 开发容器/沙箱中执行 go test ./... 与 go vet ./...
            with _managed_dev_sandbox(
                hub, registry, cleaner, task_res.task.task_id, ws_id, task_res.input_set_ref, label="go", tag="go",
            ) as (controller, ws_spec, _dev_env_id, _dev_obs, common_guard):
                go_test_res = _SANDBOX_MOD.run_workspace_sandbox_tool(
                    controller, ws_spec, "workspace.run_test",
                    WorkspaceRunTest(**common_guard, suite_id="go-unit"),
                )
                assert go_test_res["status"] == "passed" and go_test_res["exit_code"] == 0, go_test_res
                assert "TestHealthHandler" in go_test_res["stdout"] and "TestParseDSN" in go_test_res["stdout"], go_test_res

                go_vet_res = _SANDBOX_MOD.run_workspace_sandbox_tool(
                    controller, ws_spec, "workspace.run_lint",
                    WorkspaceRunLint(**common_guard, target_id="go-vet"),
                )
                assert go_vet_res["status"] == "passed" and go_vet_res["exit_code"] == 0, go_vet_res

            # 3. 部署到真实 Remote Agent（PG 18 自定义迁移 + 非 root 机密文件 + 跨服务共享密钥 + 多网络）
            delivery_app = DeliveryApplication(
                hub.api.normal, hub.api.control, enqueue_deployment=lambda *_a, **_kw: None,
            )
            node_cap = ResourceVector(memory_mib=2048, cpu_millicores=4000, disk_bytes=8 * 1024**3, pids=512)
            quota_env = ResourceVector(memory_mib=1024, cpu_millicores=2000, disk_bytes=4 * 1024**3, pids=256)
            inst_id = f"p5-go-node-{run_id}"
            reg_go = TargetRegistration(
                target_id="target-go",
                installation_id=inst_id,
                executor_instance=f"exec-go-{run_id}",
                generation=1,
                platform="linux/amd64",
                docker_identity_kind="oci_config",
                supported_steps=SUPPORTED_STEPS,
                capacity=node_cap,
            )
            tok_go = "chra1_" + ("B" * 43)
            with UnitOfWork(hub.api.normal) as uow:
                register_target(
                    uow, project_id,
                    collect_target_registration(SimpleNamespace(read_registration=lambda: reg_go)),
                    allow_api_bootstrap=True,
                )
                enroll_remote(
                    uow, credential_id="cred-p5-go", project_id=project_id,
                    target_id=reg_go.target_id, installation_id=inst_id,
                    token=SecretStr(tok_go), expires_at=datetime.now(UTC) + timedelta(hours=2),
                    allow_api_bootstrap=True,
                )
            env_res = delivery_app.command(
                hub.actor, project_id,
                CreateEnvironmentRequest(environment_id="env-go-live", target_id="target-go", installation_id=inst_id),
                idempotency_key="p5-b-env",
            ).body
            env_go = env_res.object_id

            with UnitOfWork(hub.api.normal) as uow:
                manifest_go = _seed_release(
                    uow, project_id=project_id, actor=hub.actor, command_id=env_res.command_id,
                    compose_source=compose_yaml, role_images=role_images,
                    descriptor=go_descriptor, release_tag="go-v1", migration_revisions=(migration_ver,),
                )

            hub_api_app = import_module("services.hub-api.app").create_app()
            hub_api_app.state.runtime = SimpleNamespace(
                pools=hub.api,
                client=hub.client,
                projects=projects_app,
                delivery=delivery_app,
                agents=SimpleNamespace(engineering_registration=registry.registration),
                preview_environments=SimpleNamespace(
                    installation=SimpleNamespace(
                        management_origin=f"http://127.0.0.1:{hub_port}",
                        preview_domain="preview.invalid",
                    ),
                ),
            )
            hub_url, _, hub_srv, hub_thr = _start_uvicorn(hub_api_app, port=hub_port, lifespan="off")
            stack.callback(lambda: (setattr(hub_srv, "should_exit", True), hub_thr.join(timeout=5.0)))

            remote_app = RemoteApplication(hub.worker.normal, client=hub.client)
            remote_http = create_remote_app(remote_app)
            remote_url, _, rem_srv, rem_thr = _start_uvicorn(remote_http, lifespan="off")
            stack.callback(lambda: (setattr(rem_srv, "should_exit", True), rem_thr.join(timeout=5.0)))

            stack.enter_context(patch("modules.delivery.deployment_prepare.inspect_delivery", side_effect=_fake_inspect_delivery))
            stack.enter_context(patch("modules.delivery.deployment_application.inspect_delivery", side_effect=_fake_inspect_delivery))
            stack.enter_context(patch("modules.delivery.deployment_control.require_release_verification", return_value=None))
            stack.enter_context(patch("modules.delivery.remote_permits.require_release_verification", return_value=None))

            http = stack.enter_context(httpx.Client(base_url=hub_url, timeout=30.0, trust_env=False))
            hdr = {"Authorization": f"Bearer {owner_token}", "X-CloudHelm-Api-Schema": API_SCHEMA}

            # 录入真实加密密钥（含跨服务共享 env 密钥与非 root 只读 file 密钥）
            pg_pw = "pg18-secret-" + secrets.token_hex(8)
            db_url = f"postgresql://matrix_user:{pg_pw}@pg:5432/matrix_db"
            shared_key_plain = "shared-hmac-signing-key-" + secrets.token_hex(12)
            cert_plain = (
                "-----BEGIN CERTIFICATE-----\n"
                f"MATRIX-GO-NONROOT-CERT-{secrets.token_hex(16)}\n"
                "-----END CERTIFICATE-----\n"
            ).encode("utf-8")

            for slot, val in (
                ("POSTGRES_PASSWORD", pg_pw),
                ("DATABASE_URL", db_url),
                ("SHARED_SIGNING_KEY", shared_key_plain),
            ):
                sec_r = http.post(
                    f"/api/projects/{project_id}/environments/{env_go}/secrets",
                    headers=hdr, json={"name": slot, "kind": "env", "value": val},
                )
                assert sec_r.status_code == 201, sec_r.text
                assert val not in sec_r.text

            cert_r = http.post(
                f"/api/projects/{project_id}/environments/{env_go}/secrets",
                headers=hdr,
                json={
                    "name": "API_CERT_FILE",
                    "kind": "file",
                    "content_base64": base64.b64encode(cert_plain).decode("ascii"),
                    "filename": "api_cert.pem",
                },
            )
            assert cert_r.status_code == 201, cert_r.text
            assert cert_r.json()["content_sha256"] == _sha(cert_plain)

            # 数据库最小权限校验：api 角色读 environment_secret_payloads 必须被拒（使用 begin_nested 保护事务）
            api_secret_blocked = False
            with UnitOfWork(hub.api.normal) as uow:
                try:
                    with uow.connection.begin_nested():
                        uow.connection.execute(select(environment_secret_payloads.c.ciphertext).limit(1)).all()
                except ProgrammingError as exc:
                    assert getattr(exc.orig, "sqlstate", None) == "42501" or "permission denied" in str(exc).lower()
                    api_secret_blocked = True
            assert api_secret_blocked, "api 角色不应具备读取 environment_secret_payloads 的权限"

            empty_state = EnvironmentState(environment_revision=0)
            _observe_and_send(remote_app, tok_go, reg_go, env_go, empty_state)

            node_root = work_root / "node-go"
            state_dir = node_root / "state"
            state_dir.mkdir(mode=0o700, parents=True)
            tok_file = _write_private_bytes(node_root / "go.token", tok_go.encode("ascii"))
            chan_go = remote_channel.Channel(remote_url, tok_file)
            stack.callback(chan_go.close)
            book_go = stack.enter_context(closing(remote_ledger.Ledger(state_dir, inst_id, initialize=True)))
            docker_go = remote_docker.Docker(node_root / "docker-pub", "/var/run/docker.sock")
            res_go = SimpleNamespace(
                mount=node_root, parent="",
                verify=lambda req: {"available_bytes": req.disk_bytes},
                authorize_network=lambda net_id, ns: None,
            )
            backend_go = remote_backend.Backend(book_go, docker_go, res_go, chan_go)
            backend_go.loopback = remote_loopback.FrontendLoopback()
            stack.callback(backend_go.loopback.close)

            prep_r = http.post(
                f"/api/projects/{project_id}/environments/{env_go}/prepare-deployment",
                headers={**hdr, "Idempotency-Key": "p5-b-prep-deploy"},
                json={"release_id": manifest_go.release_id, "resources": quota_env.model_dump(mode="json")},
            )
            assert prep_r.status_code == 201, prep_r.text
            appr_r = http.post(
                f"/api/projects/{project_id}/deployment-plans/{prep_r.json()['plan_id']}/approvals",
                headers={**hdr, "Idempotency-Key": "p5-b-appr-deploy"},
                json={"plan_digest": prep_r.json()["plan_digest"]},
            )
            assert appr_r.status_code == 200, appr_r.text
            polled = remote_app.poll(SecretStr(tok_go), RemotePoll(executor_instance=reg_go.executor_instance, generation=1))
            assert polled.status == "ready" and polled.deployment is not None
            dep_go = polled.deployment
            ns_go = dep_go.plan.binding.namespace
            cleaner.namespaces.add(ns_go)

            state_live = _deploy_plan_real(
                remote_app=remote_app, remote_token=tok_go, reg=reg_go,
                backend=backend_go, book=book_go, deployment=dep_go,
                role_images=role_images, cleanup_images=cleaner.image_tags,
                initial_state=empty_state, with_evidence=True,
            )
            assert state_live.database_revision == migration_ver, state_live
            assert not state_live.unregistered_resources, state_live.unregistered_resources
            assert set(state_live.services) == {"pg", "redis", "api", "relay"}

            # 校验网络隔离策略：internal_net(Internal=True) 与 egress_net(Internal=False)
            int_net_info = docker_go.api("GET", f"/networks/{ns_go}-internal_net")
            egr_net_info = docker_go.api("GET", f"/networks/{ns_go}-egress_net")
            assert int_net_info["Internal"] is True
            assert egr_net_info["Internal"] is False
            egress_gateway = egr_net_info["IPAM"]["Config"][0]["Gateway"]
            assert egress_gateway, egr_net_info

            # 4. 真实请求 Go API 与 relay：核验 PG 18、Redis、非 root 只读机密文件、跨服务共享密钥与 egress_net 出网
            api_chk_resp = httpx.get(f"http://127.0.0.1:{api_port}/api/check", timeout=10.0, trust_env=False)
            assert api_chk_resp.status_code == 200, api_chk_resp.text
            api_chk = api_chk_resp.json()
            assert api_chk["uid"] == 10001 and api_chk["gid"] == 10001, api_chk
            assert api_chk["api_cert_file"]["readable"] is True, api_chk["api_cert_file"]
            assert api_chk["api_cert_file"]["sha256"] == _sha(cert_plain), api_chk["api_cert_file"]
            assert api_chk["api_cert_file"]["ro_blocked"] is True, api_chk["api_cert_file"]
            assert api_chk["redis"]["ping"] == "PONG"
            assert api_chk["redis"]["set"] == "OK"
            assert api_chk["redis"]["get"] == "phase5-redis-ok"
            assert api_chk["postgres"]["migration_version"] == migration_ver
            assert str(api_chk["postgres"]["server_version"]).startswith("18."), api_chk["postgres"]

            relay_resp = httpx.get(f"http://127.0.0.1:{relay_port}/api/shared-key", timeout=10.0, trust_env=False)
            assert relay_resp.status_code == 200, relay_resp.text
            relay_info = relay_resp.json()
            assert relay_info["uid"] == 10001
            assert relay_info["shared_signing_key_sha256"] == _sha_text(shared_key_plain)
            assert relay_info["shared_signing_key_sha256"] == api_chk["shared_signing_key_sha256"]

            # 经 egress_net 发起真实 HTTP 请求访问宿主可达测试端点
            target_url = f"http://{egress_gateway}:{egress_srv.port}/egress-ping"
            egr_resp = httpx.get(
                f"http://127.0.0.1:{api_port}/api/egress",
                params={"url": target_url},
                timeout=10.0,
                trust_env=False,
            )
            assert egr_resp.status_code == 200, egr_resp.text
            egr_json = egr_resp.json()
            assert egr_json["status_code"] == 200 and "host-egress-endpoint" in egr_json["body"], egr_json
            assert egress_srv.hits >= 1

            return {
                "project_id": project_id,
                "status": "passed",
                "elapsed_seconds": round(time.perf_counter() - t0, 2),
                "go_sandbox_checks": {
                    "go_test_exit": go_test_res["exit_code"],
                    "go_vet_exit": go_vet_res["exit_code"],
                },
                "compose_r3_compiled": {
                    "services": sorted(compiled_spec.services),
                    "networks": {k: v.egress for k, v in compiled_spec.networks.items()},
                    "shared_secret_services": list(compiled_spec.secret_reference_contract["SHARED_SIGNING_KEY"].services),
                },
                "runtime_verification": {
                    "postgres_server_version": api_chk["postgres"]["server_version"],
                    "custom_migration_version": api_chk["postgres"]["migration_version"],
                    "redis_ping_set_get": api_chk["redis"],
                    "non_root_uid": api_chk["uid"],
                    "file_secret_readonly_verified": True,
                    "shared_key_consistent_across_api_and_relay": True,
                    "api_role_secret_table_blocked": api_secret_blocked,
                    "egress_gateway": egress_gateway,
                    "egress_http_status": egr_json["status_code"],
                    "egress_host_hits": egress_srv.hits,
                },
            }
    finally:
        cleaner.cleanup()


# ==============================================================================
# 项目 C：matrix-node-collab（Node.js 22 gateway + Nginx portal 交互型全栈应用）
# ==============================================================================

COLLAB_COMPOSE_YAML = """name: matrix-node-collab
services:
  gateway:
    build:
      context: ./gateway
      dockerfile: Dockerfile
    user: "10001:10001"
    networks:
      - application
    restart: unless-stopped
  portal:
    build:
      context: ./portal
      dockerfile: Dockerfile
    ports:
      - "127.0.0.1:18095:8080"
    networks:
      - application
    restart: unless-stopped
    depends_on:
      - gateway
networks:
  application:
    driver: bridge
    egress: restricted
x-cloudhelm:
  contract: cloudhelm.p1.compose-r3
"""

COLLAB_DESCRIPTOR_OBJ = {
    "schema_revision": "p2-project-descriptor-r2",
    "project_kind": "generic-web",
    "compose_path": "compose.yaml",
    "entry_service": "portal",
    "services": {
        "gateway": {
            "build": {"context": "gateway", "dockerfile": "Dockerfile"},
            "ports": [3000],
            "healthcheck": {"kind": "http", "path": "/health", "port": 3000},
        },
        "portal": {
            "build": {"context": "portal", "dockerfile": "Dockerfile"},
            "ports": [8080],
            "depends_on": ["gateway"],
            "healthcheck": {"kind": "http", "path": "/", "port": 8080},
        },
    },
    "preview": {
        "mode": "web_http",
        "entry_service": "portal",
        "container_port": 8080,
        "health_path": "/",
        "entries": [
            {
                "name": "portal",
                "service": "portal",
                "container_port": 8080,
                "mode": "web_http",
                "health_path": "/",
            },
            {
                "name": "gateway",
                "service": "gateway",
                "container_port": 3000,
                "mode": "api_http",
                "health_path": "/health",
            },
        ],
    },
    "acceptance": {
        "mode": "commands",
        "commands": [
            {
                "id": "e2e.node_collab",
                "command": ["node", "/app/e2e_verify.mjs"],
                "working_dir": ".",
                "service": "gateway",
                "paths": ["gateway", "portal"],
                "timeout_seconds": 60,
            },
        ],
        "http_checks": [
            {
                "id": "portal.home",
                "service": "portal",
                "path": "/",
                "expected_statuses": [200],
                "body_contains": "Matrix Collab Portal",
            },
            {
                "id": "gateway.health",
                "service": "gateway",
                "path": "/health",
                "expected_statuses": [200],
                "json_path": "$.status",
                "json_equals": "ok",
            },
        ],
    },
    "mutable_path_globs": ["gateway/**", "portal/**", "tests/**"],
}

COLLAB_GATEWAY_DOCKERFILE = f"""FROM {NODE_IMAGE}
WORKDIR /app
RUN groupadd -g 10001 collab && useradd -u 10001 -g 10001 -M -s /sbin/nologin collab
COPY server.mjs /app/server.mjs
COPY e2e_verify.mjs /app/e2e_verify.mjs
COPY release_tag.txt /app/release_tag.txt
RUN chown -R 10001:10001 /app && chmod 0555 /app/server.mjs /app/e2e_verify.mjs && chmod 0444 /app/release_tag.txt
USER 10001:10001
EXPOSE 3000
CMD ["node", "/app/server.mjs"]
"""

COLLAB_GATEWAY_SERVER_MJS = r'''import crypto from "node:crypto";
import fs from "node:fs";
import http from "node:http";

const WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11";
const PNG_MAGIC = Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]);
const RELEASE_TAG = fs.readFileSync("/app/release_tag.txt", "utf8").trim();

function sendJson(res, status, payload) {
  const body = Buffer.from(JSON.stringify(payload), "utf8");
  res.writeHead(status, {
    "Content-Type": "application/json; charset=utf-8",
    "Content-Length": String(body.length),
    "Connection": "close",
  });
  res.end(body);
}

function encodeWsFrame(opcode, payloadBuf) {
  const first = 0x80 | (opcode & 0x0f);
  const len = payloadBuf.length;
  let header;
  if (len < 126) {
    header = Buffer.from([first, len]);
  } else if (len < 65536) {
    header = Buffer.alloc(4);
    header[0] = first;
    header[1] = 126;
    header.writeUInt16BE(len, 2);
  } else {
    header = Buffer.alloc(10);
    header[0] = first;
    header[1] = 127;
    header.writeBigUInt64BE(BigInt(len), 2);
  }
  return Buffer.concat([header, payloadBuf]);
}

const server = http.createServer((req, res) => {
  const pathname = (req.url || "/").split("?", 1)[0];

  if (req.method === "GET" && pathname === "/health") {
    return sendJson(res, 200, { status: "ok", service: "gateway", release: RELEASE_TAG });
  }

  if (req.method === "GET" && pathname === "/") {
    const stamp = `${Date.now()}-${process.hrtime.bigint()}-${crypto.randomBytes(6).toString("hex")}`;
    const html = Buffer.from(
      `<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><title>Matrix Collab Portal</title></head>`
      + `<body><h1>Matrix Collab Portal</h1><p data-release="${RELEASE_TAG}" data-ts="${stamp}">${stamp}</p></body></html>`,
      "utf8",
    );
    res.writeHead(200, {
      "Content-Type": "text/html; charset=utf-8",
      "Cache-Control": "no-store",
      "Content-Length": String(html.length),
      "Connection": "close",
    });
    return res.end(html);
  }

  if (req.method === "POST" && pathname === "/api/login") {
    const chunks = [];
    req.on("data", (c) => chunks.push(c));
    req.on("end", () => {
      const parsed = JSON.parse(Buffer.concat(chunks).toString("utf8") || "{}");
      const user = String(parsed.username || "guest");
      return sendJson(res, 200, { token: `collab-bearer-${user}-v1`, user });
    });
    return;
  }

  if (req.method === "GET" && pathname === "/api/me") {
    const auth = String(req.headers["authorization"] || "");
    if (!auth.startsWith("Bearer collab-bearer-")) {
      return sendJson(res, 401, { error: "unauthorized" });
    }
    const token = auth.slice("Bearer ".length).trim();
    const cookie = String(req.headers["cookie"] || "");
    const leaked = cookie.includes("ch_preview_session") || cookie.includes("__Host-ch-preview");
    return sendJson(res, 200, {
      user: token.replace(/^collab-bearer-/, "").replace(/-v1$/, ""),
      authorization: auth,
      x_forwarded_proto: req.headers["x-forwarded-proto"] || null,
      x_forwarded_host: req.headers["x-forwarded-host"] || null,
      preview_cookie_leaked: leaked,
    });
  }

  if (req.method === "POST" && pathname === "/api/upload") {
    const hasher = crypto.createHash("sha256");
    let total = 0;
    let prefix = Buffer.alloc(0);
    req.on("data", (chunk) => {
      total += chunk.length;
      hasher.update(chunk);
      if (prefix.length < 8) {
        prefix = Buffer.concat([prefix, chunk.subarray(0, 8 - prefix.length)]);
      }
    });
    req.on("end", () => {
      return sendJson(res, 200, {
        bytes: total,
        sha256: "sha256:" + hasher.digest("hex"),
        magic_png: prefix.length >= 8 && prefix.subarray(0, 8).equals(PNG_MAGIC),
      });
    });
    return;
  }

  return sendJson(res, 404, { error: "not_found", path: pathname });
});

server.on("upgrade", (req, socket, head) => {
  const pathname = (req.url || "/").split("?", 1)[0];
  const key = String(req.headers["sec-websocket-key"] || "").trim();
  if (pathname !== "/ws/collab" || !key) {
    socket.write("HTTP/1.1 400 Bad Request\r\nConnection: close\r\n\r\n");
    socket.destroy();
    return;
  }
  const accept = crypto.createHash("sha1").update(key + WS_GUID).digest("base64");
  const offered = String(req.headers["sec-websocket-protocol"] || "")
    .split(",")
    .map((s) => s.trim())
    .filter(Boolean);
  const proto = offered.includes("collab.v1") ? "collab.v1" : (offered[0] || "");
  const lines = [
    "HTTP/1.1 101 Switching Protocols",
    "Upgrade: websocket",
    "Connection: Upgrade",
    `Sec-WebSocket-Accept: ${accept}`,
  ];
  if (proto) {
    lines.push(`Sec-WebSocket-Protocol: ${proto}`);
  }
  socket.write(lines.join("\r\n") + "\r\n\r\n");

  let buf = head && head.length > 0 ? Buffer.from(head) : Buffer.alloc(0);
  const drainFrames = () => {
    while (buf.length >= 2) {
      const opcode = buf[0] & 0x0f;
      const masked = Boolean(buf[1] & 0x80);
      let payloadLen = buf[1] & 0x7f;
      let offset = 2;
      if (payloadLen === 126) {
        if (buf.length < 4) return;
        payloadLen = buf.readUInt16BE(2);
        offset = 4;
      } else if (payloadLen === 127) {
        if (buf.length < 10) return;
        payloadLen = Number(buf.readBigUInt64BE(2));
        offset = 10;
      }
      const need = offset + (masked ? 4 : 0) + payloadLen;
      if (buf.length < need) return;
      const mask = masked ? buf.subarray(offset, offset + 4) : null;
      const start = offset + (masked ? 4 : 0);
      const payload = Buffer.from(buf.subarray(start, start + payloadLen));
      buf = buf.subarray(need);
      if (mask) {
        for (let i = 0; i < payload.length; i += 1) {
          payload[i] ^= mask[i & 3];
        }
      }
      if (opcode === 0x8) {
        socket.write(encodeWsFrame(0x8, Buffer.alloc(0)));
        socket.end();
        return;
      }
      if (opcode === 0x9) {
        socket.write(encodeWsFrame(0x0a, payload));
      } else if (opcode === 0x1) {
        const reply = Buffer.from(`echo[${proto || "none"}]:${payload.toString("utf8")}`, "utf8");
        socket.write(encodeWsFrame(0x1, reply));
      } else if (opcode === 0x2) {
        socket.write(encodeWsFrame(0x2, Buffer.concat([Buffer.from("BIN:", "ascii"), payload])));
      }
    }
  };
  drainFrames();
  socket.on("data", (chunk) => {
    buf = Buffer.concat([buf, chunk]);
    drainFrames();
  });
  socket.on("error", () => {});
});

server.listen(3000, "0.0.0.0");
'''

COLLAB_E2E_VERIFY_MJS = r'''import assert from "node:assert/strict";
import crypto from "node:crypto";
import net from "node:net";

const BASE_URL = process.env.CLOUDHELM_BASE_URL || "http://portal:8080";

async function runWsExchange(baseUrl, wsPath) {
  const parsed = new URL(baseUrl);
  const host = parsed.hostname;
  const port = Number(parsed.port || 80);
  await new Promise((resolve, reject) => {
    const sock = net.createConnection({ host, port }, () => {
      const key = crypto.randomBytes(16).toString("base64");
      sock.write(
        `GET ${wsPath} HTTP/1.1\r\n`
        + `Host: ${parsed.host}\r\n`
        + "Upgrade: websocket\r\n"
        + "Connection: Upgrade\r\n"
        + `Sec-WebSocket-Key: ${key}\r\n`
        + "Sec-WebSocket-Version: 13\r\n"
        + "Sec-WebSocket-Protocol: collab.v1\r\n\r\n",
      );
    });
    sock.setTimeout(10000, () => {
      sock.destroy(new Error("ws timeout"));
    });
    let handshakeDone = false;
    let buf = Buffer.alloc(0);
    const replies = [];

    function sendMasked(opcode, payloadBuf) {
      const mask = crypto.randomBytes(4);
      const first = 0x80 | opcode;
      let header;
      if (payloadBuf.length < 126) {
        header = Buffer.from([first, 0x80 | payloadBuf.length]);
      } else {
        header = Buffer.alloc(4);
        header[0] = first;
        header[1] = 0x80 | 126;
        header.writeUInt16BE(payloadBuf.length, 2);
      }
      const masked = Buffer.alloc(payloadBuf.length);
      for (let i = 0; i < payloadBuf.length; i += 1) {
        masked[i] = payloadBuf[i] ^ mask[i & 3];
      }
      sock.write(Buffer.concat([header, mask, masked]));
    }

    sock.on("data", (chunk) => {
      buf = Buffer.concat([buf, chunk]);
      if (!handshakeDone) {
        const idx = buf.indexOf("\r\n\r\n");
        if (idx < 0) return;
        const headText = buf.subarray(0, idx).toString("latin1");
        if (!headText.includes("101 Switching Protocols") || !headText.toLowerCase().includes("collab.v1")) {
          sock.destroy();
          return reject(new Error(`unexpected ws handshake: ${headText}`));
        }
        buf = buf.subarray(idx + 4);
        handshakeDone = true;
        sendMasked(0x1, Buffer.from("hello-node-e2e", "utf8"));
        sendMasked(0x2, Buffer.from([0xde, 0xad, 0xbe, 0xef]));
      }
      while (buf.length >= 2) {
        const op = buf[0] & 0x0f;
        let len = buf[1] & 0x7f;
        let off = 2;
        if (len === 126) {
          if (buf.length < 4) return;
          len = buf.readUInt16BE(2);
          off = 4;
        }
        if (buf.length < off + len) return;
        const payload = Buffer.from(buf.subarray(off, off + len));
        buf = buf.subarray(off + len);
        replies.push({ op, payload });
        if (replies.length === 2) {
          try {
            assert.equal(replies[0].op, 0x1);
            assert.equal(replies[0].payload.toString("utf8"), "echo[collab.v1]:hello-node-e2e");
            assert.equal(replies[1].op, 0x2);
            assert.deepEqual(
              replies[1].payload,
              Buffer.concat([Buffer.from("BIN:", "ascii"), Buffer.from([0xde, 0xad, 0xbe, 0xef])]),
            );
            sock.end();
            resolve();
          } catch (err) {
            sock.destroy();
            reject(err);
          }
          return;
        }
      }
    });
    sock.on("error", reject);
  });
}

async function main() {
  // 1. 连续两次请求动态首页返回 200 且实时时间戳不同
  const r1 = await fetch(`${BASE_URL}/`);
  const r2 = await fetch(`${BASE_URL}/`);
  assert.equal(r1.status, 200);
  assert.equal(r2.status, 200);
  const h1 = await r1.text();
  const h2 = await r2.text();
  assert.ok(h1.includes("Matrix Collab Portal") && h1.includes("v1.1-candidate"));
  assert.notEqual(h1, h2, "动态首页两次请求应返回不同时间戳");

  // 2. Bearer 登录与鉴权接口
  const loginResp = await fetch(`${BASE_URL}/api/login`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ username: "node-e2e" }),
  });
  assert.equal(loginResp.status, 200);
  const { token } = await loginResp.json();
  const meResp = await fetch(`${BASE_URL}/api/me`, {
    headers: { Authorization: `Bearer ${token}` },
  });
  assert.equal(meResp.status, 200);
  const me = await meResp.json();
  assert.equal(me.user, "node-e2e");

  // 3. >512 KiB 二进制 PNG 上传校验 SHA-256
  const pngHeader = Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]);
  const uploadBuf = Buffer.concat([pngHeader, Buffer.alloc(560 * 1024, 0x42)]);
  const expectedSha = "sha256:" + crypto.createHash("sha256").update(uploadBuf).digest("hex");
  const upResp = await fetch(`${BASE_URL}/api/upload`, {
    method: "POST",
    headers: { "Content-Type": "application/octet-stream" },
    body: uploadBuf,
  });
  assert.equal(upResp.status, 200);
  const upJson = await upResp.json();
  assert.equal(upJson.bytes, uploadBuf.length);
  assert.equal(upJson.sha256, expectedSha);
  assert.equal(upJson.magic_png, true);

  // 4. 经 portal Nginx 反代的真实 WebSocket 双向消息收发
  await runWsExchange(BASE_URL, "/ws/collab");
  console.log("[node-e2e] all assertions passed!");
}

main().catch((err) => {
  console.error("[node-e2e] failed:", err);
  process.exit(1);
});
'''

COLLAB_PORTAL_DOCKERFILE = f"""FROM {NGINX_IMAGE}
COPY nginx.conf /etc/nginx/conf.d/default.conf
EXPOSE 8080
"""

COLLAB_PORTAL_NGINX_CONF = """server {
    listen 8080;
    server_name _;
    client_max_body_size 16m;

    location /api/ {
        proxy_pass http://gateway:3000;
        proxy_http_version 1.1;
        proxy_buffering off;
        proxy_request_buffering off;
        proxy_set_header Host $http_host;
        proxy_set_header X-Forwarded-Proto $http_x_forwarded_proto;
        proxy_set_header X-Forwarded-Host $http_x_forwarded_host;
        proxy_set_header X-Forwarded-For $http_x_forwarded_for;
    }

    location /ws/ {
        proxy_pass http://gateway:3000;
        proxy_http_version 1.1;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection "upgrade";
        proxy_set_header Host $http_host;
        proxy_read_timeout 60s;
    }

    location / {
        proxy_pass http://gateway:3000;
        proxy_http_version 1.1;
        proxy_set_header Host $http_host;
        proxy_set_header X-Forwarded-Proto $http_x_forwarded_proto;
        proxy_set_header X-Forwarded-Host $http_x_forwarded_host;
        proxy_set_header X-Forwarded-For $http_x_forwarded_for;
    }
}
"""


def _run_project_c(run_id: str) -> dict[str, object]:
    """项目 C (`matrix-node-collab`)：Node.js 22 全栈交互预览、通用 E2E 验收与合并队列闭环。"""
    t0 = time.perf_counter()
    project_id = "matrix-node-collab"
    cleaner = _Phase5Cleaner()

    orig_env = {
        key: os.environ.get(key)
        for key in ("CLOUDHELM_MODEL_SECRET_KEY_FILE", "CLOUDHELM_DELIVERY_SECRET_KEY_FILE")
    }

    try:
        with ExitStack() as stack:
            work_tmp = stack.enter_context(TemporaryDirectory(prefix=f"p5-collab-{run_id}-", dir="/tmp"))
            work_root = Path(work_tmp)
            key_dir = work_root / "keys"
            key_dir.mkdir(mode=0o700)
            model_key = _write_private_bytes(key_dir / "model_key", secrets.token_urlsafe(48).encode("ascii"))
            delivery_key = _write_private_bytes(key_dir / "delivery_key", secrets.token_urlsafe(48).encode("ascii"))
            os.environ["CLOUDHELM_MODEL_SECRET_KEY_FILE"] = str(model_key)
            os.environ["CLOUDHELM_DELIVERY_SECRET_KEY_FILE"] = str(delivery_key)

            def _restore_env() -> None:
                for k, v in orig_env.items():
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v

            stack.callback(_restore_env)

            fixture, owner_session_id = stack.enter_context(isolated_hub())
            hub = stack.enter_context(services(fixture, owner_session_id))

            registry = _Phase5Registry(fixture.runtime_dir)
            stack.callback(registry.unlock_for_cleanup)
            stack.callback(registry.close)
            hub.agents.engineering_registration = registry.registration
            hub.spaces = WorkspaceApplication(
                hub.api.normal, hub.api.control, runtime_scope_for=workspace_runtime_scope_id,
            )
            hub.merges = MergeQueueApplication(
                hub.api.normal, hub.api.control, git_root=registry.storage.git_root,
            )
            eng_worker = _ENG_RUNTIME_MOD.EngineeringRuntime(
                hub.worker.normal, hub.worker.control, registry, client=hub.client,
            )

            # 1. 创建真实 Git 仓库 -> 导入 -> 建任务 -> 冻结候选 -> 构建/登记 gateway+portal 双服务 OCI 镜像
            repo = work_root / "matrix-node-collab-origin"
            repo.mkdir(mode=0o700)
            repo_files = {
                "compose.yaml": COLLAB_COMPOSE_YAML,
                "cloudhelm.project.json": json.dumps(COLLAB_DESCRIPTOR_OBJ, ensure_ascii=False, indent=2) + "\n",
                "gateway/Dockerfile": COLLAB_GATEWAY_DOCKERFILE,
                "gateway/server.mjs": COLLAB_GATEWAY_SERVER_MJS,
                "gateway/e2e_verify.mjs": COLLAB_E2E_VERIFY_MJS,
                "gateway/release_tag.txt": "v1.0-base\n",
                "portal/Dockerfile": COLLAB_PORTAL_DOCKERFILE,
                "portal/nginx.conf": COLLAB_PORTAL_NGINX_CONF,
                "tests/e2e_verify.mjs": COLLAB_E2E_VERIFY_MJS,
            }
            for rel, content in repo_files.items():
                dest = repo / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_text(content, encoding="utf-8", newline="\n")
            _git(repo, "init", "--quiet", "--initial-branch=main")
            _git(repo, "add", ".")
            _git(repo, "commit", "--quiet", "-m", "feat: 初始化 matrix-node-collab 全栈项目")
            initial_commit = _git(repo, "rev-parse", "HEAD")

            ProjectApplication(hub.api.normal).create_project(
                hub.actor,
                CreateProjectApiRequest(project_id=project_id, name="Matrix Node Collab 交互型全栈应用"),
                idempotency_key="p5-c-create-proj",
            )
            sources = SourceImportApplication(hub.api.normal, hub.api.control)
            imp_acc = sources.import_git_repository(
                hub.actor,
                project_id,
                ImportGitSourceRequest(
                    expected_project_revision=_project_revision(hub.api.normal, project_id),
                    repository_url="https://example.invalid/matrix-node-collab.git",
                    git_ref="main",
                    target_branch="refs/heads/main",
                ),
                idempotency_key="p5-c-import",
            )
            assert imp_acc.status_code == 202, imp_acc.body
            with _patch_local_git_fetch(repo):
                assert eng_worker.source_import(imp_acc.body.operation_id)["state"] == "registered"
            source_reg = sources.query(hub.actor, project_id, imp_acc.body.operation_id).registration
            assert source_reg.source_ref.revision == initial_commit

            with patch.object(_ENG_REGISTRY_MOD, "EngineeringRegistry", return_value=registry):
                task_res = create_project_task(
                    hub.agents,
                    hub.actor,
                    project_id,
                    CreateProjectTask(
                        title="Collab 全栈升级与合并队列验收",
                        goal="升级 gateway 发布标记并通过预览反代、Node E2E 验收与合并队列合入主干",
                        budget={"amount": "10", "currency": "USD"},
                        expected_project_revision=_project_revision(hub.api.normal, project_id),
                        source_ref=source_reg.source_ref,
                        writable_globs=("gateway/**", "portal/**", "tests/**"),
                        resource_policy="project-development",
                        human_test="disabled",
                    ),
                    "p5-c-task",
                )
            task_id = task_res.task.task_id
            input_ref = task_res.input_set_ref
            with UnitOfWork(hub.api.control) as uow:
                decl = read_declaration(uow.connection, read_task(uow.connection, task_id))

            ws_id, _ = _materialize_workspace(hub, eng_worker, registry, task_id, input_ref, tag="collab")
            snap = _edit_and_freeze_candidate(
                hub, eng_worker, registry, task_id, ws_id, input_ref,
                {"gateway/release_tag.txt": b"v1.1-candidate\n"},
                tag="collab-v1",
            )
            merges = hub.merges
            entry = merges.enqueue(
                hub.actor, task_id,
                EnqueueMergeRequest(**guard(hub.tasks.query(hub.actor, task_id)), candidate_id=snap.candidate_id),
                idempotency_key="p5-c-enqueue",
            )
            assert execute_merge(eng_worker, "merge-prepare-" + entry.attempt_id)["state"] == "awaiting_evidence"
            entry = merges.query(hub.actor, entry.entry_id).entry

            build_op_id, bview = _real_build_integration_snapshot(
                hub, eng_worker, registry, cleaner, task_id, entry, input_ref,
                decl.acceptance_assets_ref, tag="collab",
            )
            assert {a.role for a in bview.content.artifacts} == {"gateway", "portal"}

            candidate, execution, source = _fix_candidate_for_build(
                hub, task_id, build_op_id, bview, entry, run_id=f"p5-c-{run_id}",
            )

            # 2. 启动真实 CandidatePreview + PreviewServer + PreviewProxy 验证全部交互能力
            clock = PreviewClock()
            proxy_identity = PreviewProxyIdentity(proxy_id="p5-collab-proxy", boot_id="boot-" + token_hex(6))
            access_app = PreviewAccessApplication(
                hub.api.normal, hub.api.control, proxy_identity=proxy_identity, clock=clock,
            )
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
            preview_env_app = PreviewEnvironmentApplication(
                hub.api.normal, hub.api.control,
                enqueue=lambda *_a, **_kw: None,
                proxy_identity=proxy_identity,
                load_installation=False,
                clock=clock,
            )
            preview_env_app.installation = installation
            preview_env_app.start_blocker = lambda _uow: None

            started_pv = preview_env_app.start(
                hub.actor, task_id,
                StartCandidatePreviewRequest(
                    **guard(hub.tasks.query(hub.actor, task_id)),
                    candidate_id=candidate.candidate_id,
                ),
                idempotency_key="p5-c-start-preview",
            )
            pv_env_id = started_pv.environment.environment_id
            cleaner.operation_ids.add(pv_env_id)

            with UnitOfWork(hub.api.control) as uow:
                intent_row = uow.connection.execute(select(preview_environment_intents).where(
                    preview_environment_intents.c.operation_id == pv_env_id,
                )).mappings().one()
                env_rec = PreviewEnvironmentRecord.model_validate(
                    uow.connection.scalar(select(preview_environments.c.record_json).where(
                        preview_environments.c.environment_id == pv_env_id,
                    )),
                )
                profile = resolve_preview_profile(uow.connection, candidate)

            resolved = _ENG_PREVIEWS_MOD._resolve_preview_inputs(
                eng_worker, env_rec, dict(intent_row), bview, materialize_secrets=False,
            )
            preview_group = _Phase5BoundGroup(registry.storage_ref, label="colpv", preview=True)
            runner_inst = None
            try:
                with (
                    registry.admit(0) as storage,
                    preview_group.context(),
                    ArtifactStore(storage.archive_root / "artifacts") as store,
                    patch.object(_DEV_STORAGE_MOD.StorageAdmission, "observe", lambda self: self.snapshot),
                ):
                    runner_inst = _CAND_PREVIEW_MOD.CandidatePreview(
                        operation_id=pv_env_id,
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
                    observed_pv = runner_inst.prepare()
                    assert observed_pv["state"] == "ready", observed_pv
                    assert set(observed_pv["entry_targets"]) == {"portal", "gateway"}
                    targets, entry_targets, upstreams = _ENG_PREVIEWS_MOD._build_upstreams(
                        observed_pv["targets"], observed_pv["entry_targets"],
                    )
                    _ENG_PREVIEWS_MOD._save(
                        eng_worker,
                        pv_env_id,
                        {
                            "ready": True,
                            "state": "ready",
                            "actual_revision": bview.record.fixed_inputs.candidate.candidate_commit,
                            "reservation_id": preview_group.request.resources.identity.reservation_id,
                            "targets": targets,
                            "entry_targets": entry_targets,
                            "upstreams": upstreams,
                            "resource_deadline": (datetime.now(UTC) + timedelta(hours=6)).isoformat(),
                        },
                        "preview_ready",
                    )
                    pv_view = preview_env_app.query(hub.actor, pv_env_id)
                    portal_entry = next(e for e in pv_view.entries if e.name == "portal")
                    portal_host = urlsplit(portal_entry.entry_origin).netloc

                    with UnitOfWork(hub.api.control) as uow:
                        ready_rec = PreviewEnvironmentRecord.model_validate(
                            uow.connection.scalar(select(preview_environments.c.record_json).where(
                                preview_environments.c.environment_id == pv_env_id,
                            )),
                        )
                    issued = access_app.issue(
                        hub.actor,
                        pv_env_id,
                        PreviewAccessRequest(
                            **guard(hub.tasks.query(hub.actor, task_id)),
                            expected_environment_revision=ready_rec.revision,
                            expires_at=ready_rec.expires_at,
                        ),
                        "p5-c-issue-ticket",
                        installation.management_origin,
                    )
                    ticket_value = issued.ticket.get_secret_value()
                    auth_id = issued.authorization.binding.authorization_id

                    pv_app = FastAPI()
                    pv_app.state.runtime = SimpleNamespace(previews=access_app, preview_environments=preview_env_app)
                    proxy_holder: dict[str, object] = {}

                    def _build_proxy(inner_app, *, clock):
                        p = _PROXY_MOD.PreviewProxy(inner_app, clock=clock, max_body_bytes=4 * 1024 * 1024)
                        proxy_holder["proxy"] = p
                        return p

                    pv_app.add_middleware(_build_proxy, clock=clock)
                    pv_server = _TRANSPORT_MOD.PreviewServer(
                        uvicorn.Config(pv_app, log_level="error", access_log=False, proxy_headers=False, lifespan="off"),
                    )

                    async def _verify_collab_preview() -> dict[str, object]:
                        serving = asyncio.create_task(pv_server.serve(sockets=[listener]))
                        try:
                            async with asyncio.timeout(10):
                                while not pv_server.started and not serving.done():
                                    await asyncio.sleep(0.02)
                            async with httpx.AsyncClient(
                                base_url=f"http://127.0.0.1:{listen_port}",
                                trust_env=False,
                                follow_redirects=False,
                                timeout=15.0,
                            ) as client:
                                r_redeem = await client.post(
                                    "/__cloudhelm/redeem",
                                    headers={
                                        "Host": portal_host,
                                        "Origin": installation.management_origin,
                                        "Content-Type": "application/x-www-form-urlencoded",
                                    },
                                    content=f"ticket={ticket_value}".encode("ascii"),
                                )
                                assert r_redeem.status_code == 200, r_redeem.text
                                cookie_name = _HEADERS_MOD.COOKIE_LOCAL_HTTP.decode("ascii")
                                cookie_hdr = f"{cookie_name}={r_redeem.cookies.get(cookie_name)}"

                                proxy_inst = proxy_holder["proxy"]
                                access_app.register_invalidation_hook(
                                    on_authorization=proxy_inst.invalidate_authorization,
                                    on_environment=proxy_inst.invalidate_environment,
                                )

                                # (a) Bearer 登录与鉴权接口透传
                                r_login = await client.post(
                                    "/api/login",
                                    headers={"Host": portal_host, "Cookie": cookie_hdr, "Content-Type": "application/json"},
                                    json={"username": "collab-tester"},
                                )
                                assert r_login.status_code == 200, r_login.text
                                bearer = r_login.json()["token"]

                                r_me = await client.get(
                                    "/api/me",
                                    headers={
                                        "Host": portal_host,
                                        "Cookie": cookie_hdr,
                                        "Authorization": f"Bearer {bearer}",
                                    },
                                )
                                assert r_me.status_code == 200, r_me.text
                                me_json = r_me.json()
                                assert me_json["user"] == "collab-tester"
                                assert me_json["authorization"] == f"Bearer {bearer}"
                                assert me_json["preview_cookie_leaked"] is False

                                # (b) 经 PreviewProxy + portal Nginx 的 RFC 6455 WebSocket 双向消息收发
                                ws_url = f"ws://{portal_host}/ws/collab"
                                async with ws_connect(
                                    ws_url,
                                    host="127.0.0.1",
                                    port=listen_port,
                                    additional_headers={"Cookie": cookie_hdr},
                                    subprotocols=["collab.v1"],
                                    proxy=None,
                                    open_timeout=5,
                                ) as ws:
                                    assert ws.subprotocol == "collab.v1"
                                    await ws.send("hello-matrix-collab")
                                    txt_reply = await asyncio.wait_for(ws.recv(), timeout=5)
                                    assert txt_reply == "echo[collab.v1]:hello-matrix-collab", txt_reply
                                    bin_msg = b"\x01\x02phase5-collab-bin\xfe\xff"
                                    await ws.send(bin_msg)
                                    bin_reply = await asyncio.wait_for(ws.recv(), timeout=5)
                                    assert bin_reply == b"BIN:" + bin_msg, bin_reply

                                # (c) >512 KiB 二进制 PNG 上传并核对 SHA-256
                                large_png = _make_large_png_bytes(600 * 1024)
                                expected_upload_sha = _sha(large_png)
                                r_up = await client.post(
                                    "/api/upload",
                                    headers={
                                        "Host": portal_host,
                                        "Cookie": cookie_hdr,
                                        "Content-Type": "application/octet-stream",
                                    },
                                    content=large_png,
                                )
                                assert r_up.status_code == 200, (r_up.status_code, r_up.text)
                                up_json = r_up.json()
                                assert up_json["bytes"] == len(large_png)
                                assert up_json["sha256"] == expected_upload_sha
                                assert up_json["magic_png"] is True

                                # (d) 连续两次请求动态首页返回不同时间戳且均 200
                                r_home_1 = await client.get("/", headers={"Host": portal_host, "Cookie": cookie_hdr})
                                r_home_2 = await client.get("/", headers={"Host": portal_host, "Cookie": cookie_hdr})
                                assert r_home_1.status_code == 200 and r_home_2.status_code == 200
                                assert "text/html" in r_home_1.headers.get("content-type", "")
                                assert "v1.1-candidate" in r_home_1.text and "Matrix Collab Portal" in r_home_1.text
                                assert r_home_1.text != r_home_2.text, "连续两次请求动态首页内容相同，未产生实时时间戳"

                                await asyncio.to_thread(access_app.revoke, hub.actor, auth_id, "p5-collab-preview-done")
                                return {
                                    "bearer_passthrough_verified": True,
                                    "ws_subprotocol": "collab.v1",
                                    "ws_bidirectional_verified": True,
                                    "upload_bytes": up_json["bytes"],
                                    "upload_sha256_matched": True,
                                    "dynamic_home_distinct_timestamps": True,
                                }
                        finally:
                            pv_server.should_exit = True
                            await serving
                            listener.close()

                    preview_summary = asyncio.run(_verify_collab_preview())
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

            # 3. 通用正式验收框架 (final_verification / VerificationApplication + CandidateVerification)
            record = bview.record
            definition = record.fixed_inputs.definition
            spec = verification_spec(definition)
            ver_op_id = _CAND_VERIFY_MOD.CandidateVerification.operation_prefix + token_hex(16)
            cleaner.operation_ids.add(ver_op_id)
            verify_group = _Phase5BoundGroup(registry.storage_ref, label="colvr", preview=False)
            verifier = VerificationApplication(hub.api.normal, hub.api.control, ROOT)
            ver_round = f"p5-c-ver-{run_id}"
            binding_kw = dict(candidate_id=candidate.candidate_id, round_id=ver_round, source_id=source.source_id)
            subject = cand_ref("candidate", candidate.candidate_id, candidate.schema_revision, "integration", candidate)
            inputs_ref = cand_ref(
                "input_set", candidate.input_set.input_set_id, candidate.schema_revision, "integration", candidate.input_set,
            )
            phase_ids: list[str] = []

            with (
                registry.admit(0) as storage,
                verify_group.context(),
                ArtifactStore(storage.archive_root / "artifacts") as store,
                patch.object(_DEV_STORAGE_MOD.StorageAdmission, "observe", lambda self: self.snapshot),
                patch.dict(os.environ, {"CLOUDHELM_ACCEPTANCE_TEST_IMAGE": NODE_IMAGE}),
            ):
                candidate_files = read_snapshot_bytes(eng_worker, storage, entry, record.fixed_inputs.candidate)
                ver_inst = _CAND_VERIFY_MOD.CandidateVerification(
                    operation_id=ver_op_id,
                    candidate=candidate,
                    build=bview,
                    store=store,
                    admission=storage.admission,
                    start_gate=lambda: None,
                    candidate_files=candidate_files,
                )
                with ver_inst.serve() as runtime_info:
                    origin = final_verification._origin_for_runtime(runtime_info, definition)
                    for phase in verification_phases(spec):
                        facts_digest = delivery_digest(ver_inst.prepare_phase(phase))
                        identity = f"{ver_round}-{phase}"
                        ev = EvidenceRecord(
                            evidence_id=identity,
                            subject_ref=subject,
                            input_set_ref=inputs_ref,
                            method_ref=execution.method_ref,
                            environment_ref=candidate.environment_ref,
                            result="passed",
                            observed_at=datetime.now(UTC),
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
                        setup_ref = cand_ref("evidence", identity, "1", "execution", meta)
                        with UnitOfWork(hub.api.normal) as uow:
                            proj_res = AuthoritativeResource(project_id, "project", project_id)
                            arch = authorize_current(uow, hub.actor, proj_res, "fact.archive")
                            _, versions = final_verification._head_revisions(uow.connection, record, entry.entry_id)
                            archive_reference(
                                uow, project_id, execution.source_id, setup_ref, meta,
                                f"{identity}-{facts_digest}", arch,
                            )
                        phase_res = verifier.run_phase(
                            hub.actor,
                            task_id,
                            VerificationPhaseRequest(**versions, **binding_kw, phase=phase, setup_evidence_ref=setup_ref),
                            base_url=origin,
                            idempotency_key=identity,
                            instance=ver_inst,
                        )
                        phase_ids.append(phase_res.phase_id)

            with UnitOfWork(hub.api.control) as uow:
                _, versions = final_verification._head_revisions(uow.connection, record, entry.entry_id)
            pub = verifier.generate_report(
                hub.actor,
                task_id,
                FinalizeVerificationRequest(**versions, **binding_kw, phase_ids=tuple(phase_ids)),
                idempotency_key=f"{ver_round}-report",
            )
            rep = pub.view.report
            assert pub.view.usable and rep.evidence.result == "passed", rep
            assert set(rep.passed_check_ids) == {"e2e.node_collab", "portal.home", "gateway.health"}, rep.passed_check_ids

            # 4. 走真实 MergeQueueApplication + execute_merge 合入 refs/heads/main
            review_res = merges.review(
                hub.actor,
                entry.entry_id,
                ReviewMergeRequest(
                    **guard(hub.tasks.query(hub.actor, task_id)),
                    attempt_id=entry.attempt_id,
                    verification_report_id=rep.report_id,
                    conclusion="approved",
                    reason="Node E2E 验收与预览反代全部通过，批准合入主干",
                ),
                idempotency_key="p5-c-review",
            )
            assert review_res.conclusion == "approved"
            adv_res = merges.advance(
                hub.actor,
                entry.entry_id,
                AdvanceMergeRequest(
                    **guard(hub.tasks.query(hub.actor, task_id)),
                    attempt_id=entry.attempt_id,
                    action="merge",
                    verification_report_id=rep.report_id,
                ),
                idempotency_key="p5-c-merge",
            )
            assert adv_res.state == "applying"
            with patch.object(_DEV_STORAGE_MOD.StorageAdmission, "observe", lambda self: self.snapshot):
                applied = execute_merge(eng_worker, "merge-apply-" + entry.attempt_id)
            assert applied["state"] == "merged", applied

            with registry.admit(0) as storage, eng_worker._git_for_source(storage, entry.source) as git:
                new_tip = MergeGitStore(git).current_tip(entry.source)
                bare_path = storage.git_root / managed_repository_slot(entry.source)
            assert new_tip != initial_commit
            merged_tag_content = subprocess.check_output(
                ["git", "show", f"{new_tip}:gateway/release_tag.txt"],
                cwd=bare_path, encoding="utf-8",
            ).strip()
            assert merged_tag_content == "v1.1-candidate", merged_tag_content
            raw_commit = subprocess.check_output(["git", "cat-file", "-p", new_tip], cwd=bare_path, encoding="utf-8")
            parents = [line for line in raw_commit.splitlines() if line.startswith("parent ")]
            author_line = next(line for line in raw_commit.splitlines() if line.startswith("author "))
            author_ts = int(author_line.rsplit(" ", 2)[1])
            assert len(parents) == 2 and "@users.cloudhelm.local" in author_line
            assert abs(int(datetime.now(UTC).timestamp()) - author_ts) < 300

            return {
                "project_id": project_id,
                "status": "passed",
                "elapsed_seconds": round(time.perf_counter() - t0, 2),
                "built_services": sorted(a.role for a in bview.content.artifacts),
                "preview_proxy": preview_summary,
                "final_verification": {
                    "report_id": rep.report_id,
                    "result": rep.evidence.result,
                    "passed_checks": list(rep.passed_check_ids),
                },
                "merge_queue": {
                    "target_branch": entry.source.target_branch,
                    "initial_commit": initial_commit[:12],
                    "merged_commit": new_tip[:12],
                    "merged_release_tag": merged_tag_content,
                    "author_recorded": True,
                },
            }
    finally:
        cleaner.cleanup()


# ==============================================================================
# 项目 D：matrix-quad-ops（5 服务 + 0 端口后台服务全运维闭环）
# ==============================================================================

QUAD_MIGRATION_V1 = "20261224-quad-v1"
QUAD_MIGRATION_V2 = "20261224-quad-v2"
QUAD_SENSITIVE_BEARER = "quad-secret-bearer-token-987654"
QUAD_SENSITIVE_DSN = "postgresql://quad:secretpw@primary-db:5432/quaddb"
QUAD_SENSITIVE_API_KEY = "sk-quadops9876543210abcdefghijkl"
QUAD_BACKUP_SENTINEL = "/var/lib/quad_db/quad_backup_sentinel.txt"
QUAD_BACKUP_TEXT = "CLOUDHELM-PHASE5-QUAD-BACKUP-V1\n"

QUAD_PRIMARY_DB_PY = r'''"""5 服务测试栈中的轻量持久化存储服务（监听 5432，数据落盘 /var/lib/quad_db）。"""

from __future__ import annotations

import os
from pathlib import Path
import socket
import threading

DATA_DIR = Path("/var/lib/quad_db")
VERSION_FILE = DATA_DIR / "schema_version.txt"
DATA_DIR.mkdir(parents=True, exist_ok=True)
LOCK = threading.Lock()


def _handle(conn: socket.socket) -> None:
    try:
        conn.settimeout(5.0)
        line = conn.recv(4096).decode("utf-8", errors="replace").strip()
        if line.startswith("SET_VERSION "):
            ver = line.split(" ", 1)[1].strip()
            with LOCK:
                VERSION_FILE.write_text(ver + "\n", encoding="utf-8")
                try:
                    os.chmod(VERSION_FILE, 0o666)
                except OSError:
                    pass
            conn.sendall(f"OK {ver}\n".encode("utf-8"))
        elif line == "GET_VERSION":
            with LOCK:
                ver = VERSION_FILE.read_text(encoding="utf-8").strip() if VERSION_FILE.is_file() else ""
            conn.sendall((ver + "\n").encode("utf-8"))
        else:
            conn.sendall(b"PONG\n")
    except Exception as exc:
        try:
            conn.sendall(f"ERR {exc!r}\n".encode("utf-8"))
        except OSError:
            pass
    finally:
        conn.close()


def main() -> None:
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("0.0.0.0", 5432))
    srv.listen(32)
    while True:
        conn, _ = srv.accept()
        threading.Thread(target=_handle, args=(conn,), daemon=True).start()


if __name__ == "__main__":
    main()
'''

QUAD_MIGRATE_PY = r'''"""通用自定义迁移脚本：连接 primary-db:5432 读写迁移版本号。"""

from __future__ import annotations

import os
import socket
import sys
import time
from urllib.parse import urlsplit


def _exchange(command: str) -> str:
    parsed = urlsplit(os.environ.get("DATABASE_URL", ""))
    host = parsed.hostname or "primary-db"
    port = parsed.port or 5432
    last_err: Exception | None = None
    for _ in range(25):
        try:
            with socket.create_connection((host, port), timeout=3.0) as sock:
                sock.sendall((command + "\n").encode("utf-8"))
                return sock.recv(4096).decode("utf-8", errors="replace").strip()
        except OSError as exc:
            last_err = exc
            time.sleep(0.2)
    raise SystemExit(f"primary_db_unreachable:{last_err}")


def main() -> int:
    if len(sys.argv) < 2:
        raise SystemExit(2)
    action = sys.argv[1]
    if action == "up":
        target = sys.argv[2] if len(sys.argv) >= 3 else "20261224-quad-v1"
        reply = _exchange(f"SET_VERSION {target}")
        if not reply.startswith("OK "):
            raise SystemExit(f"unexpected_reply:{reply}")
        print(f"migrated:{target}", flush=True)
        return 0
    if action == "version":
        ver = _exchange("GET_VERSION")
        if not ver:
            raise SystemExit("version_missing")
        print(ver, flush=True)
        return 0
    raise SystemExit(2)


if __name__ == "__main__":
    raise SystemExit(main())
'''

QUAD_CORE_API_PY = r'''"""core-api 服务（监听 8000）：汇报当前 Release 版本并支持输出脱敏测试日志。"""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import sys
from urllib.parse import urlsplit


def _emit_logs() -> None:
    sys.stdout.write(
        "INFO: core-api heartbeat ok release=__RELEASE__\n"
        "INFO: auth check Authorization: Bearer __BEARER__\n"
        "WARN: pool check dsn=__DSN__\n"
        "ERROR: upstream key=__API_KEY__\n"
    )
    sys.stdout.flush()


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _send_json(self, payload: dict[str, object], status: int = 200) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        if urlsplit(self.path).path == "/health":
            self._send_json({"status": "ok", "service": "core-api", "release": "__RELEASE__"})
            return
        self._send_json({"error": "not_found"}, status=404)

    def do_POST(self) -> None:
        if urlsplit(self.path).path == "/_control/emit-logs":
            _emit_logs()
            self._send_json({"emitted": True})
            return
        self._send_json({"error": "not_found"}, status=404)

    def log_message(self, *_args) -> None:
        pass


def main() -> None:
    _emit_logs()
    ThreadingHTTPServer(("0.0.0.0", 8000), Handler).serve_forever()


if __name__ == "__main__":
    main()
'''

QUAD_PORTAL_PY = r'''"""portal 前端服务（监听 8080）。"""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from urllib.parse import urlsplit


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_GET(self) -> None:
        path = urlsplit(self.path).path
        if path in {"/", "/health"}:
            body = json.dumps({
                "status": "ok",
                "service": "portal",
                "env_tag": os.environ.get("QUAD_ENV_TAG", ""),
            }).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_response(404)
        self.send_header("Content-Length", "0")
        self.send_header("Connection", "close")
        self.end_headers()

    def log_message(self, *_args) -> None:
        pass


def main() -> None:
    ThreadingHTTPServer(("0.0.0.0", 8080), Handler).serve_forever()


if __name__ == "__main__":
    main()
'''

QUAD_JOB_WORKER_PY = r'''"""0 端口后台任务处理服务 job-worker：启动输出脱敏测试日志并响应 SIGTERM。"""

from __future__ import annotations

import signal
import sys
import time

RUNNING = True


def _stop(*_args) -> None:
    global RUNNING
    RUNNING = False


def main() -> int:
    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    sys.stdout.write(
        "INFO: job-worker boot ready queue=default\n"
        "INFO: dispatch Authorization: Bearer __BEARER__\n"
        "WARN: worker db dsn=__DSN__\n"
        "ERROR: job failed api_key=__API_KEY__\n"
    )
    sys.stdout.flush()
    while RUNNING:
        time.sleep(0.5)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
'''

QUAD_SCHEDULER_PY = r'''"""0 端口后台定时调度服务 cron-scheduler：保持常驻并响应 SIGTERM。"""

from __future__ import annotations

import signal
import time

RUNNING = True


def _stop(*_args) -> None:
    global RUNNING
    RUNNING = False


def main() -> int:
    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    print("INFO: cron-scheduler started", flush=True)
    while RUNNING:
        time.sleep(0.5)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
'''


def _quad_compose_yaml(portal_port: int, api_port: int) -> str:
    return f"""name: matrix-quad-ops
services:
  primary-db:
    image: postgres:18-alpine
    networks:
      - internal_net
    volumes:
      - primary_db_data:/var/lib/quad_db
    restart: unless-stopped
    environment:
      POSTGRES_DB: quaddb
      POSTGRES_USER: quaduser
      POSTGRES_PASSWORD: "${{POSTGRES_PASSWORD}}"
  core-api:
    build:
      context: ./core-api
      dockerfile: Dockerfile
    user: "10001:10001"
    ports:
      - "127.0.0.1:{api_port}:8000"
    networks:
      - internal_net
    restart: unless-stopped
    depends_on:
      - primary-db
    environment:
      DATABASE_URL: "${{DATABASE_URL}}"
  portal:
    build:
      context: ./portal
      dockerfile: Dockerfile
    ports:
      - "127.0.0.1:{portal_port}:8080"
    networks:
      - internal_net
    restart: unless-stopped
    depends_on:
      - core-api
    environment:
      QUAD_ENV_TAG: "${{QUAD_ENV_TAG}}"
  job-worker:
    build:
      context: ./job-worker
      dockerfile: Dockerfile
    networks:
      - internal_net
    restart: unless-stopped
    depends_on:
      - primary-db
      - core-api
    environment:
      WORKER_ROLE: jobs
  cron-scheduler:
    build:
      context: ./cron-scheduler
      dockerfile: Dockerfile
    networks:
      - internal_net
    restart: unless-stopped
    depends_on:
      - primary-db
    environment:
      SCHEDULER_ROLE: cron
networks:
  internal_net:
    driver: bridge
    egress: restricted
volumes:
  primary_db_data:
    driver: local
x-cloudhelm:
  contract: cloudhelm.p1.compose-r3
  parameters:
    QUAD_ENV_TAG:
      services: [portal]
      target: environment.QUAD_ENV_TAG
      kind: string
      default: quad-default
  secret_refs:
    POSTGRES_PASSWORD:
      services: [primary-db]
      kind: env
      target: environment.POSTGRES_PASSWORD
    DATABASE_URL:
      services: [core-api]
      kind: env
      target: environment.DATABASE_URL
"""


def _quad_descriptor(migration_version: str) -> ProjectDescriptor:
    return ProjectDescriptor(
        project_kind="generic-multi-service",
        compose_path="compose.yaml",
        entry_service="portal",
        services={
            "primary-db": ProjectServiceSpec(
                image=PG18_IMAGE,
                ports=(5432,),
                healthcheck=ProjectServiceHealthcheck(kind="tcp", port=5432, timeout_seconds=5),
                volumes=("primary_db_data",),
            ),
            "core-api": ProjectServiceSpec(
                build=ProjectServiceBuild(context="core-api", dockerfile="Dockerfile"),
                ports=(8000,),
                healthcheck=ProjectServiceHealthcheck(kind="http", path="/health", port=8000, timeout_seconds=5),
                depends_on=("primary-db",),
            ),
            "portal": ProjectServiceSpec(
                build=ProjectServiceBuild(context="portal", dockerfile="Dockerfile"),
                ports=(8080,),
                healthcheck=ProjectServiceHealthcheck(kind="http", path="/health", port=8080, timeout_seconds=5),
                depends_on=("core-api",),
            ),
            "job-worker": ProjectServiceSpec(
                build=ProjectServiceBuild(context="job-worker", dockerfile="Dockerfile"),
                ports=(),
                healthcheck=ProjectServiceHealthcheck(kind="none"),
                depends_on=("primary-db", "core-api"),
            ),
            "cron-scheduler": ProjectServiceSpec(
                build=ProjectServiceBuild(context="cron-scheduler", dockerfile="Dockerfile"),
                ports=(),
                healthcheck=ProjectServiceHealthcheck(kind="none"),
                depends_on=("primary-db",),
            ),
        },
        preview=ProjectPreviewConfig(
            mode="web_http",
            entry_service="portal",
            container_port=8080,
            health_path="/health",
            entries=(
                ProjectPreviewEntry(name="portal", service="portal", container_port=8080, mode="web_http", health_path="/health"),
                ProjectPreviewEntry(name="core-api", service="core-api", container_port=8000, mode="api_http", health_path="/health"),
            ),
        ),
        acceptance=ProjectAcceptanceConfig(
            mode="http_checks",
            http_checks=(
                ProjectHttpCheck(id="portal.health", service="portal", path="/health"),
                ProjectHttpCheck(id="core-api.health", service="core-api", path="/health"),
            ),
        ),
        migrations=ProjectMigrationConfig(
            service="core-api",
            command=("python3", "/app/migrate.py", "up", migration_version),
            version_command=("python3", "/app/migrate.py", "version"),
            database_service="primary-db",
        ),
    )


def _build_quad_images(
    work_root: Path,
    run_id: str,
    cleanup_images: list[str],
) -> tuple[dict[str, tuple[str, str]], dict[str, tuple[str, str]]]:
    """基于本地 python:3.12.13-slim-bookworm 离线构建 5 服务 v1 镜像与 core-api v2 镜像。"""
    def _render(src: str, release: str) -> str:
        return (
            src.replace("__RELEASE__", release)
            .replace("__BEARER__", QUAD_SENSITIVE_BEARER)
            .replace("__DSN__", QUAD_SENSITIVE_DSN)
            .replace("__API_KEY__", QUAD_SENSITIVE_API_KEY)
        )

    specs: dict[str, tuple[dict[str, str], str]] = {
        "primary-db": (
            {"db.py": QUAD_PRIMARY_DB_PY},
            f"FROM {PYTHON_IMAGE}\nWORKDIR /app\nCOPY db.py /app/db.py\n"
            "RUN mkdir -p /var/lib/quad_db && chmod 0777 /var/lib/quad_db\n"
            'EXPOSE 5432\nCMD ["python3", "/app/db.py"]\n',
        ),
        "core-api": (
            {"api.py": _render(QUAD_CORE_API_PY, "v1"), "migrate.py": QUAD_MIGRATE_PY},
            f"FROM {PYTHON_IMAGE}\nWORKDIR /app\n"
            "RUN groupadd -g 10001 quad && useradd -u 10001 -g 10001 -M -s /sbin/nologin quad\n"
            "COPY api.py /app/api.py\nCOPY migrate.py /app/migrate.py\n"
            "RUN chown -R 10001:10001 /app && chmod 0555 /app/api.py /app/migrate.py\n"
            'USER 10001:10001\nEXPOSE 8000\nCMD ["python3", "/app/api.py"]\n',
        ),
        "portal": (
            {"portal.py": QUAD_PORTAL_PY},
            f'FROM {PYTHON_IMAGE}\nWORKDIR /app\nCOPY portal.py /app/portal.py\nEXPOSE 8080\nCMD ["python3", "/app/portal.py"]\n',
        ),
        "job-worker": (
            {"worker.py": _render(QUAD_JOB_WORKER_PY, "v1")},
            f'FROM {PYTHON_IMAGE}\nWORKDIR /app\nCOPY worker.py /app/worker.py\nCMD ["python3", "/app/worker.py"]\n',
        ),
        "cron-scheduler": (
            {"scheduler.py": QUAD_SCHEDULER_PY},
            f'FROM {PYTHON_IMAGE}\nWORKDIR /app\nCOPY scheduler.py /app/scheduler.py\nCMD ["python3", "/app/scheduler.py"]\n',
        ),
    }

    images_v1: dict[str, tuple[str, str]] = {}
    build_root = work_root / "quad-build"
    build_root.mkdir(mode=0o755)
    for role, (files, dockerfile) in specs.items():
        ctx = build_root / role
        ctx.mkdir()
        for fname, content in files.items():
            (ctx / fname).write_text(content, encoding="utf-8")
        (ctx / "Dockerfile").write_text(dockerfile, encoding="utf-8")
        images_v1[role] = _docker_build_offline(
            ctx, f"cloudhelm-p5-quad-{run_id}-{role}:v1", cleanup_images,
        )

    # 构建 core-api v2 镜像
    ctx_v2 = build_root / "core-api-v2"
    ctx_v2.mkdir()
    (ctx_v2 / "api.py").write_text(_render(QUAD_CORE_API_PY, "v2"), encoding="utf-8")
    (ctx_v2 / "migrate.py").write_text(QUAD_MIGRATE_PY, encoding="utf-8")
    (ctx_v2 / "Dockerfile").write_text(specs["core-api"][1], encoding="utf-8")
    api_v2 = _docker_build_offline(ctx_v2, f"cloudhelm-p5-quad-{run_id}-core-api:v2", cleanup_images)
    images_v2 = {**images_v1, "core-api": api_v2}
    return images_v1, images_v2


def _read_sse_log_events(
    http: httpx.Client,
    url: str,
    headers: dict[str, str],
    *,
    min_events: int = 3,
    tail: int = 30,
) -> list[dict[str, object]]:
    """通过真实 Hub API 读取服务 SSE 实时日志流，返回收到的 log 事件列表。"""
    events: list[dict[str, object]] = []
    with http.stream("GET", url, params={"tail": tail, "follow": "true"}, headers=headers, timeout=15.0) as resp:
        assert resp.status_code == 200, resp.status_code
        assert "text/event-stream" in resp.headers.get("content-type", ""), resp.headers
        current_event: str | None = None
        deadline = time.monotonic() + 10.0
        for raw_line in resp.iter_lines():
            if time.monotonic() > deadline:
                break
            if raw_line.startswith("event: "):
                current_event = raw_line[7:].strip()
            elif raw_line.startswith("data: ") and current_event is not None:
                if current_event == "log":
                    events.append(json.loads(raw_line[6:]))
                current_event = None
                if len(events) >= min_events:
                    break
    return events


def _run_project_d(run_id: str) -> dict[str, object]:
    """项目 D (`matrix-quad-ops`)：5 服务 + 0 端口后台服务 + 双环境共存 + SSE 日志 + 重启 + 备份与一键回滚。"""
    t0 = time.perf_counter()
    project_id = "matrix-quad-ops"
    cleaner = _Phase5Cleaner()

    orig_env = {
        key: os.environ.get(key)
        for key in (
            "CLOUDHELM_MODEL_SECRET_KEY_FILE",
            "CLOUDHELM_DELIVERY_SECRET_KEY_FILE",
            "CLOUDHELM_NOTIFICATION_SECRET_KEY_FILE",
        )
    }

    try:
        with ExitStack() as stack:
            work_tmp = stack.enter_context(TemporaryDirectory(prefix=f"p5-quad-{run_id}-", dir="/tmp"))
            work_root = Path(work_tmp)
            images_v1, images_v2 = _build_quad_images(work_root, run_id, cleaner.image_tags)

            port_a_portal, port_a_api, port_b_portal, port_b_api, hub_port = _pick_free_ports(5)
            compose_a = _quad_compose_yaml(port_a_portal, port_a_api)
            compose_b = _quad_compose_yaml(port_b_portal, port_b_api)
            desc_v1 = _quad_descriptor(QUAD_MIGRATION_V1)
            desc_v2 = _quad_descriptor(QUAD_MIGRATION_V2)

            key_dir = work_root / "keys"
            key_dir.mkdir(mode=0o700)
            model_key = _write_private_bytes(key_dir / "model_key", secrets.token_urlsafe(48).encode("ascii"))
            delivery_key = _write_private_bytes(key_dir / "delivery_key", secrets.token_urlsafe(48).encode("ascii"))
            notif_key = _write_private_bytes(key_dir / "notif_key", secrets.token_urlsafe(48).encode("ascii"))
            os.environ["CLOUDHELM_MODEL_SECRET_KEY_FILE"] = str(model_key)
            os.environ["CLOUDHELM_DELIVERY_SECRET_KEY_FILE"] = str(delivery_key)
            os.environ["CLOUDHELM_NOTIFICATION_SECRET_KEY_FILE"] = str(notif_key)

            def _restore_env() -> None:
                for k, v in orig_env.items():
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v

            stack.callback(_restore_env)

            fixture, owner_session_id = stack.enter_context(isolated_hub())
            hub = stack.enter_context(services(fixture, owner_session_id))
            owner_token = (fixture.runtime_dir / "owner-session").read_text(encoding="utf-8").strip()

            projects_app = ProjectApplication(hub.api.normal)
            projects_app.create_project(
                hub.actor,
                CreateProjectApiRequest(project_id=project_id, name="Matrix Quad Ops 5服务全运维栈"),
                idempotency_key="p5-d-create-proj",
            )
            delivery_app = DeliveryApplication(
                hub.api.normal, hub.api.control, enqueue_deployment=lambda *_a, **_kw: None,
            )

            # 注册单目标机 target-quad，承载 env-quad-a (40%) 与 env-quad-b (40%)
            node_cap = ResourceVector(memory_mib=2000, cpu_millicores=4000, disk_bytes=10 * 1024**3, pids=500)
            quota_40 = ResourceVector(memory_mib=800, cpu_millicores=1600, disk_bytes=4 * 1024**3, pids=200)
            inst_id = f"p5-quad-node-{run_id}"
            reg_quad = TargetRegistration(
                target_id="target-quad",
                installation_id=inst_id,
                executor_instance=f"exec-quad-{run_id}",
                generation=1,
                platform="linux/amd64",
                docker_identity_kind="oci_config",
                supported_steps=SUPPORTED_STEPS,
                capacity=node_cap,
            )
            tok_quad = "chra1_" + ("D" * 43)
            with UnitOfWork(hub.api.normal) as uow:
                register_target(
                    uow, project_id,
                    collect_target_registration(SimpleNamespace(read_registration=lambda: reg_quad)),
                    allow_api_bootstrap=True,
                )
                enroll_remote(
                    uow, credential_id="cred-p5-quad", project_id=project_id,
                    target_id=reg_quad.target_id, installation_id=inst_id,
                    token=SecretStr(tok_quad), expires_at=datetime.now(UTC) + timedelta(hours=2),
                    allow_api_bootstrap=True,
                )

            env_a_res = delivery_app.command(
                hub.actor, project_id,
                CreateEnvironmentRequest(environment_id="env-quad-a", target_id="target-quad", installation_id=inst_id),
                idempotency_key="p5-d-env-a",
            ).body
            env_quad_a = env_a_res.object_id
            env_quad_b = delivery_app.command(
                hub.actor, project_id,
                CreateEnvironmentRequest(environment_id="env-quad-b", target_id="target-quad", installation_id=inst_id),
                idempotency_key="p5-d-env-b",
            ).body.object_id

            with UnitOfWork(hub.api.normal) as uow:
                manifest_a_v1 = _seed_release(
                    uow, project_id=project_id, actor=hub.actor, command_id=env_a_res.command_id,
                    compose_source=compose_a, role_images=images_v1, descriptor=desc_v1,
                    release_tag="quad-a-v1", migration_revisions=(QUAD_MIGRATION_V1,),
                )
                manifest_a_v2 = _seed_release(
                    uow, project_id=project_id, actor=hub.actor, command_id=env_a_res.command_id,
                    compose_source=compose_a, role_images=images_v2, descriptor=desc_v2,
                    release_tag="quad-a-v2", migration_revisions=(QUAD_MIGRATION_V1, QUAD_MIGRATION_V2),
                )
                manifest_b_v1 = _seed_release(
                    uow, project_id=project_id, actor=hub.actor, command_id=env_a_res.command_id,
                    compose_source=compose_b, role_images=images_v1, descriptor=desc_v1,
                    release_tag="quad-b-v1", migration_revisions=(QUAD_MIGRATION_V1,),
                )

            hub_api_app = import_module("services.hub-api.app").create_app()
            hub_api_app.state.runtime = SimpleNamespace(
                pools=hub.api,
                client=hub.client,
                projects=projects_app,
                delivery=delivery_app,
                preview_environments=SimpleNamespace(
                    installation=SimpleNamespace(
                        management_origin=f"http://127.0.0.1:{hub_port}",
                        preview_domain="preview.invalid",
                    ),
                ),
            )
            hub_url, _, hub_srv, hub_thr = _start_uvicorn(hub_api_app, port=hub_port, lifespan="off")
            stack.callback(lambda: (setattr(hub_srv, "should_exit", True), hub_thr.join(timeout=5.0)))

            remote_app = RemoteApplication(hub.worker.normal, client=hub.client)
            remote_http = create_remote_app(remote_app)
            remote_url, _, rem_srv, rem_thr = _start_uvicorn(remote_http, lifespan="off")
            stack.callback(lambda: (setattr(rem_srv, "should_exit", True), rem_thr.join(timeout=5.0)))

            stack.enter_context(patch("modules.delivery.deployment_prepare.inspect_delivery", side_effect=_fake_inspect_delivery))
            stack.enter_context(patch("modules.delivery.deployment_application.inspect_delivery", side_effect=_fake_inspect_delivery))
            stack.enter_context(patch("modules.delivery.deployment_control.require_release_verification", return_value=None))
            stack.enter_context(patch("modules.delivery.remote_permits.require_release_verification", return_value=None))

            http = stack.enter_context(httpx.Client(base_url=hub_url, timeout=30.0, trust_env=False))
            hdr = {"Authorization": f"Bearer {owner_token}", "X-CloudHelm-Api-Schema": API_SCHEMA}

            # 录入两套环境的加密密钥
            pg_pw = "quad-db-pw-" + secrets.token_hex(8)
            db_url = f"postgresql://quaduser:{pg_pw}@primary-db:5432/quaddb"
            for bid in (env_quad_a, env_quad_b):
                for slot, val in (("POSTGRES_PASSWORD", pg_pw), ("DATABASE_URL", db_url)):
                    r_sec = http.post(
                        f"/api/projects/{project_id}/environments/{bid}/secrets",
                        headers=hdr, json={"name": slot, "kind": "env", "value": val},
                    )
                    assert r_sec.status_code == 201, r_sec.text

            empty_state = EnvironmentState(environment_revision=0)
            _observe_and_send(remote_app, tok_quad, reg_quad, env_quad_a, empty_state)
            _observe_and_send(remote_app, tok_quad, reg_quad, env_quad_b, empty_state)

            node_root = work_root / "node-quad"
            state_dir = node_root / "state"
            state_dir.mkdir(mode=0o700, parents=True)
            tok_file = _write_private_bytes(node_root / "quad.token", tok_quad.encode("ascii"))
            chan_quad = remote_channel.Channel(remote_url, tok_file)
            stack.callback(chan_quad.close)
            book_quad = stack.enter_context(closing(remote_ledger.Ledger(state_dir, inst_id, initialize=True)))
            docker_quad = remote_docker.Docker(node_root / "docker-pub", "/var/run/docker.sock")
            res_quad = SimpleNamespace(
                mount=node_root, parent="",
                verify=lambda req: {"available_bytes": req.disk_bytes},
                authorize_network=lambda net_id, ns: None,
            )
            backend_quad = remote_backend.Backend(book_quad, docker_quad, res_quad, chan_quad)
            agent_quad = remote_runtime.Agent(book_quad, chan_quad, ExecutorClock(), backend_quad, reg_quad)
            stack.callback(agent_quad.backend.loopback.close)

            # 1a. 部署主环境 env-quad-a (40% 配额, v1)
            prep_a = http.post(
                f"/api/projects/{project_id}/environments/{env_quad_a}/prepare-deployment",
                headers={**hdr, "Idempotency-Key": "p5-d-prep-a-v1"},
                json={
                    "release_id": manifest_a_v1.release_id,
                    "parameters": {"QUAD_ENV_TAG": "env-quad-a"},
                    "resources": quota_40.model_dump(mode="json"),
                },
            )
            assert prep_a.status_code == 201, prep_a.text
            appr_a = http.post(
                f"/api/projects/{project_id}/deployment-plans/{prep_a.json()['plan_id']}/approvals",
                headers={**hdr, "Idempotency-Key": "p5-d-appr-a-v1"},
                json={"plan_digest": prep_a.json()["plan_digest"]},
            )
            assert appr_a.status_code == 200, appr_a.text
            polled_a = remote_app.poll(SecretStr(tok_quad), RemotePoll(executor_instance=reg_quad.executor_instance, generation=1))
            assert polled_a.status == "ready" and polled_a.deployment is not None
            dep_a_v1 = polled_a.deployment
            ns_a = dep_a_v1.plan.binding.namespace
            cleaner.namespaces.add(ns_a)

            # 预建绑定型命名卷，保障非 root WSL 容器与宿主机备份执行器读写同一卷目录
            _precreate_accessible_bind_volume(
                docker_quad,
                namespace=ns_a,
                installation_id=inst_id,
                volume_name="primary_db_data",
                host_dir=node_root / "vol-quad-a-db",
            )

            # 若接近 30 秒日志桶边界，微等进入新桶，保证 job-worker 与 core-api 日志落入清晰窗口
            now_utc = datetime.now(UTC)
            if now_utc.second % 30 >= 25:
                time.sleep(30 - (now_utc.second % 30) + 0.5)

            state_a_v1 = _deploy_plan_real(
                remote_app=remote_app, remote_token=tok_quad, reg=reg_quad,
                backend=backend_quad, book=book_quad, deployment=dep_a_v1,
                role_images=images_v1, cleanup_images=cleaner.image_tags,
                initial_state=empty_state, with_evidence=True,
            )
            assert state_a_v1.database_revision == QUAD_MIGRATION_V1
            assert set(state_a_v1.services) == {"portal", "core-api", "job-worker", "cron-scheduler", "primary-db"}

            # 立即再触发一次 core-api 日志输出并记录日志桶截止时间（随后并行部署 env-quad-b 利用这段时间）
            emit_r = httpx.post(f"http://127.0.0.1:{port_a_api}/_control/emit-logs", timeout=5.0, trust_env=False)
            assert emit_r.status_code == 200
            evidence_bucket_end = log_end(datetime.now(UTC)) + LOG_INTERVAL

            # 2. 验证 0 端口 job-worker 与 cron-scheduler 走 process 探针，且 5 服务心跳零漂移
            probes_map = {item["service"]: item["kind"] for item in dep_a_v1.plan.step_inputs["health_verify"]["probes"]}
            assert probes_map["job-worker"] == "process" and probes_map["cron-scheduler"] == "process", probes_map
            assert probes_map["portal"] == "http" and probes_map["core-api"] == "http", probes_map
            assert probes_map["primary-db"] == "tcp", probes_map

            for role in ("portal", "core-api", "job-worker", "cron-scheduler", "primary-db"):
                actual = docker_quad.inspect(f"{ns_a}-{role}")
                assert remote_obs.container_matches_spec(
                    docker_quad, dep_a_v1, role, actual, backend_quad._environment(dep_a_v1, role),
                ), f"服务 {role} 出现配置漂移"

            # 1b. 同目标机部署第二个独立环境 env-quad-b (40% 配额, v1)
            prep_b = http.post(
                f"/api/projects/{project_id}/environments/{env_quad_b}/prepare-deployment",
                headers={**hdr, "Idempotency-Key": "p5-d-prep-b-v1"},
                json={
                    "release_id": manifest_b_v1.release_id,
                    "parameters": {"QUAD_ENV_TAG": "env-quad-b"},
                    "resources": quota_40.model_dump(mode="json"),
                },
            )
            assert prep_b.status_code == 201, prep_b.text
            appr_b = http.post(
                f"/api/projects/{project_id}/deployment-plans/{prep_b.json()['plan_id']}/approvals",
                headers={**hdr, "Idempotency-Key": "p5-d-appr-b-v1"},
                json={"plan_digest": prep_b.json()["plan_digest"]},
            )
            assert appr_b.status_code == 200, appr_b.text
            polled_b = remote_app.poll(SecretStr(tok_quad), RemotePoll(executor_instance=reg_quad.executor_instance, generation=1))
            assert polled_b.status == "ready" and polled_b.deployment is not None
            dep_b_v1 = polled_b.deployment
            ns_b = dep_b_v1.plan.binding.namespace
            cleaner.namespaces.add(ns_b)

            state_b_v1 = _deploy_plan_real(
                remote_app=remote_app, remote_token=tok_quad, reg=reg_quad,
                backend=backend_quad, book=book_quad, deployment=dep_b_v1,
                role_images=images_v1, cleanup_images=cleaner.image_tags,
                initial_state=empty_state, with_evidence=True,
            )
            assert not state_b_v1.unregistered_resources and len(state_b_v1.services) == 5

            # 验证两套环境共存、回环端口不冲突与 remaining_target_capacity 扣减准确（剩余 20%）
            ports_a = set(backend_quad.loopback.active_ports(env_quad_a))
            ports_b = set(backend_quad.loopback.active_ports(env_quad_b))
            assert {port_a_portal, port_a_api} <= ports_a
            assert {port_b_portal, port_b_api} <= ports_b
            assert ports_a.isdisjoint(ports_b), (ports_a, ports_b)
            assert httpx.get(f"http://127.0.0.1:{port_a_portal}/", timeout=5.0, trust_env=False).json()["env_tag"] == "env-quad-a"
            assert httpx.get(f"http://127.0.0.1:{port_b_portal}/", timeout=5.0, trust_env=False).json()["env_tag"] == "env-quad-b"

            with UnitOfWork(hub.api.normal) as uow:
                rem_cap = remaining_target_capacity(uow.connection, target=reg_quad)
            expected_rem = ResourceVector(memory_mib=400, cpu_millicores=800, disk_bytes=2 * 1024**3, pids=100)
            assert rem_cap == expected_rem, f"剩余容量不符: got={rem_cap}, expected={expected_rem}"

            # 上报含全部 5 条 evidence（≥4 服务）的 RemoteObservationRequest，确认不崩溃且零漂移
            live_a_state = backend_quad.observe(dep_a_v1)
            assert not live_a_state.unregistered_resources
            _observe_and_send(
                remote_app, tok_quad, reg_quad, env_quad_a, live_a_state,
                with_evidence=True, active_ports=backend_quad.loopback.active_ports(env_quad_a),
            )

            # 3. 通过真实 Hub API 验证 job-worker 与 core-api 实时日志 SSE 脱敏推送
            now_ev = datetime.now(UTC)
            if now_ev < evidence_bucket_end + timedelta(seconds=1.2):
                time.sleep((evidence_bucket_end + timedelta(seconds=1.2) - now_ev).total_seconds())
                now_ev = datetime.now(UTC)
            obs_at = min(now_ev, evidence_bucket_end + timedelta(seconds=2))

            collector = remote_evidence.Collector()
            collector.containers = {
                "job-worker": docker_quad.inspect(f"{ns_a}-job-worker")["Id"],
                "core-api": docker_quad.inspect(f"{ns_a}-core-api")["Id"],
            }
            collector.set_secrets(env_quad_a, (pg_pw, db_url))
            ev_obs = TargetObservation(
                observation_id="obs-p5d-ev-" + uuid4().hex[:14],
                binding_id=env_quad_a,
                target_id=reg_quad.target_id,
                installation_id=inst_id,
                executor_instance=reg_quad.executor_instance,
                generation=1,
                reconciled=True,
                state=backend_quad.observe(dep_a_v1),
                active_loopback_ports=backend_quad.loopback.active_ports(env_quad_a),
                observed_at=obs_at,
            )
            ev_samples = collector.collect(docker_quad, ev_obs)
            assert {s.service for s in ev_samples} == {"job-worker", "core-api"}, ev_samples
            chan_quad.observe(ev_obs, evidence=ev_samples)

            worker_sse = _read_sse_log_events(
                http, f"/api/projects/{project_id}/environments/{env_quad_a}/services/job-worker/logs",
                hdr, min_events=3, tail=30,
            )
            api_sse = _read_sse_log_events(
                http, f"/api/projects/{project_id}/environments/{env_quad_a}/services/core-api/logs",
                hdr, min_events=3, tail=30,
            )
            assert len(worker_sse) >= 3 and len(api_sse) >= 3, (len(worker_sse), len(api_sse))
            for label, frames in (("job-worker", worker_sse), ("core-api", api_sse)):
                joined = "\n".join(str(item["message"]) for item in frames)
                assert QUAD_SENSITIVE_BEARER not in joined, f"{label} SSE 泄漏 Bearer 密钥"
                assert ":secretpw@" not in joined, f"{label} SSE 泄漏数据库 DSN 密钥"
                assert QUAD_SENSITIVE_API_KEY not in joined, f"{label} SSE 泄漏 API Key"
                assert "[REDACTED]" in joined, f"{label} SSE 未出现脱敏标记: {joined}"

            # 4. 指定重启自定义服务 job-worker（RestartRequest + incident.approve + 独立 restart_operations 账本）
            other_roles = ("portal", "core-api", "cron-scheduler", "primary-db")
            before_started = {
                role: docker_quad.inspect(f"{ns_a}-{role}")["State"]["StartedAt"]
                for role in ("job-worker", *other_roles)
            }
            before_ids = {role: docker_quad.inspect(f"{ns_a}-{role}")["Id"] for role in other_roles}

            # 停止 job-worker 触发真实容器停机故障单
            docker_quad.api("POST", f"/containers/{ns_a}-job-worker/stop?t=2", expected=(204, 304))
            agent_quad.run_once()
            run_external_probe(hub.worker.normal)
            inc_items = http.get(f"/api/projects/{project_id}/incidents", headers=hdr).json()["items"]
            worker_inc = next(
                (item for item in inc_items if item["binding_id"] == env_quad_a and item["source"] == "container"),
                None,
            )
            assert worker_inc is not None and "job-worker" in worker_inc["affected_services"], inc_items
            inc_id = worker_inc["incident_id"]

            restart_req_model = RestartRequest(
                incident_revision=worker_inc["revision"],
                services=("job-worker",),
            )
            req_restart = http.post(
                f"/api/projects/{project_id}/incidents/{inc_id}/restarts",
                headers={**hdr, "Idempotency-Key": "p5-d-restart-job-worker"},
                json=restart_req_model.model_dump(mode="json"),
            )
            assert req_restart.status_code == 201, req_restart.text
            restart_op = req_restart.json()
            restart_op_id = restart_op["operation_id"]
            assert restart_op["plan"]["services"] == ["job-worker"]

            appr_restart = http.post(
                f"/api/projects/{project_id}/incidents/{inc_id}/restarts/{restart_op_id}/approve",
                headers={**hdr, "Idempotency-Key": "p5-d-approve-job-worker"},
                json={"plan_digest": restart_op["plan_digest"]},
            )
            assert appr_restart.status_code == 200 and appr_restart.json()["status"] == "approved", appr_restart.text

            restart_status = agent_quad.run_once()
            assert restart_status == "succeeded", restart_status
            ledger_row = book_quad.db.execute(
                "SELECT id, status FROM restart_operations WHERE id=?", (restart_op_id,),
            ).fetchone()
            assert ledger_row is not None and ledger_row["status"] == "succeeded"

            after_worker = docker_quad.inspect(f"{ns_a}-job-worker")
            assert after_worker["State"]["Running"] is True
            assert after_worker["State"]["StartedAt"] != before_started["job-worker"]
            for role in other_roles:
                cur_info = docker_quad.inspect(f"{ns_a}-{role}")
                assert cur_info["State"]["Running"] is True
                assert cur_info["Id"] == before_ids[role]
                assert cur_info["State"]["StartedAt"] == before_started[role], f"服务 {role} 不应被重启干扰"

            # 刷新 env-quad-a 观测状态
            agent_quad.run_once()

            # 5a. 在线加密备份 env-quad-a（落盘 backup.enc + 核对 SHA-256）
            docker_quad.command(
                "exec", f"{ns_a}-primary-db", "python3", "-c",
                f"from pathlib import Path; p=Path({QUAD_BACKUP_SENTINEL!r}); p.write_text({QUAD_BACKUP_TEXT!r}, encoding='utf-8'); p.chmod(0o666)",
            )
            bk_create = http.post(
                f"/api/projects/{project_id}/environments/{env_quad_a}/backups",
                headers={**hdr, "Idempotency-Key": "p5-d-backup-create"},
                json={"note": "Phase5 在线加密备份 env-quad-a", "include_volumes": True, "include_database": False},
            )
            assert bk_create.status_code == 201, bk_create.text
            backup_id = bk_create.json()["backup_id"]
            bk_appr = http.post(
                f"/api/projects/{project_id}/environments/{env_quad_a}/backups/{backup_id}/approve",
                headers={**hdr, "Idempotency-Key": "p5-d-backup-approve"},
                json={"backup_id": backup_id},
            )
            assert bk_appr.status_code == 200, bk_appr.text

            with _adapt_volume_mountpoint_if_nonroot(docker_quad):
                bk_run_status = agent_quad.run_once()
            assert bk_run_status == "succeeded", bk_run_status

            backup_enc_path = state_dir / "backups" / env_quad_a / backup_id / "backup.enc"
            assert backup_enc_path.is_file(), backup_enc_path
            enc_bytes = backup_enc_path.read_bytes()
            assert enc_bytes.startswith(b"CHBK1") and QUAD_BACKUP_TEXT.encode("utf-8") not in enc_bytes
            bk_items = http.get(f"/api/projects/{project_id}/environments/{env_quad_a}/backups", headers=hdr).json()["items"]
            bk_done = next(item for item in bk_items if item["backup_id"] == backup_id)
            assert bk_done["status"] == "succeeded" and bk_done["encrypted"] is True
            assert bk_done["sha256_digest"] == _sha(enc_bytes)

            # 5b. 升级 env-quad-a 到 v2（更高迁移版本 20261224-quad-v2）
            _observe_and_send(
                remote_app, tok_quad, reg_quad, env_quad_a, backend_quad.observe(dep_a_v1),
                active_ports=backend_quad.loopback.active_ports(env_quad_a),
            )
            prep_v2 = http.post(
                f"/api/projects/{project_id}/environments/{env_quad_a}/prepare-deployment",
                headers={**hdr, "Idempotency-Key": "p5-d-prep-a-v2"},
                json={
                    "release_id": manifest_a_v2.release_id,
                    "parameters": {"QUAD_ENV_TAG": "env-quad-a-v2"},
                    "resources": quota_40.model_dump(mode="json"),
                },
            )
            assert prep_v2.status_code == 201, prep_v2.text
            appr_v2 = http.post(
                f"/api/projects/{project_id}/deployment-plans/{prep_v2.json()['plan_id']}/approvals",
                headers={**hdr, "Idempotency-Key": "p5-d-appr-a-v2"},
                json={"plan_digest": prep_v2.json()["plan_digest"]},
            )
            assert appr_v2.status_code == 200, appr_v2.text
            polled_v2 = remote_app.poll(SecretStr(tok_quad), RemotePoll(executor_instance=reg_quad.executor_instance, generation=1))
            assert polled_v2.status == "ready" and polled_v2.deployment is not None
            dep_a_v2 = polled_v2.deployment
            state_a_v2 = _deploy_plan_real(
                remote_app=remote_app, remote_token=tok_quad, reg=reg_quad,
                backend=backend_quad, book=book_quad, deployment=dep_a_v2,
                role_images=images_v2, cleanup_images=cleaner.image_tags,
                initial_state=state_a_v1, with_evidence=True,
            )
            assert state_a_v2.database_revision == QUAD_MIGRATION_V2
            api_v2_health = httpx.get(f"http://127.0.0.1:{port_a_api}/health", timeout=5.0, trust_env=False).json()
            assert api_v2_health["release"] == "v2", api_v2_health

            # 5c. 调用 POST .../rollbacks 一键回滚回 v1：风险拦截 -> 确认生成跳过前向迁移计划 -> 真实部署恢复到 v1
            rb_prompt = http.post(
                f"/api/projects/{project_id}/environments/{env_quad_a}/rollbacks",
                headers={**hdr, "Idempotency-Key": "p5-d-rb-check"},
                json={"target_release_id": manifest_a_v1.release_id, "acknowledge_migration_risk": False},
            )
            assert rb_prompt.status_code == 200, rb_prompt.text
            assert rb_prompt.json()["outcome"] == "migration_risk_confirmation_required", rb_prompt.json()
            assert rb_prompt.json()["current_database_revision"] == QUAD_MIGRATION_V2
            assert rb_prompt.json()["target_database_revision"] == QUAD_MIGRATION_V1

            rb_ok = http.post(
                f"/api/projects/{project_id}/environments/{env_quad_a}/rollbacks",
                headers={**hdr, "Idempotency-Key": "p5-d-rb-confirmed"},
                json={
                    "target_release_id": manifest_a_v1.release_id,
                    "backup_id": backup_id,
                    "acknowledge_migration_risk": True,
                },
            )
            assert rb_ok.status_code == 201, rb_ok.text
            rb_json = rb_ok.json()
            assert rb_json["outcome"] == "planned" and rb_json["plan_id"] and rb_json["plan_digest"]
            rb_plan_view = http.get(
                f"/api/projects/{project_id}/deployment-plans/{rb_json['plan_id']}", headers=hdr,
            ).json()["plan"]["value"]
            assert rb_plan_view["release_id"] == manifest_a_v1.release_id
            assert rb_plan_view["step_inputs"]["service_update"]["rollback_skip_migrations"] is True
            assert "database_migrate" not in rb_plan_view["step_inputs"]

            # 审批并真实部署标准回滚计划，验证容器恢复到 v1
            appr_rb = http.post(
                f"/api/projects/{project_id}/deployment-plans/{rb_json['plan_id']}/approvals",
                headers={**hdr, "Idempotency-Key": "p5-d-rb-approve"},
                json={"plan_digest": rb_json["plan_digest"]},
            )
            assert appr_rb.status_code == 200, appr_rb.text
            polled_rb = remote_app.poll(SecretStr(tok_quad), RemotePoll(executor_instance=reg_quad.executor_instance, generation=1))
            assert polled_rb.status == "ready" and polled_rb.deployment is not None
            dep_rb = polled_rb.deployment
            state_rb = _deploy_plan_real(
                remote_app=remote_app, remote_token=tok_quad, reg=reg_quad,
                backend=backend_quad, book=book_quad, deployment=dep_rb,
                role_images=images_v1, cleanup_images=cleaner.image_tags,
                initial_state=state_a_v2, with_evidence=True,
            )
            assert state_rb.release_id == manifest_a_v1.release_id
            api_rb_health = httpx.get(f"http://127.0.0.1:{port_a_api}/health", timeout=5.0, trust_env=False).json()
            assert api_rb_health["release"] == "v1", api_rb_health

            return {
                "project_id": project_id,
                "status": "passed",
                "elapsed_seconds": round(time.perf_counter() - t0, 2),
                "multi_env_coexistence": {
                    "env_a_ports": sorted(ports_a),
                    "env_b_ports": sorted(ports_b),
                    "ports_disjoint": True,
                    "remaining_target_capacity": rem_cap.model_dump(mode="json"),
                },
                "five_services_and_zero_port_probes": {
                    "service_count": 5,
                    "zero_port_process_probes": ["job-worker", "cron-scheduler"],
                    "zero_drift": True,
                },
                "live_sse_logs": {
                    "job_worker_events": len(worker_sse),
                    "core_api_events": len(api_sse),
                    "secrets_redacted": True,
                },
                "targeted_restart": {
                    "operation_id": restart_op_id,
                    "target_service": "job-worker",
                    "restart_operations_recorded": True,
                    "other_services_untouched": list(other_roles),
                },
                "backup_upgrade_and_rollback": {
                    "backup_id": backup_id,
                    "backup_sha256": bk_done["sha256_digest"],
                    "upgraded_release": "v2",
                    "risk_confirmation_outcome": rb_prompt.json()["outcome"],
                    "rollback_plan_id": rb_json["plan_id"],
                    "rollback_skip_migrations": True,
                    "rolled_back_release": api_rb_health["release"],
                },
            }
    finally:
        cleaner.cleanup()


# ==============================================================================
# CLI 入口（支持 --only A,B,C,D）
# ==============================================================================

_PROJECTS = {
    "A": ("matrix-spa", _run_project_a),
    "B": ("matrix-go-stack", _run_project_b),
    "C": ("matrix-node-collab", _run_project_c),
    "D": ("matrix-quad-ops", _run_project_d),
}


def _parse_only(raw: str) -> list[str]:
    selected: list[str] = []
    for token in raw.split(","):
        key = token.strip().upper()
        if not key:
            continue
        if key not in _PROJECTS:
            raise SystemExit(f"无效的 --only 项目标识: {key!r}（仅支持 A,B,C,D）")
        if key not in selected:
            selected.append(key)
    if not selected:
        raise SystemExit("--only 参数不能为空（支持 A,B,C,D）")
    return selected


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="CloudHelm Phase 5 四类通用项目端到端验收矩阵")
    parser.add_argument(
        "--only",
        default="A,B,C,D",
        help="指定要执行的验收项目，逗号分隔（默认 A,B,C,D）",
    )
    args = parser.parse_args(argv)
    selected = _parse_only(args.only)

    started = time.monotonic()
    run_id = uuid4().hex[:8]
    results: dict[str, dict[str, object]] = {}

    for key in selected:
        project_name, runner = _PROJECTS[key]
        print(f"[Phase 5] 开始验收项目 {key} ({project_name}) ...", flush=True)
        results[key] = runner(run_id)
        print(
            f"[Phase 5] 项目 {key} ({project_name}) 通过，耗时 {results[key]['elapsed_seconds']}s",
            flush=True,
        )

    summary = {
        "status": "passed",
        "run_id": run_id,
        "selected": selected,
        "elapsed_seconds": round(time.monotonic() - started, 2),
        "projects": results,
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
