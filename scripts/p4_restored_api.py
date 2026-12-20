"""从已授权的还原库启动 Hub API，用新旧会话查询同一任务。"""

from pathlib import Path
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory

import httpx
from sqlalchemy import Engine

from modules.identity.bootstrap import IdentityMaintenance
from packages.contracts.p0.task_control_contracts import TaskState
from packages.contracts.p1.sync import SyncBatch, SyncSnapshot
from packages.contracts.p1.task_results import TaskView
from scripts.p4_permits_fixture import new_session
from scripts.stack_runtime_io import wait_http_health


def check_stream(client, old, task):
    project = f"/api/projects/{old.project.project_id}"
    query = {"stream_id": old.stream_id, "after": old.cursor,
             "permission_revision": old.project.permission_revision}
    denied = client.get(project + "/events", params=query)
    assert denied.status_code == 409 and denied.json()["code"] == "snapshot_required"
    current = SyncSnapshot.model_validate_json(client.get(project + "/snapshot").content)
    assert current.stream_id.split(".")[0] != old.stream_id.split(".")[0]
    assert current.tasks == (task,)
    query.update(stream_id=current.stream_id, after=current.cursor)
    with client.stream("GET", project + "/events", params=query) as response:
        assert response.status_code == 200
        line = next(line for line in response.iter_lines() if line.startswith("data: "))
        batch = SyncBatch.model_validate_json(line[6:])
        assert batch.stream_id == current.stream_id
        events = [e for e in batch.events if e.event_type == "task.initial_work_item_ready"]
        assert len(events) == int(task.work_items[0].state == "ready")
    print("旧事件流被拒，已核对项目快照与新事件流", current.stream_id, task.version, flush=True)


def check_restored_api(env: dict[str, str], task_id: str, expected_state: TaskState,
                       admin: Engine, old_session: Path, snapshot: SyncSnapshot) -> TaskView:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    command = [sys.executable, "-B", "-m", "services.hub-api", "--dev-loopback-port", str(port)]
    with subprocess.Popen(command, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as process:
        try:
            if not wait_http_health(url + "/health/live", timeout=60):
                raise RuntimeError("还原库上的 Hub API 未能按时启动")
            with (httpx.Client(base_url=url, trust_env=False) as client,
                  TemporaryDirectory(dir=old_session.parent) as folder):
                client.headers["Authorization"] = "Bearer " + old_session.read_text(encoding="utf-8").strip()
                denied = client.get(f"/api/tasks/{task_id}")
                assert denied.status_code == 401, denied.status_code
                assert denied.json()["code"] == "authentication_failed"
                current = Path(folder) / "owner-session"
                new_session(IdentityMaintenance(admin), current)
                client.headers["Authorization"] = "Bearer " + current.read_text(encoding="utf-8").strip()
                response = client.get(f"/api/tasks/{task_id}")
                assert response.status_code == 200, response.status_code
                task = TaskView.model_validate_json(response.content)
                assert task.task_id == task_id and task.state == expected_state, (task.task_id, task.state)
                check_stream(client, snapshot, task)
                print("Hub API", process.pid, "已核对旧会话和新会话", flush=True)
                return task
        finally:
            process.terminate()
            try:
                process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                process.kill()
                raise
