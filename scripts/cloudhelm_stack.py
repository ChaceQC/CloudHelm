"""One-command CloudHelm stack lifecycle manager (L1 / L2 / L3) for Linux / WSL."""

from __future__ import annotations

import argparse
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
from sqlalchemy.engine import make_url

from database.connection import create_engine_from_settings
from database.permissions import DBOS_RUNTIME_ROLE
from database.readiness import ROLE_CONNECTION_LIMITS, ROLE_NAMES
from database.settings import load_database_settings
from modules.identity.bootstrap import IdentityMaintenance
from modules.identity.grants import list_project_roles
from modules.identity.policy import ROLE_ACTIONS
from modules.projects.commands import ProjectApplication
from modules.projects.queries import get_project
from packages.contracts.p1.identity_requests import (
    CreateProjectRequest, CreateUserRequest, GrantProjectRoleRequest, IssueSessionRequest,
)
from scripts.stack_runtime_io import (
    ROOT, StackConfig, detect_host_ipv4, ensure_remote_tls, load_stack_config,
    materialize_secrets, pid_alive, read_pid, socket_reachable, tcp_port_in_use, wait_http_health, write_private_file,
)

COMPOSE_FILE = ROOT / "infra/runtime/compose.yaml"
DOCKER_SOCKET = "unix:///var/run/docker.sock"


def _clean_env(cfg: StackConfig, extras: dict[str, str] | None = None) -> dict[str, str]:
    excluded = ("DBOS_", "CLOUDHELM_") if cfg.instance_name == "demo-full" else (
        "DBOS_", "CLOUDHELM_GHCR_", "CLOUDHELM_ACTIONS_")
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


def _bootstrap_postgres_roles(cfg: StackConfig, paths: dict[str, Path]) -> None:
    bootstrap_pw = paths["bootstrap_password"].read_text(encoding="utf-8").strip()
    admin_url = f"postgresql://cloudhelm_bootstrap_admin:{bootstrap_pw}@127.0.0.1:{cfg.pg_port}/cloudhelm"
    with psycopg.connect(admin_url, autocommit=True, connect_timeout=5) as conn:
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


def _spawn_daemon(name: str, cmd: list[str], env: dict[str, str], cfg: StackConfig) -> tuple[int, Path]:
    pid_path = cfg.run_dir / f"{name}.pid"
    log_path = cfg.log_dir / f"{name}.log"
    existing = read_pid(pid_path)
    if pid_alive(existing):
        return int(existing), log_path
    with log_path.open("ab") as log_handle:
        proc = subprocess.Popen(
            cmd, cwd=ROOT, env=env, stdin=subprocess.DEVNULL,
            stdout=log_handle, stderr=subprocess.STDOUT, start_new_session=True,
        )
    write_private_file(pid_path, f"{proc.pid}\n", overwrite=True)
    return proc.pid, log_path


