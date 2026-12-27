"""Append a dedicated build backing and Runner pair to an existing local pool."""

import fcntl
import os
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path

from sqlalchemy import select, update

from database.readiness import require_maintenance_role
from database.uow import UnitOfWork
from modules.execution.registry import lock_pool, register_runner_in_uow
from modules.execution.tables import resource_pools, resource_reservations, resource_runners
from packages.contracts.execution.protocol import (
    DEVELOPMENT_BACKEND,
    PoolRegistration,
    ReserveResourcesRequest,
    RunnerRegistration,
    STORAGE_BACKEND,
    storage_operation_id,
)
from packages.contracts.execution.resources import ResourceAllocation, ResourceVector, vector_sum

from modules.execution import development_storage as storage
from modules.execution.development_storage_pin import backing_pin
from modules.execution.resource_envelopes import ENVELOPE
from . import resource_ledger
from .resource_development import development_recipe
from .resource_preview_registration import _local_allocations
from .resource_storage import observe_backing, storage_recipe


def _registrations(original, target):
    old, new = original.registrations, target.registrations
    old_pool, new_pool = old[0].pool, new[0].pool
    before = {entry.runner.executor_instance_id: entry.runner for entry in old}
    pair = new[len(old):]
    added = {entry.runner.backend: entry.runner for entry in pair}
    added_ids = tuple(entry.runner.executor_instance_id for entry in pair)
    permitted = old_pool.pool.executor_instance_ids
    if (len(before) != len(old) or not before.keys() <= set(permitted)
            or old_pool.pool.physical_host_id != resource_ledger.observed_host_id()
            or any(entry.pool != old_pool for entry in old) or any(entry.pool != new_pool for entry in new)
            or len(pair) != 2 or added.keys() != {STORAGE_BACKEND, DEVELOPMENT_BACKEND}
            or len(set(added_ids)) != 2 or set(added_ids).intersection(permitted)
            or target.preview_proxy_cgroup != original.preview_proxy_cgroup
            or any((prior.runner, prior.argv) != (current.runner, current.argv)
                   for prior, current in zip(old, new))):
        raise ValueError("resource_build_registration_identity_mismatch")
    expected = old_pool.model_dump(mode="json")
    base, changed = expected["pool"], new_pool.pool
    if (base["measured_allocatable_capacity"] is None or base["unknown_occupancy_upper_bound"] is None
            or not changed.capacity_evidence_ref or changed.capacity_evidence_ref == base["capacity_evidence_ref"]):
        raise ValueError("resource_build_capacity_evidence_required")
    base["executor_instance_ids"] += list(added_ids)
    base["capacity_revision"] += 1
    base["capacity_evidence_ref"] = changed.capacity_evidence_ref
    if expected != new_pool.model_dump(mode="json"):
        raise ValueError("resource_build_pool_change_invalid")
    backing, process = added[STORAGE_BACKEND], added[DEVELOPMENT_BACKEND]
    if any(entry.argv or entry.runner.physical_host_id != changed.physical_host_id
           or entry.runner.host_resource_pool_id != changed.host_resource_pool_id
           or entry.runner.hub_incarnation != new_pool.hub_incarnation
           or entry.runner.resource_generation != new_pool.resource_generation for entry in pair):
        raise ValueError("resource_build_runner_identity_mismatch")
    if (backing.storage != process.storage or backing.storage_owner_reservation_id is not None
            or backing.recipe_digest != storage_recipe(backing.storage)
            or process.recipe_digest != development_recipe(process.storage, process.storage_owner_reservation_id)
            or process.cpu_period_us != 100000
            or any(getattr(ENVELOPE, name) > getattr(process.maximum, name) for name in ResourceVector.model_fields)):
        raise ValueError("resource_build_runner_capability_mismatch")
    return before, old_pool, new_pool, backing, process


def _check_occupancy(connection, pool, db, registrations):
    local = _local_allocations(db)
    hub = {}
    for key, request_json, allocation_json in connection.execute(select(
            resource_reservations.c.reservation_id, resource_reservations.c.request_json,
            resource_reservations.c.allocation_json).where(
                resource_reservations.c.host_resource_pool_id == pool.host_resource_pool_id)):
        allocation = ResourceAllocation.model_validate(allocation_json)
        if allocation.accounted_vector != ResourceVector():
            hub[key] = (ReserveResourcesRequest.model_validate(request_json).resources, allocation)
    if local.keys() != hub.keys():
        raise ValueError("resource_build_occupancy_reconciliation_required")
    for key, (request, allocation) in local.items():
        recorded_request, recorded = hub[key]
        if (request != recorded_request
                or recorded.model_copy(update={"allocation_revision": allocation.allocation_revision}) != allocation):
            raise ValueError("resource_build_occupancy_reconciliation_required")
    charged = vector_sum(tuple(allocation.accounted_vector for _, allocation in local.values()))
    if charged != ResourceVector(disk_bytes=charged.disk_bytes):
        raise ValueError("resource_build_active_processes_require_stop")
    for request, allocation in local.values():
        runner = registrations.get(request.identity.executor_instance_id)
        if runner is None:
            raise ValueError("resource_build_occupancy_reconciliation_required")
        if (runner.backend == STORAGE_BACKEND
                and observe_backing(runner.storage).backing_file_bytes != allocation.accounted_vector.disk_bytes):
            raise ValueError("resource_build_existing_backing_charge_mismatch")
    return charged


