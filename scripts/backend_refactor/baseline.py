"""PRE-02。用 b1413f7 的 Hub 和隔离库复测首页、空闲日志和空目标自动部署。"""

from contextlib import ExitStack, contextmanager
from datetime import UTC, datetime
from importlib import import_module
import os
from tempfile import TemporaryDirectory
from time import perf_counter
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import event, func, select

from database.uow import UnitOfWork
from modules.delivery.autopilot_handlers import register_delivery_autopilot_handlers
from modules.delivery.deployment_application import DeliveryApplication
from modules.delivery.deployment_planning import SUPPORTED_STEPS
from modules.delivery.deployment_tables import deployment_plans
from modules.delivery.target_facts import (
    collect_target_observation, collect_target_registration, register_observation, register_target,
)
from modules.identity.tables import audit_records
from modules.projects.deployment_adoption import create_project_task
from modules.projects.tables import projects
from modules.sync.tables import event_log
from modules.workflow.autopilot import enqueue_autopilot, run_autopilot_job
from packages.contracts.p0.resource_contracts import ResourceVector
from packages.contracts.p1.delivery_records import EnvironmentState, TargetObservation, TargetRegistration
from packages.contracts.p1.delivery_requests import CreateEnvironmentRequest
from packages.contracts.p2.deployment_analysis import CreateProjectTask
from packages.contracts.p2.task_agent import StartTaskAgentRequest
from scripts.p1.check_phase3_universal import _seed_release
from scripts.p1.check_project_writable_paths import create_task
from scripts.p4_sessions_fixture import guard, isolated_hub, services
from scripts.p4_sessions_workspace import engineering

PROJECT = "handbook"


@contextmanager
def measure(hub, label):
    # 这两个路由只用控制连接池。审计计数在另一个池中读取，排除探针自己的 SQL。
    engine = hub.api.control
    audit_count = select(func.count()).select_from(audit_records)
    with hub.api.normal.connect() as db:
        before = db.scalar(audit_count)
    durations = []
    sql_count = 0

    def count_sql(*_):
        nonlocal sql_count
        sql_count += 1

    def begin(connection):
        connection.info["started"] = perf_counter()

    def checkin(_, record):
        durations.append((perf_counter() - record.info.pop("started")) * 1000)

    with ExitStack() as cleanup:
        for name, callback in (("before_cursor_execute", count_sql), ("begin", begin), ("checkin", checkin)):
            event.listen(engine, name, callback)
            cleanup.callback(event.remove, engine, name, callback)
        start = perf_counter()
        yield
        elapsed = perf_counter() - start
    with hub.api.normal.connect() as db:
        added = db.scalar(audit_count) - before
    print(f"{label}  请求 {elapsed:.3f} s，事务 {len(durations)} 次，SQL {sql_count} 条，"
          f"事务累计 {sum(durations):.2f} ms，平均 {sum(durations) / len(durations):.2f} ms，审计新增 {added} 行")


def read_project(hub, worker):
    first = create_task(hub, worker)
    task = hub.tasks.query(hub.actor, first.task.task_id)
    request = StartTaskAgentRequest(**guard(task), work_item_id=task.work_items[0].work_item_id)
    code, run = hub.agents.start(hub.actor, task.task_id, request, idempotency_key="start")
    assert code == 202 and run.state == "queued"

    app = FastAPI()
    app.state.runtime = SimpleNamespace(pools=hub.api, agents=hub.agents, sync_epoch="pre02")
    app.include_router(import_module("services.hub-api.routes_sync").router)
    app.include_router(import_module("services.hub-api.routes_agent").router)
    app.dependency_overrides[import_module("services.hub-api.auth").control_actor] = lambda: hub.actor

    def snapshot(size):
        with measure(hub, f"首页 {size} 个任务"):
            response = client.get(f"/api/projects/{PROJECT}/snapshot")
        assert response.status_code == 200
        data = response.json()
        assert len(data["tasks"]) == size
        return data["project"]["revision"]

    with TestClient(app) as client:
        revision = snapshot(1)
        registry = import_module("services.dev-runner.engineering_registry")
        with patch.object(registry, "EngineeringRegistry", return_value=worker.registry):
            for number in range(2, 9):
                body = CreateProjectTask(
                    title=f"观星手册 {number}", goal="更新静态入口", budget={"amount": "1", "currency": "USD"},
                    expected_project_revision=revision, source_ref=task.declaration.source_ref,
                    resource_policy="project-development", human_test="disabled",
                )
                create_project_task(hub.agents, hub.actor, PROJECT, body, f"task-{number}")
        snapshot(8)
        with measure(hub, "单路空闲日志"):
            response = client.get(f"/api/tasks/{task.task_id}/agent-runs/{run.run_id}/stream")
        assert response.status_code == 200 and response.elapsed.total_seconds() >= 25
        frames = [line for line in response.iter_lines() if line.startswith("event:")]
        assert frames and set(frames) == {"event: status"}