def _wait_worker_ready(pid: int, log_path: Path, *, offset: int, timeout: float = 30.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not pid_alive(pid):
            raise RuntimeError("worker_exited_during_startup")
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
                    raise RuntimeError("worker_startup_rejected")
        time.sleep(0.25)
    raise RuntimeError("worker_startup_timeout")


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


def cmd_doctor(cfg: StackConfig) -> dict[str, Any]:
    host_ip = detect_host_ipv4()
    docker_ok = Path("/var/run/docker.sock").is_socket()
    wsl_distro = os.environ.get("WSL_DISTRO_NAME")
    checks = {
        "platform": sys.platform,
        "wsl_distro": wsl_distro,
        "detected_host_ipv4": host_ip,
        "state_root": str(cfg.state_dir),
        "state_root_linux_native": not str(cfg.state_dir).startswith("/mnt/"),
        "docker_socket_ready": docker_ok,
        "openssl_available": shutil.which("openssl") is not None,
        "ssh_available": shutil.which("ssh") is not None,
        "resource_host_socket": cfg.resource_control_socket,
        "resource_host_reachable": socket_reachable(cfg.resource_control_socket),
        "pg_port_in_use": tcp_port_in_use("127.0.0.1", cfg.pg_port),
        "api_port_in_use": False if cfg.api_uds else tcp_port_in_use("127.0.0.1", cfg.api_port),
        "remote_port_in_use": tcp_port_in_use("127.0.0.1", cfg.remote_port),
        "engineering_registry_configured": bool(cfg.engineering_registry_file and Path(cfg.engineering_registry_file).is_file()),
        "wsl_network_hint": (
            "建议在 Windows %USERPROFILE%\\.wslconfig 配置 networkingMode=mirrored 以避免 WSL 重启改变 IP；"
            "未配置时每次运行 up 将自动按最新 eth0 IP 续签 L3 服务端 SAN 证书。"
        ) if wsl_distro else None,
    }
    return {"status": "ok", "instance": cfg.instance_name, "profile": cfg.profile, "checks": checks}


def cmd_up(cfg: StackConfig) -> dict[str, Any]:
    if sys.platform != "linux":
        raise RuntimeError("cloudhelm_stack_requires_linux_or_wsl")
    paths = materialize_secrets(cfg)

    # 1. PostgreSQL (and optional local SearXNG when enabled)
    compose_profiles = ("web-search",) if cfg.searxng_enabled else ()
    res = _compose(cfg, "up", "--detach", "--wait", "--wait-timeout", "45", profiles=compose_profiles)
    if res.returncode != 0:
        raise RuntimeError(f"compose_start_failed:{(res.stderr or res.stdout)[-240:].strip()}")
    if cfg.searxng_enabled and not wait_http_health(f"http://127.0.0.1:{cfg.searxng_port}/healthz", timeout=20.0):
        raise RuntimeError("searxng_health_timeout")
    _bootstrap_postgres_roles(cfg, paths)

    # 2. Initialize the current schema or check the running installation.
    db_action = "status" if pid_alive(read_pid(cfg.run_dir / "hub-worker.pid")) else "initialize"
    db_code, db_state = _run_db_manage(cfg, paths, db_action)
    if db_code != 0 or db_state.get("status") != "ready":
        raise RuntimeError(f"database_not_ready:{db_state.get('reason', db_state.get('status', 'unknown'))}")
    return _start_hub(cfg, paths, db_action, db_state)


def _start_hub(cfg: StackConfig, paths: dict[str, Path], db_action: str, db_state: dict[str, Any]) -> dict[str, Any]:
    tls_info = ensure_remote_tls(cfg) if cfg.profile == "L3" else None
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
    if cfg.engineering_registry_file:
        common_runtime_env["CLOUDHELM_ENGINEERING_REGISTRY_FILE"] = cfg.engineering_registry_file
    if tls_info:
        common_runtime_env["CLOUDHELM_REMOTE_CA_FILE"] = str(tls_info["ca_cert"])
        common_runtime_env["CLOUDHELM_REMOTE_ARTIFACT_ROOT"] = str(cfg.artifact_dir)
        common_runtime_env["CLOUDHELM_REMOTE_PORT"] = str(cfg.remote_port)
        common_runtime_env.setdefault("CLOUDHELM_TARGET_BUILD_REQUIRED", "1")
        common_runtime_env.setdefault("CLOUDHELM_BUILD_ARTIFACT_DESTINATION", "node")
        # 只读取当前实例登记的目标机，不能继承外层 shell 或其他项目的 Runner。
        binding_file = cfg.instance_dir / "target-build.json"
        binding = json.loads(binding_file.read_text(encoding="utf-8")) if binding_file.exists() else {}
        common_runtime_env["CLOUDHELM_INDEPENDENT_BUILD_RUNNER_ID"] = binding.get("runner_id", "")

    # 3. L3 Remote HTTPS channel (start before Hub Worker so automatic readiness checks see the port immediately)
    l3_remote_channel: dict[str, Any] | None = None
    if tls_info:
        remote_env = _clean_env(cfg, {
            "CLOUDHELM_WORKER_DATABASE_URL_FILE": str(paths["worker_url"]),
            "CLOUDHELM_DELIVERY_SECRET_KEY_FILE": str(paths["delivery_secret_key"]),
            "CLOUDHELM_REMOTE_ARTIFACT_ROOT": str(cfg.artifact_dir),
        })
        if cfg.engineering_registry_file:
            remote_env["CLOUDHELM_ENGINEERING_REGISTRY_FILE"] = cfg.engineering_registry_file
        else:
            remote_env.pop("CLOUDHELM_ENGINEERING_REGISTRY_FILE", None)
        remote_cmd = [
            sys.executable, "-B", "-m", "uvicorn",
            "modules.execution.l3_http:create_app", "--factory",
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
            raise RuntimeError("remote_http_health_timeout")
        if not wait_http_health(
            f"https://127.0.0.1:{cfg.remote_port}/runner/v1/hello",
            timeout=5.0, ca_file=str(tls_info["ca_cert"]), expected_statuses={405},
        ):
            raise RuntimeError("Runner 通道未启动，请先停止原 L3 服务，再按当前版本启动。")
        host_ip = tls_info.get("detected_host_ip") or "127.0.0.1"
        l3_remote_channel = {
            "pid": remote_pid,
            "listen": f"https://{cfg.remote_bind_host}:{cfg.remote_port}",
            "suggested_hub_url": f"https://{host_ip}:{cfg.remote_port}",
            "ca_cert": tls_info["ca_cert"],
            "san": tls_info["san"],
            "artifact_root": str(cfg.artifact_dir),
            "target_build": binding or "尚未接入目标机 Runner，新构建将暂停。",
            "log": str(remote_log),
        }

    # 4. Hub Worker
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

    # 5. Hub API
    api_env = _clean_env(cfg, {
        **common_runtime_env,
        **cfg.integration_env,
        "CLOUDHELM_API_DATABASE_URL_FILE": str(paths["api_url"]),
    })
    api_args = ([sys.executable, "-B", "-m", "services.hub-api", "--uds", cfg.api_uds]
                if cfg.api_uds else
                [sys.executable, "-B", "-m", "services.hub-api", "--dev-loopback-port", str(cfg.api_port)])
    api_pid, api_log = _spawn_daemon("hub-api", api_args, api_env, cfg)
    if cfg.api_uds:
        deadline = time.monotonic() + 20.0
        while time.monotonic() < deadline and not Path(cfg.api_uds).is_socket():
            if not pid_alive(api_pid):
                raise RuntimeError("hub_api_startup_failed")
            time.sleep(0.2)
    else:
        if not wait_http_health(f"http://127.0.0.1:{cfg.api_port}/health/live", timeout=25.0):
            raise RuntimeError("hub_api_health_timeout")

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
        "searxng": (
            {"enabled": True, "url": cfg.searxng_base_url, "engines": cfg.searxng_engines}
            if cfg.searxng_enabled else {"enabled": False}
        ),
    }

    # 6. L2 ResourceHost & Engineering visibility
    if cfg.profile in {"L2", "L3"}:
        rh_ok = socket_reachable(cfg.resource_control_socket)
        result["l2_engineering"] = {
            "resource_host_socket": cfg.resource_control_socket,
            "resource_host_reachable": rh_ok,
            "engineering_registry_file": cfg.engineering_registry_file,
            "hint": None if rh_ok else (
                "本地 ResourceHost 未在运行。如需本地开发容器/离线构建，请使用 sudo 运行: "
                "sudo -E uv run --locked --offline --no-sync python -B -m services.dev-runner.resource_host "
                "serve --registration-file <resource_host.json>"
            ),
        }

    if l3_remote_channel is not None:
        result["l3_remote_channel"] = l3_remote_channel

    return result


def cmd_down(cfg: StackConfig, *, stop_db: bool = False) -> dict[str, Any]:
    # Strict reverse shutdown order so Worker always drains cleanly before DB stops.
    remote_state = _stop_process("remote-http", cfg, timeout=10.0)
    api_state = _stop_process("hub-api", cfg, timeout=12.0)
    worker_state = _stop_process(
        "hub-worker", cfg, wait_marker="shutdown_requested", timeout=float(cfg.worker_shutdown_grace + 10)
    )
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
        "remote_http": remote_state,
        "hub_api": api_state,
        "hub_worker": worker_state,
        "postgres": db_state,
        "searxng": searxng_state,
    }


