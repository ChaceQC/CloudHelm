"""Maintenance-only immutable pool/Runner registration; never trusts client flags."""

from sqlalchemy import select, text, update
from sqlalchemy.dialects.postgresql import insert

from database.readiness import require_maintenance_role
from database.uow import require_transaction
from modules.workflow.hooks import require_hook
from packages.contracts.execution.protocol import PoolRegistration, RunnerRegistration
from packages.contracts.execution.resources import HostResourcePool, ResourceVector, vector_max
from .tables import resource_pools, resource_runner_credentials, resource_runners

_MAX_RESOURCE_QUANTITY = 9007199254740991


def _cap_pool_vector(vector: ResourceVector) -> ResourceVector:
    return ResourceVector(
        memory_mib=min(vector.memory_mib, _MAX_RESOURCE_QUANTITY),
        cpu_millicores=min(vector.cpu_millicores, _MAX_RESOURCE_QUANTITY),
        disk_bytes=min(vector.disk_bytes, _MAX_RESOURCE_QUANTITY),
        pids=min(vector.pids, _MAX_RESOURCE_QUANTITY),
        heavy_slots=min(vector.heavy_slots, 1),
        preview_slots=min(vector.preview_slots, 1),
    )


def _sum_pool_vectors(left: ResourceVector, right: ResourceVector) -> ResourceVector:
    return ResourceVector(
        memory_mib=min(left.memory_mib + right.memory_mib, _MAX_RESOURCE_QUANTITY),
        cpu_millicores=min(left.cpu_millicores + right.cpu_millicores, _MAX_RESOURCE_QUANTITY),
        disk_bytes=min(left.disk_bytes + right.disk_bytes, _MAX_RESOURCE_QUANTITY),
        pids=min(left.pids + right.pids, _MAX_RESOURCE_QUANTITY),
        heavy_slots=min(left.heavy_slots + right.heavy_slots, 1),
        preview_slots=min(left.preview_slots + right.preview_slots, 1),
    )


def _expand_ssh_pool_if_applicable(
    connection,
    *,
    row,
    pool: HostResourcePool,
    agent_capacity: ResourceVector | None,
    has_measured_host_capacity: bool,
) -> bool:
    old_registration = PoolRegistration.model_validate(row["registration_json"])
    old_pool = old_registration.pool
    is_ssh_pool = (
        old_pool.host_resource_pool_id == f"pool-{pool.physical_host_id}"
        or (old_pool.capacity_evidence_ref or "").startswith("ssh-capacity-")
    )
    if not is_ssh_pool:
        return False

    merged_executors_list = list(old_pool.executor_instance_ids)
    seen = set(merged_executors_list)
    added_executor = False
    for executor_id in pool.executor_instance_ids:
        if executor_id not in seen and len(merged_executors_list) < 64:
            merged_executors_list.append(executor_id)
            seen.add(executor_id)
            added_executor = True
    merged_executors = tuple(merged_executors_list)

    old_measured = old_pool.measured_allocatable_capacity or old_pool.configured_budget
    if has_measured_host_capacity:
        incoming_measured = pool.measured_allocatable_capacity or pool.configured_budget
        new_budget = _cap_pool_vector(vector_max(old_pool.configured_budget, pool.configured_budget))
        new_measured = _cap_pool_vector(vector_max(old_measured, incoming_measured))
    elif added_executor:
        increment = agent_capacity or pool.configured_budget
        new_budget = _sum_pool_vectors(old_pool.configured_budget, increment)
        new_measured = _sum_pool_vectors(old_measured, increment)
    else:
        new_budget = old_pool.configured_budget
        new_measured = old_pool.measured_allocatable_capacity

    candidate_pool = HostResourcePool(
        protocol_revision=old_pool.protocol_revision,
        host_resource_pool_id=old_pool.host_resource_pool_id,
        physical_host_id=old_pool.physical_host_id,
        executor_instance_ids=merged_executors,
        capacity_revision=old_pool.capacity_revision,
        configured_budget=new_budget,
        measured_allocatable_capacity=new_measured,
        unknown_occupancy_upper_bound=old_pool.unknown_occupancy_upper_bound,
        host_identity_evidence_ref=old_pool.host_identity_evidence_ref,
        capacity_evidence_ref=old_pool.capacity_evidence_ref,
        group_limits_evidence_ref=old_pool.group_limits_evidence_ref,
    )
    if candidate_pool == old_pool:
        return True

    updated_pool = HostResourcePool(
        **candidate_pool.model_dump(mode="python", exclude={"capacity_revision"}),
        capacity_revision=old_pool.capacity_revision + 1,
    )
    updated_registration = PoolRegistration(
        protocol_revision=old_registration.protocol_revision,
        pool=updated_pool,
        hub_incarnation=old_registration.hub_incarnation,
        resource_generation=old_registration.resource_generation,
    )
    connection.execute(
        update(resource_pools)
        .where(resource_pools.c.host_resource_pool_id == old_pool.host_resource_pool_id)
        .values(registration_json=updated_registration.model_dump(mode="json"))
    )
    return True


