"""通用 Compose 发布端到端自动验证脚本（WSL Ubuntu-24.04 + 真实 PostgreSQL + 真实 Docker）。

完整覆盖通用 Compose 发布与运行的 7 项验收目标：
1. Compose r3 全特性编译与校验（5 服务、多网络、deploy.resources.limits、tmpfs mode=1777、
   shm_size、dns_opt、stop_grace_period、extra_hosts、labels、expose、init、列表/标量/空串 env、
   ${VAR:-default}、复合插值、字符串 command、非敏感名豁免、多服务共享槽位、file 密钥与 config_files）。
2. 动态发布前验收（build_validation_configuration + _LocalBackend 合成）与通用命令迁移
   （services/remote-agent/migration.py 隔离容器运行自定义 command + version_command，返回非 Alembic
   版本号 20261224-go-001，不校验 PG 16 或 Alembic 1.20.0）。
3. 非 root (UID 10001) 只读机密文件与配置挂载、多行 PEM env 密钥、5 服务真实 Docker 运行、
   1:1 漂移检查、0 端口 Worker process 探针、Remote Agent 直接 HTTP 探针（零 docker exec）、
   大加密包（> 512 KiB）、项目级 registry_credentials 数据库角色隔离与 worker 凭许可解密、
   5 条 evidence 的 RemoteObservationRequest 校验。
4. 恢复计划（recovery_of 前置 runtime_input_check + 清空本地缓存后拉取 bundle-inputs）、
   数据库凭据轮换（allow_database_restart 拒绝/放行及 rotated_secret_slots）、
   linux/arm64 目标节点计划与 archive_receipts.matches_image 架构区分。
5. 单机多环境共存（环境 A 40% + 环境 B 40% 独立回环端口 + FrontendLoopback 多 binding 互不干扰）
   与容量超限保护（环境 C 申请 30% 累计 110% 被 deployment_target_capacity_exceeded 拒收）。
6. 通用已部署应用透明代理（routes_deployed_app.py）：GET /（HTML + 自定义 CSP）、GET /api/info?tag=p3、
   GET /assets/pixel.png（二进制 SHA-256 精确一致）、POST /api/echo（非 JSON 原始体 +
   X-CloudHelm-App-Authorization -> Authorization）、X-CloudHelm-App-Service 切换 web/api、
   以及 0 端口部署返回 409 deployed_app_route_unavailable。
7. finally 块彻底清理所有临时容器、网络、卷、镜像标签与临时目录，输出结构化 JSON 总结。
"""

from __future__ import annotations

import base64
from contextlib import ExitStack, closing
from datetime import UTC, datetime, timedelta
import hashlib
from importlib import import_module
import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import struct
import subprocess
from tempfile import TemporaryDirectory
import threading
import time
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import quote
from uuid import uuid4
import zlib

from fastapi.testclient import TestClient
import httpx
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.exc import ProgrammingError
import uvicorn

from database.uow import UnitOfWork
from modules.delivery.cancel_application import cancel_deployment
from modules.compose.compose import bind_environment_config
from modules.compose.compose_compiler import compile_source_compose_to_release, validate_compose_source
from modules.delivery.deployment_application import DeliveryApplication, delivery_context
from modules.compose.step_planning import SUPPORTED_STEPS
from modules.releases.validation import build_validation_configuration
from modules.orchestration.remote_application import RemoteApplication
from modules.delivery.remote_auth import enroll_remote
from modules.delivery.remote_capacity import remaining_target_capacity
from modules.orchestration.remote_http import create_app as create_remote_app
from modules.delivery.secret_tables import environment_secret_payloads, registry_credential_payloads
from modules.delivery.target_facts import collect_target_registration, register_target
from modules.projects.commands import ProjectApplication
from modules.queries.application import QueryApplication
from packages.contracts.common.primitives import delivery_digest
from packages.contracts.common.references import EngineeringRef, InputSet, input_set_digest
from packages.contracts.deployments.cancellation import CancelDeploymentRequest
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
from packages.contracts.deployments.requests import CreateDeploymentPlanRequest, CreateEnvironmentRequest
from packages.contracts.execution.resources import ResourceVector
from packages.contracts.nodes.remote_channel import (
    RemoteBundleInputs,
    RemoteHello,
    RemoteObservationRequest,
    RemotePermitRequest,
    RemotePoll,
    RemoteStepResult,
)
from packages.contracts.operations.evidence import EvidenceLine, ServiceSample, log_end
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
from packages.contracts.releases.build_records import BuildArtifactRecord
from packages.contracts.releases.build_requests import BuildDefinition, BuildFileInput
from packages.contracts.releases.compose import COMPOSE_CONTRACT
from packages.contracts.releases.migrations import MigrationRevision
from packages.contracts.workspaces.git import content_digest
from tests.fixtures.hub import isolated_hub, seed_release_in_uow, services

remote_archive_receipts = import_module("services.remote-agent.archive_receipts")
remote_backend = import_module("services.remote-agent.backend")
remote_channel = import_module("services.remote-agent.channel")
remote_containers = import_module("services.remote-agent.containers")
remote_docker = import_module("services.remote-agent.docker_io")
remote_ledger = import_module("services.remote-agent.ledger")
remote_loopback = import_module("services.remote-agent.loopback")
remote_migration = import_module("services.remote-agent.migration")
remote_obs = import_module("services.remote-agent.observations")
remote_release_val = import_module("services.remote-agent.release_validation")
remote_runtime = import_module("services.remote-agent.runtime")

PROJECT = "cr-universal"
API_SCHEMA = import_module("services.hub-api.contracts").API_SCHEMA_REVISION
CUSTOM_MIGRATION_VERSION = "20261224-go-001"
CUSTOM_CSP = "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; frame-ancestors 'self'"


def _non_root_uid_gid() -> tuple[int, int]:
    """root 宿主机使用 10001:10001；非 root 宿主机匹配当前运行账号以保持 0400/0440 严格权限校验。"""
    uid, gid = os.getuid(), os.getgid()
    return (10001, 10001) if uid == 0 else (uid, gid)


NON_ROOT_UID, NON_ROOT_GID = _non_root_uid_gid()
NON_ROOT_USER = f"{NON_ROOT_UID}:{NON_ROOT_GID}"
assert NON_ROOT_UID != 0 and NON_ROOT_GID != 0

# 含前导/尾随空白与多行换行的公钥 PEM，用于验证环境变量未经 .strip() 完整透传
MULTILINE_JWT_PEM = (
    "  -----BEGIN PUBLIC KEY-----\n"
    "MIIBIjANBgkqhkiG9w0BAQEFAAOCAQ8AMIIBCgKCAQEAcomposereleaseuniversal0001\n"
    "LineTwoKeepTrailingSpaces   \n"
    "-----END PUBLIC KEY-----\n  "
)