def cmd_status(cfg: StackConfig) -> dict[str, Any]:
    worker_pid = read_pid(cfg.run_dir / "hub-worker.pid")
    api_pid = read_pid(cfg.run_dir / "hub-api.pid")
    remote_pid = read_pid(cfg.run_dir / "remote-http.pid")
    db_status: dict[str, Any] = {"status": "not_configured"}
    mig_url = cfg.secrets_dir / "migrator_database_url"
    if mig_url.is_file():
        _, db_status = _run_db_manage(cfg, {"migrator_url": mig_url}, "status")
    return {
        "instance": cfg.instance_name,
        "profile": cfg.profile,
        "detected_host_ipv4": detect_host_ipv4(),
        "postgres": {"port": cfg.pg_port, "reachable": tcp_port_in_use("127.0.0.1", cfg.pg_port), "baseline": db_status},
        "hub_worker": {"pid": worker_pid, "running": pid_alive(worker_pid)},
        "hub_api": {"pid": api_pid, "running": pid_alive(api_pid), "url": cfg.api_base_url},
        "resource_host": {"socket": cfg.resource_control_socket, "reachable": socket_reachable(cfg.resource_control_socket)},
        "remote_http": {"pid": remote_pid, "running": pid_alive(remote_pid), "port": cfg.remote_port},
        "searxng": {
            "enabled": cfg.searxng_enabled,
            "port": cfg.searxng_port,
            "url": cfg.searxng_base_url,
            "reachable": tcp_port_in_use("127.0.0.1", cfg.searxng_port),
        },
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
        cred_file = cfg.secrets_dir / f"session-{cfg.demo_user_id}.token"
        if cred_file.exists():
            cred_file.unlink()
        sess_res = maint.issue_session(IssueSessionRequest(
            user_id=cfg.demo_user_id, credential_file=str(cred_file), lifetime_seconds=cfg.demo_session_lifetime,
        ))

        # Automatically grant developer role to project owner through the formal ProjectApplication command path.
        from modules.identity.authentication import authenticate_current
        from pydantic import SecretStr
        from database.uow import UnitOfWork

        token_secret = SecretStr(cred_file.read_text(encoding="utf-8").strip())
        with UnitOfWork(api_engine) as uow:
            actor = authenticate_current(uow, token_secret)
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

        exported_copy: str | None = None
        if cfg.demo_session_export_dir:
            export_root = Path(cfg.demo_session_export_dir)
            export_root.mkdir(parents=True, exist_ok=True)
            dst = export_root / f"cloudhelm-{cfg.instance_name}-{cfg.demo_user_id}.token"
            shutil.copyfile(cred_file, dst)
            exported_copy = str(dst)

        return {
            "status": "ready",
            "instance": cfg.instance_name,
            "hub_url": cfg.api_base_url,
            "user_id": cfg.demo_user_id,
            "user_outcome": user_res.outcome,
            "project_id": cfg.demo_project_id,
            "project_outcome": proj_res.outcome,
            "developer_role_granted": True,
            "developer_binding_status": binding_status,
            "session_id": sess_res.session_id,
            "credential_file": str(cred_file),
            "exported_credential_file": exported_copy,
            "note": "凭据文件已按受保护路径生成，请直接在 Desktop「连接与会话」中导入，切勿打印或提交该文件。",
        }
    finally:
        api_engine.dispose()
        mig_engine.dispose()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="CloudHelm 一键运行态管理脚本 (L1/L2/L3)")
    parser.add_argument("--env-file", type=Path, default=None, help="指定 .env 路径（默认仓库根目录 .env）")
    parser.add_argument("--instance", default=None, help="覆盖 CLOUDHELM_INSTANCE_NAME")
    parser.add_argument("--profile", choices=("L1", "L2", "L3"), default=None, help="覆盖启动档位")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("doctor", help="检查 WSL/Linux 环境、Docker、端口与路径前提")
    sub.add_parser("up", help="按档位初始化当前数据库并拉起服务栈")
    node = sub.add_parser("connect-runner", help="为已安装 Remote Agent 的 L3 目标机启用同机构建")
    node.add_argument("--project-id", required=True)
    node.add_argument("--target-id", required=True)
    node.add_argument("--identity-file", type=Path, required=True, help="目标机管理员的 SSH 私钥文件")
    node.add_argument("--tools-dir", required=True, help="目标机上已经准备好的 Runner 工具目录")
    node.add_argument("--session-file", type=Path, help="项目管理会话文件，默认用本实例的演示用户")
    restore = sub.add_parser("restore", help="只读核对原演示数据库、工作盘、服务和端口，默认 demo-full / L2")
    restore.add_argument("--start", action="store_true", help="使用原登记挂载工作盘并启动服务，不初始化数据库")
    restore.add_argument("--foreground", action="store_true", help="启动后保持 WSL 会话，直到 Hub 停止")
    restore.add_argument("--renew-session", action="store_true", help="为原演示用户签发新会话文件，保留旧文件")
    restore.add_argument("--build-operation", help="核对指定构建的三份归档及摘要，默认核对最近一次登记了归档的构建")
    down_p = sub.add_parser("down", help="按逆序优雅停机（确保 Worker 排空退出）")
    down_p.add_argument("--stop-db", action="store_true", help="同时停止 PostgreSQL 容器（保留数据卷）")
    sub.add_parser("status", help="查看全部组件运行状态与基线版本")
    sub.add_parser("bootstrap-demo", help="幂等初始化演示用户、项目、developer 授权与会话凭据文件")
    args = parser.parse_args(argv)
    if args.command == "restore" and args.foreground and not args.start:
        parser.error("--foreground 需要与 --start 一起使用")
    try:
        cfg = load_stack_config(
            env_file=args.env_file, profile_override=args.profile, instance_override=args.instance,
            starting=args.command == "up",
            restore_demo=args.command == "restore" or (
                args.instance == "demo-full" and args.command in {"status", "doctor", "down", "connect-runner"}
            ),
        )
        if args.command == "doctor":
            out = cmd_doctor(cfg)
        elif args.command == "up":
            out = cmd_up(cfg)
        elif args.command == "connect-runner":
            from scripts.stack_node import connect_runner

            out = connect_runner(cfg, args)
        elif args.command == "restore":
            from scripts.stack_restore import restore_demo

            out = restore_demo(cfg, args, _start_hub)
        elif args.command == "down":
            out = cmd_down(cfg, stop_db=args.stop_db)
        elif args.command == "status":
            out = cmd_status(cfg)
        else:
            out = cmd_bootstrap_demo(cfg)
        print(json.dumps(out, ensure_ascii=False, indent=2), flush=True)
        if args.command == "restore" and args.start and args.foreground:
            services = out["services"]
            while pid_alive(services["hub_worker"]["pid"]) and pid_alive(services["hub_api"]["pid"]):
                time.sleep(3)
        return 0
    except Exception as exc:
        if args.command == "connect-runner" and not isinstance(exc, RuntimeError):
            error = getattr(exc, "code", None) or f"目标机接入失败（{type(exc).__name__}），请核对登记与节点状态。"
        elif args.command == "restore" and not isinstance(exc, RuntimeError):
            error = f"恢复检查失败（{type(exc).__name__}），请核对原实例文件和本机运行环境。"
        else:
            error = str(exc)
        print(json.dumps({"status": "failed", "error": error}, ensure_ascii=False), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