def create_environment(hub, name):
    target = TargetRegistration(
        target_id=f"target-{name}", installation_id=f"inst-{name}", executor_instance=f"exec-{name}",
        physical_host_id=f"host-{name}",
        generation=1, docker_identity_kind="oci_config", supported_steps=SUPPORTED_STEPS,
        capacity=ResourceVector(memory_mib=512, cpu_millicores=1000, disk_bytes=2 * 1024**3, pids=128),
    )
    hub.register_target_hosts(target)
    producer = SimpleNamespace(read_registration=lambda: target)
    with UnitOfWork(hub.api.normal) as uow:
        register_target(uow, PROJECT, collect_target_registration(producer), allow_api_bootstrap=True)
    delivery = DeliveryApplication(hub.api.normal, hub.api.control, enqueue_deployment=None)
    request = CreateEnvironmentRequest(
        environment_id=name, target_id=target.target_id, installation_id=target.installation_id,
    )
    result = delivery.command(hub.actor, PROJECT, request, idempotency_key=name).body
    binding = delivery.query(hub.actor, PROJECT, "environment", result.object_id).value
    producer.read_observation = lambda current: TargetObservation(
        observation_id=f"obs-{name}", binding_id=current.binding_id, target_id=target.target_id,
        installation_id=target.installation_id, executor_instance=target.executor_instance,
        generation=target.generation, reconciled=True, state=EnvironmentState(environment_revision=0),
        observed_at=datetime.now(UTC),
    )
    with UnitOfWork(hub.worker.normal) as uow:
        register_observation(uow, PROJECT, collect_target_observation(producer, binding))
    return result


def empty_targets(hub):
    staging, production = (create_environment(hub, name) for name in ("staging", "production"))
    register_delivery_autopilot_handlers()
    with UnitOfWork(hub.api.normal) as uow:
        defaults = uow.connection.scalar(select(projects.c.default_deployment_binding_ids).where(
            projects.c.project_id == PROJECT))
        assert defaults == []
        manifest = _seed_release(
            uow, project_id=PROJECT, actor=hub.actor, command_id=staging.command_id,
            role_images={"api": ("api", "sha256:" + "1" * 64)}, descriptor=None, with_migrations=False,
            compose_source="""services:
  api:
    build: ./api
    ports: ["127.0.0.1:58291:8000"]
x-cloudhelm:
  contract: cloudhelm.p1.compose-r3
  secret_refs:
    client_cert:
      services: [api]
      kind: file
      target: /etc/app/client.pem
      mode: "0400"
""",
        )
        workflow = enqueue_autopilot(uow, hub.client, "release.prepare_deployments",
                                     manifest.release_id, staging.command_id, "pre02-prepare")
    outcome = run_autopilot_job(hub.worker.normal, hub.worker.control, hub.client, workflow)
    with hub.api.normal.connect() as db:
        missing = db.scalars(select(event_log.c.payload).where(
            event_log.c.event_type == "delivery.config_needed", event_log.c.project_id == PROJECT,
        )).all()
        plans = db.scalar(select(func.count()).select_from(deployment_plans))
    print(f"默认目标 {len(defaults)} 个，缺配置事件 {len(missing)} 条，计划 {plans} 个，"
          f"自动部署准备 {outcome['state']} / {outcome['reason_code']}")
    assert outcome["state"] == "skipped" and outcome["reason_code"] == "deployment_configuration_required"
    assert plans == 0 and len(missing) == 2
    assert {item["binding_id"] for item in missing} == {staging.object_id, production.object_id}
    for item in missing:
        assert item["release_id"] == manifest.release_id
        assert [slot["name"] for slot in item["missing_secret_slots"]] == ["client_cert"]


if __name__ == "__main__":
    with TemporaryDirectory(prefix="ch-pre02-") as root, patch.dict(os.environ, CLOUDHELM_STATE_ROOT=root):
        with isolated_hub() as fixture, services(*fixture) as hub, engineering(hub) as worker:
            read_project(hub, worker)
            empty_targets(hub)
