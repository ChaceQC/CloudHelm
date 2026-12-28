"""持续运维与隔离修复端到端验证：日常重启、真实本地 Webhook 通知复发与线上旧版本隔离修复回合并。"""

from __future__ import annotations

from contextlib import ExitStack
from datetime import UTC, datetime, timedelta
from importlib import import_module
import json, os, time
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import insert, select, update

from database.uow import UnitOfWork
from modules.tasks.guards import read_task
from modules.delivery.deployment_application import DeliveryApplication
from modules.orchestration.remote_application import RemoteApplication
from modules.identity.actors import AuthoritativeResource, actor_for_command
from modules.identity.authorization import authorize_current
from modules.integration.merge_tables import merge_queue as mq_table
from modules.maintenance.tables import environment_restarts
from modules.operations import notifications as ops_notifications
from modules.operations.backmerge import BackmergeSource, create_backmerge
from modules.operations.tables import incidents, probe_policies, probe_schedules
from modules.common.git_objects import managed_repository_slot
from packages.contracts.deployments.records import EnvironmentState
from packages.contracts.deployments.requests import CreateEnvironmentConfigRequest
from packages.contracts.maintenance.restart import RestartRequest
from packages.contracts.nodes.remote_channel import RemotePoll
from packages.contracts.operations.incidents import IncidentAction
from packages.contracts.operations.probes import ProbeSettings
from packages.contracts.projects.settings import DeliveryPolicy, ProjectAutomationSettings
from packages.contracts.releases.compose import ComposeEnvironmentConfig
from tests.fixtures.hub import isolated_hub, services
from tests.fixtures.workspace import engineering
from tests.integration.end_to_end_stack._local_webhook import LocalWebhookServer, alloc_free_port, scenario_envelope
from tests.integration.delivery import environment_deployment_lifecycle as env_suite
from tests.integration.operations import monitoring_and_remediation as ops_suite
from tests.integration.queries import _support as qsup

AUTH_MOD = import_module("services.hub-api.auth")
ENG_REG_MOD = import_module("modules.execution.engineering_registry")
MAIN_ONLY_FILE, MAIN_ONLY_MARKER = "main_only_feature_b.txt", "MAIN_ONLY_FEATURE_B"


def _make_api(hub, delivery_app, eng_worker=None) -> TestClient:
    if eng_worker is not None:
        eng_worker.registry.registration = SimpleNamespace(storage=eng_worker.registry.storage)
        hub.agents.engineering_registration = eng_worker.registry.registration
    app = qsup.build_queries_app(hub, delivery_app=delivery_app, sync_epoch="e2e-ops-remed")
    app.dependency_overrides[AUTH_MOD.normal_actor] = lambda: hub.actor
    app.dependency_overrides[AUTH_MOD.control_actor] = lambda: hub.actor
    return TestClient(app, headers={"X-CloudHelm-Api-Schema": qsup.API_SCHEMA})


def _setup_probe(fixture, hub, api, pid: str, bid: str, key: str, port: int, *, offset_seconds: int = 5):
    r = api.post(
        f"/api/projects/{pid}/environments/{bid}/probes",
        json=ProbeSettings(
            probe_key=key, source="external_http", service="api", port=8080, path="/health",
            external_url=f"http://127.0.0.1:{port}", interval_seconds=15, timeout_seconds=5,
            failure_threshold=2, recovery_seconds=30,
        ).model_dump(mode="json"),
        headers={"Idempotency-Key": f"ops-probe-{key}"},
    )
    assert r.status_code == 201, r.text
    t0 = ops_suite._db_now(hub.worker.normal) + timedelta(seconds=offset_seconds)
    with ops_suite._maint_uow(fixture) as uow:
        uow.connection.execute(update(probe_policies).where(probe_policies.c.policy_id == r.json()["policy_id"]).values(created_at=t0 - timedelta(seconds=1)))
        uow.connection.execute(update(probe_schedules).where(probe_schedules.c.policy_id == r.json()["policy_id"]).values(next_scheduled_at=t0))
    return t0


