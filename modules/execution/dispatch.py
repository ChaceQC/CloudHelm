"""Trusted post-commit Runner channel; receipts are queried, never publicly submitted."""

from sqlalchemy import select, update

from database.readiness import assert_schema_ready
from database.uow import UnitOfWork
from modules.sync.events import append_event
from packages.contracts.execution.protocol import (
    PROTOCOL as RESOURCE_PROTOCOL,
    ExecutorReceipt,
    ReserveResourcesRequest,
    allocation_from_receipt,
)
from packages.contracts.execution.resources import ResourceAllocation
from modules.execution.reservations import read_reservation
from .operation_index import engineering_operations
from .registry import lock_pool, read_runner
from .tables import resource_pools, resource_reservations


def check_local_ledger(application, registration, records):
    """Reject a restored local ledger older than any receipt the Hub already saw."""
    pool_id = registration.pool.host_resource_pool_id
    with UnitOfWork(application.control_engine) as uow:
        assert_schema_ready(uow.connection)
        if lock_pool(uow, pool_id) != registration:
            raise ValueError("resource_local_registration_conflict")
        columns = resource_reservations.c
        rows = uow.connection.execute(select(
            columns.reservation_id, columns.request_json, columns.receipt_sequence,
            columns.receipt_json, columns.allocation_json,
        ).where(columns.host_resource_pool_id == pool_id)).all()
    local = {request.identity.reservation_id: (request, receipt) for request, receipt in records}
    pending = set()
    for key, request, sequence, fact, allocation in rows:
        original = local.pop(key, None)
        if (allocation["state"] == "released"
                and allocation["identity"]["resource_generation"] < registration.resource_generation):
            continue
        if original is None:
            if sequence:
                raise ValueError("resource_local_ledger_behind_hub")
            continue  # Reserved in the Hub, possibly never delivered.
        resources, receipt = original
        if (resources != ReserveResourcesRequest.model_validate(request).resources
                or receipt.sequence < sequence
                or (receipt.sequence == sequence and receipt != ExecutorReceipt.model_validate(fact))):
            raise ValueError("resource_local_ledger_behind_hub")
        if receipt.sequence > sequence or allocation["state"] == "orphaned":
            pending.add(key)
    if any(request.identity.resource_generation == registration.resource_generation for request, _ in local.values()):
        raise ValueError("resource_hub_reservation_missing")
    return pending


