"""容器密钥挂载与证书轮换端到端验证：无配置需求、隔离验证、Worker 重启续跑与真实多服务 Docker 换证书。"""

from __future__ import annotations

import base64, json, multiprocessing, os, subprocess, time, traceback
from contextlib import ExitStack, closing, contextmanager
from datetime import UTC, datetime, timedelta
from importlib import import_module
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from dbos import DBOS
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import func, select, update

from database.connection import create_business_pools, create_engine_from_settings
from database.settings import DatabaseSettings
from database.uow import UnitOfWork
from modules.builds.tables import build_runs
from modules.collaboration.application import TaskApplication
from modules.delivery.autopilot import enqueue_delivery_advance
from modules.delivery.deployment_application import DeliveryApplication
from modules.delivery.deployment_store import read_object
from modules.delivery.deployment_tables import delivery_config_todos, deployment_plans, environment_configs
from modules.compose.permit_clock import ExecutorClock
from modules.delivery.preauthorization import environment_authorization
from modules.orchestration.remote_application import RemoteApplication
from modules.orchestration.remote_http import create_app as create_remote_http_app
from modules.projects.commands import ProjectApplication
from modules.orchestration.deployment_adoption import create_project_task
from modules.projects.tables import project_deliveries, projects
from modules.releases.tables import release_validations
from packages.contracts.deployments.preauthorization import EnvironmentScope, SetEnvironmentAuthorization
from packages.contracts.deployments.records import EnvironmentState
from packages.contracts.deployments.requests import ApproveDeploymentPlanRequest, CreateEnvironmentConfigRequest
from packages.contracts.nodes.remote_channel import RemoteBindings, RemoteBundleInputs, RemoteObservationRequest, RemoteOperationStatus, RemotePermit, RemotePoll, RemoteTimeSample
from packages.contracts.projects.descriptor import ProjectAcceptanceConfig, ProjectDescriptor, ProjectPreviewConfig, ProjectServiceBuild, ProjectServiceHealthcheck, ProjectServiceSpec
from packages.contracts.projects.settings import DeliveryPolicy, ProjectAutomationSettings, UpdateProjectAutomationRequest
from packages.contracts.releases.compose import ComposeEnvironmentConfig
from packages.contracts.tasks.requests import CreateProjectTask
from tests.e2e import universal_compose_release as compose_release
from tests.fixtures.agent_mock import QUEUES
from tests.fixtures.hub import client_for, isolated_hub, services
from tests.fixtures.workspace import engineering
from tests.integration.end_to_end_stack._local_webhook import alloc_free_port, scenario_envelope
from tests.integration.delivery import environment_deployment_lifecycle as env_suite
from tests.integration.operations import monitoring_and_remediation as ops_suite
from tests.integration.queries import _support as qsup

AUTH_MOD, ENG_REG_MOD, WORKER_RT = (import_module("services.hub-api.auth"), import_module("modules.execution.engineering_registry"), import_module("services.hub-worker.runtime"))
REMOTE_BACKEND, REMOTE_CONTAINERS = import_module("services.remote-agent.backend"), import_module("services.remote-agent.containers")
REMOTE_DOCKER, REMOTE_LEDGER, REMOTE_RUNTIME = (import_module("services.remote-agent.docker_io"), import_module("services.remote-agent.ledger"), import_module("services.remote-agent.runtime"))