def _g_deploy_env(hub, api, remote, dapp, pid: str):
    env_g, target_g, tok_g = env_suite._create_target_and_env(hub, dapp, remote, pid, "ops-g")
    desc = {**env_suite.DESCRIPTOR_G4_MAINT, "migrations": {"service": "api", "database_service": "postgres", "command": ["alembic", "upgrade", "head"], "version_command": ["alembic", "current"]}}
    rel = env_suite._seed_release(hub, pid, env_suite._make_definition(env_suite.COMPOSE_G4_MAINT, desc, migrations={"migrations/versions/0001_init.py": env_suite.MIGRATION_0001}), tag="ops-g-v1")
    db_sec = api.post(f"/api/projects/{pid}/environments/{env_g}/secrets", json={"name": "DB_PASS", "kind": "env", "value": "ops-g-db-pass"}).json()["secret_ref"]
    dapp.command(
        hub.actor, pid,
        CreateEnvironmentConfigRequest(
            release_id=rel.release_id, expected_config_revision=0,
            configuration=ComposeEnvironmentConfig(config_revision_id="cfg-g1", parameters={"API_NAME": "ops-g"}, secret_refs={"DB_PASS": db_sec}),
            resources=env_suite.DEFAULT_QUOTA,
        ), idempotency_key="ops-g-cfg", target_id=env_g,
    )
    _, _, op_deploy = env_suite._plan_and_approve(hub, dapp, pid, env_g, rel.release_id, "cfg-g1", EnvironmentState(environment_revision=0), key_prefix="ops-g-dep")
    state_g, _ = env_suite._complete_deployment(remote, tok_g, target_g, remote.poll(SecretStr(tok_g), RemotePoll(executor_instance=target_g.executor_instance, generation=1)).deployment)
    return env_g, target_g, tok_g, rel, op_deploy, state_g


def _g_restart_without_incident(hub, api, remote, pid, env_g, target_g, tok_g, rel, state_g) -> str:
    ops_suite._set_preauth(hub, pid, env_g, expected_revision=0, source_id=rel.repository_id, actions=("restart",), key="ops-g-preauth")
    with hub.api.control.connect() as db:
        assert not db.scalars(select(incidents.c.incident_id).where(incidents.c.binding_id == env_g)).all()
    bad_init = api.post(f"/api/projects/{pid}/environments/{env_g}/restarts", json=RestartRequest(expected_environment_revision=state_g.environment_revision, services=("migrate_init",)).model_dump(mode="json"), headers={"Idempotency-Key": "ops-g-ri"})
    assert bad_init.status_code == 422 and bad_init.json()["code"] == "restart_service_invalid", bad_init.text
    rst_api = api.post(f"/api/projects/{pid}/environments/{env_g}/restarts", json=RestartRequest(expected_environment_revision=state_g.environment_revision, services=("api",), reason="无故障单日常重启常驻服务").model_dump(mode="json"), headers={"Idempotency-Key": "ops-g-ra"})
    assert rst_api.status_code == 201 and rst_api.json()["incident_id"] is None and rst_api.json()["status"] == "approved"
    polled = remote.poll(SecretStr(tok_g), RemotePoll(executor_instance=target_g.executor_instance, generation=1))
    assert polled.kind == "restart" and polled.restart.operation_id == rst_api.json()["operation_id"]
    ops_suite._execute_restart_via_remote(remote, tok_g, target_g, polled.restart, state_g, status="succeeded")
    rst_db = api.post(f"/api/projects/{pid}/environments/{env_g}/restarts", json=RestartRequest(expected_environment_revision=state_g.environment_revision, services=("postgres",)).model_dump(mode="json"), headers={"Idempotency-Key": "ops-g-rd"})
    assert rst_db.status_code == 201 and rst_db.json()["status"] == "pending"
    with UnitOfWork(hub.api.normal) as uow:
        uow.connection.execute(update(environment_restarts).where(environment_restarts.c.operation_id == rst_db.json()["operation_id"]).values(status="not_started"))
    return rst_api.json()["operation_id"]


