"""Keep a registered pool mounted while independent, bounded dev writers live."""

import fcntl
import os
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from pathlib import Path

from modules.platform_paths import state_path
from packages.contracts.execution.storage import DevelopmentStorageRef
from . import development_storage as storage

CGROUP_ROOT = Path("/sys/fs/cgroup")
RUNTIME_ROOT = Path("/run")
_COLD_REMOUNT_STORAGE_ID: ContextVar[str | None] = ContextVar("development_storage_cold_remount", default=None)


@contextmanager
def allow_cold_remount_recovery(storage_id: str):
    """仅允许对指定且当前未挂载的工作盘执行宿主机冷重启后的恢复重挂。"""
    storage.validate_id(storage_id)
    token = _COLD_REMOUNT_STORAGE_ID.set(storage_id)
    try:
        yield
    finally:
        _COLD_REMOUNT_STORAGE_ID.reset(token)


@contextmanager
def backing_pin(instance, *, exclusive=False, writable=False):
    descriptor = storage.regular_at(instance, "volume.ext4", flags=os.O_RDWR if writable else os.O_RDONLY)
    try:
        try:
            fcntl.flock(descriptor, (fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH) | fcntl.LOCK_NB)
        except BlockingIOError:
            raise storage.DevelopmentStorageError("storage_lifetime_pin_busy") from None
        yield descriptor
    finally:
        os.close(descriptor)


@contextmanager
def pin_reference(owner, reference, requested_bytes, *, build_journal=False):
    if (not isinstance(reference, DevelopmentStorageRef) or reference.storage_id != owner.storage_id
            or os.getuid() != storage.current_uid() or type(requested_bytes) is not int or requested_bytes < 0
            or reference.purpose not in storage.PURPOSE_DIRECTORIES):
        raise storage.DevelopmentStorageError("storage_pin_request_invalid")
    with storage.instance_descriptors(owner.storage_id) as (_, instance), backing_pin(instance) as image:
        data = selected = None
        try:
            # A build uses the charged backing and its own attempt lock. Its control
            # path must be able to inspect that attempt during another storage command.
            with nullcontext() if build_journal else storage.instance_lock(instance):
                registration = storage.registration_at(instance, owner.storage_id)
                if registration.instance_revision != reference.instance_revision:
                    raise storage.DevelopmentStorageError("storage_instance_revision_stale")
                if (registration.scope != "local_controlled_development"
                        or reference.purpose not in registration.allowed_purposes):
                    raise storage.DevelopmentStorageError("storage_pin_scope_unsupported")
                data = storage.directory_at(instance, "data")
                snapshot = storage.observe_storage(instance, data, image, registration, reference.purpose)
                if requested_bytes > snapshot.allocatable_bytes:
                    raise storage.DevelopmentStorageError("storage_capacity_unavailable")
                name = storage.PURPOSE_DIRECTORIES[reference.purpose]
                selected = storage.directory_at(data, name)
                path = storage.storage_root() / owner.storage_id / "data" / name
                if (os.fstat(selected).st_dev != os.fstat(data).st_dev
                        or os.readlink(f"/proc/self/fd/{selected}") != str(path)):
                    raise storage.DevelopmentStorageError("storage_purpose_path_replaced")
                admission = storage.StorageAdmission(selected, snapshot, path, instance, data, image)
            yield admission
            admission.observe()
        finally:
            if selected is not None:
                os.close(selected)
            if data is not None:
                os.close(data)


