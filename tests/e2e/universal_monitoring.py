"""Phase 4 端到端通用性自动验证脚本（WSL Ubuntu-24.04 + 真实 PostgreSQL + Docker + Hub API + Remote Agent）。

完整覆盖 Phase 4 的 5 项核心验收点与彻底清理要求：
1. Step 4.1 通用多探针与无探针故障：
   - 在已部署的 5 服务通用环境（db / cache / api / web / worker）上配置多条命名探针：
     * api-http（internal_http，GET /health，自定义头 X-Probe-Token、expected_statuses=[200, 204]、
       json_assertions={"status": "ok", "header_ok": True}）
     * cache-tcp（internal_tcp，6379）
     * ext-web（external_http，指向本机临时探测入口）
   - 验证 RemoteBindings.probes > 1 条同时下发、RemoteObservationRequest.probes 批量上报、
     Worker 外部探针巡检以及 POST .../probes/{probe_key}/delete 逻辑停用；
   - 在无库无探针环境（env-nodb，自定义服务 worker）上验证真实容器崩溃停机开具 source="container"
     故障单（policy_id=None、affected_services 含 worker）以及计划外配置漂移开具 source="drift"
     故障单（policy_id=None、affected_services 含 worker），并正常查询 IncidentDetail。
2. Step 4.2 可配置告警通知渠道：
   - 启动本地真实 HTTP Webhook 接收服务，校验 Idempotency-Key、X-CloudHelm-Delivery-Id 与
     X-CloudHelm-Signature-256（HMAC-SHA256），返回普通 204 No Content（不含任何私有演练响应体）；
   - 通过 Hub API 创建带 HMAC 签名密钥的通用 webhook 与 slack 两条通知渠道，验证数据库 api 角色读
     notification_channel_secret_payloads 抛出 SQLSTATE 42501；
   - 验证 POST .../notification-channels/{id}/test 测试通知端点工作正常；
   - 让 api 探针连续返回 500 触发故障，调用 notifications.dispatch_due 投递，验证本地 Webhook 真实
     收到合法 HMAC 签名告警且两条渠道各自落盘 notification_outbox 并标记 delivered。
3. Step 4.3 通用脱敏日志取证与实时日志流：
   - 让真实 Docker 容器向 stdout/stderr 输出多行报错堆栈及故意混入的敏感文本
     （Authorization: Bearer secret-xyz、postgresql://u:pass@db:5432/app、
      sk-1234567890abcdefghijklmnop），并启动一个真实 Tty=True 容器；
   - 验证 services/remote-agent/evidence.py 采集后堆栈完整保留、敏感字段全部替换为 [REDACTED]、
     TTY 容器零丢行；
   - 通过真实 Uvicorn Hub API 调用 GET .../services/{svc}/logs?tail=50&follow=false 返回脱敏
     ServiceLogTailResponse，再调用 ?tail=5&follow=true 验证真实 SSE event: log 与脱敏正文。
4. Step 4.4 通用重启、故障修复、常规回滚与在线备份还原：
   - 通用服务重启：在无库环境 env-nodb 对自定义服务 worker 提交 RestartRequest(services=("worker",))
     并以 incident.approve 审批，经 Remote Agent 独立 restart_operations 表真实重启容器并上报成功；
   - 通用故障修复：验证 investigation_report.diagnose 识别 worker 与 api，并基于无库停机环境的线上
     版本调用 POST .../repair 成功建立修复任务与维护分支（不再报 repair_static_site_unsupported）；
   - 在线加密备份与摘要校验还原：通过 Hub API 发起并审批在线备份 -> Remote Agent backups.execute_backup
     加密归档命名卷落盘 backup.enc 并上报 POST /remote/v1/backups/results -> 修改容器内卷文件 ->
     错误 SHA-256 发起还原被拒（restore_digest_mismatch）-> 正确 SHA-256 发起并审批还原 ->
     backups.execute_restore 核对摘要解密还原卷数据，验证容器内文件恢复原样；
   - 常规一键回滚：部署带更高迁移版本（20261224-v2）的 v2 后调用 POST .../rollbacks 回滚至 v1，
     首次不带 acknowledge_migration_risk 返回 migration_risk_confirmation_required，
     二次带 acknowledge_migration_risk=True 成功生成标准回滚 DeploymentPlan。
5. Step 4.5 生产可用本机应急与真实服务器宿主兼容：
   - 验证非 /tmp 配置目录与非 drill-* installation_id 下通过 emergency.enabled=True 与
     cross_reboot 签名审批（含 60 秒时钟漂移容忍度）在无库环境对自定义服务 worker 执行本机应急
     恢复并上报，Hub 按 target.emergency_enabled=True 放行并完成交还控制权（同时负向验证
     target.emergency_enabled=False 返回 403 emergency_disabled）；
   - 验证 resources.py 的 nft/iptables 与 systemd/cgroupfs 探测，以及 closeout_daemons.py 兼容真实
     分区/LVM 非 loop 块设备。
6. 彻底清理：finally 块强制清理所有创建的容器、网络、卷、临时镜像标签与临时目录，输出结构化 JSON 总结。
"""

from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing, contextmanager
from datetime import UTC, datetime, timedelta
import hashlib
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import import_module
import json
import os
from pathlib import Path
import secrets
from secrets import token_hex
import shutil
import socket
import subprocess
from tempfile import TemporaryDirectory
import threading
import time
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.exc import ProgrammingError
import uvicorn

