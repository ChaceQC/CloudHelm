"""Phase 1 端到端通用性验收脚本（WSL Ubuntu + 真实 PG/DBOS/Git/Docker 29/Buildx）。

使用全新多服务第三方开源风格项目 `pulseboard`（Go API + Node/Vite 风格 Web 前端 + Redis + PostgreSQL 18，
自定义目录 `server/` 与 `web/`，含多阶段 Dockerfile、.dockerignore、ARG 与受保护验收目录），
按 docs/implementation/universal-development-refactor-plan.md 的 Phase 1 验收标准实测以下 6 个阶段：

1. 导入无配置仓库 -> 自动探测 suggested_descriptor -> 真实 AI 部署分析注入草稿并产出
   project-descriptor-r2 -> 提交到源仓库并多轮 git_fetch -> 验证部署要求与源码记录正常；
2. 创建开发任务（writable_globs=["server/**", "web/**"]），验证 acceptance.protected_paths 自动并入 protected_globs；
3. 启动真实多服务开发容器（compose-dev-r1：server Go 容器 + web Node 容器 + cache Redis + db Postgres 18），
   分容器真实执行 go test / go vet / node test.mjs / node lint.mjs 与 sandbox.exec 白名单/自定义/黑名单校验；
4. 用真实 AgentRuntimeApplication + AnthropicMessagesModel（auth_mode="none" 不发送 x-api-key 头）完成开发 Run：
   调用 repo_map 提取 Go func/type 与 JS 符号，校验受保护路径被拒，修改 server/main.go 和 web/src/app.mjs 并冻结候选；
5. 用通用构建引擎（prepare_build + ControlledBuildRunner / build_service_image + export_image_as_oci +
   ArtifactStore + load_oci_archive + verify_build_artifacts + read_build_result）构建全部 4 服务 OCI 归档并校验；
6. 并发线程同时执行 2 个不同项目的真实 build_service_image（带 Barrier 同步起跑验证时间重叠），确认无全局锁阻塞。
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing, contextmanager
from datetime import UTC, datetime
from functools import partial
import hashlib
import importlib
import json
import os
from pathlib import Path, PurePosixPath
from secrets import token_hex
import shutil
import subprocess
import threading
import time
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import httpx
from sqlalchemy import select

from database.uow import UnitOfWork
from modules.agent_runtime import application as runtime_app_module
from modules.agent_runtime.model_config_application import ModelConfigApplication
from modules.agent_runtime.tables import agent_runs
from modules.artifacts.content_store import ArtifactStore
from modules.artifacts.oci_archive import inspect_oci_archive
from modules.collaboration.facts import read_declaration
from modules.collaboration.guards import read_task
from modules.collaboration.records import read_registered_reference
from modules.collaboration.writable_paths import read_writable_policy
from modules.builds.commands import BuildApplication
from modules.builds.queries import read_build_intent
from modules.execution.docker_endpoint import use_socket
from modules.projects.commands import ProjectApplication
from modules.projects.deployment_adoption import create_project_task
from modules.projects.deployment_analysis import analysis_detail, start_analysis
from modules.projects.deployment_requirements import read_deployment_requirements
from modules.repositories.commands import RepositoryApplication as SourceImportApplication
from modules.projects.tables import projects
from modules.workspaces.application import WorkspaceApplication
from modules.sandboxes.development_application import WorkspaceDevelopmentApplication
from modules.workspaces.file_operations import WorkspaceFileService
from modules.workspaces.git_url_import import ExternalGitSourceImporter
from modules.workspaces.operations import pending_workspace_operations
from modules.workspaces.tables import workspaces
from packages.contracts.agent.model_configs import UpsertModelConfigRequest
from packages.contracts.agent.sessions import StartTaskAgentRequest
from packages.contracts.agent.workspace_sandbox import SandboxExec, WorkspaceRunLint, WorkspaceRunTest
from packages.contracts.agent.workspace_tools import CodeRepoMap
from packages.contracts.execution.resources import AllocationIdentity
from packages.contracts.execution.storage import DevelopmentStorageRef
from packages.contracts.projects.deployment_analysis import AnalyzeDeployment
from packages.contracts.projects.deployment_requirements import DeploymentRequirementsRequest
from packages.contracts.projects.descriptor import ProjectDescriptor
from packages.contracts.projects.settings import CreateProjectApiRequest
from packages.contracts.projects.sources import FetchGitSourceRequest, ImportGitSourceRequest
from packages.contracts.releases.artifacts import ArtifactLimits, MAX_ARCHIVE_BYTES
from packages.contracts.releases.build_requests import RequestBuildRequest
from packages.contracts.sandboxes.development_requests import (
    DisposeWorkspaceDevelopmentRequest,
    PrepareWorkspaceDevelopmentRequest,
)
from packages.contracts.tasks.requests import CreateProjectTask
from packages.contracts.workspaces.candidates import workspace_runtime_scope_id
from packages.contracts.workspaces.git import content_digest
from tests.fixtures.hub import guard, isolated_hub, services
from tests.fixtures.agent_mock import _sse_tool_call

_ENG_REGISTRY_MOD = importlib.import_module("services.dev-runner.engineering_registry")
_ENG_RUNTIME_MOD = importlib.import_module("services.hub-worker.engineering_runtime")
_ENG_BUILD_MOD = importlib.import_module("services.hub-worker.engineering_build")
_ENG_DEF_MOD = importlib.import_module("services.dev-runner.engineering_definition")
_BUILDKIT_MOD = importlib.import_module("services.dev-runner.buildkit_container")
_BUILD_RUNNER_MOD = importlib.import_module("services.dev-runner.engineering_build_runner")
_BUILD_ATTEMPT_MOD = importlib.import_module("services.dev-runner.engineering_build_attempt")
_BUILD_OBS_MOD = importlib.import_module("services.dev-runner.engineering_build_observation")
_OCI_IO_MOD = importlib.import_module("services.dev-runner.oci_image_io")
_DEV_RUNTIME_MOD = importlib.import_module("services.dev-runner.workspace_development_runtime")
_DEV_LIFECYCLE_MOD = importlib.import_module("services.dev-runner.workspace_development_lifecycle")
_DEV_DOCKER_MOD = importlib.import_module("services.dev-runner.workspace_development_docker")
_DEV_REGISTRY_MOD = importlib.import_module("services.dev-runner.workspace_development_registry")
_SANDBOX_MOD = importlib.import_module("services.dev-runner.workspace_sandbox")
_RES_CTX_MOD = importlib.import_module("services.dev-runner.resource_context")
_TOOLCHAIN_MOD = importlib.import_module("services.dev-runner.toolchain")

PROJECT_ID = "pulseboard"
REDIS_IMAGE = "redis@sha256:02f2cc4882f8bf87c79a220ac958f58c700bdec0dfb9b9ea61b62fb0e8f1bfcf"
POSTGRES_IMAGE = "postgres:18-alpine"
GO_DEV_IMAGE = "golang:1.26-alpine"
NODE_DEV_IMAGE = "node:22.23.2-bookworm-slim"
NGINX_IMAGE = "nginx:1.29-alpine"

COMPOSE_YAML = f"""name: pulseboard
services:
  server:
    build:
      context: ./server
      dockerfile: Dockerfile
      target: runtime
      args:
        APP_VERSION: "1.0.0"
    networks:
      - application
    restart: unless-stopped
    depends_on:
      - cache
      - db
    environment:
      APP_NAME: pulseboard
      REDIS_ADDR: cache:6379
      DATABASE_HOST: db
  web:
    build:
      context: ./web
      dockerfile: Dockerfile
    ports:
      - "127.0.0.1:18080:8080"
    networks:
      - application
    restart: unless-stopped
    depends_on:
      - server
    environment:
      API_UPSTREAM: http://server:8080
  cache:
    image: {REDIS_IMAGE}
    networks:
      - application
    restart: unless-stopped
  db:
    image: {POSTGRES_IMAGE}
    networks:
      - application
    restart: unless-stopped
    volumes:
      - db_data:/var/lib/postgresql/data
    environment:
      POSTGRES_DB: pulseboard
      POSTGRES_USER: pulse
      PGDATA: /var/lib/postgresql/data
      POSTGRES_HOST_AUTH_METHOD: scram-sha-256
      POSTGRES_PASSWORD: "${{POSTGRES_PASSWORD}}"
networks:
  application:
    driver: bridge
    internal: true
volumes:
  db_data:
    driver: local
x-cloudhelm:
  contract: cloudhelm.compose-r3
  secret_refs:
    POSTGRES_PASSWORD:
      services: [db]
      kind: env
      target: environment.POSTGRES_PASSWORD
"""

SERVER_GO_MOD = """module github.com/pulseboard/server

go 1.24
"""

SERVER_MAIN_GO = """package main

import (
\t"encoding/json"
\t"net/http"
)

var appVersion = "dev"

type HealthStatus struct {
\tStatus  string `json:"status"`
\tVersion string `json:"version"`
}

type BoardSummary struct {
\tService string `json:"service"`
\tBanner  string `json:"banner"`
\tVersion string `json:"version"`
}

func BuildSummary() BoardSummary {
\treturn BoardSummary{
\t\tService: "pulseboard-server",
\t\tBanner:  "PulseBoard Initial",
\t\tVersion: appVersion,
\t}
}

func NewMux() *http.ServeMux {
\tmux := http.NewServeMux()
\tmux.HandleFunc("/health", func(w http.ResponseWriter, r *http.Request) {
\t\tw.Header().Set("Content-Type", "application/json")
\t\t_ = json.NewEncoder(w).Encode(HealthStatus{Status: "ok", Version: appVersion})
\t})
\tmux.HandleFunc("/api/summary", func(w http.ResponseWriter, r *http.Request) {
\t\tw.Header().Set("Content-Type", "application/json")
\t\t_ = json.NewEncoder(w).Encode(BuildSummary())
\t})
\treturn mux
}

