"""在一个本机 Docker 上分别演练便签升级和前端故障恢复，不创建 Hub 发布或授权。"""

import json
import shutil
import socket
import sqlite3
from contextlib import closing
from datetime import datetime
from http.client import HTTPConnection
from importlib import import_module
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as Obj
from unittest.mock import patch
from urllib.parse import quote
from uuid import uuid4

from modules.artifacts.content_store import ArtifactStore
from modules.delivery.compose import bind_environment_config
from modules.delivery.deployment_planning import plan_steps
from modules.delivery.release_recipe import compile_release_runtime, delivery_digest, parameter_contract_digest
from modules.delivery.release_validation import VALIDATION_DATABASE_REFS
from packages.contracts.p0.resource_contracts import ResourceVector
from packages.contracts.p1.build_requests import BuildFileInput
from packages.contracts.p1.compose_contracts import ComposeEnvironmentConfig
from packages.contracts.p1.delivery_records import EnvironmentBinding, EnvironmentConfigRevision, EnvironmentState
from packages.contracts.p1.migration_chain import REFERENCE_CHAIN, REFERENCE_HEAD, REFERENCE_MIGRATION_FILES
from packages.contracts.p1.project_descriptor import REFERENCE_NOTES_DESCRIPTOR
from scripts.p4_delivery_images import TITLE_REVISION, prepare

_BUILTIN_NOTES_COMPOSE = import_module("services.dev-runner.engineering_definition")._BUILTIN_NOTES_COMPOSE

local = import_module("services.remote-agent.release_validation")
observations = import_module("services.remote-agent.observations")
loopback = import_module("services.remote-agent.loopback")
_LOOPBACK = ("127.0.0.1", 58080)
LIMITS = ResourceVector(memory_mib=512, cpu_millicores=1000, disk_bytes=4 * 1024**3, pids=128)


class LocalResources:
    """演练用独立的 Docker 资源。没有生产环境的专用磁盘、守护进程和整组配额。"""

    def __init__(self, directory, docker, binding):
        self.mount, self.docker, self.binding = directory, docker, binding
        self.parent = docker.group.unit

    def verify(self, requested):
        available = shutil.disk_usage(self.mount).free
        if requested != LIMITS or available < requested.disk_bytes:
            raise RuntimeError("本机演练资源不足")
        return {"available_bytes": requested.disk_bytes}

    def authorize_network(self, network_id, namespace):
        network = self.docker.api("GET", "/networks/" + network_id)
        if (not network["Internal"] or namespace != self.binding.namespace
                or network["Labels"]["cloudhelm.installation"] != self.binding.installation_id):
            raise RuntimeError("演练网络不属于本次安装")


def recipe(binding, artifacts, state, *, recovery_of=None):
    runtime = compile_release_runtime(_BUILTIN_NOTES_COMPOSE, artifacts, delivery=REFERENCE_NOTES_DESCRIPTOR.delivery)
    configuration = ComposeEnvironmentConfig(config_revision_id="local-notes", secret_refs=VALIDATION_DATABASE_REFS,
        parameters={"NGINX_WORKER_PROCESSES": "1"})
    config = EnvironmentConfigRevision(binding_id=binding.binding_id, revision=1, configuration=configuration,
        parameter_contract_digest=parameter_contract_digest(runtime), resources=LIMITS)
    normalized = bind_environment_config(runtime, configuration)
    chain = (*REFERENCE_CHAIN, TITLE_REVISION) if state.database_revision else REFERENCE_CHAIN
    files = dict(REFERENCE_MIGRATION_FILES)
    if chain != REFERENCE_CHAIN:
        files[TITLE_REVISION.path] = TITLE_REVISION.digest
    definition = Obj(database_mode="postgres_alembic", delivery=REFERENCE_NOTES_DESCRIPTOR.delivery,
        preview=REFERENCE_NOTES_DESCRIPTOR.preview, output_roles=("frontend", "backend", "postgres"),
        matches_services=lambda items: {item.role for item in items} == {"frontend", "backend", "postgres"},
        migration_chain=chain, deployment_migrations=lambda: chain,
        migrations=tuple(BuildFileInput(path=path, digest=digest) for path, digest in files.items()))
    manifest = Obj(artifacts=artifacts, definition=definition, runtime=runtime, release_id=runtime.release_id)
    plan = Obj(binding=binding, configuration=config, normalized_spec=normalized, expected_state=state,
        docker_identity_kind="oci_manifest", release_id=runtime.release_id, recovery_of=recovery_of,
        health_window_seconds=30)
    applied = REFERENCE_CHAIN if state.database_revision == REFERENCE_HEAD else chain if state.database_revision else ()
    plan.steps, plan.step_inputs = plan_steps(manifest, binding, config, normalized, state, plan,
        applied_migrations=applied, recovery_of=recovery_of)
    operation = uuid4().hex
    digest = delivery_digest({"operation": operation, "steps": plan.step_inputs})
    return Obj(operation_id=operation, plan_digest=digest, manifest=manifest, plan=plan)