def _g_open_ack_and_recover(hub, api, remote, pid, env_g, target_g, tok_g, state_g, wh: LocalWebhookServer, t0: datetime) -> str:
    for off in (0, 15):
        cur = t0 + timedelta(seconds=off)
        ops_suite._sync_obs_at(remote, tok_g, target_g, env_g, state_g, cur)
        ops_suite._run_external_step(hub, env_g, "g-api-http", cur, ops_suite._probe_fail(503))
    with hub.api.control.connect() as db:
        inc1_id = db.scalar(select(incidents.c.incident_id).where(incidents.c.binding_id == env_g))
    assert inc1_id and ops_notifications.dispatch_due(hub.worker.normal, now=t0 + timedelta(seconds=16)) >= 1
    wh_open = [r for r in wh.for_incident(inc1_id) if r["change"] == "opened"]
    assert len(wh_open) == 1 and wh_open[0]["signature_present"] and wh_open[0]["signature_valid"]
    n1 = api.get(f"/api/projects/{pid}/incidents/{inc1_id}").json()["notifications"][0]
    assert n1["status"] == "delivered" and n1["attempts_log"][-1]["external_ref"] == wh_open[0]["receipt_id"]
    ack = api.post(f"/api/projects/{pid}/incidents/{inc1_id}/actions", json=IncidentAction(action="acknowledge", notification_id=n1["notification_id"]).model_dump(mode="json"), headers={"Idempotency-Key": "ops-g-ack1"})
    assert ack.status_code == 200, ack.text
    d_ack = api.get(f"/api/projects/{pid}/incidents/{inc1_id}").json()["incident"]
    assert d_ack["acknowledged_at"] is not None and d_ack["status"] == "investigating"
    ops_notifications.dispatch_due(hub.worker.normal, now=t0 + timedelta(seconds=200))
    assert not any(n["change"] == "escalated" for n in api.get(f"/api/projects/{pid}/incidents/{inc1_id}").json()["notifications"])
    for idx, off in enumerate((30, 45, 60)):
        cur = t0 + timedelta(seconds=off)
        ops_suite._sync_obs_at(remote, tok_g, target_g, env_g, state_g, cur)
        ops_suite._run_external_step(hub, env_g, "g-api-http", cur, ops_suite._probe_ok())
        assert api.get(f"/api/projects/{pid}/incidents/{inc1_id}").json()["incident"]["status"] == ("resolved" if idx == 2 else "observing")
    assert ops_notifications.dispatch_due(hub.worker.normal, now=t0 + timedelta(seconds=61)) >= 1
    assert len([r for r in wh.for_incident(inc1_id) if r["change"] == "resolved" and r["signature_valid"]]) == 1
    return inc1_id


def _g_relapse_after_recovery(hub, remote, env_g, target_g, tok_g, state_g, wh: LocalWebhookServer, inc1_id: str, t0: datetime) -> str:
    for off in (75, 90):
        cur = t0 + timedelta(seconds=off)
        ops_suite._sync_obs_at(remote, tok_g, target_g, env_g, state_g, cur)
        ops_suite._run_external_step(hub, env_g, "g-api-http", cur, ops_suite._probe_fail(500))
    with hub.api.control.connect() as db:
        rows = db.execute(select(incidents).where(incidents.c.binding_id == env_g).order_by(incidents.c.opened_at.asc())).mappings().all()
    assert len(rows) == 2 and rows[1]["previous_id"] == inc1_id and rows[1]["acknowledged_at"] is None
    inc2_id = rows[1]["incident_id"]
    assert ops_notifications.dispatch_due(hub.worker.normal, now=t0 + timedelta(seconds=91)) >= 1
    assert len([r for r in wh.for_incident(inc2_id) if r["change"] == "opened" and r["signature_valid"]]) == 1
    return inc2_id


def run_monitoring_and_webhooks() -> dict:
    """无故障单重启、真实本地 HTTP Webhook 告警、确认停升级、恢复观察与复发新单。"""
    started_at, t0, pid, wh_secret = datetime.now(UTC).isoformat(), time.monotonic(), "e2e-ops-wh", "e2e-ops-local-webhook-hmac-key"
    with (
        TemporaryDirectory(prefix="e2e-ops-wh-") as tmp, isolated_hub(port=alloc_free_port()) as (fixture, sid),
        services(fixture, sid) as hub, LocalWebhookServer(secret=wh_secret) as wh, ExitStack() as stack,
    ):
        stack.enter_context(patch.dict(os.environ, {"CLOUDHELM_DELIVERY_SECRET_KEY_FILE": str(env_suite._create_delivery_secret_key_file(Path(tmp)))}))
        env_suite._create_project(hub, pid, "运维告警与恢复")
        dapp, remote = DeliveryApplication(hub.api.normal, hub.api.control, enqueue_deployment=env_suite._noop_enqueuer), RemoteApplication(hub.worker.normal, client=hub.client)
        api = _make_api(hub, dapp)
        stack.callback(api.close)
        env_g, target_g, tok_g, rel, op_deploy, state_g = _g_deploy_env(hub, api, remote, dapp, pid)
        ch_id = ops_suite._create_webhook_channel(api, pid, env_g, name="本机Webhook渠道", url=wh.url, secret=wh_secret, signing_mode="hmac_sha256")
        ops_suite._save_notification_policy(api, pid, env_g, channel_ids=(ch_id,), key="ops-g-npol", ack_seconds=120, retry_seconds=60, cooldown_seconds=0)
        op_restart = _g_restart_without_incident(hub, api, remote, pid, env_g, target_g, tok_g, rel, state_g)
        t_probe = _setup_probe(fixture, hub, api, pid, env_g, "g-api-http", alloc_free_port())
        inc1_id = _g_open_ack_and_recover(hub, api, remote, pid, env_g, target_g, tok_g, state_g, wh, t_probe)
        inc2_id = _g_relapse_after_recovery(hub, remote, env_g, target_g, tok_g, state_g, wh, inc1_id, t_probe)
        total_hits = len(wh.records)
    return scenario_envelope("monitoring_and_webhooks", "日常重启、本地 Webhook 通知与复发链", started_at, t0, [op_deploy, op_restart], {
        "restart_without_incident_ok": True, "init_and_db_excluded_from_auto_restart": True,
        "incident_1_id": inc1_id, "incident_2_id": inc2_id, "incident_2_previous_id": inc1_id,
        "webhook_deliveries_verified": total_hits, "webhook_hmac_verified": True,
    })


