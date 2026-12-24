"""Task-owned admission, immutable operation bindings and shared backing ownership."""

from contextlib import contextmanager
from datetime import timedelta
from importlib import import_module

from sqlalchemy import select

from database.uow import UnitOfWork
from modules.collaboration.guards import read_task
from modules.execution.application import ResourceApplication
from modules.execution.dispatch import ResourceDispatcher
from modules.execution.registry import read_runner
from modules.execution.tables import resource_reservations
from modules.identity.actors import actor_for_command
from modules.operations.priority import build_deadline
from packages.contracts.p0.resource_contracts import AllocationIdentity, ResourceAllocation, ResourceRequest, ResourceVector
from packages.contracts.p1.resource_protocol import (
    DEVELOPMENT_BACKEND, STORAGE_BACKEND, ReserveResourcesRequest, canonical_digest, match_runner,
    resource_request_digest,
)

runner_module = "services.dev-runner."


def _reservation_id(key, storage):
    return "engineering-resource-" + canonical_digest({"key": key, "storage": storage.model_dump(mode="json")})[7:47]


def _scoped_conflict_key(prefix: str, value: str) -> str:
    candidate = f"{prefix}-{value}"
    if len(candidate) <= 160:
        return candidate
    return f"{prefix}-{canonical_digest({'value': value})[7:47]}"