BASE_PYTHON_IMAGE = "python:3.12.13-slim-bookworm"
API_PY = (
    "from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer\n"
    "class H(BaseHTTPRequestHandler):\n"
    "    def do_GET(self):\n"
    "        b = b'{\"ok\":true}' if self.path == '/health' else b'ok'\n"
    "        self.send_response(200); self.send_header('Content-Length', str(len(b)))\n"
    "        self.send_header('Connection', 'close'); self.end_headers(); self.wfile.write(b)\n"
    "    def log_message(self, *a): pass\n"
    "ThreadingHTTPServer(('0.0.0.0', 8000), H).serve_forever()\n"
)
JOBS_PY = "import signal, time\nrun = True\ndef stop(*_): globals().__setitem__('run', False)\nsignal.signal(signal.SIGTERM, stop)\nwhile run: time.sleep(0.5)\n"
COMPOSE_TPL = """name: e2e-secret-mounts
services:
  api:
    build: ./api
    user: "{uid}:{gid}"
    ports: ["127.0.0.1:{port}:8000"]
    environment: {{SIGN_API_URL: "${{SIGN_API_URL}}", API_TOKEN: "${{API_SIGN_TOKEN}}"}}
    restart: unless-stopped
    networks: [internal_net]
  jobs:
    build: ./jobs
    user: "{uid}:{gid}"
    environment: {{API_TOKEN: "${{JOBS_API_TOKEN}}", JOBS_MODE: "${{JOBS_MODE:-normal}}"}}
    restart: unless-stopped
    networks: [internal_net]
networks:
  internal_net: {{driver: bridge, egress: restricted}}
x-cloudhelm:
  contract: cloudhelm.compose-r3
  parameters:
    SIGN_API_URL: {{services: [api], kind: url, target: environment.SIGN_API_URL, purpose: "电子签章服务地址"}}
  secret_refs:
    API_SIGN_TOKEN: {{services: [api], kind: env, target: environment.API_TOKEN, purpose: "API 签章令牌"}}
    JOBS_API_TOKEN: {{services: [jobs], kind: env, target: environment.API_TOKEN, purpose: "Jobs 归档令牌"}}
    client_cert: {{services: [api], kind: file, target: /run/secrets/client.p12, mode: "0400", purpose: "客户二进制证书"}}
"""


def _build_offline_images(run_id: str, cleanup_tags: list[str]) -> dict[str, tuple[str, str]]:
    built, uid, gid = {}, os.getuid(), os.getgid()
    specs = {
        "api": ("api.py", API_PY, f'FROM {BASE_PYTHON_IMAGE}\nWORKDIR /app\nCOPY api.py /app/api.py\nRUN chmod 0555 /app/api.py\nUSER {uid}:{gid}\nEXPOSE 8000\nCMD ["python3","/app/api.py"]\n'),
        "jobs": ("jobs.py", JOBS_PY, f'FROM {BASE_PYTHON_IMAGE}\nWORKDIR /app\nCOPY jobs.py /app/jobs.py\nRUN chmod 0555 /app/jobs.py\nUSER {uid}:{gid}\nCMD ["python3","/app/jobs.py"]\n'),
    }
    with TemporaryDirectory(prefix=f"e2e-mount-bld-{run_id}-", dir="/tmp") as tmp:
        for role, (fname, code, df) in specs.items():
            ctx = Path(tmp) / role; ctx.mkdir()
            (ctx / fname).write_text(code, encoding="utf-8"); (ctx / "Dockerfile").write_text(df, encoding="utf-8")
            tag = f"cloudhelm-mount-{run_id}-{role}:v1"
            res = subprocess.run(["docker", "build", "--network=none", "--pull=false", "-q", "-t", tag, str(ctx)], capture_output=True, text=True, timeout=120, env={**os.environ, "DOCKER_BUILDKIT": "0"})
            assert res.returncode == 0, res.stderr or res.stdout
            img_id = subprocess.check_output(["docker", "image", "inspect", "--format", "{{.Id}}", tag], text=True).strip()
            cleanup_tags.append(tag); built[role] = (tag, img_id)
    return built


def _descriptor_j() -> ProjectDescriptor:
    return ProjectDescriptor(
        project_kind="generic-multi-service", compose_path="compose.yaml", entry_service="api",
        services={"api": ProjectServiceSpec(build=ProjectServiceBuild(context="api", dockerfile="Dockerfile"), ports=(8000,), healthcheck=ProjectServiceHealthcheck(kind="http", path="/health", port=8000, timeout_seconds=5)), "jobs": ProjectServiceSpec(build=ProjectServiceBuild(context="jobs", dockerfile="Dockerfile"), ports=(), healthcheck=ProjectServiceHealthcheck(kind="none"))},
        preview=ProjectPreviewConfig(mode="none"), acceptance=ProjectAcceptanceConfig(mode="none"),
    )


