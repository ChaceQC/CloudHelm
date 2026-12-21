"""独立节点上的 P5 联合演练。仅通过外部入口模拟便签读取中断。"""

from contextlib import contextmanager
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import import_module
import os
from secrets import token_urlsafe
import sqlite3
import subprocess
import sys
from threading import Thread
import time
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr

from database.uow import UnitOfWork
from modules.identity.authentication import TOKEN_PREFIX, _token_digest
from modules.identity.bootstrap import _insert_session
from scripts.p4_node_ssh import ssh
from scripts.p5_desktop import wait_for_desktop


@contextmanager
def windows_bridge(note_id):
    # WSL NAT 下，Windows OpenSSH 的 58092 只监听 Windows 回环。仅转发本次三条只读路径。
    class Bridge(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            if self.path not in ("/health", "/ready", f"/api/notes/{note_id}"):
                return self.send_error(404)
            raw = subprocess.run(["curl.exe", "-q", "--noproxy", "*", "-s", "--max-time", "4",
                "--max-filesize", "65536", "--write-out", "%{http_code}", "http://127.0.0.1:58092" + self.path],
                capture_output=True)
            if raw.returncode:
                return self.send_error(502)
            self.send_response(int(raw.stdout[-3:]))
            self.send_header("Content-Length", str(len(raw.stdout) - 3))
            self.end_headers()
            self.wfile.write(raw.stdout[:-3])

    with ThreadingHTTPServer(("127.0.0.1", 58092), Bridge) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield
        finally:
            server.shutdown()
            thread.join()


@contextmanager
def receiver(directory):
    with subprocess.Popen([sys.executable, "-B", "-X", "utf8", "-m", "scripts.p5_webhook_receiver",
                           "--directory", str(directory)], stderr=subprocess.DEVNULL) as child:
        try:
            ca = directory / "hub-ca.pem"
            until = time.monotonic() + 40
            while not ca.exists():
                assert child.poll() is None and time.monotonic() < until, "receiver_start_failed"
                time.sleep(.25)
            with patch.dict(os.environ, CLOUDHELM_WEBHOOK_CA_FILE=str(ca)):
                yield
        finally:
            child.terminate()
            child.wait(timeout=10)


def session(task, *routes, **services):
    app = FastAPI()
    for name in ("operations", *routes):
        app.include_router(import_module(f"services.hub-api.routes_{name}").router)
    import_module("services.hub-api.errors").install_error_handlers(app)
    app.state.runtime = SimpleNamespace(pools=task.pools, **services)
    token = SecretStr(TOKEN_PREFIX + token_urlsafe(32))
    with UnitOfWork(task.maintenance_engine) as uow:
        _insert_session(uow, "owner", uuid4().hex, _token_digest(token), 1800)
    return TestClient(app, headers={"Authorization": "Bearer " + token.get_secret_value()})


def post(client, path, body):
    response = client.post(path, json=body, headers={"Idempotency-Key": uuid4().hex})
    if response.status_code not in (200, 201, 202):
        print("操作失败", response.status_code, response.json().get("code"), flush=True)
        raise AssertionError("operations_command_failed")
    return response.json()


def wait_until(read, label, seconds=190):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if value := read():
            print(label, datetime.now(UTC), flush=True)
            return value
        time.sleep(2)
    raise AssertionError(label + "_timeout")


def exercise_incidents(root, task, node, binding, note_id, resources):
    if os.environ.get("P4_SFTP_CLIENT") == "windows":
        resources.enter_context(windows_bridge(note_id))
    directory = root / "receiver"
    resources.enter_context(receiver(directory))
    resources.enter_context(patch.dict(os.environ, CLOUDHELM_NOTES_PROBE_BINDING_ID=binding.binding_id))
    project = f"/api/projects/{binding.project_id}"
    path = f"{project}/environments/{binding.binding_id}"
    settings = dict(check="note_id", note_id=note_id, interval_seconds=60, timeout_seconds=3,
                    failure_threshold=2, recovery_seconds=120)
    with session(task) as client:
        post(client, path + "/notification-policy", dict(recipient_id="primary", backup_id="backup",
             delivery_seconds=180, ack_seconds=60, retry_seconds=60, cooldown_seconds=300))
        for source in ("internal_http", "external_http"):
            request = dict(settings, source=source)
            trial = post(client, path + "/probes/trials", request)
            policy = post(client, path + "/probes", request)
            print("已登记", policy["policy_id"], trial["trial_id"], flush=True)

        def checks_passed():
            view = client.get(path + "/probes").json()
            if all(e["trial"]["result"] and e["latest"] for e in view["entries"]):
                for entry in view["entries"]:
                    print("试跑和正式样本", entry["source"], entry["trial"]["result"], entry["latest"], flush=True)
                    assert entry["trial"]["result"]["passed"] and entry["latest"]["result"]["passed"]
                assert view["drift"]["kind"] == "matched"
                return True
        wait_until(checks_passed, "机内机外首轮通过", 150)
    marker = node.root + "/p5-fail-note"
    print("关闭客户端，注入机外故障", datetime.now(UTC), flush=True)
    ssh(f"touch {marker}")
    try:
        with sqlite3.connect(directory / "notifications.sqlite3") as received:
            def deliveries():
                return received.execute("SELECT notification_id,received_at,request_count FROM notifications "
                                        "ORDER BY received_at").fetchall()

            def escalated():
                rows = deliveries()
                return rows if len(rows) >= 2 else None

            rows = wait_until(escalated, "接收端收到首条和升级", 390)
            print("通知记录", rows, flush=True)
            assert len(rows) == 2 and all(row[2] == 1 for row in rows)
        with session(task) as client:
            listing = client.get(project + "/incidents").json()
            assert len(listing["items"]) == 1
            item = listing["items"][0]
            print("重新登录", item, flush=True)
            assert item["source"] == "external_http" and item["status"] == "investigating"
            url = project + "/incidents/" + item["incident_id"]
            def detail():
                return client.get(url).json()
            notices = wait_until(lambda: detail()["notifications"] if all(
                n["status"] == "delivered" for n in detail()["notifications"]) else None, "已查到送达")
            assert [n["change"] for n in notices] == ["opened", "escalated"]
            post(client, url + "/actions", {"action": "claim"})
            for _ in range(2):
                post(client, url + "/actions", {"action": "acknowledge", "notification_id": rows[0][0]})
            assert detail()["incident"]["status"] == "investigating"
            print("确认后", detail()["notifications"], flush=True)
            ssh(f"unlink {marker}")
            wait_until(lambda: detail()["incident"]["status"] == "observing", "开始观察")
            ssh(f"touch {marker}")
            wait_until(lambda: detail()["incident"]["status"] == "investigating", "复发后继续原故障")
            ssh(f"unlink {marker}")
            wait_until(lambda: detail()["incident"]["status"] == "resolved", "持续恢复", 390)
            result = detail()
            print("恢复", result["incident"], flush=True)
            for sample in reversed(result["samples"]):
                print("机外采样", sample["sequence"], sample["observed_at"], sample["result"]["status_code"], flush=True)
            assert not result["recovery"] and all(e["latest"]["result"]["passed"] for e in result["probes"])
            post(client, url + "/actions", {"action": "close"})
            assert detail()["incident"]["status"] == "closed"
            wait_until(lambda: len(detail()["notifications"]) == 4 and all(
                n["status"] == "delivered" for n in detail()["notifications"]), "恢复和关闭通知已送达", 100)
            print("故障通知", detail()["notifications"], flush=True)
    finally:
        ssh(f"if test -e {marker}; then unlink {marker}; fi")
    wait_for_desktop(task, binding, [item["incident_id"]])