def register_pool_in_uow(
    uow,
    registration: PoolRegistration,
    *,
    allow_api_bootstrap: bool = False,
    ignore_existing_host: bool = False,
    expand_existing_ssh_pool: bool = False,
    agent_capacity: ResourceVector | None = None,
    has_measured_host_capacity: bool = False,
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
        if (
            allow_api_bootstrap
            and expand_existing_ssh_pool
            and row["physical_host_id"] == pool.physical_host_id
            and _expand_ssh_pool_if_applicable(
                uow.connection,
                row=row,
                pool=pool,
                agent_capacity=agent_capacity,
                has_measured_host_capacity=has_measured_host_capacity,
            )
        ):
            return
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
        store = require_hook("delivery.ensure_archive_store_in_uow")(
            uow.connection,
            archive_store_id=registration.archive_store_id,
            physical_host_id=registration.physical_host_id,
            runner_id=registration.executor_instance_id,
        )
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


def update_runner_registration_in_uow(
    connection,
    *,
    executor_instance_id: str,
    registration_json: dict,
) -> None:
    """恢复换绑时，在同一事务内更新指定 Runner 的完整登记记录。"""
    require_transaction(connection)
    connection.execute(
        update(resource_runners)
        .where(resource_runners.c.executor_instance_id == executor_instance_id)
        .values(registration_json=registration_json)
    )


def update_pool_registration_in_uow(
    connection,
    *,
    host_resource_pool_id: str,
    registration_json: dict,
) -> None:
    """恢复换绑时，在同一事务内更新指定宿主资源池的完整登记记录。"""
    require_transaction(connection)
    connection.execute(
        update(resource_pools)
        .where(resource_pools.c.host_resource_pool_id == host_resource_pool_id)
        .values(registration_json=registration_json)
    )


def revoke_all_runner_credentials_in_uow(connection) -> dict[str, int]:
    """隔离还原库时，在同一事务内吊销全部未撤销的 Runner 凭据。"""
    require_transaction(connection)
    count = connection.execute(
        update(resource_runner_credentials)
        .where(resource_runner_credentials.c.revoked.is_(False))
        .values(revoked=True)
    ).rowcount
    return {resource_runner_credentials.name: count}


def insert_runner_credential_in_uow(
    connection,
    *,
    credential_id: str,
    host_resource_pool_id: str,
    token_digest: bytes,
    expires_at,
) -> None:
    """登记新的独立 Runner 宿主凭据记录。"""
    require_transaction(connection)
    connection.execute(insert(resource_runner_credentials).values(
        credential_id=credential_id,
        host_resource_pool_id=host_resource_pool_id,
        token_digest=token_digest,
        expires_at=expires_at,
    ))