def _worker_subproc_main(cfg: dict, ready_evt, stop_evt, err_q) -> None:
    try:
        os.environ["CLOUDHELM_STATE_ROOT"], os.environ["CLOUDHELM_DELIVERY_SECRET_KEY_FILE"] = cfg["state_root"], cfg["secret_key_file"]
        settings = DatabaseSettings(role="worker", url=SecretStr(cfg["worker_db_url"]))
        pools, system = create_business_pools(settings), create_engine_from_settings(settings, purpose="dbos")
        client = client_for(system)
        mini = SimpleNamespace(worker=pools, api=pools, client=client, directory=Path(cfg["hub_dir"]))
        with ExitStack() as stack:
            stack.callback(pools.dispose); stack.callback(system.dispose)
            executor = stack.enter_context(engineering(mini))
            executor.registry.registration = SimpleNamespace(storage=executor.registry.storage)
            tasks_app = TaskApplication(pools.normal, pools.control, client, build_control=executor)
            agents_app = import_module("modules.agent_runtime.application").AgentRuntimeApplication(pools.normal, client, control_engine=pools.control)
            stack.enter_context(patch("modules.delivery.deployment_prepare.inspect_delivery", side_effect=qsup.fake_inspect_delivery))
            stack.enter_context(patch("modules.delivery.deployment_application.inspect_delivery", side_effect=qsup.fake_inspect_delivery))
            stack.enter_context(patch.object(ENG_REG_MOD, "EngineeringRegistry", return_value=executor.registry))
            stack.enter_context(patch.object(ENG_REG_MOD, "load_registration", return_value=executor.registry.registration))
            stack.enter_context(patch.multiple(WORKER_RT, WORKER_QUEUES=QUEUES, MAINTENANCE_SCHEDULES={}))
            stack.callback(DBOS.destroy, destroy_registry=True, workflow_completion_timeout_sec=5)
            WORKER_RT._start_dbos(tasks_app, system, cfg["installation_id"], executor, agents_app, experimental_parallel_models=False)
            ready_evt.set()
            while not stop_evt.is_set():
                stop_evt.wait(0.1)
    except Exception as exc:
        err_q.put(f"{type(exc).__name__}: {exc}\n{traceback.format_exc()}")
        ready_evt.set()


@contextmanager
def _worker_process(fixture, hub, key_file: Path):
    ctx = multiprocessing.get_context("spawn")
    ready_evt, stop_evt, err_q = ctx.Event(), ctx.Event(), ctx.Queue()
    cfg = {"state_root": os.environ["CLOUDHELM_STATE_ROOT"], "secret_key_file": str(key_file), "worker_db_url": fixture.settings("worker").url.get_secret_value(), "installation_id": fixture.baseline.installation_id, "hub_dir": str(hub.directory)}
    proc = ctx.Process(target=_worker_subproc_main, args=(cfg, ready_evt, stop_evt, err_q), daemon=True)
    proc.start()
    try:
        assert ready_evt.wait(30.0), "独立 DBOS Worker 子进程启动超时"
        if not err_q.empty(): raise RuntimeError(err_q.get_nowait())
        yield proc
    finally:
        stop_evt.set(); proc.join(timeout=15.0)
        if proc.is_alive(): proc.terminate(); proc.join(timeout=5.0)


class _RemoteHttpChannel:
    """将 Remote Agent 调用经由真实 /remote/v1 HTTP 路由送往 Hub。"""
    def __init__(self, http_client: TestClient, token: str) -> None:
        self._client, self._hdr = http_client, {"Authorization": f"Bearer {token}"}
    def _post(self, path: str, body: dict):
        resp = self._client.post(f"/remote/v1/{path}", json=body, headers=self._hdr)
        assert resp.status_code == 200, (path, resp.status_code, resp.text)
        return resp.json()
    def sample(self, hello): return RemoteTimeSample.model_validate(self._post("sample", hello.model_dump(mode="json")))
    def permit(self, req): return RemotePermit.model_validate(self._post("permits", req.model_dump(mode="json")))
    def report(self, res): return self._post("results", res.model_dump(mode="json"))
    def observe(self, obs): return self._post("observations", RemoteObservationRequest(observation=obs).model_dump(mode="json"))
    def bindings(self, inst, gen): return RemoteBindings.model_validate(self._post("bindings", RemotePoll(executor_instance=inst, generation=gen).model_dump(mode="json")))
    def operation_status(self, op, req): return RemoteOperationStatus.model_validate(self._post(f"operations/{op}/status", req.model_dump(mode="json")))
    def bundle_inputs(self, op_id, permit_id, exec_inst, gen, *, services=None):
        body = {"permit_id": permit_id, "executor_instance": exec_inst, "generation": gen, **({"services": list(services)} if services is not None else {})}
        return RemoteBundleInputs.model_validate(self._post(f"operations/{op_id}/bundle-inputs", body))


