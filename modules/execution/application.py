"""Application-owned transactions and a fresh start gate for trusted dispatchers."""

from sqlalchemy import func, select

from database.commands import commands
from database.readiness import assert_schema_ready
from database.uow import UnitOfWork
from modules.collaboration.command_support import lock_task_access
from modules.identity.actors import actor_for_command
from packages.contracts.p0.resource_contracts import ResourceAllocation
from packages.contracts.p1.resource_protocol import ReserveResourcesRequest, ResourceReservationView, match_runner
from .commands import reserve_in_uow
from .errors import ResourceError
from .operation_access import authorize_operation, lock_resource_operation, require_resource_progress
from .operation_index import engineering_operations, read_operation
from .registry import lock_pool, read_runner
from .tables import resource_reservations


def read_reservation(uow, reservation_id):
    row = uow.connection.execute(select(resource_reservations).where(
        resource_reservations.c.reservation_id == reservation_id,
    )).mappings().one_or_none()
    if row is None:
        raise ValueError("resource_reservation_not_found")
    return row


class ResourceApplication:
    def __init__(self, engine, control_engine):
        self.engine, self.control_engine = engine, control_engine

    def reserve(self, actor, request: ReserveResourcesRequest, *, idempotency_key):
        try:
            with UnitOfWork(self.engine) as uow:
                return reserve_in_uow(uow, actor, request, idempotency_key=idempotency_key)
        except ValueError as error:
            if type(error) is not ValueError:
                raise
            raise ResourceError(str(error)) from None

    def list(self, actor, task_id):
        with UnitOfWork(self.control_engine) as uow:
            task, _ = lock_task_access(uow, actor, task_id, "resource.read")
            r, op = resource_reservations.c, engineering_operations.c
            rows = uow.connection.execute(select(
                commands.c.created_at.label("reserved_at"), r.request_json["backend"].astext.label("backend"),
                r.allocation_json.label("allocation"), r.receipt_sequence,
                r.receipt_json["state"].astext.label("receipt_state"),
                r.receipt_json["disk_reclaimed"].label("disk_reclaimed"),
                r.receipt_json["disk_remaining_bytes"].label("disk_remaining_bytes"),
            ).select_from(resource_reservations.join(commands).join(
                engineering_operations, op.operation_id == r.operation_id,
            )).where(
                op.task_id == task_id, op.project_id == task["project_id"],
            ).order_by(
                r.allocation_json["state"].astext == "released", commands.c.created_at.desc(), r.reservation_id,
            ).limit(128))
            return tuple(ResourceReservationView.model_validate(row) for row in rows.mappings())

    def query(self, actor, operation_id):
        with UnitOfWork(self.control_engine) as uow:
            operation = read_operation(uow.connection, operation_id)
            if operation is None:
                raise ResourceError("resource_reservation_not_found")
            authorize_operation(uow, actor, operation, "resource.read")
            allocation = uow.connection.scalar(select(resource_reservations.c.allocation_json).where(
                resource_reservations.c.operation_id == operation_id,
            ))
            if allocation is None:
                raise ResourceError("resource_reservation_not_found")
            return ResourceAllocation.model_validate(allocation)

    def check_start(self, reservation_id, *, initial_launch=False):
        """Called under the executor's host lock immediately before physical start.

        This is a current authorization/expiry check, not a remote deployment
        permit or a cross-machine transaction. No caller-supplied approval flag.
        """
        with UnitOfWork(self.control_engine) as uow:
            assert_schema_ready(uow.connection)
            row = read_reservation(uow, reservation_id)
            actor = actor_for_command(uow, row["command_id"])
            request = ReserveResourcesRequest.model_validate(row["request_json"])
            operation, owner, _ = lock_resource_operation(uow, actor, request)
            require_resource_progress(uow, operation, owner, request)
            registration = lock_pool(uow, row["host_resource_pool_id"])
            current = read_reservation(uow, reservation_id)
            allocation = ResourceAllocation.model_validate(current["allocation_json"])
            identity = allocation.identity
            if initial_launch and current["receipt_sequence"] and current["receipt_json"]["state"] != "accepted":
                raise ValueError("resource_start_gate_closed")
            if (allocation.state not in {"reserved", "active"}
                    or identity.hub_incarnation != registration.hub_incarnation
                    or identity.resource_generation != registration.resource_generation
                    or request.expires_at_utc <= uow.connection.scalar(select(func.clock_timestamp()))):
                raise ValueError("resource_start_gate_closed")
            match_runner(read_runner(uow, row["executor_instance_id"]), request.resources, request.backend)