def request(path, payload=None, status=200):
    with closing(HTTPConnection(*_LOOPBACK, timeout=5)) as conn:
        if payload is None:
            conn.request("GET", path)
        else:
            conn.request("POST", path, json.dumps(payload), {"Content-Type": "application/json"})
        response = conn.getresponse()
        assert response.status == status, (path, response.status)
        return response.read() if path == "/" else json.load(response)


def database_facts(docker, namespace):
    sql = """SELECT version_num, v.xmin, 'public.ix_notes_title'::regclass::oid,
        pg_get_indexdef('public.ix_notes_title'::regclass),
        pg_get_indexdef('public.ix_notes_updated_at'::regclass)
        FROM public.alembic_version AS v"""
    row = docker.command("exec", namespace + "-postgres", "psql", "-U", "reference_owner", "-d",
        "reference_notes", "-At", "-c", sql).decode("utf-8").strip().split("|")
    assert row[0] == TITLE_REVISION.revision
    assert row[3:] == ["CREATE INDEX ix_notes_title ON public.notes USING btree (title, id)",
                        "CREATE INDEX ix_notes_updated_at ON public.notes USING btree (updated_at)"]
    return row[:3]


def run_steps(agent, deployment, *, fault=False):
    plan, operation = deployment.plan, deployment.operation_id
    agent.ledger.db.execute("INSERT INTO operations VALUES (?,?,?)", (operation, deployment.plan_digest, operation))
    agent.validate(deployment)
    for step in plan.steps:
        agent.check_current(deployment)
        local_id = "local-" + uuid4().hex
        agent.ledger.intents[operation, step.step_id] = {"digest": step.input_digest, "grant_id": local_id}
        revision = plan.expected_state.environment_revision + 1
        if fault and step.kind == "service_update":
            # 只撤下本次安装的前端标签，使 Docker 真正拒绝创建容器。
            tag = plan.step_inputs["service_update"]["local_tags"]["frontend"]
            spare = tag + "-held"
            agent.docker.command("image", "tag", tag, spare)
            agent.docker.command("image", "rm", tag)
            try:
                outcome = agent.execute(deployment, step, revision, grant_id=local_id)
                assert outcome["status"] == "failed_known" and agent.query(deployment, step) == outcome
            finally:
                agent.docker.command("image", "tag", spare, tag)
                agent.docker.command("image", "rm", spare)
            state = agent.last_state
            assert state.release_id is None and not state.unregistered_resources
            assert set(state.services) == {"postgres", "backend"}
            assert state.services["backend"].operation_id == operation
            print("Docker 拒绝创建前端，后端已更新，原操作查询确认更新失败", operation)
            return state
        result = agent.execute(deployment, step, revision, grant_id=local_id)
        if step.kind == "database_migrate":
            if fault:
                del result  # 丢弃提交后的整个结果，只允许走原操作查询。
                result = agent.query(deployment, step)
                print("丢弃迁移响应后查询原操作", operation, result["status"])
            assert result["database_operation_id"] == operation and result["database_input_digest"] == step.input_digest
            assert tuple(result["database_postchecks"]) == local.POSTCHECKS
        assert result["status"] == "succeeded" and not agent.last_state.unregistered_resources, step.step_id
    assert step.kind == "health_verify" and agent.last_state.release_id == plan.release_id
    start, finish = (datetime.fromisoformat(result[key]) for key in ("health_started_at", "health_finished_at"))
    assert (finish - start).total_seconds() >= 30 and result["health_samples"] >= 2
    print(operation, agent.last_state.database_revision, start.isoformat(), finish.isoformat(),
        "采样次数", result["health_samples"])
    return agent.last_state