def _wait_for(fn, *, timeout: float = 45.0, label: str = "condition"):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if val := fn():
            return val
        time.sleep(0.15)
    raise AssertionError(f"等待 {label} 超时（>{timeout}s）")


def _drive_docker_deploy(agent, backend, remote, target, token, images, cleanup_tags, namespaces):
    poll_req = RemotePoll(executor_instance=target.executor_instance, generation=1)
    received = _wait_for(lambda: r if (r := remote.poll(SecretStr(token), poll_req)).kind == "deployment" else None, timeout=30.0, label="remote_poll")
    dep = received.deployment
    namespaces.add(dep.plan.binding.namespace)
    backend.sync_hub_time(remote.bindings(SecretStr(token), poll_req).hub_time)

    def _load_offline(*_a, **_k):
        compose_release._tag_local_images_for_plan(dep, images, cleanup_tags)
        return {"status": "succeeded", "archives": {a.role: a.archive_digest for a in dep.manifest.artifacts}}

    with patch.object(backend, "_artifacts", side_effect=_load_offline):
        outcome = agent.advance(dep, received.issued_grant_ids)
    assert outcome == "succeeded", [(r["step_id"], r["status"], r["reason_code"]) for r in agent.ledger.results(dep.operation_id)]
    obs_state = backend.observe_binding(dep.plan.binding)
    compose_release._observe_and_send(remote, token, target, dep.plan.binding.binding_id, obs_state, active_ports=backend.loopback.active_ports(dep.plan.binding.binding_id))
    return dep


def _verify_containers_and_chown(ns: str, cert_bytes: bytes, api_tok: str, jobs_tok: str, sign_url: str, tmp_dir: Path) -> None:
    api_c, jobs_c = f"{ns}-api", f"{ns}-jobs"
    assert subprocess.check_output(["docker", "exec", api_c, "cat", "/run/secrets/client.p12"]) == cert_bytes
    assert subprocess.check_output(["docker", "exec", api_c, "stat", "-c", "%a", "/run/secrets/client.p12"], text=True).strip() == "400"
    assert subprocess.run(["docker", "exec", api_c, "sh", "-c", "echo x >> /run/secrets/client.p12"], capture_output=True).returncode != 0
    assert subprocess.check_output(["docker", "exec", api_c, "sh", "-c", 'printf "%s|%s" "$SIGN_API_URL" "$API_TOKEN"'], text=True) == f"{sign_url}|{api_tok}"
    assert subprocess.run(["docker", "exec", jobs_c, "test", "-e", "/run/secrets/client.p12"], capture_output=True).returncode != 0
    assert subprocess.check_output(["docker", "exec", jobs_c, "sh", "-c", 'printf "%s" "$API_TOKEN"'], text=True) == jobs_tok
    probe_file = tmp_dir / "chown-deny-secret.p12"
    with patch("os.fchown", side_effect=PermissionError("chown denied")):
        try:
            REMOTE_CONTAINERS._atomic_write_readonly(probe_file, cert_bytes, 0o400, uid=os.getuid() + 999, gid=os.getgid() + 999, is_secret=True, role="api", target="/run/secrets/client.p12")
        except REMOTE_LEDGER.RemoteError as err:
            assert str(err) == "remote_secret_file_permissions_invalid", err
        else:
            raise AssertionError("改属主失败必须拒绝落盘且绝不能降级为 0444")
    assert not probe_file.exists()


def _inspect_id_started(name: str) -> tuple[str, str]:
    cid, started = subprocess.check_output(["docker", "inspect", "--format", "{{.Id}}|{{.State.StartedAt}}", name], text=True).strip().split("|", 1)
    return cid, started


