"""开发环境工具网关：复用公共幂等回查并在拒绝时返回当前工作区与环境现场线索。"""

from __future__ import annotations

from typing import Any

from sqlalchemy import select

from database.uow import UnitOfWork
from modules.collaboration.command_support import lock_task_access
from modules.collaboration.errors import TaskBoundaryError
from modules.identity.actors import actor_for_command
from modules.identity.errors import IdentityError
from modules.sandboxes.development_queries import (
    query_development_environment_in_uow,
    query_development_operation_in_uow,
    read_development_environment,
)
from modules.sandboxes.development_tables import (
    workspace_development_environment_operations as environment_operations,
    workspace_development_environments as environments,
)
from modules.workspaces.operations import (
    pending_workspace_operations,
    read_workspace_operation,
    read_workspace_row,
)
from modules.workspaces.safe_paths import WorkspaceFileError
from packages.contracts.agent.turns import AcceptedReceipt
from packages.contracts.agent.workspace_ops import (
    WorkspaceControlEnvironment,
    WorkspaceEnvironmentLogs,
    WorkspaceEnvironmentStatus,
    WorkspacePrepareEnvironment,
)
from packages.contracts.common.references import EngineeringRef
from packages.contracts.sandboxes.development import (
    WORKSPACE_DEVELOPMENT_OPERATION_SCHEMA,
    workspace_development_request_schema,
)
from packages.contracts.sandboxes.development_requests import (
    DisposeWorkspaceDevelopmentRequest,
    PrepareWorkspaceDevelopmentRequest,
    ResumeWorkspaceDevelopmentRequest,
    SuspendWorkspaceDevelopmentRequest,
    WorkspaceDevelopmentCommandResult,
)
from packages.contracts.workspaces.git import WorkspaceBinding
from .admission import RunDisqualified, current_run
from .command_idempotency import agent_tool_idempotency_keys, find_agent_tool_command_in_uow
from .tool_errors import rejected_response

_WORKSPACE_CONFLICT_CODES = frozenset({
    "workspace_revision_conflict",
    "workspace_write_generation_conflict",
    "workspace_operation_pending",
    "workspace_development_workspace_generation_conflict",
})
_ENVIRONMENT_CONFLICT_CODES = frozenset({
    "workspace_development_revision_conflict",
    "workspace_development_data_revision_conflict",
    "workspace_development_state_conflict",
    "workspace_development_environment_already_open",
    "workspace_development_environment_disposed",
    "workspace_development_operation_pending",
})


def _pending_workspace_ids(connection, task_id: str, workspace_id: str) -> list[str]:
    ids: list[str] = []
    for item in pending_workspace_operations(connection, task_id):
        operation_id = item.operation_ref.object_id
        intent, _ = read_workspace_operation(connection, operation_id)
        if intent.result.workspace_id == workspace_id:
            ids.append(operation_id)
    return ids


def _rejection_details_in_uow(
    connection,
    code: str,
    workspace_id: str,
    *,
    environment_id: str | None = None,
) -> dict[str, Any]:
    extra: dict[str, Any] = {"workspace_id": workspace_id}
    if environment_id is not None:
        extra["environment_id"] = environment_id
    if code in _WORKSPACE_CONFLICT_CODES:
        workspace = read_workspace_row(connection, workspace_id)
        binding = WorkspaceBinding.model_validate(workspace["binding_json"])
        extra["workspace_revision"] = binding.workspace_revision
        extra["write_generation"] = binding.write_generation
        if code == "workspace_operation_pending":
            extra["pending_operation_ids"] = _pending_workspace_ids(connection, workspace["task_id"], workspace_id)
    if code in _ENVIRONMENT_CONFLICT_CODES:
        if environment_id is not None:
            env_row = connection.execute(
                select(environments).where(environments.c.environment_id == environment_id).limit(1)
            ).mappings().one_or_none()
        else:
            env_row = connection.execute(
                select(environments).where(
                    environments.c.workspace_id == workspace_id,
                    environments.c.state != "disposed",
                ).order_by(environments.c.created_at.desc(), environments.c.environment_id.desc()).limit(1)
            ).mappings().one_or_none()
        if env_row is not None:
            extra["environment_id"] = env_row["environment_id"]
            extra["environment_state"] = env_row["state"]
            extra["environment_revision"] = env_row["environment_revision"]
            extra["data_revision"] = env_row["data_revision"]
            extra["data_generation"] = env_row["data_generation"]
        if code == "workspace_development_operation_pending":
            pending_dev_ops = connection.scalars(
                select(environment_operations.c.operation_id).where(
                    environment_operations.c.workspace_id == workspace_id,
                    environment_operations.c.operation_state.in_(("pending", "unknown")),
                ).order_by(environment_operations.c.accepted_environment_revision).limit(32)
            ).all()
            extra["pending_operation_ids"] = list(pending_dev_ops)
    return extra