def _make_png_bytes() -> bytes:
    """构造标准有效 4x4 RGBA PNG 字节，用于二进制透传与 SHA-256 精确核对。"""
    def _chunk(kind: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(kind + data) & 0xFFFFFFFF
        return struct.pack("!I", len(data)) + kind + data + struct.pack("!I", crc)

    width, height = 4, 4
    ihdr = struct.pack("!IIBBBBB", width, height, 8, 6, 0, 0, 0)
    raw = bytearray()
    for y in range(height):
        raw.append(0)
        for x in range(width):
            raw.extend((40 + x * 40, 80 + y * 35, 190, 255))
    idat = zlib.compress(bytes(raw), level=9)
    return b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", idat) + _chunk(b"IEND", b"")


EXPECTED_PNG_BYTES = _make_png_bytes()
EXPECTED_PNG_SHA256 = "sha256:" + hashlib.sha256(EXPECTED_PNG_BYTES).hexdigest()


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
    """一次同时绑定多个临时回环套接字再释放，避免端口重复分配。"""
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


# ==============================================================================
# 轻量 5 服务容器源码（全部纯标准库 Python，零外网依赖，启动 < 1s）
# ==============================================================================

DB_SERVER_PY = r'''"""轻量持久化版本存储服务（监听 5432，数据写入命名卷 /var/lib/appdb）。"""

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

DB_PSQL_SH = r'''#!/usr/bin/env python3
import os
import socket
import sys

expected = os.environ.get("POSTGRES_PASSWORD", "")
actual = os.environ.get("PGPASSWORD", "")
if not expected or actual != expected:
    sys.exit(1)
try:
    with socket.create_connection(("127.0.0.1", 5432), timeout=3.0) as conn:
        conn.sendall(b"PING\n")
        if not conn.recv(128):
            sys.exit(1)
except OSError:
    sys.exit(1)
print("1")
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

MIGRATE_PY = r'''"""通用自定义迁移脚本：通过 DATABASE_URL 连接 db:5432 读写非 Alembic 版本号。"""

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
        target = sys.argv[2] if len(sys.argv) >= 3 else "20261224-go-001"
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

API_SERVER_PY = r'''"""非 root (UID 10001) 通用 API 服务（监听 8000），验证密钥挂载、PEM、query 与二进制。"""

from __future__ import annotations

import base64
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

PNG_BYTES = base64.b64decode("__PNG_B64__")
TLS_CERT_PATH = Path("/etc/p3/secrets/tls_cert.pem")
CA_BUNDLE_PATH = Path("/etc/p3/secrets/ca_bundle.pem")
APP_CONFIG_PATH = Path("/etc/p3/config/app.json")
INLINE_CONFIG_PATH = Path("/etc/p3/config/defaults.ini")


def _sha256(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def _probe_readonly_file(path: Path) -> dict[str, object]:
    if not path.is_file():
        return {"readable": False, "sha256": None, "bytes": 0, "ro_blocked": False, "mode": None}
    try:
        raw = path.read_bytes()
        readable = True
    except OSError:
        return {"readable": False, "sha256": None, "bytes": 0, "ro_blocked": False, "mode": None}
    ro_blocked = False
    try:
        with open(path, "ab") as fh:
            fh.write(b"x")
    except OSError:
        ro_blocked = True
    mode = oct(path.stat().st_mode & 0o777)
    return {"readable": readable, "sha256": _sha256(raw), "bytes": len(raw), "ro_blocked": ro_blocked, "mode": mode}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _send_bytes(self, status: int, content_type: str, body: bytes, extra: dict[str, str] | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _send_json(self, payload: dict[str, object], status: int = 200) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send_bytes(status, "application/json; charset=utf-8", body)

    def do_GET(self) -> None:
        parsed = urlsplit(self.path)
        path = parsed.path
        if path == "/health":
            self._send_json({"status": "ok", "service": "api", "uid": os.getuid(), "gid": os.getgid()})
            return
        if path == "/whoami":
            self._send_json({
                "service": "api",
                "port": 8000,
                "uid": os.getuid(),
                "greeting": os.environ.get("SHARED_GREETING", ""),
            })
            return
        if path == "/assets/pixel.png":
            self._send_bytes(200, "image/png", PNG_BYTES)
            return
        if path == "/api/info":
            pem = os.environ.get("JWT_PUBLIC_PEM", "")
            query_map = {k: v[0] if len(v) == 1 else v for k, v in parse_qs(parsed.query, keep_blank_values=True).items()}
            self._send_json({
                "service": "api",
                "raw_query": parsed.query,
                "query": query_map,
                "uid": os.getuid(),
                "gid": os.getgid(),
                "greeting": os.environ.get("SHARED_GREETING", ""),
                "api_endpoint": os.environ.get("API_ENDPOINT", ""),
                "token_ttl": os.environ.get("TOKEN_TTL", ""),
                "api_key_header": os.environ.get("API_KEY_HEADER", ""),
                "scalar_port": os.environ.get("APP_PORT_SCALAR", ""),
                "scalar_debug": os.environ.get("APP_DEBUG_SCALAR", ""),
                "empty_str": os.environ.get("APP_EMPTY_STR", "<MISSING>"),
                "inline_fallback": os.environ.get("INLINE_FALLBACK", ""),
                "shared_token_sha256": _sha256(os.environ.get("SHARED_API_TOKEN", "").encode("utf-8")),
                "jwt_pem_sha256": _sha256(pem.encode("utf-8")),
                "jwt_pem_len": len(pem),
                "jwt_pem_newlines": pem.count("\n"),
                "jwt_pem_leading_ws": pem.startswith("  "),
                "jwt_pem_trailing_ws": pem.endswith("\n  "),
                "tls_cert": _probe_readonly_file(TLS_CERT_PATH),
                "ca_bundle": _probe_readonly_file(CA_BUNDLE_PATH),
                "app_config": _probe_readonly_file(APP_CONFIG_PATH),
                "inline_config": _probe_readonly_file(INLINE_CONFIG_PATH),
            })
            return
        self._send_json({"error": "not_found", "path": path}, status=404)

    def do_POST(self) -> None:
        parsed = urlsplit(self.path)
        if parsed.path == "/api/echo":
            length = int(self.headers.get("Content-Length", "0") or "0")
            body = self.rfile.read(length) if length > 0 else b""
            has_ch = any(k.lower().startswith("x-cloudhelm-") for k in self.headers.keys())
            self._send_json({
                "service": "api",
                "content_type": self.headers.get("Content-Type", ""),
                "authorization": self.headers.get("Authorization", ""),
                "body_base64": base64.b64encode(body).decode("ascii"),
                "body_sha256": _sha256(body),
                "body_len": len(body),
                "has_cloudhelm_header": has_ch,
            })
            return
        self._send_json({"error": "not_found", "path": parsed.path}, status=404)

    def log_message(self, *_args) -> None:
        pass


def main() -> None:
    ThreadingHTTPServer(("0.0.0.0", 8000), Handler).serve_forever()


if __name__ == "__main__":
    main()
'''

WEB_SERVER_PY = r'''"""前端入口服务（监听 8080）：提供带自定义 CSP 的 HTML、静态 PNG，并反代 /api/* 至 api:8000。"""

from __future__ import annotations

import base64
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from urllib.parse import urlsplit

PNG_BYTES = base64.b64decode("__PNG_B64__")
CUSTOM_CSP = "__CUSTOM_CSP__"


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _send_bytes(self, status: int, content_type: str, body: bytes, extra: dict[str, str] | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _proxy_api(self, method: str) -> None:
        length = int(self.headers.get("Content-Length", "0") or "0")
        body = self.rfile.read(length) if length > 0 else None
        fwd_headers = {}
        for k, v in self.headers.items():
            if k.lower() in {"host", "connection", "content-length"}:
                continue
            fwd_headers[k] = v
        conn = HTTPConnection("api", 8000, timeout=10)
        try:
            conn.request(method, self.path, body=body, headers=fwd_headers)
            resp = conn.getresponse()
            data = resp.read()
            ctype = resp.getheader("Content-Type", "application/octet-stream")
            self._send_bytes(resp.status, ctype, data)
        finally:
            conn.close()

    def do_GET(self) -> None:
        path = urlsplit(self.path).path
        if path == "/":
            greeting = os.environ.get("WEB_BANNER", "ComposeRelease Universal Web")
            html = (
                "<!doctype html><html lang='zh-CN'><head><meta charset='utf-8'>"
                "<title>ComposeRelease Universal Web</title></head>"
                f"<body><h1>{greeting}</h1><p>service=web</p></body></html>"
            ).encode("utf-8")
            self._send_bytes(
                200,
                "text/html; charset=utf-8",
                html,
                extra={"Content-Security-Policy": CUSTOM_CSP, "Cache-Control": "public, max-age=60"},
            )
            return
        if path == "/health":
            body = json.dumps({"status": "ok", "service": "web"}).encode("utf-8")
            self._send_bytes(200, "application/json; charset=utf-8", body)
            return
        if path == "/whoami":
            body = json.dumps({
                "service": "web",
                "port": 8080,
                "banner": os.environ.get("WEB_BANNER", ""),
            }).encode("utf-8")
            self._send_bytes(200, "application/json; charset=utf-8", body)
            return
        if path == "/assets/pixel.png":
            self._send_bytes(200, "image/png", PNG_BYTES)
            return
        if path.startswith("/api/"):
            self._proxy_api("GET")
            return
        self._send_bytes(404, "text/plain; charset=utf-8", b"not found")

    def do_POST(self) -> None:
        path = urlsplit(self.path).path
        if path.startswith("/api/"):
            self._proxy_api("POST")
            return
        self._send_bytes(404, "text/plain; charset=utf-8", b"not found")

    def log_message(self, *_args) -> None:
        pass


def main() -> None:
    ThreadingHTTPServer(("0.0.0.0", 8080), Handler).serve_forever()


if __name__ == "__main__":
    main()
'''

WORKER_PY = r'''"""0 端口后台常驻 Worker 服务，核对多服务共享密钥与只读配置文件。"""

from __future__ import annotations

import argparse
import os
from pathlib import Path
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
    parser = argparse.ArgumentParser()
    parser.add_argument("--interval", type=float, default=1.0)
    args = parser.parse_args()
    # 启动即验证多服务共享的 env/file 密钥和配置文件可读（若缺失立即退出暴露问题）
    if os.environ.get("REQUIRE_SHARED_INPUTS", "1") == "1":
        assert os.environ.get("SHARED_API_TOKEN"), "missing SHARED_API_TOKEN"
        assert Path("/etc/p3/secrets/tls_cert.pem").read_bytes(), "missing tls_cert.pem"
        assert Path("/etc/p3/config/app.json").read_bytes(), "missing app.json"
    print("worker started", flush=True)
    while RUNNING:
        time.sleep(min(args.interval, 1.0))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
'''


# ==============================================================================
# Docker 本地镜像探测、轻量构建与清理工具
# ==============================================================================

def _detect_local_images() -> dict[str, str | None]:
    """探测本地已有轻量镜像，绝不主动从外网拉取大镜像。"""
    detected: dict[str, str | None] = {"python": None, "alpine": None, "nginx": None, "postgres": None, "redis": None}
    preferred = {
        "python": ("python:3.12-slim", "python:3.12.13-slim-bookworm", "python:3.12-alpine", "python:3.11-slim"),
        "alpine": ("alpine:3.20", "alpine:3.21", "alpine:latest"),
        "nginx": ("nginx:1.29-alpine", "nginx:alpine", "nginx:latest"),
        "postgres": ("postgres:17-alpine", "postgres:17", "postgres:16-alpine", "postgres:16"),
        "redis": ("redis:7-alpine", "redis:7", "redis:alpine"),
    }
    for key, candidates in preferred.items():
        for ref in candidates:
            res = subprocess.run(
                ["docker", "image", "inspect", "--format", "{{.Id}}", ref],
                capture_output=True, text=True, check=False,
            )
            if res.returncode == 0 and res.stdout.strip().startswith("sha256:"):
                detected[key] = ref
                break

    if detected["python"] is None:
        out = subprocess.check_output(["docker", "images", "--format", "{{.Repository}}:{{.Tag}}"], text=True)
        for line in out.splitlines():
            ref = line.strip()
            if not ref or ref == "<none>:<none>":
                continue
            if "python" in ref.lower():
                probe = subprocess.run(
                    ["docker", "run", "--rm", ref, "python3", "-V"],
                    capture_output=True, text=True, check=False, timeout=15,
                )
                if probe.returncode == 0:
                    detected["python"] = ref
                    break
    if detected["python"] is None:
        raise RuntimeError("local_python_docker_image_not_found")
    return detected


def _build_lightweight_images(
    python_base: str,
    run_id: str,
    cleanup_images: list[str],
) -> dict[str, tuple[str, str]]:
    """基于本机已有 Python 镜像快速构建 5 服务轻量镜像，返回 {role: (tag, image_id)}。"""
    png_b64 = base64.b64encode(EXPECTED_PNG_BYTES).decode("ascii")
    api_src = API_SERVER_PY.replace("__PNG_B64__", png_b64)
    web_src = WEB_SERVER_PY.replace("__PNG_B64__", png_b64).replace("__CUSTOM_CSP__", CUSTOM_CSP)

    specs: dict[str, tuple[dict[str, str], str]] = {
        "db": (
            {"db_server.py": DB_SERVER_PY, "psql": DB_PSQL_SH},
            f"""FROM {python_base}
WORKDIR /app
COPY db_server.py /app/db_server.py
COPY psql /usr/local/bin/psql
RUN mkdir -p /var/lib/appdb && chmod 0755 /usr/local/bin/psql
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
            {"api_server.py": api_src, "migrate.py": MIGRATE_PY},
            f"""FROM {python_base}
WORKDIR /app
RUN (getent group {NON_ROOT_GID} >/dev/null || groupadd -g {NON_ROOT_GID} crapp || addgroup -g {NON_ROOT_GID} crapp) \\
    && (getent passwd {NON_ROOT_UID} >/dev/null || useradd -u {NON_ROOT_UID} -g {NON_ROOT_GID} -M -s /sbin/nologin crapp || adduser -D -H -u {NON_ROOT_UID} -G $(getent group {NON_ROOT_GID} | cut -d: -f1) crapp)
COPY api_server.py /app/api_server.py
COPY migrate.py /app/migrate.py
RUN chown -R {NON_ROOT_UID}:{NON_ROOT_GID} /app && chmod 0555 /app/api_server.py /app/migrate.py
USER {NON_ROOT_USER}
EXPOSE 8000
CMD ["python3", "/app/api_server.py"]
""",
        ),
        "web": (
            {"web_server.py": web_src},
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
CMD ["python3", "/app/worker.py", "--interval", "1"]
""",
        ),
    }

    built: dict[str, tuple[str, str]] = {}
    with TemporaryDirectory(prefix=f"cr-build-{run_id}-", dir="/tmp") as tmp:
        root = Path(tmp)
        for role, (files, dockerfile) in specs.items():
            ctx = root / role
            ctx.mkdir()
            for fname, content in files.items():
                (ctx / fname).write_text(content, encoding="utf-8")
            (ctx / "Dockerfile").write_text(dockerfile, encoding="utf-8")
            tag = f"cloudhelm-cr-verify-{run_id}-{role}:v1"
            build_res = subprocess.run(
                ["docker", "build", "--network=none", "--pull=false", "-q", "-t", tag, str(ctx)],
                check=False, capture_output=True, text=True, timeout=120,
                env={**os.environ, "DOCKER_BUILDKIT": "0"},
            )
            if build_res.returncode != 0:
                raise RuntimeError(f"docker_build_failed[{role}]: {build_res.stderr or build_res.stdout}")
            image_id = subprocess.check_output(
                ["docker", "image", "inspect", "--format", "{{.Id}}", tag],
                text=True,
            ).strip()
            assert image_id.startswith("sha256:"), image_id
            cleanup_images.append(tag)
            built[role] = (tag, image_id)
    return built


def _cleanup_docker_resources(
    namespaces: set[str],
    image_tags: list[str],
) -> dict[str, int]:
    """强制清理本次验证创建的所有容器、网络、卷和临时镜像标签。"""
    removed_containers = 0
    removed_networks = 0
    removed_volumes = 0
    removed_images = 0

    if namespaces:
        res = subprocess.run(
            ["docker", "ps", "-a", "--format", "{{.ID}} {{.Names}}"],
            capture_output=True, text=True, check=False,
        )
        for line in res.stdout.splitlines():
            parts = line.strip().split(None, 1)
            if len(parts) != 2:
                continue
            cid, cname = parts
            if any(cname.startswith(ns + "-") for ns in namespaces):
                subprocess.run(["docker", "rm", "-f", cid], capture_output=True, check=False)
                removed_containers += 1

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

    # 先删 local_tags，再删基础临时镜像标签
    for tag in reversed(dict.fromkeys(image_tags)):
        r = subprocess.run(["docker", "rmi", "-f", tag], capture_output=True, check=False)
        if r.returncode == 0:
            removed_images += 1

    return {
        "containers": removed_containers,
        "networks": removed_networks,
        "volumes": removed_volumes,
        "images": removed_images,
    }


# ==============================================================================
# Compose r3 源码与 Release / Descriptor 构造
# ==============================================================================

def _build_5service_compose_yaml(web_port: int, api_port: int) -> str:
    """构造覆盖全部 Compose r3 新特性的 5 服务源码。"""
    return f"""name: cr-universal-stack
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
    user: "{NON_ROOT_USER}"
    ports:
      - "127.0.0.1:{api_port}:8000"
    expose:
      - 8000
    environment:
      APP_PORT_SCALAR: 8000
      APP_DEBUG_SCALAR: false
      APP_EMPTY_STR: ""
      TOKEN_TTL: 3600
      API_KEY_HEADER: "X-CloudHelm-Key"
      INLINE_FALLBACK: "${{UNDECLARED_OPT:-inline-default-ok}}"
      SHARED_GREETING: "${{SHARED_GREETING}}"
      API_ENDPOINT: "http://${{API_HOST:-api}}:8000/v1"
      MAX_RETRIES: "${{MAX_RETRIES}}"
      ENABLE_METRICS: "${{ENABLE_METRICS}}"
      CALLBACK_URL: "${{CALLBACK_URL}}"
      SHARED_API_TOKEN: "${{SHARED_API_TOKEN}}"
      JWT_PUBLIC_PEM: "${{JWT_PUBLIC_PEM}}"
      DATABASE_URL: "${{DATABASE_URL}}"
    configs:
      - source: defaults_ini
        target: /etc/p3/config/defaults.ini
        mode: "0444"
    deploy:
      resources:
        limits:
          memory: 192m
          cpus: "0.5"
          pids: 64
    tmpfs:
      - "/tmp:rw,nosuid,nodev,noexec,size=16m,mode=1777"
    shm_size: "64m"
    dns_opt:
      - "ndots:0"
      - "timeout:3"
      - "attempts:2"
    stop_grace_period: "12s"
    extra_hosts:
      - "partner.internal:127.0.0.1"
    labels:
      com.example.tier: api
      com.example.phase: "3"
    init: true
    logging:
      driver: json-file
      options:
        max-size: "2m"
        max-file: "3"
    depends_on:
      - db
      - cache
    restart: unless-stopped
    networks:
      - internal_net
      - egress_net
  web:
    build:
      context: ./web
      dockerfile: Dockerfile
    ports:
      - "127.0.0.1:{web_port}:8080"
    environment:
      WEB_BANNER: "${{WEB_BANNER}}"
      API_KEY_HEADER: "X-Web-Key"
    depends_on:
      - api
    restart: unless-stopped
    networks:
      - internal_net
  worker:
    build:
      context: ./worker
      dockerfile: Dockerfile
    command: "python3 /app/worker.py --interval 1"
    environment:
      - WORKER_QUEUE=emails
      - WORKER_EMPTY=
      - TOKEN_TTL=1800
      - API_KEY_HEADER=X-Worker-Key
      - SHARED_GREETING=${{SHARED_GREETING}}
      - API_ENDPOINT=http://${{API_HOST:-api}}:8000/v1
      - SHARED_API_TOKEN
      - REQUIRE_SHARED_INPUTS=1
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
  egress_net:
    driver: bridge
    egress: allowed
volumes:
  db_data:
    driver: local
configs:
  defaults_ini:
    content: |
      [p3]
      mode=universal
x-cloudhelm:
  contract: cloudhelm.compose-r3
  parameters:
    SHARED_GREETING:
      services: [api, worker]
      target: environment.SHARED_GREETING
      kind: string
      min_length: 2
      max_length: 128
      default: "hello-cr-default"
    API_HOST:
      services: [api, worker]
      target: environment.API_ENDPOINT
      kind: string
      min_length: 2
      max_length: 64
    MAX_RETRIES:
      services: [api]
      target: environment.MAX_RETRIES
      kind: integer
      min_value: 1
      max_value: 10
    ENABLE_METRICS:
      services: [api]
      target: environment.ENABLE_METRICS
      kind: boolean
    CALLBACK_URL:
      services: [api]
      target: environment.CALLBACK_URL
      kind: url
      allowed_schemes: ["https", "http"]
    WEB_BANNER:
      services: [web]
      target: environment.WEB_BANNER
      kind: string
      default: "ComposeRelease Universal Web"
  secret_refs:
    POSTGRES_PASSWORD:
      services: [db]
      kind: env
      target: environment.POSTGRES_PASSWORD
    DATABASE_URL:
      services: [api]
      kind: env
      target: environment.DATABASE_URL
    SHARED_API_TOKEN:
      services: [api, worker]
      kind: env
      target: environment.SHARED_API_TOKEN
    JWT_PUBLIC_PEM:
      services: [api]
      kind: env
      target: environment.JWT_PUBLIC_PEM
    tls_cert_pem:
      services: [api, worker]
      kind: file
      target: /etc/p3/secrets/tls_cert.pem
      mode: "0400"
    ca_bundle_pem:
      services: [api]
      kind: file
      target: /etc/p3/secrets/ca_bundle.pem
      mode: "0440"
  config_files:
    app_config:
      services: [api, worker]
      target: /etc/p3/config/app.json
      mode: "0444"
      required: true
"""


def _build_worker_only_compose_yaml() -> str:
    """构造 0 端口纯后台 Worker 单服务 Compose，用于验证已部署应用代理返回 409。"""
    return """name: cr-worker-only
services:
  worker:
    build:
      context: ./worker
      dockerfile: Dockerfile
    command: "python3 /app/worker.py --interval 1"
    environment:
      - WORKER_QUEUE=zero-port
      - REQUIRE_SHARED_INPUTS=0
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


def _build_5service_descriptor() -> ProjectDescriptor:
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
            command=("python3", "/app/migrate.py", "up", CUSTOM_MIGRATION_VERSION),
            version_command=("python3", "/app/migrate.py", "version"),
            database_service="db",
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
    descriptor: ProjectDescriptor | None,
    platform: str = "linux/amd64",
    release_tag: str = "rel",
    with_migrations: bool = True,
    repository_id: str | None = None,
    source_revision_id: str | None = None,
    source_commit: str | None = None,
    delivery_id: str | None = None,
    registry_references: dict[str, tuple[str, ...]] | None = None,
) -> ReleaseManifest:
    """在 Hub 数据库中按阶段 4 完整验证链登记不可变 ReleaseManifest。"""
    _ = command_id
    roles = tuple(role_images.keys())
    artifacts_spec: list[tuple[str, str, str, str]] = []
    for role, (_, image_id) in role_images.items():
        manifest_digest = _sha(f"manifest:{platform}:{release_tag}:{role}:{image_id}".encode("utf-8"))
        archive_digest = _sha(f"archive:{platform}:{release_tag}:{role}:{image_id}".encode("utf-8"))
        artifacts_spec.append((role, archive_digest, manifest_digest, image_id))

    compose_digest = content_digest(compose_source.encode("utf-8"))
    runtime_ref = EngineeringRef(
        kind="runtime",
        object_id=f"runtime-{release_tag}",
        revision="1",
        authority="runner",
        digest=compose_digest,
        digest_algorithm="sha256",
    )

    mig_files: tuple[BuildFileInput, ...] = ()
    mig_chain: tuple[MigrationRevision, ...] | None = None
    mig_cfg: ProjectMigrationConfig | None = None
    if with_migrations and descriptor is not None and descriptor.migrations is not None:
        mig_path = "migrations/versions/20261224_go_001.py"
        mig_digest = _sha(f"migration:{CUSTOM_MIGRATION_VERSION}".encode("utf-8"))
        mig_files = (BuildFileInput(path=mig_path, digest=mig_digest),)
        mig_chain = (
            MigrationRevision(
                path=mig_path,
                digest=mig_digest,
                revision=CUSTOM_MIGRATION_VERSION,
                down_revision=None,
            ),
        )
        mig_cfg = descriptor.migrations

    definition = BuildDefinition(
        recipes=(BuildFileInput(path="Dockerfile", digest=_sha(f"df:{release_tag}".encode("utf-8"))),),
        locks=(BuildFileInput(path="requirements.txt", digest=_sha(f"lock:{release_tag}".encode("utf-8"))),),
        toolchain_refs=(_ref("artifact", f"buildkit-{platform}"),),
        base_image_refs=(_ref("artifact", f"python-{platform}"),),
        platform=platform,
        descriptor=BuildFileInput(path="cloudhelm.project.json", digest=_sha(f"desc:{release_tag}".encode("utf-8"))),
        compose=BuildFileInput(path="compose.yaml", digest=compose_digest),
        compose_source=compose_source,
        runtime_contract_ref=runtime_ref,
        migrations=mig_files,
        migration_config=mig_cfg,
        migration_chain=mig_chain,
        entry_service=descriptor.entry_service if descriptor else None,
        services=descriptor.services if descriptor else {},
        preview=descriptor.preview if descriptor else ProjectPreviewConfig(mode="none"),
        acceptance=descriptor.acceptance if descriptor else ProjectAcceptanceConfig(mode="none"),
        acceptance_assets_ref=_ref("acceptance_assets", f"acc-{release_tag}"),
        output_roles=roles,
    )

    return seed_release_in_uow(
        uow,
        project_id=project_id,
        actor=actor,
        definition=definition,
        artifacts_spec=tuple(artifacts_spec),
        release_tag=release_tag,
        repository_id=repository_id,
        source_revision_id=source_revision_id,
        source_commit=source_commit,
        delivery_id=delivery_id,
        registry_references=registry_references,
        archive_bytes=8192,
    )


# ==============================================================================
# Hub / Remote Agent 许可与端到端部署辅助函数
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
        mapping_epoch="m-epoch-cr",
        clock_continuity_id="clk-p3",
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
) -> TargetObservation:
    now = datetime.now(UTC)
    obs = TargetObservation(
        observation_id="obs-" + uuid4().hex[:16],
        binding_id=binding_id,
        target_id=reg.target_id,
        installation_id=reg.installation_id,
        executor_instance=reg.executor_instance,
        generation=reg.generation,
        reconciled=True,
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
                logs=(EvidenceLine(at=sample_at, stream="stdout", message="INFO"),),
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


def _start_remote_uvicorn(remote_http_app) -> tuple[str, uvicorn.Server, threading.Thread]:
    """在后台线程启动真实本机 HTTP Uvicorn 监听 /remote/v1，用于验证真实 Channel 大包传输。"""
    port = _pick_free_ports(1)[0]
    config = uvicorn.Config(remote_http_app, host="127.0.0.1", port=port, log_level="error")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10.0
    while time.monotonic() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.3):
                return f"http://127.0.0.1:{port}", server, thread
        except OSError:
            time.sleep(0.05)
    raise RuntimeError("remote_http_uvicorn_start_timeout")


def _wait_probe_pass(backend, deployment, *, timeout_s: float = 15.0) -> None:
    """短轮询等待刚启动的业务容器完成监听并全部通过 Backend._probe。"""
    deadline = time.monotonic() + timeout_s
    last_err: Exception | None = None
    while time.monotonic() < deadline:
        try:
            backend._probe(deployment, restart_baseline={})
            return
        except Exception as exc:
            last_err = exc
            time.sleep(0.3)
    raise RuntimeError(f"probe_failed_after_timeout:{last_err}") from last_err


# ==============================================================================
# 验收点 1 + 2a：Compose r3 全特性编译校验 & release_validation 动态生成
# ==============================================================================

def _check_1_and_2a_compose_and_release_validation(
    role_images: dict[str, tuple[str, str]],
) -> dict[str, object]:
    web_port, api_port = _pick_free_ports(2)
    compose_yaml = _build_5service_compose_yaml(web_port, api_port)
    descriptor = _build_5service_descriptor()

    # 1a. 干跑校验（第三方未固定摘要 tag + build 全部合法）
    report = validate_compose_source(compose_yaml, allow_build=True, descriptor=descriptor)
    assert report.valid, f"compose validation failed: {report.diagnostics}"
    assert report.contract == COMPOSE_CONTRACT
    assert {t.service for t in report.build_targets} == {"api", "web", "worker"}

    # 1b. 正式编译为不可变 ComposeReleaseSpec
    built_map = {
        role: f"cloudhelm-{role}@{_sha(f'c1:{role}:{img_id}'.encode('utf-8'))}"
        for role, (_, img_id) in role_images.items()
    }
    compiled = compile_source_compose_to_release(compose_yaml, built_map, descriptor=descriptor)
    spec = compiled.release

    assert set(spec.services) == {"db", "cache", "api", "web", "worker"}
    assert spec.networks["internal_net"].egress == "restricted" and spec.networks["internal_net"].internal is True
    assert spec.networks["egress_net"].egress == "allowed" and spec.networks["egress_net"].internal is False

    api_svc = spec.services["api"]
    assert api_svc.user == NON_ROOT_USER
    assert api_svc.networks == ("internal_net", "egress_net")
    assert api_svc.mem_limit_bytes == 192 * 1024 * 1024
    assert api_svc.cpus_millicores == 500
    assert api_svc.pids_limit == 64
    assert api_svc.tmpfs is not None and api_svc.tmpfs[0].mode == "1777" and api_svc.tmpfs[0].size_bytes == 16 * 1024 * 1024
    assert api_svc.shm_size_bytes == 64 * 1024 * 1024
    assert api_svc.dns_opt == ("ndots:0", "timeout:3", "attempts:2")
    assert api_svc.stop_grace_period == "12s"
    assert api_svc.extra_hosts == ("partner.internal:127.0.0.1",)
    assert api_svc.labels == {"com.example.tier": "api", "com.example.phase": "3"}
    assert api_svc.expose == (8000,)
    assert api_svc.init is True
    assert api_svc.environment["APP_PORT_SCALAR"] == "8000"
    assert api_svc.environment["APP_DEBUG_SCALAR"] == "false"
    assert api_svc.environment["APP_EMPTY_STR"] == ""
    assert api_svc.environment["TOKEN_TTL"] == "3600"
    assert api_svc.environment["API_KEY_HEADER"] == "X-CloudHelm-Key"
    assert api_svc.environment["INLINE_FALLBACK"] == "${UNDECLARED_OPT:-inline-default-ok}"
    assert spec.parameter_contract["UNDECLARED_OPT"].target == "environment.INLINE_FALLBACK"
    assert spec.parameter_contract["UNDECLARED_OPT"].default == "inline-default-ok"
    assert spec.parameter_contract["UNDECLARED_OPT"].default_source == "compose_interpolation"

    worker_svc = spec.services["worker"]
    assert worker_svc.ports == ()
    assert worker_svc.command == ("python3", "/app/worker.py", "--interval", "1")
    assert worker_svc.environment["WORKER_QUEUE"] == "emails"
    assert worker_svc.environment["WORKER_EMPTY"] == ""
    assert worker_svc.environment["TOKEN_TTL"] == "1800"
    assert worker_svc.environment["API_KEY_HEADER"] == "X-Worker-Key"
    assert worker_svc.environment["SHARED_API_TOKEN"] == "${SHARED_API_TOKEN}"

    # 校验多服务共享槽位与默认参数推导
    assert spec.parameter_contract["SHARED_GREETING"].services == ("api", "worker")
    assert spec.parameter_contract["API_HOST"].services == ("api", "worker")
    assert spec.parameter_contract["API_HOST"].default == "api"
    assert spec.secret_reference_contract["SHARED_API_TOKEN"].services == ("api", "worker")
    assert spec.secret_reference_contract["tls_cert_pem"].services == ("api", "worker")
    assert spec.secret_reference_contract["tls_cert_pem"].kind == "file"
    assert spec.config_file_contract["app_config"].services == ("api", "worker")

    # 2a. 动态发布前验收 build_validation_configuration（零硬编码）
    val_cfg, val_digests = build_validation_configuration("cr-val-check", spec)
    assert "NGINX_WORKER_PROCESSES" not in val_cfg.parameters
    assert set(val_cfg.parameters) == {
        "SHARED_GREETING", "API_HOST", "MAX_RETRIES", "ENABLE_METRICS", "CALLBACK_URL", "WEB_BANNER", "UNDECLARED_OPT",
    }
    assert val_cfg.parameters["UNDECLARED_OPT"] == "inline-default-ok"
    assert val_cfg.parameters["API_HOST"] == "api"
    assert val_cfg.parameters["MAX_RETRIES"] == "1"
    assert val_cfg.parameters["ENABLE_METRICS"] == "false"
    assert val_cfg.parameters["CALLBACK_URL"].startswith("https://")
    assert set(val_cfg.secret_refs) == {
        "POSTGRES_PASSWORD", "DATABASE_URL", "SHARED_API_TOKEN", "JWT_PUBLIC_PEM", "tls_cert_pem", "ca_bundle_pem",
    }
    assert set(val_digests) == set(val_cfg.secret_refs)
    assert "app_config" in val_cfg.config_files
    serialized = json.dumps(val_cfg.model_dump(mode="json"), ensure_ascii=False)
    assert "NGINX_WORKER_PROCESSES" not in serialized and "reference_notes" not in serialized

    bound_val = bind_environment_config(spec, val_cfg)
    assert bound_val.services["api"].environment["INLINE_FALLBACK"] == "inline-default-ok"
    assert bound_val.services["api"].environment["API_ENDPOINT"] == "http://api:8000/v1"
    assert bound_val.services["worker"].environment["API_ENDPOINT"] == "http://api:8000/v1"
    assert len(bound_val.secret_file_mounts["api"]) == 2
    assert len(bound_val.secret_file_mounts["worker"]) == 1
    assert len(bound_val.config_file_mounts["api"]) == 1
    assert len(bound_val.config_file_mounts["worker"]) == 1

    # 同时校验 _LocalBackend._synthesize_validation_inputs 动态合成的 DATABASE_URL 无 reference_notes
    with TemporaryDirectory(prefix="cr-val-local-", dir="/tmp") as tmp_dir:
        tmp_root = Path(tmp_dir)
        state_dir = tmp_root / "state"
        state_dir.mkdir(mode=0o700)
        dummy_ledger = SimpleNamespace(directory=state_dir)
        dummy_resources = SimpleNamespace(mount=tmp_root, parent="", verify=lambda *_: {})
        dummy_plan = SimpleNamespace(
            binding=SimpleNamespace(namespace="ch-" + "0" * 32),
            normalized_spec=bound_val,
            configuration=SimpleNamespace(configuration=val_cfg, secret_digests=val_digests),
            step_inputs={"health_verify": {"database_service": "db"}, "database_migrate": {"database_service": "db"}},
        )
        dummy_dep = SimpleNamespace(plan=dummy_plan, manifest=SimpleNamespace(runtime=spec))
        local_backend = remote_release_val._LocalBackend(dummy_ledger, None, dummy_resources, None, dummy_dep)
        api_env = local_backend._environment(dummy_dep, "api")
        db_url = api_env["DATABASE_URL"]
        assert "@db:5432/appdb" in db_url and "appuser:" in db_url
        assert "reference_notes" not in db_url and "reference_owner" not in db_url
        cfg_api, sec_api = local_backend._service_file_inputs(dummy_dep, "api")
        assert "app_config" in cfg_api and {"tls_cert_pem", "ca_bundle_pem"} <= set(sec_api)

    return {
        "compose_contract": spec.contract,
        "services": sorted(spec.services),
        "networks": {k: {"egress": v.egress, "internal": v.internal} for k, v in spec.networks.items()},
        "shared_slots": {
            "parameters": ["SHARED_GREETING", "API_HOST"],
            "env_secret": "SHARED_API_TOKEN",
            "file_secret": "tls_cert_pem",
            "config_file": "app_config",
        },
        "release_validation_dynamic": {
            "parameters_generated": sorted(val_cfg.parameters),
            "secrets_generated": sorted(val_cfg.secret_refs),
            "config_files_generated": sorted(val_cfg.config_files),
            "synthesized_db_target": "appuser@db:5432/appdb",
            "no_legacy_hardcoding": True,
        },
    }


# ==============================================================================
# 主流程：验收点 2b、3、4、5、6 全链路真实 PG + Docker 实测
# ==============================================================================

def _run_full_e2e_checks(
    role_images: dict[str, tuple[str, str]],
    cleanup_namespaces: set[str],
    cleanup_images: list[str],
) -> dict[str, object]:
    port_a_web, port_a_api, port_b_web, port_b_api, port_rec_web, port_rec_api = _pick_free_ports(6)
    compose_a = _build_5service_compose_yaml(port_a_web, port_a_api)
    compose_b = _build_5service_compose_yaml(port_b_web, port_b_api)
    compose_rec = _build_5service_compose_yaml(port_rec_web, port_rec_api)
    compose_zero = _build_worker_only_compose_yaml()
    descriptor_5 = _build_5service_descriptor()
    descriptor_zero = ProjectDescriptor(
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

    # 构造 > 512 KiB bundle-inputs 所需的密钥与配置明文
    tls_cert_plain = (
        b"-----BEGIN CERTIFICATE-----\n"
        + (b"COMPOSERELEASECERTLINE0123456789ABCDEFGH\n" * 6200)
        + b"-----END CERTIFICATE-----\n"
    )
    ca_bundle_plain = (
        b"-----BEGIN CERTIFICATE-----\n"
        + (b"COMPOSERELEASECABUNDLE9876543210ZYXWVUTS\n" * 6200)
        + b"-----END CERTIFICATE-----\n"
    )
    assert 190_000 < len(tls_cert_plain) <= 262_144
    assert 190_000 < len(ca_bundle_plain) <= 262_144

    app_config_plain = json.dumps({
        "phase": 3,
        "feature_flags": {"universal": True, "multi_env": True},
        "padding": "P" * 45_000,
    }, ensure_ascii=False)
    assert 45_000 < len(app_config_plain.encode("utf-8")) <= 65_536

    pg_password_v1 = "cr-db-secret-v1-" + secrets.token_hex(8)
    pg_password_v2 = "cr-db-secret-v2-" + secrets.token_hex(8)
    db_url_plain = f"postgresql+psycopg://appuser:{pg_password_v1}@db:5432/appdb?sslmode=disable"
    shared_token_plain = "shared-api-worker-token-" + secrets.token_hex(12)
    registry_secret_plain = "reg-pat-composerelease-" + secrets.token_hex(16)

    orig_env = {
        "CLOUDHELM_MODEL_SECRET_KEY_FILE": os.environ.get("CLOUDHELM_MODEL_SECRET_KEY_FILE"),
        "CLOUDHELM_DELIVERY_SECRET_KEY_FILE": os.environ.get("CLOUDHELM_DELIVERY_SECRET_KEY_FILE"),
        "CLOUDHELM_DEPLOYED_APP_ALLOW_LOCAL_LOOPBACK": os.environ.get("CLOUDHELM_DEPLOYED_APP_ALLOW_LOCAL_LOOPBACK"),
    }

    with ExitStack() as stack:
        key_tmp = stack.enter_context(TemporaryDirectory(prefix="cr-keys-", dir="/tmp"))
        key_dir = Path(key_tmp)
        model_key = key_dir / "model_secret_key"
        delivery_key = key_dir / "delivery_secret_key"
        for kpath in (model_key, delivery_key):
            fd = os.open(kpath, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(secrets.token_urlsafe(48))

        os.environ["CLOUDHELM_MODEL_SECRET_KEY_FILE"] = str(model_key)
        os.environ["CLOUDHELM_DELIVERY_SECRET_KEY_FILE"] = str(delivery_key)
        os.environ["CLOUDHELM_DEPLOYED_APP_ALLOW_LOCAL_LOOPBACK"] = "1"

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

        projects = ProjectApplication(hub.api.normal)
        projects.create_project(
            hub.actor,
            CreateProjectApiRequest(project_id=PROJECT, name="ComposeRelease 通用部署验证项目"),
            idempotency_key="cr-create-proj",
        )
        delivery_app = DeliveryApplication(
            hub.api.normal, hub.api.control, enqueue_deployment=lambda *a, **kw: None,
        )

        # 注册目标机：主节点 target-main（amd64，承载环境 A/B/C）、恢复节点 target-rec、零端口节点 target-zero、arm64 节点 target-arm64
        node_cap = ResourceVector(memory_mib=2000, cpu_millicores=4000, disk_bytes=10 * 1024**3, pids=500)
        quota_40 = ResourceVector(memory_mib=800, cpu_millicores=1600, disk_bytes=4 * 1024**3, pids=200)
        quota_30 = ResourceVector(memory_mib=600, cpu_millicores=1200, disk_bytes=3 * 1024**3, pids=150)

        reg_main = TargetRegistration(
            target_id="target-main", installation_id="inst-main", executor_instance="exec-main",
            physical_host_id="host-main",
            generation=1, platform="linux/amd64", docker_identity_kind="oci_config",
            supported_steps=SUPPORTED_STEPS, capacity=node_cap,
        )
        reg_rec = TargetRegistration(
            target_id="target-rec", installation_id="inst-rec", executor_instance="exec-rec",
            physical_host_id="host-rec",
            generation=1, platform="linux/amd64", docker_identity_kind="oci_config",
            supported_steps=SUPPORTED_STEPS, capacity=node_cap,
        )
        reg_zero = TargetRegistration(
            target_id="target-zero", installation_id="inst-zero", executor_instance="exec-zero",
            physical_host_id="host-zero",
            generation=1, platform="linux/amd64", docker_identity_kind="oci_config",
            supported_steps=SUPPORTED_STEPS, capacity=node_cap,
        )
        reg_arm64 = TargetRegistration(
            target_id="target-arm64", installation_id="inst-arm64", executor_instance="exec-arm64",
            physical_host_id="host-arm64",
            generation=1, platform="linux/arm64", docker_identity_kind="oci_config",
            supported_steps=SUPPORTED_STEPS, capacity=node_cap,
        )

        tok_main = "chra1_" + ("A" * 43)
        tok_rec = "chra1_" + ("R" * 43)
        tok_zero = "chra1_" + ("W" * 43)
        tok_arm64 = "chra1_" + ("M" * 43)

        hub.register_target_hosts(reg_main, reg_rec, reg_zero, reg_arm64)
        with UnitOfWork(hub.api.normal) as uow:
            for reg, cred_id, tok in (
                (reg_main, "cred-main", tok_main),
                (reg_rec, "cred-rec", tok_rec),
                (reg_zero, "cred-zero", tok_zero),
                (reg_arm64, "cred-arm64", tok_arm64),
            ):
                register_target(
                    uow, PROJECT,
                    collect_target_registration(SimpleNamespace(read_registration=lambda r=reg: r)),
                    allow_api_bootstrap=True,
                )
                enroll_remote(
                    uow, credential_id=cred_id, project_id=PROJECT,
                    target_id=reg.target_id, installation_id=reg.installation_id,
                    token=SecretStr(tok), expires_at=datetime.now(UTC) + timedelta(hours=2),
                    allow_api_bootstrap=True,
                )

        # 创建环境绑定：A/B/C 全部绑定到 target-main（同机多环境），另有 rec / zero / arm64
        env_a_res = delivery_app.command(
            hub.actor, PROJECT,
            CreateEnvironmentRequest(environment_id="env-a", target_id="target-main", installation_id="inst-main"),
            idempotency_key="cr-env-a",
        ).body
        env_a = env_a_res.object_id
        env_b = delivery_app.command(
            hub.actor, PROJECT,
            CreateEnvironmentRequest(environment_id="env-b", target_id="target-main", installation_id="inst-main"),
            idempotency_key="cr-env-b",
        ).body.object_id
        env_c = delivery_app.command(
            hub.actor, PROJECT,
            CreateEnvironmentRequest(environment_id="env-c", target_id="target-main", installation_id="inst-main"),
            idempotency_key="cr-env-c",
        ).body.object_id
        env_rec = delivery_app.command(
            hub.actor, PROJECT,
            CreateEnvironmentRequest(environment_id="env-rec", target_id="target-rec", installation_id="inst-rec"),
            idempotency_key="cr-env-rec",
        ).body.object_id
        env_zero = delivery_app.command(
            hub.actor, PROJECT,
            CreateEnvironmentRequest(environment_id="env-zero", target_id="target-zero", installation_id="inst-zero"),
            idempotency_key="cr-env-zero",
        ).body.object_id
        env_arm64 = delivery_app.command(
            hub.actor, PROJECT,
            CreateEnvironmentRequest(environment_id="env-arm64", target_id="target-arm64", installation_id="inst-arm64"),
            idempotency_key="cr-env-arm64",
        ).body.object_id

        # 登记 ReleaseManifest
        cache_manifest_a = _sha(f"manifest:linux/amd64:rel-a:cache:{role_images['cache'][1]}".encode("utf-8"))
        with UnitOfWork(hub.api.normal) as uow:
            manifest_a = _seed_release(
                uow, project_id=PROJECT, actor=hub.actor, command_id=env_a_res.command_id,
                compose_source=compose_a, role_images=role_images, descriptor=descriptor_5,
                platform="linux/amd64", release_tag="rel-a", with_migrations=True,
                registry_references={"cache": (f"registry.example.test/p3/cache@{cache_manifest_a}",)},
            )
            manifest_b = _seed_release(
                uow, project_id=PROJECT, actor=hub.actor, command_id=env_a_res.command_id,
                compose_source=compose_b, role_images=role_images, descriptor=descriptor_5,
                platform="linux/amd64", release_tag="rel-b", with_migrations=True,
            )
            manifest_rec = _seed_release(
                uow, project_id=PROJECT, actor=hub.actor, command_id=env_a_res.command_id,
                compose_source=compose_rec, role_images=role_images, descriptor=descriptor_5,
                platform="linux/amd64", release_tag="rel-rec", with_migrations=True,
            )
            manifest_zero = _seed_release(
                uow, project_id=PROJECT, actor=hub.actor, command_id=env_a_res.command_id,
                compose_source=compose_zero, role_images={"worker": role_images["worker"]},
                descriptor=descriptor_zero, platform="linux/amd64", release_tag="rel-zero",
                with_migrations=False,
            )
            manifest_arm64 = _seed_release(
                uow, project_id=PROJECT, actor=hub.actor, command_id=env_a_res.command_id,
                compose_source=compose_a, role_images=role_images, descriptor=descriptor_5,
                platform="linux/arm64", release_tag="rel-arm64", with_migrations=True,
            )

        # 启动 FastAPI Hub 应用与真实 /remote/v1 Uvicorn 通道
        app = import_module("services.hub-api.app").create_app()
        sync_epoch = "universal-compose-release"
        app.state.runtime = SimpleNamespace(
            pools=hub.api,
            client=hub.client,
            projects=projects,
            delivery=delivery_app,
            sync_epoch=sync_epoch,
            queries=QueryApplication(hub.api.normal, sync_epoch),
            preview_environments=SimpleNamespace(
                installation=SimpleNamespace(
                    management_origin="http://testserver",
                    preview_domain="preview.invalid",
                ),
            ),
        )
        http = TestClient(app)
        hdr = {"Authorization": f"Bearer {owner_token}", "X-CloudHelm-Api-Schema": API_SCHEMA}

        remote_app = RemoteApplication(hub.worker.normal, client=hub.client)
        remote_http_app = create_remote_app(remote_app)
        remote_url, remote_server, remote_thread = _start_remote_uvicorn(remote_http_app)

        def _stop_remote_uvicorn() -> None:
            remote_server.should_exit = True
            remote_thread.join(timeout=5.0)

        stack.callback(_stop_remote_uvicorn)

        # Patch 离线环境验证钩子（与 check_secrets_stage_c.py 保持一致）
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

        # ----------------------------------------------------------------------
        # 创建项目级 registry_credentials，验证 api 数据库角色不可读密文
        # ----------------------------------------------------------------------
        reg_cred_resp = http.post(
            f"/api/projects/{PROJECT}/registry-credentials",
            headers=hdr,
            json={
                "name": "cr-private-reg",
                "registry_host": "registry.example.test",
                "auth_kind": "basic",
                "username": "cr-puller",
                "secret": registry_secret_plain,
            },
        )
        assert reg_cred_resp.status_code == 201, reg_cred_resp.text
        reg_cred_json = reg_cred_resp.json()
        assert registry_secret_plain not in reg_cred_resp.text
        reg_cred_id = reg_cred_json["credential_id"]

        # 数据库内核权限隔离：api 角色读取密文表必须抛出 permission denied (SQLSTATE 42501)
        api_reg_read_blocked = False
        with UnitOfWork(hub.api.normal) as uow:
            try:
                with uow.connection.begin_nested():
                    uow.connection.execute(select(registry_credential_payloads.c.ciphertext).limit(1)).all()
            except ProgrammingError as exc:
                assert getattr(exc.orig, "sqlstate", None) == "42501" or "permission denied" in str(exc).lower(), str(exc)
                api_reg_read_blocked = True
        assert api_reg_read_blocked, "api role unexpectedly read registry_credential_payloads"

        api_env_secret_read_blocked = False
        with UnitOfWork(hub.api.normal) as uow:
            try:
                with uow.connection.begin_nested():
                    uow.connection.execute(select(environment_secret_payloads.c.ciphertext).limit(1)).all()
            except ProgrammingError as exc:
                assert getattr(exc.orig, "sqlstate", None) == "42501" or "permission denied" in str(exc).lower(), str(exc)
                api_env_secret_read_blocked = True
        assert api_env_secret_read_blocked, "api role unexpectedly read environment_secret_payloads"

        # 为目标环境批量录入环境密钥与配置文件的辅助函数
        def _seed_env_secrets_and_configs(
            binding_id: str,
            *,
            large_files: bool,
            pg_pw: str = pg_password_v1,
            db_url: str = db_url_plain,
        ) -> dict[str, str]:
            tls_bytes = tls_cert_plain if large_files else b"-----BEGIN CERTIFICATE-----\nSMALL-TLS\n-----END CERTIFICATE-----\n"
            ca_bytes = ca_bundle_plain if large_files else b"-----BEGIN CERTIFICATE-----\nSMALL-CA\n-----END CERTIFICATE-----\n"
            cfg_text = app_config_plain if large_files else '{"phase":3,"small":true}\n'

            refs: dict[str, str] = {}
            for name, val in (
                ("POSTGRES_PASSWORD", pg_pw),
                ("DATABASE_URL", db_url),
                ("SHARED_API_TOKEN", shared_token_plain),
                ("JWT_PUBLIC_PEM", MULTILINE_JWT_PEM),
            ):
                resp = http.post(
                    f"/api/projects/{PROJECT}/environments/{binding_id}/secrets",
                    headers=hdr,
                    json={"name": name, "kind": "env", "value": val},
                )
                assert resp.status_code == 201, resp.text
                assert val not in resp.text
                refs[name] = resp.json()["secret_ref"]

            for name, raw_bytes, fname in (
                ("tls_cert_pem", tls_bytes, "tls_cert.pem"),
                ("ca_bundle_pem", ca_bytes, "ca_bundle.pem"),
            ):
                resp = http.post(
                    f"/api/projects/{PROJECT}/environments/{binding_id}/secrets",
                    headers=hdr,
                    json={
                        "name": name,
                        "kind": "file",
                        "content_base64": base64.b64encode(raw_bytes).decode("ascii"),
                        "filename": fname,
                    },
                )
                assert resp.status_code == 201, resp.text
                assert resp.json()["content_sha256"] == _sha(raw_bytes)
                refs[name] = resp.json()["secret_ref"]

            cfg_resp = http.post(
                f"/api/projects/{PROJECT}/environments/{binding_id}/config-files",
                headers=hdr,
                json={"slot_name": "app_config", "content_utf8": cfg_text},
            )
            assert cfg_resp.status_code == 201, cfg_resp.text
            cfg_body = cfg_resp.json()
            assert cfg_body["content_sha256"] == _sha(cfg_text.encode("utf-8"))
            cfg_files = {
                "app_config": {
                    "file_version_id": cfg_body["file_version_id"],
                    "content_sha256": cfg_body["content_sha256"],
                },
            }
            return refs, cfg_files

        refs_a, cfgs_a = _seed_env_secrets_and_configs(env_a, large_files=True)
        refs_b, cfgs_b = _seed_env_secrets_and_configs(env_b, large_files=False)
        refs_c, cfgs_c = _seed_env_secrets_and_configs(env_c, large_files=False)
        refs_rec, cfgs_rec = _seed_env_secrets_and_configs(env_rec, large_files=False)
        refs_arm64, cfgs_arm64 = _seed_env_secrets_and_configs(env_arm64, large_files=False)

        # 上报所有初始空环境观察
        empty_state = EnvironmentState(environment_revision=0)
        _observe_and_send(remote_app, tok_main, reg_main, env_a, empty_state)
        _observe_and_send(remote_app, tok_main, reg_main, env_b, empty_state)
        _observe_and_send(remote_app, tok_main, reg_main, env_c, empty_state)
        _observe_and_send(remote_app, tok_rec, reg_rec, env_rec, empty_state)
        _observe_and_send(remote_app, tok_zero, reg_zero, env_zero, empty_state)
        _observe_and_send(remote_app, tok_arm64, reg_arm64, env_arm64, empty_state)

        # ----------------------------------------------------------------------
        # 验收点 2b & 3：部署环境 A（40% 配额、5 服务、>512 KiB bundle、Registry 解密、
        # 通用命令迁移 20261224-go-001、非 root 挂载、多行 PEM、零漂移、0 端口探针、5 条 evidence）
        # ----------------------------------------------------------------------
        cache_art_a = next(art for art in manifest_a.artifacts if art.role == "cache")
        prep_a = http.post(
            f"/api/projects/{PROJECT}/environments/{env_a}/prepare-deployment",
            headers={**hdr, "Idempotency-Key": "cr-prep-env-a"},
            json={
                "release_id": manifest_a.release_id,
                "parameters": {
                    "SHARED_GREETING": "hello-env-a",
                    "API_HOST": "api",
                    "MAX_RETRIES": "3",
                    "ENABLE_METRICS": "true",
                    "CALLBACK_URL": "https://hooks.example.test/p3",
                    "WEB_BANNER": "ComposeRelease Env-A Web",
                },
                "secret_refs": refs_a,
                "config_files": cfgs_a,
                "resources": quota_40.model_dump(mode="json"),
                "registry_sources": [
                    {
                        "role": "cache",
                        "registry_host": "registry.example.test",
                        "repository": "p3/cache",
                        "manifest_digest": cache_art_a.manifest_digest,
                        "config_digest": cache_art_a.config_digest,
                        "platform": "linux/amd64",
                        "credential_id": reg_cred_id,
                    },
                ],
            },
        )
        assert prep_a.status_code == 201, prep_a.text
        plan_a_id = prep_a.json()["plan_id"]
        plan_a_digest = prep_a.json()["plan_digest"]

        appr_a = http.post(
            f"/api/projects/{PROJECT}/deployment-plans/{plan_a_id}/approvals",
            headers={**hdr, "Idempotency-Key": "cr-approve-env-a"},
            json={"plan_digest": plan_a_digest},
        )
        assert appr_a.status_code == 200, appr_a.text
        op_a_id = appr_a.json()["operation_id"]

        polled_a = remote_app.poll(
            SecretStr(tok_main), RemotePoll(executor_instance=reg_main.executor_instance, generation=1),
        )
        assert polled_a.kind == "deployment" and polled_a.status == "ready" and polled_a.deployment is not None
        dep_a = polled_a.deployment
        ns_a = dep_a.plan.binding.namespace
        cleanup_namespaces.add(ns_a)

        # 建立主节点 Remote Agent 执行环境（包含真实 Channel 与共享 FrontendLoopback）
        node_tmp = stack.enter_context(TemporaryDirectory(prefix="cr-node-main-", dir="/tmp"))
        node_root = Path(node_tmp)
        state_dir = node_root / "state"
        state_dir.mkdir(mode=0o700)
        tok_main_file = node_root / "main.token"
        fd = os.open(tok_main_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(tok_main)

        channel_main = remote_channel.Channel(remote_url, tok_main_file)
        stack.callback(channel_main.close)

        book_main = stack.enter_context(closing(remote_ledger.Ledger(state_dir, reg_main.installation_id, initialize=True)))
        docker_main = remote_docker.Docker(node_root / "docker-pub", "/var/run/docker.sock")
        resources_main = SimpleNamespace(
            mount=node_root,
            parent="",
            verify=lambda req: {"available_bytes": req.disk_bytes},
            authorize_network=lambda net_id, ns: None,
        )
        loopback_main = remote_loopback.FrontendLoopback()
        stack.callback(loopback_main.close)
        backend_main = remote_backend.Backend(book_main, docker_main, resources_main, channel_main)
        backend_main.loopback = loopback_main
        backend_main.validate(dep_a)
        book_main.receive(dep_a)

        # 核对计划健康探针：worker 为 process，api/web 为 http，db/cache 为 tcp
        probes_a = {item["service"]: item["kind"] for item in dep_a.plan.step_inputs["health_verify"]["probes"]}
        assert probes_a["worker"] == "process", probes_a
        assert probes_a["api"] == "http" and probes_a["web"] == "http", probes_a
        assert probes_a["db"] == "tcp" and probes_a["cache"] == "tcp", probes_a

        # 步骤 1: artifact_prepare -> 凭 artifact_prepare 许可仅下发 registry_credentials，绝不下发业务密钥/配置文件
        step_results_a: list[RemoteStepResult] = []
        permit_a_art = _issue_permit(remote_app, tok_main, reg_main, dep_a, "artifact_prepare", empty_state, step_results_a)
        book_main.accept(op_a_id, "artifact_prepare", permit_a_art)
        book_main.intent(op_a_id, "artifact_prepare", dep_a.plan.steps[0].input_digest, permit_a_art.grant.grant_id)

        raw_art_bundle_http = httpx.post(
            f"{remote_url}/remote/v1/operations/{op_a_id}/bundle-inputs",
            headers={"Authorization": f"Bearer {tok_main}"},
            json={
                "permit_id": permit_a_art.grant.grant_id,
                "executor_instance": reg_main.executor_instance,
                "generation": 1,
            },
            timeout=30.0,
        )
        assert raw_art_bundle_http.status_code == 200, raw_art_bundle_http.text
        parsed_art_bundle = RemoteBundleInputs.model_validate(raw_art_bundle_http.json())
        assert len(parsed_art_bundle.secrets) == 0 and len(parsed_art_bundle.config_files) == 0, parsed_art_bundle
        assert len(parsed_art_bundle.registry_credentials) == 1
        reg_item = parsed_art_bundle.registry_credentials[0]
        assert reg_item.credential_id == reg_cred_id
        assert reg_item.registry_host == "registry.example.test"
        assert base64.b64decode(reg_item.secret_base64).decode("utf-8") == registry_secret_plain

        # 通过真实 remote_channel.Channel 在 artifact_prepare 步仅拉取 registry 凭据
        backend_main._ensure_bundle_inputs(dep_a, permit_a_art.grant.grant_id, services=(), require_registry=True)
        assert not backend_main.has_managed_inputs(dep_a)
        assert reg_cred_id in backend_main._registry_credentials.get(op_a_id, {})
        backend_main._registry_credentials.pop(op_a_id, None)

        _tag_local_images_for_plan(dep_a, role_images, cleanup_images)
        res_a_art = RemoteStepResult(
            operation_id=op_a_id,
            plan_digest=dep_a.plan_digest,
            step_id="artifact_prepare",
            input_digest=dep_a.plan.steps[0].input_digest,
            grant_id=permit_a_art.grant.grant_id,
            executor_instance=reg_main.executor_instance,
            generation=1,
            status="succeeded",
            state=empty_state,
            evidence_digest=delivery_digest({"step": "artifact_prepare", "op": op_a_id}),
            observed_at=datetime.now(UTC),
        )
        book_main.finish(res_a_art)
        remote_app.report(SecretStr(tok_main), res_a_art)
        step_results_a.append(res_a_art)

        # 步骤 2: runtime_input_check（真实由 Backend 执行无明文预检）
        step_rt = next(s for s in dep_a.plan.steps if s.step_id == "runtime_input_check")
        permit_a_rt = _issue_permit(remote_app, tok_main, reg_main, dep_a, "runtime_input_check", empty_state, step_results_a)
        book_main.accept(op_a_id, "runtime_input_check", permit_a_rt)
        book_main.intent(op_a_id, "runtime_input_check", step_rt.input_digest, permit_a_rt.grant.grant_id)
        out_rt = backend_main.execute(dep_a, step_rt, 1, grant_id=permit_a_rt.grant.grant_id)
        assert out_rt["status"] == "succeeded", out_rt
        res_a_rt = RemoteStepResult(
            operation_id=op_a_id,
            plan_digest=dep_a.plan_digest,
            step_id="runtime_input_check",
            input_digest=step_rt.input_digest,
            grant_id=permit_a_rt.grant.grant_id,
            executor_instance=reg_main.executor_instance,
            generation=1,
            status="succeeded",
            state=backend_main.last_state,
            evidence_digest=delivery_digest({"step": "runtime_input_check", "op": op_a_id}),
            observed_at=datetime.now(UTC),
        )
        book_main.finish(res_a_rt)
        remote_app.report(SecretStr(tok_main), res_a_rt)
        step_results_a.append(res_a_rt)

        # 步骤 2b（如有）: database_prepare（首装迁移前先初始化数据库容器）
        step_dbp = next((s for s in dep_a.plan.steps if s.step_id == "database_prepare"), None)
        if step_dbp is not None:
            permit_a_dbp = _issue_permit(remote_app, tok_main, reg_main, dep_a, "database_prepare", step_results_a[-1].state, step_results_a)
            book_main.accept(op_a_id, "database_prepare", permit_a_dbp)
            book_main.intent(op_a_id, "database_prepare", step_dbp.input_digest, permit_a_dbp.grant.grant_id)
            out_dbp = backend_main.execute(dep_a, step_dbp, 1, grant_id=permit_a_dbp.grant.grant_id)
            assert out_dbp["status"] == "succeeded", out_dbp
            res_a_dbp = RemoteStepResult(
                operation_id=op_a_id,
                plan_digest=dep_a.plan_digest,
                step_id="database_prepare",
                input_digest=step_dbp.input_digest,
                grant_id=permit_a_dbp.grant.grant_id,
                executor_instance=reg_main.executor_instance,
                generation=1,
                status="succeeded",
                state=backend_main.last_state,
                evidence_digest=delivery_digest({"step": "database_prepare", "op": op_a_id}),
                observed_at=datetime.now(UTC),
            )
            book_main.finish(res_a_dbp)
            remote_app.report(SecretStr(tok_main), res_a_dbp)
            step_results_a.append(res_a_dbp)
            _observe_and_send(remote_app, tok_main, reg_main, env_a, res_a_dbp.state)

        # 步骤 3: database_migrate（验收点 2b：真实经 migration.py 在隔离容器执行 command & version_command）
        step_mig = next(s for s in dep_a.plan.steps if s.step_id == "database_migrate")
        permit_a_mig = _issue_permit(remote_app, tok_main, reg_main, dep_a, "database_migrate", step_results_a[-1].state, step_results_a)
        book_main.accept(op_a_id, "database_migrate", permit_a_mig)
        book_main.intent(op_a_id, "database_migrate", step_mig.input_digest, permit_a_mig.grant.grant_id)
        out_mig = backend_main.execute(dep_a, step_mig, 1, grant_id=permit_a_mig.grant.grant_id)
        assert out_mig["status"] == "succeeded", out_mig
        assert out_mig["database_revision"] == CUSTOM_MIGRATION_VERSION, out_mig
        assert backend_main.last_state.database_revision == CUSTOM_MIGRATION_VERSION
        res_a_mig = RemoteStepResult(
            operation_id=op_a_id,
            plan_digest=dep_a.plan_digest,
            step_id="database_migrate",
            input_digest=step_mig.input_digest,
            grant_id=permit_a_mig.grant.grant_id,
            executor_instance=reg_main.executor_instance,
            generation=1,
            status="succeeded",
            state=backend_main.last_state,
            evidence_digest=delivery_digest({"step": "database_migrate", "op": op_a_id}),
            observed_at=datetime.now(UTC),
            database_operation_id=out_mig["database_operation_id"],
            database_input_digest=out_mig["database_input_digest"],
            database_postchecks=tuple(out_mig["database_postchecks"]),
        )
        book_main.finish(res_a_mig)
        remote_app.report(SecretStr(tok_main), res_a_mig)
        step_results_a.append(res_a_mig)
        _observe_and_send(remote_app, tok_main, reg_main, env_a, res_a_mig.state)

        # 步骤 4: service_update -> 凭 service_update 许可验证大加密包 (> 512 KiB) 并启动其余 4 个服务
        step_svc = next(s for s in dep_a.plan.steps if s.step_id == "service_update")
        permit_a_svc = _issue_permit(remote_app, tok_main, reg_main, dep_a, "service_update", res_a_mig.state, step_results_a)
        book_main.accept(op_a_id, "service_update", permit_a_svc)
        book_main.intent(op_a_id, "service_update", step_svc.input_digest, permit_a_svc.grant.grant_id)

        raw_bundle_http = httpx.post(
            f"{remote_url}/remote/v1/operations/{op_a_id}/bundle-inputs",
            headers={"Authorization": f"Bearer {tok_main}"},
            json={
                "permit_id": permit_a_svc.grant.grant_id,
                "executor_instance": reg_main.executor_instance,
                "generation": 1,
            },
            timeout=30.0,
        )
        assert raw_bundle_http.status_code == 200, raw_bundle_http.text
        bundle_bytes_len = len(raw_bundle_http.content)
        assert bundle_bytes_len > 524_288, f"expected bundle > 512 KiB, got {bundle_bytes_len}"
        parsed_bundle = RemoteBundleInputs.model_validate(raw_bundle_http.json())
        assert len(parsed_bundle.secrets) > 0 and len(parsed_bundle.config_files) > 0
        assert len(parsed_bundle.registry_credentials) == 0

        downtime_a = tuple(dep_a.plan.step_inputs["service_update"]["downtime_services"])
        backend_main._ensure_bundle_inputs(dep_a, permit_a_svc.grant.grant_id, services=downtime_a)
        assert backend_main.has_managed_inputs(dep_a)

        out_svc = backend_main.execute(dep_a, step_svc, 1, grant_id=permit_a_svc.grant.grant_id)
        assert out_svc["status"] == "succeeded", out_svc
        state_a_after_svc = backend_main.observe(dep_a)
        assert not state_a_after_svc.unregistered_resources, state_a_after_svc.unregistered_resources
        assert set(state_a_after_svc.services) == {"db", "cache", "api", "web", "worker"}
        assert all(svc.state == "running" for svc in state_a_after_svc.services.values())
        res_a_svc = RemoteStepResult(
            operation_id=op_a_id,
            plan_digest=dep_a.plan_digest,
            step_id="service_update",
            input_digest=step_svc.input_digest,
            grant_id=permit_a_svc.grant.grant_id,
            executor_instance=reg_main.executor_instance,
            generation=1,
            status="succeeded",
            state=state_a_after_svc,
            evidence_digest=delivery_digest({"step": "service_update", "op": op_a_id}),
            observed_at=datetime.now(UTC),
        )
        book_main.finish(res_a_svc)
        remote_app.report(SecretStr(tok_main), res_a_svc)
        step_results_a.append(res_a_svc)
        _observe_and_send(remote_app, tok_main, reg_main, env_a, res_a_svc.state)

        # 步骤 5: health_verify -> 真实执行 Backend._probe，且监控 docker.command 证明零次 docker exec
        step_hlth = next(s for s in dep_a.plan.steps if s.step_id == "health_verify")
        permit_a_hlth = _issue_permit(remote_app, tok_main, reg_main, dep_a, "health_verify", res_a_svc.state, step_results_a)
        book_main.accept(op_a_id, "health_verify", permit_a_hlth)
        book_main.intent(op_a_id, "health_verify", step_hlth.input_digest, permit_a_hlth.grant.grant_id)

        _wait_probe_pass(backend_main, dep_a)
        exec_calls: list[tuple[str, ...]] = []
        orig_docker_cmd = docker_main.command

        def _spy_docker_cmd(*args, **kwargs):
            if args and args[0] == "exec":
                exec_calls.append(tuple(str(a) for a in args))
            return orig_docker_cmd(*args, **kwargs)

        with patch.object(docker_main, "command", side_effect=_spy_docker_cmd):
            restart_baseline: dict[str, int] = {}
            backend_main._probe(dep_a, restart_baseline=restart_baseline)
            time.sleep(0.4)
            backend_main._probe(dep_a, restart_baseline=restart_baseline)
        assert exec_calls == [], f"HTTP/TCP/process probes should not invoke docker exec, got {exec_calls}"

        state_a_live = backend_main.observe(dep_a)
        assert not state_a_live.unregistered_resources, state_a_live.unregistered_resources
        hlth_finished = datetime.now(UTC)
        res_a_hlth = RemoteStepResult(
            operation_id=op_a_id,
            plan_digest=dep_a.plan_digest,
            step_id="health_verify",
            input_digest=step_hlth.input_digest,
            grant_id=permit_a_hlth.grant.grant_id,
            executor_instance=reg_main.executor_instance,
            generation=1,
            status="succeeded",
            state=state_a_live,
            evidence_digest=delivery_digest({"step": "health_verify", "op": op_a_id}),
            observed_at=hlth_finished,
            health_started_at=hlth_finished - timedelta(seconds=31),
            health_finished_at=hlth_finished,
            health_samples=2,
        )
        book_main.finish(res_a_hlth)
        book_main.complete(dep_a, state_a_live)
        remote_app.report(SecretStr(tok_main), res_a_hlth)
        step_results_a.append(res_a_hlth)

        # 上报 5 条 evidence（≥4 服务）的 RemoteObservationRequest
        _observe_and_send(
            remote_app, tok_main, reg_main, env_a, state_a_live,
            with_evidence=True, active_ports=loopback_main.active_ports(env_a),
        )

        # 核实真实 Docker 容器字段（DnsOptions/StopTimeout/ShmSize/Init/Tmpfs/egress_net）与 1:1 漂移为 0
        api_inspect = docker_main.inspect(f"{ns_a}-api")
        assert api_inspect["HostConfig"]["DnsOptions"] == ["ndots:0", "timeout:3", "attempts:2"]
        assert api_inspect["Config"]["StopTimeout"] == 12
        assert api_inspect["HostConfig"]["ShmSize"] == 64 * 1024 * 1024
        assert api_inspect["HostConfig"]["Init"] is True
        assert api_inspect["HostConfig"]["Tmpfs"] == {"/tmp": "rw,nosuid,nodev,noexec,size=16777216,mode=1777"}
        assert api_inspect["HostConfig"]["ExtraHosts"] == ["partner.internal:127.0.0.1"]
        assert api_inspect["HostConfig"]["Memory"] == 192 * 1024 * 1024
        assert api_inspect["HostConfig"]["NanoCpus"] == 500_000_000
        assert api_inspect["HostConfig"]["PidsLimit"] == 64
        assert api_inspect["Config"]["User"] == NON_ROOT_USER
        assert set(api_inspect["NetworkSettings"]["Networks"]) == {f"{ns_a}-internal_net", f"{ns_a}-egress_net"}

        net_internal_info = docker_main.api("GET", f"/networks/{ns_a}-internal_net")
        net_egress_info = docker_main.api("GET", f"/networks/{ns_a}-egress_net")
        assert net_internal_info["Internal"] is True
        assert net_egress_info["Internal"] is False

        drift_zero_roles: list[str] = []
        for role in ("db", "cache", "api", "web", "worker"):
            actual = docker_main.inspect(f"{ns_a}-{role}")
            matched = remote_obs.container_matches_spec(
                docker_main, dep_a, role, actual, backend_main._environment(dep_a, role),
            )
            assert matched, f"container_matches_spec drift detected on role={role}"
            drift_zero_roles.append(role)

        # 通过容器内实测非 root 账号读取只读机密/配置（0400/0440 严格生效）、写入拒绝及多行 PEM 原始字节完整保留
        api_info_direct = httpx.get(f"http://127.0.0.1:{port_a_api}/api/info?tag=direct", timeout=10.0)
        assert api_info_direct.status_code == 200, api_info_direct.text
        info_a = api_info_direct.json()
        assert info_a["uid"] == NON_ROOT_UID and info_a["gid"] == NON_ROOT_GID and info_a["uid"] != 0
        assert info_a["tls_cert"]["readable"] is True and info_a["tls_cert"]["sha256"] == _sha(tls_cert_plain)
        assert info_a["tls_cert"]["mode"] == "0o400" and info_a["tls_cert"]["ro_blocked"] is True
        assert info_a["ca_bundle"]["readable"] is True and info_a["ca_bundle"]["sha256"] == _sha(ca_bundle_plain)
        assert info_a["ca_bundle"]["mode"] == "0o440" and info_a["ca_bundle"]["ro_blocked"] is True
        assert info_a["app_config"]["readable"] is True and info_a["app_config"]["sha256"] == _sha(app_config_plain.encode("utf-8"))
        assert info_a["app_config"]["ro_blocked"] is True

        # 显式验证改属主失败时必须拒绝落盘且绝不降级为 0444
        chown_probe = node_root / "chown-deny-probe.pem"
        with patch("os.fchown", side_effect=PermissionError("chown denied")):
            try:
                remote_containers._atomic_write_readonly(
                    chown_probe, b"secret-probe", 0o400,
                    uid=NON_ROOT_UID + 999, gid=NON_ROOT_GID + 999,
                    is_secret=True, role="api", target="/etc/p3/secrets/tls_cert.pem",
                )
            except remote_ledger.RemoteError as err:
                assert str(err) == "remote_secret_file_permissions_invalid", err
            else:
                raise AssertionError("fchown 失败时必须拒绝机密文件落盘")
        assert not chown_probe.exists()
        assert info_a["jwt_pem_sha256"] == _sha(MULTILINE_JWT_PEM.encode("utf-8"))
        assert info_a["jwt_pem_newlines"] == MULTILINE_JWT_PEM.count("\n")
        assert info_a["jwt_pem_leading_ws"] is True and info_a["jwt_pem_trailing_ws"] is True
        assert info_a["api_endpoint"] == "http://api:8000/v1"
        assert info_a["token_ttl"] == "3600" and info_a["api_key_header"] == "X-CloudHelm-Key"
        assert info_a["scalar_port"] == "8000" and info_a["scalar_debug"] == "false" and info_a["empty_str"] == ""

        # ----------------------------------------------------------------------
        # 验收点 5：单机多环境共存（环境 B 40% + remaining_target_capacity + 环境 C 30% 超限拒绝）
        # ----------------------------------------------------------------------
        with UnitOfWork(hub.api.normal) as uow:
            rem_after_a = remaining_target_capacity(uow.connection, target=reg_main)
        assert rem_after_a == ResourceVector(
            memory_mib=1200, cpu_millicores=2400, disk_bytes=6 * 1024**3, pids=300,
        ), rem_after_a

        prep_b = http.post(
            f"/api/projects/{PROJECT}/environments/{env_b}/prepare-deployment",
            headers={**hdr, "Idempotency-Key": "cr-prep-env-b"},
            json={
                "release_id": manifest_b.release_id,
                "parameters": {
                    "SHARED_GREETING": "hello-env-b",
                    "API_HOST": "api",
                    "MAX_RETRIES": "2",
                    "ENABLE_METRICS": "false",
                    "CALLBACK_URL": "https://hooks.example.test/cr-b",
                    "WEB_BANNER": "ComposeRelease Env-B Web",
                },
                "secret_refs": refs_b,
                "config_files": cfgs_b,
                "resources": quota_40.model_dump(mode="json"),
            },
        )
        assert prep_b.status_code == 201, prep_b.text
        plan_b_id = prep_b.json()["plan_id"]
        plan_b_digest = prep_b.json()["plan_digest"]
        appr_b = http.post(
            f"/api/projects/{PROJECT}/deployment-plans/{plan_b_id}/approvals",
            headers={**hdr, "Idempotency-Key": "cr-approve-env-b"},
            json={"plan_digest": plan_b_digest},
        )
        assert appr_b.status_code == 200, appr_b.text
        op_b_id = appr_b.json()["operation_id"]

        polled_b = remote_app.poll(
            SecretStr(tok_main), RemotePoll(executor_instance=reg_main.executor_instance, generation=1),
        )
        assert polled_b.kind == "deployment" and polled_b.status == "ready" and polled_b.deployment is not None
        dep_b = polled_b.deployment
        ns_b = dep_b.plan.binding.namespace
        cleanup_namespaces.add(ns_b)

        backend_main.validate(dep_b)
        book_main.receive(dep_b)
        step_results_b: list[RemoteStepResult] = []
        current_b_state = empty_state

        for step in dep_b.plan.steps:
            permit_b = _issue_permit(remote_app, tok_main, reg_main, dep_b, step.step_id, current_b_state, step_results_b)
            book_main.accept(op_b_id, step.step_id, permit_b)
            book_main.intent(op_b_id, step.step_id, step.input_digest, permit_b.grant.grant_id)

            extra_fields: dict[str, object] = {}
            if step.step_id == "artifact_prepare":
                if backend_main._needed_registry_credential_ids(dep_b):
                    backend_main._ensure_bundle_inputs(
                        dep_b, permit_b.grant.grant_id, services=(), require_registry=True,
                    )
                _tag_local_images_for_plan(dep_b, role_images, cleanup_images)
                next_state = empty_state
            elif step.step_id == "health_verify":
                _wait_probe_pass(backend_main, dep_b)
                next_state = backend_main.observe(dep_b)
                fin = datetime.now(UTC)
                extra_fields = {
                    "health_started_at": fin - timedelta(seconds=31),
                    "health_finished_at": fin,
                    "health_samples": 2,
                }
            else:
                out_b = backend_main.execute(dep_b, step, 1, grant_id=permit_b.grant.grant_id)
                assert out_b["status"] == "succeeded", (step.step_id, out_b)
                next_state = backend_main.observe(dep_b)
                if step.step_id == "database_migrate":
                    assert out_b["database_revision"] == CUSTOM_MIGRATION_VERSION
                    extra_fields = {
                        "database_operation_id": out_b["database_operation_id"],
                        "database_input_digest": out_b["database_input_digest"],
                        "database_postchecks": tuple(out_b["database_postchecks"]),
                    }

            res_b = RemoteStepResult(
                operation_id=op_b_id,
                plan_digest=dep_b.plan_digest,
                step_id=step.step_id,
                input_digest=step.input_digest,
                grant_id=permit_b.grant.grant_id,
                executor_instance=reg_main.executor_instance,
                generation=1,
                status="succeeded",
                state=next_state,
                evidence_digest=delivery_digest({"step": step.step_id, "op": op_b_id}),
                observed_at=extra_fields.get("health_finished_at", datetime.now(UTC)),
                **extra_fields,
            )
            book_main.finish(res_b)
            if step.step_id == "health_verify":
                book_main.complete(dep_b, next_state)
            remote_app.report(SecretStr(tok_main), res_b)
            step_results_b.append(res_b)
            current_b_state = next_state
            _observe_and_send(
                remote_app, tok_main, reg_main, env_b, current_b_state,
                with_evidence=(step.step_id == "health_verify"),
                active_ports=loopback_main.active_ports(env_b),
            )

        # 验证两个环境在同一节点和同一个 FrontendLoopback 实例上共存互不干扰
        obs_a_coexist = backend_main.observe_binding(dep_a.plan.binding)
        obs_b_coexist = backend_main.observe_binding(dep_b.plan.binding)
        assert not obs_a_coexist.unregistered_resources and not obs_b_coexist.unregistered_resources
        ports_a_active = set(loopback_main.active_ports(env_a))
        ports_b_active = set(loopback_main.active_ports(env_b))
        assert {port_a_web, port_a_api} <= ports_a_active
        assert {port_b_web, port_b_api} <= ports_b_active
        assert ports_a_active.isdisjoint(ports_b_active)

        who_a = httpx.get(f"http://127.0.0.1:{port_a_web}/whoami", timeout=5.0).json()
        who_b = httpx.get(f"http://127.0.0.1:{port_b_web}/whoami", timeout=5.0).json()
        assert who_a["banner"] == "ComposeRelease Env-A Web" and who_b["banner"] == "ComposeRelease Env-B Web"

        with UnitOfWork(hub.api.normal) as uow:
            rem_after_ab = remaining_target_capacity(uow.connection, target=reg_main)
        assert rem_after_ab == ResourceVector(
            memory_mib=400, cpu_millicores=800, disk_bytes=2 * 1024**3, pids=100,
        ), rem_after_ab

        # 环境 C 申请 30%（累计 40% + 40% + 30% = 110% > 100%）必须被 deployment_target_capacity_exceeded 拒收
        prep_c = http.post(
            f"/api/projects/{PROJECT}/environments/{env_c}/prepare-deployment",
            headers={**hdr, "Idempotency-Key": "cr-prep-env-c-overflow"},
            json={
                "release_id": manifest_a.release_id,
                "parameters": {
                    "SHARED_GREETING": "hello-env-c",
                    "API_HOST": "api",
                    "MAX_RETRIES": "1",
                    "ENABLE_METRICS": "false",
                    "CALLBACK_URL": "https://hooks.example.test/cr-c",
                    "WEB_BANNER": "ComposeRelease Env-C Web",
                },
                "secret_refs": refs_c,
                "config_files": cfgs_c,
                "resources": quota_30.model_dump(mode="json"),
            },
        )
        assert prep_c.status_code == 409, prep_c.text
        assert prep_c.json()["code"] == "deployment_target_capacity_exceeded", prep_c.text

        # ----------------------------------------------------------------------
        # 验收点 6：通用已部署应用透明代理（routes_deployed_app.py）
        # ----------------------------------------------------------------------
        # 刷新环境 A 观测确保处于 60 秒新鲜窗口内
        _observe_and_send(
            remote_app, tok_main, reg_main, env_a, state_a_live,
            with_evidence=True, active_ports=loopback_main.active_ports(env_a),
        )
        proxy_base = f"/api/projects/{PROJECT}/deployment-plans/{plan_a_id}/application"

        # 6a. GET / -> HTML + 自定义 CSP 原样保留
        r_root = http.get(proxy_base, headers=hdr)
        assert r_root.status_code == 200, r_root.text
        assert "text/html" in r_root.headers.get("content-type", "")
        assert "ComposeRelease Env-A Web" in r_root.text
        assert r_root.headers.get("content-security-policy") == CUSTOM_CSP

        # 6b. GET /api/info?tag=p3 -> query string 透传
        r_info = http.get(f"{proxy_base}/api/info?tag=p3", headers=hdr)
        assert r_info.status_code == 200, r_info.text
        r_info_json = r_info.json()
        assert r_info_json["raw_query"] == "tag=p3" and r_info_json["query"] == {"tag": "p3"}
        assert r_info_json["uid"] == NON_ROOT_UID

        # 6c. GET /assets/pixel.png -> 二进制 PNG SHA-256 精确一致
        r_png = http.get(f"{proxy_base}/assets/pixel.png", headers=hdr)
        assert r_png.status_code == 200, r_png.status_code
        assert r_png.headers.get("content-type") == "image/png"
        assert _sha(r_png.content) == EXPECTED_PNG_SHA256

        # 6d. POST /api/echo -> 原始非 JSON 请求体 + X-CloudHelm-App-Authorization -> Authorization
        raw_payload = b"\x00\x01composerelease-raw-non-json-body\xff\nsecond-line"
        r_echo = http.post(
            f"{proxy_base}/api/echo",
            headers={
                **hdr,
                "Content-Type": "application/octet-stream",
                "X-CloudHelm-App-Authorization": "Bearer cr-upstream-user-jwt",
            },
            content=raw_payload,
        )
        assert r_echo.status_code == 200, r_echo.text
        echo_json = r_echo.json()
        assert echo_json["body_sha256"] == _sha(raw_payload)
        assert base64.b64decode(echo_json["body_base64"]) == raw_payload
        assert echo_json["authorization"] == "Bearer cr-upstream-user-jwt"
        assert echo_json["has_cloudhelm_header"] is False
        assert owner_token not in r_echo.text

        # 6e. X-CloudHelm-App-Service 切换 web 与 api 多入口
        r_sw_web = http.get(f"{proxy_base}/whoami", headers={**hdr, "X-CloudHelm-App-Service": "web"})
        r_sw_api = http.get(f"{proxy_base}/whoami", headers={**hdr, "X-CloudHelm-App-Service": "api"})
        assert r_sw_web.status_code == 200 and r_sw_web.json()["service"] == "web", r_sw_web.text
        assert r_sw_api.status_code == 200 and r_sw_api.json()["service"] == "api", r_sw_api.text

        # 6f. 0 端口部署返回 409 deployed_app_route_unavailable
        prep_zero = http.post(
            f"/api/projects/{PROJECT}/environments/{env_zero}/prepare-deployment",
            headers={**hdr, "Idempotency-Key": "cr-prep-zero"},
            json={"release_id": manifest_zero.release_id, "resources": quota_40.model_dump(mode="json")},
        )
        assert prep_zero.status_code == 201, prep_zero.text
        plan_zero_id = prep_zero.json()["plan_id"]
        plan_zero_digest = prep_zero.json()["plan_digest"]
        appr_zero = http.post(
            f"/api/projects/{PROJECT}/deployment-plans/{plan_zero_id}/approvals",
            headers={**hdr, "Idempotency-Key": "cr-approve-zero"},
            json={"plan_digest": plan_zero_digest},
        )
        assert appr_zero.status_code == 200, appr_zero.text
        op_zero_id = appr_zero.json()["operation_id"]

        polled_zero = remote_app.poll(
            SecretStr(tok_zero), RemotePoll(executor_instance=reg_zero.executor_instance, generation=1),
        )
        assert polled_zero.kind == "deployment" and polled_zero.status == "ready" and polled_zero.deployment is not None
        dep_zero = polled_zero.deployment
        ns_zero = dep_zero.plan.binding.namespace
        cleanup_namespaces.add(ns_zero)

        zero_tmp = stack.enter_context(TemporaryDirectory(prefix="cr-node-zero-", dir="/tmp"))
        zero_root = Path(zero_tmp)
        zero_state_dir = zero_root / "state"
        zero_state_dir.mkdir(mode=0o700)
        book_zero = stack.enter_context(closing(remote_ledger.Ledger(zero_state_dir, reg_zero.installation_id, initialize=True)))
        docker_zero = remote_docker.Docker(zero_root / "docker-pub", "/var/run/docker.sock")
        res_zero_mgr = SimpleNamespace(
            mount=zero_root, parent="", verify=lambda req: {"available_bytes": req.disk_bytes},
            authorize_network=lambda net_id, ns: None,
        )
        backend_zero = remote_backend.Backend(book_zero, docker_zero, res_zero_mgr, None)
        backend_zero.validate(dep_zero)
        book_zero.receive(dep_zero)

        zero_results: list[RemoteStepResult] = []
        zero_state = empty_state
        for step in dep_zero.plan.steps:
            p_z = _issue_permit(remote_app, tok_zero, reg_zero, dep_zero, step.step_id, zero_state, zero_results)
            book_zero.accept(op_zero_id, step.step_id, p_z)
            book_zero.intent(op_zero_id, step.step_id, step.input_digest, p_z.grant.grant_id)
            extra_z: dict[str, object] = {}
            if step.step_id == "artifact_prepare":
                _tag_local_images_for_plan(dep_zero, {"worker": role_images["worker"]}, cleanup_images)
                next_z = empty_state
            elif step.step_id == "health_verify":
                _wait_probe_pass(backend_zero, dep_zero)
                next_z = backend_zero.observe(dep_zero)
                fin_z = datetime.now(UTC)
                extra_z = {
                    "health_started_at": fin_z - timedelta(seconds=31),
                    "health_finished_at": fin_z,
                    "health_samples": 2,
                }
            else:
                out_z = backend_zero.execute(dep_zero, step, 1, grant_id=p_z.grant.grant_id)
                assert out_z["status"] == "succeeded", (step.step_id, out_z)
                next_z = backend_zero.observe(dep_zero)
            res_z = RemoteStepResult(
                operation_id=op_zero_id,
                plan_digest=dep_zero.plan_digest,
                step_id=step.step_id,
                input_digest=step.input_digest,
                grant_id=p_z.grant.grant_id,
                executor_instance=reg_zero.executor_instance,
                generation=1,
                status="succeeded",
                state=next_z,
                evidence_digest=delivery_digest({"step": step.step_id, "op": op_zero_id}),
                observed_at=extra_z.get("health_finished_at", datetime.now(UTC)),
                **extra_z,
            )
            book_zero.finish(res_z)
            if step.step_id == "health_verify":
                book_zero.complete(dep_zero, next_z)
            remote_app.report(SecretStr(tok_zero), res_z)
            zero_results.append(res_z)
            zero_state = next_z
            _observe_and_send(remote_app, tok_zero, reg_zero, env_zero, zero_state)

        r_zero_proxy = http.get(
            f"/api/projects/{PROJECT}/deployment-plans/{plan_zero_id}/application",
            headers=hdr,
        )
        assert r_zero_proxy.status_code == 409, r_zero_proxy.text
        assert r_zero_proxy.json()["code"] == "deployed_app_route_unavailable", r_zero_proxy.text

        # ----------------------------------------------------------------------
        # 验收点 4b：数据库凭据轮换（不带 allow_database_restart 被拒，带上生成 rotated_secret_slots）
        # ----------------------------------------------------------------------
        rot_sec_resp = http.post(
            f"/api/projects/{PROJECT}/environments/{env_a}/secrets",
            headers=hdr,
            json={"name": "POSTGRES_PASSWORD", "kind": "env", "value": pg_password_v2},
        )
        assert rot_sec_resp.status_code == 201, rot_sec_resp.text
        rot_pg_ref = rot_sec_resp.json()["secret_ref"]

        _observe_and_send(
            remote_app, tok_main, reg_main, env_a, state_a_live,
            active_ports=loopback_main.active_ports(env_a),
        )
        prep_rot_denied = http.post(
            f"/api/projects/{PROJECT}/environments/{env_a}/prepare-deployment",
            headers={**hdr, "Idempotency-Key": "cr-rot-denied"},
            json={
                "release_id": manifest_a.release_id,
                "secret_refs": {"POSTGRES_PASSWORD": rot_pg_ref},
                "resources": quota_40.model_dump(mode="json"),
                "allow_database_restart": False,
            },
        )
        assert prep_rot_denied.status_code == 409, prep_rot_denied.text
        assert prep_rot_denied.json()["code"] == "deployment_database_restart_required", prep_rot_denied.text

        prep_rot_ok = http.post(
            f"/api/projects/{PROJECT}/environments/{env_a}/prepare-deployment",
            headers={**hdr, "Idempotency-Key": "cr-rot-allowed"},
            json={
                "release_id": manifest_a.release_id,
                "secret_refs": {"POSTGRES_PASSWORD": rot_pg_ref},
                "resources": quota_40.model_dump(mode="json"),
                "allow_database_restart": True,
            },
        )
        assert prep_rot_ok.status_code == 201, prep_rot_ok.text
        rot_plan_view = http.get(
            f"/api/projects/{PROJECT}/deployment-plans/{prep_rot_ok.json()['plan_id']}",
            headers=hdr,
        ).json()
        rot_plan_value = rot_plan_view["plan"]["value"]
        rot_step_ids = [step["step_id"] for step in rot_plan_value["steps"]]
        assert "database_prepare" in rot_step_ids and "database_migrate" in rot_step_ids, rot_step_ids
        assert rot_step_ids.index("database_prepare") < rot_step_ids.index("database_migrate"), rot_step_ids
        rot_db_prepare = rot_plan_value["step_inputs"]["database_prepare"]
        assert rot_db_prepare["mode"] == "rotate"
        assert rot_db_prepare["database_service"] == "db"
        assert rot_db_prepare["allow_database_restart"] is True
        assert rot_db_prepare["rotated_secret_slots"] == ["POSTGRES_PASSWORD"]
        rot_svc_input = rot_plan_value["step_inputs"]["service_update"]
        assert rot_svc_input["allow_database_restart"] is True
        assert rot_svc_input["rotated_secret_slots"] == ["POSTGRES_PASSWORD"]
        assert "db" in rot_svc_input["downtime_services"]

        # ----------------------------------------------------------------------
        # 验收点 4a：恢复计划（recovery_of）前置包含 runtime_input_check + 清缓存后重拉 bundle-inputs
        # ----------------------------------------------------------------------
        prep_rec_orig = http.post(
            f"/api/projects/{PROJECT}/environments/{env_rec}/prepare-deployment",
            headers={**hdr, "Idempotency-Key": "cr-prep-rec-orig"},
            json={
                "release_id": manifest_rec.release_id,
                "parameters": {
                    "SHARED_GREETING": "hello-env-rec",
                    "API_HOST": "api",
                    "MAX_RETRIES": "2",
                    "ENABLE_METRICS": "false",
                    "CALLBACK_URL": "https://hooks.example.test/cr-rec",
                    "WEB_BANNER": "ComposeRelease Rec Web",
                },
                "secret_refs": refs_rec,
                "config_files": cfgs_rec,
                "resources": quota_40.model_dump(mode="json"),
            },
        )
        assert prep_rec_orig.status_code == 201, prep_rec_orig.text
        rec_orig_plan_id = prep_rec_orig.json()["plan_id"]
        rec_orig_plan_digest = prep_rec_orig.json()["plan_digest"]
        rec_orig_cfg_id = prep_rec_orig.json()["config_revision_id"]

        appr_rec_orig = http.post(
            f"/api/projects/{PROJECT}/deployment-plans/{rec_orig_plan_id}/approvals",
            headers={**hdr, "Idempotency-Key": "cr-approve-rec-orig"},
            json={"plan_digest": rec_orig_plan_digest},
        )
        assert appr_rec_orig.status_code == 200, appr_rec_orig.text
        op_rec_orig_id = appr_rec_orig.json()["operation_id"]

        polled_rec = remote_app.poll(
            SecretStr(tok_rec), RemotePoll(executor_instance=reg_rec.executor_instance, generation=1),
        )
        assert polled_rec.kind == "deployment" and polled_rec.status == "ready" and polled_rec.deployment is not None
        dep_rec_orig = polled_rec.deployment
        ns_rec = dep_rec_orig.plan.binding.namespace
        cleanup_namespaces.add(ns_rec)

        rec_tmp = stack.enter_context(TemporaryDirectory(prefix="cr-node-rec-", dir="/tmp"))
        rec_root = Path(rec_tmp)
        rec_state_dir = rec_root / "state"
        rec_state_dir.mkdir(mode=0o700)
        tok_rec_file = rec_root / "rec.token"
        fd = os.open(tok_rec_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(tok_rec)
        channel_rec = remote_channel.Channel(remote_url, tok_rec_file)
        stack.callback(channel_rec.close)

        book_rec = stack.enter_context(closing(remote_ledger.Ledger(rec_state_dir, reg_rec.installation_id, initialize=True)))
        docker_rec = remote_docker.Docker(rec_root / "docker-pub", "/var/run/docker.sock")
        res_rec_mgr = SimpleNamespace(
            mount=rec_root, parent="", verify=lambda req: {"available_bytes": req.disk_bytes},
            authorize_network=lambda net_id, ns: None,
        )
        backend_rec = remote_backend.Backend(book_rec, docker_rec, res_rec_mgr, channel_rec)
        backend_rec.validate(dep_rec_orig)
        book_rec.receive(dep_rec_orig)

        # 原操作执行完 database_migrate 之前的所有步骤后模拟中断取消
        rec_orig_results: list[RemoteStepResult] = []
        rec_state = empty_state
        for step in dep_rec_orig.plan.steps:
            step_name = step.step_id
            if step_name in ("service_update", "health_verify"):
                break
            p_r = _issue_permit(remote_app, tok_rec, reg_rec, dep_rec_orig, step_name, rec_state, rec_orig_results)
            book_rec.accept(op_rec_orig_id, step_name, p_r)
            book_rec.intent(op_rec_orig_id, step_name, step.input_digest, p_r.grant.grant_id)
            extra_r: dict[str, object] = {}
            if step_name == "artifact_prepare":
                if backend_rec._needed_registry_credential_ids(dep_rec_orig):
                    backend_rec._ensure_bundle_inputs(
                        dep_rec_orig, p_r.grant.grant_id, services=(), require_registry=True,
                    )
                _tag_local_images_for_plan(dep_rec_orig, role_images, cleanup_images)
                next_r = empty_state
            else:
                out_r = backend_rec.execute(dep_rec_orig, step, 1, grant_id=p_r.grant.grant_id)
                assert out_r["status"] == "succeeded", (step_name, out_r)
                next_r = backend_rec.observe(dep_rec_orig)
                if step_name == "database_migrate":
                    extra_r = {
                        "database_operation_id": out_r["database_operation_id"],
                        "database_input_digest": out_r["database_input_digest"],
                        "database_postchecks": tuple(out_r["database_postchecks"]),
                    }
            res_r = RemoteStepResult(
                operation_id=op_rec_orig_id,
                plan_digest=dep_rec_orig.plan_digest,
                step_id=step_name,
                input_digest=step.input_digest,
                grant_id=p_r.grant.grant_id,
                executor_instance=reg_rec.executor_instance,
                generation=1,
                status="succeeded",
                state=next_r,
                evidence_digest=delivery_digest({"step": step_name, "op": op_rec_orig_id}),
                observed_at=datetime.now(UTC),
                **extra_r,
            )
            book_rec.finish(res_r)
            remote_app.report(SecretStr(tok_rec), res_r)
            rec_orig_results.append(res_r)
            rec_state = next_r
            _observe_and_send(remote_app, tok_rec, reg_rec, env_rec, rec_state)

        # 发起取消并走真实 Remote Agent confirm_stop 同步本地账本停机状态与 Hub 回执，再生成 recovery_of 恢复计划
        cancel_res = cancel_deployment(
            hub.api.control,
            hub.actor,
            PROJECT,
            op_rec_orig_id,
            CancelDeploymentRequest(
                plan_digest=dep_rec_orig.plan_digest,
                expected_control_revision=1,
            ),
            idempotency_key="cr-cancel-rec-orig",
        )
        assert cancel_res.status == "cancel_requested" and cancel_res.control_revision == 2

        stop_poll = remote_app.poll(
            SecretStr(tok_rec), RemotePoll(executor_instance=reg_rec.executor_instance, generation=1),
        )
        assert (
            stop_poll.kind == "deployment"
            and stop_poll.code == "stop_requested"
            and stop_poll.deployment is not None
        ), stop_poll
        with closing(remote_runtime.Agent(book_rec, channel_rec, None, backend_rec, reg_rec)) as agent_rec:
            assert agent_rec.confirm_stop(stop_poll) == "stopped"
        backend_rec.loopback = None
        rec_state = backend_rec.observe(dep_rec_orig)
        _observe_and_send(remote_app, tok_rec, reg_rec, env_rec, rec_state)

        rec_plan_res = delivery_app.command(
            hub.actor,
            PROJECT,
            CreateDeploymentPlanRequest(
                release_id=manifest_rec.release_id,
                config_revision_id=rec_orig_cfg_id,
                expected_environment_revision=rec_state.environment_revision,
                expected_state_digest=delivery_digest(rec_state),
                start_before=datetime.now(UTC) + timedelta(hours=2),
                recovery_of=op_rec_orig_id,
            ),
            idempotency_key="cr-create-recovery-plan",
            target_id=env_rec,
        )
        assert rec_plan_res.status_code == 201, rec_plan_res.body
        rec_plan_id = rec_plan_res.body.object_id
        rec_plan_digest = rec_plan_res.body.digest
        rec_plan_obj = delivery_app.query(hub.actor, PROJECT, "plan", rec_plan_id).value
        rec_step_ids = [s.step_id for s in rec_plan_obj.steps]
        assert rec_plan_obj.recovery_of == op_rec_orig_id
        assert rec_step_ids[0] == "runtime_input_check" and "runtime_input_check" in rec_step_ids, rec_step_ids

        # 批准恢复计划 -> 清空节点本地密钥/配置缓存 -> runtime_input_check 无明文预检 -> 凭 service_update 许可重拉 bundle-inputs 成功
        appr_rec = http.post(
            f"/api/projects/{PROJECT}/deployment-plans/{rec_plan_id}/approvals",
            headers={**hdr, "Idempotency-Key": "cr-approve-recovery"},
            json={"plan_digest": rec_plan_digest},
        )
        assert appr_rec.status_code == 200, appr_rec.text
        polled_rec2 = remote_app.poll(
            SecretStr(tok_rec), RemotePoll(executor_instance=reg_rec.executor_instance, generation=1),
        )
        assert polled_rec2.kind == "deployment" and polled_rec2.status == "ready" and polled_rec2.deployment is not None
        dep_rec2 = polled_rec2.deployment
        assert dep_rec2.plan.recovery_of == op_rec_orig_id
        backend_rec.validate(dep_rec2)
        book_rec.receive(dep_rec2)

        # 模拟待重建服务本地密钥/配置缓存丢失（保留运行中数据库容器所需托管凭据以通过零漂移观测）
        rec_downtime = tuple(dep_rec2.plan.step_inputs["service_update"]["downtime_services"])
        retained_services = set(dep_rec2.plan.normalized_spec.services) - set(rec_downtime)
        retained_secret_keys = {
            remote_backend._managed_key(
                dep_rec2.plan.configuration.configuration.secret_refs[slot],
                dep_rec2.plan.configuration.secret_digests[slot],
            )
            for slot, spec in dep_rec2.manifest.runtime.secret_reference_contract.items()
            if retained_services.intersection(spec.services)
            and slot in dep_rec2.plan.configuration.configuration.secret_refs
            and slot in dep_rec2.plan.configuration.secret_digests
        }
        retained_config_keys = {
            remote_backend._managed_key(file_ref.file_version_id, file_ref.content_sha256)
            for name, spec in dep_rec2.manifest.runtime.config_file_contract.items()
            if retained_services.intersection(spec.services)
            and (file_ref := dep_rec2.plan.configuration.configuration.config_files.get(name)) is not None
        }
        for cache_dir, keep_keys in (
            (backend_rec.managed_secrets_dir, retained_secret_keys),
            (backend_rec.managed_configs_dir, retained_config_keys),
        ):
            for entry in cache_dir.iterdir():
                if entry.name in keep_keys:
                    continue
                if entry.is_dir():
                    shutil.rmtree(entry)
                else:
                    entry.unlink()
        assert not backend_rec.has_managed_inputs(dep_rec2, services=rec_downtime)

        step_rec_rt = next(s for s in dep_rec2.plan.steps if s.step_id == "runtime_input_check")
        permit_rec_rt = _issue_permit(remote_app, tok_rec, reg_rec, dep_rec2, "runtime_input_check", rec_state, [])
        book_rec.accept(dep_rec2.operation_id, "runtime_input_check", permit_rec_rt)
        book_rec.intent(dep_rec2.operation_id, "runtime_input_check", step_rec_rt.input_digest, permit_rec_rt.grant.grant_id)
        out_rec_rt = backend_rec.execute(
            dep_rec2, step_rec_rt, rec_state.environment_revision + 1, grant_id=permit_rec_rt.grant.grant_id,
        )
        assert out_rec_rt["status"] == "succeeded", out_rec_rt
        assert not backend_rec.has_managed_inputs(dep_rec2, services=rec_downtime)
        res_rec_rt = RemoteStepResult(
            operation_id=dep_rec2.operation_id,
            plan_digest=dep_rec2.plan_digest,
            step_id="runtime_input_check",
            input_digest=step_rec_rt.input_digest,
            grant_id=permit_rec_rt.grant.grant_id,
            executor_instance=reg_rec.executor_instance,
            generation=1,
            status="succeeded",
            state=backend_rec.last_state,
            evidence_digest=delivery_digest({"step": "runtime_input_check", "op": dep_rec2.operation_id}),
            observed_at=datetime.now(UTC),
        )
        book_rec.finish(res_rec_rt)
        remote_app.report(SecretStr(tok_rec), res_rec_rt)

        permit_rec_svc = _issue_permit(
            remote_app, tok_rec, reg_rec, dep_rec2, "service_update", res_rec_rt.state, [res_rec_rt],
        )
        backend_rec._ensure_bundle_inputs(dep_rec2, permit_rec_svc.grant.grant_id, services=rec_downtime)
        assert backend_rec.has_managed_inputs(dep_rec2, services=rec_downtime), (
            "recovery plan failed to re-fetch bundle-inputs after cache wipe"
        )

        # ----------------------------------------------------------------------
        # 验收点 4c：linux/arm64 目标节点计划生成 + archive_receipts.matches_image 架构区分
        # ----------------------------------------------------------------------
        prep_arm64 = http.post(
            f"/api/projects/{PROJECT}/environments/{env_arm64}/prepare-deployment",
            headers={**hdr, "Idempotency-Key": "cr-prep-arm64"},
            json={
                "release_id": manifest_arm64.release_id,
                "parameters": {
                    "SHARED_GREETING": "hello-arm64",
                    "API_HOST": "api",
                    "MAX_RETRIES": "1",
                    "ENABLE_METRICS": "false",
                    "CALLBACK_URL": "https://hooks.example.test/cr-arm64",
                    "WEB_BANNER": "ComposeRelease ARM64 Web",
                },
                "secret_refs": refs_arm64,
                "config_files": cfgs_arm64,
                "resources": quota_40.model_dump(mode="json"),
            },
        )
        assert prep_arm64.status_code == 201, prep_arm64.text
        arm64_plan = delivery_app.query(hub.actor, PROJECT, "plan", prep_arm64.json()["plan_id"]).value
        assert arm64_plan.platform == "linux/arm64"

        # 验证 archive_receipts.matches_image 准确区分 amd64 与 arm64
        api_tag, api_img_id = role_images["api"]
        api_img_json = docker_main.api("GET", "/images/" + quote(api_tag, safe="") + "/json")
        host_arch = api_img_json.get("Architecture", "amd64")
        host_platform = "linux/arm64" if host_arch == "arm64" else "linux/amd64"
        other_platform = "linux/amd64" if host_platform == "linux/arm64" else "linux/arm64"
        api_layers = (api_img_json.get("RootFS") or {}).get("Layers") or []
        assert remote_archive_receipts.matches_image(
            docker_main, api_tag, api_img_id, api_layers, platform=host_platform,
        ) is True
        assert remote_archive_receipts.matches_image(
            docker_main, api_tag, api_img_id, api_layers, platform=other_platform,
        ) is False

        # 同时使用固定 inspect 响应分别验证 amd64 与 arm64 双向判定
        fake_layers = ["sha256:" + "1" * 64]
        fake_id = "sha256:" + "2" * 64
        fake_docker_amd64 = SimpleNamespace(
            api=lambda *a, **kw: {"Id": fake_id, "Os": "linux", "Architecture": "amd64", "RootFS": {"Layers": fake_layers}},
        )
        fake_docker_arm64 = SimpleNamespace(
            api=lambda *a, **kw: {"Id": fake_id, "Os": "linux", "Architecture": "arm64", "RootFS": {"Layers": fake_layers}},
        )
        assert remote_archive_receipts.matches_image(fake_docker_amd64, "img:amd64", fake_id, fake_layers, platform="linux/amd64") is True
        assert remote_archive_receipts.matches_image(fake_docker_amd64, "img:amd64", fake_id, fake_layers, platform="linux/arm64") is False
        assert remote_archive_receipts.matches_image(fake_docker_arm64, "img:arm64", fake_id, fake_layers, platform="linux/arm64") is True
        assert remote_archive_receipts.matches_image(fake_docker_arm64, "img:arm64", fake_id, fake_layers, platform="linux/amd64") is False

        return {
            "2b_command_migration": {
                "version": out_mig["database_revision"],
                "non_alembic_format": True,
                "postchecks": list(out_mig["database_postchecks"]),
            },
            "3_docker_secrets_and_probes": {
                "bundle_inputs_bytes": bundle_bytes_len,
                "bundle_exceeds_512kib": bundle_bytes_len > 524_288,
                "api_role_db_payload_blocked": api_reg_read_blocked and api_env_secret_read_blocked,
                "worker_registry_credential_decrypted": True,
                "non_root_uid_gid": [info_a["uid"], info_a["gid"]],
                "readonly_secret_and_config_verified": True,
                "multiline_pem_preserved": True,
                "egress_net_non_internal": True,
                "docker_fields_verified": ["DnsOptions", "StopTimeout", "ShmSize", "Init", "Tmpfs", "ExtraHosts", "Limits"],
                "probes": probes_a,
                "zero_docker_exec_for_http_tcp_process_probes": True,
                "five_service_evidence_accepted": True,
                "drift_zero_roles": drift_zero_roles,
            },
            "4_recovery_rotation_and_arm64": {
                "recovery_plan_steps": rec_step_ids,
                "recovery_refetched_bundle_after_cache_wipe": True,
                "db_rotation_without_flag_rejected": "deployment_database_restart_required",
                "db_rotation_with_flag_slots": rot_svc_input["rotated_secret_slots"],
                "arm64_plan_platform": arm64_plan.platform,
                "matches_image_arch_isolation_verified": True,
            },
            "5_multi_env_and_capacity": {
                "remaining_after_env_a_40pct": rem_after_a.model_dump(mode="json"),
                "remaining_after_env_a_b_80pct": rem_after_ab.model_dump(mode="json"),
                "env_a_ports": sorted(ports_a_active),
                "env_b_ports": sorted(ports_b_active),
                "coexistence_verified": True,
                "env_c_30pct_overflow_rejected": "deployment_target_capacity_exceeded",
            },
            "6_deployed_app_proxy": {
                "root_html_and_custom_csp_preserved": True,
                "query_string_forwarded": r_info_json["raw_query"],
                "binary_png_sha256_exact": EXPECTED_PNG_SHA256,
                "raw_post_body_and_app_authorization_mapped": True,
                "service_header_switching": ["web", "api"],
                "zero_port_returns_409": "deployed_app_route_unavailable",
            },
        }


def main() -> int:
    started = time.monotonic()
    run_id = uuid4().hex[:8]
    cleanup_namespaces: set[str] = set()
    cleanup_images: list[str] = []
    cleanup_summary: dict[str, int] = {}

    try:
        local_images = _detect_local_images()
        role_images = _build_lightweight_images(local_images["python"], run_id, cleanup_images)
        c1_2a = _check_1_and_2a_compose_and_release_validation(role_images)
        e2e = _run_full_e2e_checks(role_images, cleanup_namespaces, cleanup_images)
    finally:
        cleanup_summary = _cleanup_docker_resources(cleanup_namespaces, cleanup_images)

    elapsed = round(time.monotonic() - started, 2)
    result = {
        "status": "passed",
        "elapsed_seconds": elapsed,
        "local_images_detected": local_images,
        "1_and_2a_compose_r3_and_release_validation": c1_2a,
        **e2e,
        "7_cleanup": cleanup_summary,
    }
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
