"""查询开发环境和操作，执行前核对当前授权、工作区写入权及环境版本。"""

from dataclasses import dataclass
from typing import Any, Mapping

from sqlalchemy import and_, or_, select
from sqlalchemy.engine import Connection

from database.commands import get_by_id
from database.uow import UnitOfWork, require_transaction
from modules.tasks.command_support import lock_task_access
from modules.common.errors import TaskBoundaryError
from modules.tasks.guards import require_ordinary_progress
from modules.tasks.records import read_registered_reference
from modules.tasks.tables import task_inputs
from modules.execution.operation_index import engineering_operations
from modules.execution.reservations import SandboxOperation, release_pending
from modules.execution.tables import resource_reservations
from modules.identity.actors import AuthoritativeResource, actor_for_command
from modules.identity.authorization import authorize_current
from modules.sync.tables import event_log
from modules.sandboxes.development_tables import (
    workspace_development_environment_operations as operation_table,
    workspace_development_environments as environment_table,
)
from modules.workspaces.operations import current_engineering_input, read_workspace_row
from packages.contracts.common.primitives import Contract, Identifier
from packages.contracts.common.references import EngineeringRef
from packages.contracts.identity.auth import request_digest
from packages.contracts.sandboxes.development import (
    DisposeWorkspaceDevelopmentEnvironment,
    PrepareWorkspaceDevelopmentEnvironment,
    ResetWorkspaceDevelopmentData,
    ResumeWorkspaceDevelopmentEnvironment,
    SuspendWorkspaceDevelopmentEnvironment,
    WORKSPACE_DEVELOPMENT_OPERATION_SCHEMA,
    WorkspaceDevelopmentEnvironmentObservation,
    WorkspaceDevelopmentEnvironmentOperationIntent,
    WorkspaceDevelopmentEnvironmentSpec,
    workspace_development_operation_digest,
    workspace_development_operation_id,
    workspace_development_request_schema,
)
from packages.contracts.sandboxes.development_requests import (
    DisposeWorkspaceDevelopmentRequest,
    PrepareWorkspaceDevelopmentRequest,
    ResetWorkspaceDevelopmentDataRequest,
    ResumeWorkspaceDevelopmentRequest,
    SuspendWorkspaceDevelopmentRequest,
    WorkspaceDevelopmentCommandResult,
    WorkspaceDevelopmentEnvironmentListView,
    WorkspaceDevelopmentEnvironmentView,
    WorkspaceDevelopmentOperationView,
    WorkspaceDevelopmentRequest,
)
from packages.contracts.tasks.control import OperationClosureFact
from packages.contracts.workspaces.git import WorkspaceBinding
from packages.contracts.workspaces.records import workspace_metadata_digest

DEVELOPMENT_OPERATION_SCHEMA = WORKSPACE_DEVELOPMENT_OPERATION_SCHEMA
DEVELOPMENT_OPERATION_EVENT = "workspace.development_operation_accepted"
DEVELOPMENT_OPERATION_EVENT_PREFIX = "workspace-development-intent-"
DEVELOPMENT_OPERATION_ACTION = "workspace.write"
DEVELOPMENT_STOP_ACTION = "operation.stop"
PREFLIGHT_DIAGNOSTIC_SCHEMA = "workspace-development-admission-diagnostic-r1"
PREFLIGHT_EVENT_TYPE = "workspace.development_admission_failed"


def is_development_preflight_diagnostic(raw: Any) -> bool:
    return isinstance(raw, Mapping) and raw.get("schema_revision") == PREFLIGHT_DIAGNOSTIC_SCHEMA


def parse_development_diagnostic(raw: Any) -> dict[str, Any] | None:
    if not is_development_preflight_diagnostic(raw):
        return None
    return {
        key: raw[key]
        for key in (
            "schema_revision",
            "operation_id",
            "environment_id",
            "request_digest",
            "operation_state",
            "phase",
            "error_code",
            "failure_code",
            "error_type",
            "detail",
            "recorded_at",
        )
        if key in raw
    }


