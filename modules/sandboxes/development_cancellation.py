"""任务取消时的开发环境权限核验、预留释放复核与原子收口原语。"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from sqlalchemy import func, select, update
from sqlalchemy.engine import Connection

from database.commands import get_by_id
from database.readiness import assert_schema_ready
from database.uow import UnitOfWork, require_transaction
from modules.common.errors import IdentityError
from modules.execution.tables import resource_reservations, resource_runners
from modules.identity.actors import AuthoritativeResource, actor_for_command
from modules.identity.authorization import authorize_current
from modules.identity.tables import audit_records
from modules.sandboxes.development_queries import (
    WorkspaceDevelopmentError,
    read_development_environment,
    read_development_operation_record,
)
from modules.sandboxes.development_receipts import OBSERVATION_SCHEMA, observation_digest
from modules.sandboxes.development_tables import (
    workspace_development_environment_operations as operation_table,
    workspace_development_environments as environment_table,
)
from modules.sync.events import append_event
from modules.tasks.command_support import TaskCommandContext, lock_task_access, update_task
from modules.tasks.store import fence_task_dependents_in_uow
from modules.tasks.tables import task_wait_conditions
from modules.tasks.wait_conditions import finish_wait
from modules.workspaces.operations import read_workspace_row
from packages.contracts.execution.protocol import (
    ExecutorReceipt,
    ReserveResourcesRequest,
    RunnerRegistration,
    allocation_from_receipt,
    canonical_digest,
    match_runner,
)
from packages.contracts.execution.resources import ResourceAllocation, ResourceVector
from packages.contracts.execution.storage import DevelopmentStorageRef
from packages.contracts.sandboxes.development import (
    WorkspaceDevelopmentEnvironmentObservation,
    WorkspaceDevelopmentRunnerIdentity,
    WorkspaceDevelopmentRuntimeFact,
    WorkspaceDevelopmentStopFact,
    workspace_development_operation_id,
)
from packages.contracts.tasks.results import TaskCommandResult
from packages.contracts.workspaces.git import WorkspaceBinding
from packages.contracts.workspaces.records import workspace_metadata_digest


@dataclass(frozen=True, slots=True)
class DevelopmentCancellationAccess:
    actor: Any
    task: Mapping[str, Any]
    workspace: Mapping[str, Any]
    environment: Mapping[str, Any]
    authorization: Any
    control_command: Any
    prepare_operation_id: str


def authorize_development_cancellation_in_uow(
    uow: UnitOfWork,
    environment_id: str,
    control_command_id: str,
) -> DevelopmentCancellationAccess:
    """校验取消命令与当前权限，锁定任务、工作区和开发环境行。"""
    require_transaction(uow.connection)
    assert_schema_ready(uow.connection)
    initial = read_development_environment(uow.connection, environment_id)
    command = get_by_id(uow.connection, control_command_id)
    if command is None or command.status_code != 202 or command.envelope.action != "task.cancel":
        raise IdentityError("authorization_binding_mismatch")
    try:
        cmd_result = TaskCommandResult.model_validate(command.result)
    except ValueError:
        raise IdentityError("authorization_binding_mismatch") from None

    actor = actor_for_command(uow, control_command_id)
    task, authorization = lock_task_access(uow, actor, initial["task_id"], "task.cancel")
    if task["cancel_requested_at"] is None or task["state"] in {"completed", "cancelled"}:
        raise WorkspaceDevelopmentError("workspace_development_cancellation_not_active")
    original_cancel = (
        cmd_result.outcome == "cancellation_requested"
        and task["cancel_command_id"] == control_command_id
    )
    if (
        cmd_result.task_id != task["task_id"]
        or cmd_result.control_purpose != "cancellation"
        or not (original_cancel or cmd_result.outcome == "reconciliation_requested")
    ):
        raise IdentityError("authorization_binding_mismatch")

    workspace = read_workspace_row(uow.connection, initial["workspace_id"], for_update=True)
    environment = read_development_environment(uow.connection, environment_id, for_update=True)
    if (
        task["project_id"] != environment["project_id"]
        or environment["task_id"] != task["task_id"]
        or workspace["task_id"] != task["task_id"]
        or environment["workspace_id"] != workspace["workspace_id"]
    ):
        raise WorkspaceDevelopmentError("workspace_development_scope_mismatch")

    prepare_op_id = workspace_development_operation_id("prepare", environment["created_by_command_id"])
    op_resource = AuthoritativeResource(
        environment["project_id"], "operation", prepare_op_id, task_id=task["task_id"],
    )
    authorize_current(uow, actor, op_resource, "operation.query")
    authorize_current(uow, actor, op_resource, "operation.stop")
    authorize_current(uow, actor, op_resource, "fact.archive")
    return DevelopmentCancellationAccess(
        actor=actor,
        task=task,
        workspace=workspace,
        environment=environment,
        authorization=authorization,
        control_command=command,
        prepare_operation_id=prepare_op_id,
    )


def verified_released_reservation(connection: Connection, row: Mapping[str, Any]) -> ExecutorReceipt:
    """核验预留记录已由真实执行器确认停止/关闭并完全释放全部配额与磁盘。"""
    try:
        request = ReserveResourcesRequest.model_validate(row["request_json"])
        allocation = ResourceAllocation.model_validate(row["allocation_json"])
        runner = RunnerRegistration.model_validate(row["runner_json"])
        receipt = ExecutorReceipt.model_validate(row["receipt_json"])
        identity = request.resources.identity
        if (
            identity != allocation.identity
            or receipt.identity != identity
            or identity.reservation_id != row["reservation_id"]
            or identity.operation_id != row["operation_id"]
            or identity.host_resource_pool_id != row["host_resource_pool_id"]
            or identity.executor_instance_id != row["executor_instance_id"]
            or request.resources.request_digest != allocation.creation_request_digest
            or receipt.request_digest != allocation.creation_request_digest
            or receipt.sequence == 0
            or receipt.sequence != row["receipt_sequence"]
            or allocation.pending_resource_adjustment_id is not None
        ):
            raise ValueError
        if (
            allocation.state == "released"
            and receipt.disk_reclaimed
            and identity.resource_generation < runner.resource_generation
        ):
            old = {
                "hub_incarnation": identity.hub_incarnation,
                "resource_generation": identity.resource_generation,
            }
            if connection.scalar(select(audit_records.c.decision_id).where(
                audit_records.c.authentication_source == "maintenance",
                audit_records.c.action == "maintenance.hub.authorize",
                audit_records.c.outcome == "allowed",
                audit_records.c.scope_json.contains({"retired_pools": {identity.host_resource_pool_id: old}}),
            ).limit(1)):
                runner = runner.model_copy(update=old)
        match_runner(runner, request.resources, request.backend)
        if allocation_from_receipt(allocation, receipt) != allocation:
            raise ValueError
        if (
            allocation.state != "released"
            or receipt.state not in {"stopped", "closed_unstarted"}
            or not receipt.disk_reclaimed
            or receipt.disk_remaining_bytes not in (None, 0)
            or allocation.hard_limits != ResourceVector()
            or allocation.accounted_vector != ResourceVector()
        ):
            raise ValueError
        return receipt
    except ValueError:
        raise WorkspaceDevelopmentError("workspace_development_resources_unsettled") from None


def _close_task_waits_in_uow(connection: Connection, task: Mapping[str, Any]) -> None:
    waiting_ids = connection.scalars(select(task_wait_conditions.c.wait_condition_id).where(
        task_wait_conditions.c.task_id == task["task_id"],
        task_wait_conditions.c.state == "waiting",
    )).all()
    for wait_id in waiting_ids:
        finish_wait(connection, wait_id)
    fence_task_dependents_in_uow(connection, task["task_id"], task["control_revision"])


def _spec_metadata(connection: Connection, environment: Mapping[str, Any]) -> tuple[tuple[str, ...], str | None, tuple[tuple[str, ...], ...]]:
    prepare_req = connection.scalar(select(operation_table.c.request_json).where(
        operation_table.c.environment_id == environment["environment_id"],
        operation_table.c.action == "prepare",
    ).limit(1))
    raw_spec = prepare_req.get("spec") if isinstance(prepare_req, Mapping) else None
    if not isinstance(raw_spec, Mapping):
        return (), None, ()
    services = tuple(str(item) for item in (raw_spec.get("services") or ()) if isinstance(item, str))
    dev_image = raw_spec.get("dev_image") if isinstance(raw_spec.get("dev_image"), str) else None
    setup_commands = tuple(
        tuple(str(arg) for arg in cmd)
        for cmd in (raw_spec.get("setup_commands") or ())
        if isinstance(cmd, (list, tuple)) and cmd
    )
    return services, dev_image, setup_commands


def _build_observation(
    connection: Connection,
    *,
    environment: Mapping[str, Any],
    operation_id: str,
    request_digest: str,
    binding: WorkspaceBinding,
    source_manifest_digest: str,
    state: str,
    failure_code: str | None,
    runner_id: str,
    runner_generation: int,
    evidence: dict[str, Any],
) -> WorkspaceDevelopmentEnvironmentObservation:
    services, dev_image, setup_commands = _spec_metadata(connection, environment)
    storage_ref = DevelopmentStorageRef.model_validate(environment["storage_ref_json"])
    obs_id = uuid4().hex
    obs_digest = canonical_digest({
        "observation_id": obs_id,
        "operation_id": operation_id,
        "request_digest": request_digest,
        "source_manifest_digest": source_manifest_digest,
        "state": state,
        "failure_code": failure_code,
        "evidence": evidence,
    })
    runner = WorkspaceDevelopmentRunnerIdentity(
        runner_id=runner_id,
        runner_generation=runner_generation,
        observation_id=obs_id,
        observation_digest=obs_digest,
        observed_at=datetime.now(UTC),
    )
    runtime_fact = WorkspaceDevelopmentRuntimeFact(
        status="stopped",
        process_id=None,
        runner=runner,
        binding=binding,
        source_manifest_digest=source_manifest_digest,
    )
    stop_fact = WorkspaceDevelopmentStopFact(
        outcome="confirmed_stopped",
        process_id=None,
        runner=runner,
        binding=binding,
    )
    return WorkspaceDevelopmentEnvironmentObservation(
        environment_id=environment["environment_id"],
        operation_id=operation_id,
        request_digest=request_digest,
        profile_revision=environment["profile_revision"],
        binding=binding,
        storage_ref=storage_ref,
        source_manifest_digest=source_manifest_digest,
        services=services,
        dev_image=dev_image,
        setup_commands=setup_commands,
        migration_revision=environment["migration_revision"],
        data_revision=environment["data_revision"],
        data_generation=environment["data_generation"],
        state=state,
        runtime_fact=runtime_fact,
        stop_fact=stop_fact,
        failure_code=failure_code,
    )


def _persist_disposed_state_in_uow(
    uow: UnitOfWork,
    access: DevelopmentCancellationAccess,
    *,
    open_op: Mapping[str, Any] | None,
    target_op_state: str | None,
    observation: WorkspaceDevelopmentEnvironmentObservation,
    event_command_id: str,
) -> None:
    connection = uow.connection
    env = access.environment
    obs_json = observation.model_dump(mode="json")
    obs_digest = observation_digest(observation)
    if open_op is not None and target_op_state is not None:
        res = connection.execute(update(operation_table).where(
            operation_table.c.operation_id == open_op["operation_id"],
            operation_table.c.operation_state.in_(("pending", "unknown")),
        ).values(
            operation_state=target_op_state,
            observation_json=obs_json,
            observation_digest=obs_digest,
            closed_at=func.now(),
        ))
        if res.rowcount != 1:
            raise WorkspaceDevelopmentError("workspace_development_operation_conflict")
    env_res = connection.execute(update(environment_table).where(
        environment_table.c.environment_id == env["environment_id"],
        environment_table.c.environment_revision == env["environment_revision"],
    ).values(
        workspace_revision=observation.binding.workspace_revision,
        write_generation=observation.binding.write_generation,
        binding_json=observation.binding.model_dump(mode="json"),
        binding_digest=workspace_metadata_digest(observation.binding),
        source_manifest_digest=observation.source_manifest_digest,
        state="disposed",
        runtime_fact_json=observation.runtime_fact.model_dump(mode="json"),
        health_probe_json=None,
        ready_probe_json=None,
        stop_fact_json=observation.stop_fact.model_dump(mode="json"),
        updated_at=func.now(),
    ))
    if env_res.rowcount != 1:
        raise WorkspaceDevelopmentError("workspace_development_revision_conflict")
    context = TaskCommandContext(
        uow, access.actor, access.task, access.authorization, access.control_command.envelope,
    )
    update_task(context, operation_set_revision=access.task["operation_set_revision"] + 1)
    runner = observation.stop_fact.runner
    append_event(
        connection,
        command_id=event_command_id,
        project_id=env["project_id"],
        aggregate_kind="workspace_development_environment",
        aggregate_id=env["environment_id"],
        aggregate_version=env["environment_revision"],
        event_type="workspace.development_observed",
        schema_version=OBSERVATION_SCHEMA,
        event_id="workspace-development-observation-" + runner.observation_id,
        payload=observation,
    )
    _close_task_waits_in_uow(connection, context.task)


def cancel_unstarted_development_operation_in_uow(
    uow: UnitOfWork,
    environment_id: str,
    *,
    control_command_id: str,
    runner_id: str,
    runner_generation: int,
) -> WorkspaceDevelopmentEnvironmentObservation | None:
    """在确认无任何资源预留与运行中容器后，将未启动的开发环境操作安全收敛并销毁环境记录。"""
    access = authorize_development_cancellation_in_uow(uow, environment_id, control_command_id)
    connection = uow.connection
    has_reservation = connection.scalar(select(resource_reservations.c.reservation_id).where(
        resource_reservations.c.operation_id == access.prepare_operation_id,
    ).limit(1))
    if has_reservation is not None:
        raise WorkspaceDevelopmentError("workspace_development_resources_unsettled")

    open_op = connection.execute(select(operation_table).where(
        operation_table.c.environment_id == environment_id,
        operation_table.c.operation_state.in_(("pending", "unknown")),
    ).with_for_update()).mappings().one_or_none()
    if open_op is None and access.environment["state"] == "disposed":
        _close_task_waits_in_uow(connection, access.task)
        return None

    if open_op is not None:
        intent, _, row, _, _ = read_development_operation_record(connection, open_op["operation_id"])
        binding = intent.request.binding
        source_digest = intent.request.source_manifest_digest
        operation_id = row["operation_id"]
        req_digest = row["request_digest"]
        event_command_id = row["command_id"]
        is_dispose = row["action"] == "dispose"
        obs_state = "disposed" if is_dispose else "failed"
        failure_code = None if is_dispose else "task_cancelled_before_start"
        target_op_state = "succeeded" if is_dispose else "failed"
    else:
        binding = WorkspaceBinding.model_validate(access.environment["binding_json"])
        source_digest = access.environment["source_manifest_digest"]
        operation_id = access.prepare_operation_id
        req_digest = connection.scalar(select(operation_table.c.request_digest).where(
            operation_table.c.operation_id == operation_id,
        ))
        if req_digest is None:
            raise WorkspaceDevelopmentError("workspace_development_operation_not_found", status_code=404)
        event_command_id = control_command_id
        obs_state = "disposed"
        failure_code = None
        target_op_state = None

    observation = _build_observation(
        connection,
        environment=access.environment,
        operation_id=operation_id,
        request_digest=req_digest,
        binding=binding,
        source_manifest_digest=source_digest,
        state=obs_state,
        failure_code=failure_code,
        runner_id=runner_id,
        runner_generation=runner_generation,
        evidence={"cancelled_before_start": True, "control_command_id": control_command_id},
    )
    _persist_disposed_state_in_uow(
        uow, access, open_op=open_op, target_op_state=target_op_state,
        observation=observation, event_command_id=event_command_id,
    )
    return observation


def settle_cancelled_development_environment_in_uow(
    uow: UnitOfWork,
    environment_id: str,
    *,
    control_command_id: str,
) -> WorkspaceDevelopmentEnvironmentObservation | None:
    """核验数据库中的真实资源预留已确认释放后，在单事务内收口未决操作并将环境置为 disposed。"""
    access = authorize_development_cancellation_in_uow(uow, environment_id, control_command_id)
    connection = uow.connection
    res_row = connection.execute(select(
        resource_reservations,
        resource_runners.c.registration_json.label("runner_json"),
    ).select_from(resource_reservations.outerjoin(resource_runners)).where(
        resource_reservations.c.operation_id == access.prepare_operation_id,
    )).mappings().one_or_none()
    if res_row is None:
        raise WorkspaceDevelopmentError("workspace_development_resources_unsettled")
    receipt = verified_released_reservation(connection, res_row)

    open_op = connection.execute(select(operation_table).where(
        operation_table.c.environment_id == environment_id,
        operation_table.c.operation_state.in_(("pending", "unknown")),
    ).with_for_update()).mappings().one_or_none()
    if open_op is None and access.environment["state"] == "disposed":
        _close_task_waits_in_uow(connection, access.task)
        return None

    if open_op is not None:
        intent, _, row, _, _ = read_development_operation_record(connection, open_op["operation_id"])
        binding = intent.request.binding
        source_digest = intent.request.source_manifest_digest
        operation_id = row["operation_id"]
        req_digest = row["request_digest"]
        event_command_id = row["command_id"]
        is_dispose = row["action"] == "dispose"
        obs_state = "disposed" if is_dispose else "failed"
        failure_code = None if is_dispose else "task_cancelled"
        target_op_state = "succeeded" if is_dispose else "failed"
    else:
        binding = WorkspaceBinding.model_validate(access.environment["binding_json"])
        source_digest = access.environment["source_manifest_digest"]
        operation_id = access.prepare_operation_id
        req_digest = connection.scalar(select(operation_table.c.request_digest).where(
            operation_table.c.operation_id == operation_id,
        ))
        if req_digest is None:
            raise WorkspaceDevelopmentError("workspace_development_operation_not_found", status_code=404)
        event_command_id = control_command_id
        obs_state = "disposed"
        failure_code = None
        target_op_state = None

    observation = _build_observation(
        connection,
        environment=access.environment,
        operation_id=operation_id,
        request_digest=req_digest,
        binding=binding,
        source_manifest_digest=source_digest,
        state=obs_state,
        failure_code=failure_code,
        runner_id=receipt.identity.executor_instance_id,
        runner_generation=receipt.identity.resource_generation,
        evidence={
            "control_command_id": control_command_id,
            "reservation_id": receipt.identity.reservation_id,
            "resource_receipt": receipt.model_dump(mode="json"),
        },
    )
    _persist_disposed_state_in_uow(
        uow, access, open_op=open_op, target_op_state=target_op_state,
        observation=observation, event_command_id=event_command_id,
    )
    return observation
