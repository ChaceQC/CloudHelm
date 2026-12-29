"""Closed local engineering composition; public requests never choose host paths."""

from __future__ import annotations

import os
import stat
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pydantic import model_validator

from packages.contracts.common.primitives import Contract, Identifier
from packages.contracts.execution.storage import DevelopmentStorageRef

from .development_storage import DevelopmentStorage, DevelopmentStorageError
from .development_storage_pin import pin_reference

REGISTRY_ENV = "CLOUDHELM_ENGINEERING_REGISTRY_FILE"
SCOPE = "cloudhelm-wsl-controlled-development-r1"
REPOSITORY = Path(__file__).resolve().parents[2]


class EngineeringRegistryError(ValueError):
    pass


ENGINEERING_REGISTRATION_SCHEMA = "engineering-registration-r2"


class EngineeringRegistration(Contract):
    schema_revision: Literal["engineering-registration-r2"] = ENGINEERING_REGISTRATION_SCHEMA
    scope: Literal[SCOPE] = SCOPE
    storage: DevelopmentStorageRef
    resource_runner_id: Identifier | None = None
    storage_runner_id: Identifier | None = None
    storage_owner_reservation_id: Identifier | None = None

    @model_validator(mode="after")
    def check_storage(self):
        if self.storage.purpose != "workspace":
            raise ValueError("engineering_workspace_storage_reference_required")
        configured = (self.resource_runner_id, self.storage_runner_id, self.storage_owner_reservation_id)
        if any(configured) and not all(configured):
            raise ValueError("engineering_resource_registration_requires_complete_r2_binding")
        return self


def load_registration(path: str | os.PathLike[str] | None = None) -> EngineeringRegistration | None:
    """Read only this secret-free registration schema, never an application config."""
    selected = path if path is not None else os.environ.get(REGISTRY_ENV)
    if selected is None:
        return None
    descriptor = -1
    try:
        descriptor = os.open(selected, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
        before = os.fstat(descriptor)
        if (not stat.S_ISREG(before.st_mode) or before.st_uid != os.getuid()
                or before.st_mode & 0o077 or before.st_nlink != 1 or before.st_size > 65536):
            raise EngineeringRegistryError("engineering_registry_not_private")
        raw = os.read(descriptor, 65537)
        after = os.fstat(descriptor)
        identity = lambda value: (value.st_dev, value.st_ino, value.st_size, value.st_mtime_ns,
                                  value.st_ctime_ns, value.st_uid, value.st_mode, value.st_nlink)
        if identity(after) != identity(before) or len(raw) != before.st_size:
            raise EngineeringRegistryError("engineering_registry_changed")
        return EngineeringRegistration.model_validate_json(raw)
    except EngineeringRegistryError:
        raise
    except (OSError, ValueError):
        raise EngineeringRegistryError("engineering_registry_invalid_or_unavailable") from None
    finally:
        if descriptor >= 0:
            os.close(descriptor)


@dataclass(frozen=True)
class EngineeringStorage:
    admission: object
    git_root: Path
    workspace_root: Path
    cache_root: Path
    archive_root: Path

    def observe(self):
        return self.admission.observe()


class EngineeringRegistry:
    def __init__(self, registration: EngineeringRegistration | None):
        if registration is not None and type(registration) is not EngineeringRegistration:
            raise EngineeringRegistryError("engineering_registration_required")
        self.registration = registration
        self._active = ContextVar("cloudhelm_engineering_storage", default=None)
        self.endpoint_context = nullcontext

    def admit(self, requested_bytes: int, *, shared: bool | None = None):
        return self._storage(requested_bytes, build_pin=False, shared=shared)

    def pin(self):
        """Keep the build filesystem mounted while submit and control share its journal."""
        return self._storage(0, build_pin=True)

    @contextmanager
    def _storage(self, requested_bytes: int, *, build_pin: bool, shared: bool | None = None):
        if self.registration is None:
            raise EngineeringRegistryError("engineering_execution_not_configured")
        if self._active.get() is not None:
            raise EngineeringRegistryError("engineering_storage_admission_nested")
        reference = self.registration.storage
        owner = DevelopmentStorage(reference.storage_id)
        use_shared = (requested_bytes == 0) if shared is None else bool(shared)
        # 只读准入使用共享锁支持多工具并发，写/空间预留继续使用排他锁。
        admission = (
            pin_reference(owner, reference, 0, build_journal=True)
            if build_pin
            else owner.admit_ref(reference, requested_bytes=requested_bytes, wait_seconds=10, shared=use_shared)
        )
        with admission as admitted:
            registration = admitted.snapshot.registration
            if (registration.scope != "local_controlled_development"
                    or not {"git", "workspace", "candidate", "cache", "archive"}.issubset(registration.allowed_purposes)):
                raise EngineeringRegistryError("engineering_storage_scope_unsupported")
            data = admitted.directory.parent
            roots = {purpose: data / purpose for purpose in ("git", "workspace", "cache", "archive")}
            for root in roots.values():
                descriptor = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
                try:
                    state = os.fstat(descriptor)
                    if (state.st_dev != os.fstat(admitted.directory_fd).st_dev
                            or state.st_uid != os.getuid() or state.st_mode & 0o077
                            or os.readlink(f"/proc/self/fd/{descriptor}") != str(root)):
                        raise EngineeringRegistryError("engineering_storage_root_mismatch")
                finally:
                    os.close(descriptor)
            storage = EngineeringStorage(admitted, roots["git"], roots["workspace"], roots["cache"], roots["archive"])
            token = self._active.set(storage)
            try:
                if build_pin or self.endpoint_context is None:
                    yield storage
                else:
                    with self.endpoint_context():
                        yield storage
                storage.observe()
            finally:
                self._active.reset(token)

    def current_storage(self) -> EngineeringStorage:
        storage = self._active.get()
        if storage is None:
            raise EngineeringRegistryError("engineering_storage_admission_required")
        storage.observe()
        return storage