def parse_development_observation(raw: Any) -> WorkspaceDevelopmentEnvironmentObservation | None:
    if raw is None or is_development_preflight_diagnostic(raw):
        return None
    return WorkspaceDevelopmentEnvironmentObservation.model_validate(raw)


def allowed_development_command_actions(action: str) -> tuple[str, ...]:
    if action == "dispose":
        return (DEVELOPMENT_OPERATION_ACTION, DEVELOPMENT_STOP_ACTION)
    return (DEVELOPMENT_OPERATION_ACTION,)

_INTERNAL_REQUEST_TYPES = {
    "prepare": PrepareWorkspaceDevelopmentEnvironment,
    "suspend": SuspendWorkspaceDevelopmentEnvironment,
    "resume": ResumeWorkspaceDevelopmentEnvironment,
    "reset_data": ResetWorkspaceDevelopmentData,
    "dispose": DisposeWorkspaceDevelopmentEnvironment,
}
_PUBLIC_REQUEST_TYPES = {
    "prepare": PrepareWorkspaceDevelopmentRequest,
    "suspend": SuspendWorkspaceDevelopmentRequest,
    "resume": ResumeWorkspaceDevelopmentRequest,
    "reset_data": ResetWorkspaceDevelopmentDataRequest,
    "dispose": DisposeWorkspaceDevelopmentRequest,
}


class WorkspaceDevelopmentError(TaskBoundaryError):
    """Public-safe development-environment boundary failures."""


class _ScopedDevelopmentRequest(Contract):
    workspace_id: Identifier | None
    environment_id: Identifier | None
    request: WorkspaceDevelopmentRequest


@dataclass(frozen=True, slots=True)
class DevelopmentOperationAccess:
    intent: WorkspaceDevelopmentEnvironmentOperationIntent
    client_request: WorkspaceDevelopmentRequest
    task: Mapping[str, Any]
    workspace: Mapping[str, Any]
    environment: Mapping[str, Any]
    authorization: Any
    reconciliation_only: bool


def _parse_request(action: str, raw: Mapping[str, Any], request_types):
    model = request_types.get(action)
    if model is None:
        raise ValueError
    return model.model_validate(raw)


def current_task_input_set_ref(connection: Connection, task: Mapping[str, Any]) -> EngineeringRef:
    """在当前任务行锁内读取该任务最新有效输入集引用。"""
    require_transaction(connection)
    key = connection.scalar(select(task_inputs.c.input_set_key).where(
        task_inputs.c.task_id == task["task_id"],
        task_inputs.c.input_validity_revision == task["input_validity_revision"],
    ))
    if key is None:
        raise WorkspaceDevelopmentError("workspace_input_not_current")
    return read_registered_reference(connection, task["project_id"], key).reference


def development_command_digest(envelope, request, *, workspace_id=None, environment_id=None):
    body = _ScopedDevelopmentRequest(
        workspace_id=workspace_id, environment_id=environment_id, request=request,
    )
    return request_digest(envelope, body)


def read_development_environment(connection: Connection, environment_id: str, *, for_update=False):
    require_transaction(connection)
    if for_update:
        # Keep the API role's read-only table grant while serializing changes after Task lock.
        import hashlib

        import rfc8785
        from sqlalchemy import func

        digest = hashlib.sha256(rfc8785.dumps(["cloudhelm.workspace-development-environment.v1", environment_id])).digest()
        connection.execute(select(func.pg_advisory_xact_lock(int.from_bytes(digest[:8], "big", signed=True))))
    row = connection.execute(select(environment_table).where(
        environment_table.c.environment_id == environment_id,
    )).mappings().one_or_none()
    if row is None:
        raise WorkspaceDevelopmentError("workspace_development_environment_not_found", status_code=404)
    return row


