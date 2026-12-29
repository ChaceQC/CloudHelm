"""按工程操作预留整组资源。共享工作盘由独立操作长期持有。"""

from contextlib import contextmanager
from datetime import timedelta
from importlib import import_module

from sqlalchemy import select

from database.uow import UnitOfWork
from modules.runner_gateway.application import ResourceApplication
from modules.execution.commands import reserve_in_uow
from modules.execution.dispatch import ResourceDispatcher
from modules.execution.operation_index import read_operation, register_operation
from modules.execution.registry import read_runner
from modules.execution.reservations import engineering_storage_reservation_id
from modules.execution.resource_envelopes import ENVELOPE, PREVIEW_ENVELOPE
from modules.execution.tables import resource_reservations, resource_runners
from modules.identity.actors import actor_for_command
from modules.operations.priority import build_deadline
from packages.contracts.execution.protocol import (
    DEVELOPMENT_BACKEND,
    LIFECYCLE_PROTOCOL,
    ReserveResourcesRequest,
    STORAGE_BACKEND,
    canonical_digest,
    engineering_group_id,
    match_runner,
    resource_request_digest,
    storage_operation_id,
)
from packages.contracts.execution.resources import (
    AllocationIdentity,
    ResourceAllocation,
    ResourceRequest,
    ResourceVector,
)
from packages.contracts.sandboxes.development import workspace_development_operation_id

runner_module = "services.dev-runner."


def register_storage_operation(db, backing, reservation_id, source):
    """首次使用工作盘的命令提供授权。任务结束后仍按项目保留工作盘。"""
    operation_id = storage_operation_id(reservation_id)
    digest = canonical_digest({"reservation_id": reservation_id, "executor": backing.executor_instance_id,
                               "storage": backing.storage.model_dump(mode="json")})
    register_operation(db, operation_id=operation_id, project_id=source["project_id"], kind="storage",
        owner_kind="project", owner_id=source["project_id"], command_id=source["command_id"],
        request_digest=digest, record_id=reservation_id, input_version=backing.storage.storage_id,
        authorization_action=source["authorization_action"],
        task_id=source["task_id"] if source["owner_kind"] in {"task", "human_test"} else None)
    return read_operation(db, operation_id)


def _scoped_conflict_key(prefix: str, value: str) -> str:
    candidate = f"{prefix}-{value}"
    if len(candidate) <= 160:
        return candidate
    return f"{prefix}-{canonical_digest({'value': value})[7:47]}"


