"""全栈协作验收：空库安装、空账本初始化与真实多进程协作验收。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
import importlib, json, secrets, sqlite3, time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import httpx
from pydantic import SecretStr
from sqlalchemy import func, inspect, select
from sqlalchemy.exc import DBAPIError

from database.connection import create_business_pools, create_engine_from_settings
from database.metadata import metadata
from database.models import load_business_metadata
from database.readiness import assert_runtime_ready
from database.uow import UnitOfWork
from modules.tasks.tables import work_items as work_items_tbl
from modules.compose.step_planning import SUPPORTED_STEPS
from modules.delivery.deployment_tables import target_observations
from modules.delivery.remote_auth import enroll_remote
from modules.delivery.target_facts import collect_target_registration, register_target, replace_unplanned_target_executor
from modules.execution.registry import register_pool_in_uow, register_runner_in_uow
from modules.runner_gateway.runner_auth import enroll_runner
from modules.identity.authentication import authenticate_current
from modules.platform_paths import observed_host_id
from modules.workflow.preflight import MAINTENANCE_SCHEDULES
from packages.contracts.deployments.records import TargetRegistration
from packages.contracts.deployments.requests import CreateEnvironmentRequest
from packages.contracts.execution.protocol import (
    DEVELOPMENT_BACKEND, LIFECYCLE_PROTOCOL, PoolRegistration, RunnerRegistration, STORAGE_BACKEND,
)
from packages.contracts.execution.resources import HostResourcePool, ResourceVector
from packages.contracts.execution.storage import DevelopmentStorageRef
from packages.contracts.nodes.runner_channel import RunnerBinding
from packages.contracts.projects.settings import CreateProjectApiRequest
from packages.contracts.tasks.requests import StartTaskRequest
from tests.fixtures.hub import client_for
from ._harness import (
    HubApiProcess, HubWorkerProcess, IsolatedStack, NodeChannelProcess,
    RemoteAgentProcess, RunnerAgentProcess, isolated_stack, write_private_file,
)
from ._helpers import (
    auth_headers, create_draft_task_via_api, create_user_session, iter_sse_events, make_result,
    pg_worker_connection_count, query_dbos_workflows, register_synthetic_source, utc_now_iso, wait_until,
)

HOST_CAP = ResourceVector(memory_mib=2048, cpu_millicores=2000, disk_bytes=4 * 1024**3, pids=256)
DISK_ONLY = ResourceVector(disk_bytes=1024**3)
LocalRunnerConfiguration = importlib.import_module("services.dev-runner.resource_cli").LocalRunnerConfiguration


def _expect_sql_denied(engine, statement: str) -> None:
    with UnitOfWork(engine) as uow:
        try:
            with uow.connection.begin_nested():
                uow.connection.exec_driver_sql(statement)
        except DBAPIError as err:
            assert getattr(err.orig, "sqlstate", None) == "42501", err
        else:
            raise AssertionError(f"预期角色被拒绝执行：{statement}")


def _work_item_state(engine, task_id: str) -> str | None:
    with engine.connect() as conn:
        return conn.scalar(select(work_items_tbl.c.state).where(work_items_tbl.c.task_id == task_id))


def _observation_count(engine, executor_instance: str) -> int:
    with engine.connect() as conn:
        return int(conn.scalar(select(func.count()).select_from(target_observations).where(
            target_observations.c.value_json["executor_instance"].astext == executor_instance,
        )) or 0)


def _verify_database_and_roles(stack: IsolatedStack, init_out: dict, admin) -> dict[str, object]:
    load_business_metadata()
    assert init_out["status"] == "ready" and init_out["business_revision"] == "0001_hub_baseline", init_out
    with admin.connect() as conn:
        tables = inspect(conn).get_table_names(schema="cloudhelm")
    business_tables = len(tables) - 1
    assert business_tables == 123 and set(tables) == {t.name for t in metadata.tables.values()} | {"alembic_version"}
    for role in ("api", "worker"):
        pools = create_business_pools(stack.fixture.settings(role))
        try:
            with UnitOfWork(pools.normal) as uow:
                assert_runtime_ready(uow.connection, role=role)
            _expect_sql_denied(pools.normal, "CREATE TABLE cloudhelm.stack_collab_forbidden (x int)")
            if role == "api":
                _expect_sql_denied(pools.normal, "SELECT ciphertext FROM cloudhelm.environment_secret_payloads LIMIT 1")
            else:
                with UnitOfWork(pools.normal) as uow:
                    uow.connection.exec_driver_sql("SELECT secret_version_id FROM cloudhelm.environment_secret_payloads LIMIT 1").all()
        finally:
            pools.dispose()
    return {"business_tables": business_tables, "business_revision": init_out["business_revision"]}


def _build_runner_registrations(installation_id: str):
    host_id, pool_id = observed_host_id(), "stack-shared-pool"
    pool_reg = PoolRegistration(
        pool=HostResourcePool(
            host_resource_pool_id=pool_id, physical_host_id=host_id,
            executor_instance_ids=("stack-proc-1", "stack-store-1", "stack-proc-2", "stack-store-2"),
            capacity_revision=1, configured_budget=HOST_CAP, measured_allocatable_capacity=HOST_CAP,
            unknown_occupancy_upper_bound=ResourceVector(), host_identity_evidence_ref="stack-host",
            capacity_evidence_ref="stack-cap", group_limits_evidence_ref="stack-limits",
        ),
        hub_incarnation=installation_id, resource_generation=1,
    )
    pairs = []
    for idx in (1, 2):
        st = DevelopmentStorageRef(storage_id="dev-storage-" + f"{idx:032x}", instance_revision=f"{idx:032x}", purpose="workspace")
        proc = RunnerRegistration(
            protocol_revision=LIFECYCLE_PROTOCOL, executor_instance_id=f"stack-proc-{idx}",
            host_resource_pool_id=pool_id, physical_host_id=host_id, hub_incarnation=installation_id,
            resource_generation=1, backend=DEVELOPMENT_BACKEND, maximum=HOST_CAP, cpu_period_us=100000,
            capability_evidence_ref=f"stack-ev-p{idx}", recipe_digest="sha256:" + f"{idx}" * 64,
            storage=st, storage_owner_reservation_id=f"stack-store-owner-{idx}",
        )
        store = RunnerRegistration(
            protocol_revision=LIFECYCLE_PROTOCOL, executor_instance_id=f"stack-store-{idx}",
            host_resource_pool_id=pool_id, physical_host_id=host_id, hub_incarnation=installation_id,
            resource_generation=1, backend=STORAGE_BACKEND, maximum=DISK_ONLY, cpu_period_us=100000,
            capability_evidence_ref=f"stack-ev-s{idx}", recipe_digest="sha256:" + f"{idx + 2}" * 64, storage=st,
        )
        pairs.append((proc, store))
    return pool_reg, pairs


def _setup_runners_and_ledger(stack: IsolatedStack, admin, installation_id: str, channel_url: str):
    ledger_mod = importlib.import_module("services.dev-runner.resource_ledger")
    recovery_mod = importlib.import_module("services.dev-runner.resource_recovery")
    host_mod = importlib.import_module("services.dev-runner.resource_host")
    agent_mod = importlib.import_module("services.dev-runner.runner_agent")
    pool_reg, pairs = _build_runner_registrations(installation_id)
    all_runners = tuple(item for pair in pairs for item in pair)
    empty_root = stack.state_root / "runner-ledger-init"
    empty_root.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (patch.object(ledger_mod, "ROOT", stack.state_root / "resources"),
          patch.multiple(recovery_mod, CGROUP_ROOT=empty_root, RUNTIME_ROOT=empty_root),
          patch.object(recovery_mod, "engine", return_value=[]),
          patch.object(recovery_mod, "observe_backing", return_value=None)):
        ledger_mod.initialize_ledger(pool_reg, all_runners)
    with sqlite3.connect(stack.state_root / "resources" / observed_host_id() / "ledger.sqlite3") as conn:
        assert conn.execute("SELECT value FROM configuration WHERE key='allocation_count'").fetchone() == ("0",)
        assert conn.execute("SELECT count(*) FROM allocations").fetchone() == (0,)
    token_str = "chru1_" + secrets.token_urlsafe(32)
    token_file = write_private_file(stack.state_root / "runner.token", token_str + "\n")
    with UnitOfWork(admin) as uow:
        register_pool_in_uow(uow, pool_reg)
        for runner in all_runners:
            register_runner_in_uow(uow, runner)
        enroll_runner(uow, credential_id="stack-runner-cred", host_resource_pool_id=pool_reg.pool.host_resource_pool_id,
                      token=SecretStr(token_str), expires_at=datetime.now(UTC) + timedelta(hours=2))
    cfgs, bindings = [], []
    for idx, (proc, store) in enumerate(pairs, start=1):
        reg_file = write_private_file(stack.state_root / f"runner-{idx}-reg.json", host_mod.HostConfiguration(registrations=(
            LocalRunnerConfiguration(pool=pool_reg, runner=proc), LocalRunnerConfiguration(pool=pool_reg, runner=store),
        )).model_dump_json())
        agent_cfg = agent_mod.AgentConfiguration(hub_url=channel_url, token_file=str(token_file), registration_file=str(reg_file), poll_seconds=1)
        cfgs.append(write_private_file(stack.state_root / f"runner-{idx}-agent.json", agent_cfg.model_dump_json()))
        bindings.append(RunnerBinding(executor_instance_id=proc.executor_instance_id, resource_generation=1))
    return cfgs[0], cfgs[1], token_file, bindings


def _init_remote_ledger(stack: IsolatedStack, channel_url: str) -> tuple[Path, str, str, str]:
    target_id, remote_inst = "stack-target", f"stack-remote-{secrets.token_hex(6)}"
    remote_token = "chra1_" + secrets.token_urlsafe(32)
    token_file = write_private_file(stack.state_root / "remote.token", remote_token + "\n")
    remote_dir = stack.state_root / "remote-agent-state"
    remote_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    reg = TargetRegistration(
        physical_host_id=observed_host_id(), target_id=target_id, installation_id=remote_inst,
        executor_instance="remote-bootstrap", generation=2, docker_identity_kind="oci_config",
        supported_steps=SUPPORTED_STEPS, capacity=HOST_CAP,
    )
    cfg = {
        "hub_url": channel_url, "token_file": str(token_file), "state_directory": str(remote_dir),
        "docker_socket": "/var/run/docker.sock", "registration": reg.model_dump(mode="json"),
        "resources": {"mount_root": str(remote_dir), "cgroup_path": "/sys/fs/cgroup/cloudhelm-stack.slice",
                      "cgroup_parent": "cloudhelm-stack.slice", "daemon_pid_file": str(remote_dir / "dockerd.pid")},
    }
    cfg_path = write_private_file(stack.state_root / "remote-agent.json", json.dumps(cfg))
    RemoteAgentProcess.initialize_ledger(stack, cfg_path)
    with sqlite3.connect(remote_dir / "ledger.sqlite3") as conn:
        assert conn.execute("SELECT installation FROM lineage").fetchall() == [(remote_inst,)]
        assert conn.execute("SELECT count(*) FROM operations").fetchone() == (0,)
    return cfg_path, target_id, remote_inst, remote_token


def _start_task_http(http, bearer, task: dict, key: str, op_ids: list[str]) -> str:
    body = StartTaskRequest(expected_version=task["version"], expected_control_revision=task["control_revision"],
                            expected_input_validity_revision=task["input_validity_revision"]).model_dump(mode="json")
    resp = http.post(f"/api/tasks/{task['task_id']}/start", headers=auth_headers(bearer, idempotency_key=key), json=body)
    assert resp.status_code == 202, resp.text
    op_ids.append(resp.json()["command_id"])
    return str(resp.json()["workflow_id"])


def _run_api_only_phase(http, bearer, api_engine, admin, actor, project_id: str, op_ids: list[str]):
    assert http.get("/health/live").status_code == 200
    sh1 = http.get("/api/health/stack", headers=auth_headers(bearer))
    assert sh1.status_code == 200 and sh1.json()["database"]["ready"] and not sh1.json()["worker"]["online"]
    assert pg_worker_connection_count(admin) == 0
    proj = http.post("/api/projects", headers=auth_headers(bearer, idempotency_key="stack-proj"),
                     json=CreateProjectApiRequest(project_id=project_id, name="全栈多进程协作").model_dump(mode="json"))
    assert proj.status_code == 201, proj.text
    proj_rev = int(proj.json()["project"]["revision"])
    source_ref = register_synthetic_source(api_engine, actor, project_id, repo_id="stack-repo")
    t1 = create_draft_task_via_api(http, bearer, api_engine, actor, project_id, proj_rev, source_ref, title="积压任务", key="stack-t1")
    wf1_id = _start_task_http(http, bearer, t1, "stack-st1", op_ids)
    time.sleep(3.0)
    wfs = query_dbos_workflows(admin, [wf1_id])
    assert len(wfs) == 1 and wfs[0]["status"] == "ENQUEUED" and _work_item_state(admin, t1["task_id"]) == "pending", wfs
    return proj_rev, source_ref, t1["task_id"], wf1_id


def _run_runners_and_workers_phase(
    stack, admin, dbos_client, http, bearer, channel_port: int, r1_cfg, r2_cfg, r_tok_file, r_bindings, task1_id: str, wf1_id: str,
) -> dict[str, object]:
    worker_runtime = importlib.import_module("services.hub-worker.runtime")
    runner_hub_mod = importlib.import_module("services.dev-runner.runner_hub_channel")
    NodeChannelProcess(stack, port=channel_port)
    hub_ch = runner_hub_mod.HubChannel(f"http://127.0.0.1:{channel_port}", str(r_tok_file))
    try:
        assert hub_ch.hello(r_bindings[0]).pool.pool.host_resource_pool_id == "stack-shared-pool"
        base_conns = pg_worker_connection_count(admin)
        for idx, (cfg, binding) in enumerate(((r1_cfg, r_bindings[0]), (r2_cfg, r_bindings[1])), start=1):
            out = RunnerAgentProcess(stack, cfg, name=f"runner-{idx}").wait_step_output()
            assert out["status"] not in {"waiting_enrollment", "waiting_hub", "rejected"}, out
            assert hub_ch.poll(binding, ()).submission is None and pg_worker_connection_count(admin) == base_conns
    finally:
        hub_ch.close()
    assert query_dbos_workflows(admin, [wf1_id])[0]["status"] == "ENQUEUED"
    HubWorkerProcess(stack, name="hub-worker-1", wait_ready=True)
    w2_rc, w2_rej = HubWorkerProcess(stack, name="hub-worker-2", wait_ready=False).wait_rejected()
    assert w2_rc != 0 and w2_rej.get("reason") == "worker_already_running", (w2_rc, w2_rej)
    assert len(worker_runtime.WORKER_QUEUES) == 10
    schedules = dbos_client.list_schedules(application_name=[])
    assert {s["schedule_name"] for s in schedules} == set(MAINTENANCE_SCHEDULES.keys())
    wait_until(lambda: _work_item_state(admin, task1_id) == "ready", timeout=25.0, label="task1_ready")
    assert query_dbos_workflows(admin, [wf1_id])[0]["status"] == "SUCCESS"
    assert http.get("/api/health/stack", headers=auth_headers(bearer)).json()["worker"]["online"] is True
    return {"runners_worker_connections": base_conns, "worker_queues": len(worker_runtime.WORKER_QUEUES),
            "worker_schedules": len(schedules), "second_worker_rejected_code": w2_rej.get("reason")}


def _run_remote_and_offline_phase(
    stack, admin, api_engine, http, api_base: str, bearer, actor, project_id: str,
    proj_rev: int, source_ref, remote_cfg, target_id: str, remote_inst: str, remote_token: str, op_ids: list[str],
) -> tuple[int, dict[str, object]]:
    init_tgt = TargetRegistration(
        physical_host_id=observed_host_id(), target_id=target_id, installation_id=remote_inst,
        executor_instance="remote-bootstrap", generation=1, docker_identity_kind="oci_config",
        supported_steps=SUPPORTED_STEPS, capacity=HOST_CAP,
    )
    with UnitOfWork(admin) as uow:
        register_target(uow, project_id, collect_target_registration(SimpleNamespace(read_registration=lambda: init_tgt)))
        enroll_remote(uow, credential_id="stack-remote-cred", project_id=project_id, target_id=target_id,
                      installation_id=remote_inst, token=SecretStr(remote_token), expires_at=datetime.now(UTC) + timedelta(hours=2))
    remote_proc = RemoteAgentProcess(stack, remote_cfg)
    live_tgt = init_tgt.model_copy(update={"executor_instance": remote_proc.executor_instance, "generation": 2})
    with UnitOfWork(admin) as uow:
        replace_unplanned_target_executor(uow, project_id, "remote-bootstrap", collect_target_registration(SimpleNamespace(read_registration=lambda: live_tgt)))
    assert http.post(f"/api/projects/{project_id}/environments", headers=auth_headers(bearer, idempotency_key="stack-env"),
                     json=CreateEnvironmentRequest(environment_id="stack-staging", target_id=target_id, installation_id=remote_inst).model_dump(mode="json")).status_code == 201
    remote_proc.wait_idle_heartbeat(timeout=25.0)
    wait_until(lambda: _observation_count(admin, remote_proc.executor_instance) >= 1, timeout=20.0, label="remote_obs")
    online = int(http.get("/api/health/stack", headers=auth_headers(bearer)).json()["remote_channel"]["online_target_count"])
    assert online >= 1
    ov = http.get(f"/api/projects/{project_id}/overview", headers=auth_headers(bearer)).json()
    with httpx.Client(base_url=api_base, timeout=15.0, trust_env=False) as sse_http:
        with sse_http.stream("GET", f"/api/projects/{project_id}/events", headers=auth_headers(bearer),
                             params={"stream_id": ov["stream_id"], "after": ov["cursor"], "permission_revision": ov["permission_revision"]}) as resp:
            ev_name, first_batch = next(iter_sse_events(resp))
            assert resp.status_code == 200 and ev_name == "batch"
            saved_cursor = int(first_batch["cursor"])
    t2 = create_draft_task_via_api(http, bearer, api_engine, actor, project_id, proj_rev, source_ref, title="断连后台任务", key="stack-t2")
    wf2_id = _start_task_http(http, bearer, t2, "stack-st2", op_ids)
    http.close()
    wait_until(lambda: _work_item_state(admin, t2["task_id"]) == "ready", timeout=25.0, label="task2_bg_ready")
    assert query_dbos_workflows(admin, [wf2_id])[0]["status"] == "SUCCESS"
    with httpx.Client(base_url=api_base, timeout=15.0, trust_env=False) as re_http:
        assert re_http.get(f"/api/projects/{project_id}/overview", headers=auth_headers(bearer)).json()["counts"]["tasks_active"] >= 2
        with re_http.stream("GET", f"/api/projects/{project_id}/events", headers=auth_headers(bearer),
                            params={"stream_id": ov["stream_id"], "after": saved_cursor, "permission_revision": ov["permission_revision"]}) as resp:
            ev_name, batch = next(iter_sse_events(resp))
            assert ev_name == "batch" and any(e["aggregate_id"] == t2["task_id"] for e in batch["events"]), batch
    return online, {"task2_id": t2["task_id"], "cursor_before": saved_cursor, "cursor_after": int(batch["cursor"])}


def run_stack_collaboration() -> dict[str, object]:
    """执行空库初始化与全组件真实多进程协作验收。"""
    started_mono, started_at, op_ids = time.monotonic(), utc_now_iso(), []
    with isolated_stack(initialize=False) as stack:
        init_op_id = f"stack-init-{uuid4().hex[:10]}"
        op_ids.append(init_op_id)
        init_out = stack.run_database_initialize(operation_id=init_op_id)
        admin = create_engine_from_settings(stack.fixture.settings("migrator"), purpose="maintenance")
        api_pools = create_business_pools(stack.fixture.settings("api"))
        dbos_client = client_for(api_pools.normal)
        try:
            db_check = _verify_database_and_roles(stack, init_out, admin)
            _, bearer = create_user_session(admin, stack.fixture.runtime_dir, user_id="stack-owner", display_name="全栈验收负责人")
            with UnitOfWork(api_pools.control) as uow:
                actor = authenticate_current(uow, bearer)
            ch_port = stack.allocate_port()
            ch_url = f"http://127.0.0.1:{ch_port}"
            r1_cfg, r2_cfg, r_tok_file, r_bindings = _setup_runners_and_ledger(stack, admin, init_out["installation_id"], ch_url)
            remote_cfg, tgt_id, remote_inst, remote_tok = _init_remote_ledger(stack, ch_url)
            api_proc = HubApiProcess(stack)
            http = httpx.Client(base_url=api_proc.base_url, timeout=15.0, trust_env=False)
            project_id = "e2e-stack-collab"
            proj_rev, src_ref, t1_id, wf1_id = _run_api_only_phase(http, bearer, api_pools.normal, admin, actor, project_id, op_ids)
            rw = _run_runners_and_workers_phase(stack, admin, dbos_client, http, bearer, ch_port, r1_cfg, r2_cfg, r_tok_file, r_bindings, t1_id, wf1_id)
            online, offline = _run_remote_and_offline_phase(
                stack, admin, api_pools.normal, http, api_proc.base_url, bearer, actor,
                project_id, proj_rev, src_ref, remote_cfg, tgt_id, remote_inst, remote_tok, op_ids,
            )
            return make_result(
                group="stack_collaboration", title="空库安装、空账本初始化与真实多进程协作",
                started_monotonic=started_mono, started_at=started_at, operation_ids=op_ids,
                details={"database": db_check, "api_only_worker_connections": 0, "api_only_enqueued_kept": True,
                         **rw, "remote_online_targets": online, "offline_progress": offline},
            )
        finally:
            dbos_client.destroy()
            api_pools.dispose()
            admin.dispose()


if __name__ == "__main__":
    print(json.dumps(run_stack_collaboration(), ensure_ascii=False, indent=2))
