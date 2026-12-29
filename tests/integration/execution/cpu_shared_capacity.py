"""验证远端部署 CPU 同机时间片共享复用，同时内存、磁盘与进程数严格累加扣减。"""

from contextlib import ExitStack
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest import TestCase

from sqlalchemy import insert, update

from database.commands import get_by_id
from database.connection import create_engine_from_settings
from database.uow import UnitOfWork
from modules.common.errors import TaskBoundaryError
from modules.delivery.deployment_tables import environment_bindings, environment_configs
from modules.delivery.environment_commands import create_environment
from modules.delivery.remote_capacity import remaining_target_capacity, reserve_target_capacity, target_capacity
from modules.delivery.target_facts import collect_target_registration, register_target
from modules.execution.commands import _reserve_group
from modules.execution.operation_index import register_operation
from modules.execution.registry import register_pool_in_uow, register_runner_in_uow
from modules.projects.commands import ProjectApplication
from packages.contracts.common.primitives import delivery_digest
from packages.contracts.deployments.records import EnvironmentConfigRevision, TargetRegistration
from packages.contracts.deployments.requests import CreateEnvironmentRequest
from packages.contracts.execution.protocol import ReserveResourcesRequest, resource_request_digest
from packages.contracts.execution.resources import ResourceVector
from packages.contracts.projects.settings import CreateProjectApiRequest
from tests.fixtures.hub import isolated_hub, services
from tests.fixtures.runner import configuration, request

GIB = 1024**3
HOST_CAPACITY = ResourceVector(cpu_millicores=6000, memory_mib=16384, disk_bytes=40 * GIB, pids=4096)
INSTALL_CAPACITY = HOST_CAPACITY.model_copy(update={"cpu_millicores": 2000})
ENV_QUOTA = ResourceVector(cpu_millicores=2000, memory_mib=2048, disk_bytes=4 * GIB, pids=256)
CHECK = TestCase()


def _setup_environment(uow, project, host, *, confirmed: bool):
    db, name = uow.connection, project.project_id
    target = TargetRegistration(
        target_id=name,
        installation_id="installation-" + name,
        physical_host_id=host,
        executor_instance="remote-" + name,
        generation=1,
        docker_identity_kind="oci_config",
        supported_steps=("artifact_prepare",),
        capacity=INSTALL_CAPACITY,
    )
    register_target(uow, name, collect_target_registration(SimpleNamespace(read_registration=lambda: target)))
    binding = create_environment(
        SimpleNamespace(uow=uow, project_id=name),
        CreateEnvironmentRequest(environment_id=name, target_id=name, installation_id=target.installation_id),
    ).value
    revision = EnvironmentConfigRevision(
        binding_id=binding.binding_id,
        revision=1,
        configuration={"config_revision_id": name},
        parameter_contract_digest=delivery_digest(name),
        resources=ENV_QUOTA,
    )
    original = get_by_id(db, project.command_id)
    db.execute(insert(environment_configs).values(
        config_revision_id=name,
        project_id=name,
        command_id=project.command_id,
        authorization_decision_id=original.authorization_decision_id,
        digest=delivery_digest(revision),
        value_json=revision.model_dump(mode="json"),
    ))
    if confirmed:
        db.execute(update(environment_bindings).where(
            environment_bindings.c.binding_id == binding.binding_id,
        ).values(confirmed_config_revision_id=name))
    return target, SimpleNamespace(binding=binding, configuration=revision)


def _plan_with_resources(plan, **updates):
    return SimpleNamespace(
        binding=plan.binding,
        configuration=plan.configuration.model_copy(
            update={"resources": plan.configuration.resources.model_copy(update=updates)},
        ),
    )


def _reserve_runner(uow, runner, project, key, vector: ResourceVector):
    job = request(key, SimpleNamespace(registration=runner)).model_copy(update={
        "accounted_vector": vector,
        "request_vector": vector,
        "hard_limits": vector,
    })
    body = ReserveResourcesRequest(
        operation_request_digest=delivery_digest(key),
        expires_at_utc=datetime.now(UTC) + timedelta(minutes=5),
        resources=job.model_copy(update={"request_digest": resource_request_digest(job)}),
    )
    return _reserve_group(uow, {}, project.command_id, body)