def _seed_repo_and_submit(hub, pid: str, env_j: str, compose_j: str, desc_j: ProjectDescriptor) -> tuple[str, str, str]:
    rdir = hub.directory / f"repo-{pid}"; (rdir / "api").mkdir(parents=True); (rdir / "jobs").mkdir(parents=True)
    (rdir / "compose.yaml").write_text(compose_j, encoding="utf-8")
    (rdir / "cloudhelm.project.json").write_text(json.dumps(desc_j.model_dump(mode="json")) + "\n", encoding="utf-8")
    (rdir / "api" / "Dockerfile").write_text(f"FROM {BASE_PYTHON_IMAGE}\n", encoding="utf-8")
    (rdir / "jobs" / "Dockerfile").write_text(f"FROM {BASE_PYTHON_IMAGE}\n", encoding="utf-8")
    ops_suite._git_cmd(rdir, "init", "-b", "main"); ops_suite._git_cmd(rdir, "add", "."); ops_suite._git_cmd(rdir, "commit", "-qm", "init j")
    with engineering(hub) as eng_init:
        eng_init.registry.registration = SimpleNamespace(storage=eng_init.registry.storage)
        hub.agents.engineering_registration = eng_init.registry.registration
        with patch.object(ENG_REG_MOD, "EngineeringRegistry", return_value=eng_init.registry), patch.object(ENG_REG_MOD, "load_registration", return_value=eng_init.registry.registration):
            imp = ops_suite._import_local_git_repo(hub, pid, rdir, key="mount-j-imp")
            repo_id = imp.source_record.source.source_id
            with hub.api.control.connect() as db:
                cur_rev = int(db.scalar(select(projects.c.revision).where(projects.c.project_id == pid)))
            upd = ProjectApplication(hub.api.normal).update_automation(hub.actor, pid, UpdateProjectAutomationRequest(expected_project_revision=cur_rev, automation=ProjectAutomationSettings(default_deployment_binding_ids=(env_j,), delivery_policy=DeliveryPolicy(target_branch="main", auto_deploy=True, default_resources=qsup.DEFAULT_QUOTA, monitoring="disabled"))), idempotency_key="mount-j-auto")
            assert upd.status_code == 200, upd.body
            environment_authorization(hub.api.normal, hub.actor, pid, env_j, SetEnvironmentAuthorization(expected_revision=0, scope=EnvironmentScope(source_id=repo_id, target_branch="main", actions=("deploy",), resources=qsup.HOST_CAPACITY, migration="none", expires_at=datetime.now(UTC) + timedelta(hours=2))), "mount-j-preauth")
            dlv_id = create_project_task(hub.agents, hub.actor, pid, CreateProjectTask(title="新增签章参数与客户证书", goal="仅提需求不填应用配置", budget={"amount": "1", "currency": "USD"}, expected_project_revision=upd.body.project.revision, source_ref=imp.source_ref, resource_policy="project-development", human_test="disabled"), "mount-j-sub").delivery_id
    with hub.api.control.connect() as db:
        dlv_cmd = db.scalar(select(project_deliveries.c.command_id).where(project_deliveries.c.delivery_id == dlv_id))
    return repo_id, dlv_id, str(dlv_cmd)


def _j_setup_v1_v2_and_todo(fixture, hub, api, remote, dapp, pid: str, key_file: Path, images, compose_j: str, desc_j):
    qsup.create_project(hub, pid, "真实Docker密钥挂载与换证书")
    env_j, target_j, tok_j = qsup.create_target_and_env(hub, dapp, remote, pid, "prod-j")
    repo_id, dlv_id, dlv_cmd = _seed_repo_and_submit(hub, pid, env_j, compose_j, desc_j)
    with UnitOfWork(hub.api.normal) as uow:
        rel_v1 = compose_release._seed_release(uow, project_id=pid, actor=hub.actor, command_id="j-v1", compose_source=compose_j, role_images=images, descriptor=desc_j, release_tag="j-v1", with_migrations=False, repository_id=repo_id, delivery_id=dlv_id)
    with ops_suite._maint_uow(fixture) as uow:
        uow.connection.execute(update(project_deliveries).where(project_deliveries.c.delivery_id == dlv_id).values(release_id=rel_v1.release_id, source_revision_id=rel_v1.source_revision_id, source_commit=rel_v1.source_commit))
    compose_release._observe_and_send(remote, tok_j, target_j, env_j, EnvironmentState(environment_revision=0))
    with hub.api.control.connect() as db:
        val_json = db.scalar(select(release_validations.c.value_json).where(release_validations.c.operation_id == rel_v1.validation_operation_id))
        assert val_json["verification_configuration"]["parameters"]["SIGN_API_URL"] == "http://validation.internal"
    pm = api.post(f"/api/projects/{pid}/environments/{env_j}/prepare-deployment", json={"release_id": rel_v1.release_id, "delivery_id": dlv_id, "resources": qsup.DEFAULT_QUOTA.model_dump(mode="json")}, headers={"Idempotency-Key": "mount-j-miss"}).json()
    assert pm["outcome"] == "config_needed" and {p["name"] for p in pm["missing_parameters"]} == {"SIGN_API_URL"}
    assert {s["name"] for s in pm["missing_secret_slots"]} == {"API_SIGN_TOKEN", "JOBS_API_TOKEN", "client_cert"}
    with hub.api.control.connect() as db:
        assert not db.scalars(select(environment_configs.c.config_revision_id).where(environment_configs.c.project_id == pid)).all()
        assert not db.scalars(select(deployment_plans.c.plan_id).where(deployment_plans.c.project_id == pid)).all()
    with _worker_process(fixture, hub, key_file):
        with UnitOfWork(hub.api.normal) as uow:
            enqueue_delivery_advance(uow, hub.client, action="release.prepare_deployments", delivery_id=dlv_id, release_id=rel_v1.release_id, project_id=pid, source_command_id=dlv_cmd, dedupe_key=f"mount-j-w1-{dlv_id}")
        _wait_for(lambda: _has_open_todo(hub.api.control, pid, dlv_id, rel_v1.release_id), label="v1_config_todo")
    with UnitOfWork(hub.api.normal) as uow:
        rel_v2 = compose_release._seed_release(uow, project_id=pid, actor=hub.actor, command_id="j-v2", compose_source=compose_j, role_images=images, descriptor=desc_j, release_tag="j-v2", with_migrations=False, repository_id=repo_id)
    assert rel_v2.release_id != rel_v1.release_id
    return env_j, target_j, tok_j, dlv_id, rel_v1, rel_v2


