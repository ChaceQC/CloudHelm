"""保留本轮节点和 Hub，等待 Windows 原生窗口核对已经关闭的故障。"""

import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time

from modules.identity.bootstrap import IdentityMaintenance
from packages.contracts.p1.identity_requests import IssueSessionRequest, RevokeSessionRequest
from scripts.stack_runtime_io import wait_http_health


def _stop_api(api):
    if api.poll() is None:
        api.terminate()
    try:
        api.wait(timeout=20)
    except subprocess.TimeoutExpired:
        api.kill()
        api.wait(timeout=5)


def wait_for_desktop(task, binding, incident_ids):
    if os.environ.get("P5_DESKTOP") != "1":
        return
    root = Path(os.environ["CLOUDHELM_STATE_ROOT"])
    directory = root / "desktop"
    directory.mkdir(mode=0o700)
    credential = directory / "owner.token"
    ready = directory / "ready.json"
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    # API 只连接演练库，不继承维护账号或 SSH 配置。
    env = {name: os.environ[name] for name in (
        "PATH", "HOME", "PYTHONPATH", "CLOUDHELM_STATE_ROOT", "CLOUDHELM_REMOTE_PORT",
        "CLOUDHELM_REMOTE_CA_FILE", "CLOUDHELM_NOTES_PROBE_BINDING_ID", "CLOUDHELM_WEBHOOK_CA_FILE",
        "CLOUDHELM_HUB_MONITOR_CONFIGURED",
    ) if name in os.environ}
    env["CLOUDHELM_API_DATABASE_URL"] = f"postgresql+psycopg://cloudhelm_api@/hub?host={root / 'hub'}"
    command = [sys.executable, "-X", "utf8", "-B", "-m", "services.hub-api", "--dev-loopback-port", str(port)]
    maintenance = IdentityMaintenance(task.maintenance_engine)
    session = None
    with subprocess.Popen(command, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as api:
        try:
            if not wait_http_health(url + "/health/live", timeout=60):
                raise RuntimeError("desktop_api_start_failed")
            session = maintenance.issue_session(IssueSessionRequest(
                user_id="owner", lifetime_seconds=1800, credential_file=str(credential)))
            windows_path = subprocess.check_output(["wslpath", "-w", credential], encoding="utf-8").strip()
            details = dict(url=url, project_id=binding.project_id, binding_id=binding.binding_id,
                           incident_ids=incident_ids)
            ready.write_text(json.dumps(details, ensure_ascii=False), encoding="utf-8")
            print("原生窗口核对", details, flush=True)
            print("从文件选择器导入本轮会话", windows_path, flush=True)
            print("请在 30 分钟内核对并断开连接，删除此标记继续演练", ready, flush=True)
            deadline = time.monotonic() + 1800
            while ready.exists():
                if api.poll() is not None:
                    raise RuntimeError("desktop_api_stopped")
                if time.monotonic() >= deadline:
                    raise TimeoutError("desktop_check_timeout")
                time.sleep(1)
        finally:
            try:
                try:
                    ready.unlink(missing_ok=True)
                finally:
                    credential.unlink(missing_ok=True)
            finally:
                try:
                    _stop_api(api)
                finally:
                    if session is not None:
                        maintenance.revoke_session(RevokeSessionRequest(session_id=session.session_id))