def read_development_operation_record(connection: Connection, operation_id: str):
    """Validate the command, event, and ledger row that jointly define one intent."""
    require_transaction(connection)
    row = connection.execute(select(operation_table).where(
        operation_table.c.operation_id == operation_id,
    )).mappings().one_or_none()
    if row is None:
        raise WorkspaceDevelopmentError("workspace_development_operation_not_found", status_code=404)
    command = get_by_id(connection, row["command_id"])
    event = connection.execute(select(event_log).where(
        event_log.c.event_id == DEVELOPMENT_OPERATION_EVENT_PREFIX + row["command_id"],
    )).mappings().one_or_none()
    if command is None or event is None:
        raise WorkspaceDevelopmentError("workspace_development_operation_invalid")
    try:
        stored = dict(row["request_json"])
        client_raw = stored.pop("client_request")
        internal_request = _parse_request(row["action"], stored, _INTERNAL_REQUEST_TYPES)
        client_request = _parse_request(row["action"], client_raw, _PUBLIC_REQUEST_TYPES)
        intent = WorkspaceDevelopmentEnvironmentOperationIntent.model_validate(event["payload"])
        result = WorkspaceDevelopmentCommandResult.model_validate(command.result)
        envelope = command.envelope
        request = intent.request
        binding = request.binding
        is_prepare = type(request) is PrepareWorkspaceDevelopmentEnvironment
        expected_data_revision = (request.spec.data_revision if is_prepare
                                  else request.expected_data_revision)
        expected_data_generation = (request.spec.data_generation if is_prepare
                                    else request.expected_data_generation)
        data_revision_ok = (row["data_revision"] == expected_data_revision if is_prepare
                            else expected_data_revision is None or row["data_revision"] == expected_data_revision)
        data_generation_ok = (row["data_generation"] == expected_data_generation if is_prepare
                              else expected_data_generation is None or row["data_generation"] == expected_data_generation)
        scope_ok = (
            envelope.scope.project_id == row["project_id"]
            and envelope.scope.resource_kind == "task" and envelope.scope.resource_id == row["task_id"]
            and envelope.target == envelope.scope
            and envelope.action in allowed_development_command_actions(row["action"])
        )
        if not all((
            type(internal_request) is type(intent.request), internal_request == request,
            row["operation_id"] == request.operation_id == operation_id,
            row["environment_id"] == request.environment_id,
            row["action"] == request.action,
            row["project_id"] == binding.project_id and row["task_id"] == binding.task_id,
            row["workspace_id"] == binding.workspace_id,
            row["workspace_revision"] == binding.workspace_revision,
            row["write_generation"] == binding.write_generation,
            row["binding_json"] == binding.model_dump(mode="json"),
            row["binding_digest"] == workspace_metadata_digest(binding),
            row["source_manifest_digest"] == request.source_manifest_digest,
            row["request_digest"] == intent.request_digest == workspace_development_operation_digest(request),
            row["accepted_environment_revision"] == intent.accepted_environment_revision,
            row["expected_environment_revision"] + 1 == intent.accepted_environment_revision,
            data_revision_ok,
            data_generation_ok,
            row["command_request_digest"] == envelope.request_digest,
            row["authorization_decision_id"] == command.authorization_decision_id,
            command.status_code == 202 and result.outcome == "accepted",
            result.command_id == row["command_id"] == request.command_id,
            result.task_id == row["task_id"] and result.workspace_id == row["workspace_id"],
            result.environment_id == row["environment_id"] and result.operation_id == operation_id,
            result.action == row["action"] and result.request_digest == intent.request_digest,
            result.environment_revision == intent.accepted_environment_revision,
            result.version == client_request.expected_version + 1,
            result.control_revision == client_request.expected_control_revision,
            envelope.request_schema_revision == workspace_development_request_schema(row["action"]),
            envelope.expected_resource_revision == client_request.expected_version,
            envelope.request_digest == row["command_request_digest"] == development_command_digest(
                envelope, client_request, workspace_id=row["workspace_id"],
                environment_id=None if row["action"] == "prepare" else row["environment_id"],
            ),
            intent.accepted_environment_revision == row["expected_environment_revision"] + 1,
            scope_ok,
            event["command_id"] == result.command_id and event["project_id"] == row["project_id"],
            event["aggregate_kind"] == "workspace_development_environment"
            and event["aggregate_id"] == row["environment_id"],
            event["aggregate_version"] == intent.accepted_environment_revision,
            event["event_type"] == DEVELOPMENT_OPERATION_EVENT
            and event["schema_version"] == DEVELOPMENT_OPERATION_SCHEMA,
            is_prepare or client_request.expected_environment_revision == request.expected_environment_revision,
            type(request) is not ResetWorkspaceDevelopmentData
            or client_request.target_data_revision == request.target_data_revision,
        )):
            raise ValueError
        if is_prepare:
            spec = WorkspaceDevelopmentEnvironmentSpec.model_validate(request.spec.model_dump(mode="python"))
            environment = read_development_environment(connection, row["environment_id"])
            toolchain_json = None if spec.toolchain is None else spec.toolchain.model_dump(mode="json")
            if (spec.environment_id != row["environment_id"] or spec.binding != binding
                    or spec.storage_ref.model_dump(mode="json") != environment["storage_ref_json"]
                    or toolchain_json != environment["toolchain_json"]
                    or spec.migration_revision != environment["migration_revision"]):
                raise ValueError
        elif request.source_manifest_digest != row["source_manifest_digest"]:
            raise ValueError
        return intent, client_request, row, result, event["created_at"]
    except (ValueError, TypeError, KeyError, AttributeError):
        raise WorkspaceDevelopmentError("workspace_development_operation_invalid") from None