def _check_physical(backing):
    reference = backing.storage
    with (storage.instance_descriptors(reference.storage_id) as (_, instance), storage.instance_lock(instance),
          backing_pin(instance, exclusive=True) as image):
        registration = storage.registration_at(instance, reference.storage_id)
        if (registration.instance_revision != reference.instance_revision or not registration.managed_docker
                or reference.purpose not in registration.allowed_purposes
                or registration.backing_file_bytes != backing.maximum.disk_bytes):
            raise ValueError("resource_build_managed_backing_mismatch")
        data = storage.directory_at(instance, "data")
        try:
            snapshot = storage.observe_storage(instance, data, image, registration, reference.purpose)
            paths = {storage.PURPOSE_DIRECTORIES[purpose] for purpose in registration.allowed_purposes} | {"lost+found"}
            if set(os.listdir(data)) != paths:
                raise ValueError("resource_build_backing_not_empty")
            for name in paths:
                child = storage.directory_at(data, name, private=name != "lost+found")
                try:
                    if os.listdir(child):
                        raise ValueError("resource_build_backing_not_empty")
                finally:
                    os.close(child)
        finally:
            os.close(data)
    memory = next(int(line.split()[1]) for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines()
                  if line.startswith("MemAvailable:"))
    if (memory < (ENVELOPE.memory_mib + 128) * 1024
            or len(os.sched_getaffinity(0)) * 1000 < ENVELOPE.cpu_millicores
            or snapshot.allocatable_bytes < ENVELOPE.disk_bytes):
        raise ValueError("resource_build_physical_headroom_insufficient")


@contextmanager
def _locked_ledger(host_id):
    directory = resource_ledger.ROOT / host_id
    resource_ledger._private_directory(directory)
    descriptor = resource_ledger._file(directory / "start.lock")
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        with closing(sqlite3.connect((directory / "ledger.sqlite3").as_uri() + "?mode=rw", uri=True,
                                     isolation_level=None, timeout=5)) as db:
            db.execute("PRAGMA synchronous=FULL")
            db.execute("BEGIN IMMEDIATE")
            yield db
    finally:
        os.close(descriptor)


def add_build_storage(engine, original, target):
    if os.geteuid() != 0:
        raise ValueError("resource_host_explicit_root_maintenance_required")
    before, old_pool, new_pool, backing, process = _registrations(original, target)
    added = {runner.executor_instance_id: runner for runner in (backing, process)}
    owner = process.storage_owner_reservation_id
    pool = new_pool.pool
    with _locked_ledger(pool.physical_host_id) as db, UnitOfWork(engine) as uow:
        values = dict(db.execute("SELECT key, value FROM configuration"))
        local_pool = PoolRegistration.model_validate_json(values["pool"])
        local = {key[7:]: RunnerRegistration.model_validate_json(value)
                 for key, value in values.items() if key.startswith("runner:")}
        local_old = local_pool == old_pool and not added.keys() & local.keys()
        local_new = local_pool == new_pool and all(local.get(key) == runner for key, runner in added.items())
        if not (local_old or local_new) or any(local.get(key) != runner for key, runner in before.items()):
            raise ValueError("resource_build_local_registration_mismatch")
        if any((runner.storage is not None and runner.storage.storage_id == backing.storage.storage_id)
               or runner.storage_owner_reservation_id == owner for key, runner in local.items() if key not in added):
            raise ValueError("resource_build_backing_registration_already_exists")
        connection = uow.connection
        require_maintenance_role(connection)
        hub_pool = lock_pool(uow, pool.host_resource_pool_id)
        rows = connection.execute(select(resource_runners.c.executor_instance_id, resource_runners.c.registration_json)
            .where(resource_runners.c.host_resource_pool_id == pool.host_resource_pool_id).with_for_update())
        hub = {key: RunnerRegistration.model_validate(value) for key, value in rows}
        if local_new and hub_pool == new_pool and hub == (before | added):
            db.execute("COMMIT")
            return "already_registered"
        if hub_pool != old_pool or hub != before:
            raise ValueError("resource_build_hub_registration_mismatch")
        reservations = resource_reservations.c
        operation_id = storage_operation_id(owner)
        if db.execute("SELECT 1 FROM allocations WHERE reservation_id=? OR operation_id=?", (owner, operation_id)).fetchone() or (
                connection.scalar(select(select(1).where(
                    (reservations.reservation_id == owner) | (reservations.operation_id == operation_id)).exists()))):
            raise ValueError("resource_build_storage_owner_already_exists")
        charged = _check_occupancy(connection, pool, db, local)
        total = vector_sum((charged, pool.unknown_occupancy_upper_bound, backing.maximum, ENVELOPE))
        if any(getattr(total, name) > min(getattr(pool.configured_budget, name),
                                          getattr(pool.measured_allocatable_capacity, name))
               for name in ResourceVector.model_fields):
            raise ValueError("resource_build_shared_capacity_insufficient")
        _check_physical(backing)
        if local_old:
            db.execute("UPDATE configuration SET value=? WHERE key='pool'", (new_pool.model_dump_json(),))
            db.executemany("INSERT INTO configuration (key, value) VALUES (?, ?)",
                           (("runner:" + key, runner.model_dump_json()) for key, runner in added.items()))
        connection.execute(update(resource_pools).where(
            resource_pools.c.host_resource_pool_id == pool.host_resource_pool_id).values(
                registration_json=new_pool.model_dump(mode="json")))
        for runner in added.values():
            register_runner_in_uow(uow, runner)
        # Commit the executor first. Repeat with the same inputs after an unconfirmed Hub commit.
        db.execute("COMMIT")
        return "registered"
