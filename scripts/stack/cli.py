"""CloudHelm 一键运行态管理脚本（L1 / L2 / L3），适用于 Linux 与 WSL。"""

from __future__ import annotations

import argparse
from dataclasses import replace
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import time
from typing import Any

import psycopg
from psycopg import sql
from pydantic import SecretStr
from sqlalchemy.engine import make_url

from database.connection import create_engine_from_settings
from database.permissions import DBOS_RUNTIME_ROLE
from database.readiness import ROLE_CONNECTION_LIMITS, ROLE_NAMES
from database.settings import load_database_settings
from database.uow import UnitOfWork
from modules.identity.authentication import authenticate_current
from modules.identity.bootstrap import IdentityMaintenance
from modules.identity.grants import list_project_roles
from modules.identity.password_auth import exchange_pairing_code, logout_current_session
from modules.identity.policy import ROLE_ACTIONS
from modules.projects.commands import ProjectApplication
from modules.projects.queries import get_project
from packages.contracts.identity.sessions import (
    CreateUserRequest,
    GrantProjectRoleRequest,
    MaintenanceIssuePairingCodeRequest,
    PairingExchangeRequest,
    RevokeSessionRequest,
)
from packages.contracts.projects.settings import CreateProjectRequest
from scripts.stack.resource_host_setup import (
    RootPrivilegeRequiredError,
    ensure_resource_host_ready,
    init_resource_host,
    resource_host_status,
    stop_resource_host,
)
from scripts.stack.runtime_io import (
    MAX_STORAGE_GIB,
    ROOT,
    StackConfig,
    detect_host_ipv4,
    ensure_hub_tls,
    ensure_private_dir,
    ensure_remote_tls,
    load_stack_config,
    materialize_secrets,
    pid_alive,
    read_pid,
    runner,
    socket_reachable,
    tcp_port_in_use,
    wait_http_health,
    write_hub_nginx_configs,
    write_private_file,
)

COMPOSE_FILE = ROOT / "infra/runtime/compose.yaml"
DOCKER_SOCKET = "unix:///var/run/docker.sock"


def _clean_env(cfg: StackConfig, extras: dict[str, str] | None = None) -> dict[str, str]:
    excluded = ("DBOS_", "CLOUDHELM_GHCR_", "CLOUDHELM_ACTIONS_")
    env = {k: v for k, v in os.environ.items() if not k.startswith(excluded)}
    env["PYTHONPATH"] = str(ROOT)
    env["CLOUDHELM_STATE_ROOT"] = str(cfg.state_dir)
    env["CLOUDHELM_RUNTIME_UID"] = str(cfg.runtime_uid)
    env["CLOUDHELM_RUNTIME_GID"] = str(cfg.runtime_gid)
    env["CLOUDHELM_RESOURCE_CONTROL_SOCKET"] = cfg.resource_control_socket
    if cfg.allow_private_model_endpoints:
        env["CLOUDHELM_ALLOW_PRIVATE_MODEL_ENDPOINTS"] = "1"
    if extras:
        env.update(extras)
    return env


def _compose(cfg: StackConfig, *args: str, profiles: tuple[str, ...] = ()) -> subprocess.CompletedProcess[str]:
    cmd = [
        "docker", "--host", DOCKER_SOCKET, "compose",
        "--project-name", cfg.compose_project,
        "--env-file", str(cfg.instance_dir / "compose.env"),
        "--file", str(COMPOSE_FILE),
    ]
    for profile in profiles:
        cmd.extend(["--profile", profile])
    cmd.extend(args)
    return subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=90)


def _connect_bootstrap_postgres(admin_url: str, *, timeout: float = 15.0) -> psycopg.Connection[Any]:
    deadline = time.monotonic() + timeout
    last_error: Exception | None = None
    while time.monotonic() < deadline:
        try:
            return psycopg.connect(admin_url, autocommit=True, connect_timeout=5)
        except psycopg.OperationalError as exc:
            last_error = exc
            time.sleep(0.5)
    raise RuntimeError(f"无法连接 PostgreSQL 引导账号：{last_error}")


def _bootstrap_postgres_roles(cfg: StackConfig, paths: dict[str, Path]) -> None:
    bootstrap_pw = paths["bootstrap_password"].read_text(encoding="utf-8").strip()
    admin_url = f"postgresql://cloudhelm_bootstrap_admin:{bootstrap_pw}@127.0.0.1:{cfg.pg_port}/cloudhelm"
    with _connect_bootstrap_postgres(admin_url) as conn:
        if conn.execute("SELECT to_regnamespace('cloudhelm') IS NOT NULL").fetchone()[0]:
            return
        exists_group = conn.execute(
            "SELECT 1 FROM pg_roles WHERE rolname = %s", (DBOS_RUNTIME_ROLE,)
        ).fetchone()
        if not exists_group:
            conn.execute(sql.SQL("CREATE ROLE {} NOLOGIN").format(sql.Identifier(DBOS_RUNTIME_ROLE)))
        for role, name in ROLE_NAMES.items():
            raw_url = paths[f"{role}_url"].read_text(encoding="utf-8").strip()
            role_pw = make_url(raw_url).password or ""
            limit = ROLE_CONNECTION_LIMITS[role]
            exists = conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (name,)).fetchone()
            if not exists:
                conn.execute(sql.SQL(
                    "CREATE ROLE {} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE "
                    "NOREPLICATION NOBYPASSRLS CONNECTION LIMIT {} PASSWORD {}"
                ).format(sql.Identifier(name), sql.Literal(limit), sql.Literal(role_pw)))
            else:
                conn.execute(sql.SQL(
                    "ALTER ROLE {} WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE "
                    "NOREPLICATION NOBYPASSRLS CONNECTION LIMIT {} PASSWORD {}"
                ).format(sql.Identifier(name), sql.Literal(limit), sql.Literal(role_pw)))
        conn.execute("REVOKE ALL ON DATABASE cloudhelm FROM PUBLIC")
        conn.execute("REVOKE CREATE ON SCHEMA public FROM PUBLIC")
        conn.execute("ALTER DATABASE cloudhelm OWNER TO cloudhelm_migrator")
        conn.execute("GRANT CONNECT ON DATABASE cloudhelm TO cloudhelm_api, cloudhelm_worker")
        conn.execute(sql.SQL("GRANT {} TO cloudhelm_api, cloudhelm_worker").format(sql.Identifier(DBOS_RUNTIME_ROLE)))