def _h_setup_env_with_main_ahead(fixture, hub, api, remote, dapp, pid: str):
    repo_dir = hub.directory / f"repo-{pid}"
    repo_dir.mkdir(parents=True, exist_ok=True)
    ops_suite._git_cmd(repo_dir, "init", "-b", "main")
    (repo_dir / "compose.yaml").write_text(ops_suite.COMPOSE_APP_WORKER, encoding="utf-8")
    (repo_dir / "cloudhelm.project.json").write_text(json.dumps(ops_suite.DESCRIPTOR_APP_WORKER) + "\n", encoding="utf-8")
    (repo_dir / "Dockerfile").write_text(ops_suite.SAMPLE_DOCKERFILE, encoding="utf-8")
    (repo_dir / "app.py").write_text('VERSION = "A"\n', encoding="utf-8")
    ops_suite._git_cmd(repo_dir, "add", ".")
    ops_suite._git_cmd(repo_dir, "commit", "-qm", "version A")
    commit_a = ops_suite._git_cmd(repo_dir, "rev-parse", "HEAD")
    imp_a = ops_suite._import_local_git_repo(hub, pid, repo_dir, key="hotfix-imp-a")
    repo_id = imp_a.source_record.source.source_id
    rel_a = env_suite._seed_release(hub, pid, ops_suite._make_definition(ops_suite.COMPOSE_APP_WORKER, ops_suite.DESCRIPTOR_APP_WORKER, app_py='VERSION = "A"\n'), tag="hotfix-vA", repository_id=repo_id, source_revision_id=imp_a.source_revision_id, source_commit=commit_a)
    (repo_dir / MAIN_ONLY_FILE).write_text(MAIN_ONLY_MARKER + "\n", encoding="utf-8")
    (repo_dir / "app.py").write_text(f'VERSION = "B"\nFEATURE = "{MAIN_ONLY_MARKER}"\n', encoding="utf-8")
    ops_suite._git_cmd(repo_dir, "add", ".")
    ops_suite._git_cmd(repo_dir, "commit", "-qm", "advance main to version B")
    commit_b = ops_suite._git_cmd(repo_dir, "rev-parse", "HEAD")
    ops_suite._fetch_local_git_repo(hub, pid, repo_id, repo_dir, key="hotfix-fetch-b")
    env_h, target_h, tok_h = env_suite._create_target_and_env(hub, dapp, remote, pid, "prod-h")
    _, op_a, state_a = ops_suite._deploy_release(api, remote, pid, env_h, target_h, tok_h, rel_a.release_id, key="hotfix-dep-a")
    t0 = _setup_probe(fixture, hub, api, pid, env_h, "h-api-http", alloc_free_port(), offset_seconds=-30)
    for off in (0, 15):
        cur = t0 + timedelta(seconds=off)
        ops_suite._sync_obs_at(remote, tok_h, target_h, env_h, state_a, cur)
        ops_suite._run_external_step(hub, env_h, "h-api-http", cur, ops_suite._probe_fail(500))
    with hub.api.control.connect() as db:
        inc_h = db.scalar(select(incidents.c.incident_id).where(incidents.c.binding_id == env_h))
    assert inc_h is not None
    return imp_a, commit_a, commit_b, env_h, target_h, tok_h, op_a, state_a, inc_h, t0


