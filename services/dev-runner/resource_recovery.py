"""Match a host's physical resources and retained storage to the original reservations."""

import os
from pathlib import Path

from modules.execution.docker_endpoint import use_socket
from packages.contracts.execution.protocol import BACKEND, DEVELOPMENT_BACKEND, STORAGE_BACKEND

from modules.execution import development_storage
from .artifact_environment_docker import engine
from .resource_development import runtime_directory
from .resource_limits import LABEL
from .resource_storage import observe_backing, verify_cleanup

CGROUP_ROOT = Path("/sys/fs/cgroup")
RUNTIME_ROOT = Path("/run")


def check_inventory(registrations, records):
    groups, runtimes, containers, owners = {}, set(), {}, {}
    removed = set()
    for request, receipt in records:
        runner = registrations[request.identity.executor_instance_id]
        if runner.backend == STORAGE_BACKEND and receipt.state == "stopped" and receipt.disk_reclaimed:
            verify_cleanup(runner.storage, request, receipt.evidence)
            removed.add(runner.storage)
        if receipt.disk_reclaimed or not receipt.process_binding:
            continue
        if runner.backend == STORAGE_BACKEND:
            owners[runner.storage.storage_id] = (receipt.disk_remaining_bytes
                if receipt.disk_remaining_bytes is not None else request.accounted_vector.disk_bytes)
            continue
        binding = receipt.process_binding
        groups["cloudhelmresource" + binding[9:] + ".slice"] = receipt.state
        if runner.backend == DEVELOPMENT_BACKEND:
            runtimes.add(runtime_directory(binding).name)
        elif runner.backend == BACKEND:
            containers[binding] = receipt

    for path in CGROUP_ROOT.iterdir():
        if path.name.startswith("cloudhelmresource") and path.name.endswith(".slice"):
            if path.name not in groups:
                raise ValueError("resource_unaccounted_group_reconcile_required")
            if groups[path.name] == "stopped" and "populated 0" not in (
                    path / "cgroup.events").read_text(encoding="utf-8").splitlines():
                raise ValueError("resource_stopped_group_still_populated")
    if any(path.name.startswith("cloudhelm-engine-") and path.name not in runtimes for path in RUNTIME_ROOT.iterdir()):
        raise ValueError("resource_unaccounted_runtime_reconcile_required")
    with use_socket("/var/run/docker.sock"):
        inventory = engine("GET", '/containers/json?all=1&filters={"label":["' + LABEL + '"]}')
    for item in inventory:
        labels = item["Labels"]
        receipt = containers.pop(labels[LABEL], None)
        if (receipt is None or labels.get("cloudhelm.reservation") != receipt.identity.reservation_id
                or (receipt.state == "stopped" and item["State"] not in {"dead", "exited"})):
            raise ValueError("resource_unaccounted_container_reconcile_required")

    for runner in registrations.values():
        if runner.backend != STORAGE_BACKEND:
            continue
        key = runner.storage.storage_id
        if runner.storage in removed:
            # 换绑保留原操作供查询，已删除的实例不能重新接收任务。
            if key in owners or key in os.listdir(development_storage.ROOT):
                raise ValueError("resource_storage_removed_instance_conflict")
        elif key in owners:
            if observe_backing(runner.storage).backing_file_bytes != owners[key]:
                raise ValueError("resource_storage_backing_charge_mismatch")
        else:
            observe_backing(runner.storage, mounted=True)
            data = development_storage.ROOT / key / "data"
            if any((data / path).exists() for path in (
                    "cache/managed-docker-r1", "archive/build-operations", "archive/runner-channel")):
                raise ValueError("resource_existing_storage_reconcile_required")


def reconcile_host(runners, application=None):
    """Read old operations before opening the control socket. Never submit or start one."""
    ledger = next(iter(runners.values())).ledger
    with ledger.locked() as db:
        records = list(ledger.records(db))
        check_inventory(ledger.runners, records)
    if application is not None:
        from modules.execution.dispatch import ResourceDispatcher, check_local_ledger

        pending = check_local_ledger(application, ledger.pool, records)
    for request, previous in records:
        if request.identity.resource_generation != ledger.pool.resource_generation:
            continue
        runner = runners.get(request.identity.executor_instance_id)
        if runner is None:
            continue  # The single-Runner maintenance CLI only controls its own reservations.
        key = request.identity.reservation_id
        current = previous if previous.disk_reclaimed else runner.query(key)
        if application is not None and (current != previous or key in pending):
            ResourceDispatcher(application, runner).reconcile(key, receipt=current)


def rebind_host(runners, original, updated):
    """Change Hub identity after recovery, retaining every terminal record and old generation."""
    ledger = next(iter(runners.values())).ledger
    pool = ledger.pool
    replacement = updated.registrations[0].pool
    changes = {"hub_incarnation": replacement.hub_incarnation, "resource_generation": pool.resource_generation + 1}
    expected = tuple(entry.model_copy(update={
        "pool": entry.pool.model_copy(update=changes), "runner": entry.runner.model_copy(update=changes),
    }) for entry in original.registrations)
    if (replacement.hub_incarnation == pool.hub_incarnation
            or updated != original.model_copy(update={"registrations": expected})):
        raise ValueError("resource_rebind_registration_mismatch")
    with ledger.locked() as db:
        records = list(ledger.records(db))
        if any(not receipt.disk_reclaimed for _, receipt in records):
            raise ValueError("resource_rebind_occupancy_unresolved")
        check_inventory(ledger.runners, records)
        db.execute("BEGIN IMMEDIATE")
        db.execute("INSERT INTO configuration VALUES (?, ?)",
                   ("retired:" + str(pool.resource_generation), pool.hub_incarnation))
        db.execute("UPDATE configuration SET value=? WHERE key='pool'", (replacement.model_dump_json(),))
        db.executemany("UPDATE configuration SET value=? WHERE key=?",
                       ((entry.runner.model_dump_json(), "runner:" + entry.runner.executor_instance_id)
                        for entry in updated.registrations))
        db.execute("COMMIT")
