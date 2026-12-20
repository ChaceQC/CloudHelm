"""整块开发盘从预留到确认物理回收只计一次磁盘占用。"""

import os

from packages.contracts.p0.resource_contracts import ResourceAllocation
from packages.contracts.p1.resource_protocol import (
    STORAGE_BACKEND, allocation_from_receipt, canonical_digest,
)
from . import development_storage as storage
from .development_storage_pin import assert_no_container_mounts, backing_pin


def storage_recipe(reference):
    return canonical_digest({"backend": STORAGE_BACKEND, "storage": reference.model_dump(mode="json")})


def observe_backing(reference, *, mounted=False):
    with storage.instance_descriptors(reference.storage_id) as (_, instance):
        registration = storage.registration_at(instance, reference.storage_id)
        if registration.instance_revision != reference.instance_revision:
            raise ValueError("resource_storage_revision_mismatch")
        image = storage.regular_at(instance, "volume.ext4")
        try:
            actual = os.fstat(image)
            if ((actual.st_dev, actual.st_ino, actual.st_size) !=
                    (registration.backing_device, registration.backing_inode, registration.backing_file_bytes)
                    or actual.st_blocks * 512 < registration.backing_file_bytes):
                raise ValueError("resource_storage_backing_not_fully_allocated")
        finally:
            os.close(image)
        if mounted:
            data = storage.directory_at(instance, "data")
            try:
                if os.fstat(data).st_dev == os.fstat(instance).st_dev:
                    raise ValueError("resource_storage_registered_mount_required")
                storage.mounted_identity(data, reference.storage_id)
            finally:
                os.close(data)
        return registration


def verify_cleanup(reference, request, evidence):
    capacity = request.hard_limits.disk_bytes
    increase = evidence["host_free_byte_increase"]
    if (evidence["phase"] != "cleanup" or evidence["storage_id"] != reference.storage_id
            or evidence["instance_revision"] != reference.instance_revision
            or evidence["loop_detached"] is not True or evidence["backing_file_deleted"] is not True
            or evidence["instance_directory_deleted"] is not True or evidence["host_reclamation_confirmed"] is not True
            or evidence["reclaimed_backing_file_bytes"] != capacity or evidence["remaining_accounted_bytes"] != 0
            or increase < capacity or evidence["host_free_bytes_after"] - evidence["host_free_bytes_before"] != increase):
        raise ValueError("resource_storage_reclamation_unconfirmed")


def remove_stopped_storage(runner, reservation_id):
    """由 root 清理已停止的开发盘，并在原预留上记录本次维护结果。"""
    from .development_storage_maintenance import change_fixture

    if os.geteuid() != 0 or runner.registration.backend != STORAGE_BACKEND:
        raise ValueError("resource_storage_root_maintenance_required")
    with runner.ledger.locked() as db:
        request, previous = runner._read(db, reservation_id)
        if previous.state != "stopped":
            raise ValueError("resource_storage_stop_required")
        if previous.disk_reclaimed:
            return previous
        if previous.disk_remaining_bytes != request.hard_limits.disk_bytes:
            raise ValueError("resource_storage_backing_charge_mismatch")
        runner.boundary.check_capability(request)
        # 运行账号可写入维护报告目录。只使用这次同步删除直接返回的结果。
        cleanup = change_fixture(runner.registration.storage.storage_id, "remove")
        state, reclaimed, evidence = runner.boundary.observe_stopped(request, cleanup=cleanup)
        return runner._save(db, request, previous, state=state, disk_reclaimed=reclaimed, evidence=evidence)


class StorageBoundary:
    backend = STORAGE_BACKEND

    def __init__(self, registration):
        self.registration = registration
        if storage_recipe(registration.storage) != registration.recipe_digest:
            raise ValueError("resource_storage_recipe_mismatch")

    def binding(self, request):
        return "storage-" + self.registration.storage.storage_id

    def check_capability(self, request):
        registration = observe_backing(self.registration.storage)
        if (request.identity.resource_group_digest != self.registration.recipe_digest
                or request.hard_limits.disk_bytes != registration.backing_file_bytes):
            raise ValueError("resource_storage_requires_whole_backing_charge")
        with self.ledger.locked() as db:
            for old, receipt in self.ledger.records(db):
                if old.identity.reservation_id == request.identity.reservation_id:
                    continue
                previous = self.ledger.runners[old.identity.executor_instance_id]
                if previous.backend != STORAGE_BACKEND or previous.storage != self.registration.storage:
                    continue
                if receipt.state == "stopped" and receipt.disk_reclaimed:
                    raise ValueError("resource_storage_instance_retired")
                current = ResourceAllocation(identity=old.identity, creation_request_digest=old.request_digest,
                    allocation_revision=1, state="reserved", accounted_vector=old.accounted_vector, hard_limits=old.hard_limits)
                if allocation_from_receipt(current, receipt).accounted_vector.disk_bytes:
                    raise ValueError("resource_storage_backing_already_owned")

    def start(self, request):
        self.check_capability(request)
        return {"whole_backing_charged": True, "backing_bytes": request.hard_limits.disk_bytes}

    def observe(self, request):
        self.check_capability(request)
        return "running", False, {"whole_backing_charged": True, "backing_bytes": request.hard_limits.disk_bytes}

    def stop(self, request):
        # Ending execution does not delete the backing or relinquish byte ownership.
        with storage.instance_descriptors(self.registration.storage.storage_id) as (_, instance):
            with backing_pin(instance, exclusive=True):
                assert_no_container_mounts(self.registration.storage.storage_id)
                self.check_capability(request)
        return False, {"whole_backing_retained": True, "disk_remaining_bytes": request.hard_limits.disk_bytes}

    def observe_stopped(self, request, *, cleanup=None):
        if cleanup is not None:
            verify_cleanup(self.registration.storage, request, cleanup)
            evidence = {key: value for key, value in cleanup.items() if key != "unmounted"}
            return "stopped", True, {**evidence, "disk_remaining_bytes": 0}
        self.check_capability(request)
        return "stopped", False, {"whole_backing_retained": True,
                                   "disk_remaining_bytes": request.hard_limits.disk_bytes}