def read_development_operation(uow: UnitOfWork, operation_id: str, *, reconciliation=False):
    """Recheck live authority and Workspace binding before any new Runner effect."""
    require_transaction(uow.connection)
    intent, client_request, row, result, _ = read_development_operation_record(uow.connection, operation_id)
    command = get_by_id(uow.connection, row["command_id"])
    actor = actor_for_command(uow, row["command_id"])
    task, authorization = lock_task_access(uow, actor, row["task_id"], command.envelope.action)
    authorize_current(uow, actor, AuthoritativeResource(
        row["project_id"], "operation", operation_id, task_id=row["task_id"],
    ), "operation.query")
    workspace = read_workspace_row(uow.connection, row["workspace_id"], for_update=True)
    environment = read_development_environment(uow.connection, row["environment_id"], for_update=True)
    if (task["project_id"] != row["project_id"] or environment["task_id"] != row["task_id"]
            or environment["workspace_id"] != row["workspace_id"] or workspace["task_id"] != row["task_id"]):
        raise WorkspaceDevelopmentError("workspace_development_scope_mismatch")
    if row["operation_state"] not in {"pending", "unknown"} and not reconciliation:
        raise WorkspaceDevelopmentError("workspace_development_operation_not_pending")
    if environment["environment_revision"] != intent.accepted_environment_revision and not reconciliation:
        raise WorkspaceDevelopmentError("workspace_development_revision_stale")
    if not reconciliation and client_request.action not in {"suspend", "dispose"}:
        from modules.workspaces.handoff_gates import require_workspace_writer

        require_workspace_writer(uow.connection, workspace, actor, "development")
        task = require_ordinary_progress(
            uow.connection, row["task_id"], expected_version=task["version"],
            expected_control_revision=client_request.expected_control_revision,
            expected_input_validity_revision=result.input_validity_revision,
            allowed_states=("draft", "active"),
        )
        current_engineering_input(
            uow.connection, task, current_task_input_set_ref(uow.connection, task),
        )
        current_binding = WorkspaceBinding.model_validate(workspace["binding_json"])
        if current_binding != intent.request.binding:
            raise WorkspaceDevelopmentError("workspace_development_binding_stale")
    return DevelopmentOperationAccess(
        intent=intent, client_request=client_request, task=task, workspace=workspace,
        environment=environment, authorization=authorization, reconciliation_only=reconciliation,
    )


