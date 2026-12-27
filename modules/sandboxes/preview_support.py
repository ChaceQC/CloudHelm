"""正式预览环境与开发构建 Runner 配额支持核验。"""

from __future__ import annotations

from typing import Protocol

from sqlalchemy import select

from database.uow import UnitOfWork
from modules.execution.resource_envelopes import ENVELOPE, PREVIEW_ENVELOPE
from modules.execution.tables import resource_pools, resource_runners
from packages.contracts.execution.protocol import (
    DEVELOPMENT_BACKEND,
    PoolRegistration,
    RunnerRegistration,
    STORAGE_BACKEND,
)
from packages.contracts.execution.resources import ResourceVector
from packages.contracts.execution.storage import DevelopmentStorageRef
from packages.contracts.sandboxes.preview_policy import check_client_route
from packages.contracts.tasks.work_items import WorkItemCapability


class EngineeringRegistrationLike(Protocol):
    """控制面校验本地工程安装登记时所需的最小字段协议。"""

    scope: str
    storage: DevelopmentStorageRef
    resource_runner_id: str | None
    storage_runner_id: str | None
    storage_owner_reservation_id: str | None


def registered_preview_runner(
    uow: UnitOfWork,
    registration: EngineeringRegistrationLike | None,
) -> tuple[RunnerRegistration, PoolRegistration] | None:
    """查询当前工程安装绑定的开发进程 Runner 与同池存储 Runner。"""
    if registration is None or registration.resource_runner_id is None:
        return None
    rows = uow.connection.execute(select(
        resource_runners.c.executor_instance_id,
        resource_runners.c.registration_json,
        resource_pools.c.registration_json.label("pool_json"),
    ).select_from(resource_runners.join(resource_pools)).where(resource_runners.c.executor_instance_id.in_(
        (registration.resource_runner_id, registration.storage_runner_id),
    ))).mappings()
    registered = {row["executor_instance_id"]: row for row in rows}
    process_row = registered.get(registration.resource_runner_id)
    storage_row = registered.get(registration.storage_runner_id)
    if process_row is None or storage_row is None:
        return None
    process = RunnerRegistration.model_validate(process_row["registration_json"])
    storage = RunnerRegistration.model_validate(storage_row["registration_json"])
    pool = PoolRegistration.model_validate(process_row["pool_json"])
    if (process.backend != DEVELOPMENT_BACKEND or storage.backend != STORAGE_BACKEND
            or process.storage != registration.storage or storage.storage != registration.storage
            or process.storage_owner_reservation_id != registration.storage_owner_reservation_id
            or process.host_resource_pool_id != storage.host_resource_pool_id
            or any(r.executor_instance_id not in pool.pool.executor_instance_ids
                   or r.physical_host_id != pool.pool.physical_host_id
                   or r.hub_incarnation != pool.hub_incarnation
                   or r.resource_generation != pool.resource_generation for r in (process, storage))):
        return None
    return process, pool


def supports_envelope(
    registration: tuple[RunnerRegistration, PoolRegistration],
    *,
    preview: bool,
) -> bool:
    """检查 Runner 上限与资源池预算是否足以容纳目标执行配额。"""
    envelope = PREVIEW_ENVELOPE if preview else ENVELOPE
    runner, pool = registration
    return all(
        ceiling is not None
        and all(getattr(envelope, key) <= getattr(ceiling, key) for key in ResourceVector.model_fields)
        for ceiling in (runner.maximum, pool.pool.configured_budget, pool.pool.measured_allocatable_capacity)
    )


def formal_preview_support(
    installation,
    runner: tuple[RunnerRegistration, PoolRegistration] | None,
) -> WorkItemCapability:
    """核对正式预览网关隔离证据与预览 Runner 资源上限是否完整。"""
    if installation is None:
        return WorkItemCapability(available=False, reason="formal_preview_not_registered")
    route = installation.client_route
    try:
        check_client_route(route)
    except ValueError:
        return WorkItemCapability(available=False, reason="formal_preview_isolation_evidence_invalid")
    if runner is None:
        return WorkItemCapability(available=False, reason="formal_preview_runner_not_registered")
    if not supports_envelope(runner, preview=True):
        return WorkItemCapability(available=False, reason="formal_preview_runner_limits_unsupported")
    return WorkItemCapability(
        available=True,
        reason="formal_preview_support_registered",
        evidence_refs=tuple(item.evidence_ref for item in route.isolation_evidence),
        runner_evidence_ref=runner[0].capability_evidence_ref,
    )