class EngineeringResources:
    def __init__(self, engine, control_engine, registry):
        self.application = ResourceApplication(engine, control_engine)
        self.registry = registry
        self.registry.endpoint_context = self.storage_context

    @contextmanager
    def admitted(self):
        try:
            storage = self.registry.current_storage()
        except Exception as error:
            if str(error) != "engineering_storage_admission_required":
                raise
            with self.registry.admit(0) as storage:
                yield storage
        else:
            yield storage

    def _configuration(self):
        registration = self.registry.registration
        if registration is None or registration.resource_runner_id is None:
            raise ValueError("engineering_shared_resources_not_configured")
        with UnitOfWork(self.application.control_engine) as uow:
            process = read_runner(uow, registration.resource_runner_id)
            storage = read_runner(uow, registration.storage_runner_id)
        if (process.backend != DEVELOPMENT_BACKEND or storage.backend != STORAGE_BACKEND
                or process.storage != registration.storage or storage.storage != registration.storage
                or process.host_resource_pool_id != storage.host_resource_pool_id
                or process.storage_owner_reservation_id != registration.storage_owner_reservation_id):
            raise ValueError("engineering_resource_registration_mismatch")
        return process, storage

    def _existing(self, reservation_id):
        with UnitOfWork(self.application.control_engine) as uow:
            row = uow.connection.execute(select(resource_reservations).where(
                resource_reservations.c.reservation_id == reservation_id,
            )).mappings().one_or_none()
            if row is None:
                return None
            return ReserveResourcesRequest.model_validate(row["request_json"]), ResourceAllocation.model_validate(row["allocation_json"])

    def _dispatcher(self, registration):
        channel = import_module(runner_module + "resource_channel").ResourceChannel(registration)
        return ResourceDispatcher(self.application, channel)

    def _reserve(self, registration, reservation_id, task_id, command_id, operation_id, vector, deadline, conflicts):
        existing = self._existing(reservation_id)
        if existing is not None:
            request, allocation = existing
            if (request.resources.identity.executor_instance_id != registration.executor_instance_id
                    or request.resources.identity.resource_group_digest != registration.recipe_digest):
                raise ValueError("engineering_resource_existing_binding_mismatch")
            return request, allocation
        with UnitOfWork(self.application.control_engine) as uow:
            actor = actor_for_command(uow, command_id)
            task = read_task(uow.connection, task_id)
        request = self.reservation_request(registration, reservation_id, task, operation_id, vector, deadline, conflicts)
        try:
            result = self.application.reserve(actor, task_id, request, idempotency_key=reservation_id)
        except Exception:
            # Another Task may have acquired the same permanent backing owner.
            existing = self._existing(reservation_id)
            if existing is None or existing[0].resources.identity.executor_instance_id != registration.executor_instance_id:
                raise
            return existing
        return request, result.allocation

    @staticmethod
    def reservation_request(registration, reservation_id, task, operation_id, vector, deadline, conflicts):
        identity = AllocationIdentity(reservation_id=reservation_id, operation_id=operation_id,
            resource_group_id=reservation_id, resource_group_digest=registration.recipe_digest,
            host_resource_pool_id=registration.host_resource_pool_id,
            executor_instance_id=registration.executor_instance_id, hub_incarnation=registration.hub_incarnation,
            resource_generation=registration.resource_generation, cpu_period_us=registration.cpu_period_us,
            conflict_keys=tuple(sorted(conflicts)))
        resource = ResourceRequest(identity=identity, request_digest="sha256:" + "0" * 64,
                                   request_vector=vector, accounted_vector=vector, hard_limits=vector)
        resource = ResourceRequest.model_validate(resource.model_dump() | {"request_digest": resource_request_digest(resource)})
        return ReserveResourcesRequest(protocol_revision="p1-resources-r2", expected_version=task["version"],
            expected_control_revision=task["control_revision"], expected_input_validity_revision=task["input_validity_revision"],
            expires_at_utc=deadline, resources=resource, backend=registration.backend)

    def _storage_owner(self, registration, process, storage, task_id, command_id, deadline):
        identity = registration.storage_owner_reservation_id
        vector = ResourceVector(disk_bytes=storage.admission.snapshot.accounted_backing_bytes)
        request, allocation = self._reserve(process, identity, task_id, command_id, identity, vector, deadline, ())
        dispatcher = self._dispatcher(process)
        if allocation.state == "reserved":
            dispatcher.deliver(identity)
            allocation = dispatcher.start(identity)
        else:
            allocation = dispatcher.reconcile(identity)
        if allocation.accounted_vector.disk_bytes != vector.disk_bytes or allocation.state not in {"active", "releasing"}:
            raise ValueError("engineering_backing_ownership_unconfirmed")

    def binding(self, *, key, task_id, command_id, deadline, storage, start, preview=False, conflict_keys=None):
        process, backing = self._configuration()
        identity = _reservation_id(key, process.storage)
        existing = self._existing(identity)
        if existing is None and not start:
            return None
        if existing is None:
            self._storage_owner(self.registry.registration, backing, storage, task_id, command_id, deadline)
        profiles = import_module(runner_module + "resource_development")
        envelope = profiles.PREVIEW_ENVELOPE if preview else profiles.ENVELOPE
        conflicts = (
            tuple(conflict_keys)
            if conflict_keys is not None
            else (_scoped_conflict_key("resource-group", identity),)
        )
        request, allocation = self._reserve(
            process, identity, task_id, command_id, identity, envelope, deadline, conflicts,
        )
        if preview and (request.resources.request_vector != envelope
                        or request.resources.accounted_vector != envelope
                        or request.resources.hard_limits != envelope):
            raise ValueError("engineering_preview_requires_new_resource_reservation")
        dispatcher = self._dispatcher(process)
        if start:
            if allocation.state == "reserved":
                dispatcher.deliver(identity)
                allocation = dispatcher.start(identity)
            else:
                allocation = dispatcher.reconcile(identity)
            if allocation.state != "active":
                raise ValueError("engineering_resource_start_unconfirmed")
        context = import_module(runner_module + "resource_context")
        return context.BoundGroup(request, process, dispatcher, stopped=allocation.state == "released")

    def environment(self, access, storage, *, start=False):
        if self.registry.registration.resource_runner_id is None:
            if start:
                raise ValueError("engineering_shared_resources_not_configured")
            return None
        environment = access.environment
        preview = access.intent.request.action == "prepare" and access.client_request.preview
        scope = _scoped_conflict_key(
            "workspace-preview" if preview else "workspace-dev",
            environment["environment_id"] if preview else environment["workspace_id"],
        )
        return self.binding(key="environment:" + environment["environment_id"],
            task_id=environment["task_id"], command_id=environment["created_by_command_id"],
            deadline=environment["created_at"] + timedelta(hours=2), storage=storage, start=start,
            preview=preview, conflict_keys=(scope,))

    def build(self, record):
        """Find the original operation's group without admission or executor I/O."""
        storage = self.registry.registration.storage
        reservation_id = _reservation_id(record.operation_id, storage)
        resource = resource_reservations.c
        with UnitOfWork(self.application.control_engine) as uow:
            row = uow.connection.execute(select(resource_reservations).where(
                resource.operation_id == record.operation_id,
            )).mappings().one_or_none()
            if row is None:
                return None
            process = read_runner(uow, row["executor_instance_id"])
        request = ReserveResourcesRequest.model_validate(row["request_json"])
        allocation = ResourceAllocation.model_validate(row["allocation_json"])
        bound = request.resources.identity
        if (row["task_id"] != record.task_id or row["reservation_id"] != reservation_id
                or bound.reservation_id != reservation_id or bound.resource_group_id != reservation_id
                or bound.operation_id != record.operation_id
                or allocation.identity != bound or allocation.creation_request_digest != request.resources.request_digest
                or process.backend != DEVELOPMENT_BACKEND or process.storage != storage):
            raise ValueError("engineering_build_resource_binding_mismatch")
        match_runner(process, request.resources, request.backend)
        context = import_module(runner_module + "resource_context")
        return context.BoundGroup(request, process, self._dispatcher(process), stopped=allocation.state == "released")

    def reserve_build(self, record, storage):
        process, backing = self._configuration()
        reservation_id = _reservation_id(record.operation_id, process.storage)
        with UnitOfWork(self.application.control_engine) as uow:
            deadline = build_deadline(uow.connection, record)
        self._storage_owner(self.registry.registration, backing, storage, record.task_id, record.command_id, deadline)
        profiles = import_module(runner_module + "resource_development")
        self._reserve(process, reservation_id, record.task_id, record.command_id, record.operation_id,
                      profiles.ENVELOPE, deadline, (_scoped_conflict_key("build-op", record.operation_id),))
        group = self.build(record)
        if group is None:
            raise ValueError("engineering_build_resource_binding_mismatch")
        return group

    def start_build(self, group, gate):
        reservation_id = group.request.resources.identity.reservation_id
        gate()
        if group.dispatcher.deliver(reservation_id).state == "reserved":
            gate()
            if group.dispatcher.start(reservation_id).state == "active":
                return
        raise ValueError("engineering_resource_start_unconfirmed")

    @contextmanager
    def storage_context(self):
        registration = self.registry.registration
        if registration is None or registration.resource_runner_id is None:
            yield
            return
        context = import_module(runner_module + "resource_context")
        if context.current_group() is not None:
            yield
            return
        with UnitOfWork(self.application.control_engine) as uow:
            rows = uow.connection.execute(select(resource_reservations).where(
                resource_reservations.c.executor_instance_id == registration.resource_runner_id,
            )).mappings().all()
        live = [row for row in rows if ResourceAllocation.model_validate(row["allocation_json"]).state
                not in {"released", "releasing"}]
        if len(live) != 1:
            yield
            return
        row = live[0]
        request = ReserveResourcesRequest.model_validate(row["request_json"])
        process, _ = self._configuration()
        with context.BoundGroup(request, process, self._dispatcher(process)).context():
            yield
