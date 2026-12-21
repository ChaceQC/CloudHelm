"""在新环境部署第三版便签，对照节点、外部入口与 Hub 的结果。"""

from contextlib import ExitStack, contextmanager
from datetime import UTC, datetime, timedelta
from importlib import import_module
import json
import os
from secrets import token_urlsafe
import subprocess
import time
from types import SimpleNamespace
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import select

from database.uow import UnitOfWork
from modules.identity.authentication import TOKEN_PREFIX, _token_digest
from modules.identity.bootstrap import IdentityMaintenance, _insert_session
from modules.identity.tables import audit_records
from packages.contracts.p1.identity_requests import CreateUserRequest
from scripts.p4_integrated import approve_observed
from scripts.p4_node_hub import installation, wait_deployment, wait_observation
from scripts.p4_node_ssh import ssh, ssh_args, tunnel


@contextmanager
def read_proxy(node, note_id):
    unit = node.unit + "-read"
    python = node.tools + "/runtime/bin/python3.12"
    ssh(f"systemd-run --collect --unit={unit} --working-directory={node.root} "
        f"-p UMask=0077 {python} -X utf8 -B -m scripts.p5_read_proxy --note-id {note_id}")
    try:
        # 与 Agent 的管理通道分开，关闭其中一条不会停止另一条。
        args = [*ssh_args(), "-oExitOnForwardFailure=yes", "-L", "127.0.0.1:58092:127.0.0.1:58091",
                "--", os.environ["P4_SFTP_TARGET"], "echo ready; cat >/dev/null"]
        with subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as link:
            assert link.stdout.readline().strip() == b"ready"
            assert ssh(f"systemctl is-active {unit}") == "active"
            yield
    finally:
        ssh(f"if systemctl is-active -q {unit}; then systemctl stop {unit}; fi")


def external_checks(note_id, expected, *, check_access=False):
    # Win32 OpenSSH 的本地转发只监听 Windows 回环地址，客户端需运行在同一端。
    curl = "curl.exe" if os.environ.get("P4_SFTP_CLIENT") == "windows" else "curl"
    path = f"/api/notes/{note_id}"
    requests = [("GET", "/", 200), ("GET", "/health", 200), ("GET", "/ready", 200), ("GET", path, expected)]
    if check_access:
        requests.extend([("POST", path, 405), ("GET", "/api/notes", 404),
                         ("GET", path + "?q=test", 404), ("GET", f"/api/notes/{note_id + 1}", 404)])
    results = {}
    for method, target, status in requests:
        data = subprocess.check_output([curl, "-q", "--noproxy", "*", "-sS", "--max-time", "6", "-X", method,
            "--write-out", "%{http_code}", "http://127.0.0.1:58092" + target])
        actual, body = int(data[-3:]), data[:-3]
        results[f"{method} {target}"] = actual
        assert actual == status, "external_status_mismatch"
        if actual != 200:
            continue
        if target == "/":
            assert "<title>我的便签</title>" in body.decode("utf-8")
        elif target == path:
            assert json.loads(body)["id"] == note_id
        else:
            assert json.loads(body) == {"status": "ok" if target == "/health" else "ready"}
    print("机外", datetime.now(UTC), results, flush=True)


def check_access(task, delivery, binding):
    engine = task.maintenance_engine
    IdentityMaintenance(engine).create_user(CreateUserRequest(user_id="outsider", display_name="项目外用户"))
    app = FastAPI()
    app.include_router(import_module("services.hub-api.routes_delivery").router)
    import_module("services.hub-api.errors").install_error_handlers(app)
    app.state.runtime = SimpleNamespace(pools=task.pools, delivery=delivery)
    path = f"/api/projects/{binding.project_id}/environments"
    # 复用本轮 Hub 的连接池，避免再次启动应用。
    with TestClient(app) as client:
        for user, expected in (("owner", 200), ("outsider", 403)):
            token = SecretStr(TOKEN_PREFIX + token_urlsafe(32))
            with UnitOfWork(engine) as uow:
                _insert_session(uow, user, uuid4().hex, _token_digest(token), 300)
            for url in (path, path + "/" + binding.binding_id):
                response = client.get(url, headers={"Authorization": "Bearer " + token.get_secret_value()})
                assert response.status_code == expected, "environment_access_mismatch"
                data = response.json()
                if expected == 403:
                    assert data == {"code": "permission_denied"}
                    continue
                view = data["items"][0] if url == path else data
                assert view["object_id"] == binding.binding_id and view["reported_recently"]
                assert view["probe_coverage"] == dict(containers="current", internal_http="missing", external_http="missing")
    with engine.connect() as db:
        audit = audit_records.c
        denials = db.execute(select(audit.action, audit.reason_code).where(
            audit.subject_id == "outsider", audit.outcome == "denied")).all()
        assert denials == [("resource.read", "permission_denied")] * 2
    print("环境列表和详情：负责人 200，项目外用户 403，两条拒绝审计均已核对", flush=True)