def _run_db_manage(cfg: StackConfig, paths: dict[str, Path], action: str) -> tuple[int, dict[str, Any]]:
    env = _clean_env(cfg, {"CLOUDHELM_MIGRATOR_DATABASE_URL_FILE": str(paths["migrator_url"])})
    res = subprocess.run(
        [sys.executable, "-B", "-m", "database.manage", action],
        cwd=ROOT, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60,
    )
    raw = (res.stdout or res.stderr or "").strip()
    try:
        parsed = json.loads(raw.splitlines()[-1]) if raw else {"status": "unknown"}
    except json.JSONDecodeError:
        parsed = {"status": "error", "reason": "maintenance_response_invalid"}
    return res.returncode, parsed


def _ensure_database_ready(cfg: StackConfig, paths: dict[str, Path]) -> tuple[str, dict[str, Any]]:
    worker_running = pid_alive(read_pid(cfg.run_dir / "hub-worker.pid"))
    status_code, status_state = _run_db_manage(cfg, paths, "status")
    state = status_state.get("status")
    if status_code == 0 and state == "ready":
        return "status", status_state
    if status_code == 0 and state == "upgrade_required":
        if worker_running:
            raise RuntimeError("检测到数据库需要升级，请先停止运行中的 Hub Worker 后再执行启动或升级。")
        db_code, db_state = _run_db_manage(cfg, paths, "upgrade")
        if db_code != 0 or db_state.get("status") != "ready":
            raise RuntimeError(f"数据库增量升级失败：{db_state.get('reason', db_state.get('status', 'unknown'))}")
        return "upgrade", db_state
    if status_code == 0 and state == "not_initialized" and not worker_running:
        db_code, db_state = _run_db_manage(cfg, paths, "initialize")
        if db_code != 0 or db_state.get("status") != "ready":
            raise RuntimeError(f"数据库初始化失败：{db_state.get('reason', db_state.get('status', 'unknown'))}")
        return "initialize", db_state
    reason = status_state.get("reason", state or "unknown")
    raise RuntimeError(f"数据库尚未就绪：{reason}")


def _spawn_daemon(name: str, cmd: list[str], env: dict[str, str], cfg: StackConfig) -> tuple[int, Path]:
    pid_path = cfg.run_dir / f"{name}.pid"
    log_path = cfg.log_dir / f"{name}.log"
    existing = read_pid(pid_path)
    if pid_alive(existing):
        return int(existing), log_path
    with log_path.open("ab") as log_handle:
        proc = subprocess.Popen(
            cmd, cwd=ROOT, env=env, stdin=subprocess.DEVNULL,
            stdout=log_handle, stderr=subprocess.STDOUT, start_new_session=True, umask=0o077,
        )
    write_private_file(pid_path, f"{proc.pid}\n", overwrite=True)
    return proc.pid, log_path