def pending_development_operations(connection: Connection, task_id: str):
    """Project unsettled, real development intents into the Task completion barrier."""
    require_transaction(connection)
    op = engineering_operations.c
    rows = connection.execute(select(op.operation_id).join(
        operation_table, operation_table.c.operation_id == op.record_id,
    ).where(
        op.kind == "development", op.owner_kind == "task", op.owner_id == task_id,
        operation_table.c.operation_state.in_(("pending", "unknown")),
    ).order_by(op.operation_id).limit(129)).all()
    if len(rows) > 128:
        raise WorkspaceDevelopmentError("workspace_development_operation_scope_too_large")
    pending = []
    for (operation_id,) in rows:
        intent, _, row, _, _ = read_development_operation_record(connection, operation_id)
        reference = EngineeringRef(
            kind="operation", object_id=operation_id, revision=DEVELOPMENT_OPERATION_SCHEMA,
            authority="workspaces", digest=intent.request_digest, digest_algorithm="sha256",
        )
        pending.append(OperationClosureFact(
            operation_ref=reference, owner_kind="task", owner_id=task_id,
            affects_completion=True, closure="unknown",
        ))
    return tuple(pending)


def pending_development_cancellation_blockers(
    connection: Connection,
    task_id: str,
    *,
    exclude_operation_ids: frozenset[str] = frozenset(),
):
    """任务取消阶段检查尚未销毁的开发环境及其尚未确认释放/回收磁盘的资源预留。"""
    require_transaction(connection)
    env = environment_table.c
    res = resource_reservations.c
    prepare_op_expr = "workspace-dev-env-prepare-" + env.created_by_command_id
    unreleased = and_(res.reservation_id.is_not(None), release_pending())
    rows = connection.execute(select(
        env.environment_id,
        env.state,
        env.created_by_command_id,
        unreleased.label("resource_unreleased"),
    ).select_from(
        environment_table.outerjoin(resource_reservations, res.operation_id == prepare_op_expr),
    ).where(
        env.task_id == task_id,
        or_(env.state != "disposed", unreleased),
    ).order_by(env.environment_id).limit(129)).mappings().all()
    if len(rows) > 128:
        raise WorkspaceDevelopmentError("workspace_development_operation_scope_too_large")
    blockers = []
    for row in rows:
        prepare_op_id = workspace_development_operation_id("prepare", row["created_by_command_id"])
        if prepare_op_id in exclude_operation_ids:
            continue
        reason = (
            "development_resource_stop_unconfirmed"
            if row["resource_unreleased"]
            else "development_environment_still_active"
        )
        blockers.append(SandboxOperation(
            operation_ref=EngineeringRef(
                kind="operation",
                object_id=prepare_op_id,
                revision=DEVELOPMENT_OPERATION_SCHEMA,
                authority="sandboxes",
            ),
            owner_kind="task",
            owner_id=task_id,
            affects_completion=True,
            closure="unknown",
            environment_id=row["environment_id"],
            reason_code=reason,
        ))
    return tuple(blockers)