def check(hub, admin):
    projects = ProjectApplication(hub.api.normal)
    env1, env2, env3, env4 = (
        projects.create_project(hub.actor, CreateProjectApiRequest(project_id=name, name=name),
                                idempotency_key=name).body
        for name in ("env1", "env2", "env3", "env4")
    )
    entry = configuration().registrations[0]
    pool = entry.pool.pool.model_copy(update={
        "configured_budget": HOST_CAPACITY,
        "measured_allocatable_capacity": HOST_CAPACITY,
        "unknown_occupancy_upper_bound": ResourceVector(),
    })
    runner = entry.runner.model_copy(update={"maximum": HOST_CAPACITY})

    with UnitOfWork(admin) as uow:
        register_pool_in_uow(uow, entry.pool.model_copy(update={"pool": pool}))
        register_runner_in_uow(uow, runner)
        target1, _ = _setup_environment(uow, env1, pool.physical_host_id, confirmed=True)
        _setup_environment(uow, env2, pool.physical_host_id, confirmed=True)
        _setup_environment(uow, env3, pool.physical_host_id, confirmed=True)
        target4, plan4 = _setup_environment(uow, env4, pool.physical_host_id, confirmed=False)
        for key in ("build-ok", "build-oom"):
            register_operation(
                uow.connection,
                project_id=env4.project_id,
                operation_id="op-" + key,
                kind="build",
                owner_kind="project",
                owner_id=env4.project_id,
                command_id=env4.command_id,
                record_id=key,
                authorization_action="operation.request",
                request_digest=delivery_digest(key),
                input_version="1",
            )

    target4_wide = target4.model_copy(update={"capacity": HOST_CAPACITY.model_copy(update={"cpu_millicores": 8000})})

    with hub.api.normal.connect() as db:
        local1, _ = target_capacity(db, target1)
        assert local1 == ENV_QUOTA

        available = remaining_target_capacity(db, target=target4)
        assert available.cpu_millicores == 2000
        assert available.memory_mib == 10240
        assert available.disk_bytes == 28 * GIB
        assert available.pids == 3328
        assert remaining_target_capacity(db, target=target4_wide).cpu_millicores == 6000

        # 超过单安装 2 核上限（3000m > 2000m）仍被拒绝
        with CHECK.assertRaisesRegex(TaskBoundaryError, "remote_target_capacity_unavailable"):
            reserve_target_capacity(db, _plan_with_resources(plan4, cpu_millicores=3000), target4)
        # 超过 6 核物理机上限（7000m > 6000m）仍被拒绝
        with CHECK.assertRaisesRegex(TaskBoundaryError, "remote_target_capacity_unavailable"):
            reserve_target_capacity(db, _plan_with_resources(plan4, cpu_millicores=7000), target4_wide)
        # 内存超过剩余 10240 MiB 仍被拒绝
        with CHECK.assertRaisesRegex(TaskBoundaryError, "remote_target_capacity_unavailable"):
            reserve_target_capacity(db, _plan_with_resources(plan4, memory_mib=12288), target4)

    # 第 4 个环境申请 2核 / 2GiB / 4GiB / 256 成功，4 环境 CPU 上限总和达 8000m > 6000m
    with UnitOfWork(hub.api.normal) as uow:
        reserve_target_capacity(uow.connection, plan4, target4)
        uow.connection.execute(update(environment_bindings).where(
            environment_bindings.c.binding_id == plan4.binding.binding_id,
        ).values(confirmed_config_revision_id=env4.project_id))

    with hub.api.normal.connect() as db:
        local4, rem4 = target_capacity(db, target4)
        assert local4 == ENV_QUOTA
        assert rem4.cpu_millicores == 2000
        assert rem4.memory_mib == 8192

    # 4 个环境总 CPU 上限已达 8000m > 6000m，同机 Runner 在内存未超时仍可准入
    runner_ok = ResourceVector(cpu_millicores=2000, memory_mib=2048, disk_bytes=2 * GIB, pids=256)
    with UnitOfWork(hub.api.normal) as uow:
        allocation = _reserve_runner(uow, runner, env4, "build-ok", runner_ok)
        assert allocation.state == "reserved"

    # 活跃 Runner 占去 2000m CPU 与 2048 MiB 内存后，宿主机 CPU 上界与剩余内存同步扣减
    with hub.api.normal.connect() as db:
        assert remaining_target_capacity(db, target=target4_wide).cpu_millicores == 4000
        assert remaining_target_capacity(db, target=target4).memory_mib == 6144

    # 同机 Runner 申请内存超过剩余 6144 MiB 时仍报 shared_host_capacity_exceeded
    runner_oom = ResourceVector(cpu_millicores=1000, memory_mib=8192, disk_bytes=GIB, pids=128)
    with UnitOfWork(hub.api.normal) as uow:
        with CHECK.assertRaisesRegex(ValueError, "shared_host_capacity_exceeded"):
            _reserve_runner(uow, runner, env4, "build-oom", runner_oom)

    print("远端部署 CPU 同机共享复用、单安装/物理机 CPU 上限拦截、内存严格扣减与同机 Runner 准入均通过。")


if __name__ == "__main__":
    with isolated_hub() as source, services(*source) as current, ExitStack() as cleanup:
        maintenance = create_engine_from_settings(source[0].settings("migrator"), purpose="maintenance")
        cleanup.callback(maintenance.dispose)
        check(current, maintenance)