def _wait_worker_ready(pid: int, log_path: Path, *, offset: int, timeout: float = 30.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not pid_alive(pid):
            raise RuntimeError("Hub Worker 启动过程中异常退出，请查看 hub-worker.log。")
        if log_path.is_file():
            with log_path.open("rb") as handle:
                handle.seek(offset)
                chunk = handle.read().decode("utf-8", errors="replace")
            for line in chunk.splitlines():
                line = line.strip()
                if not line.startswith("{"):
                    continue
                try:
                    item = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if item.get("status") == "ready":
                    return item
                if item.get("status") in {"rejected", "failed"}:
                    raise RuntimeError("Hub Worker 启动被拒绝，请查看 hub-worker.log。")
        time.sleep(0.25)
    raise RuntimeError("等待 Hub Worker 就绪超时。")


def _stop_process(name: str, cfg: StackConfig, *, wait_marker: str | None = None, timeout: float = 15.0) -> str:
    pid_path = cfg.run_dir / f"{name}.pid"
    log_path = cfg.log_dir / f"{name}.log"
    pid = read_pid(pid_path)
    if not pid_alive(pid):
        pid_path.unlink(missing_ok=True)
        return "not_running"
    offset = log_path.stat().st_size if log_path.is_file() else 0
    try:
        os.kill(int(pid), signal.SIGTERM)
    except ProcessLookupError:
        pid_path.unlink(missing_ok=True)
        return "already_stopped"
    deadline = time.monotonic() + timeout
    saw_marker = wait_marker is None
    while time.monotonic() < deadline:
        if wait_marker and log_path.is_file() and not saw_marker:
            if wait_marker in log_path.read_text(encoding="utf-8", errors="replace")[offset:]:
                saw_marker = True
        if not pid_alive(pid):
            pid_path.unlink(missing_ok=True)
            return "stopped_gracefully" if saw_marker else "stopped"
        time.sleep(0.2)
    try:
        os.kill(int(pid), signal.SIGKILL)
    except ProcessLookupError:
        pass
    pid_path.unlink(missing_ok=True)
    return "killed_after_timeout"


def _find_nginx() -> str | None:
    return shutil.which("nginx") or shutil.which("nginx", path="/usr/sbin:/sbin:/usr/local/sbin")


def _start_managed_nginx(
    cfg: StackConfig,
    *,
    main_conf: Path,
    ca_cert: str | None,
    check_health: bool,
) -> dict[str, Any]:
    nginx = _find_nginx()
    if not nginx:
        raise RuntimeError("本机未安装 nginx，无法启动独立 HTTPS 反向代理。")
    test_res = subprocess.run(
        [nginx, "-t", "-p", str(cfg.nginx_dir), "-c", str(main_conf)],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15, check=False,
    )
    if test_res.returncode != 0:
        detail = (test_res.stderr or test_res.stdout).strip()[-240:]
        raise RuntimeError(f"Nginx 配置校验失败：{detail}")

    pid_path = cfg.run_dir / "hub-nginx.pid"
    existing = read_pid(pid_path)
    if pid_alive(existing):
        os.kill(int(existing), signal.SIGHUP)
        pid = int(existing)
    else:
        start_res = subprocess.run(
            [nginx, "-p", str(cfg.nginx_dir), "-c", str(main_conf)],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15, check=False,
        )
        if start_res.returncode != 0:
            detail = (start_res.stderr or start_res.stdout).strip()[-240:]
            raise RuntimeError(
                f"启动托管 Nginx 失败（若监听 443 等低端口请改用系统 Nginx 或 sudo 启动）：{detail}"
            )
        deadline = time.monotonic() + 8.0
        pid = None
        while time.monotonic() < deadline:
            pid = read_pid(pid_path)
            if pid_alive(pid):
                break
            time.sleep(0.15)
        if not pid_alive(pid):
            raise RuntimeError("托管 Nginx 启动后未检测到存活进程，请检查 hub-nginx-error.log。")

    if check_health:
        health_url = f"https://127.0.0.1:{cfg.hub_https_port}/health/live"
        if not wait_http_health(health_url, timeout=15.0, ca_file=ca_cert):
            raise RuntimeError(f"HTTPS 反向代理健康检查超时：{health_url}")

    return {
        "pid": int(pid),
        "error_log": str(cfg.log_dir / "hub-nginx-error.log"),
        "access_log": str(cfg.log_dir / "hub-nginx-access.log"),
    }


def _resolve_mounted_l3_artifact_dir(cfg: StackConfig) -> StackConfig:
    if cfg.profile != "L3" or not cfg.engineering_registry_file:
        return cfg
    if cfg.artifact_dir != cfg.instance_dir / "artifacts":
        return cfg
    if not Path(cfg.engineering_registry_file).is_file():
        return cfg
    try:
        from modules.execution import engineering_registry as engineering

        registry = engineering.EngineeringRegistry(engineering.load_registration(cfg.engineering_registry_file))
        with registry.admit(0) as storage:
            target = storage.archive_root / "artifacts"
        ensure_private_dir(target)
        return replace(cfg, artifact_dir=target)
    except Exception:
        return cfg


def cmd_doctor(cfg: StackConfig) -> dict[str, Any]:
    host_ip = detect_host_ipv4()
    docker_ok = Path("/var/run/docker.sock").is_socket()
    wsl_distro = os.environ.get("WSL_DISTRO_NAME")
    rh_info = resource_host_status(cfg)
    checks = {
        "platform": sys.platform,
        "wsl_distro": wsl_distro,
        "detected_host_ipv4": host_ip,
        "state_root": str(cfg.state_dir),
        "state_root_linux_native": not str(cfg.state_dir).startswith("/mnt/"),
        "docker_socket_ready": docker_ok,
        "openssl_available": shutil.which("openssl") is not None,
        "nginx_available": _find_nginx() is not None,
        "ssh_available": shutil.which("ssh") is not None,
        "resource_host_socket": cfg.resource_control_socket,
        "resource_host_reachable": rh_info["reachable"],
        "resource_host_auto_manage": cfg.resource_host_auto_manage,
        "engineering_registry_file": rh_info["engineering_registry_file"],
        "engineering_registry_configured": rh_info["engineering_registry_exists"],
        "resource_host_config": rh_info["resource_host_config"],
        "resource_host_config_configured": rh_info["resource_host_config_exists"],
        "pg_port_in_use": tcp_port_in_use("127.0.0.1", cfg.pg_port),
        "api_port_in_use": False if cfg.api_uds else tcp_port_in_use("127.0.0.1", cfg.api_port),
        "hub_https_enabled": cfg.hub_https_enabled,
        "hub_https_port_in_use": tcp_port_in_use("127.0.0.1", cfg.hub_https_port),
        "remote_port_in_use": tcp_port_in_use("127.0.0.1", cfg.remote_port),
        "wsl_network_hint": (
            "建议在 Windows %USERPROFILE%\\.wslconfig 配置 networkingMode=mirrored 以避免 WSL 重启改变 IP；"
            "未配置时每次运行 up 将自动按最新 IP 续签服务端 SAN 证书。"
        ) if wsl_distro else None,
    }
    return {"status": "ok", "instance": cfg.instance_name, "profile": cfg.profile, "checks": checks}


def _prepare_l2_engineering(
    cfg: StackConfig,
    installation_id: str | None,
    *,
    restart_if_running: bool = False,
) -> tuple[StackConfig, dict[str, Any]]:
    if not cfg.resource_host_auto_manage:
        rh_info = resource_host_status(cfg)
        needs_manual_restart = bool(rh_info["reachable"] and (restart_if_running or rh_info.get("revision_stale")))
        if needs_manual_restart:
            hint: str | None = (
                "数据库已升级或运行中的 ResourceHost 基线版本落后，且当前已关闭自动管理；"
                "请手动重启 ResourceHost（./scripts/cloudhelm.sh resource-host down && "
                "./scripts/cloudhelm.sh resource-host up），以避免旧进程拒绝请求。"
            )
        elif rh_info["reachable"]:
            hint = None
        else:
            hint = "已关闭自动管理，可运行 ./scripts/cloudhelm.sh resource-host up 初始化并启动本地 ResourceHost。"
        return cfg, {
            "status": "restart_required" if needs_manual_restart else (
                "ready" if rh_info["reachable"] else "manual_required"
            ),
            "auto_manage": False,
            "resource_host_socket": cfg.resource_control_socket,
            "resource_host_reachable": rh_info["reachable"],
            "engineering_registry_file": rh_info["engineering_registry_file"],
            "resource_host_config": rh_info["resource_host_config"],
            "hint": hint,
        }

    try:
        setup = ensure_resource_host_ready(
            cfg,
            hub_incarnation=installation_id,
            restart_if_running=restart_if_running,
        )
        updated_cfg = _resolve_mounted_l3_artifact_dir(cfg)
        return updated_cfg, {
            "status": "ready",
            "auto_manage": True,
            "resource_host_socket": updated_cfg.resource_control_socket,
            "resource_host_reachable": socket_reachable(updated_cfg.resource_control_socket),
            "engineering_registry_file": setup["engineering_registry_file"],
            "resource_host_config": setup["resource_host_config"],
            "init": setup["init"],
            "service": setup["service"],
        }
    except RootPrivilegeRequiredError as exc:
        rh_info = resource_host_status(cfg)
        return cfg, {
            "status": "needs_sudo",
            "auto_manage": True,
            "resource_host_socket": cfg.resource_control_socket,
            "resource_host_reachable": rh_info["reachable"],
            "engineering_registry_file": rh_info["engineering_registry_file"],
            "resource_host_config": rh_info["resource_host_config"],
            "message": str(exc),
            "action_required": exc.command,
        }


def _setup_hub_https(cfg: StackConfig) -> dict[str, Any]:
    tls_info = ensure_hub_tls(cfg)
    site_path, main_path = write_hub_nginx_configs(
        cfg,
        cert_path=str(tls_info["server_cert"]),
        key_path=str(tls_info["server_key"]),
    )
    host_ip = tls_info.get("detected_host_ip")
    url = cfg.suggested_hub_https_url(host_ip if isinstance(host_ip, str) else None)
    base: dict[str, Any] = {
        "enabled": True,
        "mode": tls_info["mode"],
        "listen": f"https://{cfg.hub_https_bind_host}:{cfg.hub_https_port}",
        "url": url,
        "upstream": cfg.api_upstream_target,
        "ca_cert": tls_info["ca_cert"],
        "server_cert": tls_info["server_cert"],
        "server_key": tls_info["server_key"],
        "san": tls_info["san"],
        "config_path": str(site_path),
        "main_config_path": str(main_path),
    }
    if _find_nginx() is None:
        return {
            **base,
            "status": "config_rendered_nginx_not_installed",
            "hint": (
                "本机未安装 nginx，已生成证书与反代配置。"
                f"安装 nginx 后可执行 sudo cp {site_path} /etc/nginx/conf.d/cloudhelm-hub.conf && "
                "sudo nginx -t && sudo systemctl reload nginx。"
            ),
        }
    proc = _start_managed_nginx(
        cfg,
        main_conf=main_path,
        ca_cert=str(tls_info["ca_cert"]) if tls_info.get("ca_cert") else None,
        check_health=True,
    )
    return {**base, "status": "running", **proc}


def cmd_up(cfg: StackConfig) -> dict[str, Any]:
    if sys.platform != "linux":
        raise RuntimeError("CloudHelm 运行栈需要在 Linux 或 WSL 环境中启动。")
    if os.geteuid() == 0:
        raise RuntimeError(
            "不能直接以 root 账号执行 up（会导致运行目录属主与 CLOUDHELM_RUNTIME_UID 冲突，"
            "并造成 Nginx worker 降权后无权访问临时目录）。"
            "请改用非 root 运行账号（例如执行 su - <user>）后再运行 cloudhelm.sh up；"
            "需要提权的步骤会自动通过 sudo 处理，或单独使用 cloudhelm.sh resource-host up。"
        )
    paths = materialize_secrets(cfg)

    # 1. 启动 PostgreSQL（启用联网搜索时一并启动本地 SearXNG）
    compose_profiles = ("web-search",) if cfg.searxng_enabled else ()
    res = _compose(cfg, "up", "--detach", "--wait", "--wait-timeout", "45", profiles=compose_profiles)
    if res.returncode != 0:
        raise RuntimeError(f"Docker Compose 启动失败：{(res.stderr or res.stdout)[-240:].strip()}")
    if cfg.searxng_enabled and not wait_http_health(f"http://127.0.0.1:{cfg.searxng_port}/healthz", timeout=20.0):
        raise RuntimeError("本地 SearXNG 健康检查超时。")
    _bootstrap_postgres_roles(cfg, paths)

    # 2. 检查数据库状态，按需执行空库初始化或线性增量升级
    db_action, db_state = _ensure_database_ready(cfg, paths)

    # 3. L2/L3 自动准备并拉起本地 ResourceHost（数据库升级后自动重启旧进程以加载最新基线版本）
    l2_engineering: dict[str, Any] | None = None
    if cfg.profile in {"L2", "L3"}:
        cfg, l2_engineering = _prepare_l2_engineering(
            cfg,
            db_state.get("installation_id"),
            restart_if_running=db_action == "upgrade",
        )

    return _start_hub(cfg, paths, db_action, db_state, l2_engineering=l2_engineering)


def _start_hub(
    cfg: StackConfig,
    paths: dict[str, Path],
    db_action: str,
    db_state: dict[str, Any],
    *,
    l2_engineering: dict[str, Any] | None = None,
) -> dict[str, Any]:
    tls_info = ensure_remote_tls(cfg) if cfg.profile == "L3" else None
    eng_file_ready = bool(cfg.engineering_registry_file and Path(cfg.engineering_registry_file).is_file())
    common_runtime_env = {
        **cfg.operations_env,
        "CLOUDHELM_MODEL_SECRET_KEY_FILE": str(paths["model_secret_key"]),
        "CLOUDHELM_DELIVERY_SECRET_KEY_FILE": str(paths["delivery_secret_key"]),
        "CLOUDHELM_NOTIFICATION_SECRET_KEY_FILE": str(paths["notification_secret_key"]),
        "CLOUDHELM_SEARXNG_ENABLED": "1" if cfg.searxng_enabled else "0",
        "CLOUDHELM_SEARXNG_BASE_URL": cfg.searxng_base_url,
        "CLOUDHELM_SEARXNG_ENGINES": cfg.searxng_engines,
        "CLOUDHELM_WEB_ALLOW_FAKE_IP_DNS": "1" if cfg.web_allow_fake_ip_dns else "0",
    }
    if eng_file_ready and cfg.engineering_registry_file:
        common_runtime_env["CLOUDHELM_ENGINEERING_REGISTRY_FILE"] = cfg.engineering_registry_file
    if tls_info:
        common_runtime_env["CLOUDHELM_REMOTE_CA_FILE"] = str(tls_info["ca_cert"])
        common_runtime_env["CLOUDHELM_REMOTE_ARTIFACT_ROOT"] = str(cfg.artifact_dir)
        common_runtime_env["CLOUDHELM_REMOTE_PORT"] = str(cfg.remote_port)
        common_runtime_env.setdefault("CLOUDHELM_TARGET_BUILD_REQUIRED", "1")
        common_runtime_env.setdefault("CLOUDHELM_BUILD_ARTIFACT_DESTINATION", "node")

    # 4. L3 远端通道（先于 Worker 启动，使自动检查能立即连上端口）
    l3_remote_channel: dict[str, Any] | None = None
    if tls_info:
        remote_env = _clean_env(cfg, {
            "CLOUDHELM_WORKER_DATABASE_URL_FILE": str(paths["worker_url"]),
            "CLOUDHELM_DELIVERY_SECRET_KEY_FILE": str(paths["delivery_secret_key"]),
            "CLOUDHELM_REMOTE_ARTIFACT_ROOT": str(cfg.artifact_dir),
        })
        if eng_file_ready and cfg.engineering_registry_file:
            remote_env["CLOUDHELM_ENGINEERING_REGISTRY_FILE"] = cfg.engineering_registry_file
        else:
            remote_env.pop("CLOUDHELM_ENGINEERING_REGISTRY_FILE", None)
        remote_cmd = [
            sys.executable, "-B", "-m", "uvicorn",
            "modules.orchestration.l3_http:create_app", "--factory",
            "--host", cfg.remote_bind_host,
            "--port", str(cfg.remote_port),
            "--ssl-certfile", str(tls_info["server_cert"]),
            "--ssl-keyfile", str(tls_info["server_key"]),
            "--no-access-log", "--no-server-header", "--log-level", "warning",
        ]
        remote_pid, remote_log = _spawn_daemon("remote-http", remote_cmd, remote_env, cfg)
        if not wait_http_health(
            f"https://127.0.0.1:{cfg.remote_port}/remote/v1/sample",
            timeout=20.0, ca_file=str(tls_info["ca_cert"]), expected_statuses={405, 401, 422},
        ):
            raise RuntimeError("L3 远端 HTTPS 通道健康检查超时。")
        if not wait_http_health(
            f"https://127.0.0.1:{cfg.remote_port}/runner/v1/hello",
            timeout=5.0, ca_file=str(tls_info["ca_cert"]), expected_statuses={405},
        ):
            raise RuntimeError("Runner 通道未启动，请先停止旧 L3 服务再按当前版本启动。")
        host_ip = tls_info.get("detected_host_ip") or "127.0.0.1"
        l3_remote_channel = {
            "pid": remote_pid,
            "listen": f"https://{cfg.remote_bind_host}:{cfg.remote_port}",
            "suggested_hub_url": f"https://{host_ip}:{cfg.remote_port}",
            "ca_cert": tls_info["ca_cert"],
            "san": tls_info["san"],
            "artifact_root": str(cfg.artifact_dir),
            "target_build": "构建前按项目、目标安装和平台查询 Hub 中登记的 Runner。",
            "log": str(remote_log),
        }

    # 5. Hub Worker
    worker_log = cfg.log_dir / "hub-worker.log"
    worker_already = pid_alive(read_pid(cfg.run_dir / "hub-worker.pid"))
    worker_offset = worker_log.stat().st_size if worker_log.is_file() else 0
    worker_env = _clean_env(cfg, {
        **common_runtime_env,
        "CLOUDHELM_WORKER_DATABASE_URL_FILE": str(paths["worker_url"]),
    })
    worker_pid, _ = _spawn_daemon(
        "hub-worker",
        [sys.executable, "-B", "-m", "services.hub-worker",
         "--shutdown-grace-seconds", str(cfg.worker_shutdown_grace)],
        worker_env, cfg,
    )
    if not worker_already:
        _wait_worker_ready(worker_pid, worker_log, offset=worker_offset, timeout=30.0)

    # 6. Hub API
    api_env = _clean_env(cfg, {
        **common_runtime_env,
        **cfg.integration_env,
        "CLOUDHELM_API_DATABASE_URL_FILE": str(paths["api_url"]),
    })
    api_args = (
        [sys.executable, "-B", "-m", "services.hub-api", "--uds", cfg.api_uds]
        if cfg.api_uds
        else [sys.executable, "-B", "-m", "services.hub-api", "--dev-loopback-port", str(cfg.api_port)]
    )
    api_pid, api_log = _spawn_daemon("hub-api", api_args, api_env, cfg)
    if cfg.api_uds:
        deadline = time.monotonic() + 20.0
        while time.monotonic() < deadline and not Path(cfg.api_uds).is_socket():
            if not pid_alive(api_pid):
                raise RuntimeError("Hub API 启动失败，请检查 hub-api.log。")
            time.sleep(0.2)
        if not Path(cfg.api_uds).is_socket():
            raise RuntimeError(f"等待 Hub API Unix 套接字就绪超时：{cfg.api_uds}")
    else:
        if not wait_http_health(f"http://127.0.0.1:{cfg.api_port}/health/live", timeout=25.0):
            raise RuntimeError("Hub API 健康检查超时。")

    # 7. 可选 Hub HTTPS 反向代理
    hub_https: dict[str, Any] = {"enabled": False}
    if cfg.hub_https_enabled:
        hub_https = _setup_hub_https(cfg)

    result: dict[str, Any] = {
        "status": "ready",
        "instance": cfg.instance_name,
        "profile": cfg.profile,
        "detected_host_ipv4": detect_host_ipv4(),
        "database": {
            "port": cfg.pg_port,
            "action": db_action,
            "installation_id": db_state.get("installation_id"),
            "business_revision": db_state.get("business_revision"),
        },
        "hub_worker": {"pid": worker_pid, "log": str(worker_log)},
        "hub_api": {"pid": api_pid, "url": cfg.api_base_url, "log": str(api_log)},
        "hub_https": hub_https,
        "searxng": (
            {"enabled": True, "url": cfg.searxng_base_url, "engines": cfg.searxng_engines}
            if cfg.searxng_enabled else {"enabled": False}
        ),
    }

    if l2_engineering is not None:
        result["l2_engineering"] = l2_engineering
    if l3_remote_channel is not None:
        result["l3_remote_channel"] = l3_remote_channel

    return result


def cmd_down(cfg: StackConfig, *, stop_db: bool = False, keep_resource_host: bool = False) -> dict[str, Any]:
    # 严格按逆序优雅停机，先停代理与入口，再让 Worker 排空退出，最后停资源服务和数据库
    nginx_state = _stop_process("hub-nginx", cfg, timeout=10.0)
    remote_state = _stop_process("remote-http", cfg, timeout=10.0)
    api_state = _stop_process("hub-api", cfg, timeout=12.0)
    worker_state = _stop_process(
        "hub-worker", cfg, wait_marker="shutdown_requested", timeout=float(cfg.worker_shutdown_grace + 10)
    )

    if keep_resource_host:
        rh_state: dict[str, Any] = {"status": "kept_running", "socket": cfg.resource_control_socket}
    else:
        try:
            rh_state = stop_resource_host(cfg)
        except RootPrivilegeRequiredError as exc:
            rh_state = {
                "status": "needs_sudo",
                "socket": cfg.resource_control_socket,
                "message": str(exc),
                "action_required": exc.command,
            }

    db_state = "kept_running"
    searxng_state = "not_configured"
    if (cfg.instance_dir / "compose.env").is_file():
        if stop_db:
            res = _compose(cfg, "stop", profiles=("web-search",))
            db_state = "stopped" if res.returncode == 0 else "stop_failed"
            searxng_state = db_state
        else:
            res = _compose(cfg, "stop", "searxng", profiles=("web-search",))
            searxng_state = "stopped" if res.returncode == 0 else "stop_failed"

    return {
        "status": "stopped",
        "instance": cfg.instance_name,
        "hub_https": nginx_state,
        "remote_http": remote_state,
        "hub_api": api_state,
        "hub_worker": worker_state,
        "resource_host": rh_state,
        "postgres": db_state,
        "searxng": searxng_state,
    }


def cmd_status(cfg: StackConfig) -> dict[str, Any]:
    worker_pid = read_pid(cfg.run_dir / "hub-worker.pid")
    api_pid = read_pid(cfg.run_dir / "hub-api.pid")
    remote_pid = read_pid(cfg.run_dir / "remote-http.pid")
    nginx_pid = read_pid(cfg.run_dir / "hub-nginx.pid")
    db_status: dict[str, Any] = {"status": "not_configured"}
    mig_url = cfg.secrets_dir / "migrator_database_url"
    if mig_url.is_file():
        _, db_status = _run_db_manage(cfg, {"migrator_url": mig_url}, "status")
    site_conf = cfg.nginx_dir / "cloudhelm-hub.conf"
    ca_cert = cfg.tls_dir / "hub-ca.pem"
    host_ip = detect_host_ipv4()
    return {
        "instance": cfg.instance_name,
        "profile": cfg.profile,
        "detected_host_ipv4": host_ip,
        "postgres": {"port": cfg.pg_port, "reachable": tcp_port_in_use("127.0.0.1", cfg.pg_port), "status": db_status},
        "hub_worker": {"pid": worker_pid, "running": pid_alive(worker_pid)},
        "hub_api": {"pid": api_pid, "running": pid_alive(api_pid), "url": cfg.api_base_url},
        "hub_https": {
            "enabled": cfg.hub_https_enabled,
            "pid": nginx_pid,
            "running": pid_alive(nginx_pid),
            "port": cfg.hub_https_port,
            "url": cfg.suggested_hub_https_url(host_ip),
            "reachable": tcp_port_in_use("127.0.0.1", cfg.hub_https_port),
            "config_path": str(site_conf),
            "config_exists": site_conf.is_file(),
            "ca_cert": str(ca_cert) if ca_cert.is_file() else None,
        },
        "resource_host": resource_host_status(cfg),
        "remote_http": {"pid": remote_pid, "running": pid_alive(remote_pid), "port": cfg.remote_port},
        "searxng": {
            "enabled": cfg.searxng_enabled,
            "port": cfg.searxng_port,
            "url": cfg.searxng_base_url,
            "reachable": tcp_port_in_use("127.0.0.1", cfg.searxng_port),
        },
    }


def cmd_render_proxy(cfg: StackConfig, args: argparse.Namespace) -> dict[str, Any]:
    if args.stop:
        return {
            "status": _stop_process("hub-nginx", cfg, timeout=10.0),
            "instance": cfg.instance_name,
            "config_path": str(args.output or (cfg.nginx_dir / "cloudhelm-hub.conf")),
        }

    tls_info = ensure_hub_tls(cfg)
    site_path, main_path = write_hub_nginx_configs(
        cfg,
        cert_path=str(tls_info["server_cert"]),
        key_path=str(tls_info["server_key"]),
        output_path=args.output,
    )
    host_ip = tls_info.get("detected_host_ip")
    suggested_url = cfg.suggested_hub_https_url(host_ip if isinstance(host_ip, str) else None)
    result: dict[str, Any] = {
        "status": "rendered",
        "instance": cfg.instance_name,
        "mode": tls_info["mode"],
        "listen": f"https://{cfg.hub_https_bind_host}:{cfg.hub_https_port}",
        "suggested_url": suggested_url,
        "upstream": cfg.api_upstream_target,
        "ca_cert": tls_info["ca_cert"],
        "server_cert": tls_info["server_cert"],
        "server_key": tls_info["server_key"],
        "san": tls_info["san"],
        "config_path": str(site_path),
        "main_config_path": str(main_path),
        "nginx_available": _find_nginx() is not None,
        "system_nginx_example": (
            f"sudo cp {site_path} /etc/nginx/conf.d/cloudhelm-hub.conf && "
            "sudo nginx -t && sudo systemctl reload nginx"
        ),
        "standalone_start_command": f"nginx -p {cfg.nginx_dir} -c {main_path}",
    }
    if args.start:
        proc = _start_managed_nginx(
            cfg,
            main_conf=main_path,
            ca_cert=str(tls_info["ca_cert"]) if tls_info.get("ca_cert") else None,
            check_health=False,
        )
        result.update(status="running", **proc)
    return result


def cmd_resource_host(cfg: StackConfig, args: argparse.Namespace) -> dict[str, Any]:
    enable_preview = True if args.enable_preview_slot else None
    if args.action == "status":
        return {"status": "ok", "instance": cfg.instance_name, "resource_host": resource_host_status(cfg)}
    if args.action == "down":
        return {"instance": cfg.instance_name, **stop_resource_host(cfg)}
    if args.action == "init":
        return {
            "instance": cfg.instance_name,
            **init_resource_host(
                cfg,
                storage_gib_override=args.storage_gib,
                enable_preview_slot_override=enable_preview,
                preview_proxy_cgroup_override=args.preview_proxy_cgroup,
            ),
        }
    return {
        "instance": cfg.instance_name,
        **ensure_resource_host_ready(
            cfg,
            storage_gib_override=args.storage_gib,
            enable_preview_slot_override=enable_preview,
            preview_proxy_cgroup_override=args.preview_proxy_cgroup,
        ),
    }


def cmd_bootstrap_demo(cfg: StackConfig) -> dict[str, Any]:
    paths = materialize_secrets(cfg)
    mig_env = {"CLOUDHELM_MIGRATOR_DATABASE_URL_FILE": str(paths["migrator_url"])}
    api_env = {"CLOUDHELM_API_DATABASE_URL_FILE": str(paths["api_url"])}
    mig_engine = create_engine_from_settings(load_database_settings("migrator", environ=mig_env), purpose="maintenance")
    api_engine = create_engine_from_settings(load_database_settings("api", environ=api_env), purpose="normal")
    try:
        maint = IdentityMaintenance(mig_engine)
        user_res = maint.create_user(CreateUserRequest(user_id=cfg.demo_user_id, display_name=cfg.demo_user_name))
        proj_res = maint.create_project(CreateProjectRequest(
            project_id=cfg.demo_project_id, owner_user_id=cfg.demo_user_id, name=cfg.demo_project_name,
        ))

        internal_pair = maint.issue_pairing_code(MaintenanceIssuePairingCodeRequest(
            user_id=cfg.demo_user_id, lifetime_seconds=300, code_ttl_seconds=300,
        ))
        assert internal_pair.pairing_code is not None
        temp_login = exchange_pairing_code(
            api_engine, PairingExchangeRequest(pairing_code=internal_pair.pairing_code),
        )
        actor = None
        try:
            with UnitOfWork(api_engine) as uow:
                actor = authenticate_current(uow, SecretStr(temp_login.access_token))
                project_view = get_project(uow, actor, cfg.demo_project_id)
                roles_page = list_project_roles(uow, actor, cfg.demo_project_id, limit=100)
            already_dev = any(
                item.user_id == cfg.demo_user_id and item.role == "developer"
                and getattr(item, "revoked_at", None) is None
                for item in roles_page.items
            )
            if already_dev:
                binding_status = 200
            else:
                projects_app = ProjectApplication(api_engine)
                dev_actions = tuple(sorted(ROLE_ACTIONS["developer"]))
                binding_res = projects_app.grant_role(
                    actor,
                    cfg.demo_project_id,
                    GrantProjectRoleRequest(
                        expected_project_revision=project_view.revision,
                        expected_permission_revision=project_view.permission_revision,
                        user_id=cfg.demo_user_id,
                        role="developer",
                        actions=dev_actions,
                    ),
                    idempotency_key=f"bootstrap-demo-dev-{cfg.demo_project_id}-{cfg.demo_user_id}-r{project_view.revision}",
                )
                binding_status = binding_res.status_code
        finally:
            if actor is not None:
                logout_current_session(api_engine, actor)
            else:
                maint.revoke_session(RevokeSessionRequest(session_id=temp_login.identity.session_id))

        login_pair = maint.issue_pairing_code(MaintenanceIssuePairingCodeRequest(
            user_id=cfg.demo_user_id, lifetime_seconds=cfg.demo_session_lifetime,
        ))

        out: dict[str, Any] = {
            "status": "ready",
            "instance": cfg.instance_name,
            "hub_url": cfg.api_base_url,
            "user_id": cfg.demo_user_id,
            "user_outcome": user_res.outcome,
            "project_id": cfg.demo_project_id,
            "project_outcome": proj_res.outcome,
            "developer_role_granted": True,
            "developer_binding_status": binding_status,
            "pairing_id": login_pair.pairing_id,
            "pairing_code": login_pair.pairing_code,
            "pairing_expires_at": login_pair.expires_at.isoformat() if login_pair.expires_at else None,
            "note": (
                "请在 Desktop 登录页切换至「配对码登录」并输入上面的 pairing_code 完成登录；"
                f"如需改用账号密码登录，可运行 python -m modules.identity.cli set-password --user-id {cfg.demo_user_id} --username {cfg.demo_user_id} --password-stdin 设置密码。"
            ),
        }
        if cfg.hub_https_enabled:
            out["hub_https_url"] = cfg.suggested_hub_https_url(detect_host_ipv4())
        return out
    finally:
        api_engine.dispose()
        mig_engine.dispose()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="CloudHelm 一键运行态管理脚本 (L1/L2/L3)")
    parser.add_argument("--env-file", type=Path, default=None, help="指定 .env 路径（默认读取仓库根目录 .env）")
    parser.add_argument("--instance", default=None, help="覆盖 CLOUDHELM_INSTANCE_NAME")
    parser.add_argument("--profile", choices=("L1", "L2", "L3"), default=None, help="覆盖启动档位")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("doctor", help="检查 Linux/WSL 环境、Docker、Nginx、端口与路径前提")
    sub.add_parser("up", help="按档位初始化数据库并拉起全部服务（L2/L3 自动管理 ResourceHost）")

    proxy_p = sub.add_parser("render-proxy", help="签发证书并渲染 Hub API HTTPS Nginx 反向代理配置")
    proxy_p.add_argument("--output", type=Path, default=None, help="输出反代配置路径（默认写入实例 nginx 目录）")
    proxy_p.add_argument("--start", action="store_true", help="渲染后立即启动实例独立的托管 Nginx 进程")
    proxy_p.add_argument("--stop", action="store_true", help="停止当前实例的托管 Nginx 进程")

    rh_p = sub.add_parser("resource-host", help="初始化、启停或查看 L2/L3 本地 ResourceHost 与开发盘")
    rh_p.add_argument("action", choices=("init", "up", "down", "status"), help="要执行的操作")
    rh_p.add_argument("--storage-gib", type=int, default=None, help=f"覆盖开发盘容量（GiB，6..{MAX_STORAGE_GIB}）")
    rh_p.add_argument("--enable-preview-slot", action="store_true", help="初始化时开启本地预览槽位")
    rh_p.add_argument("--preview-proxy-cgroup", default=None, help="本地预览代理的 systemd cgroup 路径")

    node = sub.add_parser("connect-runner", help="为已安装 Remote Agent 的 L3 目标机启用同机构建")
    node.add_argument("--project-id", required=True, help="项目 ID")
    node.add_argument("--target-id", required=True, help="目标节点 ID")
    node.add_argument("--identity-file", type=Path, required=True, help="目标机管理员的 SSH 私钥文件")
    node.add_argument("--tools-dir", required=True, help="目标机 Runner 工具目录")
    node.add_argument("--state-root", default=None, help="目标机状态根目录")
    node.add_argument("--runtime-uid", type=int, default=None, help="目标机 Runner 运行 UID")
    node.add_argument("--runtime-gid", type=int, default=None, help="目标机 Runner 运行 GID")
    node.add_argument("--storage-gib", type=int, default=9, help=f"目标机开发盘容量（GiB，4..{MAX_STORAGE_GIB}，默认 9）")
    node.add_argument("--runner-name", default=None, help="目标机 Runner 实例名")
    node.add_argument("--hub-url", default=None, help="目标机连接 Hub 的 HTTPS 地址")
    node.add_argument("--user-id", default=None, help="执行节点绑定的管理用户 ID，默认使用演示用户")
    node.add_argument("--with-browser", action="store_true", default=False, help="要求检查并启用目标机浏览器验收工具")

    down_p = sub.add_parser("down", help="按逆序优雅停机（确保 Worker 排空退出）")
    down_p.add_argument("--stop-db", action="store_true", help="同时停止 PostgreSQL 容器（保留数据卷）")
    down_p.add_argument("--keep-resource-host", action="store_true", help="停机时保留本地 ResourceHost 继续运行")

    sub.add_parser("status", help="查看全部组件运行状态、HTTPS 反代与 ResourceHost 状态")
    sub.add_parser("bootstrap-demo", help="幂等初始化演示用户、项目、developer 授权与一次性登录配对码")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "render-proxy" and args.start and args.stop:
        parser.error("--start 与 --stop 不能同时使用")
    try:
        cfg = load_stack_config(
            env_file=args.env_file,
            profile_override=args.profile,
            instance_override=args.instance,
            starting=args.command == "up",
        )
        if args.command == "doctor":
            out = cmd_doctor(cfg)
        elif args.command == "up":
            out = cmd_up(cfg)
        elif args.command == "render-proxy":
            out = cmd_render_proxy(cfg, args)
        elif args.command == "resource-host":
            out = cmd_resource_host(cfg, args)
        elif args.command == "connect-runner":
            from scripts.stack.node_connect import connect_runner

            out = connect_runner(cfg, args)
        elif args.command == "down":
            out = cmd_down(cfg, stop_db=args.stop_db, keep_resource_host=args.keep_resource_host)
        elif args.command == "status":
            out = cmd_status(cfg)
        else:
            out = cmd_bootstrap_demo(cfg)
        print(json.dumps(out, ensure_ascii=False, indent=2), flush=True)
        return 0
    except RootPrivilegeRequiredError as exc:
        print(
            json.dumps(
                {"status": "needs_sudo", "error": str(exc), "command": exc.command},
                ensure_ascii=False,
            ),
            file=sys.stderr,
        )
        return 1
    except Exception as exc:
        if args.command == "connect-runner" and not isinstance(exc, RuntimeError):
            error = getattr(exc, "code", None) or f"目标机接入失败（{type(exc).__name__}），请核对登记与节点状态。"
        else:
            error = str(exc)
        print(json.dumps({"status": "failed", "error": error}, ensure_ascii=False), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