def _j_adopt_deploy_and_rotate(hub, api, remote, remote_api, dapp, pid, env_j, target_j, tok_j, dlv_id, rel_v1, rel_v2, images, cleanup_tags, namespaces, tmp_dir: Path):
    cert_v1, cert_v2 = b"\x30\x82\x01\x0aMOUNT-CERT-V1\x00\xff", b"\x30\x82\x01\x0aMOUNT-CERT-V2-ROT\x00\xfe"
    sign_url, api_tok, jobs_tok = "https://sign.prod.example.invalid", "api-secret-tok-v1", "jobs-secret-tok-v1"
    assert any(x["release_id"] == rel_v1.release_id and x["delivery_id"] == dlv_id for x in api.get(f"/api/projects/{pid}/inbox").json()["config_needed"])
    s_api = api.post(f"/api/projects/{pid}/environments/{env_j}/secrets", json={"name": "API_SIGN_TOKEN", "kind": "env", "value": api_tok}).json()["secret_ref"]
    s_jobs = api.post(f"/api/projects/{pid}/environments/{env_j}/secrets", json={"name": "JOBS_API_TOKEN", "kind": "env", "value": jobs_tok}).json()["secret_ref"]
    s_c1 = api.post(f"/api/projects/{pid}/environments/{env_j}/secrets", json={"name": "client_cert", "kind": "file", "content_base64": base64.b64encode(cert_v1).decode("ascii"), "filename": "client.p12"}).json()["secret_ref"]
    compose_release._observe_and_send(remote, tok_j, target_j, env_j, EnvironmentState(environment_revision=0))
    adopt1 = api.post(f"/api/projects/{pid}/environments/{env_j}/configurations", json=CreateEnvironmentConfigRequest(release_id=rel_v1.release_id, expected_config_revision=0, delivery_id=dlv_id, configuration=ComposeEnvironmentConfig(config_revision_id="cfg-j-v1", parameters={"SIGN_API_URL": sign_url, "JOBS_MODE": "normal"}, secret_refs={"API_SIGN_TOKEN": s_api, "JOBS_API_TOKEN": s_jobs, "client_cert": s_c1}), resources=qsup.DEFAULT_QUOTA).model_dump(mode="json"), headers={"Idempotency-Key": "mount-j-adopt-v1"})
    assert adopt1.status_code == 201, adopt1.text
    p_item = _wait_for(lambda: items[0] if (items := dapp.list_deployments(hub.actor, pid).items) else None, label="v1_resumed_plan")
    assert p_item.plan.value.release_id == rel_v1.release_id and p_item.plan.value.release_id != rel_v2.release_id
    assert "http://validation.internal" not in json.dumps(p_item.plan.value.model_dump(mode="json"))
    if p_item.status == "approval_pending":
        compose_release._observe_and_send(remote, tok_j, target_j, env_j, EnvironmentState(environment_revision=0))
        assert api.post(f"/api/projects/{pid}/deployment-plans/{p_item.plan.object_id}/approvals", json=ApproveDeploymentPlanRequest(plan_digest=p_item.plan.digest, delivery_id=dlv_id).model_dump(mode="json"), headers={"Idempotency-Key": "mount-j-appr1"}).status_code == 200
    node_root = tmp_dir / "node-j"; (node_root / "state").mkdir(parents=True, mode=0o700)
    docker, ch = REMOTE_DOCKER.Docker(node_root / "docker", "/var/run/docker.sock"), _RemoteHttpChannel(remote_api, tok_j)
    res_obj = SimpleNamespace(mount=node_root.resolve(), parent="", verify=lambda r: {"available_bytes": r.disk_bytes}, authorize_network=lambda *_: None)
    with closing(REMOTE_LEDGER.Ledger(node_root / "state", target_j.installation_id, initialize=True)) as ledger:
        backend = REMOTE_BACKEND.Backend(ledger, docker, res_obj, ch)
        agent = REMOTE_RUNTIME.Agent(ledger, ch, ExecutorClock(), backend, target_j)
        try:
            dep_v1 = _drive_docker_deploy(agent, backend, remote, target_j, tok_j, images, cleanup_tags, namespaces)
            assert len(dapp.list_deployments(hub.actor, pid).items) == 1
            ns = dep_v1.plan.binding.namespace
            _verify_containers_and_chown(ns, cert_v1, api_tok, jobs_tok, sign_url, tmp_dir)
            api_id_1, _ = _inspect_id_started(f"{ns}-api"); jobs_id_1, jobs_st_1 = _inspect_id_started(f"{ns}-jobs")
            with hub.api.control.connect() as db:
                b_cnt = int(db.scalar(select(func.count()).select_from(build_runs).where(build_runs.c.project_id == pid)))
                v_cnt = int(db.scalar(select(func.count()).select_from(release_validations).where(release_validations.c.project_id == pid)))
            s_c2 = api.post(f"/api/projects/{pid}/environments/{env_j}/secrets", json={"name": "client_cert", "kind": "file", "content_base64": base64.b64encode(cert_v2).decode("ascii"), "filename": "client.p12"}).json()["secret_ref"]
            assert api.post(f"/api/projects/{pid}/environments/{env_j}/configurations", json=CreateEnvironmentConfigRequest(release_id=rel_v1.release_id, expected_config_revision=1, configuration=ComposeEnvironmentConfig(config_revision_id="cfg-j-v1-c2", parameters={"SIGN_API_URL": sign_url, "JOBS_MODE": "normal"}, secret_refs={"API_SIGN_TOKEN": s_api, "JOBS_API_TOKEN": s_jobs, "client_cert": s_c2}), resources=qsup.DEFAULT_QUOTA).model_dump(mode="json"), headers={"Idempotency-Key": "mount-j-adopt-c2"}).status_code == 201
            pr = api.post(f"/api/projects/{pid}/environments/{env_j}/prepare-deployment", json={"release_id": rel_v1.release_id, "config_revision_id": "cfg-j-v1-c2", "resources": qsup.DEFAULT_QUOTA.model_dump(mode="json")}, headers={"Idempotency-Key": "mount-j-prep2"})
            assert pr.status_code == 201, pr.text
            rot_pid, rot_pd = pr.json()["plan_id"], pr.json()["plan_digest"]
            with hub.api.control.connect() as db:
                rot_plan = read_object(db, pid, "plan", rot_pid).value
                assert int(db.scalar(select(func.count()).select_from(build_runs).where(build_runs.c.project_id == pid))) == b_cnt
                assert int(db.scalar(select(func.count()).select_from(release_validations).where(release_validations.c.project_id == pid))) == v_cnt
            assert list(rot_plan.step_inputs["service_update"]["downtime_services"]) == ["api"]
            assert api.post(f"/api/projects/{pid}/deployment-plans/{rot_pid}/approvals", json=ApproveDeploymentPlanRequest(plan_digest=rot_pd).model_dump(mode="json"), headers={"Idempotency-Key": "mount-j-appr2"}).status_code == 200
            dep_rot = _drive_docker_deploy(agent, backend, remote, target_j, tok_j, images, cleanup_tags, namespaces)
            _verify_containers_and_chown(ns, cert_v2, api_tok, jobs_tok, sign_url, tmp_dir)
            api_id_2, _ = _inspect_id_started(f"{ns}-api"); jobs_id_2, jobs_st_2 = _inspect_id_started(f"{ns}-jobs")
            assert api_id_2 != api_id_1 and jobs_id_2 == jobs_id_1 and jobs_st_2 == jobs_st_1
            return [dep_v1.operation_id, dep_rot.operation_id]
        finally:
            agent.close()