func main() {
\t_ = http.ListenAndServe(":8080", NewMux())
}
"""

SERVER_MAIN_TEST_GO = """package main

import (
\t"encoding/json"
\t"net/http"
\t"net/http/httptest"
\t"testing"
)

func TestBuildSummary(t *testing.T) {
\tsummary := BuildSummary()
\tif summary.Service != "pulseboard-server" {
\t\tt.Fatalf("unexpected service: %s", summary.Service)
\t}
\tif summary.Banner == "" {
\t\tt.Fatalf("banner must not be empty")
\t}
}

func TestHealthEndpoint(t *testing.T) {
\trec := httptest.NewRecorder()
\treq := httptest.NewRequest(http.MethodGet, "/health", nil)
\tNewMux().ServeHTTP(rec, req)
\tif rec.Code != http.StatusOK {
\t\tt.Fatalf("unexpected status: %d", rec.Code)
\t}
\tvar payload HealthStatus
\tif err := json.Unmarshal(rec.Body.Bytes(), &payload); err != nil {
\t\tt.Fatalf("invalid json: %v", err)
\t}
\tif payload.Status != "ok" {
\t\tt.Fatalf("unexpected payload: %+v", payload)
\t}
}
"""

SERVER_DOCKERFILE = f"""FROM {GO_DEV_IMAGE} AS builder
ARG APP_VERSION=0.1.0
WORKDIR /src
COPY go.mod ./
COPY . .
RUN CGO_ENABLED=0 GOOS=linux GOARCH=amd64 go build -ldflags "-X main.appVersion=${{APP_VERSION}}" -o /out/pulse-server .

FROM scratch AS runtime
COPY --from=builder /out/pulse-server /pulse-server
EXPOSE 8080
ENTRYPOINT ["/pulse-server"]
"""

SERVER_DOCKERIGNORE = """*.tmp
*.log
README.md
"""

WEB_PACKAGE_JSON = json.dumps(
    {
        "name": "pulseboard-web",
        "version": "1.0.0",
        "private": True,
        "type": "module",
        "scripts": {
            "test": "node test.mjs",
            "lint": "node lint.mjs",
            "build": "node src/app.mjs --build",
        },
    },
    indent=2,
) + "\n"

WEB_APP_MJS = """export const APP_TITLE = "PulseBoard Dashboard";

export function renderBoardHtml(title = APP_TITLE) {
  return `<!doctype html><html><head><meta charset="utf-8"><title>${title}</title></head><body><h1>${title}</h1></body></html>`;
}

if (process.argv.includes("--build")) {
  process.stdout.write(renderBoardHtml());
}
"""

WEB_TEST_MJS = """import assert from "node:assert/strict";
import { APP_TITLE, renderBoardHtml } from "./src/app.mjs";

const html = renderBoardHtml();
assert.ok(html.includes("<!doctype html>"), "missing doctype");
assert.ok(html.includes(APP_TITLE), "missing app title");
console.log("web unit tests passed:", APP_TITLE);
"""

WEB_LINT_MJS = """import fs from "node:fs";

const files = ["src/app.mjs", "test.mjs"];
for (const file of files) {
  const text = fs.readFileSync(file, "utf8");
  if (text.includes("\\t")) {
    throw new Error(`tab indentation disallowed in ${file}`);
  }
  if (text.includes("console.error(")) {
    throw new Error(`console.error disallowed in ${file}`);
  }
}
console.log("web lint passed:", files.length, "files");
"""

WEB_DOCKERFILE = f"""FROM {NODE_DEV_IMAGE} AS builder
WORKDIR /app
COPY package.json ./
COPY src ./src
RUN node src/app.mjs --build > /app/index.html