@contextmanager
def pin_admission(owner, admission):
    """Extend an already admitted pool without reacquiring its command lock."""
    if type(admission) is not storage.StorageAdmission or os.getuid() != storage.current_uid():
        raise storage.DevelopmentStorageError("storage_pin_admission_invalid")
    snapshot = admission.observe()
    if (snapshot.registration.storage_id != owner.storage_id
            or snapshot.registration.scope != "local_controlled_development"):
        raise storage.DevelopmentStorageError("storage_pin_scope_unsupported")
    descriptors = []
    try:
        for original in (admission.directory_fd, admission._instance_fd, admission._data_fd, admission._image_fd):
            descriptors.append(os.dup(original))
        selected, instance, data, image = descriptors
        try:
            fcntl.flock(image, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            raise storage.DevelopmentStorageError("storage_lifetime_pin_busy") from None
        lifetime = storage.StorageAdmission(selected, snapshot, admission.directory, instance, data, image)
        lifetime.observe()
        yield lifetime
        lifetime.observe()
    finally:
        for descriptor in reversed(descriptors):
            os.close(descriptor)


def assert_no_container_mounts(storage_id, *, allow_cold_remount: bool | None = None):
    # Reconciliation must still protect a pool after a host process loses its
    # pin. Inspect only mount/identity fields, never container Env or commands.
    from modules.execution.process_inventory import collect_process_inventory
    from modules.common.safe_paths import overlaps
    from modules.common.errors import WorkspaceFileError

    cold_remount = (
        _COLD_REMOUNT_STORAGE_ID.get() == storage_id
        if allow_cold_remount is None
        else bool(allow_cold_remount)
    )
    assert_no_managed_execution(storage_id, allow_cold_remount=cold_remount)
    root = str(storage.storage_root() / storage_id / "data")
    try:
        for container in collect_process_inventory():
            if any(mount.get("Source", "").startswith("/")
                   and overlaps(os.path.realpath(mount["Source"]), root)
                   for mount in container["mounts"]):
                raise storage.DevelopmentStorageError("storage_container_mounts_require_reconciliation")
    except WorkspaceFileError:
        raise storage.DevelopmentStorageError("storage_container_inventory_unavailable") from None


def _has_live_managed_runtime(process_binding: str | None) -> bool:
    """检查托管执行对应的宿主机 cgroup 切片或专用引擎运行时目录是否仍存在。"""
    if not isinstance(process_binding, str) or not process_binding.startswith("resource-") or len(process_binding) < 41:
        return True
    slice_dir = CGROUP_ROOT / ("cloudhelmresource" + process_binding[9:] + ".slice")
    runtime_dir = RUNTIME_ROOT / ("cloudhelm-engine-" + process_binding[9:41])
    return slice_dir.exists() or runtime_dir.exists()


def assert_no_managed_execution(storage_id, *, allow_cold_remount: bool = False):
    """检查本地资源账本中是否仍有未回收的托管执行记录。

    宿主机冷重启后工作盘未挂载、且本机不存在对应存活托管进程运行时，
    仅允许在冷重挂恢复路径放行原盘重挂，以便资源控制器与 Runner 启动完成核对与回收。
    """
    import json
    import sqlite3

    from packages.contracts.execution.protocol import DEVELOPMENT_BACKEND, ExecutorReceipt, RunnerRegistration

    ledger_root = state_path("resources")
    unresolved: list[ExecutorReceipt] = []
    for path in ledger_root.glob("*/ledger.sqlite3"):
        try:
            with sqlite3.connect("file:" + str(path) + "?mode=ro", uri=True) as db:
                registrations = {key[7:]: RunnerRegistration.model_validate_json(value)
                    for key, value in db.execute("SELECT key, value FROM configuration WHERE key LIKE 'runner:%'")}
                for raw, fact in db.execute("SELECT request_json, receipt_json FROM allocations"):
                    request = json.loads(raw)
                    registration = registrations[request["identity"]["executor_instance_id"]]
                    receipt = ExecutorReceipt.model_validate_json(fact)
                    if (registration.backend == DEVELOPMENT_BACKEND and registration.storage.storage_id == storage_id
                            and not (receipt.state == "closed_unstarted" or receipt.state == "stopped" and receipt.disk_reclaimed)):
                        unresolved.append(receipt)
        except (sqlite3.Error, ValueError, KeyError):
            raise storage.DevelopmentStorageError("storage_resource_ledger_unavailable") from None
    if not unresolved:
        return
    if not allow_cold_remount or not storage.is_storage_unmounted(storage_id):
        raise storage.DevelopmentStorageError("storage_managed_execution_requires_reconciliation")
    for receipt in unresolved:
        if receipt.state != "accepted" and _has_live_managed_runtime(receipt.process_binding):
            raise storage.DevelopmentStorageError("storage_managed_execution_requires_reconciliation")
