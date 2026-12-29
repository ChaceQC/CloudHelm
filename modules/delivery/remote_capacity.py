"""同一宿主上的部署和 Runner 共用整机容量，每个安装还要遵守自己的配额。"""

from sqlalchemy import select

from modules.common.errors import TaskBoundaryError
from modules.delivery.deployment_store import read_object
from modules.delivery.deployment_tables import (
    delivery_targets, deployment_closeouts, environment_bindings, environment_revisions, target_observations,
)
from modules.execution.tables import live_in_pool, resource_pools, resource_reservations
from packages.contracts.deployments.records import TargetRegistration
from packages.contracts.execution.protocol import PoolRegistration
from packages.contracts.execution.resources import ResourceVector, vector_max, vector_sum, verified_host_capacity

_PHYSICAL_RESOURCE_KEYS = ("memory_mib", "cpu_millicores", "disk_bytes", "pids")


def _physical_vector(vector: ResourceVector) -> ResourceVector:
    return ResourceVector(
        memory_mib=vector.memory_mib,
        cpu_millicores=vector.cpu_millicores,
        disk_bytes=vector.disk_bytes,
        pids=vector.pids,
    )


def target_hard_limits(connection, target: TargetRegistration) -> ResourceVector | None:
    """返回单安装专用节点的固定硬上限；共享容量节点返回 None。"""
    if target.hard_limits is not None:
        return _physical_vector(target.hard_limits)
    if connection is None:
        return None
    registration = connection.scalar(
        select(resource_pools.c.registration_json).where(
            resource_pools.c.physical_host_id == target.physical_host_id,
        )
    )
    if registration is None:
        return None
    pool = PoolRegistration.model_validate(registration).pool
    if pool.group_limits_evidence_ref == f"ssh-limits-{target.installation_id}":
        return _physical_vector(target.capacity)
    return None


def recommended_target_resources(
    connection,
    target: TargetRegistration,
    *,
    available: ResourceVector | None = None,
) -> ResourceVector:
    """计算目标节点的推荐默认资源配额；单安装专用节点优先对齐节点硬上限。"""
    limits = target_hard_limits(connection, target)
    if limits is not None:
        return limits
    source = available if available is not None else target.capacity
    return ResourceVector(
        memory_mib=source.memory_mib if source.memory_mib > 0 else target.capacity.memory_mib,
        cpu_millicores=source.cpu_millicores if source.cpu_millicores > 0 else target.capacity.cpu_millicores,
        disk_bytes=source.disk_bytes if source.disk_bytes > 0 else target.capacity.disk_bytes,
        pids=source.pids if source.pids > 0 else target.capacity.pids,
    )


def check_target_hard_limits(connection, resources: ResourceVector, target: TargetRegistration) -> None:
    """单安装专用节点要求部署申请配额不能低于节点的固定磁盘和内核硬上限。"""
    limits = target_hard_limits(connection, target)
    if limits is None:
        return
    if resources.disk_bytes < limits.disk_bytes:
        raise TaskBoundaryError("remote_disk_hard_limit_exceeds_reservation", status_code=422)
    if (
        resources.cpu_millicores < limits.cpu_millicores
        or resources.memory_mib < limits.memory_mib
        or resources.pids < limits.pids
    ):
        raise TaskBoundaryError("remote_kernel_limit_exceeds_reservation", status_code=422)


def resources_meet_hard_limits(resources: ResourceVector | None, limits: ResourceVector | None) -> bool:
    if resources is None:
        return False
    if limits is None:
        return True
    return all(getattr(resources, key) >= getattr(limits, key) for key in _PHYSICAL_RESOURCE_KEYS)


def _binding_occupied_resources(connection, row) -> ResourceVector:
    previous = ResourceVector()
    confirmed_config_id = row["confirmed_config_revision_id"]
    if confirmed_config_id is not None:
        previous = read_object(
            connection, row["project_id"], "configuration", confirmed_config_id,
        ).value.resources
    elif row["confirmed_plan_id"] is not None:
        confirmed_plan = read_object(connection, row["project_id"], "plan", row["confirmed_plan_id"]).value
        previous = vector_max(previous, confirmed_plan.configuration.resources)
        for revision in {
            confirmed_plan.expected_state.config_revision_id,
            *(service.config_revision_id for service in confirmed_plan.expected_state.services.values()),
        } - {None}:
            old = read_object(connection, row["project_id"], "configuration", revision).value.resources
            previous = vector_max(previous, old)
    retained = connection.execute(select(deployment_closeouts.c.operation_id).where(
        deployment_closeouts.c.project_id == row["project_id"],
        deployment_closeouts.c.value_json["binding_id"].astext == row["binding_id"],
    ).limit(65)).scalars().all()
    if len(retained) > 64:
        raise TaskBoundaryError("remote_target_capacity_scope_exceeded")
    for operation in retained:
        closeout = read_object(connection, row["project_id"], "closeout", operation).value
        previous = vector_max(previous, closeout.retained_resources)
    # 同一环境在原资源组内替换。进行中操作或部分更新后恢复时，按已确认配置与目标计划取较大值。
    if row["active_operation_id"]:
        active_plan_id = row["target_plan_id"] or connection.scalar(select(environment_revisions.c.plan_id).where(
            environment_revisions.c.operation_id == row["active_operation_id"],
        ))
        if active_plan_id is None:
            raise TaskBoundaryError("resource_environment_or_unknown_occupancy_unverified")
        active_plan = read_object(connection, row["project_id"], "plan", active_plan_id).value
        previous = vector_max(previous, active_plan.configuration.resources)
        state = active_plan.expected_state
        extra_configs = {
            row["target_config_revision_id"],
            state.config_revision_id,
            *(service.config_revision_id for service in state.services.values()),
        }
        for revision in extra_configs - {None, confirmed_config_id}:
            old = read_object(connection, row["project_id"], "configuration", revision).value.resources
            previous = vector_max(previous, old)
    return previous