FROM {NGINX_IMAGE} AS runtime
COPY --from=builder /app/index.html /usr/share/nginx/html/index.html
EXPOSE 80
"""

WEB_DOCKERIGNORE = """*.log
node_modules
"""

ACCEPTANCE_SUITE_JSON = json.dumps(
    {"suite": "pulseboard-acceptance", "checks": ["server.health", "web.home"]},
    indent=2,
) + "\n"


class _IntakeDockerCleaner:
    """记录本次实测新创建的容器、网络与镜像摘要，确保 finally 中无残留且不误删既有基础镜像。"""

    def __init__(self) -> None:
        self.baseline_image_ids = self._current_image_ids()
        self.containers: set[str] = set()
        self.networks: set[str] = set()
        self.image_tags: set[str] = set()
        self.image_digests: set[str] = set()
        self.dev_env_ids: set[str] = set()

    @staticmethod
    def _current_image_ids() -> set[str]:
        proc = subprocess.run(
            ["docker", "images", "-q", "--no-trunc"],
            capture_output=True, text=True, check=False,
        )
        return {line.strip() for line in proc.stdout.splitlines() if line.strip()}

    def track_loaded_digest(self, digest: str) -> None:
        if digest and digest not in self.baseline_image_ids:
            self.image_digests.add(digest)

    def cleanup(self) -> dict[str, int]:
        removed_containers = 0
        removed_networks = 0
        removed_images = 0

        # 清理按开发环境 ID 残留的容器与网络
        for env_id in list(self.dev_env_ids):
            listed = subprocess.run(
                ["docker", "ps", "-aq", "--no-trunc", "--filter", f"label=cloudhelm.environment_id={env_id}"],
                capture_output=True, text=True, check=False,
            )
            for cid in listed.stdout.splitlines():
                if cid.strip():
                    self.containers.add(cid.strip())
            nets = subprocess.run(
                ["docker", "network", "ls", "-q", "--no-trunc", "--filter", f"label=cloudhelm.environment_id={env_id}"],
                capture_output=True, text=True, check=False,
            )
            for nid in nets.stdout.splitlines():
                if nid.strip():
                    self.networks.add(nid.strip())

        for cid in list(self.containers):
            exists = subprocess.run(["docker", "container", "inspect", cid], capture_output=True, text=True, check=False)
            if exists.returncode == 0:
                res = subprocess.run(["docker", "rm", "-f", "-v", cid], capture_output=True, text=True, check=False)
                if res.returncode == 0:
                    removed_containers += 1
        for nid in list(self.networks):
            res = subprocess.run(["docker", "network", "rm", nid], capture_output=True, text=True, check=False)
            if res.returncode == 0:
                removed_networks += 1
        for ref in [*self.image_tags, *self.image_digests]:
            if ref in self.baseline_image_ids:
                continue
            res = subprocess.run(["docker", "image", "rm", "-f", ref], capture_output=True, text=True, check=False)
            if res.returncode == 0:
                removed_images += 1
        return {
            "removed_containers": removed_containers,
            "removed_networks": removed_networks,
            "removed_images": removed_images,
        }


class _TempStorageAdmission:
    """为临时目录提供与 EngineeringRegistry / WorkspaceDevelopmentJournal 兼容的真实 FD 准入对象。"""

    def __init__(self, workspace_dir: Path, storage_ref: DevelopmentStorageRef) -> None:
        self.directory = workspace_dir
        self.directory_fd = os.open(workspace_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
        self.storage_ref = storage_ref
        self._closed = False
        self.snapshot = self._make_snapshot()

    def _make_snapshot(self):
        free = shutil.disk_usage(self.directory).free
        return SimpleNamespace(
            purpose=self.storage_ref.purpose,
            allocatable_bytes=free,
            accounted_backing_bytes=1024**3,
            registration=SimpleNamespace(
                storage_id=self.storage_ref.storage_id,
                instance_revision=self.storage_ref.instance_revision,
                scope="local_controlled_development",
                allowed_purposes=("git", "workspace", "candidate", "cache", "archive"),
            ),
        )

    def observe(self):
        if self._closed:
            raise RuntimeError("temp_storage_admission_closed")
        self.snapshot = self._make_snapshot()
        return self.snapshot

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            os.close(self.directory_fd)


class _IntakeRegistry(_ENG_REGISTRY_MOD.EngineeringRegistry):
    """基于 isolated_hub 临时目录的真实文件存储登记（含 git/workspace/cache/archive 与 pin 支持）。"""

    def __init__(self, base_dir: Path) -> None:
        self.storage_ref = DevelopmentStorageRef(
            storage_id="dev-storage-" + token_hex(16),
            instance_revision=token_hex(16),
            purpose="workspace",
        )
        registration = _ENG_REGISTRY_MOD.EngineeringRegistration(storage=self.storage_ref)
        super().__init__(registration)
        self.data_root = base_dir / "eng-data"
        self.data_root.mkdir(mode=0o700, exist_ok=True)
        for sub in ("git", "workspace", "cache", "archive"):
            (self.data_root / sub).mkdir(mode=0o700, exist_ok=True)
        self._admission = _TempStorageAdmission(self.data_root / "workspace", self.storage_ref)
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
            if build_pin or self.endpoint_context is None:
                yield self.storage
            else:
                with self.endpoint_context():
                    yield self.storage
            self.storage.observe()
        finally:
            self._active.reset(token)

    def current_storage(self):
        storage = self._active.get()
        if storage is None:
            raise _ENG_REGISTRY_MOD.EngineeringRegistryError("engineering_storage_admission_required")
        storage.observe()
        return storage

    def close(self) -> None:
        self._admission.close()


class _IntakeBoundGroup:
    """为非 root WSL 验收提供真实 Docker socket 与 systemd cgroup slice 绑定。"""

    def __init__(self, storage_ref: DevelopmentStorageRef, *, label: str) -> None:
        token = token_hex(12)
        self.binding = f"resource-{token}"
        self.unit = f"cloudhelmintake{label}{token[:8]}.slice"
        self.path = Path("/sys/fs/cgroup") / self.unit
        self.socket = Path("/var/run/docker.sock")
        self.stopped = False
        self.registration = SimpleNamespace(storage=storage_ref)
        self.request = SimpleNamespace(
            resources=SimpleNamespace(hard_limits=SimpleNamespace(preview_slots=0)),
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
            "-c", "user.name=CloudHelm Intake",
            "-c", "user.email=intake@example.invalid",
            "-c", "commit.gpgSign=false",
            *args,
        ],
        cwd=repo,
        encoding="utf-8",
    ).strip()


def _create_initial_pulseboard_repo(repo: Path) -> str:
    """创建不含 cloudhelm.project.json 的多服务开源风格仓库。"""
    files = {
        "README.md": "# PulseBoard\n\nGo API + Node Web + Redis + PostgreSQL.\n",
        "compose.yaml": COMPOSE_YAML,
        "server/go.mod": SERVER_GO_MOD,
        "server/main.go": SERVER_MAIN_GO,
        "server/main_test.go": SERVER_MAIN_TEST_GO,
        "server/Dockerfile": SERVER_DOCKERFILE,
        "server/.dockerignore": SERVER_DOCKERIGNORE,
        "web/package.json": WEB_PACKAGE_JSON,
        "web/src/app.mjs": WEB_APP_MJS,
        "web/test.mjs": WEB_TEST_MJS,
        "web/lint.mjs": WEB_LINT_MJS,
        "web/Dockerfile": WEB_DOCKERFILE,
        "web/.dockerignore": WEB_DOCKERIGNORE,
        "acceptance/suite.json": ACCEPTANCE_SUITE_JSON,
    }
    for rel, content in files.items():
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8", newline="\n")
    _git(repo, "init", "--quiet", "--initial-branch=main")
    _git(repo, "add", ".")
    _git(repo, "commit", "--quiet", "-m", "feat: initialize pulseboard multi-service repo without descriptor")
    return _git(repo, "rev-parse", "HEAD")


def _build_full_descriptor(suggested: dict) -> dict:
    """基于自动探测草稿构造完整 project-descriptor-r2 配置。"""
    assert suggested["schema_revision"] == "project-descriptor-r2"
    assert suggested["compose_path"] == "compose.yaml"
    assert set(suggested["services"]) == {"server", "web", "cache", "db"}

    descriptor = {
        "schema_revision": "project-descriptor-r2",
        "project_kind": "generic-web",
        "compose_path": "compose.yaml",
        "entry_service": "web",
        "services": {
            "server": {
                "build": {
                    "context": "server",
                    "dockerfile": "Dockerfile",
                    "target": "runtime",
                    "args": {"APP_VERSION": "1.0.0"},
                },
                "image": GO_DEV_IMAGE,
                "ports": [8080],
                "depends_on": ["cache", "db"],
                "environment": {
                    "APP_NAME": "pulseboard",
                    "REDIS_ADDR": "cache:6379",
                    "DATABASE_HOST": "db",
                },
            },
            "web": {
                "build": {
                    "context": "web",
                    "dockerfile": "Dockerfile",
                },
                "image": NODE_DEV_IMAGE,
                "ports": [8080],
                "depends_on": ["server"],
                "environment": {
                    "API_UPSTREAM": "http://server:8080",
                },
            },
            "cache": {
                "image": REDIS_IMAGE,
                "ports": [6379],
                "healthcheck": {
                    "kind": "exec",
                    "command": ["redis-cli", "ping"],
                },
            },
            "db": {
                "image": POSTGRES_IMAGE,
                "ports": [5432],
                "environment": {
                    "POSTGRES_DB": "pulseboard",
                    "POSTGRES_USER": "pulse",
                    "PGDATA": "/var/lib/postgresql/data",
                    "POSTGRES_HOST_AUTH_METHOD": "trust",
                },
                "healthcheck": {
                    "kind": "exec",
                    "command": ["pg_isready", "-U", "pulse", "-d", "pulseboard"],
                },
            },
        },
        "dev_environment": {
            "start_services": ["server", "web", "cache", "db"],
            "test_commands": [
                {
                    "id": "go-unit",
                    "command": ["go", "test", "-v", "./..."],
                    "working_dir": "server",
                    "service": "server",
                    "timeout_seconds": 120,
                },
                {
                    "id": "web-unit",
                    "command": ["node", "test.mjs"],
                    "working_dir": "web",
                    "service": "web",
                    "timeout_seconds": 60,
                },
            ],
            "lint_commands": [
                {
                    "id": "go-vet",
                    "command": ["go", "vet", "./..."],
                    "working_dir": "server",
                    "service": "server",
                    "timeout_seconds": 120,
                },
                {
                    "id": "web-lint",
                    "command": ["node", "lint.mjs"],
                    "working_dir": "web",
                    "service": "web",
                    "timeout_seconds": 60,
                },
            ],
            "build_commands": [
                {
                    "id": "web-build",
                    "command": ["node", "src/app.mjs", "--build"],
                    "working_dir": "web",
                    "service": "web",
                    "timeout_seconds": 60,
                },
            ],
            "sandbox_exec_enabled": True,
            "allowed_executables": ["gofmt", "uname"],
        },
        "preview": {
            "mode": "web_http",
            "entry_service": "web",
            "container_port": 8080,
            "health_path": "/",
        },
        "acceptance": {
            "mode": "none",
            "protected_paths": ["acceptance/**"],
        },
        "dependency_manifests": [
            {"ecosystem": "go", "manifest_path": "server/go.mod"},
            {"ecosystem": "node", "manifest_path": "web/package.json"},
        ],
        "sandbox_exec_enabled": True,
    }
    validated = ProjectDescriptor.model_validate(descriptor)
    return validated.model_dump(mode="json")


def _anthropic_sse_tool_call(model: str, call_id: str, name: str, arguments: dict) -> httpx.Response:
    """构造标准 Anthropic Messages 流式 tool_use SSE 响应。"""
    args_json = json.dumps(arguments, ensure_ascii=False)
    mid = max(1, len(args_json) // 2)
    events = [
        (
            "message_start",
            {
                "type": "message_start",
                "message": {
                    "id": f"msg_{call_id}",
                    "type": "message",
                    "role": "assistant",
                    "model": model,
                    "content": [],
                    "stop_reason": None,
                    "stop_sequence": None,
                    "usage": {"input_tokens": 180, "output_tokens": 1},
                },
            },
        ),
        (
            "content_block_start",
            {
                "type": "content_block_start",
                "index": 0,
                "content_block": {"type": "tool_use", "id": call_id, "name": name, "input": {}},
            },
        ),
        (
            "content_block_delta",
            {
                "type": "content_block_delta",
                "index": 0,
                "delta": {"type": "input_json_delta", "partial_json": args_json[:mid]},
            },
        ),
        (
            "content_block_delta",
            {
                "type": "content_block_delta",
                "index": 0,
                "delta": {"type": "input_json_delta", "partial_json": args_json[mid:]},
            },
        ),
        ("content_block_stop", {"type": "content_block_stop", "index": 0}),
        (
            "message_delta",
            {
                "type": "message_delta",
                "delta": {"stop_reason": "tool_use", "stop_sequence": None},
                "usage": {"output_tokens": 42},
            },
        ),
        ("message_stop", {"type": "message_stop"}),
    ]
    body = "".join(f"event: {ev}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n" for ev, payload in events)
    return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, content=body)


def _patch_local_git_fetch(repo: Path):
    """只把 git fetch 的远端地址重定向到本地真实 Git 仓库，完整保留 Git fetch/校验/落库路径。"""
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
        return db.scalar(select(projects.c.revision).where(projects.c.project_id == project_id))


def _stage1_import_detect_analyze_fetch(hub, worker, registry: _IntakeRegistry, repo: Path) -> dict:
    t0 = time.perf_counter()
    initial_commit = _create_initial_pulseboard_repo(repo)

    created = ProjectApplication(hub.api.normal).create_project(
        hub.actor, CreateProjectApiRequest(project_id=PROJECT_ID, name="PulseBoard 多服务通用项目"),
        idempotency_key="intake-create-project",
    )
    assert created.status_code == 201, created.body.code
    sources = SourceImportApplication(hub.api.normal, hub.api.control)

    # 1a. 首次导入不含 cloudhelm.project.json 的仓库
    imp_req = ImportGitSourceRequest(
        expected_project_revision=created.body.project.revision,
        repository_url="https://example.invalid/pulseboard.git",
        git_ref="main",
        target_branch="refs/heads/main",
    )
    accepted = sources.import_git_repository(hub.actor, PROJECT_ID, imp_req, idempotency_key="intake-import-1")
    assert accepted.status_code == 202, accepted.body.code
    import_op_id = accepted.body.operation_id

    with _patch_local_git_fetch(repo):
        imported = worker.source_import(import_op_id)
    assert imported["state"] == "registered", imported
    import_view = sources.query(hub.actor, PROJECT_ID, import_op_id)
    assert import_view.registration.source_ref.revision == initial_commit
    repository_id = import_view.repository_id

    # 1b. read_deployment_requirements 自动探测 suggested_descriptor
    with patch.object(_ENG_REGISTRY_MOD, "EngineeringRegistry", return_value=registry):
        req_before = read_deployment_requirements(
            hub.api.control, registry.registration, hub.actor, PROJECT_ID, import_view.source_revision_id,
            DeploymentRequirementsRequest(),
        )
    assert req_before.descriptor_status == "missing", req_before.descriptor_status
    suggested = req_before.suggested_descriptor
    assert isinstance(suggested, dict), "expected suggested_descriptor when cloudhelm.project.json is missing"
    assert suggested["compose_path"] == "compose.yaml"
    assert set(suggested["services"]) == {"server", "web", "cache", "db"}
    manifest_ecos = {m["ecosystem"]: m["manifest_path"] for m in suggested["dependency_manifests"]}
    assert manifest_ecos.get("go") == "server/go.mod", manifest_ecos
    assert manifest_ecos.get("node") == "web/package.json", manifest_ecos

    # 1c. 登记离线模型配置（OpenAI Chat 用于部署分析，Anthropic Messages 用于 Stage 4 开发 Run）
    model_apps = ModelConfigApplication(hub.api.normal, hub.api.control)
    analysis_cfg = UpsertModelConfigRequest(
        config_id="intake-analysis",
        display_name="Intake 部署分析离线模型",
        auth_mode="none",
        api_protocol="openai_chat_completions",
        base_url="https://offline-analysis.invalid/v1",
        default_model_name="analysis-offline",
        set_as_default=True,
        models=({"model_id": "analysis-offline", "pricing": {"basis": "free"}},),
    )
    st, saved = model_apps.upsert_config(hub.actor, analysis_cfg, project_id=PROJECT_ID, idempotency_key="cfg-analysis")
    assert st == 201, saved.code

    generated_descriptor = _build_full_descriptor(suggested)
    descriptor_text = json.dumps(generated_descriptor, ensure_ascii=False, indent=2) + "\n"

    prompt_saw_suggested = False
    analysis_calls: list[str] = []

    def analysis_reply(request: httpx.Request) -> httpx.Response:
        nonlocal prompt_saw_suggested
        payload = json.loads(request.content)
        if not analysis_calls:
            all_text = json.dumps(payload["messages"], ensure_ascii=False)
            assert "suggested_descriptor" in all_text, "suggested_descriptor 未注入部署分析 Prompt"
            assert "server/go.mod" in all_text and "web/package.json" in all_text
            prompt_saw_suggested = True
        step = len(analysis_calls)
        steps = (
            ("deployment_read_source", {"path": "compose.yaml"}),
            ("deployment_read_source", {"path": "server/go.mod"}),
            ("deployment_read_source", {"path": "web/package.json"}),
            ("deployment_check_spec", {"path": "cloudhelm.project.json", "content": descriptor_text}),
            (
                "final_result",
                {
                    "summary": "已基于自动探测草稿生成适用于 Go + Node + Redis + Postgres 四服务项目的完整项目描述。",
                    "findings": [
                        {
                            "description": "仓库包含 compose.yaml 声明 server/web/cache/db 四个服务，缺少 cloudhelm.project.json。",
                            "evidence": [{"path": "compose.yaml", "start_line": 1, "end_line": 12}],
                        },
                        {
                            "description": "server 为 Go 模块，web 为 Node 模块。",
                            "evidence": [
                                {"path": "server/go.mod", "start_line": 1, "end_line": 3},
                                {"path": "web/package.json", "start_line": 1, "end_line": 8},
                            ],
                        },
                    ],
                    "proposed_changes": [
                        {
                            "path": "cloudhelm.project.json",
                            "reason": "补充通用项目描述符 project-descriptor-r2",
                            "content": descriptor_text,
                        }
                    ],
                    "required_inputs": [
                        {
                            "name": "POSTGRES_PASSWORD",
                            "purpose": "PostgreSQL 服务运行所需的数据库凭据引用",
                            "provider": "secret_store",
                            "sensitive": True,
                            "impact": "远端正式部署数据库服务时需要绑定该密钥槽",
                        }
                    ],
                    "questions": [],
                    "unsupported": [],
                    "checks_to_repeat": ["go-unit", "web-unit"],
                },
            ),
        )
        name, args = steps[step]
        if step == 4:
            # 验证 deployment_check_spec 返回零问题
            tool_msgs = [m for m in payload["messages"] if m.get("role") == "tool"]
            check_out = json.loads(tool_msgs[-1]["content"])
            assert check_out["issues"] == [], f"descriptor check issues: {check_out}"
        analysis_calls.append(name)
        return _sse_tool_call("analysis-offline", f"an-{step + 1}", name, args)

    started = start_analysis(
        hub.agents, hub.actor, PROJECT_ID,
        AnalyzeDeployment(
            source_ref=import_view.registration.source_ref,
            reason="自动探测并生成 PulseBoard 多服务项目的 cloudhelm.project.json",
            budget={"amount": "2", "currency": "USD"},
            model_config_id="intake-analysis",
            model_name="analysis-offline",
        ),
        "intake-start-analysis",
    )
    planner_app = runtime_app_module.AgentRuntimeApplication(
        hub.worker.normal, hub.client,
        control_engine=hub.worker.control,
        deployment_loader=worker.load_deployment_materials,
    )
    with patch.object(
        runtime_app_module, "run_turn",
        partial(runtime_app_module.run_turn, transport=httpx.MockTransport(analysis_reply)),
    ):
        plan_res = planner_app.advance_session(started.run_id)
    assert plan_res["state"] == "succeeded", plan_res
    assert prompt_saw_suggested, "未能验证 suggested_descriptor 注入分析 Prompt"
    detail = analysis_detail(hub.api.control, hub.actor, PROJECT_ID, started.analysis_id)
    assert detail.task_state == "completed" and detail.handoff is not None
    assert [c.path for c in detail.handoff.proposed_changes] == ["cloudhelm.project.json"]
    ai_descriptor_content = detail.handoff.proposed_changes[0].content
    parsed_ai_descriptor = ProjectDescriptor.model_validate_json(ai_descriptor_content)
    assert parsed_ai_descriptor.acceptance.protected_paths == ("acceptance/**",)

    # 1d. 将 AI 生成的 cloudhelm.project.json 提交到源仓库并执行两轮 git_fetch
    (repo / "cloudhelm.project.json").write_text(ai_descriptor_content, encoding="utf-8", newline="\n")
    _git(repo, "add", "cloudhelm.project.json")
    commit_after_descriptor = _git(repo, "commit", "--quiet", "-m", "chore: add cloudhelm.project.json") or _git(repo, "rev-parse", "HEAD")
    commit_after_descriptor = _git(repo, "rev-parse", "HEAD")

    fetch1_req = FetchGitSourceRequest(
        expected_project_revision=_project_revision(hub.api.normal, PROJECT_ID),
        git_ref="main",
    )
    fetch1_acc = sources.fetch_git_repository(
        hub.actor, PROJECT_ID, repository_id, fetch1_req, idempotency_key="intake-fetch-1",
    )
    assert fetch1_acc.status_code == 202, fetch1_acc.body.code
    with _patch_local_git_fetch(repo):
        fetch1_res = worker.source_import(fetch1_acc.body.operation_id)
    assert fetch1_res["state"] == "registered", fetch1_res

    # 第二轮源仓库提交与 git_fetch，验证多轮 fetch 不崩溃
    (repo / "README.md").write_text(
        "# PulseBoard\n\nGo API + Node Web + Redis + PostgreSQL.\n\nReady for Phase 1.\n",
        encoding="utf-8", newline="\n",
    )
    _git(repo, "add", "README.md")
    _git(repo, "commit", "--quiet", "-m", "docs: update readme for second fetch")
    commit_after_second_fetch = _git(repo, "rev-parse", "HEAD")

    fetch2_req = FetchGitSourceRequest(
        expected_project_revision=_project_revision(hub.api.normal, PROJECT_ID),
        git_ref="main",
    )
    fetch2_acc = sources.fetch_git_repository(
        hub.actor, PROJECT_ID, repository_id, fetch2_req, idempotency_key="intake-fetch-2",
    )
    assert fetch2_acc.status_code == 202, fetch2_acc.body.code
    fetch2_op_id = fetch2_acc.body.operation_id
    with _patch_local_git_fetch(repo):
        fetch2_res = worker.source_import(fetch2_op_id)
    assert fetch2_res["state"] == "registered", fetch2_res

    imports_list = sources.list_imports(hub.actor, PROJECT_ID)
    assert len(imports_list.items) == 3, len(imports_list.items)
    latest_reg = sources.latest_registered(hub.actor, PROJECT_ID)
    assert latest_reg is not None and latest_reg.source_ref.revision == commit_after_second_fetch

    with patch.object(_ENG_REGISTRY_MOD, "EngineeringRegistry", return_value=registry):
        req_after = read_deployment_requirements(
            hub.api.control, registry.registration, hub.actor, PROJECT_ID, latest_reg.source_revision_id,
            DeploymentRequirementsRequest(),
        )
    assert req_after.descriptor_status == "valid", (req_after.descriptor_status, req_after.issues)
    assert req_after.suggested_descriptor is None
    assert {initial_commit, commit_after_descriptor, commit_after_second_fetch}.issubset(
        set(req_after.registered_commits),
    )

    elapsed = time.perf_counter() - t0
    return {
        "elapsed_s": round(elapsed, 2),
        "initial_commit": initial_commit[:12],
        "latest_commit": commit_after_second_fetch[:12],
        "detected_services": sorted(suggested["services"]),
        "detected_manifests": manifest_ecos,
        "analysis_tool_calls": len(analysis_calls),
        "total_imports_and_fetches": len(imports_list.items),
        "latest_source_ref": latest_reg.source_ref,
        "descriptor": parsed_ai_descriptor,
    }


def _stage2_create_task_and_check_globs(hub, registry: _IntakeRegistry, source_ref) -> dict:
    t0 = time.perf_counter()
    # 先切换项目默认模型为 Anthropic Messages 免密配置（供 Stage 4 开发 Run 使用）
    model_apps = ModelConfigApplication(hub.api.normal, hub.api.control)
    anthropic_cfg = UpsertModelConfigRequest(
        config_id="intake-anthropic",
        display_name="Intake Anthropic 免密离线模型",
        auth_mode="none",
        api_protocol="anthropic_messages",
        base_url="https://offline-anthropic.invalid/v1",
        default_model_name="claude-intake-offline",
        set_as_default=True,
        models=({"model_id": "claude-intake-offline", "pricing": {"basis": "free"}},),
    )
    st, saved = model_apps.upsert_config(
        hub.actor, anthropic_cfg, project_id=PROJECT_ID, idempotency_key="cfg-anthropic",
    )
    assert st == 201, saved.code

    revision = _project_revision(hub.api.normal, PROJECT_ID)
    hub.agents.engineering_registration = registry.registration
    body = CreateProjectTask(
        title="PulseBoard 功能升级",
        goal="升级 server/main.go 摘要文案与 web/src/app.mjs 页面标题，保持验收资产受保护",
        budget={"amount": "5", "currency": "USD"},
        expected_project_revision=revision,
        source_ref=source_ref,
        writable_globs=("server/**", "web/**"),
        resource_policy="project-development",
        human_test="disabled",
    )
    with patch.object(_ENG_REGISTRY_MOD, "EngineeringRegistry", return_value=registry):
        created = create_project_task(hub.agents, hub.actor, PROJECT_ID, body, "intake-create-task")

    task_id = created.task.task_id
    with UnitOfWork(hub.api.control) as uow:
        task_row = read_task(uow.connection, task_id)
        declaration = read_declaration(uow.connection, task_row)
        writable_globs, protected_globs = read_writable_policy(uow.connection, PROJECT_ID, declaration)

    assert writable_globs == ("server/**", "web/**"), writable_globs
    assert "acceptance/**" in protected_globs, (
        f"acceptance.protected_paths 未自动并入 protected_globs！实际 protected_globs={protected_globs}"
    )

    elapsed = time.perf_counter() - t0
    return {
        "elapsed_s": round(elapsed, 2),
        "task_id": task_id,
        "input_set_ref": created.input_set_ref,
        "acceptance_assets_ref": declaration.acceptance_assets_ref,
        "writable_globs": list(writable_globs),
        "protected_globs": list(protected_globs),
    }


def _stage3_real_dev_containers_and_sandbox(
    hub,
    worker,
    registry: _IntakeRegistry,
    cleaner: _IntakeDockerCleaner,
    task_id: str,
    input_set_ref,
) -> dict:
    t0 = time.perf_counter()
    # 启动任务首个开发 Run 并触发工作区物化（随后在 Stage 4 继续用同一工作区完成 Agent 开发与提交候选）
    task_view = hub.tasks.query(hub.actor, task_id)
    work_item = task_view.work_items[0]
    code, started_run = hub.agents.start(
        hub.actor, task_id,
        StartTaskAgentRequest(**guard(task_view), work_item_id=work_item.work_item_id),
        idempotency_key="intake-start-dev-run",
    )
    assert code == 202, started_run.code

    # 首次 advance_session 自动触发工作区物化（无需请求 LLM）
    dev_agent_app = runtime_app_module.AgentRuntimeApplication(
        hub.worker.normal, hub.client,
        control_engine=hub.worker.control,
        source_loader=worker.load_source_context,
        handoff_loader=worker.load_handoff_context,
        workspace_reader=worker.read_workspace_code,
        workspace_editor=worker.read_workspace_code,
        stage_workspace_content=worker.stage_mutation_content,
    )
    prep = dev_agent_app.advance_session(started_run.run_id)
    assert prep["state"] == "succeeded" and prep["turn"]["outcome"] == "waiting_condition", prep
    assert prep["turn"]["reason_code"] == "agent_workspace_preparing", prep
    with UnitOfWork(hub.api.control) as uow:
        ws_row = uow.connection.execute(
            select(workspaces).where(
                workspaces.c.task_id == task_id,
                workspaces.c.work_item_id == work_item.work_item_id,
            )
        ).mappings().one()
        workspace_id = ws_row["workspace_id"]
        pending = pending_workspace_operations(uow.connection, task_id)
        mat_op_id = next(
            (item.operation_ref.object_id for item in pending if item.operation_ref.object_id.startswith("workspace-materialize-")),
            None,
        )
    assert mat_op_id is not None, pending
    mat_res = worker.workspace_operation(mat_op_id)
    assert mat_res["state"] == "registered", mat_res

    with UnitOfWork(hub.api.control) as uow:
        resumed_run_id = uow.connection.scalar(
            select(agent_runs.c.run_id)
            .where(agent_runs.c.session_id == started_run.session_id, agent_runs.c.state == "queued")
            .order_by(agent_runs.c.created_at.desc())
            .limit(1)
        )
    assert resumed_run_id is not None and resumed_run_id != started_run.run_id, resumed_run_id

    spec = hub.spaces.read_spec(hub.actor, workspace_id)
    with closing(WorkspaceFileService(registry.storage.workspace_root, None, lambda _: spec)) as files:
        ws_status = files.status(spec.materialization_operation_id)
    binding = ws_status.binding
    manifest_digest = ws_status.current_manifest_digest

    # 组装真实 WorkspaceDevelopmentApplication + WorkspaceDevelopmentController（真实 Docker 容器与网络）
    dev_group = _IntakeBoundGroup(registry.storage_ref, label="dev")
    controller = _DEV_LIFECYCLE_MOD.WorkspaceDevelopmentController(registry, lambda op_id: dev_app.read_operation(op_id).intent)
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
    try:
        with (
            dev_group.context(),
            patch.object(_DEV_RUNTIME_MOD.DevelopmentStorage, "pin_ref", side_effect=_fake_pin),
            patch.object(_DEV_RUNTIME_MOD.DevelopmentStorage, "pin_admission", side_effect=_fake_pin),
        ):
            # 3a. 受理并启动多服务开发环境
            prep_req = PrepareWorkspaceDevelopmentRequest(
                **guard(hub.tasks.query(hub.actor, task_id)),
                input_set_ref=input_set_ref,
                expected_workspace_revision=binding.workspace_revision,
                expected_write_generation=binding.write_generation,
            )
            prep_http = dev_app.prepare(hub.actor, workspace_id, prep_req, "intake-dev-prepare")
            assert prep_http.status_code == 202, prep_http.body
            env_id = prep_http.body.environment_id
            prepare_op_id = prep_http.body.operation_id
            cleaner.dev_env_ids.add(env_id)

            prepare_intent = dev_app.read_operation(prepare_op_id).intent
            prepare_obs = controller.apply(prepare_intent)
            assert prepare_obs is not None and prepare_obs.state == "ready", prepare_obs
            assert prepare_obs.profile_revision == "compose-dev-r1", prepare_obs.profile_revision
            assert set(prepare_obs.services) == {"server", "web", "cache", "db"}, prepare_obs.services
            registered_obs = dev_worker_app.register_observation(prepare_op_id)
            assert registered_obs.state == "ready"

            containers = controller.service_containers(binding, env_id)
            assert set(containers) == {"server", "web", "cache", "db"}, containers
            assert all(info["running"] for info in containers.values()), containers
            assert containers["server"]["mount_workspace"] is True
            assert containers["web"]["mount_workspace"] is True
            assert containers["cache"]["mount_workspace"] is False
            assert containers["db"]["mount_workspace"] is False
            for info in containers.values():
                cleaner.containers.add(info["container_id"])
                if info.get("network_id"):
                    cleaner.networks.add(info["network_id"])

            common_guard = dict(
                workspace_id=workspace_id,
                environment_id=env_id,
                expected_workspace_revision=binding.workspace_revision,
                expected_write_generation=binding.write_generation,
                expected_manifest_digest=manifest_digest,
            )

            # 3b. 在 server 容器真实运行 go test ./... 与 go vet ./...
            go_test_res = _SANDBOX_MOD.run_workspace_sandbox_tool(
                controller, spec, "workspace.run_test",
                WorkspaceRunTest(**common_guard, suite_id="go-unit"),
            )
            assert go_test_res["status"] == "passed" and go_test_res["service"] == "server", go_test_res
            assert "TestBuildSummary" in go_test_res["stdout"] and "PASS" in go_test_res["stdout"], go_test_res

            go_lint_res = _SANDBOX_MOD.run_workspace_sandbox_tool(
                controller, spec, "workspace.run_lint",
                WorkspaceRunLint(**common_guard, target_id="go-vet"),
            )
            assert go_lint_res["status"] == "passed" and go_lint_res["service"] == "server", go_lint_res

            # 3c. 在 web 容器真实运行 node test.mjs 与 node lint.mjs
            web_test_res = _SANDBOX_MOD.run_workspace_sandbox_tool(
                controller, spec, "workspace.run_test",
                WorkspaceRunTest(**common_guard, suite_id="web-unit"),
            )
            assert web_test_res["status"] == "passed" and web_test_res["service"] == "web", web_test_res
            assert "web unit tests passed" in web_test_res["stdout"], web_test_res

            web_lint_res = _SANDBOX_MOD.run_workspace_sandbox_tool(
                controller, spec, "workspace.run_lint",
                WorkspaceRunLint(**common_guard, target_id="web-lint"),
            )
            assert web_lint_res["status"] == "passed" and web_lint_res["service"] == "web", web_lint_res
            assert "web lint passed" in web_lint_res["stdout"], web_lint_res

            # 3d. sandbox.exec：验证 allowed_executables 放行、未声明程序拒绝、黑名单程序拒绝
            gofmt_res = _SANDBOX_MOD.run_workspace_sandbox_tool(
                controller, spec, "sandbox.exec",
                SandboxExec(**common_guard, service="server", working_dir="server", argv=("gofmt", "-l", "main.go")),
            )
            assert gofmt_res["status"] == "passed" and gofmt_res["exit_code"] == 0, gofmt_res

            uname_res = _SANDBOX_MOD.run_workspace_sandbox_tool(
                controller, spec, "sandbox.exec",
                SandboxExec(**common_guard, service="web", working_dir="web", argv=("uname", "-s")),
            )
            assert uname_res["status"] == "passed" and "Linux" in uname_res["stdout"], uname_res

            # 未声明程序（如 awk）应被白名单拒绝
            try:
                _SANDBOX_MOD.run_workspace_sandbox_tool(
                    controller, spec, "sandbox.exec",
                    SandboxExec(**common_guard, service="server", working_dir="server", argv=("awk", "{print}", "go.mod")),
                )
            except _TOOLCHAIN_MOD.ProbeFailure as err:
                assert err.category == "sandbox_exec_executable_not_allowed", err.category
            else:
                raise AssertionError("未声明程序 awk 应当被 sandbox.exec 拒绝")

            # 黑名单程序（如 curl / bash / env）在契约校验层即被拒绝
            for forbidden_argv in (("curl", "--version"), ("bash", "-c", "echo pwn"), ("env",)):
                try:
                    SandboxExec(**common_guard, service="server", working_dir="server", argv=forbidden_argv)
                except ValueError as err:
                    assert "sandbox_exec_executable_not_allowed" in str(err), err
                else:
                    raise AssertionError(f"黑名单程序 {forbidden_argv} 应当被拒绝")

            # 验证 list_for_task 开发环境列表接口能正常恢复该环境
            listed_envs = dev_app.list_for_task(hub.actor, PROJECT_ID, task_id)
            assert any(item.environment_id == env_id and item.state == "ready" for item in listed_envs.items), listed_envs

            # 3e. 销毁开发环境，确保容器/网络彻底释放以便 Stage 4 冻结候选
            env_view = dev_app.query(hub.actor, env_id)
            disp_req = DisposeWorkspaceDevelopmentRequest(
                **guard(hub.tasks.query(hub.actor, task_id)),
                input_set_ref=input_set_ref,
                expected_workspace_revision=binding.workspace_revision,
                expected_write_generation=binding.write_generation,
                expected_environment_revision=env_view.environment_revision,
            )
            disp_http = dev_app.control(hub.actor, env_id, disp_req, "intake-dev-dispose")
            assert disp_http.status_code == 202, disp_http.body
            disp_intent = dev_app.read_operation(disp_http.body.operation_id).intent
            disp_obs = controller.apply(disp_intent)
            assert disp_obs is not None and disp_obs.state == "disposed", disp_obs
            dev_worker_app.register_observation(disp_http.body.operation_id)
    finally:
        try:
            with (
                dev_group.context(),
                patch.object(_DEV_RUNTIME_MOD.DevelopmentStorage, "pin_ref", side_effect=_fake_pin),
                patch.object(_DEV_RUNTIME_MOD.DevelopmentStorage, "pin_admission", side_effect=_fake_pin),
            ):
                controller.close()
        except Exception:
            pass

    elapsed = time.perf_counter() - t0
    return {
        "elapsed_s": round(elapsed, 2),
        "session_id": started_run.session_id,
        "run_id": resumed_run_id,
        "workspace_id": workspace_id,
        "environment_id": env_id,
        "profile_revision": prepare_obs.profile_revision,
        "services": list(prepare_obs.services),
        "go_test_exit": go_test_res["exit_code"],
        "go_lint_exit": go_lint_res["exit_code"],
        "web_test_exit": web_test_res["exit_code"],
        "web_lint_exit": web_lint_res["exit_code"],
        "custom_exec_allowed": ["gofmt", "uname"],
        "denied_undeclared": "awk",
        "denied_blacklisted": ["curl", "bash", "env"],
    }


def _stage4_agent_anthropic_develop_and_freeze(
    hub,
    worker,
    registry: _IntakeRegistry,
    task_id: str,
    session_id: str,
    run_id: str,
    workspace_id: str,
    source_ref,
) -> dict:
    t0 = time.perf_counter()

    # 4a. 验证协调员只读 code.repo_map 直接从基准提交提取 Go func/type 与 JS 符号
    sources = SourceImportApplication(hub.api.normal, hub.api.control)
    latest_reg = sources.latest_registered(hub.actor, PROJECT_ID)
    source_obj = latest_reg.source_record.source
    code_map = worker.read_source_code(
        source_obj, source_ref.revision, "code.repo_map",
        CodeRepoMap(path="", offset=0, max_files=32, max_symbols_per_file=24),
    )
    by_path = {entry["path"]: entry["symbols"] for entry in code_map["files"]}
    go_syms = {(s["kind"], s["name"]) for s in by_path["server/main.go"]}
    assert {("type", "HealthStatus"), ("type", "BoardSummary"), ("func", "BuildSummary"), ("func", "NewMux"), ("func", "main")} <= go_syms, go_syms
    js_syms = {(s["kind"], s["name"]) for s in by_path["web/src/app.mjs"]}
    assert {("const", "APP_TITLE"), ("function", "renderBoardHtml")} <= js_syms, js_syms

    # 4b. 用真实 AgentRuntimeApplication + AnthropicMessagesModel 模拟 transport 跑开发 Run
    dev_agent_app = runtime_app_module.AgentRuntimeApplication(
        hub.worker.normal, hub.client,
        control_engine=hub.worker.control,
        source_loader=worker.load_source_context,
        handoff_loader=worker.load_handoff_context,
        workspace_reader=worker.read_workspace_code,
        workspace_editor=worker.read_workspace_code,
        stage_workspace_content=worker.stage_mutation_content,
    )

    state = {
        "step": 0,
        "requests_checked": 0,
        "repo_map_verified": False,
        "protected_denied_code": None,
        "outside_glob_denied_code": None,
        "pending_ops": [],
        "candidate_op_id": None,
    }

    def _last_tool_result(messages: list[dict]) -> dict | None:
        for msg in reversed(messages):
            if msg.get("role") == "user" and isinstance(msg.get("content"), list):
                for blk in reversed(msg["content"]):
                    if isinstance(blk, dict) and blk.get("type") == "tool_result":
                        try:
                            return json.loads(blk["content"])
                        except Exception:
                            return None
        return None

    def anthropic_reply(request: httpx.Request) -> httpx.Response:
        # 关键断言：anthropic_messages 在 auth_mode="none" 免密模式下绝不发送 x-api-key 头
        header_keys = {k.lower() for k in request.headers}
        assert "x-api-key" not in header_keys, f"免密模式下不应发送 x-api-key 头: {dict(request.headers)}"
        assert "anthropic-version" in header_keys, f"缺少 anthropic-version 头: {dict(request.headers)}"
        assert str(request.url).endswith("/v1/messages"), str(request.url)
        state["requests_checked"] += 1

        payload = json.loads(request.content)
        model = payload["model"]
        last = _last_tool_result(payload["messages"])
        step = state["step"]
        state["step"] += 1

        if step == 0:
            # 1) 调用 workspace_repo_map
            return _anthropic_sse_tool_call(
                model, "call_repo_map", "workspace_repo_map",
                {"workspace_id": workspace_id, "path": "", "offset": 0, "max_files": 32, "max_symbols_per_file": 24},
            )
        if step == 1:
            # 验证 workspace_repo_map 提取出 Go func/type 与 JS 符号
            assert isinstance(last, dict) and "files" in last, last
            ws_map = {item["path"]: item for item in last["files"]}
            ws_go = {(s["kind"], s["name"]) for s in ws_map["server/main.go"]["symbols"]}
            assert {("type", "HealthStatus"), ("type", "BoardSummary"), ("func", "BuildSummary")} <= ws_go, ws_go
            ws_js = {(s["kind"], s["name"]) for s in ws_map["web/src/app.mjs"]["symbols"]}
            assert {("const", "APP_TITLE"), ("function", "renderBoardHtml")} <= ws_js, ws_js
            state["go_digest"] = ws_map["server/main.go"]["digest"]
            state["js_digest"] = ws_map["web/src/app.mjs"]["digest"]
            state["acc_digest"] = ws_map["acceptance/suite.json"]["digest"]
            state["compose_digest"] = ws_map["compose.yaml"]["digest"]
            state["repo_map_verified"] = True
            return _anthropic_sse_tool_call(
                model, "call_status_1", "workspace_status",
                {"workspace_id": workspace_id},
            )
        if step == 2:
            state["binding"] = last["binding"]
            state["manifest"] = last["manifest_digest"]
            # 2) 尝试修改受 acceptance.protected_paths 保护的 acceptance/suite.json -> 应被拒绝
            return _anthropic_sse_tool_call(
                model, "call_deny_protected", "workspace_apply_patch",
                {
                    "workspace_id": workspace_id,
                    "path": "acceptance/suite.json",
                    "expected_workspace_revision": state["binding"]["workspace_revision"],
                    "expected_write_generation": state["binding"]["write_generation"],
                    "expected_manifest_digest": state["manifest"],
                    "expected_file_digest": state["acc_digest"],
                    "old_text": "pulseboard-acceptance",
                    "new_text": "tampered-acceptance",
                },
            )
        if step == 3:
            assert last["status"] == "rejected" and last["code"] == "workspace_path_not_assigned", last
            state["protected_denied_code"] = last["code"]
            # 3) 尝试修改不在 writable_globs 中的 compose.yaml -> 应被拒绝
            return _anthropic_sse_tool_call(
                model, "call_deny_compose", "workspace_apply_patch",
                {
                    "workspace_id": workspace_id,
                    "path": "compose.yaml",
                    "expected_workspace_revision": state["binding"]["workspace_revision"],
                    "expected_write_generation": state["binding"]["write_generation"],
                    "expected_manifest_digest": state["manifest"],
                    "expected_file_digest": state["compose_digest"],
                    "old_text": "name: pulseboard",
                    "new_text": "name: hijacked",
                },
            )
        if step == 4:
            assert last["status"] == "rejected" and last["code"] == "workspace_path_not_assigned", last
            state["outside_glob_denied_code"] = last["code"]
            # 4) 修改允许范围内的 server/main.go
            return _anthropic_sse_tool_call(
                model, "call_patch_go", "workspace_apply_patch",
                {
                    "workspace_id": workspace_id,
                    "path": "server/main.go",
                    "expected_workspace_revision": state["binding"]["workspace_revision"],
                    "expected_write_generation": state["binding"]["write_generation"],
                    "expected_manifest_digest": state["manifest"],
                    "expected_file_digest": state["go_digest"],
                    "old_text": 'Banner:  "PulseBoard Initial",',
                    "new_text": 'Banner:  "PulseBoard Intake Upgraded",',
                },
            )
        if step == 5:
            assert last["status"] == "accepted", last
            state["pending_ops"].append(last["operation_id"])
            return _anthropic_sse_tool_call(
                model, "call_await_go", "await_operation",
                {"operation_id": last["operation_id"]},
            )
        if step == 6:
            return _anthropic_sse_tool_call(
                model, "call_status_2", "workspace_status",
                {"workspace_id": workspace_id},
            )
        if step == 7:
            state["binding"] = last["binding"]
            state["manifest"] = last["manifest_digest"]
            # 5) 修改允许范围内的 web/src/app.mjs
            return _anthropic_sse_tool_call(
                model, "call_patch_js", "workspace_apply_patch",
                {
                    "workspace_id": workspace_id,
                    "path": "web/src/app.mjs",
                    "expected_workspace_revision": state["binding"]["workspace_revision"],
                    "expected_write_generation": state["binding"]["write_generation"],
                    "expected_manifest_digest": state["manifest"],
                    "expected_file_digest": state["js_digest"],
                    "old_text": 'export const APP_TITLE = "PulseBoard Dashboard";',
                    "new_text": 'export const APP_TITLE = "PulseBoard Dashboard v2";',
                },
            )
        if step == 8:
            assert last["status"] == "accepted", last
            state["pending_ops"].append(last["operation_id"])
            return _anthropic_sse_tool_call(
                model, "call_await_js", "await_operation",
                {"operation_id": last["operation_id"]},
            )
        if step == 9:
            return _anthropic_sse_tool_call(
                model, "call_status_3", "workspace_status",
                {"workspace_id": workspace_id},
            )
        if step == 10:
            state["binding"] = last["binding"]
            state["manifest"] = last["manifest_digest"]
            assert {c["path"] for c in last["changes"]} == {"server/main.go", "web/src/app.mjs"}, last["changes"]
            # 6) 冻结不可变候选提交
            return _anthropic_sse_tool_call(
                model, "call_submit_cand", "workspace_submit_candidate",
                {
                    "workspace_id": workspace_id,
                    "expected_workspace_revision": state["binding"]["workspace_revision"],
                    "expected_write_generation": state["binding"]["write_generation"],
                    "expected_manifest_digest": state["manifest"],
                },
            )
        if step == 11:
            assert last["status"] == "accepted", last
            state["candidate_op_id"] = last["operation_id"]
            state["pending_ops"].append(last["operation_id"])
            return _anthropic_sse_tool_call(
                model, "call_await_cand", "await_operation",
                {"operation_id": last["operation_id"]},
            )
        if step == 12:
            # 7) 提交最终 DevelopmentHandoff
            return _anthropic_sse_tool_call(
                model, "call_final", "final_result",
                {
                    "reason": "candidate_ready",
                    "summary": "已完成 server/main.go 与 web/src/app.mjs 升级，受保护文件校验通过，候选已冻结。",
                    "next_action": "执行通用多服务 OCI 容器构建。",
                    "candidate_operation_id": state["candidate_op_id"],
                },
            )
        raise AssertionError(f"unexpected extra model turn step={step}")

    with patch.object(
        runtime_app_module, "run_turn",
        partial(runtime_app_module.run_turn, transport=httpx.MockTransport(anthropic_reply)),
    ):
        current_run_id = run_id
        for _ in range(10):
            turn_res = dev_agent_app.advance_session(current_run_id)
            assert turn_res["state"] == "succeeded", f"开发 Run 异常终止: {turn_res}"
            outcome = turn_res["turn"]["outcome"]
            if outcome == "submitted":
                assert turn_res.get("handoff", {}).get("reason") == "agent_candidate_ready", turn_res
                break
            assert outcome == "waiting_condition", f"开发 Run 意外结果: {turn_res}"
            assert state["pending_ops"], f"Run 进入 waiting_condition 但未记录待执行操作: {turn_res}"
            op_id = state["pending_ops"].pop(0)
            op_res = worker.workspace_operation(op_id)
            assert op_res["state"] == "registered", op_res
            with UnitOfWork(hub.api.control) as uow:
                next_run_id = uow.connection.scalar(
                    select(agent_runs.c.run_id)
                    .where(agent_runs.c.session_id == session_id, agent_runs.c.state == "queued")
                    .order_by(agent_runs.c.created_at.desc())
                    .limit(1)
                )
            assert next_run_id is not None and next_run_id != current_run_id, (current_run_id, next_run_id)
            current_run_id = next_run_id
        else:
            raise AssertionError("开发 Run 超过最大等待轮次仍未完成")

    assert state["repo_map_verified"] is True
    assert state["protected_denied_code"] == "workspace_path_not_assigned"
    assert state["outside_glob_denied_code"] == "workspace_path_not_assigned"
    assert state["candidate_op_id"] is not None
    assert state["requests_checked"] == 13, state["requests_checked"]

    cand_op = hub.spaces.query_operation(hub.actor, workspace_id, state["candidate_op_id"]).registration
    assert cand_op.applicable and cand_op.receipt.snapshot is not None
    snapshot = cand_op.receipt.snapshot

    elapsed = time.perf_counter() - t0
    return {
        "elapsed_s": round(elapsed, 2),
        "anthropic_requests": state["requests_checked"],
        "x_api_key_omitted": True,
        "go_symbols_extracted": sorted(f"{k}:{n}" for k, n in go_syms),
        "js_symbols_extracted": sorted(f"{k}:{n}" for k, n in js_syms),
        "candidate_id": snapshot.candidate_id,
        "candidate_commit": snapshot.candidate_commit[:12],
        "snapshot": snapshot,
    }


def _stage5_universal_4service_oci_build(
    hub,
    worker,
    registry: _IntakeRegistry,
    cleaner: _IntakeDockerCleaner,
    task_id: str,
    input_set_ref,
    acceptance_assets_ref,
    snapshot,
) -> dict:
    t0 = time.perf_counter()
    # 5a. 从冻结候选读取真实字节并调用 prepare_build
    with registry.admit(0) as storage:
        candidate_bytes = _ENG_BUILD_MOD._workspace_candidate_bytes(worker, storage, snapshot)

    assert b"PulseBoard Intake Upgraded" in candidate_bytes["server/main.go"]
    assert b"PulseBoard Dashboard v2" in candidate_bytes["web/src/app.mjs"]
    assert "server/.dockerignore" in candidate_bytes and "web/.dockerignore" in candidate_bytes

    prepared = _ENG_DEF_MOD.prepare_build(
        candidate_bytes,
        acceptance_assets_ref,
        platform="linux/amd64",
        network_mode="online_cached",
    )
    assert prepared.definition.output_roles == ("server", "web", "cache", "db"), prepared.definition.output_roles
    svc_by_role = {svc.role: svc for svc in prepared.services}
    assert svc_by_role["server"].kind == "build"
    assert svc_by_role["server"].build_spec.target == "runtime"
    assert svc_by_role["server"].build_spec.args == {"APP_VERSION": "1.0.0"}
    assert svc_by_role["web"].kind == "build"
    assert svc_by_role["cache"].kind == "image" and svc_by_role["cache"].image_ref == REDIS_IMAGE
    assert svc_by_role["db"].kind == "image" and svc_by_role["db"].image_ref == POSTGRES_IMAGE

    # 5b. 通过真实 BuildApplication.request 受理构建意图，获得正式 BuildRunRecord
    builds_app = BuildApplication(hub.api.normal, hub.api.control)
    build_req = RequestBuildRequest(
        source_kind="candidate",
        task_id=task_id,
        **guard(hub.tasks.query(hub.actor, task_id)),
        candidate_id=snapshot.candidate_id,
        input_set_ref=input_set_ref,
        definition=prepared.definition,
    )
    accepted = builds_app.request(hub.actor, PROJECT_ID, build_req, idempotency_key="intake-build-all-4")
    assert accepted.status_code == 202, accepted.body
    build_op_id = accepted.body.operation_id
    with UnitOfWork(hub.api.control) as uow:
        _, build_record = read_build_intent(uow.connection, build_op_id)

    # 5c. 用真实 ControlledBuildRunner 执行全部 4 服务构建/导出 -> ArtifactStore -> load_oci_archive -> verify_build_artifacts
    build_group = _IntakeBoundGroup(registry.storage_ref, label="bld")
    with registry.pin() as storage, build_group.context():
        with closing(_BUILD_RUNNER_MOD.ControlledBuildRunner(storage, build_record, storage.observe)) as runner:
            runner._open(create=True)
            # 写入符合契约的 BuildAttemptIntent（供 read_build_result 核对原构建意图）
            attempt_intent = _BUILD_ATTEMPT_MOD.BuildAttemptIntent(
                record=build_record,
                resource=_BUILD_ATTEMPT_MOD.BuildAttemptResource(
                    identity=AllocationIdentity(
                        reservation_id="res-" + build_record.command_id,
                        operation_id=build_record.operation_id,
                        resource_group_id="grp-" + build_record.command_id,
                        resource_group_digest="sha256:" + "a" * 64,
                        host_resource_pool_id="pool-intake",
                        executor_instance_id="runner-intake",
                        hub_incarnation="inc-intake",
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
            assert result_json["failure"] is None, result_json
            for role, loaded_info in result_json["loaded"].items():
                cleaner.track_loaded_digest(loaded_info["actual_image_id"])

            # 5d. verify_build_artifacts 核验全部 4 服务归档内容、Docker 引擎加载状态与 manifest/config 摘要
            verified_artifacts = _BUILD_OBS_MOD.verify_build_artifacts(
                runner.root.fd, result_json, runner.store, prepared.definition,
            )
            assert len(verified_artifacts) == 4
            assert tuple(a.role for a in verified_artifacts) == ("server", "web", "cache", "db")
            artifact_summary = {}
            for art in verified_artifacts:
                stored = runner.store.query(art.storage_id)
                artifact_summary[art.role] = {
                    "storage_id": art.storage_id[:20],
                    "archive_bytes": stored.archive_bytes,
                    "manifest_digest": art.manifest_digest[:24],
                }

    # 5e. 按真实服务名（server / web / cache / db）读取构建日志 read_build_result
    logs_by_role = {}
    for role in ("server", "web", "cache", "db"):
        log_res = _ENG_BUILD_MOD.read_build_result(worker, build_record, log_role=role)
        assert log_res["available"] is True and log_res["failure"] is None, (role, log_res)
        assert log_res["log"]["role"] == role and log_res["log"]["available"] is True, (role, log_res)
        assert len(log_res["log"]["text"]) > 0, (role, log_res)
        logs_by_role[role] = log_res["log"]["total_bytes"]

    # 确认按不存在服务名读取会被拒绝
    try:
        _ENG_BUILD_MOD.read_build_result(worker, build_record, log_role="nonexistent")
    except Exception as err:
        assert "build_log_role_not_found" in str(err), err
    else:
        raise AssertionError("不存在的服务名应当返回 build_log_role_not_found")

    elapsed = time.perf_counter() - t0
    return {
        "elapsed_s": round(elapsed, 2),
        "build_operation_id": build_op_id,
        "output_roles": list(prepared.definition.output_roles),
        "artifacts": artifact_summary,
        "log_bytes_by_role": logs_by_role,
        "candidate_bytes": candidate_bytes,
        "prepared": prepared,
    }


def _stage6_parallel_multi_project_builds(
    base_dir: Path,
    cleaner: _IntakeDockerCleaner,
    candidate_bytes: dict[str, bytes],
) -> dict:
    t0 = time.perf_counter()
    parallel_root = base_dir / "parallel-builds"
    parallel_root.mkdir(mode=0o700, exist_ok=True)
    store_a_dir = parallel_root / "store-proj-alpha"
    store_b_dir = parallel_root / "store-proj-beta"
    store_a_dir.mkdir(mode=0o700, exist_ok=True)
    store_b_dir.mkdir(mode=0o700, exist_ok=True)
    store_a = ArtifactStore(store_a_dir)
    store_b = ArtifactStore(store_b_dir)

    # 构造两个独立项目的真实构建上下文（不同源码/版本，确保产出独立 OCI 归档且需真实编译）
    files_alpha = {
        k: v for k, v in candidate_bytes.items()
        if k.startswith("server/")
    }
    files_alpha["server/main.go"] = files_alpha["server/main.go"].replace(
        b"PulseBoard Intake Upgraded", b"Parallel Project Alpha",
    )
    files_beta = {
        k: v for k, v in candidate_bytes.items()
        if k.startswith("web/")
    }
    files_beta["web/src/app.mjs"] = files_beta["web/src/app.mjs"].replace(
        b"PulseBoard Dashboard v2", b"Parallel Project Beta",
    )

    spec_alpha = SimpleNamespace(
        context="server", dockerfile="Dockerfile", target="runtime",
        args={"APP_VERSION": "2.0.0-alpha"},
    )
    spec_beta = SimpleNamespace(
        context="web", dockerfile="Dockerfile", target=None,
        args={},
    )

    barrier = threading.Barrier(2)

    def run_one(project_tag: str, role: str, files: dict[str, bytes], spec, store: ArtifactStore):
        work_dir = parallel_root / f"work-{project_tag}"
        work_dir.mkdir(mode=0o700, exist_ok=True)
        client = _TOOLCHAIN_MOD.DockerClient.create(work_dir / "client", endpoint="/var/run/docker.sock")
        op_id = f"intake-parallel-{project_tag}-{token_hex(6)}"
        barrier.wait(timeout=15)
        start_ts = time.perf_counter()
        report = _BUILDKIT_MOD.build_service_image(
            client,
            op_id,
            role,
            work_dir / "attempt",
            context_files=files,
            build_spec=spec,
            compose_dir=PurePosixPath("."),
            platform="linux/amd64",
            network_mode="online_cached",
            content_store=store,
            gate=lambda: None,
            stop_check=lambda: False,
        )
        end_ts = time.perf_counter()
        assert report["all_required_verified"] is True, (project_tag, report)
        receipt = store.query(report["artifact"]["storage_id"])
        with store.open_archive(receipt.storage_id) as stream:
            inspected = inspect_oci_archive(
                stream, ArtifactLimits(max_archive_bytes=MAX_ARCHIVE_BYTES), expected_platform="linux/amd64",
            )
        assert inspected.archive_digest == receipt.archive_digest
        loaded = _OCI_IO_MOD.load_oci_archive(store, receipt)
        cleaner.track_loaded_digest(loaded["actual_image_id"])
        return {
            "project": project_tag,
            "role": role,
            "start_ts": start_ts,
            "end_ts": end_ts,
            "duration_s": round(end_ts - start_ts, 2),
            "storage_id": receipt.storage_id[:20],
            "archive_bytes": receipt.archive_bytes,
            "manifest_digest": receipt.manifest.digest[:24],
        }

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            fut_a = pool.submit(run_one, "alpha", "server", files_alpha, spec_alpha, store_a)
            fut_b = pool.submit(run_one, "beta", "web", files_beta, spec_beta, store_b)
            res_a = fut_a.result()
            res_b = fut_b.result()
    finally:
        store_a.close()
        store_b.close()

    # 断言两路真实构建的时间区间有并发重叠（证明无全局锁串行互斥阻塞）
    overlap_s = min(res_a["end_ts"], res_b["end_ts"]) - max(res_a["start_ts"], res_b["start_ts"])
    assert overlap_s > 0, f"两路并行构建未观测到并发重叠: alpha={res_a}, beta={res_b}"
    assert res_a["manifest_digest"] != res_b["manifest_digest"]

    elapsed = time.perf_counter() - t0
    return {
        "elapsed_s": round(elapsed, 2),
        "overlap_s": round(overlap_s, 2),
        "alpha": {k: v for k, v in res_a.items() if not k.endswith("_ts")},
        "beta": {k: v for k, v in res_b.items() if not k.endswith("_ts")},
    }


def main() -> None:
    total_t0 = time.perf_counter()
    cleaner = _IntakeDockerCleaner()
    report: dict[str, object] = {}

    try:
        with isolated_hub() as (fixture, session), services(fixture, session) as hub:
            registry = _IntakeRegistry(fixture.runtime_dir)
            repo = fixture.runtime_dir / "pulseboard-origin"
            repo.mkdir(mode=0o700)

            queue_mod = importlib.import_module("modules.workflow.engineering_enqueuers")
            ws_queue = queue_mod.engineering_enqueuer(hub.client, "workspace")
            hub.spaces = WorkspaceApplication(
                hub.api.normal, hub.api.control,
                enqueue_operation=ws_queue,
                runtime_scope_for=workspace_runtime_scope_id,
            )
            worker = _ENG_RUNTIME_MOD.EngineeringRuntime(
                hub.worker.normal, hub.worker.control, registry, client=hub.client,
            )
            try:
                print("[Phase 1 / Stage 1] 导入无配置多服务仓库 + 自动探测 + AI 分析 + 多轮 git_fetch ...", flush=True)
                s1 = _stage1_import_detect_analyze_fetch(hub, worker, registry, repo)
                report["stage_1"] = {k: v for k, v in s1.items() if k not in {"latest_source_ref", "descriptor"}}
                print("  -> PASS", json.dumps(report["stage_1"], ensure_ascii=False), flush=True)

                print("[Phase 1 / Stage 2] 创建开发任务并核对 writable_globs 与 acceptance.protected_paths ...", flush=True)
                s2 = _stage2_create_task_and_check_globs(hub, registry, s1["latest_source_ref"])
                report["stage_2"] = {k: v for k, v in s2.items() if k not in {"input_set_ref", "acceptance_assets_ref"}}
                print("  -> PASS", json.dumps(report["stage_2"], ensure_ascii=False), flush=True)

                print("[Phase 1 / Stage 3] 启动真实四服务开发容器 + 多容器单测/Lint/自定义沙箱命令 ...", flush=True)
                s3 = _stage3_real_dev_containers_and_sandbox(
                    hub, worker, registry, cleaner, s2["task_id"], s2["input_set_ref"],
                )
                report["stage_3"] = s3
                print("  -> PASS", json.dumps(report["stage_3"], ensure_ascii=False), flush=True)

                print("[Phase 1 / Stage 4] AnthropicMessagesModel 免密开发 Run + repo_map + 权限拦截 + 候选冻结 ...", flush=True)
                s4 = _stage4_agent_anthropic_develop_and_freeze(
                    hub, worker, registry, s2["task_id"], s3["session_id"], s3["run_id"], s3["workspace_id"], s1["latest_source_ref"],
                )
                report["stage_4"] = {k: v for k, v in s4.items() if k != "snapshot"}
                print("  -> PASS", json.dumps(report["stage_4"], ensure_ascii=False), flush=True)

                print("[Phase 1 / Stage 5] 通用构建引擎构建 4 服务 OCI 归档 + Docker 加载核验 + 服务日志读取 ...", flush=True)
                s5 = _stage5_universal_4service_oci_build(
                    hub, worker, registry, cleaner,
                    s2["task_id"], s2["input_set_ref"], s2["acceptance_assets_ref"], s4["snapshot"],
                )
                report["stage_5"] = {k: v for k, v in s5.items() if k not in {"candidate_bytes", "prepared"}}
                print("  -> PASS", json.dumps(report["stage_5"], ensure_ascii=False), flush=True)

                print("[Phase 1 / Stage 6] 多项目并行 Buildx 构建验证（无全局锁互斥） ...", flush=True)
                s6 = _stage6_parallel_multi_project_builds(fixture.runtime_dir, cleaner, s5["candidate_bytes"])
                report["stage_6"] = s6
                print("  -> PASS", json.dumps(report["stage_6"], ensure_ascii=False), flush=True)
            finally:
                worker.close()
                registry.close()
                for root_dir in (registry.data_root, fixture.runtime_dir / "parallel-builds"):
                    if root_dir.exists():
                        for path in [root_dir, *sorted(root_dir.rglob("*"), reverse=True)]:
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

    print("\n=== Phase 1 端到端通用性验收全部通过 ===")
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