def _h_commit_and_deploy_hotfix(hub, api, remote, pid, imp_a, commit_a, commit_b, env_h, target_h, tok_h, state_a, inc_h):
    obs_rep = env_suite._send_observation(remote, tok_h, target_h, env_h, state_a)
    rep = api.post(f"/api/projects/{pid}/incidents/{inc_h}/repair", json={"observation_id": obs_rep.observation_id, "acceptance_criteria": "修复版本A接口异常", "target_services": ["api"]}, headers={"Idempotency-Key": "hotfix-rep"})
    assert rep.status_code == 201, rep.text
    rep_obj, branch = rep.json(), rep.json()["maintenance_branch"]
    assert rep_obj["source"]["source_commit"] == commit_a and rep_obj["source"]["source_commit"] != commit_b
    bare_dir = hub.directory / "git" / managed_repository_slot(imp_a.source_record.source)
    assert ops_suite._git_cmd(bare_dir, "rev-parse", branch) == commit_a
    assert MAIN_ONLY_FILE not in ops_suite._git_cmd(bare_dir, "ls-tree", "-r", "--name-only", branch).splitlines()
    wt = hub.directory / f"wt-{pid}"
    ops_suite._git_cmd(hub.directory, "clone", "--no-hardlinks", str(bare_dir), str(wt))
    ops_suite._git_cmd(wt, "checkout", "-B", "hotfix-a", "origin/" + branch.removeprefix("refs/heads/"))
    assert not (wt / MAIN_ONLY_FILE).exists()
    (wt / "app.py").write_text('VERSION = "A-hotfix"\n', encoding="utf-8")
    ops_suite._git_cmd(wt, "add", "app.py")
    ops_suite._git_cmd(wt, "commit", "-qm", "hotfix version A")
    fix_commit = ops_suite._git_cmd(wt, "rev-parse", "HEAD")
    assert ops_suite._git_cmd(wt, "rev-parse", "HEAD^") == commit_a
    ops_suite._git_cmd(wt, "push", "origin", f"HEAD:{branch}")
    for entry in (bare_dir, *bare_dir.rglob("*")):
        mode = entry.stat(follow_symlinks=False).st_mode
        if mode & 0o022:
            os.chmod(entry, mode & ~0o022)
    assert MAIN_ONLY_MARKER not in ops_suite._git_cmd(bare_dir, "show", f"{branch}:app.py")
    rel_fix = env_suite._seed_release(hub, pid, ops_suite._make_definition(ops_suite.COMPOSE_APP_WORKER, ops_suite.DESCRIPTOR_APP_WORKER, app_py='VERSION = "A-hotfix"\n'), tag="hotfix-fix", repository_id=imp_a.source_record.source.source_id, source_commit=fix_commit)
    _, op_fix, state_fix = ops_suite._deploy_release(api, remote, pid, env_h, target_h, tok_h, rel_fix.release_id, key="hotfix-dep-fix")
    assert api.get(f"/api/projects/{pid}/incidents/{inc_h}").json()["incident"]["status"] in {"investigating", "observing"}
    return rep_obj, bare_dir, branch, fix_commit, op_fix, state_fix