def deployed_on_host(connection, physical_host_id, *, exclude_binding_id=None, plan=None) -> dict[str, ResourceVector]:
    """一个安装可供多个项目使用。按环境逐个相加，每个安装只统计一次。"""
    targets = delivery_targets.c
    installations = select(targets.installation_id).where(targets.physical_host_id == physical_host_id)
    observed = target_observations.c
    unknown = select(observed.value_json["state"]["unregistered_resources"]).where(
        observed.binding_id == environment_bindings.c.binding_id,
    ).order_by(observed.observed_at.desc(), observed.observation_id.desc()).limit(1).scalar_subquery()
    rows = connection.execute(select(environment_bindings, unknown.label("unknown")).where(
        environment_bindings.c.value_json["installation_id"].astext.in_(installations),
    )).mappings()
    occupied = {}
    for row in rows:
        if any(item.startswith("unregistered-") for item in row["unknown"] or ()):
            raise TaskBoundaryError("resource_environment_or_unknown_occupancy_unverified")
        if row["binding_id"] == exclude_binding_id:
            continue
        groups = occupied.setdefault(row["value_json"]["installation_id"], [])
        if len(groups) >= 64:
            raise TaskBoundaryError("remote_target_capacity_scope_exceeded")
        previous = _binding_occupied_resources(connection, row)
        if plan is not None and row["binding_id"] == plan.binding.binding_id:
            previous = vector_max(previous, plan.configuration.resources)
        groups.append(previous)
    return {key: vector_sum(tuple(groups)) for key, groups in occupied.items()}


def remaining_target_capacity(
    connection,
    *,
    target: TargetRegistration,
    exclude_binding_id: str | None = None,
) -> ResourceVector:
    """编辑当前环境时可复用本组的额度，其他环境和 Runner 的占用仍需扣除。"""
    return target_capacity(connection, target, exclude_binding_id=exclude_binding_id)[1]


def reserve_target_capacity(connection, plan, target):
    """取得与 Runner 相同的行锁，调用方在本事务内用 begin_deployment 登记占用。"""
    target_capacity(connection, target, plan=plan)


def target_capacity(connection, target, *, exclude_binding_id=None, plan=None) -> tuple[ResourceVector, ResourceVector]:
    """返回本安装已占资源和可分配余量。申请步骤许可时把本次计划计入占用。"""
    query = select(resource_pools.c.registration_json).where(
        resource_pools.c.physical_host_id == target.physical_host_id,
    )
    registration = connection.scalar(query.with_for_update() if plan is not None else query)
    if registration is None:
        raise TaskBoundaryError("resource_pool_not_registered")
    pool = PoolRegistration.model_validate(registration).pool
    try:
        capacity = verified_host_capacity(pool)
    except ValueError as error:
        raise TaskBoundaryError(str(error)) from None

    occupied = deployed_on_host(connection, pool.physical_host_id, exclude_binding_id=exclude_binding_id, plan=plan)
    local = occupied.get(target.installation_id, ResourceVector())
    runners = connection.scalars(select(resource_reservations.c.allocation_json["accounted_vector"]).where(
        live_in_pool(pool.host_resource_pool_id),
    ))
    runner_vectors = tuple(ResourceVector.model_validate(value) for value in runners)
    total = vector_sum((*occupied.values(), pool.unknown_occupancy_upper_bound, *runner_vectors))
    remaining = {
        name: min(getattr(target.capacity, name) - getattr(local, name),
                  getattr(capacity, name) - getattr(total, name))
        for name in ResourceVector.model_fields
    }
    runner_cpu = sum(rv.cpu_millicores for rv in runner_vectors)
    host_cpu_budget = capacity.cpu_millicores - pool.unknown_occupancy_upper_bound.cpu_millicores - runner_cpu
    if plan is None:
        remaining["cpu_millicores"] = min(target.capacity.cpu_millicores, host_cpu_budget)
    else:
        plan_cpu = plan.configuration.resources.cpu_millicores
        remaining["cpu_millicores"] = min(target.capacity.cpu_millicores - plan_cpu, host_cpu_budget - plan_cpu)
    if plan is not None and any(value < 0 for value in remaining.values()):
        raise TaskBoundaryError("remote_target_capacity_unavailable")
    return local, ResourceVector(**{name: max(0, value) for name, value in remaining.items()})
