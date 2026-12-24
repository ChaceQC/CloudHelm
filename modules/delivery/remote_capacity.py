"""目标机多环境容量统计与原子预留（包含未结束替换的新旧配置最大值与已保留磁盘）。"""

import hashlib

from sqlalchemy import select, text

from modules.collaboration.errors import TaskBoundaryError
from modules.delivery.deployment_store import read_object
from modules.delivery.deployment_tables import deployment_closeouts, environment_bindings, environment_revisions
from packages.contracts.p0.resource_contracts import ResourceVector, vector_max, vector_sum
from packages.contracts.p1.delivery_records import TargetRegistration


def _binding_occupied_resources(connection, row) -> ResourceVector:
    previous = ResourceVector()
    if row["config_revision_id"] is not None:
        previous = read_object(
            connection, row["project_id"], "configuration", row["config_revision_id"],
        ).value.resources
    retained = connection.execute(select(deployment_closeouts.c.operation_id).where(
        deployment_closeouts.c.project_id == row["project_id"],
        deployment_closeouts.c.value_json["binding_id"].astext == row["binding_id"],
    ).limit(65)).scalars().all()
    if len(retained) > 64:
        raise TaskBoundaryError("remote_target_capacity_scope_exceeded")
    for operation in retained:
        closeout = read_object(connection, row["project_id"], "closeout", operation).value
        previous = vector_max(previous, closeout.retained_resources)
    # 存在未结束的替换操作时，保守按旧版本与新版本的逐项最大值计费。
    if row["active_operation_id"]:
        active_plan_id = connection.scalar(select(environment_revisions.c.plan_id).where(
            environment_revisions.c.operation_id == row["active_operation_id"],
        ))
        if active_plan_id is not None:
            active_plan = read_object(connection, row["project_id"], "plan", active_plan_id).value
            previous = vector_max(previous, active_plan.configuration.resources)
            if active_plan.expected_state.config_revision_id:
                old = read_object(
                    connection,
                    row["project_id"],
                    "configuration",
                    active_plan.expected_state.config_revision_id,
                ).value.resources
                previous = vector_max(previous, old)
    return previous


def _installation_bindings(connection, installation_id: str):
    rows = connection.execute(select(environment_bindings).where(
        environment_bindings.c.value_json["installation_id"].astext == installation_id,
    ).limit(65)).mappings().all()
    if len(rows) > 64:
        raise TaskBoundaryError("remote_target_capacity_scope_exceeded")
    return rows


def occupied_target_capacity(
    connection,
    *,
    target: TargetRegistration,
    exclude_binding_id: str | None = None,
) -> ResourceVector:
    """只读统计同一 installation_id 下除 exclude_binding_id 外所有活跃或保留环境的已占资源总和。"""
    occupied = [
        _binding_occupied_resources(connection, row)
        for row in _installation_bindings(connection, target.installation_id)
        if exclude_binding_id is None or row["binding_id"] != exclude_binding_id
    ]
    return vector_sum(tuple(occupied)) if occupied else ResourceVector()


def remaining_target_capacity(
    connection,
    *,
    target: TargetRegistration,
    exclude_binding_id: str | None = None,
) -> ResourceVector:
    """只读查询目标节点扣除其他活跃/保留环境占用后的剩余可用容量。"""
    occupied = occupied_target_capacity(
        connection,
        target=target,
        exclude_binding_id=exclude_binding_id,
    )
    return ResourceVector(**{
        name: max(0, getattr(target.capacity, name) - getattr(occupied, name))
        for name in ResourceVector.model_fields
    })


def reserve_target_capacity(connection, plan, target):
    key = int.from_bytes(
        hashlib.sha256(("cloudhelm:delivery-capacity:" + target.installation_id).encode("utf-8")).digest()[:8],
        "big",
        signed=True,
    )
    connection.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": key})
    rows = _installation_bindings(connection, target.installation_id)
    occupied = []
    for row in rows:
        previous = _binding_occupied_resources(connection, row)
        if row["binding_id"] == plan.binding.binding_id:
            previous = vector_max(previous, plan.configuration.resources)
        occupied.append(previous)
    total = vector_sum(tuple(occupied)) if occupied else ResourceVector()
    if any(getattr(total, name) > getattr(target.capacity, name) for name in ResourceVector.model_fields):
        raise TaskBoundaryError("remote_target_capacity_unavailable")