def _h_backmerge_and_close(fixture, hub, api, remote, pid, imp_a, rep_obj, bare_dir, branch, fix_commit, commit_b, env_h, target_h, tok_h, state_fix, inc_h) -> str:
    entry_id = "mq-" + uuid4().hex
    with UnitOfWork(hub.api.normal) as uow:
        db = uow.connection
        t_row = read_task(db, rep_obj["task_id"], for_update=True)
        rec_actor = actor_for_command(uow, rep_obj["command_id"])
        auth_dec = authorize_current(uow, rec_actor, AuthoritativeResource(pid, "project", pid), "task.command")
        src = imp_a.source_record.source.model_copy(update={"target_branch": branch})
        db.execute(insert(mq_table).values(entry_id=entry_id, project_id=pid, task_id=rep_obj["task_id"], source_id=src.source_id, target_branch=branch, state="merged", record_json={"entry_id": entry_id, "task_id": rep_obj["task_id"], "state": "merged", "source": src.model_dump(mode="json")}))
        create_backmerge(uow, rec_actor, auth_dec, t_row, SimpleNamespace(entry_id=entry_id, project_id=pid, task_id=rep_obj["task_id"], version=1, source=src), BackmergeSource(incident_id=inc_h, integrated_commit=fix_commit, main_branch="refs/heads/main", main_commit=commit_b))
    prog = api.get(f"/api/projects/{pid}/incidents/{inc_h}/repair-progress").json()["items"][0]
    bm_id = prog["backmerge_task_id"]
    assert bm_id and bm_id != rep_obj["task_id"] and prog["integrated_commit"] == fix_commit
    assert any(r["kind"] == "backmerge" and r["target_id"] == bm_id for r in api.get(f"/api/projects/{pid}/incidents/{inc_h}/responses").json()["items"])
    assert ops_suite._git_cmd(bare_dir, "rev-parse", branch) == fix_commit and ops_suite._git_cmd(bare_dir, "rev-parse", "refs/heads/main") == commit_b
    t_rec = ops_suite._db_now(hub.worker.normal) + timedelta(seconds=5)
    with ops_suite._maint_uow(fixture) as uow:
        uow.connection.execute(update(probe_schedules).where(probe_schedules.c.binding_id == env_h).values(next_scheduled_at=t_rec))
    for idx, off in enumerate((0, 15, 30)):
        cur = t_rec + timedelta(seconds=off)
        ops_suite._sync_obs_at(remote, tok_h, target_h, env_h, state_fix, cur)
        ops_suite._run_external_step(hub, env_h, "h-api-http", cur, ops_suite._probe_ok())
        inc_now = api.get(f"/api/projects/{pid}/incidents/{inc_h}").json()["incident"]
        assert inc_now["status"] == ("closed" if idx == 2 else "observing"), (idx, inc_now["status"])
    assert inc_now["resolved_at"] is not None and inc_now["closed_at"] is not None
    return bm_id


def run_live_hotfix_and_backmerge() -> dict:
    """主线已推进到 B 时线上旧版本 A 故障修复、独立回合并与恢复窗关单。"""
    started_at, t0, pid = datetime.now(UTC).isoformat(), time.monotonic(), "e2e-live-hotfix"
    with (
        TemporaryDirectory(prefix="e2e-live-hotfix-") as tmp, isolated_hub(port=alloc_free_port()) as (fixture, sid),
        services(fixture, sid) as hub, ops_suite._offline_delivery_patches(), engineering(hub) as eng_worker, ExitStack() as stack,
    ):
        stack.enter_context(patch.dict(os.environ, {"CLOUDHELM_DELIVERY_SECRET_KEY_FILE": str(env_suite._create_delivery_secret_key_file(Path(tmp)))}))
        stack.enter_context(patch.object(ENG_REG_MOD, "EngineeringRegistry", return_value=eng_worker.registry))
        env_suite._create_project(hub, pid, "旧版隔离修复与回合并", automation=ProjectAutomationSettings(delivery_policy=DeliveryPolicy(auto_close_resolved_incidents=True)))
        dapp, remote = DeliveryApplication(hub.api.normal, hub.api.control, enqueue_deployment=env_suite._noop_enqueuer), RemoteApplication(hub.worker.normal, client=hub.client)
        api = _make_api(hub, dapp, eng_worker)
        stack.callback(api.close)
        imp_a, commit_a, commit_b, env_h, target_h, tok_h, op_a, state_a, inc_h, _ = _h_setup_env_with_main_ahead(fixture, hub, api, remote, dapp, pid)
        rep_obj, bare_dir, branch, fix_commit, op_fix, state_fix = _h_commit_and_deploy_hotfix(hub, api, remote, pid, imp_a, commit_a, commit_b, env_h, target_h, tok_h, state_a, inc_h)
        bm_id = _h_backmerge_and_close(fixture, hub, api, remote, pid, imp_a, rep_obj, bare_dir, branch, fix_commit, commit_b, env_h, target_h, tok_h, state_fix, inc_h)
    return scenario_envelope("live_hotfix_and_backmerge", "旧版本隔离修复、独立回合并与恢复关闭", started_at, t0, [op_a, op_fix], {
        "incident_id": inc_h, "live_commit_a": commit_a, "main_commit_b": commit_b, "fix_commit": fix_commit,
        "repair_task_id": rep_obj["task_id"], "backmerge_task_id": bm_id,
        "excluded_main_only_feature": True, "kept_open_before_recovery_window": True, "final_incident_status": "closed",
    })


if __name__ == "__main__":
    print(json.dumps({"monitoring_and_webhooks": run_monitoring_and_webhooks(), "live_hotfix_and_backmerge": run_live_hotfix_and_backmerge()}, ensure_ascii=False, indent=2))
