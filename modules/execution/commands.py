"""Whole-group admission in the caller's short UoW; no executor I/O here."""

from uuid import uuid4

from sqlalchemy import BigInteger, func, insert, select

from database.commands import lock_and_get, save_result
from database.readiness import assert_schema_ready
from database.uow import require_transaction
from modules.sync.events import append_event
from modules.workflow.hooks import require_hook
from packages.contracts.execution.protocol import (
    PROTOCOL,
    ReservationResult,
    ReserveResourcesRequest,
    STORAGE_BACKEND,
    match_runner,
)
from packages.contracts.execution.resources import ResourceAllocation, validate_admission, vector_sum
from packages.contracts.identity.auth import CommandEnvelope, CommandIntent, request_digest
from .registry import lock_pool, read_runner
from .tables import live_in_pool, resource_reservations, resource_runners


def reserve_in_uow(uow, actor, request: ReserveResourcesRequest, *, idempotency_key):
    require_transaction(uow.connection)
    # Savepoint keeps all domain/command/event writes atomic even if the caller
    # catches a rejection and commits unrelated work in the outer transaction.
    with uow.connection.begin_nested():
        return _reserve(uow, actor, request, idempotency_key)


def _reserve(uow, actor, request, key):
    assert_schema_ready(uow.connection)
    operation, owner, authorization = require_hook("runner_gateway.lock_resource_operation")(uow, actor, request)
    grant = authorization.envelope
    intent = CommandIntent(
        request_schema_revision=PROTOCOL, caller=grant.caller, scope=grant.scope,
        target=grant.target, action=grant.action, expected_resource_revision=0,
    )
    envelope = CommandEnvelope(**intent.model_dump(), command_id=uuid4().hex,
                               idempotency_key=key, request_digest=request_digest(intent, request))
    previous = lock_and_get(uow.connection, envelope)
    if previous is not None:
        return ReservationResult.model_validate(previous.result)
    require_hook("runner_gateway.require_resource_progress")(uow, operation, owner, request)
    allocation = _reserve_group(uow, operation, envelope.command_id, request)
    result = ReservationResult(command_id=envelope.command_id, operation_id=operation["operation_id"], allocation=allocation)
    save_result(uow.connection, envelope, result, status_code=202, authorization=grant)
    append_event(uow.connection, command_id=envelope.command_id, project_id=operation["project_id"],
                 aggregate_kind="resource_reservation", aggregate_id=allocation.identity.reservation_id,
                 aggregate_version=1, event_type="resource.reserved", schema_version=PROTOCOL, payload=result)
    return result


def _reserve_group(uow, operation, command_id, request):
    resources = request.resources
    identity = resources.identity
    registration = lock_pool(uow, identity.host_resource_pool_id)
    if request.expires_at_utc <= uow.connection.scalar(select(func.clock_timestamp())):
        raise ValueError("resource_request_expired")
    if (identity.hub_incarnation != registration.hub_incarnation
            or identity.resource_generation != registration.resource_generation):
        raise ValueError("resource_control_generation_mismatch")
    runner = read_runner(uow, identity.executor_instance_id)
    match_runner(runner, resources, request.backend)
    connection = uow.connection
    reservations = resource_reservations.c
    operation_taken, reservation_taken = connection.execute(select(
        select(1).where(reservations.operation_id == identity.operation_id).exists(),
        select(1).where(reservations.reservation_id == identity.reservation_id).exists(),
    )).one()
    if operation_taken:
        raise ValueError("resource_operation_identity_already_reserved")

    allocation_json = reservations.allocation_json
    live = live_in_pool(identity.host_resource_pool_id)
    if runner.backend == STORAGE_BACKEND:
        if operation["input_version"] != runner.storage.storage_id:
            raise ValueError("resource_storage_binding_mismatch")
        runner_json = resource_runners.c.registration_json
        disk_bytes = allocation_json[("accounted_vector", "disk_bytes")].astext.cast(BigInteger)
        # LIMIT 1 made PostgreSQL scan released history when the backing had no owner.
        owners = connection.scalar(
            select(func.count()).select_from(resource_reservations).join(resource_runners).where(
                live, disk_bytes > 0, runner_json["backend"].astext == runner.backend,
                runner_json["storage"] == runner.storage.model_dump(mode="json"),
            )
        )
        if owners:
            raise ValueError("resource_storage_backing_already_owned")
    allocations = tuple(ResourceAllocation.model_validate(value) for value in connection.scalars(
        select(allocation_json).where(live),
    ))
    if any(a.identity.resource_group_id == identity.resource_group_id for a in allocations):
        raise ValueError("resource_group_already_reserved")
    if reservation_taken:
        raise ValueError("new_admission_requires_unique_reservation_identity_after_deduplication")
    deployed = require_hook("delivery.deployed_on_host")(connection, registration.pool.physical_host_id)
    deployed_occupied = vector_sum(tuple(deployed.values())).model_copy(update={"cpu_millicores": 0})
    validate_admission(registration.pool, allocations, resources, deployed=deployed_occupied)
    allocation = ResourceAllocation(identity=identity, creation_request_digest=resources.request_digest,
        allocation_revision=1, state="reserved", accounted_vector=resources.accounted_vector,
        hard_limits=resources.hard_limits)
    connection.execute(insert(resource_reservations).values(
        reservation_id=identity.reservation_id, host_resource_pool_id=identity.host_resource_pool_id,
        executor_instance_id=identity.executor_instance_id, operation_id=identity.operation_id,
        command_id=command_id, request_json=request.model_dump(mode="json"),
        allocation_json=allocation.model_dump(mode="json"),
    ))
    return allocation