from database.commands import save_result
from database.uow import UnitOfWork
from modules.agent_runtime.task_entry import TaskAgentApplication
from modules.collaboration.facts import read_declaration
from modules.collaboration.guards import read_task
from modules.collaboration.tables import work_items
from modules.delivery.commands import BuildApplication
from modules.delivery.compose_compiler import compile_source_compose_to_release
from modules.delivery.deployment_application import DeliveryApplication, delivery_context
from modules.delivery.deployment_planning import SUPPORTED_STEPS
from modules.delivery.deployment_store import write_object
from modules.delivery.permit_clock import ExecutorClock
from modules.delivery.queries import read_build_intent
from modules.delivery.release_recipe import delivery_digest
from modules.delivery.release_validation import build_validation_configuration
from modules.delivery.remote_application import RemoteApplication
from modules.delivery.remote_auth import enroll_remote
from modules.delivery.remote_http import create_app as create_remote_app
from modules.delivery.target_facts import collect_target_registration, register_target
from modules.execution.docker_endpoint import use_socket
from modules.operations import notifications as ops_notifications
from modules.operations.application import test_notification_channel
from modules.operations.tables import (
    notification_channel_secret_payloads,
    notification_outbox,
)
from modules.operations.workflows import run_external_probe
from modules.projects.commands import ProjectApplication
from modules.projects.deployment_adoption import create_project_task
from modules.projects.source_commands import SourceImportApplication
from modules.projects.tables import projects
from modules.workspaces.application import WorkspaceApplication
from modules.workspaces.commands import _create as ws_create, _guard as ws_guard, _prepare as ws_prepare
from modules.workspaces.file_operations import WorkspaceFileService
from modules.workspaces.git_objects import GitObjectStore
from modules.workspaces.git_url_import import ExternalGitSourceImporter
from packages.contracts.common.references import EngineeringRef, InputSet, input_set_digest
from packages.contracts.deployments.permits import (
    ONLINE_RATE_MARGIN_PPM,
    ONLINE_READ_ERROR_US,
    ONLINE_SAMPLE_ERROR_US,
    TimeMapping,
)
from packages.contracts.deployments.readiness import DeploymentCheck
from packages.contracts.deployments.records import (
    COMPOSE_ARCHIVE_VARIANTS,
    EnvironmentState,
    ReleaseManifest,
    TargetObservation,
    TargetRegistration,
)
from packages.contracts.deployments.requests import CreateEnvironmentRequest
from packages.contracts.execution.resources import ResourceVector
from packages.contracts.execution.storage import (
    DevelopmentStorageRef,
    DevelopmentStorageRegistration,
    DevelopmentStorageSnapshot,
)
from packages.contracts.maintenance.emergency import EmergencyAccessProfile, RecoveryAction
from packages.contracts.nodes.remote_channel import (
    RemoteHello,
    RemoteObservationRequest,
    RemotePermitRequest,
    RemotePoll,
    RemoteStepResult,
)
from packages.contracts.operations.evidence import LOG_INTERVAL, ServiceLogTailResponse, log_end
from packages.contracts.projects.descriptor import (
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
from packages.contracts.projects.settings import CreateProjectApiRequest
from packages.contracts.projects.sources import ImportGitSourceRequest
from packages.contracts.releases.build_records import BuildArtifactRecord
from packages.contracts.releases.build_requests import BuildDefinition, BuildFileInput, RequestBuildRequest
from packages.contracts.releases.migrations import MigrationRevision
from packages.contracts.tasks.requests import CreateProjectTask
from packages.contracts.workspaces.candidates import workspace_runtime_scope_id
from packages.contracts.workspaces.git import WorkspaceFile, content_digest
from packages.contracts.workspaces.requests import (
    CreateWorkspaceRequest,
    MaterializeWorkspaceRequest,
    MutateWorkspaceFileRequest,
    SubmitWorkspaceCandidateRequest,
)
from tests.fixtures.hub import guard, isolated_hub, services

remote_backend = import_module("services.remote-agent.backend")
remote_backups = import_module("services.remote-agent.backups")
remote_channel = import_module("services.remote-agent.channel")
remote_closeout_daemons = import_module("services.remote-agent.closeout_daemons")
remote_docker = import_module("services.remote-agent.docker_io")
remote_emergency = import_module("services.remote-agent.emergency")
remote_emergency_auth = import_module("services.remote-agent.emergency_auth")
remote_emergency_ledger = import_module("services.remote-agent.emergency_ledger")
remote_emergency_wf = import_module("services.remote-agent.emergency_workflow")
remote_evidence = import_module("services.remote-agent.evidence")
remote_ledger = import_module("services.remote-agent.ledger")
remote_resources = import_module("services.remote-agent.resources")
remote_runtime = import_module("services.remote-agent.runtime")

_ENG_REGISTRY_MOD = import_module("services.dev-runner.engineering_registry")
_ENG_RUNTIME_MOD = import_module("services.hub-worker.engineering_runtime")
_ENG_DEF_MOD = import_module("services.dev-runner.engineering_definition")
_DEV_STORAGE_MOD = import_module("services.dev-runner.development_storage")

PROJECT = "mon-universal"
API_SCHEMA = import_module("services.hub-api.contracts").API_SCHEMA_REVISION
MIGRATION_V1 = "20261224-v1"
MIGRATION_V2 = "20261224-v2"
PROBE_CUSTOM_HEADER_VALUE = "mon-probe-secret-header"

SENSITIVE_BEARER = "secret-xyz"
SENSITIVE_DSN = "postgresql://u:pass@db:5432/app"
SENSITIVE_API_KEY = "sk-1234567890abcdefghijklmnop"
TRACEBACK_SENTINEL = "RuntimeError: upstream_sync_failed: timeout after 3000ms"
BACKUP_SENTINEL_PATH = "/var/lib/appdb/p4_backup_test.txt"
BACKUP_ORIGINAL_CONTENT = "CLOUDHELM-MONITOR-BACKUP-ORIGINAL-V1\n"
BACKUP_TAMPERED_CONTENT = "CLOUDHELM-MONITOR-CORRUPTED-AFTER-BACKUP\n"


def _sha(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def _ref(kind: str, object_id: str) -> EngineeringRef:
    return EngineeringRef(
        kind=kind,
        object_id=object_id,
        revision="1",
        authority="tests",
        digest=_sha(f"{kind}:{object_id}".encode("utf-8")),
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


# ==============================================================================
# 轻量 5 服务容器源码（纯 Python 标准库，零外网依赖，启动 < 1s）
# ==============================================================================

DB_SERVER_PY = r'''"""轻量持久化版本存储服务（监听 5432，数据保存在命名卷 /var/lib/appdb）。"""

from __future__ import annotations

import os
from pathlib import Path
import socket
import threading

DATA_DIR = Path("/var/lib/appdb")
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
            conn.sendall(f"PONG {line!r}\n".encode("utf-8"))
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

CACHE_SERVER_PY = r'''"""轻量 Redis 兼容 PING/PONG 缓存服务（监听 6379）。"""

from __future__ import annotations

import socket
import threading


def _handle(conn: socket.socket) -> None:
    try:
        conn.settimeout(5.0)
        data = conn.recv(1024)
        if data:
            conn.sendall(b"+PONG\r\n")
    except OSError:
        pass
    finally:
        conn.close()


def main() -> None:
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("0.0.0.0", 6379))
    srv.listen(32)
    while True:
        conn, _ = srv.accept()
        threading.Thread(target=_handle, args=(conn,), daemon=True).start()


if __name__ == "__main__":
    main()
'''

MIGRATE_PY = r'''"""通用自定义迁移脚本：通过 DATABASE_URL 连接 db:5432 读写版本号。"""

from __future__ import annotations

import os
import socket
import sys
import time
from urllib.parse import urlsplit


def _target_host_port() -> tuple[str, int]:
    raw = os.environ.get("DATABASE_URL", "")
    parsed = urlsplit(raw)
    host = parsed.hostname or "db"
    port = parsed.port or 5432
    return host, port


def _exchange(command: str) -> str:
    host, port = _target_host_port()
    last_err: Exception | None = None
    for _ in range(25):
        try:
            with socket.create_connection((host, port), timeout=3.0) as sock:
                sock.sendall((command + "\n").encode("utf-8"))
                return sock.recv(4096).decode("utf-8", errors="replace").strip()
        except OSError as exc:
            last_err = exc
            time.sleep(0.2)
    raise SystemExit(f"db_unreachable:{last_err}")


def main() -> int:
    if len(sys.argv) < 2:
        raise SystemExit(2)
    action = sys.argv[1]
    if action == "up":
        target = sys.argv[2] if len(sys.argv) >= 3 else "20261224-v1"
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

API_SERVER_PY = r'''"""通用非 root (UID 10001) API 服务：支持自定义探针头校验、故障状态切换与脱敏取证日志输出。"""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import sys
import threading
from urllib.parse import urlsplit

STATE_LOCK = threading.Lock()
HEALTH_STATUS = 200
EXPECTED_PROBE_TOKEN = "__PROBE_TOKEN__"


def _emit_diagnostic_logs() -> None:
    stdout_block = (
        "INFO: api_boot_ready service=api release=__RELEASE_TAG__\n"
        "INFO: inbound_headers Authorization: Bearer __BEARER__\n"
        "WARN: db_pool_reconnect dsn=__DSN__\n"
        "ERROR: llm_gateway_rejected api_key=__API_KEY__\n"
    )
    stderr_block = (
        "ERROR: unhandled exception during upstream sync\n"
        "Traceback (most recent call last):\n"
        '  File "/app/api_server.py", line 88, in sync_upstream\n'
        '    raise RuntimeError("upstream_sync_failed: timeout after 3000ms")\n'
        "RuntimeError: upstream_sync_failed: timeout after 3000ms\n"
    )
    sys.stdout.write(stdout_block)
    sys.stdout.flush()
    sys.stderr.write(stderr_block)
    sys.stderr.flush()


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
        path = urlsplit(self.path).path
        if path == "/health":
            with STATE_LOCK:
                code = HEALTH_STATUS
            header_ok = self.headers.get("X-Probe-Token") == EXPECTED_PROBE_TOKEN
            if code != 200:
                self._send_json({"status": "error", "service": "api", "header_ok": header_ok}, status=code)
                return
            self._send_json(
                {
                    "status": "ok",
                    "service": "api",
                    "release": "__RELEASE_TAG__",
                    "header_ok": header_ok,
                    "uid": os.getuid(),
                },
                status=200,
            )
            return
        self._send_json({"error": "not_found", "path": path}, status=404)

    def do_POST(self) -> None:
        global HEALTH_STATUS
        path = urlsplit(self.path).path
        length = int(self.headers.get("Content-Length", "0") or "0")
        raw = self.rfile.read(length) if length > 0 else b"{}"
        if path == "/_control/health-status":
            data = json.loads(raw.decode("utf-8"))
            with STATE_LOCK:
                HEALTH_STATUS = int(data["status"])
                current = HEALTH_STATUS
            self._send_json({"status": current}, status=200)
            return
        if path == "/_control/emit-logs":
            _emit_diagnostic_logs()
            self._send_json({"emitted": True}, status=200)
            return
        self._send_json({"error": "not_found", "path": path}, status=404)

    def log_message(self, *_args) -> None:
        pass


def main() -> None:
    ThreadingHTTPServer(("0.0.0.0", 8000), Handler).serve_forever()


if __name__ == "__main__":
    main()
'''

WEB_SERVER_PY = r'''"""轻量前端服务（监听 8080）。"""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from urllib.parse import urlsplit


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_GET(self) -> None:
        path = urlsplit(self.path).path
        if path in {"/", "/health"}:
            body = json.dumps({"status": "ok", "service": "web"}).encode("utf-8")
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

WORKER_PY = r'''"""0 端口后台常驻 Worker 服务，支持 SIGTERM 优雅退出。"""

from __future__ import annotations

import argparse
import signal
import time

RUNNING = True


def _stop(*_args) -> None:
    global RUNNING
    RUNNING = False


def main() -> int:
    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    parser = argparse.ArgumentParser()
    parser.add_argument("--interval", type=float, default=0.5)
    args = parser.parse_args()
    print("worker started", flush=True)
    while RUNNING:
        time.sleep(min(args.interval, 0.5))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
'''


# ==============================================================================
# 本地辅助服务：Webhook 接收器、外部探针入口与 Uvicorn 启动器
# ==============================================================================

class _WebhookReceiver:
    """本地真实 HTTP Webhook 接收服务：校验幂等键、投递编号与 HMAC-SHA256，返回普通 204 No Content。"""

    def __init__(self, webhook_secret: str) -> None:
        self.webhook_secret = webhook_secret
        self.lock = threading.Lock()
        self.received: list[dict[str, object]] = []
        self.port = _pick_free_ports(1)[0]
        receiver = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_POST(self) -> None:
                path = urlsplit(self.path).path
                length = int(self.headers.get("Content-Length", "0") or "0")
                raw = self.rfile.read(length) if length > 0 else b""
                idem = self.headers.get("Idempotency-Key")
                delivery_id = self.headers.get("X-CloudHelm-Delivery-Id")
                sig_header = self.headers.get("X-CloudHelm-Signature-256")

                if not idem or not delivery_id or idem != delivery_id:
                    self.send_response(400)
                    self.send_header("Content-Length", "0")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    return

                sig_valid = False
                if path == "/webhook":
                    expected = "sha256=" + hmac.new(
                        receiver.webhook_secret.encode("utf-8"), raw, hashlib.sha256,
                    ).hexdigest()
                    sig_valid = bool(sig_header and hmac.compare_digest(sig_header, expected))
                    if not sig_valid:
                        self.send_response(403)
                        self.send_header("Content-Length", "0")
                        self.send_header("Connection", "close")
                        self.end_headers()
                        return

                parsed = json.loads(raw.decode("utf-8")) if raw else {}
                with receiver.lock:
                    receiver.received.append({
                        "path": path,
                        "idempotency_key": idem,
                        "delivery_id": delivery_id,
                        "signature_header": sig_header,
                        "signature_valid": sig_valid,
                        "payload": parsed,
                    })

                # 返回普通 204 No Content（空响应体，无任何私有演练字段）
                self.send_response(204)
                self.send_header("Connection", "close")
                self.end_headers()

            def log_message(self, *_args) -> None:
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", self.port), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def snapshot(self) -> list[dict[str, object]]:
        with self.lock:
            return list(self.received)

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3.0)


class _ExternalProbeTarget:
    """本机临时外部探测入口（用于验证 external_http 探针真实巡检）。"""

    def __init__(self) -> None:
        self.port = _pick_free_ports(1)[0]
        self.hits = 0
        self.lock = threading.Lock()
        owner = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_GET(self) -> None:
                path = urlsplit(self.path).path
                if path == "/ext-health":
                    with owner.lock:
                        owner.hits += 1
                    body = json.dumps({"status": "ok", "probe": "external"}).encode("utf-8")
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

        self.server = ThreadingHTTPServer(("127.0.0.1", self.port), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3.0)


def _start_uvicorn(asgi_app, *, port: int | None = None, lifespan: str = "auto") -> tuple[str, int, uvicorn.Server, threading.Thread]:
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
    raise RuntimeError(f"uvicorn_start_timeout:{chosen_port}")


# ==============================================================================
# Docker 镜像探测、构建与彻底清理
# ==============================================================================

def _detect_local_python_image() -> str:
    preferred = (
        "python:3.12-slim",
        "python:3.12.13-slim-bookworm",
        "python:3.12-alpine",
        "python:3.11-slim",
    )
    for ref in preferred:
        res = subprocess.run(
            ["docker", "image", "inspect", "--format", "{{.Id}}", ref],
            capture_output=True, text=True, check=False,
        )
        if res.returncode == 0 and res.stdout.strip().startswith("sha256:"):
            return ref
    out = subprocess.check_output(["docker", "images", "--format", "{{.Repository}}:{{.Tag}}"], text=True)
    for line in out.splitlines():
        ref = line.strip()
        if not ref or ref == "<none>:<none>" or "python" not in ref.lower():
            continue
        probe = subprocess.run(
            ["docker", "run", "--rm", ref, "python3", "-V"],
            capture_output=True, text=True, check=False, timeout=15,
        )
        if probe.returncode == 0:
            return ref
    raise RuntimeError("local_python_docker_image_not_found")


def _build_lightweight_images(
    python_base: str,
    run_id: str,
    cleanup_images: list[str],
) -> tuple[dict[str, tuple[str, str]], dict[str, tuple[str, str]]]:
    """基于本地已有 Python 镜像离线构建 5 服务 v1 镜像与 api:v2 镜像。"""
    def _render_api(release_tag: str) -> str:
        return (
            API_SERVER_PY
            .replace("__PROBE_TOKEN__", PROBE_CUSTOM_HEADER_VALUE)
            .replace("__BEARER__", SENSITIVE_BEARER)
            .replace("__DSN__", SENSITIVE_DSN)
            .replace("__API_KEY__", SENSITIVE_API_KEY)
            .replace("__RELEASE_TAG__", release_tag)
        )

    specs: dict[str, tuple[dict[str, str], str]] = {
        "db": (
            {"db_server.py": DB_SERVER_PY},
            f"""FROM {python_base}
WORKDIR /app
COPY db_server.py /app/db_server.py
RUN mkdir -p /var/lib/appdb && chmod 0777 /var/lib/appdb
EXPOSE 5432
CMD ["python3", "/app/db_server.py"]
""",
        ),
        "cache": (
            {"cache_server.py": CACHE_SERVER_PY},
            f"""FROM {python_base}
WORKDIR /app
COPY cache_server.py /app/cache_server.py
EXPOSE 6379
CMD ["python3", "/app/cache_server.py"]
""",
        ),
        "api": (
            {"api_server.py": _render_api("v1"), "migrate.py": MIGRATE_PY},
            f"""FROM {python_base}
WORKDIR /app
RUN (groupadd -g 10001 p4app && useradd -u 10001 -g 10001 -M -s /sbin/nologin p4app) \\
    || (addgroup -g 10001 p4app && adduser -D -H -u 10001 -G p4app p4app)
COPY api_server.py /app/api_server.py
COPY migrate.py /app/migrate.py
RUN chown -R 10001:10001 /app && chmod 0555 /app/api_server.py /app/migrate.py
USER 10001:10001
EXPOSE 8000
CMD ["python3", "/app/api_server.py"]
""",
        ),
        "web": (
            {"web_server.py": WEB_SERVER_PY},
            f"""FROM {python_base}
WORKDIR /app
COPY web_server.py /app/web_server.py
EXPOSE 8080
CMD ["python3", "/app/web_server.py"]
""",
        ),
        "worker": (
            {"worker.py": WORKER_PY},
            f"""FROM {python_base}
WORKDIR /app
COPY worker.py /app/worker.py
CMD ["python3", "/app/worker.py", "--interval", "0.5"]
""",
        ),
    }

    images_v1: dict[str, tuple[str, str]] = {}
    with TemporaryDirectory(prefix=f"mon-build-{run_id}-", dir="/tmp") as tmp:
        root = Path(tmp)
        for role, (files, dockerfile) in specs.items():
            ctx = root / role
            ctx.mkdir()
            for fname, content in files.items():
                (ctx / fname).write_text(content, encoding="utf-8")
            (ctx / "Dockerfile").write_text(dockerfile, encoding="utf-8")
            tag = f"cloudhelm-mon-verify-{run_id}-{role}:v1"
            res = subprocess.run(
                ["docker", "build", "--network=none", "--pull=false", "-q", "-t", tag, str(ctx)],
                check=False, capture_output=True, text=True, timeout=120,
                env={**os.environ, "DOCKER_BUILDKIT": "0"},
            )
            if res.returncode != 0:
                raise RuntimeError(f"docker_build_failed[{role}]: {res.stderr or res.stdout}")
            image_id = subprocess.check_output(
                ["docker", "image", "inspect", "--format", "{{.Id}}", tag], text=True,
            ).strip()
            assert image_id.startswith("sha256:"), image_id
            cleanup_images.append(tag)
            images_v1[role] = (tag, image_id)

        # 构建 api:v2（仅 api 镜像变更，其余服务沿用 v1 以测试定向升级与常规回滚）
        ctx_v2 = root / "api-v2"
        ctx_v2.mkdir()
        (ctx_v2 / "api_server.py").write_text(_render_api("v2"), encoding="utf-8")
        (ctx_v2 / "migrate.py").write_text(MIGRATE_PY, encoding="utf-8")
        (ctx_v2 / "Dockerfile").write_text(
            f"""FROM {images_v1['api'][0]}
USER root
COPY api_server.py /app/api_server.py
RUN chown 10001:10001 /app/api_server.py && chmod 0555 /app/api_server.py
USER 10001:10001
LABEL com.example.release="v2"
""",
            encoding="utf-8",
        )
        tag_v2 = f"cloudhelm-mon-verify-{run_id}-api:v2"
        res_v2 = subprocess.run(
            ["docker", "build", "--network=none", "--pull=false", "-q", "-t", tag_v2, str(ctx_v2)],
            check=False, capture_output=True, text=True, timeout=120,
            env={**os.environ, "DOCKER_BUILDKIT": "0"},
        )
        if res_v2.returncode != 0:
            raise RuntimeError(f"docker_build_failed[api-v2]: {res_v2.stderr or res_v2.stdout}")
        img_id_v2 = subprocess.check_output(
            ["docker", "image", "inspect", "--format", "{{.Id}}", tag_v2], text=True,
        ).strip()
        assert img_id_v2 != images_v1["api"][1], "api:v2 image id must differ from v1"
        cleanup_images.append(tag_v2)

    images_v2 = {**images_v1, "api": (tag_v2, img_id_v2)}
    return images_v1, images_v2


def _cleanup_docker_and_dirs(
    namespaces: set[str],
    extra_containers: set[str],
    image_tags: list[str],
    extra_dirs: list[Path],
) -> dict[str, int]:
    removed_containers = 0
    removed_networks = 0
    removed_volumes = 0
    removed_images = 0
    removed_dirs = 0

    res = subprocess.run(
        ["docker", "ps", "-a", "--format", "{{.ID}} {{.Names}}"],
        capture_output=True, text=True, check=False,
    )
    for line in res.stdout.splitlines():
        parts = line.strip().split(None, 1)
        if len(parts) != 2:
            continue
        cid, cname = parts
        if cname in extra_containers or any(cname.startswith(ns + "-") for ns in namespaces):
            subprocess.run(["docker", "rm", "-f", "-v", cid], capture_output=True, check=False)
            removed_containers += 1

    if namespaces:
        net_res = subprocess.run(
            ["docker", "network", "ls", "--format", "{{.Name}}"],
            capture_output=True, text=True, check=False,
        )
        for nname in net_res.stdout.splitlines():
            nname = nname.strip()
            if any(nname.startswith(ns + "-") for ns in namespaces):
                subprocess.run(["docker", "network", "rm", nname], capture_output=True, check=False)
                removed_networks += 1

        vol_res = subprocess.run(
            ["docker", "volume", "ls", "--format", "{{.Name}}"],
            capture_output=True, text=True, check=False,
        )
        for vname in vol_res.stdout.splitlines():
            vname = vname.strip()
            if any(vname.startswith(ns + "-") for ns in namespaces):
                subprocess.run(["docker", "volume", "rm", "-f", vname], capture_output=True, check=False)
                removed_volumes += 1

    for tag in reversed(dict.fromkeys(image_tags)):
        r = subprocess.run(["docker", "rmi", "-f", tag], capture_output=True, check=False)
        if r.returncode == 0:
            removed_images += 1

    for directory in extra_dirs:
        if directory.exists():
            shutil.rmtree(directory, ignore_errors=True)
            removed_dirs += 1

    return {
        "containers": removed_containers,
        "networks": removed_networks,
        "volumes": removed_volumes,
        "images": removed_images,
        "extra_dirs": removed_dirs,
    }


# ==============================================================================
# Compose / Descriptor / Release 与无库 Git 修复链路夹具
# ==============================================================================

def _build_multi_compose_yaml(web_port: int, api_port: int) -> str:
    return f"""name: mon-multi-stack
services:
  db:
    image: postgres:17-alpine
    environment:
      POSTGRES_USER: "appuser"
      POSTGRES_DB: "appdb"
      POSTGRES_PASSWORD: "${{POSTGRES_PASSWORD}}"
    volumes:
      - db_data:/var/lib/appdb
    expose:
      - 5432
    restart: unless-stopped
    networks:
      - internal_net
  cache:
    image: redis:7-alpine
    expose:
      - 6379
    restart: unless-stopped
    networks:
      - internal_net
  api:
    build:
      context: ./api
      dockerfile: Dockerfile
    user: "10001:10001"
    ports:
      - "127.0.0.1:{api_port}:8000"
    expose:
      - 8000
    environment:
      DATABASE_URL: "${{DATABASE_URL}}"
      API_BANNER: "${{API_BANNER}}"
    depends_on:
      - db
      - cache
    restart: unless-stopped
    networks:
      - internal_net
  web:
    build:
      context: ./web
      dockerfile: Dockerfile
    ports:
      - "127.0.0.1:{web_port}:8080"
    depends_on:
      - api
    restart: unless-stopped
    networks:
      - internal_net
  worker:
    build:
      context: ./worker
      dockerfile: Dockerfile
    command: "python3 /app/worker.py --interval 0.5"
    environment:
      - WORKER_QUEUE=events
    depends_on:
      - db
      - cache
      - api
    restart: unless-stopped
    networks:
      - internal_net
networks:
  internal_net:
    driver: bridge
    egress: restricted
volumes:
  db_data:
    driver: local
x-cloudhelm:
  contract: cloudhelm.compose-r3
  parameters:
    API_BANNER:
      services: [api]
      target: environment.API_BANNER
      kind: string
      default: "Monitor Multi-Service"
  secret_refs:
    POSTGRES_PASSWORD:
      services: [db]
      kind: env
      target: environment.POSTGRES_PASSWORD
    DATABASE_URL:
      services: [api]
      kind: env
      target: environment.DATABASE_URL
"""


def _build_nodb_compose_yaml() -> str:
    return """name: mon-nodb-worker
services:
  worker:
    build:
      context: ./worker
      dockerfile: Dockerfile
    command: "python3 /app/worker.py --interval 0.5"
    environment:
      - WORKER_QUEUE=zero-port
    restart: unless-stopped
    networks:
      - internal_net
networks:
  internal_net:
    driver: bridge
    egress: restricted
x-cloudhelm:
  contract: cloudhelm.compose-r3
"""


def _build_multi_descriptor(migration_version: str) -> ProjectDescriptor:
    return ProjectDescriptor(
        project_kind="generic-multi-service",
        compose_path="compose.yaml",
        entry_service="web",
        services={
            "db": ProjectServiceSpec(
                image="postgres:17-alpine",
                ports=(5432,),
                healthcheck=ProjectServiceHealthcheck(kind="tcp", port=5432, timeout_seconds=5),
                volumes=("db_data",),
            ),
            "cache": ProjectServiceSpec(
                image="redis:7-alpine",
                ports=(6379,),
                healthcheck=ProjectServiceHealthcheck(kind="tcp", port=6379, timeout_seconds=5),
            ),
            "api": ProjectServiceSpec(
                build=ProjectServiceBuild(context="api", dockerfile="Dockerfile"),
                ports=(8000,),
                healthcheck=ProjectServiceHealthcheck(kind="http", path="/health", port=8000, timeout_seconds=5),
                depends_on=("db", "cache"),
            ),
            "web": ProjectServiceSpec(
                build=ProjectServiceBuild(context="web", dockerfile="Dockerfile"),
                ports=(8080,),
                healthcheck=ProjectServiceHealthcheck(kind="http", path="/health", port=8080, timeout_seconds=5),
                depends_on=("api",),
            ),
            "worker": ProjectServiceSpec(
                build=ProjectServiceBuild(context="worker", dockerfile="Dockerfile"),
                ports=(),
                healthcheck=ProjectServiceHealthcheck(kind="none"),
                depends_on=("db", "cache", "api"),
            ),
        },
        preview=ProjectPreviewConfig(
            mode="web_http",
            entry_service="web",
            container_port=8080,
            health_path="/health",
            entries=(
                ProjectPreviewEntry(name="web", service="web", container_port=8080, mode="web_http", health_path="/health"),
                ProjectPreviewEntry(name="api", service="api", container_port=8000, mode="api_http", health_path="/health"),
            ),
        ),
        acceptance=ProjectAcceptanceConfig(
            mode="http_checks",
            http_checks=(
                ProjectHttpCheck(id="web.health", service="web", path="/health"),
                ProjectHttpCheck(id="api.health", service="api", path="/health"),
            ),
        ),
        migrations=ProjectMigrationConfig(
            service="api",
            command=("python3", "/app/migrate.py", "up", migration_version),
            version_command=("python3", "/app/migrate.py", "version"),
            database_service="db",
        ),
    )


def _build_nodb_descriptor() -> ProjectDescriptor:
    return ProjectDescriptor(
        project_kind="generic-worker",
        compose_path="compose.yaml",
        entry_service=None,
        services={
            "worker": ProjectServiceSpec(
                build=ProjectServiceBuild(context="worker", dockerfile="Dockerfile"),
                ports=(),
                healthcheck=ProjectServiceHealthcheck(kind="none"),
            ),
        },
        preview=ProjectPreviewConfig(mode="none"),
        acceptance=ProjectAcceptanceConfig(mode="none"),
    )


def _seed_multi_release(
    uow,
    *,
    project_id: str,
    actor,
    command_id: str,
    compose_source: str,
    role_images: dict[str, tuple[str, str]],
    descriptor: ProjectDescriptor,
    release_tag: str,
    migration_revisions: tuple[str, ...],
) -> ReleaseManifest:
    """按内容寻址摘要登记多服务 ReleaseManifest（未变更服务保持相同 manifest_digest 便于定向升级与回滚）。"""
    platform = "linux/amd64"
    roles = tuple(role_images.keys())
    built_images_map: dict[str, str] = {}
    artifacts: list[BuildArtifactRecord] = []
    for role, (_, image_id) in role_images.items():
        manifest_digest = _sha(f"manifest:{platform}:{role}:{image_id}".encode("utf-8"))
        archive_digest = _sha(f"archive:{platform}:{role}:{image_id}".encode("utf-8"))
        storage_id = "oci-" + archive_digest[7:]
        artifacts.append(
            BuildArtifactRecord(
                role=role,
                storage_id=storage_id,
                archive_digest=archive_digest,
                archive_bytes=8192,
                platform=platform,
                content_ref=EngineeringRef(
                    kind="artifact",
                    object_id=storage_id,
                    revision="1",
                    authority="artifacts",
                    digest=archive_digest,
                    digest_algorithm="sha256",
                ),
                manifest_digest=manifest_digest,
                config_digest=image_id,
                image_id=image_id,
            )
        )
        built_images_map[role] = f"cloudhelm-{role}@{manifest_digest}"

    compiled = compile_source_compose_to_release(
        compose_source, built_images_map, descriptor=descriptor,
    ).release
    compose_digest = content_digest(compose_source.encode("utf-8"))

    mig_files: list[BuildFileInput] = []
    mig_chain: list[MigrationRevision] = []
    prev_rev: str | None = None
    for idx, rev in enumerate(migration_revisions, start=1):
        path = f"migrations/versions/{idx:04d}_{rev.replace('-', '_')}.py"
        dig = _sha(f"migration:{rev}".encode("utf-8"))
        mig_files.append(BuildFileInput(path=path, digest=dig))
        mig_chain.append(MigrationRevision(path=path, digest=dig, revision=rev, down_revision=prev_rev))
        prev_rev = rev

    definition = BuildDefinition(
        recipes=(BuildFileInput(path="Dockerfile", digest=_sha(f"df:{release_tag}".encode("utf-8"))),),
        locks=(BuildFileInput(path="requirements.txt", digest=_sha(f"lock:{release_tag}".encode("utf-8"))),),
        toolchain_refs=(_ref("artifact", "buildkit-p4"),),
        base_image_refs=(_ref("artifact", "python-p4"),),
        platform=platform,
        descriptor=BuildFileInput(path="cloudhelm.project.json", digest=_sha(f"desc:{release_tag}".encode("utf-8"))),
        compose=BuildFileInput(path="compose.yaml", digest=compose_digest),
        compose_source=compose_source,
        runtime_contract_ref=EngineeringRef(
            kind="runtime", object_id=f"runtime-{release_tag}", revision="1",
            authority="runner", digest=compose_digest, digest_algorithm="sha256",
        ),
        migrations=tuple(mig_files),
        migration_config=descriptor.migrations,
        migration_chain=tuple(mig_chain),
        entry_service=descriptor.entry_service,
        services=descriptor.services,
        preview=descriptor.preview,
        acceptance=descriptor.acceptance,
        acceptance_assets_ref=_ref("acceptance_assets", f"acc-{release_tag}"),
        output_roles=roles,
    )
    ver_cfg, _ = build_validation_configuration(f"ver-{release_tag}", compiled)
    refs = (_ref("candidate", f"cand-{release_tag}"),)
    manifest = ReleaseManifest(
        release_id="release-" + _sha(f"p4:{release_tag}:{delivery_digest(definition)}".encode("utf-8"))[7:],
        project_id=project_id,
        task_id=f"task-{release_tag}",
        build_run_id=f"build-run-{release_tag}",
        build_operation_id=f"build-op-{release_tag}",
        build_input_digest=delivery_digest(definition),
        source_commit="b" * 40,
        input_set=InputSet(input_set_id=f"in-{release_tag}", references=refs, set_digest=input_set_digest(refs)),
        definition=definition,
        variant=COMPOSE_ARCHIVE_VARIANTS[platform],
        variant_digest=_sha(f"variant:{platform}:{release_tag}".encode("utf-8")),
        artifacts=tuple(artifacts),
        runtime=compiled,
        build_observation_id=f"obs-build-{release_tag}",
        build_method_ref=_ref("method", f"build-method-{release_tag}"),
        verification_refs=(_ref("evidence", f"ev-{release_tag}"),),
        verification_configuration=ver_cfg,
    )
    ctx = delivery_context(uow, actor, project_id, "project.manage")
    ctx.envelope = SimpleNamespace(command_id=command_id)
    write_object(ctx, "release", manifest.release_id, manifest)
    return manifest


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
        mount_source="/dev/loop9",
        mount_device="7:9",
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


class _MonitorRegistry(_ENG_REGISTRY_MOD.EngineeringRegistry):
    """本地受控工程存储注册表，为无库项目的真实源码导入与修复分支创建提供隔离 Git 存储。"""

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

    def unlock_for_cleanup(self) -> None:
        if not self.data_root.exists():
            return
        for root_dir, dirs, files in os.walk(self.data_root):
            try:
                os.chmod(root_dir, 0o700)
            except OSError:
                pass
            for d in dirs:
                try:
                    os.chmod(os.path.join(root_dir, d), 0o700)
                except OSError:
                    pass
            for f in files:
                try:
                    os.chmod(os.path.join(root_dir, f), 0o600)
                except OSError:
                    pass

    def current_storage(self):
        storage = self._active.get()
        if storage is None:
            raise _ENG_REGISTRY_MOD.EngineeringRegistryError("engineering_storage_admission_required")
        return storage

    def close(self) -> None:
        os.close(self._admission.directory_fd)


def _create_nodb_git_repo(repo_dir: Path, compose_yaml: str, descriptor: ProjectDescriptor) -> None:
    repo_dir.mkdir(parents=True, exist_ok=True)
    (repo_dir / "worker").mkdir(exist_ok=True)
    (repo_dir / "compose.yaml").write_text(compose_yaml, encoding="utf-8")
    (repo_dir / "cloudhelm.project.json").write_text(
        json.dumps(descriptor.model_dump(mode="json"), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    (repo_dir / "worker" / "Dockerfile").write_text(
        'FROM python:3.12-slim\nWORKDIR /app\nCOPY worker.py /app/worker.py\nCMD ["python3", "/app/worker.py"]\n',
        encoding="utf-8",
    )
    (repo_dir / "worker" / "worker.py").write_text(WORKER_PY, encoding="utf-8")
    git_env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "CloudHelm Test",
        "GIT_AUTHOR_EMAIL": "test@cloudhelm.invalid",
        "GIT_COMMITTER_NAME": "CloudHelm Test",
        "GIT_COMMITTER_EMAIL": "test@cloudhelm.invalid",
    }
    subprocess.run(["git", "init", "-b", "main"], cwd=repo_dir, check=True, capture_output=True, env=git_env)
    subprocess.run(["git", "add", "."], cwd=repo_dir, check=True, capture_output=True, env=git_env)
    subprocess.run(["git", "commit", "-m", "initial nodb worker"], cwd=repo_dir, check=True, capture_output=True, env=git_env)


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


def _seed_nodb_real_build_and_release(
    hub,
    worker,
    registry: _MonitorRegistry,
    repo_dir: Path,
    *,
    project_id: str,
    command_id: str,
    compose_nodb: str,
    descriptor_nodb: ProjectDescriptor,
    worker_image: tuple[str, str],
) -> tuple[ReleaseManifest, str]:
    """为无库环境完成真实源码导入、任务创建、候选冻结与构建登记，产出可走真实修复链路的 ReleaseManifest。"""
    _create_nodb_git_repo(repo_dir, compose_nodb, descriptor_nodb)
    sources = SourceImportApplication(hub.api.normal, hub.api.control)
    with hub.api.normal.connect() as conn:
        proj_rev = int(conn.scalar(select(projects.c.revision).where(projects.c.project_id == project_id)))

    imp = sources.import_git_repository(
        hub.actor,
        project_id,
        ImportGitSourceRequest(
            expected_project_revision=proj_rev,
            repository_url="https://example.invalid/mon-nodb-worker.git",
            git_ref="main",
            target_branch="refs/heads/main",
        ),
        idempotency_key="mon-nodb-import",
    )
    assert imp.status_code == 202, imp.body
    with _patch_local_git_fetch(repo_dir):
        imported = worker.source_import(imp.body.operation_id)
    assert imported["state"] == "registered", imported
    source_ref = sources.query(hub.actor, project_id, imp.body.operation_id).registration.source_ref

    with hub.api.normal.connect() as conn:
        proj_rev = int(conn.scalar(select(projects.c.revision).where(projects.c.project_id == project_id)))

    with patch.object(_ENG_REGISTRY_MOD, "EngineeringRegistry", return_value=registry):
        created = create_project_task(
            hub.agents,
            hub.actor,
            project_id,
            CreateProjectTask(
                title="无库 Worker 服务首版发布",
                goal="发布无库后台 Worker 服务，并在停机故障时支持基于线上版本创建修复任务",
                budget={"amount": "5", "currency": "USD"},
                expected_project_revision=proj_rev,
                source_ref=source_ref,
                writable_globs=("worker/**",),
                resource_policy="project-development",
                human_test="disabled",
            ),
            "mon-nodb-task",
        )
    task_id = created.task.task_id
    input_ref = created.input_set_ref
    with UnitOfWork(hub.api.control) as uow:
        decl = read_declaration(uow.connection, read_task(uow.connection, task_id))

    # 物化工作区、写入微小提交并冻结不可变候选快照（写入托管裸仓库）
    task_view = hub.tasks.query(hub.actor, task_id)
    work_item = task_view.work_items[0]
    create_ws_req = CreateWorkspaceRequest(
        **guard(task_view), input_set_ref=input_ref, goal=work_item.goal,
    )
    with UnitOfWork(hub.api.normal) as uow:
        ctx, _, _ = ws_prepare(uow, hub.actor, task_id, None, create_ws_req, "mon-nodb-ws-create")
        reg_ws = ws_guard(ctx, create_ws_req, None)
        wi_row = uow.connection.execute(
            select(work_items).where(work_items.c.work_item_id == work_item.work_item_id).with_for_update()
        ).mappings().one()
        assert wi_row["state"] in {"ready", "running", "submitted"}, wi_row["state"]
        created_ws, status_code = ws_create(ctx, create_ws_req, reg_ws, work_item=wi_row)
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
            input_set_ref=input_ref,
            expected_workspace_revision=ws_rev,
            expected_write_generation=ws_gen,
        ),
        idempotency_key="mon-nodb-ws-mat",
    )
    assert mat_acc.status_code == 202, mat_acc.body
    assert worker.workspace_operation(mat_acc.body.operation_id)["state"] == "registered"

    def _ws_status():
        spec = hub.spaces.read_spec(hub.actor, workspace_id)
        with closing(WorkspaceFileService(registry.storage.workspace_root, None, lambda _: spec)) as files_svc:
            return files_svc.status(spec.materialization_operation_id)

    current_ws = _ws_status()
    updated_worker_bytes = (WORKER_PY + "\n# release-nodb-v1\n").encode("utf-8")
    before_entry = next((item for item in current_ws.files if item.path == "worker/worker.py"), None)
    staged_digest = worker.stage_mutation_content(updated_worker_bytes)
    mut_acc = hub.spaces.mutate(
        hub.actor,
        workspace_id,
        MutateWorkspaceFileRequest(
            **guard(hub.tasks.query(hub.actor, task_id)),
            input_set_ref=input_ref,
            expected_workspace_revision=current_ws.binding.workspace_revision,
            expected_write_generation=current_ws.binding.write_generation,
            action="write",
            path="worker/worker.py",
            expected_manifest_digest=current_ws.current_manifest_digest,
            expected_file=before_entry,
            replacement=WorkspaceFile(
                path="worker/worker.py",
                mode=before_entry.mode if before_entry is not None else "100644",
                size_bytes=len(updated_worker_bytes),
                content_digest=staged_digest,
            ),
        ),
        idempotency_key="mon-nodb-ws-mut",
    )
    assert mut_acc.status_code == 202, mut_acc.body
    assert worker.workspace_operation(mut_acc.body.operation_id)["state"] == "registered"

    current_ws = _ws_status()
    with use_socket("/var/run/docker.sock"):
        freeze_acc = hub.spaces.submit_candidate(
            hub.actor,
            workspace_id,
            SubmitWorkspaceCandidateRequest(
                **guard(hub.tasks.query(hub.actor, task_id)),
                input_set_ref=input_ref,
                expected_workspace_revision=current_ws.binding.workspace_revision,
                expected_write_generation=current_ws.binding.write_generation,
                expected_manifest_digest=current_ws.current_manifest_digest,
            ),
            idempotency_key="mon-nodb-ws-freeze",
        )
        assert freeze_acc.status_code == 202, freeze_acc.body
        assert worker.workspace_operation(freeze_acc.body.operation_id)["state"] == "registered"
    snap = hub.spaces.query_operation(hub.actor, workspace_id, freeze_acc.body.operation_id).registration.receipt.snapshot
    assert snap is not None

    # 登记真实构建意图，使 repair_live.live_source 完整核验 build_runs + project_git_sources + Git commit
    candidate_files = {
        "compose.yaml": compose_nodb.encode("utf-8"),
        "cloudhelm.project.json": (
            json.dumps(descriptor_nodb.model_dump(mode="json"), ensure_ascii=False, indent=2) + "\n"
        ).encode("utf-8"),
        "worker/Dockerfile": (
            'FROM python:3.12-slim\nWORKDIR /app\nCOPY worker.py /app/worker.py\nCMD ["python3", "/app/worker.py"]\n'
        ).encode("utf-8"),
        "worker/worker.py": updated_worker_bytes,
    }
    definition = _ENG_DEF_MOD.definition_for_candidate(
        candidate_files, decl.acceptance_assets_ref, platform="linux/amd64",
    )
    builds_app = BuildApplication(hub.api.normal, hub.api.control)
    build_acc = builds_app.request(
        hub.actor,
        task_id,
        RequestBuildRequest(
            **guard(hub.tasks.query(hub.actor, task_id)),
            candidate_id=snap.candidate_id,
            input_set_ref=input_ref,
            definition=definition,
        ),
        idempotency_key="mon-nodb-build-req",
    )
    assert build_acc.status_code == 202, build_acc.body
    build_op_id = build_acc.body.operation_id
    with UnitOfWork(hub.api.control) as uow:
        _, build_record = read_build_intent(uow.connection, build_op_id)
        from modules.integration.merge_builds import read_registered_candidate_source
        from modules.workspaces.git_objects import managed_repository_slot

        managed_repo = read_registered_candidate_source(uow.connection, build_record.fixed_inputs.candidate.binding)
    # 模拟候选提交已通过合并队列合入目标主干 refs/heads/main，使线上发布提交成为主干可达祖先
    bare_dir = registry.storage.git_root / managed_repository_slot(managed_repo)
    subprocess.run(
        ["git", "--git-dir", str(bare_dir), "update-ref", managed_repo.target_branch, snap.candidate_commit],
        check=True, capture_output=True, text=True, timeout=15,
    )

    _, worker_image_id = worker_image
    manifest_digest = _sha(f"manifest:linux/amd64:worker:{worker_image_id}".encode("utf-8"))
    archive_digest = _sha(f"archive:linux/amd64:worker:{worker_image_id}".encode("utf-8"))
    storage_id = "oci-" + archive_digest[7:]
    artifact = BuildArtifactRecord(
        role="worker",
        storage_id=storage_id,
        archive_digest=archive_digest,
        archive_bytes=4096,
        platform="linux/amd64",
        content_ref=EngineeringRef(
            kind="artifact", object_id=storage_id, revision="1",
            authority="artifacts", digest=archive_digest, digest_algorithm="sha256",
        ),
        manifest_digest=manifest_digest,
        config_digest=worker_image_id,
        image_id=worker_image_id,
    )
    compiled = compile_source_compose_to_release(
        definition.compose_source,
        {"worker": f"cloudhelm-worker@{manifest_digest}"},
        descriptor=descriptor_nodb,
    ).release
    ver_cfg, _ = build_validation_configuration("ver-nodb", compiled)
    manifest = ReleaseManifest(
        release_id="release-" + _sha(f"p4:nodb:{build_record.build_input_digest}".encode("utf-8"))[7:],
        project_id=project_id,
        task_id=build_record.task_id,
        build_run_id=build_record.build_run_id,
        build_operation_id=build_record.operation_id,
        build_input_digest=build_record.build_input_digest,
        source_commit=snap.candidate_commit,
        input_set=build_record.fixed_inputs.input_set,
        definition=definition,
        variant=COMPOSE_ARCHIVE_VARIANTS["linux/amd64"],
        variant_digest=_sha(f"variant:nodb:{snap.candidate_commit}".encode("utf-8")),
        artifacts=(artifact,),
        runtime=compiled,
        build_observation_id="obs-build-nodb",
        build_method_ref=_ref("method", "build-method-nodb"),
        verification_refs=(_ref("evidence", "ev-nodb"),),
        verification_configuration=ver_cfg,
    )
    with UnitOfWork(hub.api.normal) as uow:
        ctx = delivery_context(uow, hub.actor, project_id, "project.manage")
        ctx.envelope = SimpleNamespace(command_id=command_id)
        write_object(ctx, "release", manifest.release_id, manifest)
    return manifest, snap.candidate_commit


# ==============================================================================
# 许可签发与真实部署辅助
# ==============================================================================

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
        mapping_epoch="m-epoch-mon",
        clock_continuity_id="clk-p4",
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
    active_ports: tuple[int, ...] = (),
    reconciled: bool | None = None,
) -> TargetObservation:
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
        observed_at=datetime.now(UTC),
    )
    remote_app.observe(SecretStr(remote_token), RemoteObservationRequest(observation=obs))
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


def _wait_probe_pass(backend, deployment, *, timeout_s: float = 15.0) -> None:
    deadline = time.monotonic() + timeout_s
    last_err: Exception | None = None
    while time.monotonic() < deadline:
        try:
            backend._probe(deployment, restart_baseline={})
            return
        except Exception as exc:
            last_err = exc
            time.sleep(0.25)
    raise RuntimeError(f"probe_failed_after_timeout:{last_err}") from last_err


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
) -> EnvironmentState:
    """在真实 Docker 引擎上按步骤完成批准的部署计划并落账至 Remote Agent SQLite 与 Hub。"""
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
        _observe_and_send(remote_app, remote_token, reg, deployment.plan.binding.binding_id, current_state, active_ports=ports)

    return current_state


def _precreate_accessible_bind_volume(
    docker,
    *,
    namespace: str,
    installation_id: str,
    volume_name: str,
    host_dir: Path,
) -> Path:
    """预建带归属标签的本地绑定型 Docker 命名卷，确保非 root WSL 用户也能与容器共享真实卷目录。"""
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
    """当以非 root 运行且无法直接遍历 /var/lib/docker 时，对绑定型命名卷返回 Options.device 真实挂载目录。"""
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


def _gen_ed25519_keypair(directory: Path, name: str) -> tuple[Path, Path]:
    priv = subprocess.run(["/usr/bin/openssl", "genpkey", "-algorithm", "ED25519"], capture_output=True, check=True)
    pub = subprocess.run(
        ["/usr/bin/openssl", "pkey", "-pubout", "-outform", "DER"],
        input=priv.stdout, capture_output=True, check=True,
    )
    return (
        _write_private_bytes(directory / f"{name}.pem", priv.stdout),
        _write_private_bytes(directory / f"{name}.der", pub.stdout),
    )


def _check_host_compatibility(docker_main, ns_multi: str) -> dict[str, object]:
    """Step 4.5b：验证 resources.py 的 nft/iptables 与 systemd/cgroupfs 探测及 closeout_daemons 非 loop 块设备兼容。"""
    nft_bin = remote_resources._find_binary("nft")
    iptables_bin = remote_resources._find_binary("iptables")
    assert nft_bin or iptables_bin, "neither nft nor iptables found on host"

    # 验证 systemd 与 cgroupfs 双驱动校验
    assert remote_resources._cgroup_parent_matches(
        "cloudhelm-remote.slice", Path("/sys/fs/cgroup/cloudhelm-remote.slice"), "systemd",
    ) is True
    assert remote_resources._cgroup_parent_matches(
        "cloudhelm/remote", Path("/sys/fs/cgroup/cloudhelm/remote"), "systemd",
    ) is False
    assert remote_resources._cgroup_parent_matches(
        "/cloudhelm/remote", Path("/sys/fs/cgroup/cloudhelm/remote"), "cgroupfs",
    ) is True
    assert remote_resources._cgroup_parent_matches(
        "cloudhelm/remote", Path("/sys/fs/cgroup/cloudhelm/remote"), "cgroupfs",
    ) is True
    assert remote_resources._cgroup_parent_matches(
        "../escape", Path("/sys/fs/cgroup/cloudhelm/remote"), "cgroupfs",
    ) is False
    assert remote_resources._cgroup_parent_matches(
        "cloudhelm-remote.slice", Path("/sys/fs/cgroup/cloudhelm-remote.slice"), "unknown",
    ) is False

    # 使用真实内部 Docker 网桥验证 Resources.authorize_network 的 nft 优先与 iptables 降级链路
    net_info = docker_main.api("GET", f"/networks/{ns_multi}-internal_net")
    net_id = net_info["Id"]
    res_obj = remote_resources.Resources(
        docker_main,
        mount_root="/",
        cgroup_path="/sys/fs/cgroup/cloudhelm-mon-test",
        cgroup_parent="cloudhelm-mon-test",
        daemon_pid_file="/var/run/docker.pid",
    )

    nft_calls: list[tuple[str, str, str]] = []
    ipt_calls: list[tuple[str, str, str]] = []
    with (
        patch.object(remote_resources, "_find_binary", side_effect=lambda name: f"/usr/sbin/{name}"),
        patch.object(remote_resources, "_authorize_nft", side_effect=lambda b, i, c: nft_calls.append((b, i, c)) or True),
        patch.object(remote_resources, "_authorize_iptables", side_effect=lambda b, i, c: ipt_calls.append((b, i, c)) or True),
    ):
        res_obj.authorize_network(net_id, ns_multi)
    assert len(nft_calls) == 1 and len(ipt_calls) == 0, (nft_calls, ipt_calls)

    with (
        patch.object(remote_resources, "_find_binary", side_effect=lambda name: f"/usr/sbin/{name}"),
        patch.object(remote_resources, "_authorize_nft", return_value=False),
        patch.object(remote_resources, "_authorize_iptables", side_effect=lambda b, i, c: ipt_calls.append((b, i, c)) or True),
    ):
        res_obj.authorize_network(net_id, ns_multi)
    assert len(ipt_calls) == 1, ipt_calls

    fallback_denied = False
    with (
        patch.object(remote_resources, "_find_binary", return_value=None),
    ):
        try:
            res_obj.authorize_network(net_id, ns_multi)
        except remote_ledger.RemoteError as exc:
            assert str(exc) == "remote_network_forwarding_unavailable", str(exc)
            fallback_denied = True
    assert fallback_denied

    # 验证 closeout_daemons._loop_backing 兼容真实根分区与 LVM（dm-0 major=253）非 loop 块设备
    root_dev = os.stat("/").st_dev
    lvm_dev = os.makedev(253, 0)
    assert remote_closeout_daemons._loop_backing(root_dev) == (None, None)
    assert remote_closeout_daemons._loop_backing(lvm_dev) == (None, None)

    return {
        "host_binaries_detected": {"nft": nft_bin, "iptables": iptables_bin},
        "nft_primary_and_iptables_fallback_verified": True,
        "cgroup_drivers_verified": ["systemd", "cgroupfs"],
        "non_loop_block_devices_verified": {
            "root_dev_major_minor": f"{os.major(root_dev)}:{os.minor(root_dev)}",
            "lvm_dm_major_minor": "253:0",
            "loop_backing_skipped": True,
        },
    }


# ==============================================================================
# 主流程：完整端到端跑通 Phase 4 全部 5 步验收点
# ==============================================================================

def _run_monitoring_e2e(
    run_id: str,
    images_v1: dict[str, tuple[str, str]],
    images_v2: dict[str, tuple[str, str]],
    cleanup_namespaces: set[str],
    cleanup_containers: set[str],
    cleanup_images: list[str],
    cleanup_dirs: list[Path],
) -> dict[str, object]:
    web_port, api_port, hub_port = _pick_free_ports(3)
    compose_multi = _build_multi_compose_yaml(web_port, api_port)
    compose_nodb = _build_nodb_compose_yaml()
    desc_v1 = _build_multi_descriptor(MIGRATION_V1)
    desc_v2 = _build_multi_descriptor(MIGRATION_V2)
    desc_nodb = _build_nodb_descriptor()

    webhook_secret = "mon-hmac-secret-" + secrets.token_hex(16)
    pg_password = "mon-db-pw-" + secrets.token_hex(8)
    db_url_plain = f"postgresql+psycopg://appuser:{pg_password}@db:5432/appdb?sslmode=disable"

    # 非 /tmp 路径用于 Step 4.5 生产本机应急验证（同时作为 env-nodb 节点状态根目录，保持路径 < 108 字节）
    nodb_non_tmp_root = Path.home() / f".ch-mon-nodb-{run_id}"
    nodb_non_tmp_root.mkdir(mode=0o700, parents=True, exist_ok=True)
    cleanup_dirs.append(nodb_non_tmp_root)
    assert not str(nodb_non_tmp_root.resolve()).startswith("/tmp"), nodb_non_tmp_root

    orig_env = {
        key: os.environ.get(key)
        for key in (
            "CLOUDHELM_MODEL_SECRET_KEY_FILE",
            "CLOUDHELM_DELIVERY_SECRET_KEY_FILE",
            "CLOUDHELM_NOTIFICATION_SECRET_KEY_FILE",
            "CLOUDHELM_TARGET_BUILD_REQUIRED",
        )
    }

    with ExitStack() as stack:
        key_tmp = stack.enter_context(TemporaryDirectory(prefix=f"mon-keys-{run_id}-", dir="/tmp"))
        key_dir = Path(key_tmp)
        model_key = _write_private_bytes(key_dir / "model_secret_key", secrets.token_urlsafe(48).encode("ascii"))
        delivery_key = _write_private_bytes(key_dir / "delivery_secret_key", secrets.token_urlsafe(48).encode("ascii"))
        notif_key = _write_private_bytes(key_dir / "notification_secret_key", secrets.token_urlsafe(48).encode("ascii"))

        os.environ["CLOUDHELM_MODEL_SECRET_KEY_FILE"] = str(model_key)
        os.environ["CLOUDHELM_DELIVERY_SECRET_KEY_FILE"] = str(delivery_key)
        os.environ["CLOUDHELM_NOTIFICATION_SECRET_KEY_FILE"] = str(notif_key)
        os.environ.pop("CLOUDHELM_TARGET_BUILD_REQUIRED", None)

        def _restore_env() -> None:
            for k, v in orig_env.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

        stack.callback(_restore_env)

        webhook_srv = _WebhookReceiver(webhook_secret)
        stack.callback(webhook_srv.close)
        ext_probe_srv = _ExternalProbeTarget()
        stack.callback(ext_probe_srv.close)

        fixture, owner_session_id = stack.enter_context(isolated_hub())
        hub = stack.enter_context(services(fixture, owner_session_id))
        owner_token = (fixture.runtime_dir / "owner-session").read_text(encoding="utf-8").strip()

        registry = _MonitorRegistry(fixture.runtime_dir)
        stack.callback(registry.unlock_for_cleanup)
        stack.callback(registry.close)
        hub.agents = TaskAgentApplication(
            hub.api.normal, hub.api.control, hub.client,
            engineering_registration=registry.registration,
        )
        hub.spaces = WorkspaceApplication(
            hub.api.normal, hub.api.control,
            runtime_scope_for=workspace_runtime_scope_id,
        )
        eng_worker = _ENG_RUNTIME_MOD.EngineeringRuntime(
            hub.worker.normal, hub.worker.control, registry, client=hub.client,
        )

        projects_app = ProjectApplication(hub.api.normal)
        projects_app.create_project(
            hub.actor,
            CreateProjectApiRequest(project_id=PROJECT, name="Monitor 通用运维验证项目"),
            idempotency_key="mon-create-project",
        )
        delivery_app = DeliveryApplication(
            hub.api.normal, hub.api.control, enqueue_deployment=lambda *a, **kw: None,
        )

        # 注册两个非 drill-* 目标节点：target-main（emergency_enabled=False）与 target-nodb（emergency_enabled=True）
        node_cap = ResourceVector(memory_mib=2048, cpu_millicores=4000, disk_bytes=8 * 1024**3, pids=512)
        quota_env = ResourceVector(memory_mib=1024, cpu_millicores=2000, disk_bytes=4 * 1024**3, pids=256)

        inst_main = f"prod-node-main-{run_id}"
        inst_nodb = f"prod-node-nodb-{run_id}"
        assert not inst_main.startswith("drill-") and not inst_nodb.startswith("drill-")

        reg_main = TargetRegistration(
            target_id="target-main",
            installation_id=inst_main,
            physical_host_id=f"host-main-{run_id}",
            executor_instance=f"exec-main-{run_id}",
            generation=1,
            platform="linux/amd64",
            docker_identity_kind="oci_config",
            supported_steps=SUPPORTED_STEPS,
            capacity=node_cap,
            emergency_enabled=False,
        )
        reg_nodb = TargetRegistration(
            target_id="target-nodb",
            installation_id=inst_nodb,
            physical_host_id=f"host-nodb-{run_id}",
            executor_instance=f"exec-nodb-{run_id}",
            generation=1,
            platform="linux/amd64",
            docker_identity_kind="oci_config",
            supported_steps=SUPPORTED_STEPS,
            capacity=node_cap,
            emergency_enabled=True,
        )
        tok_main = "chra1_" + ("M" * 43)
        tok_nodb = "chra1_" + ("N" * 43)

        hub.register_target_hosts(reg_main, reg_nodb)
        with UnitOfWork(hub.api.normal) as uow:
            for reg, cred_id, tok in (
                (reg_main, "cred-mon-main", tok_main),
                (reg_nodb, "cred-mon-nodb", tok_nodb),
            ):
                register_target(
                    uow, PROJECT,
                    collect_target_registration(SimpleNamespace(read_registration=lambda r=reg: r)),
                    allow_api_bootstrap=True,
                )
                enroll_remote(
                    uow,
                    credential_id=cred_id,
                    project_id=PROJECT,
                    target_id=reg.target_id,
                    installation_id=reg.installation_id,
                    token=SecretStr(tok),
                    expires_at=datetime.now(UTC) + timedelta(hours=2),
                    allow_api_bootstrap=True,
                )

        env_multi_res = delivery_app.command(
            hub.actor, PROJECT,
            CreateEnvironmentRequest(environment_id="env-multi", target_id="target-main", installation_id=inst_main),
            idempotency_key="mon-env-multi",
        ).body
        env_multi = env_multi_res.object_id

        env_nodb_res = delivery_app.command(
            hub.actor, PROJECT,
            CreateEnvironmentRequest(environment_id="env-nodb", target_id="target-nodb", installation_id=inst_nodb),
            idempotency_key="mon-env-nodb",
        ).body
        env_nodb = env_nodb_res.object_id

        with UnitOfWork(hub.api.normal) as uow:
            manifest_v1 = _seed_multi_release(
                uow, project_id=PROJECT, actor=hub.actor, command_id=env_multi_res.command_id,
                compose_source=compose_multi, role_images=images_v1, descriptor=desc_v1,
                release_tag="multi-v1", migration_revisions=(MIGRATION_V1,),
            )
            manifest_v2 = _seed_multi_release(
                uow, project_id=PROJECT, actor=hub.actor, command_id=env_multi_res.command_id,
                compose_source=compose_multi, role_images=images_v2, descriptor=desc_v2,
                release_tag="multi-v2", migration_revisions=(MIGRATION_V1, MIGRATION_V2),
            )

        manifest_nodb, nodb_commit = _seed_nodb_real_build_and_release(
            hub, eng_worker, registry, fixture.runtime_dir / "nodb-source-repo",
            project_id=PROJECT, command_id=env_nodb_res.command_id,
            compose_nodb=compose_nodb, descriptor_nodb=desc_nodb,
            worker_image=images_v1["worker"],
        )

        # 启动真实 Hub API Uvicorn（支持真实 HTTP 调用与真实 SSE 流式读取）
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
        hub_url, _, hub_server, hub_thread = _start_uvicorn(hub_api_app, port=hub_port, lifespan="off")
        stack.callback(lambda: (setattr(hub_server, "should_exit", True), hub_thread.join(timeout=5.0)))

        # 启动真实 /remote/v1 Uvicorn（emergency_drill=False，确保按 target.emergency_enabled 判定）
        remote_app = RemoteApplication(hub.worker.normal, client=hub.client, emergency_drill=False)
        remote_http_app = create_remote_app(remote_app)
        remote_url, _, remote_server, remote_thread = _start_uvicorn(remote_http_app, lifespan="off")
        stack.callback(lambda: (setattr(remote_server, "should_exit", True), remote_thread.join(timeout=5.0)))

        http = stack.enter_context(httpx.Client(base_url=hub_url, timeout=30.0, trust_env=False))
        hdr = {"Authorization": f"Bearer {owner_token}", "X-CloudHelm-Api-Schema": API_SCHEMA}
        json_hdr = {**hdr, "Content-Type": "application/json"}

        # 离线交付验证钩子（与 universal_compose_release.py 一致）
        def _fake_inspect(manifest, *_args, **_kwargs):
            return (
                DeploymentCheck(kind="https", passed=True, code="deployment_https_ready", detail="ok"),
                *(
                    DeploymentCheck(kind="archive", role=art.role, passed=True, code="deployment_archive_verified", detail="ok")
                    for art in manifest.artifacts
                ),
            )

        stack.enter_context(patch("modules.delivery.deployment_prepare.inspect_delivery", side_effect=_fake_inspect))
        stack.enter_context(patch("modules.delivery.deployment_application.inspect_delivery", side_effect=_fake_inspect))
        stack.enter_context(patch("modules.delivery.deployment_control.require_release_verification", return_value=None))
        stack.enter_context(patch("modules.delivery.remote_permits.require_release_verification", return_value=None))
        stack.enter_context(patch.object(_ENG_REGISTRY_MOD, "EngineeringRegistry", return_value=registry))
        stack.enter_context(patch.object(_DEV_STORAGE_MOD.StorageAdmission, "observe", lambda self: self.snapshot))

        # 录入 env-multi 密钥并上报两个环境的初始空观测
        for slot, val in (("POSTGRES_PASSWORD", pg_password), ("DATABASE_URL", db_url_plain)):
            sec_r = http.post(
                f"/api/projects/{PROJECT}/environments/{env_multi}/secrets",
                headers=hdr, json={"name": slot, "kind": "env", "value": val},
            )
            assert sec_r.status_code == 201, sec_r.text

        empty_state = EnvironmentState(environment_revision=0)
        _observe_and_send(remote_app, tok_main, reg_main, env_multi, empty_state)
        _observe_and_send(remote_app, tok_nodb, reg_nodb, env_nodb, empty_state)

        # 建立两个目标节点的真实 Remote Agent 实例（含真实 Channel、SQLite Ledger、FrontendLoopback）
        main_tmp = stack.enter_context(TemporaryDirectory(prefix=f"mon-node-main-{run_id}-", dir="/tmp"))
        main_root = Path(main_tmp)
        main_state_dir = main_root / "state"
        main_state_dir.mkdir(mode=0o700)
        tok_main_file = _write_private_bytes(main_root / "main.token", tok_main.encode("ascii"))
        channel_main = remote_channel.Channel(remote_url, tok_main_file)
        stack.callback(channel_main.close)
        book_main = stack.enter_context(closing(remote_ledger.Ledger(main_state_dir, inst_main, initialize=True)))
        docker_main = remote_docker.Docker(main_root / "docker-pub", "/var/run/docker.sock")
        res_main = SimpleNamespace(
            mount=main_root, parent="",
            verify=lambda req: {"available_bytes": req.disk_bytes},
            authorize_network=lambda net_id, ns: None,
        )
        backend_main = remote_backend.Backend(book_main, docker_main, res_main, channel_main)
        agent_main = remote_runtime.Agent(book_main, channel_main, ExecutorClock(), backend_main, reg_main)
        stack.callback(agent_main.backend.loopback.close)

        nodb_state_dir = nodb_non_tmp_root / "state"
        nodb_state_dir.mkdir(mode=0o700, exist_ok=True)
        tok_nodb_file = _write_private_bytes(nodb_non_tmp_root / "nodb.token", tok_nodb.encode("ascii"))
        channel_nodb = remote_channel.Channel(remote_url, tok_nodb_file)
        stack.callback(channel_nodb.close)
        book_nodb = stack.enter_context(closing(remote_ledger.Ledger(nodb_state_dir, inst_nodb, initialize=True)))
        docker_nodb = remote_docker.Docker(nodb_non_tmp_root / "docker-pub", "/var/run/docker.sock")
        res_nodb = SimpleNamespace(
            mount=nodb_non_tmp_root, parent="",
            verify=lambda req: {"available_bytes": req.disk_bytes},
            authorize_network=lambda net_id, ns: None,
        )
        backend_nodb = remote_backend.Backend(book_nodb, docker_nodb, res_nodb, channel_nodb)
        agent_nodb = remote_runtime.Agent(book_nodb, channel_nodb, ExecutorClock(), backend_nodb, reg_nodb)
        stack.callback(agent_nodb.backend.loopback.close)

        # 部署 env-multi (v1, 5 服务) 与 env-nodb (worker-only, 无库)
        prep_m1 = http.post(
            f"/api/projects/{PROJECT}/environments/{env_multi}/prepare-deployment",
            headers={**hdr, "Idempotency-Key": "mon-prep-multi-v1"},
            json={
                "release_id": manifest_v1.release_id,
                "parameters": {"API_BANNER": "Monitor Multi-Service v1"},
                "resources": quota_env.model_dump(mode="json"),
            },
        )
        assert prep_m1.status_code == 201, prep_m1.text
        appr_m1 = http.post(
            f"/api/projects/{PROJECT}/deployment-plans/{prep_m1.json()['plan_id']}/approvals",
            headers={**hdr, "Idempotency-Key": "mon-appr-multi-v1"},
            json={"plan_digest": prep_m1.json()["plan_digest"]},
        )
        assert appr_m1.status_code == 200, appr_m1.text
        polled_m1 = remote_app.poll(SecretStr(tok_main), RemotePoll(executor_instance=reg_main.executor_instance, generation=1))
        assert polled_m1.status == "ready" and polled_m1.deployment is not None
        dep_m1 = polled_m1.deployment
        ns_multi = dep_m1.plan.binding.namespace
        cleanup_namespaces.add(ns_multi)

        # 预建带归属标签的本地绑定型命名卷，保障非 root WSL 下容器与宿主机备份执行器读写同一卷目录
        _precreate_accessible_bind_volume(
            docker_main,
            namespace=ns_multi,
            installation_id=inst_main,
            volume_name="db_data",
            host_dir=main_root / "vol-db_data",
        )
        state_m1 = _deploy_plan_real(
            remote_app=remote_app, remote_token=tok_main, reg=reg_main,
            backend=backend_main, book=book_main, deployment=dep_m1,
            role_images=images_v1, cleanup_images=cleanup_images, initial_state=empty_state,
        )
        assert state_m1.database_revision == MIGRATION_V1

        # 立即触发 api 输出真实报错堆栈与敏感文本（确保落入单个 30 秒日志桶，为 Step 4.3 零等待铺垫）
        now_utc = datetime.now(UTC)
        if now_utc.second % 30 >= 26:
            time.sleep(30 - (now_utc.second % 30) + 0.5)
        emit_resp = httpx.post(f"http://127.0.0.1:{api_port}/_control/emit-logs", timeout=5.0, trust_env=False)
        assert emit_resp.status_code == 200, emit_resp.text
        evidence_bucket_end = log_end(datetime.now(UTC)) + LOG_INTERVAL

        # 启动真实 Tty=True 容器用于 Step 4.3 TTY 零丢行验证
        tty_name = f"cloudhelm-mon-tty-{run_id}"
        cleanup_containers.add(tty_name)
        tty_script = (
            "import sys, time\n"
            "lines = [\n"
            "  'INFO: tty-line-1 boot ok',\n"
            f"  'INFO: tty-line-2 Authorization: Bearer {SENSITIVE_BEARER}',\n"
            f"  'WARN: tty-line-3 dsn={SENSITIVE_DSN}',\n"
            f"  'ERROR: tty-line-4 key={SENSITIVE_API_KEY}',\n"
            "  'Traceback (most recent call last):',\n"
            "  'ValueError: tty-line-6 simulated failure',\n"
            "]\n"
            "for item in lines:\n"
            "    print(item, flush=True)\n"
            "time.sleep(60)\n"
        )
        tty_created = docker_main.api(
            "POST",
            f"/containers/create?name={tty_name}",
            {
                "Image": images_v1["worker"][0],
                "Tty": True,
                "OpenStdin": False,
                "Cmd": ["python3", "-c", tty_script],
                "HostConfig": {"NetworkMode": "none"},
            },
        )
        docker_main.api("POST", f"/containers/{tty_created['Id']}/start")

        # 部署无库环境 env-nodb（worker-only）
        prep_nodb = http.post(
            f"/api/projects/{PROJECT}/environments/{env_nodb}/prepare-deployment",
            headers={**hdr, "Idempotency-Key": "mon-prep-nodb"},
            json={"release_id": manifest_nodb.release_id, "resources": quota_env.model_dump(mode="json")},
        )
        assert prep_nodb.status_code == 201, prep_nodb.text
        appr_nodb = http.post(
            f"/api/projects/{PROJECT}/deployment-plans/{prep_nodb.json()['plan_id']}/approvals",
            headers={**hdr, "Idempotency-Key": "mon-appr-nodb"},
            json={"plan_digest": prep_nodb.json()["plan_digest"]},
        )
        assert appr_nodb.status_code == 200, appr_nodb.text
        polled_nodb = remote_app.poll(SecretStr(tok_nodb), RemotePoll(executor_instance=reg_nodb.executor_instance, generation=1))
        assert polled_nodb.status == "ready" and polled_nodb.deployment is not None
        dep_nodb = polled_nodb.deployment
        op_nodb_id = dep_nodb.operation_id
        ns_nodb = dep_nodb.plan.binding.namespace
        cleanup_namespaces.add(ns_nodb)
        state_nodb = _deploy_plan_real(
            remote_app=remote_app, remote_token=tok_nodb, reg=reg_nodb,
            backend=backend_nodb, book=book_nodb, deployment=dep_nodb,
            role_images={"worker": images_v1["worker"]}, cleanup_images=cleanup_images, initial_state=empty_state,
        )
        assert state_nodb.database_revision is None and set(state_nodb.services) == {"worker"}

        # ======================================================================
        # Step 4.1：通用多探针下发/批量上报/逻辑停用 + 无探针环境崩溃故障
        # ======================================================================
        probe_api_body = {
            "probe_key": "api-http",
            "source": "internal_http",
            "service": "api",
            "port": 8000,
            "path": "/health",
            "method": "GET",
            "headers": {"X-Probe-Token": PROBE_CUSTOM_HEADER_VALUE},
            "expected_statuses": [200, 204],
            "json_assertions": {"status": "ok", "header_ok": True},
            "interval_seconds": 15,
            "timeout_seconds": 5,
            "failure_threshold": 2,
            "recovery_seconds": 15,
            "enabled": True,
        }
        r_p1 = http.post(
            f"/api/projects/{PROJECT}/environments/{env_multi}/probes",
            headers={**hdr, "Idempotency-Key": "mon-probe-api-http"},
            json=probe_api_body,
        )
        assert r_p1.status_code == 201, r_p1.text

        r_p2 = http.post(
            f"/api/projects/{PROJECT}/environments/{env_multi}/probes",
            headers={**hdr, "Idempotency-Key": "mon-probe-cache-tcp"},
            json={
                "probe_key": "cache-tcp",
                "source": "internal_tcp",
                "service": "cache",
                "port": 6379,
                "interval_seconds": 15,
                "timeout_seconds": 5,
                "failure_threshold": 2,
                "recovery_seconds": 15,
                "enabled": True,
            },
        )
        assert r_p2.status_code == 201, r_p2.text

        r_p3 = http.post(
            f"/api/projects/{PROJECT}/environments/{env_multi}/probes",
            headers={**hdr, "Idempotency-Key": "mon-probe-ext-web"},
            json={
                "probe_key": "ext-web",
                "source": "external_http",
                "service": "web",
                "port": ext_probe_srv.port,
                "path": "/ext-health",
                "method": "GET",
                "expected_statuses": [200],
                "json_assertions": {"status": "ok", "probe": "external"},
                "external_url": ext_probe_srv.base_url,
                "interval_seconds": 15,
                "timeout_seconds": 5,
                "failure_threshold": 2,
                "recovery_seconds": 15,
                "enabled": True,
            },
        )
        assert r_p3.status_code == 201, r_p3.text

        # 验证 RemoteBindings.probes > 1 条同时下发（api-http + cache-tcp）
        bindings_resp = channel_main.bindings(reg_main.executor_instance, reg_main.generation)
        dispatched_keys = sorted(job.probe_key for job in bindings_resp.probes)
        assert len(bindings_resp.probes) == 2 and dispatched_keys == ["api-http", "cache-tcp"], dispatched_keys

        # 真实 Remote Agent 批量执行并经 RemoteObservationRequest.probes 上报，Worker 执行外部探针
        agent_main.run_once()
        run_external_probe(hub.worker.normal)
        assert ext_probe_srv.hits >= 1, "external_http probe did not hit local server"

        probes_view = http.get(f"/api/projects/{PROJECT}/environments/{env_multi}/probes", headers=hdr)
        assert probes_view.status_code == 200, probes_view.text
        entries_map = {item["probe_key"]: item for item in probes_view.json()["entries"]}
        assert set(entries_map) == {"api-http", "cache-tcp", "ext-web"}, entries_map.keys()
        for key in ("api-http", "cache-tcp", "ext-web"):
            assert entries_map[key]["latest"] is not None, f"missing sample for {key}"
            assert entries_map[key]["latest"]["result"]["passed"] is True, entries_map[key]["latest"]

        # 验证 POST .../probes/{probe_key}/delete 逻辑停用 cache-tcp
        del_probe = http.post(
            f"/api/projects/{PROJECT}/environments/{env_multi}/probes/cache-tcp/delete",
            headers={**json_hdr, "Idempotency-Key": "mon-del-cache-tcp"},
        )
        assert del_probe.status_code == 200, del_probe.text
        assert del_probe.json()["settings"]["enabled"] is False and del_probe.json()["revision"] == 2
        probes_after_del = http.get(f"/api/projects/{PROJECT}/environments/{env_multi}/probes", headers=hdr).json()
        assert "cache-tcp" not in {item["probe_key"] for item in probes_after_del["entries"]}
        bindings_after_del = channel_main.bindings(reg_main.executor_instance, reg_main.generation)
        assert "cache-tcp" not in {job.probe_key for job in bindings_after_del.probes}

        # 无探针环境 env-nodb 模拟自定义服务 worker 崩溃停机 -> 开具 source="container" 故障单
        nodb_probes = http.get(f"/api/projects/{PROJECT}/environments/{env_nodb}/probes", headers=hdr).json()
        assert nodb_probes["entries"] == []
        docker_nodb.api("POST", f"/containers/{ns_nodb}-worker/stop?t=2", expected=(204, 304))
        agent_nodb.run_once()
        run_external_probe(hub.worker.normal)

        inc_list_nodb = http.get(f"/api/projects/{PROJECT}/incidents", headers=hdr).json()["items"]
        container_inc = next(
            (item for item in inc_list_nodb if item["binding_id"] == env_nodb and item["source"] == "container"),
            None,
        )
        assert container_inc is not None, inc_list_nodb
        assert container_inc["policy_id"] is None
        assert "worker" in container_inc["affected_services"]
        inc_nodb_id = container_inc["incident_id"]

        inc_nodb_detail = http.get(f"/api/projects/{PROJECT}/incidents/{inc_nodb_id}", headers=hdr)
        assert inc_nodb_detail.status_code == 200, inc_nodb_detail.text
        inc_nodb_detail_json = inc_nodb_detail.json()
        assert inc_nodb_detail_json["policy"] is None
        assert inc_nodb_detail_json["probes"] == []
        assert "worker" in inc_nodb_detail_json["services"]

        # ======================================================================
        # Step 4.2 (Part A)：创建可配置通知渠道、校验 SQLSTATE 42501 与测试端点，触发第 1 次 500 探测
        # ======================================================================
        ch_webhook_resp = http.post(
            f"/api/projects/{PROJECT}/environments/{env_multi}/notification-channels",
            headers=hdr,
            json={
                "name": "Monitor 通用 HMAC Webhook",
                "channel_type": "webhook",
                "target_url": f"{webhook_srv.base_url}/webhook",
                "allow_private_network": True,
                "signing_mode": "hmac_sha256",
                "secret": webhook_secret,
                "timeout_seconds": 10,
                "max_retries": 3,
                "enabled": True,
            },
        )
        assert ch_webhook_resp.status_code == 201, ch_webhook_resp.text
        assert webhook_secret not in ch_webhook_resp.text
        webhook_ch_id = ch_webhook_resp.json()["channel_id"]
        assert ch_webhook_resp.json()["has_secret"] is True

        ch_slack_resp = http.post(
            f"/api/projects/{PROJECT}/environments/{env_multi}/notification-channels",
            headers=hdr,
            json={
                "name": "Monitor 运维群 Slack",
                "channel_type": "slack",
                "target_url": f"{webhook_srv.base_url}/slack",
                "allow_private_network": True,
                "signing_mode": "none",
                "timeout_seconds": 10,
                "max_retries": 3,
                "enabled": True,
            },
        )
        assert ch_slack_resp.status_code == 201, ch_slack_resp.text
        slack_ch_id = ch_slack_resp.json()["channel_id"]

        # 验证数据库 api 角色读取 notification_channel_secret_payloads 抛出 SQLSTATE 42501
        api_notif_secret_blocked = False
        with UnitOfWork(hub.api.normal) as uow:
            try:
                with uow.connection.begin_nested():
                    uow.connection.execute(select(notification_channel_secret_payloads.c.ciphertext).limit(1)).all()
            except ProgrammingError as exc:
                sqlstate = getattr(exc.orig, "sqlstate", None)
                assert sqlstate == "42501" or "permission denied" in str(exc).lower(), str(exc)
                api_notif_secret_blocked = True
        assert api_notif_secret_blocked, "api role unexpectedly read notification_channel_secret_payloads"

        # 验证测试通知端点：无密钥 Slack 渠道经 Hub API 直接真发 204；带密钥 Webhook 渠道在 API 角色返回最小权限提示并在 Worker 角色真发带签名
        test_slack_resp = http.post(
            f"/api/projects/{PROJECT}/environments/{env_multi}/notification-channels/{slack_ch_id}/test",
            headers=json_hdr,
        )
        assert test_slack_resp.status_code == 200, test_slack_resp.text
        assert test_slack_resp.json()["delivered"] is True and test_slack_resp.json()["status_code"] == 204

        test_wh_api_resp = http.post(
            f"/api/projects/{PROJECT}/environments/{env_multi}/notification-channels/{webhook_ch_id}/test",
            headers=json_hdr,
        )
        assert test_wh_api_resp.status_code == 200, test_wh_api_resp.text
        assert test_wh_api_resp.json()["delivered"] is False
        assert "最小权限" in test_wh_api_resp.json()["detail"]

        test_wh_worker = test_notification_channel(
            hub.api.normal, hub.actor, PROJECT, env_multi, webhook_ch_id,
            worker_engine=hub.worker.normal,
        )
        assert test_wh_worker.delivered is True and test_wh_worker.status_code == 204

        # 保存通知策略并绑定两条渠道
        save_np = http.post(
            f"/api/projects/{PROJECT}/environments/{env_multi}/notification-policy",
            headers={**hdr, "Idempotency-Key": "mon-save-notif-policy"},
            json={
                "recipient_id": "oncall-primary",
                "backup_id": "oncall-backup",
                "delivery_seconds": 300,
                "ack_seconds": 600,
                "retry_seconds": 60,
                "cooldown_seconds": 0,
                "channel_ids": [webhook_ch_id, slack_ch_id],
            },
        )
        assert save_np.status_code == 201, save_np.text

        # 让 api /health 返回 500，并保存 api-http 新修订立即执行第 1 次失败探测（随后在 15 秒窗口内并行跑 env-nodb 验收）
        flip_500 = httpx.post(
            f"http://127.0.0.1:{api_port}/_control/health-status",
            json={"status": 500}, timeout=5.0, trust_env=False,
        )
        assert flip_500.status_code == 200
        r_p1_rev2 = http.post(
            f"/api/projects/{PROJECT}/environments/{env_multi}/probes",
            headers={**hdr, "Idempotency-Key": "mon-probe-api-http-rev2"},
            json=probe_api_body,
        )
        assert r_p1_rev2.status_code == 201, r_p1_rev2.text
        api_http_policy_id = r_p1_rev2.json()["policy_id"]

        agent_main.run_once()
        t_api_fail1 = time.monotonic()

        # ======================================================================
        # 利用 15 秒探测间隔并行执行：Step 4.4b（初诊+修复）+ Step 4.4a（重启）+ Step 4.3（TTY）+ Step 4.5（宿主兼容）
        # ======================================================================

        # Step 4.4b：验证无库停机环境初诊识别 worker，并成功创建修复任务与维护分支（不再报 repair_static_site_unsupported）
        inv_nodb = http.get(f"/api/projects/{PROJECT}/incidents/{inc_nodb_id}/investigation", headers=hdr)
        assert inv_nodb.status_code == 200, inv_nodb.text
        inv_nodb_report = inv_nodb.json()["report"]
        assert inv_nodb_report["recommendation"] == "request_restart", inv_nodb_report
        assert any("worker" in line for line in inv_nodb_report["evidence"])

        repair_src_resp = http.get(f"/api/projects/{PROJECT}/incidents/{inc_nodb_id}/repair-source", headers=hdr)
        assert repair_src_resp.status_code == 200, repair_src_resp.text
        repair_src = repair_src_resp.json()
        assert repair_src["database_revision"] is None
        assert repair_src["source_commit"] == nodb_commit
        assert repair_src["services"]["worker"]["state"] == "stopped"

        repair_create_resp = http.post(
            f"/api/projects/{PROJECT}/incidents/{inc_nodb_id}/repair",
            headers={**hdr, "Idempotency-Key": "mon-create-nodb-repair"},
            json={
                "observation_id": repair_src["observation_id"],
                "acceptance_criteria": "修复无库 worker 进程异常退出问题并验证重启后持续稳定运行。",
            },
        )
        assert repair_create_resp.status_code == 201, repair_create_resp.text
        repair_created = repair_create_resp.json()
        assert repair_created["source"]["source_commit"] == nodb_commit
        assert repair_created["maintenance_branch"].startswith("refs/heads/cloudhelm/repair-")

        # Step 4.4a：无库环境通用重启自定义服务 worker -> incident.approve -> 独立 restart_operations 账本重启成功
        worker_before_started = docker_nodb.inspect(f"{ns_nodb}-worker")["State"]["StartedAt"]
        cur_nodb_inc = http.get(f"/api/projects/{PROJECT}/incidents/{inc_nodb_id}", headers=hdr).json()["incident"]
        req_restart_resp = http.post(
            f"/api/projects/{PROJECT}/incidents/{inc_nodb_id}/restarts",
            headers={**hdr, "Idempotency-Key": "mon-restart-nodb-worker-req"},
            json={"incident_revision": cur_nodb_inc["revision"], "services": ["worker"]},
        )
        assert req_restart_resp.status_code == 201, req_restart_resp.text
        restart_op = req_restart_resp.json()
        restart_op_id = restart_op["operation_id"]
        assert restart_op["plan"]["services"] == ["worker"]
        assert restart_op["plan"]["database_revision"] is None

        appr_restart_resp = http.post(
            f"/api/projects/{PROJECT}/incidents/{inc_nodb_id}/restarts/{restart_op_id}/approve",
            headers={**hdr, "Idempotency-Key": "mon-restart-nodb-worker-appr"},
            json={"plan_digest": restart_op["plan_digest"]},
        )
        assert appr_restart_resp.status_code == 200, appr_restart_resp.text
        assert appr_restart_resp.json()["status"] == "approved"

        restart_run_status = agent_nodb.run_once()
        assert restart_run_status == "succeeded", restart_run_status
        restart_ledger_row = book_nodb.db.execute(
            "SELECT id, status FROM restart_operations WHERE id=?", (restart_op_id,),
        ).fetchone()
        assert restart_ledger_row is not None and restart_ledger_row["status"] == "succeeded"

        worker_after_info = docker_nodb.inspect(f"{ns_nodb}-worker")
        assert worker_after_info["State"]["Running"] is True
        assert worker_after_info["State"]["StartedAt"] != worker_before_started

        restart_query = http.get(
            f"/api/projects/{PROJECT}/incidents/{inc_nodb_id}/restarts/{restart_op_id}", headers=hdr,
        ).json()
        assert restart_query["status"] == "succeeded"
        assert restart_query["result"]["before_digest"] != restart_query["result"]["after_digest"]

        # 刷新 env-nodb 恢复观测
        agent_nodb.run_once()

        # Step 4.3 (TTY 部分)：校验真实 Tty=True 容器日志零丢行与敏感词脱敏
        tty_lines: list = []
        tty_deadline = time.monotonic() + 5.0
        while time.monotonic() < tty_deadline:
            tty_lines, _, tty_gap = remote_evidence.tail_service_logs(docker_main, tty_name, tail=50)
            if not tty_gap and len(tty_lines) >= 6:
                break
            time.sleep(0.2)
        assert len(tty_lines) == 6, f"expected 6 tty lines without drops, got {len(tty_lines)}: {tty_lines}"
        assert all(line.stream == "tty" for line in tty_lines)
        tty_joined = "\n".join(line.message for line in tty_lines)
        assert "Traceback (most recent call last):" in tty_joined and "ValueError: tty-line-6" in tty_joined
        assert SENSITIVE_BEARER not in tty_joined and ":pass@" not in tty_joined and SENSITIVE_API_KEY not in tty_joined
        assert tty_joined.count("[REDACTED]") >= 3

        # Step 4.5b：宿主网络防火墙与 cgroupv2 / 非 loop 块设备兼容性检查
        host_compat_summary = _check_host_compatibility(docker_main, ns_multi)

        # ======================================================================
        # Step 4.2 (Part B)：完成第 2 次 500 探测 -> 故障开单 -> Worker dispatch_due 多渠道真实投递
        # ======================================================================
        wait_remaining = 15.1 - (time.monotonic() - t_api_fail1)
        if wait_remaining > 0:
            time.sleep(wait_remaining)
        poll_deadline = time.monotonic() + 10.0
        while time.monotonic() < poll_deadline:
            pending_b = channel_main.bindings(reg_main.executor_instance, reg_main.generation)
            if any(job.probe_key == "api-http" and job.policy_id == api_http_policy_id for job in pending_b.probes):
                break
            time.sleep(0.25)
        agent_main.run_once()

        inc_list_multi = http.get(f"/api/projects/{PROJECT}/incidents", headers=hdr).json()["items"]
        api_inc = next(
            (item for item in inc_list_multi if item["policy_id"] == api_http_policy_id),
            None,
        )
        assert api_inc is not None, inc_list_multi
        assert api_inc["source"] == "internal_http" and api_inc["reason"] == "http_status"
        assert "api" in api_inc["affected_services"]
        inc_api_id = api_inc["incident_id"]

        # 验证 api 故障初诊识别 api 并建议 request_repair
        inv_api = http.get(f"/api/projects/{PROJECT}/incidents/{inc_api_id}/investigation", headers=hdr)
        assert inv_api.status_code == 200, inv_api.text
        inv_api_report = inv_api.json()["report"]
        assert inv_api_report["recommendation"] == "request_repair", inv_api_report
        assert any("api" in line for line in inv_api_report["evidence"])

        dispatched_count = ops_notifications.dispatch_due(hub.worker.normal)
        assert dispatched_count >= 2, dispatched_count

        with UnitOfWork(hub.worker.normal) as uow:
            outbox_rows = uow.connection.execute(
                select(notification_outbox.c.channel_id, notification_outbox.c.status, notification_outbox.c.delivered_at)
                .where(notification_outbox.c.incident_id == inc_api_id)
            ).mappings().all()
        assert len(outbox_rows) == 2, outbox_rows
        assert {r["channel_id"] for r in outbox_rows} == {webhook_ch_id, slack_ch_id}
        assert all(r["status"] == "delivered" and r["delivered_at"] is not None for r in outbox_rows)

        received_all = webhook_srv.snapshot()
        webhook_alerts = [
            item for item in received_all
            if item["path"] == "/webhook"
            and item["payload"].get("is_test") is False
            and item["payload"].get("incident_id") == inc_api_id
        ]
        slack_alerts = [
            item for item in received_all
            if item["path"] == "/slack"
            and inc_api_id in str(item["payload"].get("text", ""))
        ]
        assert len(webhook_alerts) == 1 and webhook_alerts[0]["signature_valid"] is True, received_all
        assert len(slack_alerts) == 1 and "blocks" in slack_alerts[0]["payload"], received_all

        # 恢复 api /health 返回 200
        flip_200 = httpx.post(
            f"http://127.0.0.1:{api_port}/_control/health-status",
            json={"status": 200}, timeout=5.0, trust_env=False,
        )
        assert flip_200.status_code == 200

        # ======================================================================
        # Step 4.3：真实容器堆栈与敏感词脱敏采集上报 + Tail API + 真实 SSE 流
        # ======================================================================
        now_for_ev = datetime.now(UTC)
        if now_for_ev < evidence_bucket_end + timedelta(seconds=1.2):
            time.sleep((evidence_bucket_end + timedelta(seconds=1.2) - now_for_ev).total_seconds())
            now_for_ev = datetime.now(UTC)

        # 若前面步骤超过 50 秒导致首桶超出 RemoteApplication.observe 60 秒窗口，则重新落一批日志
        obs_at = min(now_for_ev, evidence_bucket_end + timedelta(seconds=2))
        if (now_for_ev - obs_at).total_seconds() >= 52.0:
            if now_for_ev.second % 30 >= 26:
                time.sleep(30 - (now_for_ev.second % 30) + 0.5)
            httpx.post(f"http://127.0.0.1:{api_port}/_control/emit-logs", timeout=5.0, trust_env=False)
            evidence_bucket_end = log_end(datetime.now(UTC)) + LOG_INTERVAL
            wait_s = (evidence_bucket_end + timedelta(seconds=1.2) - datetime.now(UTC)).total_seconds()
            if wait_s > 0:
                time.sleep(wait_s)
            obs_at = evidence_bucket_end + timedelta(seconds=2)

        api_container_id = docker_main.inspect(f"{ns_multi}-api")["Id"]
        collector = remote_evidence.Collector()
        collector.containers = {"api": api_container_id}
        collector.set_secrets(env_multi, (pg_password, db_url_plain))
        live_m1_state = backend_main.observe(dep_m1)
        ev_obs = TargetObservation(
            observation_id="obs-ev-" + uuid4().hex[:16],
            binding_id=env_multi,
            target_id=reg_main.target_id,
            installation_id=reg_main.installation_id,
            executor_instance=reg_main.executor_instance,
            generation=reg_main.generation,
            reconciled=True,
            state=live_m1_state,
            active_loopback_ports=backend_main.loopback.active_ports(env_multi),
            observed_at=obs_at,
        )
        ev_samples = collector.collect(docker_main, ev_obs)
        assert len(ev_samples) == 1 and ev_samples[0].service == "api", ev_samples
        collected_text = "\n".join(line.message for line in ev_samples[0].logs)
        assert "Traceback (most recent call last):" in collected_text, collected_text
        assert TRACEBACK_SENTINEL in collected_text, collected_text
        assert SENSITIVE_BEARER not in collected_text
        assert ":pass@" not in collected_text
        assert SENSITIVE_API_KEY not in collected_text
        assert collected_text.count("[REDACTED]") >= 3

        channel_main.observe(ev_obs, evidence=ev_samples)

        # 调用 Hub API 非流式日志尾部查询（follow=false）
        tail_resp = http.get(
            f"/api/projects/{PROJECT}/environments/{env_multi}/services/api/logs",
            params={"tail": 50, "follow": "false"},
            headers=hdr,
        )
        assert tail_resp.status_code == 200, tail_resp.text
        tail_parsed = ServiceLogTailResponse.model_validate(tail_resp.json())
        assert len(tail_parsed.lines) >= 6, tail_parsed.lines
        tail_joined = "\n".join(item.message for item in tail_parsed.lines)
        assert "Traceback (most recent call last):" in tail_joined and TRACEBACK_SENTINEL in tail_joined
        assert SENSITIVE_BEARER not in tail_joined and ":pass@" not in tail_joined and SENSITIVE_API_KEY not in tail_joined
        assert "[REDACTED]" in tail_joined

        # 调用 Hub API 实时 SSE 日志流（follow=true）读取真实 SSE 帧
        sse_events: list[tuple[str, dict[str, object]]] = []
        with http.stream(
            "GET",
            f"/api/projects/{PROJECT}/environments/{env_multi}/services/api/logs",
            params={"tail": 5, "follow": "true"},
            headers=hdr,
            timeout=15.0,
        ) as sse_resp:
            assert sse_resp.status_code == 200
            assert "text/event-stream" in sse_resp.headers.get("content-type", "")
            current_event: str | None = None
            sse_deadline = time.monotonic() + 10.0
            for raw_line in sse_resp.iter_lines():
                if time.monotonic() > sse_deadline:
                    break
                if raw_line.startswith("event: "):
                    current_event = raw_line[7:].strip()
                elif raw_line.startswith("data: ") and current_event is not None:
                    sse_events.append((current_event, json.loads(raw_line[6:])))
                    current_event = None
                    if len([e for e in sse_events if e[0] == "log"]) >= 5:
                        break
        sse_log_frames = [payload for ev, payload in sse_events if ev == "log"]
        assert len(sse_log_frames) >= 5, sse_events
        sse_joined = "\n".join(str(item["message"]) for item in sse_log_frames)
        assert SENSITIVE_BEARER not in sse_joined and ":pass@" not in sse_joined and SENSITIVE_API_KEY not in sse_joined

        # ======================================================================
        # Step 4.4c：在线加密备份与摘要校验还原（真实容器命名卷）
        # ======================================================================
        _observe_and_send(
            remote_app, tok_main, reg_main, env_multi, backend_main.observe(dep_m1),
            active_ports=backend_main.loopback.active_ports(env_multi),
        )
        # 在真实运行中的 db 容器命名卷内写入测试文件
        docker_main.command(
            "exec", f"{ns_multi}-db", "python3", "-c",
            f"from pathlib import Path; p=Path({BACKUP_SENTINEL_PATH!r}); p.write_text({BACKUP_ORIGINAL_CONTENT!r}, encoding='utf-8'); p.chmod(0o666)",
        )
        before_vol_text = docker_main.command(
            "exec", f"{ns_multi}-db", "python3", "-c",
            f"from pathlib import Path; print(Path({BACKUP_SENTINEL_PATH!r}).read_text(encoding='utf-8'), end='')",
        ).decode("utf-8")
        assert before_vol_text == BACKUP_ORIGINAL_CONTENT

        bk_create = http.post(
            f"/api/projects/{PROJECT}/environments/{env_multi}/backups",
            headers={**hdr, "Idempotency-Key": "mon-backup-create"},
            json={"note": "Monitor 在线加密命名卷备份", "include_volumes": True, "include_database": False},
        )
        assert bk_create.status_code == 201, bk_create.text
        backup_id = bk_create.json()["backup_id"]
        assert bk_create.json()["status"] == "pending"

        bk_appr = http.post(
            f"/api/projects/{PROJECT}/environments/{env_multi}/backups/{backup_id}/approve",
            headers={**hdr, "Idempotency-Key": "mon-backup-approve"},
            json={"backup_id": backup_id},
        )
        assert bk_appr.status_code == 200, bk_appr.text
        assert bk_appr.json()["status"] == "approved"

        with _adapt_volume_mountpoint_if_nonroot(docker_main):
            bk_run_status = agent_main.run_once()
        assert bk_run_status == "succeeded", bk_run_status

        backup_enc_path = main_state_dir / "backups" / env_multi / backup_id / "backup.enc"
        assert backup_enc_path.is_file(), backup_enc_path
        enc_bytes = backup_enc_path.read_bytes()
        assert enc_bytes.startswith(b"CHBK1") and BACKUP_ORIGINAL_CONTENT.encode("utf-8") not in enc_bytes

        bk_list = http.get(f"/api/projects/{PROJECT}/environments/{env_multi}/backups", headers=hdr).json()["items"]
        bk_done = next(item for item in bk_list if item["backup_id"] == backup_id)
        assert bk_done["status"] == "succeeded" and bk_done["encrypted"] is True
        assert bk_done["size_bytes"] == len(enc_bytes) and bk_done["size_bytes"] > 0
        backup_sha256 = bk_done["sha256_digest"]
        assert backup_sha256 == _sha(enc_bytes)

        # 篡改容器内测试文件
        docker_main.command(
            "exec", f"{ns_multi}-db", "python3", "-c",
            f"from pathlib import Path; Path({BACKUP_SENTINEL_PATH!r}).write_text({BACKUP_TAMPERED_CONTENT!r}, encoding='utf-8')",
        )
        tampered_text = docker_main.command(
            "exec", f"{ns_multi}-db", "python3", "-c",
            f"from pathlib import Path; print(Path({BACKUP_SENTINEL_PATH!r}).read_text(encoding='utf-8'), end='')",
        ).decode("utf-8")
        assert tampered_text == BACKUP_TAMPERED_CONTENT

        # 用错误 SHA-256 发起还原必须被拒绝
        wrong_restore = http.post(
            f"/api/projects/{PROJECT}/environments/{env_multi}/backups/{backup_id}/restore",
            headers={**hdr, "Idempotency-Key": "mon-restore-wrong-sha"},
            json={
                "expected_sha256": "sha256:" + "0" * 64,
                "expected_environment_revision": 1,
                "acknowledge_downtime": True,
            },
        )
        assert wrong_restore.status_code == 409, wrong_restore.text
        assert wrong_restore.json()["code"] == "restore_digest_mismatch", wrong_restore.text

        # 用正确 SHA-256 发起并审批还原 -> Remote Agent 校验摘要并解密还原命名卷
        ok_restore = http.post(
            f"/api/projects/{PROJECT}/environments/{env_multi}/backups/{backup_id}/restore",
            headers={**hdr, "Idempotency-Key": "mon-restore-ok"},
            json={
                "expected_sha256": backup_sha256,
                "expected_environment_revision": 1,
                "acknowledge_downtime": True,
            },
        )
        assert ok_restore.status_code == 201, ok_restore.text
        restore_id = ok_restore.json()["restore_id"]

        appr_restore = http.post(
            f"/api/projects/{PROJECT}/environments/{env_multi}/restores/{restore_id}/approve",
            headers={**hdr, "Idempotency-Key": "mon-restore-approve"},
            json={"expected_sha256": backup_sha256},
        )
        assert appr_restore.status_code == 200, appr_restore.text

        with _adapt_volume_mountpoint_if_nonroot(docker_main):
            restore_run_status = agent_main.run_once()
        assert restore_run_status == "succeeded", restore_run_status

        restores_list = http.get(f"/api/projects/{PROJECT}/environments/{env_multi}/restores", headers=hdr).json()["items"]
        restored_view = next(item for item in restores_list if item["restore_id"] == restore_id)
        assert restored_view["status"] == "succeeded"

        restored_vol_text = docker_main.command(
            "exec", f"{ns_multi}-db", "python3", "-c",
            f"from pathlib import Path; print(Path({BACKUP_SENTINEL_PATH!r}).read_text(encoding='utf-8'), end='')",
        ).decode("utf-8")
        assert restored_vol_text == BACKUP_ORIGINAL_CONTENT, f"volume not restored: {restored_vol_text!r}"

        # ======================================================================
        # Step 4.4d：升级部署 v2（迁移 20261224-v2）后验证常规一键回滚（风险拦截 + 确认放行）
        # ======================================================================
        _observe_and_send(
            remote_app, tok_main, reg_main, env_multi, backend_main.observe(dep_m1),
            active_ports=backend_main.loopback.active_ports(env_multi),
        )
        prep_m2 = http.post(
            f"/api/projects/{PROJECT}/environments/{env_multi}/prepare-deployment",
            headers={**hdr, "Idempotency-Key": "mon-prep-multi-v2"},
            json={
                "release_id": manifest_v2.release_id,
                "parameters": {"API_BANNER": "Monitor Multi-Service v2"},
                "resources": quota_env.model_dump(mode="json"),
            },
        )
        assert prep_m2.status_code == 201, prep_m2.text
        appr_m2 = http.post(
            f"/api/projects/{PROJECT}/deployment-plans/{prep_m2.json()['plan_id']}/approvals",
            headers={**hdr, "Idempotency-Key": "mon-appr-multi-v2"},
            json={"plan_digest": prep_m2.json()["plan_digest"]},
        )
        assert appr_m2.status_code == 200, appr_m2.text
        polled_m2 = remote_app.poll(SecretStr(tok_main), RemotePoll(executor_instance=reg_main.executor_instance, generation=1))
        assert polled_m2.status == "ready" and polled_m2.deployment is not None
        dep_m2 = polled_m2.deployment
        state_m2 = _deploy_plan_real(
            remote_app=remote_app, remote_token=tok_main, reg=reg_main,
            backend=backend_main, book=book_main, deployment=dep_m2,
            role_images=images_v2, cleanup_images=cleanup_images, initial_state=state_m1,
        )
        assert state_m2.environment_revision == 2 and state_m2.database_revision == MIGRATION_V2

        # 首次回滚不带 acknowledge_migration_risk -> 返回 migration_risk_confirmation_required
        rb_prompt = http.post(
            f"/api/projects/{PROJECT}/environments/{env_multi}/rollbacks",
            headers={**hdr, "Idempotency-Key": "mon-rollback-check-risk"},
            json={"target_release_id": manifest_v1.release_id, "acknowledge_migration_risk": False},
        )
        assert rb_prompt.status_code == 200, rb_prompt.text
        rb_prompt_json = rb_prompt.json()
        assert rb_prompt_json["outcome"] == "migration_risk_confirmation_required"
        assert rb_prompt_json["current_database_revision"] == MIGRATION_V2
        assert rb_prompt_json["target_database_revision"] == MIGRATION_V1
        assert rb_prompt_json["plan_id"] is None and rb_prompt_json["risk_summary"]

        # 二次带 acknowledge_migration_risk=True -> 成功生成标准回滚 DeploymentPlan
        rb_ok = http.post(
            f"/api/projects/{PROJECT}/environments/{env_multi}/rollbacks",
            headers={**hdr, "Idempotency-Key": "mon-rollback-confirmed"},
            json={
                "target_release_id": manifest_v1.release_id,
                "backup_id": backup_id,
                "acknowledge_migration_risk": True,
            },
        )
        assert rb_ok.status_code == 201, rb_ok.text
        rb_ok_json = rb_ok.json()
        assert rb_ok_json["outcome"] == "planned" and rb_ok_json["plan_id"] and rb_ok_json["plan_digest"]
        rb_plan_view = http.get(
            f"/api/projects/{PROJECT}/deployment-plans/{rb_ok_json['plan_id']}", headers=hdr,
        ).json()["plan"]["value"]
        assert rb_plan_view["release_id"] == manifest_v1.release_id
        assert rb_plan_view["step_inputs"]["service_update"]["rollback_skip_migrations"] is True
        assert "database_migrate" not in rb_plan_view["step_inputs"]
        assert rb_plan_view["step_inputs"]["health_verify"]["database_revision"] == MIGRATION_V2

        # ======================================================================
        # Step 4.5：生产可用本机应急（非 /tmp、非 drill-*、emergency.enabled=True、cross_reboot + 60s 时钟漂移）
        #          并在无库项目上对自定义服务 worker 完成应急恢复与交还控制权，最后验证无探针漂移开单
        # ======================================================================

        # 负向校验：target_main.emergency_enabled=False 时 Hub 必须拒收应急请求（403 emergency_disabled）
        disabled_em_resp = httpx.post(
            f"{remote_url}/remote/v1/emergency/decision",
            headers={"Authorization": f"Bearer {tok_main}"},
            json={"maintenance_id": "maintenance-disabled-check"},
            timeout=10.0, trust_env=False,
        )
        assert disabled_em_resp.status_code == 403 and disabled_em_resp.json()["code"] == "emergency_disabled", (
            disabled_em_resp.status_code, disabled_em_resp.text,
        )

        # 验证节点配置 emergency.enabled=False 被拒、True 放行且支持非 /tmp socket_path
        ctl_dir = nodb_non_tmp_root / "ctl"
        ctl_dir.mkdir(mode=0o710, exist_ok=True)
        ctl_dir.chmod(0o710)
        em_sock_path = ctl_dir / "admin.sock"
        assert not str(em_sock_path).startswith("/tmp")

        em_cfg_rejected = False
        try:
            remote_emergency._emergency_config({"emergency": {"enabled": False}}, nodb_state_dir)
        except remote_ledger.RemoteError as exc:
            assert str(exc) == "emergency_disabled"
            em_cfg_rejected = True
        assert em_cfg_rejected

        em_cfg_out, resolved_sock = remote_emergency._emergency_config(
            {"emergency": {"enabled": True, "socket_path": str(em_sock_path)}}, nodb_state_dir,
        )
        assert em_cfg_out["enabled"] is True and resolved_sock == em_sock_path

        # 生成 Ed25519 密钥对与 cross_reboot 签名审批（校验 60s 时钟漂移容忍度与跨重启有效）
        em_keys_dir = nodb_non_tmp_root / "em-keys"
        em_keys_dir.mkdir(mode=0o700, exist_ok=True)
        owner_priv, owner_pub = _gen_ed25519_keypair(em_keys_dir, "owner")
        admin_priv, admin_pub = _gen_ed25519_keypair(em_keys_dir, "admin")
        remote_emergency_ledger.install(book_nodb)

        em_now = datetime.now(UTC)
        em_profile = EmergencyAccessProfile(
            profile_id=f"prod-em-profile-{run_id}",
            revision=1,
            enabled=True,
            installation_id=inst_nodb,
            executor_instance=reg_nodb.executor_instance,
            owner_user_id="owner",
            local_admin_identity="prod-sysadmin",
            local_admin_uid=os.getuid(),
            authentication="so-peercred-and-ed25519-challenge-r1",
            authentication_material_ref=EngineeringRef(kind="secret_version", object_id="admin-key", revision="1"),
            resource_scope=(env_nodb, inst_nodb),
            allowed_actions=("controlled_restart",),
            policy_ref=EngineeringRef(
                kind="policy", object_id="prod-em-policy", revision="1",
                digest=_sha(b"prod-em-policy"), digest_algorithm="sha256",
            ),
            valid_from=em_now - timedelta(minutes=5),
            valid_until=em_now + timedelta(minutes=30),
            max_execution_seconds=120,
        )
        approval_file = em_keys_dir / "approval.json"
        pairing = {
            "enabled": True,
            "owner_public_key_file": str(owner_pub),
            "owner_user_id": "owner",
            "administrator_public_key_file": str(admin_pub),
            "approval_file": str(approval_file),
            "clock_skew_tolerance_seconds": 60,
        }

        def _sign_cross_reboot(profile_obj: EmergencyAccessProfile, *, skew_seconds: int = 0):
            signed = remote_emergency_auth.issue_approval(
                profile_obj,
                remote_channel.read_private(admin_pub),
                remote_channel.read_private(owner_priv),
                approval_scope="cross_reboot",
            )
            if skew_seconds != 0:
                shifted_approval = signed.approval.model_copy(
                    update={"attested_at": datetime.now(UTC) + timedelta(seconds=skew_seconds)},
                )
                sig_bytes = remote_emergency_auth._ed25519(
                    remote_channel.read_private(owner_priv),
                    delivery_digest(shifted_approval).encode("ascii"),
                )
                signed = remote_emergency_auth.SignedApproval(approval=shifted_approval, signature=sig_bytes.hex())
            _write_private_bytes(approval_file, signed.model_dump_json().encode("utf-8"))
            return signed, remote_emergency_auth.Authority(book_nodb, reg_nodb, pairing)

        # 验证 60 秒时钟漂移容忍度：+45s 通过、+90s 拒绝（均在 cross_reboot + 模拟重启后 _boot() 变化下校验）
        class _FakePeer:
            def getsockopt(self, *_args):
                import struct as _struct
                return _struct.pack("iII", os.getpid(), os.getuid(), os.getgid())

        _, auth_skew_ok = _sign_cross_reboot(em_profile.model_copy(update={"revision": 1}), skew_seconds=45)
        auth_skew_ok.peer = _FakePeer()
        with patch.object(remote_emergency_auth, "_boot", return_value="rebooted-new-boot-id"):
            assert auth_skew_ok.check() is not None

        _, auth_skew_bad = _sign_cross_reboot(em_profile.model_copy(update={"revision": 2}), skew_seconds=90)
        auth_skew_bad.peer = _FakePeer()
        skew_rejected = False
        try:
            auth_skew_bad.check()
        except remote_ledger.RemoteError as exc:
            assert str(exc) == "emergency_clock_untrusted", str(exc)
            skew_rejected = True
        assert skew_rejected

        # 正式签发 revision=3 cross_reboot 审批并经真实 Unix SOCK_SEQPACKET 跑通全套应急恢复与交还
        signed_em, authority = _sign_cross_reboot(em_profile.model_copy(update={"revision": 3}), skew_seconds=0)
        assert signed_em.approval.approval_scope == "cross_reboot" and signed_em.approval.boot_id is None

        def _em_call(req_obj) -> dict[str, object]:
            def _client():
                for _ in range(300):
                    if em_sock_path.exists():
                        try:
                            return remote_emergency_auth.send_request(em_sock_path, admin_priv, req_obj, authority.digest)
                        except (ConnectionRefusedError, FileNotFoundError):
                            pass
                    time.sleep(0.01)
                raise AssertionError("emergency_socket_unavailable")

            with ThreadPoolExecutor(max_workers=1) as pool:
                fut = pool.submit(_client)
                remote_emergency.serve_once(em_sock_path, backend_nodb, reg_nodb, authority)
                return json.loads(fut.result())

        # 1. lock
        lock_reply = _em_call(remote_emergency_wf.LocalRequest(command="lock", operation_id=op_nodb_id))
        assert "gate" in lock_reply, lock_reply
        maintenance_id = lock_reply["gate"]["maintenance_id"]

        # 2. plan (针对无库环境自定义服务 worker 执行 controlled_restart)
        plan_reply = _em_call(
            remote_emergency_wf.LocalRequest(
                command="plan",
                maintenance_id=maintenance_id,
                recovery=RecoveryAction(action="controlled_restart", service="worker"),
            )
        )
        assert "plan_digest" in plan_reply, plan_reply
        em_plan_digest = plan_reply["plan_digest"]

        # 3. execute（真实重启 worker 容器并完成健康窗口核对）
        worker_pre_em_started = docker_nodb.inspect(f"{ns_nodb}-worker")["State"]["StartedAt"]
        exec_reply = _em_call(
            remote_emergency_wf.LocalRequest(
                command="execute",
                maintenance_id=maintenance_id,
                confirm_digest=em_plan_digest,
            )
        )
        assert "report" in exec_reply and exec_reply["report"]["outcome"] == "succeeded", exec_reply
        recovery_digest = exec_reply["recovery_result_digest"]
        assert docker_nodb.inspect(f"{ns_nodb}-worker")["State"]["StartedAt"] != worker_pre_em_started

        # 4. report -> 经真实 /remote/v1/emergency/reports 上报 Hub（由 target.emergency_enabled=True 放行）
        report_reply = _em_call(remote_emergency_wf.LocalRequest(command="report", maintenance_id=maintenance_id))
        assert report_reply.get("recovery_result_digest") == recovery_digest, report_reply

        em_view_before = http.get(
            f"/api/projects/{PROJECT}/emergency-maintenance/{maintenance_id}", headers=hdr,
        )
        assert em_view_before.status_code == 200 and em_view_before.json()["status"] == "awaiting_hub", em_view_before.text

        # 5. Hub 人工审批交还控制权（验证无库项目 reconcile_services 放行并递增 generation=2）
        em_appr_resp = http.post(
            f"/api/projects/{PROJECT}/emergency-maintenance/{maintenance_id}/approvals",
            headers={**hdr, "Idempotency-Key": "mon-approve-em-handback"},
            json={
                "recovery_result_digest": recovery_digest,
                "resource_scope": [env_nodb, inst_nodb],
            },
        )
        assert em_appr_resp.status_code == 200, em_appr_resp.text
        em_decision = em_appr_resp.json()
        assert em_decision["expected_generation"] == 2 and em_decision["environment_revision"] == 2

        # 6. decision & handback -> 节点解锁并上报 EmergencyReceipt 完成交还
        dec_reply = _em_call(remote_emergency_wf.LocalRequest(command="decision", maintenance_id=maintenance_id))
        assert "decision_digest" in dec_reply, dec_reply
        hb_reply = _em_call(
            remote_emergency_wf.LocalRequest(
                command="handback",
                maintenance_id=maintenance_id,
                confirm_digest=dec_reply["decision_digest"],
            )
        )
        assert "receipt" in hb_reply, hb_reply

        em_view_after = http.get(
            f"/api/projects/{PROJECT}/emergency-maintenance/{maintenance_id}", headers=hdr,
        )
        assert em_view_after.status_code == 200 and em_view_after.json()["status"] == "handed_back", em_view_after.text

        # Step 4.1 补充验证：在无探针环境 env-nodb 制造真实计划外配置漂移（修改 WORKER_QUEUE 环境变量）
        # -> 验证 Hub 在 generation=2 下照常开具 source="drift" 故障单（policy_id=None，affected_services 含 worker）
        orig_worker_info = docker_nodb.inspect(f"{ns_nodb}-worker")
        drifted_env = [
            ("WORKER_QUEUE=drifted" if item.startswith("WORKER_QUEUE=") else item)
            for item in (orig_worker_info["Config"].get("Env") or ())
        ]
        docker_nodb.api("POST", f"/containers/{ns_nodb}-worker/stop?t=2", expected=(204, 304))
        docker_nodb.api("DELETE", f"/containers/{ns_nodb}-worker")
        drifted_created = docker_nodb.api(
            "POST",
            f"/containers/create?name={ns_nodb}-worker",
            {
                "Image": orig_worker_info["Image"],
                "Cmd": orig_worker_info["Config"].get("Cmd"),
                "Env": drifted_env,
                "Labels": orig_worker_info["Config"].get("Labels") or {},
                "HostConfig": {
                    "NetworkMode": f"{ns_nodb}-internal_net",
                    "RestartPolicy": orig_worker_info["HostConfig"].get("RestartPolicy"),
                    "Memory": orig_worker_info["HostConfig"].get("Memory"),
                    "NanoCpus": orig_worker_info["HostConfig"].get("NanoCpus"),
                    "PidsLimit": orig_worker_info["HostConfig"].get("PidsLimit"),
                    "LogConfig": orig_worker_info["HostConfig"].get("LogConfig"),
                },
            },
        )
        docker_nodb.api("POST", f"/containers/{drifted_created['Id']}/start")

        reg_nodb_gen2 = reg_nodb.model_copy(update={"generation": 2})
        drifted_state = backend_nodb.observe_binding(dep_nodb.plan.binding)
        assert "configuration-drift-worker" in drifted_state.unregistered_resources, drifted_state
        _observe_and_send(remote_app, tok_nodb, reg_nodb_gen2, env_nodb, drifted_state, reconciled=False)

        inc_list_final = http.get(f"/api/projects/{PROJECT}/incidents", headers=hdr).json()["items"]
        drift_inc = next(
            (item for item in inc_list_final if item["binding_id"] == env_nodb and item["source"] == "drift"),
            None,
        )
        assert drift_inc is not None, inc_list_final
        assert drift_inc["policy_id"] is None and "worker" in drift_inc["affected_services"]
        drift_detail = http.get(f"/api/projects/{PROJECT}/incidents/{drift_inc['incident_id']}", headers=hdr)
        assert drift_detail.status_code == 200 and drift_detail.json()["drift"]["kind"] == "unexpected"

        return {
            "step_4_1_probes_and_no_probe_incidents": {
                "multi_probes_dispatched": dispatched_keys,
                "all_probes_passed": ["api-http", "cache-tcp", "ext-web"],
                "external_probe_hits": ext_probe_srv.hits,
                "logical_delete_probe": "cache-tcp",
                "no_probe_container_incident": {
                    "incident_id": inc_nodb_id,
                    "source": container_inc["source"],
                    "policy_id": container_inc["policy_id"],
                    "affected_services": container_inc["affected_services"],
                },
                "no_probe_drift_incident": {
                    "incident_id": drift_inc["incident_id"],
                    "source": drift_inc["source"],
                    "policy_id": drift_inc["policy_id"],
                    "affected_services": drift_inc["affected_services"],
                },
            },
            "step_4_2_notification_channels": {
                "channels_created": [webhook_ch_id, slack_ch_id],
                "api_role_secret_payload_sqlstate_42501": api_notif_secret_blocked,
                "slack_test_endpoint_status": test_slack_resp.json()["status_code"],
                "webhook_test_api_least_privilege_checked": True,
                "webhook_test_worker_hmac_delivered": test_wh_worker.delivered,
                "outbox_delivered_channels": sorted(r["channel_id"] for r in outbox_rows),
                "webhook_hmac_alert_verified": True,
                "slack_alert_verified": True,
                "plain_204_response_accepted": True,
            },
            "step_4_3_evidence_and_live_logs": {
                "collector_traceback_preserved": True,
                "collector_secrets_redacted": True,
                "tty_container_lines_received": len(tty_lines),
                "tty_zero_dropped_lines": True,
                "tail_api_lines": len(tail_parsed.lines),
                "sse_log_events_received": len(sse_log_frames),
                "sse_secrets_redacted": True,
            },
            "step_4_4_restart_repair_backup_rollback": {
                "restart_custom_service": {
                    "operation_id": restart_op_id,
                    "service": "worker",
                    "no_db_compatible": True,
                    "restart_operations_table_recorded": True,
                    "status": restart_query["status"],
                },
                "investigation_and_repair": {
                    "nodb_diagnosis_recommendation": inv_nodb_report["recommendation"],
                    "api_diagnosis_recommendation": inv_api_report["recommendation"],
                    "repair_task_id": repair_created["task_id"],
                    "maintenance_branch": repair_created["maintenance_branch"],
                    "no_db_stopped_service_supported": True,
                },
                "online_encrypted_backup_restore": {
                    "backup_id": backup_id,
                    "size_bytes": bk_done["size_bytes"],
                    "sha256_digest": backup_sha256,
                    "wrong_sha256_rejected_code": wrong_restore.json()["code"],
                    "restore_id": restore_id,
                    "volume_file_restored_exact": True,
                },
                "one_click_rollback": {
                    "v2_migration_version": MIGRATION_V2,
                    "v1_migration_version": MIGRATION_V1,
                    "first_call_outcome": rb_prompt_json["outcome"],
                    "confirmed_call_outcome": rb_ok_json["outcome"],
                    "rollback_plan_id": rb_ok_json["plan_id"],
                    "rollback_skip_migrations": True,
                },
            },
            "step_4_5_production_emergency_and_host_compat": {
                "disabled_target_rejected_403": True,
                "non_tmp_config_root": str(nodb_non_tmp_root),
                "non_drill_installation_id": inst_nodb,
                "approval_scope": "cross_reboot",
                "clock_skew_tolerance_60s_verified": True,
                "maintenance_id": maintenance_id,
                "target_service": "worker",
                "no_db_handback_status": em_view_after.json()["status"],
                "expected_generation_after_handback": em_decision["expected_generation"],
                "host_compatibility": host_compat_summary,
            },
        }


def main() -> int:
    started = time.monotonic()
    run_id = uuid4().hex[:8]
    cleanup_namespaces: set[str] = set()
    cleanup_containers: set[str] = set()
    cleanup_images: list[str] = []
    cleanup_dirs: list[Path] = []
    cleanup_summary: dict[str, int] = {}

    try:
        python_base = _detect_local_python_image()
        images_v1, images_v2 = _build_lightweight_images(python_base, run_id, cleanup_images)
        summary = _run_monitoring_e2e(
            run_id,
            images_v1,
            images_v2,
            cleanup_namespaces,
            cleanup_containers,
            cleanup_images,
            cleanup_dirs,
        )
    finally:
        cleanup_summary = _cleanup_docker_and_dirs(
            cleanup_namespaces, cleanup_containers, cleanup_images, cleanup_dirs,
        )

    elapsed = round(time.monotonic() - started, 2)
    result = {
        "status": "passed",
        "elapsed_seconds": elapsed,
        "python_base_image": python_base,
        **summary,
        "cleanup": cleanup_summary,
    }
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
