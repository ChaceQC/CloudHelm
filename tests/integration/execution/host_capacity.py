"""RUN-05。在临时 PostgreSQL 中让两个项目的部署与构建竞争同一台 8 GiB 宿主。"""

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from datetime import UTC, datetime, timedelta
from queue import Queue
from time import monotonic, sleep
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock

from sqlalchemy import func, insert, select, update

from database.commands import get_by_id
from database.connection import create_engine_from_settings
from database.uow import UnitOfWork
from modules.collaboration.errors import TaskBoundaryError
from modules.delivery.deployment_tables import (
    deployment_closeouts, environment_bindings, environment_configs, target_observations,
)
from modules.delivery.environment_commands import create_environment
from packages.contracts.common.primitives import delivery_digest
from modules.delivery.remote_capacity import remaining_target_capacity, reserve_target_capacity, target_capacity
from modules.delivery.target_facts import collect_target_registration, register_target
from modules.execution.application import ResourceApplication
from modules.execution.commands import _reserve_group
from modules.execution.dispatch import ResourceDispatcher
from modules.execution.operation_index import register_operation
from modules.execution.registry import register_pool_in_uow, register_runner_in_uow
from modules.projects.commands import ProjectApplication
from packages.contracts.deployments.closeout import DeploymentCloseout
from packages.contracts.deployments.records import EnvironmentConfigRevision, TargetObservation, TargetRegistration
from packages.contracts.deployments.requests import CreateEnvironmentRequest
from packages.contracts.execution.protocol import ExecutorReceipt, ReserveResourcesRequest, resource_request_digest
from packages.contracts.execution.resources import ResourceVector
from packages.contracts.projects.settings import CreateProjectApiRequest
from tests.contracts.rules.resources import run_checks
from tests.fixtures.runner import configuration, request
from tests.fixtures.hub import isolated_hub, services

GIB = 1024**3
CAPACITY = ResourceVector(memory_mib=8192, cpu_millicores=8000, disk_bytes=8 * GIB, pids=1024)
NEEDED = ResourceVector(memory_mib=2048, cpu_millicores=1000, disk_bytes=GIB, pids=128)
CHECK = TestCase()


def compete(engine, first, second, rejection):
    waiting = Queue()

    def contender():
        with UnitOfWork(engine) as uow:
            waiting.put(uow.connection.scalar(select(func.pg_backend_pid())))
            second(uow)

    with ThreadPoolExecutor(max_workers=1) as worker:
        with UnitOfWork(engine) as uow:
            accepted = first(uow)
            result = worker.submit(contender)
            pid = waiting.get(timeout=5)
            deadline = monotonic() + 2
            while not uow.connection.scalar(select(func.pg_blocking_pids(pid))):
                assert monotonic() < deadline and not result.done(), "第二个申请没有等待宿主资源池锁"
                sleep(0.01)
        with CHECK.assertRaisesRegex(ValueError, rejection):
            result.result()
        return accepted


def setup_environment(uow, project, host, memory):
    db, name = uow.connection, project.project_id
    target = TargetRegistration(target_id=name, installation_id="installation-" + name,
        physical_host_id=host, executor_instance="remote-" + name, generation=1, docker_identity_kind="oci_config",
        supported_steps=("artifact_prepare",), capacity=CAPACITY)
    register_target(uow, name, collect_target_registration(SimpleNamespace(read_registration=lambda: target)))
    binding = create_environment(SimpleNamespace(uow=uow, project_id=name), CreateEnvironmentRequest(
        environment_id=name, target_id=name, installation_id=target.installation_id,
    )).value
    revision = EnvironmentConfigRevision(binding_id=binding.binding_id, revision=1,
        configuration={"config_revision_id": name}, parameter_contract_digest=delivery_digest(name),
        resources=NEEDED.model_copy(update={"memory_mib": memory}))
    original = get_by_id(db, project.command_id)
    db.execute(insert(environment_configs).values(config_revision_id=name, project_id=name,
        command_id=project.command_id, authorization_decision_id=original.authorization_decision_id,
        digest=delivery_digest(revision), value_json=revision.model_dump(mode="json")))
    return target, SimpleNamespace(binding=binding, configuration=revision)


def check_retained(admin, online, old, live, deploy, build):
    with UnitOfWork(admin) as uow:
        db = uow.connection
        identity = dict(binding_id=live.binding.binding_id, target_id=old.target_id, installation_id=old.installation_id)
        now = datetime.now(UTC)
        retained = DeploymentCloseout(**identity, operation_id="retained", plan_id="previous",
            plan_digest=delivery_digest("previous"), receipt_digest=delivery_digest("stopped"),
            retained_resources=ResourceVector(disk_bytes=2 * GIB), environment_revision=1,
            closed_by_user_id="owner", closed_at=now)
        db.execute(insert(deployment_closeouts).values(operation_id=retained.operation_id,
            project_id=online.project_id, command_id=online.command_id,
            authorization_decision_id=get_by_id(db, online.command_id).authorization_decision_id,
            digest=delivery_digest(retained), value_json=retained.model_dump(mode="json")))
        # 原文件系统保留了 2 GiB，当前配置的 1 GiB 包含在内。
        local, available = target_capacity(db, old)
        assert local.disk_bytes == 2 * GIB and available.disk_bytes == 4 * GIB
        unexpected = TargetObservation(**identity, observation_id="untracked", executor_instance=old.executor_instance,
            generation=old.generation, reconciled=False, observed_at=now,
            state={"environment_revision": 1, "unregistered_resources": ["unregistered-container"]})
        db.execute(insert(target_observations).values(observation_id=unexpected.observation_id,
            binding_id=unexpected.binding_id, digest=delivery_digest(unexpected),
            value_json=unexpected.model_dump(mode="json"), observed_at=now))
        for submit in (deploy, build):
            with CHECK.assertRaisesRegex(TaskBoundaryError, "resource_environment_or_unknown_occupancy_unverified"):
                submit(uow)