def _has_open_todo(engine, project_id: str, delivery_id: str, release_id: str) -> bool:
    with engine.connect() as db:
        return db.scalar(select(delivery_config_todos.c.todo_id).where(delivery_config_todos.c.project_id == project_id, delivery_config_todos.c.delivery_id == delivery_id, delivery_config_todos.c.release_id == release_id, delivery_config_todos.c.state == "open")) is not None


def run_container_secret_mounts() -> dict:
    """无配置需求、验证隔离、Worker 重启保留 V1 待办、真实 Docker 0400 挂载与只换证书零重启无关服务。"""
    started_at, t0, pid, run_id = datetime.now(UTC).isoformat(), time.monotonic(), "e2e-secret-mounts", uuid4().hex[:8]
    namespaces, cleanup_tags = set(), []
    try:
        with (
            TemporaryDirectory(prefix="e2e-mounts-", dir="/tmp") as tmp, patch.dict(os.environ, {"CLOUDHELM_STATE_ROOT": tmp}),
            isolated_hub(port=alloc_free_port()) as (fixture, sid), services(fixture, sid) as hub, ExitStack() as stack,
        ):
            tmp_dir, key_file = Path(tmp), env_suite._create_delivery_secret_key_file(Path(tmp))
            stack.enter_context(patch.dict(os.environ, {"CLOUDHELM_DELIVERY_SECRET_KEY_FILE": str(key_file)}))
            stack.enter_context(patch("modules.delivery.deployment_prepare.inspect_delivery", side_effect=qsup.fake_inspect_delivery))
            stack.enter_context(patch("modules.delivery.deployment_application.inspect_delivery", side_effect=qsup.fake_inspect_delivery))
            dapp = DeliveryApplication(hub.api.normal, hub.api.control, enqueue_deployment=env_suite._noop_enqueuer, autopilot_client=hub.client)
            remote = RemoteApplication(hub.worker.normal, client=hub.client)
            app = qsup.build_queries_app(hub, delivery_app=dapp, sync_epoch="e2e-secret-mounts")
            app.dependency_overrides[AUTH_MOD.normal_actor] = lambda: hub.actor
            app.dependency_overrides[AUTH_MOD.control_actor] = lambda: hub.actor
            api, remote_api = TestClient(app, headers={"X-CloudHelm-Api-Schema": qsup.API_SCHEMA}), TestClient(create_remote_http_app(remote))
            stack.callback(api.close); stack.callback(remote_api.close)
            images = _build_offline_images(run_id, cleanup_tags)
            compose_j = COMPOSE_TPL.format(uid=os.getuid(), gid=os.getgid(), port=alloc_free_port())
            env_j, target_j, tok_j, dlv_id, rel_v1, rel_v2 = _j_setup_v1_v2_and_todo(fixture, hub, api, remote, dapp, pid, key_file, images, compose_j, _descriptor_j())
            with _worker_process(fixture, hub, key_file):
                op_ids = _j_adopt_deploy_and_rotate(hub, api, remote, remote_api, dapp, pid, env_j, target_j, tok_j, dlv_id, rel_v1, rel_v2, images, cleanup_tags, namespaces, tmp_dir)
    finally:
        cleanup_summary = compose_release._cleanup_docker_resources(namespaces, cleanup_tags)
    return scenario_envelope("container_secret_mounts", "无配置需求、重启保留待办与真实 Docker 证书轮换", started_at, t0, op_ids, {
        "release_v1_id": rel_v1.release_id, "intervening_release_v2_id": rel_v2.release_id,
        "validation_input_isolated": True, "worker_restarted_v1_todo_preserved": True,
        "cert_mount_mode": "0400", "chown_failure_refused_0444": True,
        "downtime_services_on_cert_rotate": ["api"], "api_container_replaced": True,
        "jobs_container_zero_restart": True, "docker_cleanup": cleanup_summary,
    })


if __name__ == "__main__":
    print(json.dumps(run_container_secret_mounts(), ensure_ascii=False, indent=2))
