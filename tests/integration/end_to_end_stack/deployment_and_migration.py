"""部署中断与迁移核对端到端验证：部署断线清理、镜像失败返工、混合版本与数据库迁移中断核对。"""

from __future__ import annotations

from contextlib import ExitStack, closing, contextmanager
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import import_module
import json, os, sqlite3, threading, time
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import select, update

from database.uow import UnitOfWork
from modules.delivery.cancel_application import cancel_deployment, stop_receipt
from modules.delivery.deployment_application import DeliveryApplication
from modules.delivery.deployment_tables import deployment_closeouts, environment_bindings
from modules.orchestration.remote_application import RemoteApplication
from modules.orchestration.remote_http import create_app as create_remote_http_app
from modules.delivery.remote_store import step_results
from modules.maintenance.tables import environment_restarts
from modules.operations.drift import latest_drift
from modules.sync.events import append_event
from modules.sync.tables import event_log
from packages.contracts.common.primitives import delivery_digest
from packages.contracts.deployments.cancellation import CancelDeploymentRequest, RemoteStopReceipt
from packages.contracts.deployments.closeout import RemoteCloseoutReceipt
from packages.contracts.deployments.records import EnvironmentState
from packages.contracts.deployments.requests import CloseDeploymentRequest, CreateDeploymentReworkRequest, CreateEnvironmentConfigRequest
from packages.contracts.execution.resources import ResourceVector
from packages.contracts.maintenance.restart import RestartRequest
from packages.contracts.nodes.remote_channel import RemoteOperationStatus, RemoteOperationStatusRequest, RemotePoll, RemoteStepResult
from packages.contracts.releases.compose import ComposeEnvironmentConfig
from packages.contracts.releases.registry import RegistryImageSource
from tests.fixtures.hub import isolated_hub, services
from tests.fixtures.workspace import engineering
from tests.integration.end_to_end_stack._local_webhook import alloc_free_port, scenario_envelope
from tests.integration.delivery import environment_deployment_lifecycle as env_suite
from tests.integration.operations import monitoring_and_remediation as ops_suite
from tests.integration.queries import _support as qsup

AUTH_MOD, ENG_REG_MOD = import_module("services.hub-api.auth"), import_module("modules.execution.engineering_registry")
REMOTE_ARCHIVES, REMOTE_BACKEND = import_module("services.remote-agent.archives"), import_module("services.remote-agent.backend")
REMOTE_CONTAINERS, REMOTE_LEDGER = import_module("services.remote-agent.containers"), import_module("services.remote-agent.ledger")
REMOTE_MIGRATION, REMOTE_RUNTIME = import_module("services.remote-agent.migration"), import_module("services.remote-agent.runtime")