def exercise_notes(root, address, task, delivery, release, tools, archives):
    actor, project = task.actor, task.project_id
    with (installation(root, address, actor, delivery, task.maintenance_engine, release,
                       tools=tools, artifacts=archives) as installed, ExitStack() as resources):
        node, binding, config, _ = installed
        before = delivery.query(actor, project, "environment", binding.binding_id)
        assert not before.reported_recently and before.probe_coverage.containers == "missing"
        with tunnel(address[0], node.port):
            wait_observation(delivery, actor, binding)
            operation = approve_observed(delivery, actor, binding, config, release.release_id)
            deployment = wait_deployment(delivery, actor, binding, operation)
            initial = node.run("p5-seed")
            assert initial["operation_id"] == operation and initial["release_id"] == release.release_id
            note_id = int(initial["note_id"])
            assert note_id > 0
            print("回环转发", ssh("ss -H -lntp 'sport = :58080'"), flush=True)
            wait_observation(delivery, actor, binding)
            check_access(task, delivery, binding)
            external = os.environ.get("P5_EXTERNAL") == "1"
            if external:
                resources.enter_context(read_proxy(node, note_id))
                external_checks(note_id, 200, check_access=True)
                if os.environ.get("P5_INCIDENTS") == "1":
                    from scripts.p5_incident_drill import exercise_incidents

                    exercise_incidents(root, task, node, binding, note_id, resources)
                marker = node.root + "/p5-fail-note"
                ssh(f"touch {marker}")
                try:
                    external_checks(note_id, 503)
                    previous = delivery.query(actor, project, "environment", binding.binding_id).observation
                    current = node.run(f"p5-check --note-id {note_id}")
                    assert current["services"] == initial["services"]
                    wait_observation(delivery, actor, binding, after=previous.observation_id)
                    live = delivery.query(actor, project, "environment", binding.binding_id)
                    assert live.reported_recently and live.observation.state.release_id == release.release_id
                    external_checks(note_id, 503)
                finally:
                    ssh(f"unlink {marker}")
                external_checks(note_id, 200)
            else:
                print("机外入口未配置", flush=True)

        # 保留 Agent 和业务入口，只停管理通道。按数据库内最后一条观测的实际时刻等到过期。
        last = delivery.query(actor, project, "environment", binding.binding_id).observation
        expiry = last.observed_at + timedelta(seconds=61)
        print("暂停管理通道，预计复查时间", expiry, flush=True)
        time.sleep(max(0, (expiry - datetime.now(UTC)).total_seconds()))
        stale = delivery.query(actor, project, "environment", binding.binding_id)
        assert not stale.reported_recently and stale.probe_coverage.containers == "stale"
        assert stale.observation == last and last.state.release_id == release.release_id
        if external:
            external_checks(note_id, 200)
        history = delivery.deployment_by_operation(actor, project, operation)
        assert history.status == "succeeded" and history.step_progress == deployment.step_progress
        print("管理通道断开，最后上报已过期", last.observed_at, datetime.now(UTC), "原部署结果不变", flush=True)
        with tunnel(address[0], node.port):
            wait_observation(delivery, actor, binding, after=last.observation_id)
            print("管理通道已恢复，收到新上报", flush=True)

    # Docker 删除本轮容器后，systemd 仍可能保留空的父资源组。
    unit = f"p4{binding.installation_id}.slice"
    ssh(f"if systemctl is-active -q {unit}; then "
        f"grep -qx 'populated 0' /sys/fs/cgroup/{unit}/cgroup.events && systemctl stop {unit}; fi")