def scenario(agent, deploy, versions, fault):
    original, upgrade, later = versions
    first = deploy(original, EnvironmentState(environment_revision=0))
    namespace = first.plan.binding.namespace
    initial = run_steps(agent, first)
    assert initial.database_revision == REFERENCE_HEAD and request("/api/notes") == []
    notes = [request("/api/notes", {"title": title, "body": f"升级前写入的第 {i} 条便签"}, 201)
        for i, title in enumerate(("同名便签", "同名便签", "计划"), 1)]
    assert request("/api/notes") == notes
    database = agent.docker.inspect(namespace + "-postgres")["Id"]
    target = deploy(upgrade, initial)
    state = run_steps(agent, target, fault=fault)
    facts = database_facts(agent.docker, namespace)
    if fault:
        backend = agent.docker.inspect(namespace + "-backend")["Id"]
        repair = deploy(upgrade, state, recovery_of=target.operation_id)
        assert [step.kind for step in repair.plan.steps] == ["approved_compensation", "health_verify"]
        assert repair.plan.step_inputs["service_update"]["downtime_services"] == ["frontend"]
        state = run_steps(agent, repair)
        assert agent.docker.inspect(namespace + "-backend")["Id"] == backend
        assert state.services["backend"].operation_id == target.operation_id
        assert state.services["frontend"].operation_id == repair.operation_id
        assert database_facts(agent.docker, namespace) == facts
    assert b" 0003</title>" in request("/") and request("/api/notes") == notes
    notes.append(request("/api/notes", {"title": "升级后", "body": "继续写入"}, 201))
    if fault:
        run_steps(agent, deploy(later, state))
        assert b" 0003-r2</title>" in request("/")
    assert request("/api/notes") == notes and agent.docker.inspect(namespace + "-postgres")["Id"] == database
    assert database_facts(agent.docker, namespace) == facts
    print("数据库版本、版本行事务号和标题索引 OID", *facts, "便签数", len(notes))


def exercise(directory, store, versions, fault):
    identity = uuid4().hex
    binding = EnvironmentBinding(binding_id=identity, installation_id=identity, namespace="ch-" + identity,
        project_id="local-notes", environment_id=identity, target_id="local-wsl")
    print("故障恢复" if fault else "正常升级", binding.namespace)
    directory.mkdir(mode=0o700)
    group = Obj(unit="p4" + identity + ".slice", socket="/var/run/docker.sock", binding=identity)
    docker = local._RunnerDocker(directory / "docker", group)
    resources = LocalResources(directory, docker, binding)
    operations, intents, tags = {}, {}, set()

    def deploy(artifacts, state, **kwargs):
        deployment = recipe(binding, artifacts, state, **kwargs)
        operations[deployment.operation_id] = deployment
        tags.update(deployment.plan.step_inputs["service_update"]["local_tags"].values())
        return deployment

    with closing(sqlite3.connect(":memory:")) as db:
        db.row_factory = sqlite3.Row
        db.execute("CREATE TABLE operations(id TEXT PRIMARY KEY, digest TEXT, payload TEXT)")
        ledger = Obj(directory=directory, db=db, intents=intents, step=lambda op, step: intents.get((op, step)))
        agent = local._LocalBackend(ledger, docker, resources, store)
        agent.loopback = loopback.FrontendLoopback()
        try:
            # 本机配方没有 Hub 的 RemotePlan。仅替换历史计划的读取，容器归属仍由 observe 核对。
            with patch.object(observations, "RemotePlan", Obj(model_validate_json=operations.__getitem__)):
                scenario(agent, deploy, versions, fault)
        finally:
            agent.loopback.close()
            if operations:
                first = next(iter(operations.values()))
                local._cleanup(docker, first)
                for tag in tags - set(first.plan.step_inputs["service_update"]["local_tags"].values()):
                    docker.api("DELETE", "/images/" + quote(tag, safe=""), expected=(200, 404))
                print("已清理", binding.namespace)


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("请启用 Python 断言")
    with TemporaryDirectory(prefix="cloudhelm-p4-notes-") as work:
        root = Path(work)
        docker = local.Docker(root / "docker")
        with socket.socket() as check:
            check.bind(_LOOPBACK)
        with ArtifactStore(root) as store:
            versions = prepare(docker, store, root)
            for artifacts in versions:
                print("镜像", *(item.manifest_digest[7:19] for item in artifacts))
            exercise(root / "normal", store, versions, False)
            exercise(root / "recovery", store, versions, True)