def check(hub, admin):
    assert all(run_checks().values())
    projects = ProjectApplication(hub.api.normal)
    online, site = (projects.create_project(hub.actor, CreateProjectApiRequest(project_id=name, name=name),
        idempotency_key=name).body for name in ("online", "site"))
    entry = configuration().registrations[0]
    pool = entry.pool.pool.model_copy(update={
        "configured_budget": CAPACITY.model_copy(update={"memory_mib": 10240}),
        "measured_allocatable_capacity": CAPACITY,
        "unknown_occupancy_upper_bound": ResourceVector(disk_bytes=GIB),
    })
    runner = entry.runner.model_copy(update={"maximum": CAPACITY})
    with UnitOfWork(admin) as uow:
        register_pool_in_uow(uow, entry.pool.model_copy(update={"pool": pool}))
        register_runner_in_uow(uow, runner)
        old, live = setup_environment(uow, online, pool.physical_host_id, 5120)
        target, plan = setup_environment(uow, site, pool.physical_host_id, 2048)
        uow.connection.execute(update(environment_bindings).where(
            environment_bindings.c.binding_id == live.binding.binding_id).values(confirmed_config_revision_id=online.project_id))
        for project in (online, site):
            key = project.project_id
            register_operation(uow.connection, project_id=key, operation_id="op-build-" + key, kind="build",
                owner_kind="project", owner_id=key, command_id=project.command_id, record_id=key,
                authorization_action="operation.request", request_digest=delivery_digest(key), input_version="1")

    def build(uow, project=online):
        key = project.project_id
        job = request("build-" + key, SimpleNamespace(registration=runner)).model_copy(update={
            "accounted_vector": NEEDED, "request_vector": NEEDED, "hard_limits": NEEDED})
        body = ReserveResourcesRequest(operation_request_digest=delivery_digest(key),
            expires_at_utc=datetime.now(UTC) + timedelta(minutes=5),
            resources=job.model_copy(update={"request_digest": resource_request_digest(job)}))
        return _reserve_group(uow, {}, project.command_id, body)

    def deploy(uow):
        reserve_target_capacity(uow.connection, plan, target)
        # 只验证容量。用与部署登记相同的事务更新环境占用，省去镜像和许可时钟。
        uow.connection.execute(update(environment_bindings).where(
            environment_bindings.c.binding_id == plan.binding.binding_id).values(confirmed_config_revision_id=site.project_id))

    with hub.api.normal.connect() as db:
        available = remaining_target_capacity(db, target=target)
        assert available.memory_mib == 3072 and available.disk_bytes == 6 * GIB
        limited = target.model_copy(update={"capacity": CAPACITY.model_copy(update={"memory_mib": 1024})})
        with CHECK.assertRaisesRegex(TaskBoundaryError, "remote_target_capacity_unavailable"):
            reserve_target_capacity(db, plan, limited)
    accepted = compete(hub.api.normal, build, deploy, "remote_target_capacity_unavailable")
    reservation_id = accepted.identity.reservation_id
    remote = Mock(registration=runner)
    remote.query.side_effect = OSError
    dispatcher = ResourceDispatcher(ResourceApplication(hub.worker.normal, hub.worker.control), remote)
    orphan = dispatcher.reconcile(reservation_id)
    remote.query.assert_called_once_with(reservation_id)
    assert orphan.state == "orphaned" and orphan.accounted_vector == NEEDED
    remote.query.side_effect = None
    remote.query.return_value = None
    assert dispatcher.reconcile(reservation_id) == orphan
    with hub.api.normal.connect() as db:
        assert remaining_target_capacity(db, target=target).memory_mib == 1024
    stopped = ExecutorReceipt(identity=orphan.identity, request_digest=orphan.creation_request_digest,
        sequence=1, state="stopped", process_binding="build-process")
    releasing = dispatcher.reconcile(reservation_id, receipt=stopped)
    assert releasing.state == "releasing" and releasing.accounted_vector == ResourceVector(disk_bytes=GIB)
    assert dispatcher.reconcile(reservation_id) == releasing
    with hub.api.normal.connect() as db:
        available = remaining_target_capacity(db, target=target)
        assert available.memory_mib == 3072 and available.disk_bytes == 5 * GIB
    reclaimed = stopped.model_copy(update={"sequence": 2, "disk_reclaimed": True})
    assert dispatcher.reconcile(reservation_id, receipt=reclaimed).state == "released"
    compete(hub.api.normal, deploy, lambda uow: build(uow, site), "shared_host_capacity_exceeded")
    with hub.api.normal.connect() as db:
        reserve_target_capacity(db, plan, target)
        available = remaining_target_capacity(db, target=old)
        assert available.memory_mib == 1024 and available.disk_bytes == 5 * GIB
    check_retained(admin, online, old, live, deploy, lambda uow: build(uow, site))
    print("同机跨安装竞争的两种次序、安装配额、重复步骤、断连、保留磁盘、回收和未知容器均通过。")


if __name__ == "__main__":
    with isolated_hub() as source, services(*source) as current, ExitStack() as cleanup:
        maintenance = create_engine_from_settings(source[0].settings("migrator"), purpose="maintenance")
        cleanup.callback(maintenance.dispose)
        check(current, maintenance)
