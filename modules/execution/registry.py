"""Maintenance-only immutable pool/Runner registration; never trusts client flags."""

from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert

from database.readiness import require_maintenance_role
from database.uow import require_transaction
from modules.delivery.deployment_tables import delivery_archive_stores
from packages.contracts.execution.protocol import PoolRegistration, RunnerRegistration
from .tables import resource_pools, resource_runners


def register_pool_in_uow(
    uow,
    registration: PoolRegistration,
    *,
    allow_api_bootstrap: bool = False,
    ignore_existing_host: bool = False,
):
    require_transaction(uow.connection)
    if not allow_api_bootstrap:
        require_maintenance_role(uow.connection)
    uow.connection.execute(text("SELECT pg_advisory_xact_lock(73913001)"))
    pool = registration.pool
    row = uow.connection.execute(select(resource_pools).where(
        (resource_pools.c.host_resource_pool_id == pool.host_resource_pool_id)
        | (resource_pools.c.physical_host_id == pool.physical_host_id),
    ).with_for_update()).mappings().first()
    payload = registration.model_dump(mode="json")
    if row is not None:
        if ignore_existing_host and row["physical_host_id"] == pool.physical_host_id:
            return
        if row["registration_json"] != payload:
            raise ValueError("physical_host_pool_already_registered")
        return
    if (pool.measured_allocatable_capacity is None or pool.unknown_occupancy_upper_bound is None
            or not all((pool.host_identity_evidence_ref, pool.capacity_evidence_ref, pool.group_limits_evidence_ref))):
        raise ValueError("resource_pool_evidence_required")
    uow.connection.execute(insert(resource_pools).values(
        host_resource_pool_id=pool.host_resource_pool_id, physical_host_id=pool.physical_host_id,
        registration_json=payload,
    ))


def register_runner_in_uow(uow, registration: RunnerRegistration):
    require_maintenance_role(uow.connection)
    pool = lock_pool(uow, registration.host_resource_pool_id)
    if (registration.physical_host_id != pool.pool.physical_host_id
            or registration.executor_instance_id not in pool.pool.executor_instance_ids
            or registration.hub_incarnation != pool.hub_incarnation
            or registration.resource_generation != pool.resource_generation):
        raise ValueError("runner_host_pool_binding_mismatch")
    existing = uow.connection.execute(select(resource_runners.c.registration_json).where(
        resource_runners.c.executor_instance_id == registration.executor_instance_id,
    )).scalar_one_or_none()
    payload = registration.model_dump(mode="json")
    if existing is not None:
        if RunnerRegistration.model_validate(existing) != registration:
            raise ValueError("runner_registration_conflict")
        return
    uow.connection.execute(insert(resource_runners).values(
        executor_instance_id=registration.executor_instance_id,
        host_resource_pool_id=registration.host_resource_pool_id, registration_json=payload,
    ))
    if registration.archive_store_id is not None:
        store = uow.connection.scalar(insert(delivery_archive_stores).values(
            archive_store_id=registration.archive_store_id, physical_host_id=registration.physical_host_id,
            runner_id=registration.executor_instance_id,
        ).on_conflict_do_nothing().returning(delivery_archive_stores.c.archive_store_id))
        if store is None:
            raise ValueError("archive_store_registration_conflict")


def lock_pool(uow, pool_id):
    require_transaction(uow.connection)
    row = uow.connection.execute(select(resource_pools.c.registration_json).where(
        resource_pools.c.host_resource_pool_id == pool_id,
    ).with_for_update()).scalar_one_or_none()
    if row is None:
        raise ValueError("resource_pool_not_registered")
    return PoolRegistration.model_validate(row)


def read_runner(uow, executor_id):
    row = uow.connection.execute(select(resource_runners.c.registration_json).where(
        resource_runners.c.executor_instance_id == executor_id,
    )).scalar_one_or_none()
    if row is None:
        raise ValueError("resource_runner_not_registered")
    return RunnerRegistration.model_validate(row)