def _rejection_details(
    engine,
    code: str,
    workspace_id: str,
    *,
    environment_id: str | None = None,
) -> dict[str, Any]:
    extra: dict[str, Any] = {"workspace_id": workspace_id}
    if environment_id is not None:
        extra["environment_id"] = environment_id
    if code not in _WORKSPACE_CONFLICT_CODES and code not in _ENVIRONMENT_CONFLICT_CODES:
        return extra
    try:
        with UnitOfWork(engine) as uow:
            return _rejection_details_in_uow(uow.connection, code, workspace_id, environment_id=environment_id)
    except Exception:
        return extra


def _development_receipt(result, **extra: Any):
    if result.outcome != "accepted":
        return rejected_response(result.code, **extra)
    reference = EngineeringRef(
        kind="operation",
        object_id=result.operation_id,
        revision=WORKSPACE_DEVELOPMENT_OPERATION_SCHEMA,
        authority="workspace-development",
        digest=result.request_digest,
        digest_algorithm="sha256",
    )
    return AcceptedReceipt(
        operation_id=result.operation_id,
        request_digest=result.request_digest,
        query_ref=reference,
        wait_ref=reference,
    ).model_dump(mode="json")


class WorkspaceEnvironmentGateway:
    def __init__(self, engine, application, log_reader):
        self.engine, self.application, self.log_reader = engine, application, log_reader

    def submit(self, run_id, tool_call_id, name, query: WorkspacePrepareEnvironment | WorkspaceControlEnvironment):
        env_id = getattr(query, "environment_id", None)
        try:
            prefix, key = agent_tool_idempotency_keys(run_id, tool_call_id, [name, query.model_dump(mode="json")])
            with UnitOfWork(self.engine) as uow:
                task, _, run, request, _ = current_run(uow, run_id)
                actor = actor_for_command(uow, run["source_command_id"])
                task, _ = lock_task_access(uow, actor, task["task_id"], "workspace.write")
                workspace = read_workspace_row(uow.connection, query.workspace_id, for_update=True)
                if (workspace["project_id"] != task["project_id"]
                        or workspace["task_id"] != task["task_id"]
                        or workspace["work_item_id"] != request.context.work_item_id):
                    raise TaskBoundaryError("agent_workspace_not_found", status_code=404)
                action = "prepare" if name == "workspace.prepare_environment" else query.action
                previous = find_agent_tool_command_in_uow(
                    uow,
                    actor,
                    task,
                    prefix,
                    key=key,
                    expected_schema=workspace_development_request_schema(action),
                )
                if previous is not None:
                    result = WorkspaceDevelopmentCommandResult.model_validate(previous.result)
                    if (result.action != action or result.task_id != task["task_id"]
                            or result.workspace_id != query.workspace_id
                            or action != "prepare" and result.environment_id != query.environment_id):
                        raise TaskBoundaryError("agent_tool_call_identity_conflict")
                    if result.outcome == "accepted":
                        query_development_operation_in_uow(uow, actor, result.environment_id, result.operation_id)
                        return _development_receipt(result)
                    details = _rejection_details_in_uow(
                        uow.connection, result.code, query.workspace_id, environment_id=env_id,
                    )
                    return _development_receipt(result, **details)
                if action != "prepare":
                    environment = read_development_environment(uow.connection, query.environment_id)
                    if (environment["project_id"] != task["project_id"]
                            or environment["task_id"] != task["task_id"]
                            or environment["work_item_id"] != request.context.work_item_id
                            or environment["workspace_id"] != query.workspace_id):
                        raise TaskBoundaryError("agent_workspace_environment_not_found", status_code=404)
                if self.application is None:
                    raise TaskBoundaryError("agent_workspace_environment_unavailable")
                common = dict(
                    expected_version=task["version"],
                    expected_control_revision=request.runtime_input.expected_task_control_revision,
                    expected_input_validity_revision=request.runtime_input.expected_input_validity_revision,
                    input_set_ref=request.context.input_set_ref,
                    expected_workspace_revision=query.expected_workspace_revision,
                    expected_write_generation=query.expected_write_generation,
                )
                if action == "prepare":
                    value = PrepareWorkspaceDevelopmentRequest(**common)
                else:
                    classes = {
                        "suspend": SuspendWorkspaceDevelopmentRequest,
                        "resume": ResumeWorkspaceDevelopmentRequest,
                        "dispose": DisposeWorkspaceDevelopmentRequest,
                    }
                    value = classes[action](
                        **common,
                        expected_environment_revision=query.expected_environment_revision,
                        expected_data_revision=query.expected_data_revision,
                        expected_data_generation=query.expected_data_generation,
                    )
            admit = lambda uow: current_run(uow, run_id)
            if action == "prepare":
                result = self.application.prepare(actor, query.workspace_id, value, key, admit=admit)
            else:
                result = self.application.control(actor, query.environment_id, value, key, admit=admit)
            if result.body.outcome != "accepted":
                details = _rejection_details(self.engine, result.body.code, query.workspace_id, environment_id=env_id)
                return _development_receipt(result.body, **details)
            return _development_receipt(result.body)
        except RunDisqualified:
            raise
        except (TaskBoundaryError, IdentityError, WorkspaceFileError) as error:
            details = _rejection_details(self.engine, error.code, query.workspace_id, environment_id=env_id)
            return rejected_response(error, **details)

    def query(self, run_id, name, query: WorkspaceEnvironmentStatus | WorkspaceEnvironmentLogs):
        env_id = getattr(query, "environment_id", None)
        try:
            with UnitOfWork(self.engine) as uow:
                task, _, run, request, _ = current_run(uow, run_id)
                actor = actor_for_command(uow, run["source_command_id"])
                task, _ = lock_task_access(uow, actor, task["task_id"], "resource.read")
                workspace = read_workspace_row(uow.connection, query.workspace_id)
                if (workspace["project_id"] != task["project_id"]
                        or workspace["task_id"] != task["task_id"]
                        or workspace["work_item_id"] != request.context.work_item_id):
                    raise TaskBoundaryError("agent_workspace_not_found", status_code=404)
                if name == "workspace.environment_status":
                    environment_id = uow.connection.scalar(select(environments.c.environment_id).where(
                        environments.c.workspace_id == query.workspace_id,
                    ).order_by(environments.c.created_at.desc(), environments.c.environment_id.desc()).limit(1))
                    if environment_id is None:
                        return {"workspace_id": query.workspace_id, "environment": None}
                else:
                    environment_id = query.environment_id
                row = read_development_environment(uow.connection, environment_id)
                if (row["project_id"] != task["project_id"] or row["task_id"] != task["task_id"]
                        or row["work_item_id"] != request.context.work_item_id
                        or row["workspace_id"] != query.workspace_id):
                    raise TaskBoundaryError("agent_workspace_environment_not_found", status_code=404)
                if name == "workspace.environment_status":
                    view = query_development_environment_in_uow(uow, actor, environment_id)
                    row = read_development_environment(uow.connection, environment_id)
                    return {
                        "workspace_id": query.workspace_id,
                        "environment": {
                            **view.model_dump(mode="json"),
                            "data_revision": row["data_revision"],
                            "data_generation": row["data_generation"],
                        },
                    }
                if self.log_reader is None:
                    raise TaskBoundaryError("agent_workspace_environment_logs_unavailable")
            try:
                logs = self.log_reader(environment_id, service=query.service, max_lines=query.max_lines, max_bytes=8192)
            finally:
                with UnitOfWork(self.engine) as uow:
                    current_run(uow, run_id)
            return logs
        except RunDisqualified:
            raise
        except (TaskBoundaryError, IdentityError, WorkspaceFileError) as error:
            extra: dict[str, Any] = {"workspace_id": query.workspace_id}
            if env_id is not None:
                extra["environment_id"] = env_id
            return rejected_response(error, **extra)