@contextmanager
def _faulty_registry_server():
    """本地 HTTP 假仓库：返回摘要不符的损坏清单以真实触发 artifact_prepare 失败。"""
    port = alloc_free_port()

    class _H(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            body = b'{"corrupted":"manifest-digest-mismatch"}'
            self.send_response(200); self.send_header("Content-Type", "application/vnd.oci.image.manifest.v1+json")
            self.send_header("Content-Length", str(len(body))); self.send_header("Connection", "close"); self.end_headers(); self.wfile.write(body)
        def log_message(self, *_a) -> None: return

    srv = ThreadingHTTPServer(("127.0.0.1", port), _H)
    th = threading.Thread(target=srv.serve_forever, args=(0.05,), daemon=True); th.start()
    try: yield f"127.0.0.1:{port}"
    finally: srv.shutdown(); th.join(timeout=5.0); srv.server_close()


def _make_api_clients(hub, dapp, remote, eng_worker):
    eng_worker.registry.registration = SimpleNamespace(storage=eng_worker.registry.storage)
    hub.agents.engineering_registration = eng_worker.registry.registration
    app = qsup.build_queries_app(hub, delivery_app=dapp, sync_epoch="e2e-deploy-mig")
    app.dependency_overrides[AUTH_MOD.normal_actor] = lambda: hub.actor
    app.dependency_overrides[AUTH_MOD.control_actor] = lambda: hub.actor
    return TestClient(app, headers={"X-CloudHelm-Api-Schema": qsup.API_SCHEMA}), TestClient(create_remote_http_app(remote))


def _poll_dep(remote, token, target): return remote.poll(SecretStr(token), RemotePoll(executor_instance=target.executor_instance, generation=1)).deployment

def _accept_and_intent(ledger, op_id: str, step_id: str, input_digest: str, grant) -> None:
    ledger.accept(op_id, step_id, SimpleNamespace(grant=grant, model_dump_json=grant.model_dump_json))
    ledger.intent(op_id, step_id, input_digest, grant.grant_id)

def _step_res(dep, step, grant_id, target, state, *, status="succeeded", reason=None, ev=None):
    return RemoteStepResult(operation_id=dep.operation_id, plan_digest=dep.plan_digest, step_id=step.step_id, input_digest=step.input_digest, grant_id=grant_id, executor_instance=target.executor_instance, generation=target.generation, status=status, reason_code=reason, state=state, evidence_digest=delivery_digest(ev or {"op": dep.operation_id, "step": step.step_id}), observed_at=datetime.now(UTC))

def _save_cfg(hub, dapp, pid: str, bid: str, rel_id: str, cfg_id: str, rev: int, key: str, **cfg_kw) -> None:
    res = dapp.command(hub.actor, pid, CreateEnvironmentConfigRequest(release_id=rel_id, expected_config_revision=rev, configuration=ComposeEnvironmentConfig(config_revision_id=cfg_id, **cfg_kw), resources=env_suite.DEFAULT_QUOTA), idempotency_key=key, target_id=bid)
    assert res.status_code == 201, res.body

def _clear_restart(hub, op_id: str) -> None:
    with UnitOfWork(hub.api.normal) as uow:
        uow.connection.execute(update(environment_restarts).where(environment_restarts.c.operation_id == op_id).values(status="not_started"))


def _seed_git_release(hub, pid: str, tag: str, *, registry_host: str | None = None):
    rdir = hub.directory / f"repo-{pid}-{tag}"; rdir.mkdir(parents=True, exist_ok=True)
    ops_suite._git_cmd(rdir, "init", "-b", "main")
    (rdir / "compose.yaml").write_text(ops_suite.COMPOSE_APP_WORKER, encoding="utf-8")
    (rdir / "cloudhelm.project.json").write_text(json.dumps(ops_suite.DESCRIPTOR_APP_WORKER) + "\n", encoding="utf-8")
    (rdir / "Dockerfile").write_text(ops_suite.SAMPLE_DOCKERFILE, encoding="utf-8")
    (rdir / "app.py").write_text(f'TAG = "{tag}"\n', encoding="utf-8")
    ops_suite._git_cmd(rdir, "add", "."); ops_suite._git_cmd(rdir, "commit", "-qm", f"seed {tag}")
    commit = ops_suite._git_cmd(rdir, "rev-parse", "HEAD")
    imp = ops_suite._import_local_git_repo(hub, pid, rdir, key=f"imp-{pid}-{tag}")
    defn = ops_suite._make_definition(ops_suite.COMPOSE_APP_WORKER, ops_suite.DESCRIPTOR_APP_WORKER, app_py=f'TAG = "{tag}"\n')
    return env_suite._seed_release(hub, pid, defn, tag=tag, repository_id=imp.source_record.source.source_id, source_revision_id=imp.source_revision_id, source_commit=commit, registry_host=registry_host)


def _closeout_before_runtime(api, remote, token, target, pid, bid, plan_id, plan_digest, op_id, *, state, grant_id, started, digests, key) -> EnvironmentState:
    c = api.post(f"/api/projects/{pid}/deployment-operations/{op_id}/cancel", json=CancelDeploymentRequest(plan_digest=plan_digest, expected_control_revision=state.environment_revision + 1).model_dump(mode="json"), headers={"Idempotency-Key": f"{key}-c"})
    assert c.status_code == 202, c.text
    remote.stop(SecretStr(token), RemoteStopReceipt(operation_id=op_id, plan_digest=plan_digest, control_revision=state.environment_revision + 2, executor_instance=target.executor_instance, generation=target.generation, closed_grant_ids=(grant_id,) if not started else (), result_digests=digests, state=state, observed_at=datetime.now(UTC)))
    fence = {"operation_id": op_id, "plan_digest": plan_digest, "binding_id": bid, "target_id": target.target_id, "installation_id": target.installation_id, "executor_instance": target.executor_instance, "generation": target.generation}
    rcpt = RemoteCloseoutReceipt(scope="upgrade_before_runtime", environment_revision=state.environment_revision + 1, fence_digest=delivery_digest(fence), ledger_facts_digest=delivery_digest({"op": op_id, "s": list(started)}), physical_evidence_digest=delivery_digest({"op": op_id, "r": 1}), retained_state_digest=delivery_digest(state), stopped_before_migration=True, closed_grant_ids=(grant_id,), started_step_ids=started, retained_resources=ResourceVector(disk_bytes=env_suite.DEFAULT_QUOTA.disk_bytes), processes_stopped=False, runtime_objects_absent=False, observed_at=datetime.now(UTC), **fence)
    remote.closeout(SecretStr(token), rcpt)
    assert api.post(f"/api/projects/{pid}/deployment-plans/{plan_id}/closeout", json=CloseDeploymentRequest(plan_digest=plan_digest, receipt_digest=delivery_digest(rcpt)).model_dump(mode="json"), headers={"Idempotency-Key": f"{key}-cl"}).status_code == 200
    nxt = state.model_copy(update={"environment_revision": state.environment_revision + 1})
    env_suite._send_observation(remote, token, target, bid, nxt)
    return nxt


def _e_unissued_cancel_and_redeploy(hub, api, remote, remote_api, dapp, ledger, pid, bid, target, token, rel):
    _, plan1_digest, op1 = env_suite._plan_and_approve(hub, dapp, pid, bid, rel.release_id, "cfg-e1", EnvironmentState(environment_revision=0), key_prefix="dep-e1")
    dep1 = _poll_dep(remote, token, target)
    ledger.receive(dep1)
    assert [r["id"] for r in ledger.active_operations()] == [op1]
    assert cancel_deployment(hub.api.control, hub.actor, pid, op1, CancelDeploymentRequest(plan_digest=plan1_digest, expected_control_revision=1), idempotency_key="dep-e1-c").status == "stopped"
    assert api.get(f"/api/projects/{pid}/operations/{op1}").json()["summary"]["operation_id"] == op1
    st_r = remote_api.post(f"/remote/v1/operations/{op1}/status", json=RemoteOperationStatusRequest(executor_instance=target.executor_instance, generation=1, plan_digest=plan1_digest).model_dump(mode="json"), headers={"Authorization": f"Bearer {token}"})
    st_obj = RemoteOperationStatus.model_validate(st_r.json())
    assert st_obj.can_discard_unissued and not st_obj.ever_issued_permit and ledger.discard_unissued(dep1) and not ledger.active_operations()
    _, _, op1_ok = env_suite._plan_and_approve(hub, dapp, pid, bid, rel.release_id, "cfg-e1", EnvironmentState(environment_revision=0), key_prefix="dep-e1-ok")
    st_live, _ = env_suite._complete_deployment(remote, token, target, _poll_dep(remote, token, target))
    return [op1, op1_ok], st_live


def _e_artifact_fail_and_rework(hub, api, remote, remote_api, dapp, ledger, pid, bid, target, token, rel_reg, st_live, node_root, reg_host):
    sources = tuple(RegistryImageSource(role=a.role, registry_host=reg_host, repository=f"acme/{a.role}", manifest_digest=a.manifest_digest, config_digest=a.config_digest, platform="linux/amd64", max_bytes=16 * 1024 * 1024) for a in rel_reg.artifacts)
    plan_id, p_digest, op_id = env_suite._plan_and_approve(hub, dapp, pid, bid, rel_reg.release_id, "cfg-e1", st_live, key_prefix="dep-e2", registry_sources=sources)
    dep = _poll_dep(remote, token, target); ledger.receive(dep)
    pm = env_suite._issue_step_permit(remote, token, target, dep, "artifact_prepare", st_live, [])
    step0 = dep.plan.steps[0]; _accept_and_intent(ledger, op_id, "artifact_prepare", step0.input_digest, pm.grant)
    res_obj = SimpleNamespace(mount=node_root.resolve(), parent="", verify=lambda r: {"available_bytes": r.disk_bytes}, authorize_network=lambda *_: None)
    backend = REMOTE_BACKEND.Backend(ledger, SimpleNamespace(api=lambda *_, **__: []), res_obj, env_suite._RemoteHttpChannelAdapter(remote_api, token))
    (backend.directory / op_id).mkdir(mode=0o700, exist_ok=True)
    in_proc = lambda ch, dk, d, dr, *, resources, work_deadline, previous_completion, registry_credentials=None: REMOTE_ARCHIVES.prepare(ch, dk, d, dr, check_resources=lambda: resources.verify(d.plan.configuration.resources), work_deadline=work_deadline, previous_completion=previous_completion, registry_credentials=registry_credentials)
    with patch.object(REMOTE_ARCHIVES, "prepare_bounded", side_effect=in_proc), patch.object(backend, "observe", return_value=st_live):
        outcome = backend.execute(dep, step0, st_live.environment_revision + 1, grant_id=pm.grant.grant_id)
    assert outcome["status"] == "failed_known" and outcome["reason_code"] == "remote_archive_content_mismatch"
    sres = _step_res(dep, step0, pm.grant.grant_id, target, st_live, status="failed_known", reason=outcome["reason_code"], ev=outcome)
    ledger.finish(sres); remote.report(SecretStr(token), sres)
    assert api.get(f"/api/projects/{pid}/operations/{op_id}").json()["summary"]["operation_id"] == op_id and ledger.results(op_id)[0]["operation_id"] == op_id
    rw = api.post(f"/api/projects/{pid}/deployment-plans/{plan_id}/rework", json=CreateDeploymentReworkRequest(reason="拉取损坏镜像触发制品分流核对").model_dump(mode="json"), headers={"Idempotency-Key": "dep-e2-rw"}).json()
    assert rw["approval_operation_id"] == op_id and rw["failed_step"] == "artifact_prepare" and rw["category"] == "node_or_capacity" and rw["task_id"] is None
    st_after = _closeout_before_runtime(api, remote, token, target, pid, bid, plan_id, p_digest, op_id, state=st_live, grant_id=pm.grant.grant_id, started=("artifact_prepare",), digests={"artifact_prepare": delivery_digest(sres)}, key="dep-e2")
    with hub.api.control.connect() as db:
        assert stop_receipt(db, op_id) is not None and db.scalar(select(deployment_closeouts.c.operation_id).where(deployment_closeouts.c.operation_id == op_id)) == op_id
    _, _, op_fixed = env_suite._plan_and_approve(hub, dapp, pid, bid, rel_reg.release_id, "cfg-e1", st_after, key_prefix="dep-e2-fix")
    st_ok, _ = env_suite._complete_deployment(remote, token, target, _poll_dep(remote, token, target))
    return [op_id, op_fixed], st_ok, rw


def _e_code_rework(hub, api, remote, dapp, pid, bid, target, token, rel, st_live):
    plan_id, _, op_id = env_suite._plan_and_approve(hub, dapp, pid, bid, rel.release_id, "cfg-e1", st_live, key_prefix="dep-e3")
    dep, preds, cur = _poll_dep(remote, token, target), [], st_live
    for st in dep.plan.steps:
        pm = env_suite._issue_step_permit(remote, token, target, dep, st.step_id, cur, preds)
        if st.step_id == "service_update":
            cur = env_suite._build_post_deploy_state(dep, environment_revision=st_live.environment_revision + 1)
        fail = st.step_id == "health_verify"
        res = _step_res(dep, st, pm.grant.grant_id, target, cur, status="failed_known" if fail else "succeeded", reason="remote_health_failed" if fail else None)
        remote.report(SecretStr(token), res); preds.append(res)
    rw = api.post(f"/api/projects/{pid}/deployment-plans/{plan_id}/rework", json=CreateDeploymentReworkRequest(reason="应用健康检查失败需代码返工").model_dump(mode="json"), headers={"Idempotency-Key": "dep-e3-rw"}).json()
    assert rw["approval_operation_id"] == op_id and rw["failed_step"] == "health_verify" and rw["category"] == "repository_code" and rw["task_id"] is not None
    return op_id, rw


def run_deployment_rework_triage() -> dict:
    """首次许可前断线取消清理、真实拉取镜像失败、以及已审批计划双路返工分流。"""
    started_at, t0, pid = datetime.now(UTC).isoformat(), time.monotonic(), "e2e-deploy-triage"
    with (
        TemporaryDirectory(prefix="e2e-deploy-triage-") as tmp, isolated_hub(port=alloc_free_port()) as (fixture, sid),
        services(fixture, sid) as hub, engineering(hub) as eng_worker, _faulty_registry_server() as reg_host, ExitStack() as stack,
    ):
        stack.enter_context(patch.dict(os.environ, {"CLOUDHELM_DELIVERY_SECRET_KEY_FILE": str(env_suite._create_delivery_secret_key_file(Path(tmp)))}))
        stack.enter_context(patch.object(ENG_REG_MOD, "EngineeringRegistry", return_value=eng_worker.registry))
        stack.enter_context(patch.object(ENG_REG_MOD, "load_registration", return_value=SimpleNamespace(storage=eng_worker.registry.storage)))
        env_suite._create_project(hub, pid, "部署中断清理与返工分流")
        dapp, remote = DeliveryApplication(hub.api.normal, hub.api.control, enqueue_deployment=env_suite._noop_enqueuer), RemoteApplication(hub.worker.normal, client=hub.client)
        api, remote_api = _make_api_clients(hub, dapp, remote, eng_worker)
        stack.callback(api.close); stack.callback(remote_api.close)
        bid, target, token = env_suite._create_target_and_env(hub, dapp, remote, pid, "prod-e")
        rel1, rel_reg = _seed_git_release(hub, pid, "e-v1"), _seed_git_release(hub, pid, "e-v2", registry_host=reg_host)
        _save_cfg(hub, dapp, pid, bid, rel1.release_id, "cfg-e1", 0, "dep-e-c1", parameters={"APP_MODE": "standard"})
        node_root = Path(tmp) / "node"; (node_root / "ledger").mkdir(parents=True, mode=0o700)
        ledger = stack.enter_context(closing(REMOTE_LEDGER.Ledger(node_root / "ledger", target.installation_id, initialize=True)))
        ops1, st1 = _e_unissued_cancel_and_redeploy(hub, api, remote, remote_api, dapp, ledger, pid, bid, target, token, rel1)
        ops2, st2, rw_art = _e_artifact_fail_and_rework(hub, api, remote, remote_api, dapp, ledger, pid, bid, target, token, rel_reg, st1, node_root, reg_host)
        op3, rw_code = _e_code_rework(hub, api, remote, dapp, pid, bid, target, token, rel1, st2)
    return scenario_envelope("deployment_rework_triage", "部署断线清理、拉取失败与返工分流", started_at, t0, [*ops1, *ops2, op3], {
        "unissued_discarded_and_redeployed": True, "artifact_fail_reason": "remote_archive_content_mismatch",
        "artifact_rework_category": rw_art["category"], "artifact_rework_task_id": rw_art["task_id"],
        "code_rework_category": rw_code["category"], "code_rework_failed_step": rw_code["failed_step"], "code_rework_task_id": rw_code["task_id"],
    })


class _MigrationHarness:
    """以真实 SQLite alembic_version 表驱动 Backend._migrate / _query_migration / Agent.reconcile。"""
    def __init__(self, db_path: Path, namespace: str) -> None:
        self.db_path, self.namespace = db_path, namespace
        self.migration_running, self.migrate_runs, self.version_queries, self.write_target = False, 0, 0, True
        with sqlite3.connect(self.db_path) as conn:
            conn.execute("CREATE TABLE alembic_version (version_num TEXT PRIMARY KEY)")
            conn.execute("INSERT INTO alembic_version (version_num) VALUES ('0001')")
    def read_version(self) -> str:
        with sqlite3.connect(self.db_path) as conn: return str(conn.execute("SELECT version_num FROM alembic_version").fetchone()[0])
    def api(self, method: str, path: str, *_a, **_k):
        if method == "GET" and path.startswith("/containers/json"):
            return [{"Names": [f"/{self.namespace}-postgres"], "State": "running"}, *([{"Names": [f"/{self.namespace}-migration"], "State": "running"}] if self.migration_running else [])]
        return []
    def run_cmd(self, _dk, _rs, dep, _role, _env, _cmd, *, name_suffix: str, **_kw):
        if name_suffix == "migration":
            self.migrate_runs += 1
            if self.write_target:
                with sqlite3.connect(self.db_path) as conn: conn.execute("UPDATE alembic_version SET version_num = ?", (dep.plan.step_inputs["database_migrate"]["target_database_revision"],))
            return 0, b"upgraded\n"
        self.version_queries += 1; return 0, (self.read_version() + "\n").encode("utf-8")


def _f_prepare_migration_deploy(hub, api, remote, dapp, pid):
    bm, tm, tokm = env_suite._create_target_and_env(hub, dapp, remote, pid, "mig-f")
    d1 = env_suite._make_definition(env_suite.COMPOSE_G2_V1, env_suite.DESCRIPTOR_G2_MIGRATED, migrations={"migrations/versions/0001_init.py": env_suite.MIGRATION_0001})
    d2 = env_suite._make_definition(env_suite.COMPOSE_G2_V2, env_suite.DESCRIPTOR_G2_MIGRATED, migrations={"migrations/versions/0001_init.py": env_suite.MIGRATION_0001, "migrations/versions/0002_next.py": env_suite.MIGRATION_0002})
    salts = {"postgres": "pg16", "api": "api-m1", "jobs": "jobs-m"}
    r1 = env_suite._seed_release(hub, pid, d1, tag="f-mig", seed_salt="f-m1", role_salts=salts)
    r2 = env_suite._seed_release(hub, pid, d2, tag="f-mig", seed_salt="f-m2", role_salts={**salts, "api": "api-m2"})
    secs = {k: api.post(f"/api/projects/{pid}/environments/{bm}/secrets", json={"name": k, "kind": "env", "value": v}).json()["secret_ref"]
            for k, v in (("DB_PASS", "pg-f"), ("APP_DB_URL", "postgresql://appuser:pg-f@postgres:5432/appdb"), ("API_KEY", "ak-f"), ("OLD_SECRET", "os-f"), ("JOBS_KEY", "jk-f"))}
    cf = api.post(f"/api/projects/{pid}/environments/{bm}/config-files", json={"slot_name": "api_cfg", "content_utf8": "api: m\n"}).json()
    fref = {"api_cfg": {"file_version_id": cf["file_version_id"], "content_sha256": cf["content_sha256"]}}
    _save_cfg(hub, dapp, pid, bm, r1.release_id, "cfg-fm1", 0, "mig-fm-c1", parameters={"API_MODE": "standard", "LEGACY_FLAG": "x", "JOBS_CONCURRENCY": "4"}, secret_refs=secs, config_files=fref)
    _, _, op1 = env_suite._plan_and_approve(hub, dapp, pid, bm, r1.release_id, "cfg-fm1", EnvironmentState(environment_revision=0), key_prefix="mig-fm1")
    st1, _ = env_suite._complete_deployment(remote, tokm, tm, _poll_dep(remote, tokm, tm))
    _save_cfg(hub, dapp, pid, bm, r2.release_id, "cfg-fm2", 1, "mig-fm-c2", parameters={"API_MODE": "standard", "JOBS_CONCURRENCY": "4"}, secret_refs={k: v for k, v in secs.items() if k != "OLD_SECRET"}, config_files=fref)
    _, _, op2 = env_suite._plan_and_approve(hub, dapp, pid, bm, r2.release_id, "cfg-fm2", st1, key_prefix="mig-fm2")
    return [op1, op2], tm, tokm, _poll_dep(remote, tokm, tm), st1, secs, cf


def _f_assert_three_migration_cases(hub, agent, backend, ledger, harness, dep2, mig_step, pm_mig) -> dict:
    op2, rdir = dep2.operation_id, backend.directory / dep2.operation_id
    # (a) 迁移进程仍在运行或无回执 -> 保持 unknown，不重放也不回滚
    harness.migrate_runs, harness.migration_running = 1, True
    assert agent.reconcile(op2) == "needs_reconciliation" and ledger.step(op2, "database_migrate")["status"] == "unknown"
    harness.migration_running = False
    assert agent.reconcile(op2) == "needs_reconciliation" and harness.migrate_runs == 1 and harness.read_version() == "0001"
    # (c) 实际库版本与目标版本不符 -> 保持 unknown 阻塞，不盲目重放或回滚
    harness.write_target = False
    mm = backend._migrate(dep2, mig_step, grant_id=pm_mig.grant.grant_id)
    assert mm["status"] == "unknown" and mm["reason_code"] == "database_migration_version_mismatch"
    REMOTE_MIGRATION.record_migration_receipt(rdir, dep2, mig_step, {"status": "succeeded", "database_revision": "0002", "postchecks": list(REMOTE_MIGRATION.POSTCHECKS)})
    before_c = harness.migrate_runs
    assert agent.reconcile(op2) == "needs_reconciliation" and harness.migrate_runs == before_c and harness.read_version() == "0001"
    # (b) 实际已完成但回报丢失 -> 查实际库版本并通过全部后置检查 -> 收敛成功且不重跑迁移
    (rdir / "database-migrate-receipt.json").unlink()
    harness.write_target, before_b = True, harness.migrate_runs
    assert backend._migrate(dep2, mig_step, grant_id=pm_mig.grant.grant_id)["status"] == "succeeded" and harness.read_version() == "0002"
    assert agent.reconcile(op2) == "original_facts_reported_no_new_step" and harness.migrate_runs == before_b + 1
    with hub.api.control.connect() as db:
        hm = step_results(db, op2)["database_migrate"]
    assert hm.status == "succeeded" and tuple(hm.database_postchecks) == REMOTE_MIGRATION.POSTCHECKS
    return {"case_a_running_or_no_receipt_unknown": True, "case_b_lost_report_converged_no_replay": True, "case_c_version_mismatch_blocked_unknown": True, "postchecks": list(REMOTE_MIGRATION.POSTCHECKS), "live_version_queries": harness.version_queries}


def _f_run_migration_cases(hub, api, remote, dapp, pid, tmp_dir: Path) -> tuple[list[str], dict]:
    ops, tm, tokm, dep2, st1, secs, cf = _f_prepare_migration_deploy(hub, api, remote, dapp, pid)
    op2, node_root = dep2.operation_id, tmp_dir / "mig-node"; (node_root / "ledger").mkdir(parents=True, mode=0o700)
    harness = _MigrationHarness(tmp_dir / "alembic_live.sqlite3", dep2.plan.binding.namespace)
    with closing(REMOTE_LEDGER.Ledger(node_root / "ledger", tm.installation_id, initialize=True)) as ledger:
        ledger.receive(dep2); preds = []
        for st in dep2.plan.steps[:2]:
            pm = env_suite._issue_step_permit(remote, tokm, tm, dep2, st.step_id, st1, preds)
            res = _step_res(dep2, st, pm.grant.grant_id, tm, st1)
            _accept_and_intent(ledger, op2, st.step_id, st.input_digest, pm.grant); ledger.finish(res); remote.report(SecretStr(tokm), res); preds.append(res)
        mig_step = next(s for s in dep2.plan.steps if s.step_id == "database_migrate")
        pm_mig = env_suite._issue_step_permit(remote, tokm, tm, dep2, "database_migrate", st1, preds)
        _accept_and_intent(ledger, op2, "database_migrate", mig_step.input_digest, pm_mig.grant)
        res_obj = SimpleNamespace(mount=node_root.resolve(), parent="", verify=lambda r: {"available_bytes": r.disk_bytes}, authorize_network=lambda *_: None)
        ch = SimpleNamespace(report=lambda r: remote.report(SecretStr(tokm), r))
        backend = REMOTE_BACKEND.Backend(ledger, harness, res_obj, ch)
        for slot, raw in (("APP_DB_URL", b"postgresql://appuser:pg-f@postgres:5432/appdb"), ("API_KEY", b"ak-f")):
            backend.store_managed_secret(secs[slot], dep2.plan.configuration.secret_digests[slot], raw)
        backend.store_managed_config_file(cf["file_version_id"], cf["content_sha256"], b"api: m\n")
        agent = REMOTE_RUNTIME.Agent(ledger, ch, SimpleNamespace(), backend, tm)
        obs_fn = lambda _d: st1.model_copy(update={"database_revision": backend._resolve_database_revision(dep2, live_only=True)})
        try:
            with patch.object(REMOTE_MIGRATION, "run_container_command", side_effect=harness.run_cmd), patch.object(REMOTE_CONTAINERS, "prepare_storage", lambda *_, **__: None), patch.object(REMOTE_CONTAINERS, "wait_ready", lambda *_, **__: None), patch.object(backend, "_check_database_container_only", lambda *_, **__: None), patch.object(backend, "check_local_gate", lambda: None), patch.object(backend, "observe", side_effect=obs_fn):
                details = _f_assert_three_migration_cases(hub, agent, backend, ledger, harness, dep2, mig_step, pm_mig)
        finally: agent.close()
    return ops, details


def _f_pre_replace_and_mixed(fixture, hub, api, remote, dapp, pid, bid, target, token, rel_a, rel_b, st_a):
    # ① 替换容器前中断并 closeout -> 漂移、环境详情、重启三处一致指向 A
    pb1, pb1_d, op_b1 = env_suite._plan_and_approve(hub, dapp, pid, bid, rel_b.release_id, "cfg-fa", st_a, key_prefix="mig-fb1")
    dep_b1 = _poll_dep(remote, token, target)
    pm_b1 = env_suite._issue_step_permit(remote, token, target, dep_b1, "artifact_prepare", st_a, [])
    st_a2 = _closeout_before_runtime(api, remote, token, target, pid, bid, pb1, pb1_d, op_b1, state=st_a, grant_id=pm_b1.grant.grant_id, started=(), digests={}, key="mig-fb1")
    rt_a2 = api.get(f"/api/projects/{pid}/environments/{bid}").json()["runtime"]
    assert rt_a2["confirmed_release_id"] == rel_a.release_id and rt_a2["effective_release_id"] == rel_a.release_id
    with hub.api.control.connect() as db:
        assert latest_drift(db, bid).kind == "matched"
    rst_a = api.post(f"/api/projects/{pid}/environments/{bid}/restarts", json=RestartRequest(expected_environment_revision=st_a2.environment_revision, services=("backend",)).model_dump(mode="json"), headers={"Idempotency-Key": "mig-f-ra"}).json()
    assert rst_a["plan"]["release_id"] == rel_a.release_id; _clear_restart(hub, rst_a["operation_id"])
    # ② 部分服务替换后中断（backend=B, frontend=A）-> 详情/漂移/单服务重启三处一致
    _, _, op_b2 = env_suite._plan_and_approve(hub, dapp, pid, bid, rel_b.release_id, "cfg-fa", st_a2, key_prefix="mig-fb2")
    dep_b2, preds = _poll_dep(remote, token, target), []
    for sn in ("artifact_prepare", "runtime_input_check"):
        pm = env_suite._issue_step_permit(remote, token, target, dep_b2, sn, st_a2, preds)
        r = _step_res(dep_b2, next(s for s in dep_b2.plan.steps if s.step_id == sn), pm.grant.grant_id, target, st_a2)
        remote.report(SecretStr(token), r); preds.append(r)
    pm_su = env_suite._issue_step_permit(remote, token, target, dep_b2, "service_update", st_a2, preds)
    b_full = env_suite._build_post_deploy_state(dep_b2, environment_revision=st_a2.environment_revision + 1)
    mixed = EnvironmentState(environment_revision=st_a2.environment_revision + 1, release_id=None, config_revision_id=None, services={"backend": b_full.services["backend"], "frontend": st_a2.services["frontend"]})
    remote.report(SecretStr(token), _step_res(dep_b2, next(s for s in dep_b2.plan.steps if s.step_id == "service_update"), pm_su.grant.grant_id, target, mixed, status="failed_known", reason="remote_service_update_failed"))
    env_suite._send_observation(remote, token, target, bid, mixed)
    rt_m = api.get(f"/api/projects/{pid}/environments/{bid}").json()["runtime"]
    assert rt_m["version_status"] == "mixed" and rt_m["services"]["backend"]["origin_release_id"] == rel_b.release_id and rt_m["services"]["frontend"]["origin_release_id"] == rel_a.release_id
    hb_id = "em-f-" + uuid4().hex[:12]
    rec_m, rcpt_m = ops_suite._build_emergency_events(maintenance_id=hb_id, target=target, binding_id=bid, original_operation_id=op_b2, recovery_operation_id=hb_id, before_state=st_a2, after_state=mixed)
    rcpt_m = rcpt_m.model_copy(update={"handback": rcpt_m.handback.model_copy(update={"expected_generation": target.generation})})
    with ops_suite._maint_uow(fixture) as uow:
        cmd_f = uow.connection.scalar(select(event_log.c.command_id).where(event_log.c.project_id == pid).limit(1))
        append_event(uow.connection, command_id=cmd_f, project_id=pid, aggregate_kind="maintenance", aggregate_id=hb_id, aggregate_version=1, event_id=hb_id, event_type="maintenance.reported", schema_version="maintenance-report-r1", payload=rec_m)
        append_event(uow.connection, command_id=cmd_f, project_id=pid, aggregate_kind="maintenance", aggregate_id=hb_id, aggregate_version=2, event_id=hb_id + "-unlocked", event_type="maintenance.unlocked", schema_version="maintenance-receipt-r1", correlation_id=hb_id, payload=rcpt_m)
        uow.connection.execute(update(environment_bindings).where(environment_bindings.c.binding_id == bid).values(active_operation_id=None, target_plan_id=None, target_release_id=None, target_config_revision_id=None, confirmed_state_source="emergency_handback", confirmed_operation_id=hb_id, confirmed_release_id=None, confirmed_config_revision_id=None, environment_revision=mixed.environment_revision))
    env_suite._send_observation(remote, token, target, bid, mixed)
    with hub.api.control.connect() as db:
        assert latest_drift(db, bid).kind == "partial"
    for role, exp_rel in (("backend", rel_b.release_id), ("frontend", rel_a.release_id)):
        rm_r = api.post(f"/api/projects/{pid}/environments/{bid}/restarts", json=RestartRequest(expected_environment_revision=mixed.environment_revision, services=(role,)).model_dump(mode="json"), headers={"Idempotency-Key": f"mig-f-r-{role}"})
        assert rm_r.status_code == 201, (role, rm_r.status_code, rm_r.text)
        rm = rm_r.json(); assert rm["plan"]["service_sources"][role]["release_id"] == exp_rel; _clear_restart(hub, rm["operation_id"])
    return op_b1, op_b2


def run_mixed_versions_and_migration() -> dict:
    """升级前中断保留 A、部分替换混合版本逐服务一致、以及数据库迁移三态中断核对。"""
    started_at, t0, pid = datetime.now(UTC).isoformat(), time.monotonic(), "e2e-mixed-mig"
    with (
        TemporaryDirectory(prefix="e2e-mixed-mig-") as tmp, isolated_hub(port=alloc_free_port()) as (fixture, sid),
        services(fixture, sid) as hub, engineering(hub) as eng_worker, ExitStack() as stack,
    ):
        stack.enter_context(patch.dict(os.environ, {"CLOUDHELM_DELIVERY_SECRET_KEY_FILE": str(env_suite._create_delivery_secret_key_file(Path(tmp)))}))
        env_suite._create_project(hub, pid, "中断与混合版本核对")
        dapp, remote = DeliveryApplication(hub.api.normal, hub.api.control, enqueue_deployment=env_suite._noop_enqueuer), RemoteApplication(hub.worker.normal, client=hub.client)
        api, remote_api = _make_api_clients(hub, dapp, remote, eng_worker)
        stack.callback(api.close); stack.callback(remote_api.close)
        bid, target, token = env_suite._create_target_and_env(hub, dapp, remote, pid, "prod-f")
        defn = env_suite._make_definition(env_suite.COMPOSE_G1, env_suite.DESCRIPTOR_G1)
        rel_a, rel_b = env_suite._seed_release(hub, pid, defn, tag="f-rel-a"), env_suite._seed_release(hub, pid, defn, tag="f-rel-b")
        sec = api.post(f"/api/projects/{pid}/environments/{bid}/secrets", json={"name": "API_TOKEN", "kind": "env", "value": "f-tok"}).json()["secret_ref"]
        cf = api.post(f"/api/projects/{pid}/environments/{bid}/config-files", json={"slot_name": "app_cfg", "content_utf8": "m: f\n"}).json()
        _save_cfg(hub, dapp, pid, bid, rel_a.release_id, "cfg-fa", 0, "mig-f-cfga", parameters={"LOG_LEVEL": "info", "UI_TITLE": "FA"}, secret_refs={"API_TOKEN": sec}, config_files={"app_cfg": {"file_version_id": cf["file_version_id"], "content_sha256": cf["content_sha256"]}})
        _, _, op_a = env_suite._plan_and_approve(hub, dapp, pid, bid, rel_a.release_id, "cfg-fa", EnvironmentState(environment_revision=0), key_prefix="mig-fa")
        st_a, _ = env_suite._complete_deployment(remote, token, target, _poll_dep(remote, token, target))
        op_b1, op_b2 = _f_pre_replace_and_mixed(fixture, hub, api, remote, dapp, pid, bid, target, token, rel_a, rel_b, st_a)
        ops_mig, mig_details = _f_run_migration_cases(hub, api, remote, dapp, pid, Path(tmp))
    return scenario_envelope("mixed_versions_and_migration", "升级中断一致源、混合版本与迁移三态核对", started_at, t0, [op_a, op_b1, op_b2, *ops_mig], {
        "pre_replace_retained_release": rel_a.release_id, "mixed_version_status": "mixed",
        "mixed_service_origins": {"backend": rel_b.release_id, "frontend": rel_a.release_id}, "migration_interrupt_checks": mig_details,
    })


if __name__ == "__main__":
    print(json.dumps({"deployment_rework_triage": run_deployment_rework_triage(), "mixed_versions_and_migration": run_mixed_versions_and_migration()}, ensure_ascii=False, indent=2))