class EngineeringResources:
    def __init__(self, engine, control_engine, registry):
        self.application = ResourceApplication(engine, control_engine)
        self.registry = registry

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

    def _reserve(self, process, backing, operation_id, vector, deadline, conflicts, disk_bytes):
        reservation_id = engineering_storage_reservation_id(operation_id, process.storage)
        owner_id = process.storage_owner_reservation_id
        with UnitOfWork(self.application.engine) as uow:
            db = uow.connection
            operation = read_operation(db, operation_id)
            if operation is None:
                raise ValueError("operation_not_found")
            actor = actor_for_command(uow, operation["command_id"])
            request = self.reservation_request(process, reservation_id, operation, vector, deadline, conflicts)
            result = reserve_in_uow(uow, actor, request, idempotency_key=reservation_id)
            # 当前事务已锁定资源池。首次使用工作盘时，两笔预留一起提交或回滚。
            reservations = resource_reservations.c
            owner = db.execute(select(reservations.request_json, reservations.allocation_json).where(
                reservations.reservation_id == owner_id)).one_or_none()
            if owner is None:
                storage = register_storage_operation(db, backing, owner_id, operation)
                request_disk = self.reservation_request(
                    backing, owner_id, storage, ResourceVector(disk_bytes=disk_bytes), deadline, ())
                reserve_in_uow(uow, actor, request_disk, idempotency_key=owner_id)
            else:
                disk = ReserveResourcesRequest.model_validate(owner.request_json)
                match_runner(backing, disk.resources, disk.backend)
                if (disk.resources.identity.operation_id != storage_operation_id(owner_id)
                        or disk.resources.accounted_vector.disk_bytes != disk_bytes):
                    raise ValueError("engineering_resource_existing_binding_mismatch")
                if owner.allocation_json["accounted_vector"]["disk_bytes"] != disk_bytes:
                    raise ValueError("engineering_backing_ownership_unconfirmed")
        return request, result.allocation

    @staticmethod
    def reservation_request(registration, reservation_id, operation, vector, deadline, conflicts):
        operation_id = operation["operation_id"]
        identity = AllocationIdentity(reservation_id=reservation_id, operation_id=operation_id,
            resource_group_id=engineering_group_id(operation_id), resource_group_digest=registration.recipe_digest,
            host_resource_pool_id=registration.host_resource_pool_id,
            executor_instance_id=registration.executor_instance_id, hub_incarnation=registration.hub_incarnation,
            resource_generation=registration.resource_generation, cpu_period_us=registration.cpu_period_us,
            conflict_keys=tuple(sorted(conflicts)))
        resource = ResourceRequest(identity=identity, request_digest="sha256:" + "0" * 64,
                                   request_vector=vector, accounted_vector=vector, hard_limits=vector)
        resource = ResourceRequest.model_validate(resource.model_dump() | {"request_digest": resource_request_digest(resource)})
        return ReserveResourcesRequest(protocol_revision=LIFECYCLE_PROTOCOL,
            operation_request_digest=operation["request_digest"],
            expires_at_utc=deadline, resources=resource, backend=registration.backend)

    def _storage_owner(self, process, backing, storage):
        identity = process.storage_owner_reservation_id
        _, allocation = self._existing(identity)
        dispatcher = self._dispatcher(backing)
        if allocation.state == "reserved":
            allocation = dispatcher.deliver(identity)
            if allocation.state == "reserved":
                allocation = dispatcher.start(identity)
        else:
            allocation = dispatcher.reconcile(identity)
        if (allocation.accounted_vector.disk_bytes != storage.admission.snapshot.accounted_backing_bytes
                or allocation.state not in {"active", "releasing"}):
            raise ValueError("engineering_backing_ownership_unconfirmed")

    def binding(self, *, operation_id, deadline, storage, start, preview=False, conflict_keys=None):
        process, backing = self._configuration()
        identity = engineering_storage_reservation_id(operation_id, process.storage)
        existing = self._existing(identity)
        if existing is None and not start:
            return None
        envelope = PREVIEW_ENVELOPE if preview else ENVELOPE
        if existing is None:
            conflicts = conflict_keys if conflict_keys is not None else (engineering_group_id(operation_id),)
            request, allocation = self._reserve(process, backing, operation_id, envelope, deadline, conflicts,
                                                storage.admission.snapshot.accounted_backing_bytes)
        else:
            request, allocation = existing
            match_runner(process, request.resources, request.backend)
            bound = request.resources.identity
            if (bound.operation_id != operation_id or bound.resource_group_id != engineering_group_id(operation_id)
                    or bound.reservation_id != identity or (start and request.resources.hard_limits != envelope)):
                raise ValueError("engineering_resource_existing_binding_mismatch")
        dispatcher = self._dispatcher(process)
        if start:
            self._storage_owner(process, backing, storage)
            if allocation.state == "reserved":
                allocation = dispatcher.deliver(identity)
                if allocation.state == "reserved":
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
        prepare_id = workspace_development_operation_id("prepare", environment["created_by_command_id"])
        return self.binding(operation_id=prepare_id,
            deadline=environment["created_at"] + timedelta(hours=2), storage=storage, start=start,
            preview=preview, conflict_keys=(scope,))

    def development_reservation(self, prepare_operation_id: str):
        """按开发环境 prepare 操作编号查找已有资源预留，不申请新预留也不触发执行器 I/O。"""
        from modules.sandboxes.development_cancellation import verified_released_reservation
        from modules.sandboxes.development_queries import WorkspaceDevelopmentError

        resource = resource_reservations.c
        with UnitOfWork(self.application.control_engine) as uow:
            row = uow.connection.execute(select(
                resource_reservations,
                resource_runners.c.registration_json.label("runner_json"),
            ).select_from(resource_reservations.outerjoin(resource_runners)).where(
                resource.operation_id == prepare_operation_id,
            )).mappings().one_or_none()
            if row is None:
                return None
            process = read_runner(uow, row["executor_instance_id"])
            request = ReserveResourcesRequest.model_validate(row["request_json"])
            allocation = ResourceAllocation.model_validate(row["allocation_json"])
            bound = request.resources.identity
            if (
                row["reservation_id"] != bound.reservation_id
                or bound.operation_id != prepare_operation_id
                or bound.resource_group_id != engineering_group_id(prepare_operation_id)
                or allocation.identity != bound
                or allocation.creation_request_digest != request.resources.request_digest
                or process.backend != DEVELOPMENT_BACKEND
            ):
                raise ValueError("engineering_development_resource_binding_mismatch")
            released = False
            if allocation.state == "released":
                try:
                    verified_released_reservation(uow.connection, row)
                    released = True
                except WorkspaceDevelopmentError:
                    released = False
            if not released:
                match_runner(process, request.resources, request.backend)
        context = import_module(runner_module + "resource_context")
        return context.BoundGroup(request, process, self._dispatcher(process), stopped=released)

    def build(self, record):
        """Find the original operation's group without admission or executor I/O."""
        storage = self.registry.registration.storage
        reservation_id = engineering_storage_reservation_id(record.operation_id, storage)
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
        if (request.operation_request_digest != record.request_digest or row["reservation_id"] != reservation_id
                or bound.reservation_id != reservation_id or bound.resource_group_id != engineering_group_id(record.operation_id)
                or bound.operation_id != record.operation_id
                or allocation.identity != bound or allocation.creation_request_digest != request.resources.request_digest
                or process.backend != DEVELOPMENT_BACKEND or process.storage != storage):
            raise ValueError("engineering_build_resource_binding_mismatch")
        match_runner(process, request.resources, request.backend)
        context = import_module(runner_module + "resource_context")
        return context.BoundGroup(request, process, self._dispatcher(process), stopped=allocation.state == "released")

    def reserve_build(self, record, storage):
        process, backing = self._configuration()
        with UnitOfWork(self.application.control_engine) as uow:
            deadline = build_deadline(uow.connection, record)
        self._reserve(process, backing, record.operation_id, ENVELOPE, deadline,
                      (_scoped_conflict_key("build-op", record.operation_id),),
                      storage.admission.snapshot.accounted_backing_bytes)
        self._storage_owner(process, backing, storage)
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
