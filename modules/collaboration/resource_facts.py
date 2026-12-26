"""Project Task-owned resource execution barriers from the execution ledger."""

from sqlalchemy import select

from modules.collaboration.errors import TaskBoundaryError
from modules.collaboration.operation_projection import MAX_OPERATION_FACTS, merge_operation_facts
from modules.execution.operation_index import engineering_operations
from modules.execution.tables import resource_reservations, resource_runners
from modules.identity.tables import audit_records
from packages.contracts.common.references import EngineeringRef
from packages.contracts.execution.protocol import (
    PROTOCOL as RESOURCE_PROTOCOL,
    ExecutorReceipt,
    ReserveResourcesRequest,
    RunnerRegistration,
    allocation_from_receipt,
    match_runner,
)
from packages.contracts.execution.resources import ResourceAllocation, ResourceVector
from packages.contracts.tasks.control import OperationClosureFact


def _execution_closed(connection, row):
    """Accept only a bound ledger/receipt projection; disk retention remains charged."""
    try:
        request = ReserveResourcesRequest.model_validate(row["request_json"])
        allocation = ResourceAllocation.model_validate(row["allocation_json"])
        runner = RunnerRegistration.model_validate(row["runner_json"])
        receipt = ExecutorReceipt.model_validate(row["receipt_json"])
        identity = request.resources.identity
        if (identity != allocation.identity or receipt.identity != identity
                or identity.reservation_id != row["reservation_id"]
                or identity.operation_id != row["operation_id"]
                or identity.host_resource_pool_id != row["host_resource_pool_id"]
                or identity.executor_instance_id != row["executor_instance_id"]
                or request.resources.request_digest != allocation.creation_request_digest
                or receipt.request_digest != allocation.creation_request_digest
                or receipt.sequence == 0 or receipt.sequence != row["receipt_sequence"]
                or allocation.pending_resource_adjustment_id is not None):
            return False
        if (allocation.state == "released" and receipt.disk_reclaimed
                and identity.resource_generation < runner.resource_generation):
            # 换绑没有改写历史预留。仅认可维护授权实际替换过的旧身份，其他能力照常核对。
            old = {"hub_incarnation": identity.hub_incarnation, "resource_generation": identity.resource_generation}
            if connection.scalar(select(audit_records.c.decision_id).where(
                audit_records.c.authentication_source == "maintenance",
                audit_records.c.action == "maintenance.hub.authorize", audit_records.c.outcome == "allowed",
                audit_records.c.scope_json.contains({"retired_pools": {identity.host_resource_pool_id: old}}),
            ).limit(1)):
                runner = runner.model_copy(update=old)
        match_runner(runner, request.resources, request.backend)
        if allocation_from_receipt(allocation, receipt) != allocation:
            return False
        if allocation.state in {"releasing", "released"} and receipt.state in {"closed_unstarted", "stopped"}:
            return (allocation.hard_limits == ResourceVector()
                    and allocation.accounted_vector == ResourceVector(disk_bytes=allocation.accounted_vector.disk_bytes))
        return False
    except ValueError:
        # Invalid, missing or contradictory ledger facts never prove physical closure.
        return False


def merge_resource_operation_blockers(connection, task_id, operations):
    """Preserve existing facts and add/strengthen only unsettled Task-owned executions."""
    operation = engineering_operations.c
    statement = select(
        resource_reservations, resource_runners.c.registration_json.label("runner_json"),
    ).select_from(resource_reservations.join(engineering_operations).outerjoin(resource_runners)).where(
        operation.owner_kind == "task", operation.owner_id == task_id,
    ).order_by(operation.operation_id)
    by_id = {fact.operation_ref.object_id: fact for fact in operations}
    added = []
    unsettled = 0
    # Validate the full receipt before excluding a historical row from the limit.
    with connection.execute(statement.execution_options(yield_per=MAX_OPERATION_FACTS)) as result:
        for row in result.mappings():
            if _execution_closed(connection, row):
                continue
            unsettled += 1
            if unsettled > MAX_OPERATION_FACTS:
                raise TaskBoundaryError("resource_operation_scope_too_large")
            identity = row["operation_id"]
            existing = by_id.get(identity)
            if existing is not None:
                by_id[identity] = existing.model_copy(update={
                    "owner_kind": "task", "owner_id": task_id, "affects_completion": True,
                    "closure": "unknown", "closure_evidence_ref": None, "effects_recorded": False,
                })
            else:
                added.append(OperationClosureFact(
                    operation_ref=EngineeringRef(kind="operation", object_id=identity,
                                                 revision=RESOURCE_PROTOCOL, authority="execution"),
                    owner_kind="task", owner_id=task_id, affects_completion=True, closure="unknown",
                ))
    return merge_operation_facts(tuple(by_id[fact.operation_ref.object_id] for fact in operations), added)