class ResourceDispatcher:
    def __init__(self, application, runner, *, autopilot_client=None):
        self.application, self.runner = application, runner
        self.autopilot_client = (
            autopilot_client
            if autopilot_client is not None
            else getattr(application, "autopilot_client", None)
        )

    def _request(self, reservation_id):
        with UnitOfWork(self.application.control_engine) as uow:
            row = read_reservation(uow, reservation_id)
            registration = read_runner(uow, row["executor_instance_id"])
            if registration != self.runner.registration:
                raise ValueError("resource_executor_channel_binding_mismatch")
            return ReserveResourcesRequest.model_validate(row["request_json"])

    def deliver(self, reservation_id):
        request = self._request(reservation_id)
        self.runner.accept(request.resources, backend=request.backend)
        return self.reconcile(reservation_id)

    def start(self, reservation_id):
        self._request(reservation_id)
        self.runner.start(reservation_id, lambda: self.application.check_start(reservation_id))
        return self.reconcile(reservation_id)

    def stop(self, reservation_id):
        self._request(reservation_id)
        self._hold(reservation_id, "releasing")
        self.runner.stop(reservation_id)
        return self.reconcile(reservation_id)

    def reconcile(self, reservation_id, *, receipt: ExecutorReceipt | None = None):
        request = self._request(reservation_id)
        if receipt is None:
            # Query outside the Hub transaction unless the trusted Runner already supplied the receipt.
            try:
                receipt = self.runner.query(reservation_id)
            except (OSError, TimeoutError):
                return self._hold(reservation_id, "orphaned")
            if receipt is None:
                return self._hold(reservation_id, "orphaned")
            receipt = ExecutorReceipt.model_validate(receipt.model_dump(mode="python"))
        if receipt.identity != request.resources.identity or receipt.request_digest != request.resources.request_digest:
            raise ValueError("resource_receipt_identity_mismatch")
        wake_host_id: str | None = None
        wake_trigger_id: str | None = None
        with UnitOfWork(self.application.control_engine) as uow:
            assert_schema_ready(uow.connection)
            lock_pool(uow, receipt.identity.host_resource_pool_id)
            row = read_reservation(uow, reservation_id)
            current = ResourceAllocation.model_validate(row["allocation_json"])
            if receipt.sequence < row["receipt_sequence"]:
                return current
            if receipt.sequence == row["receipt_sequence"]:
                if ExecutorReceipt.model_validate(row["receipt_json"]) != receipt:
                    raise ValueError("resource_receipt_sequence_conflict")
            projected = allocation_from_receipt(current, receipt)
            if receipt.sequence == row["receipt_sequence"] and current == projected:
                return current
            changed = ResourceAllocation.model_validate(projected.model_dump() | {
                "allocation_revision": current.allocation_revision + 1,
            })
            uow.connection.execute(update(resource_reservations).where(
                resource_reservations.c.reservation_id == reservation_id,
            ).values(allocation_json=changed.model_dump(mode="json"), receipt_json=receipt.model_dump(mode="json"),
                     receipt_sequence=receipt.sequence))
            _record_observation(uow, row, changed)
            if current.state != "released" and changed.state == "released" and self.autopilot_client is not None:
                wake_host_id = uow.connection.scalar(
                    select(resource_pools.c.physical_host_id).where(
                        resource_pools.c.host_resource_pool_id == row["host_resource_pool_id"],
                    )
                )
                wake_trigger_id = f"res-{reservation_id}-{changed.allocation_revision}"
        if wake_host_id is not None and wake_trigger_id is not None and self.autopilot_client is not None:
            from modules.workflow.waking import wake_host_capacity_waiters

            wake_host_capacity_waiters(
                self.application.control_engine,
                wake_host_id,
                trigger_id=wake_trigger_id,
                client=self.autopilot_client,
            )
        return changed

    def _hold(self, reservation_id, state):
        wake_host_id: str | None = None
        wake_trigger_id: str | None = None
        with UnitOfWork(self.application.control_engine) as uow:
            row = read_reservation(uow, reservation_id)
            lock_pool(uow, row["host_resource_pool_id"])
            current = ResourceAllocation.model_validate(read_reservation(uow, reservation_id)["allocation_json"])
            # 断连不会撤回停止请求，也不能抹去已经确认的进程停止记录。
            if current.state in {state, "releasing", "released"}:
                return current
            changed = ResourceAllocation.model_validate(current.model_dump() | {
                "state": state, "allocation_revision": current.allocation_revision + 1,
            })
            uow.connection.execute(update(resource_reservations).where(
                resource_reservations.c.reservation_id == reservation_id,
            ).values(allocation_json=changed.model_dump(mode="json")))
            _record_observation(uow, row, changed)
            if current.state != "released" and changed.state == "released" and self.autopilot_client is not None:
                wake_host_id = uow.connection.scalar(
                    select(resource_pools.c.physical_host_id).where(
                        resource_pools.c.host_resource_pool_id == row["host_resource_pool_id"],
                    )
                )
                wake_trigger_id = f"res-{reservation_id}-{changed.allocation_revision}"
        if wake_host_id is not None and wake_trigger_id is not None and self.autopilot_client is not None:
            from modules.workflow.waking import wake_host_capacity_waiters

            wake_host_capacity_waiters(
                self.application.control_engine,
                wake_host_id,
                trigger_id=wake_trigger_id,
                client=self.autopilot_client,
            )
        return changed


def _record_observation(uow, row, allocation):
    project_id = uow.connection.scalar(select(engineering_operations.c.project_id).where(
        engineering_operations.c.operation_id == row["operation_id"],
    ))
    append_event(uow.connection, command_id=row["command_id"], project_id=project_id,
                 aggregate_kind="resource_reservation", aggregate_id=row["reservation_id"],
                 aggregate_version=allocation.allocation_revision, event_type="resource.observed",
                 schema_version=RESOURCE_PROTOCOL, payload=allocation)