def _build_environment_view(connection: Connection, row: Mapping[str, Any]) -> WorkspaceDevelopmentEnvironmentView:
    environment_id = row["environment_id"]
    recent_observations = connection.execute(select(operation_table.c.observation_json).where(
        operation_table.c.environment_id == environment_id,
        operation_table.c.observation_json.is_not(None),
    ).order_by(operation_table.c.accepted_environment_revision.desc()).limit(16)).scalars().all()
    observation = None
    for raw_obs in recent_observations:
        parsed = parse_development_observation(raw_obs)
        if parsed is not None:
            observation = parsed
            break
    pending = connection.execute(select(operation_table.c.operation_id).where(
        operation_table.c.environment_id == environment_id,
        operation_table.c.operation_state.in_(("pending", "unknown")),
    ).order_by(operation_table.c.accepted_environment_revision).limit(129)).scalars().all()
    if len(pending) > 128:
        raise WorkspaceDevelopmentError("workspace_development_operation_scope_too_large")
    services = observation.services if observation is not None and observation.services else ()
    if not services:
        prepare_req = connection.scalar(select(operation_table.c.request_json).where(
            operation_table.c.environment_id == environment_id,
            operation_table.c.action == "prepare",
        ).limit(1))
        if isinstance(prepare_req, Mapping):
            raw_spec = prepare_req.get("spec")
            if isinstance(raw_spec, Mapping) and isinstance(raw_spec.get("services"), list):
                services = tuple(str(item) for item in raw_spec["services"] if isinstance(item, str))
    return WorkspaceDevelopmentEnvironmentView(
        environment_id=environment_id, workspace_id=row["workspace_id"],
        binding=WorkspaceBinding.model_validate(row["binding_json"]),
        profile_revision=row["profile_revision"],
        environment_revision=row["environment_revision"], state=row["state"],
        services=services,
        data_revision=row["data_revision"],
        data_generation=row["data_generation"],
        pending_operation_ids=tuple(pending), latest_observation=observation,
        created_at=row["created_at"], updated_at=row["updated_at"],
    )


def query_development_environment_in_uow(uow, actor, environment_id):
    initial = read_development_environment(uow.connection, environment_id)
    task, _ = lock_task_access(uow, actor, initial["task_id"], "resource.read")
    row = read_development_environment(uow.connection, environment_id, for_update=True)
    if row["task_id"] != task["task_id"] or row["project_id"] != task["project_id"]:
        raise WorkspaceDevelopmentError("workspace_development_environment_not_found", status_code=404)
    return _build_environment_view(uow.connection, row)


def list_task_development_environments(uow, actor, project_id: str, task_id: str) -> WorkspaceDevelopmentEnvironmentListView:
    require_transaction(uow.connection)
    task, _ = lock_task_access(uow, actor, task_id, "resource.read")
    if task["project_id"] != project_id:
        raise WorkspaceDevelopmentError("workspace_development_task_not_found", status_code=404)
    rows = uow.connection.execute(select(environment_table).where(
        environment_table.c.project_id == project_id,
        environment_table.c.task_id == task_id,
    ).order_by(environment_table.c.created_at.desc(), environment_table.c.environment_id.desc()).limit(128)).mappings().all()
    items = tuple(_build_environment_view(uow.connection, row) for row in rows)
    return WorkspaceDevelopmentEnvironmentListView(items=items)


def query_development_operation_in_uow(uow, actor, environment_id, operation_id):
    require_transaction(uow.connection)
    target = uow.connection.execute(select(operation_table).where(
        operation_table.c.operation_id == operation_id,
    )).mappings().one_or_none()
    if target is None or target["environment_id"] != environment_id:
        raise WorkspaceDevelopmentError("workspace_development_operation_not_found", status_code=404)
    task, _ = lock_task_access(uow, actor, target["task_id"], "resource.read")
    authorize_current(uow, actor, AuthoritativeResource(
        target["project_id"], "operation", operation_id, task_id=target["task_id"],
    ), "operation.query")
    if target["task_id"] != task["task_id"]:
        raise WorkspaceDevelopmentError("workspace_development_operation_not_found", status_code=404)
    intent, _, row, result, accepted_at = read_development_operation_record(uow.connection, operation_id)
    observation = parse_development_observation(row["observation_json"])
    return WorkspaceDevelopmentOperationView(
        result=result, accepted_environment_revision=intent.accepted_environment_revision,
        operation_state=row["operation_state"], accepted_at=accepted_at, closed_at=row["closed_at"],
        observation=observation,
    )
