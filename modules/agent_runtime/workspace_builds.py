"""候选冻结与容器构建网关：复用公共幂等回查并在拒绝时带回环境、版本与日志角色线索。"""

from __future__ import annotations

from typing import Any

from pydantic import ValidationError
from pydantic_ai.exceptions import ToolFailed
from sqlalchemy import select

from database.uow import UnitOfWork
from modules.builds.commands import accept_build
from modules.builds.queries import build_view, read_build_intent
from modules.tasks.command_support import lock_task_access
from modules.common.errors import TaskBoundaryError
from modules.identity.actors import AuthoritativeResource, actor_for_command
from modules.identity.authorization import authorize_current
from modules.common.errors import IdentityError
from modules.sandboxes.development_tables import workspace_development_environments as development_environments
from modules.sync.tables import event_log
from modules.workflow.engineering_enqueuers import build_enqueuer, engineering_enqueuer
from modules.workspaces.commands import accept_workspace_command_in_uow
from modules.workspaces.handoff_gates import read_handoff
from modules.workspaces.operations import (
    REQUEST_SCHEMAS,
    pending_workspace_operations,
    read_workspace_operation,
    read_workspace_row,
)
from modules.workspaces.queries import query_workspace_operation_in_uow, read_physical_candidate_in_uow
from modules.common.errors import WorkspaceFileError
from packages.contracts.agent.turns import AcceptedReceipt
from packages.contracts.agent.workspace_ops import BuildRequest, BuildResult, WorkspaceSubmitCandidate
from packages.contracts.common.references import EngineeringRef
from packages.contracts.releases.build_requests import (
    BUILD_REQUEST_SCHEMA,
    BuildCommandResult,
    RequestBuildRequest,
)
from packages.contracts.workspaces.candidates import workspace_runtime_scope_id
from packages.contracts.workspaces.git import WorkspaceBinding
from packages.contracts.workspaces.requests import SubmitWorkspaceCandidateRequest, WorkspaceCommandResult
from modules.common.errors import RunDisqualified
from modules.agent_runtime.admission import current_run
from .command_idempotency import agent_tool_idempotency_keys, find_agent_tool_command_in_uow
from .operations import _receipt, task_guard_for_run, workspace_guard_for_run
from .tables import agent_runs
from .tool_errors import rejected_response

_WORKSPACE_CONFLICT_CODES = frozenset({
    "workspace_revision_conflict",
    "workspace_write_generation_conflict",
    "workspace_operation_pending",
})
_DISPOSE_BEFORE_BUILD_CODE = "workspace_development_environment_must_be_disposed_before_build"


def _current_manifest_digest_in_uow(connection, workspace) -> str:
    """在工作区行锁内读取当前工作区版本对应的文件清单摘要。"""
    files_json = workspace["files_json"]
    if files_json is None:
        raise TaskBoundaryError("workspace_not_materialized")
    binding = WorkspaceBinding.model_validate(workspace["binding_json"])
    if binding.workspace_revision == 1 and binding.write_generation == 1:
        return files_json["manifest_digest"]
    events = connection.execute(
        select(event_log.c.event_type, event_log.c.payload).where(
            event_log.c.aggregate_kind == "workspace",
            event_log.c.aggregate_id == binding.workspace_id,
            event_log.c.aggregate_version == binding.workspace_revision,
            event_log.c.event_type.in_(("workspace.operation_registered", "workspace.handoff_confirmed")),
        )
    ).mappings().all()
    for row in events:
        payload = row["payload"] or {}
        if row["event_type"] == "workspace.operation_registered":
            receipt = payload.get("receipt") or {}
            if receipt.get("outcome") == "applied" and receipt.get("after_manifest_digest"):
                return receipt["after_manifest_digest"]
        elif row["event_type"] == "workspace.handoff_confirmed":
            handoff_id = payload.get("handoff_id")
            if handoff_id:
                record = read_handoff(connection, handoff_id)
                for receipt in (record.returned, record.baseline):
                    if (
                        receipt is not None
                        and receipt.snapshot.binding.workspace_revision + 1 == binding.workspace_revision
                        and receipt.snapshot.binding.write_generation + 1 == binding.write_generation
                    ):
                        return receipt.snapshot.manifest_digest
    raise TaskBoundaryError("workspace_manifest_mismatch")


def _pending_workspace_ids(connection, task_id: str, workspace_id: str) -> list[str]:
    ids: list[str] = []
    for item in pending_workspace_operations(connection, task_id):
        operation_id = item.operation_ref.object_id
        intent, _ = read_workspace_operation(connection, operation_id)
        if intent.result.workspace_id == workspace_id:
            ids.append(operation_id)
    return ids


def _rejection_details_in_uow(connection, code: str, workspace_id: str | None) -> dict[str, Any]:
    extra: dict[str, Any] = {}
    if workspace_id is not None:
        extra["workspace_id"] = workspace_id
    if workspace_id is None:
        return extra
    if code == _DISPOSE_BEFORE_BUILD_CODE:
        env_row = connection.execute(
            select(
                development_environments.c.environment_id,
                development_environments.c.environment_revision,
                development_environments.c.data_revision,
                development_environments.c.data_generation,
            ).where(
                development_environments.c.workspace_id == workspace_id,
                development_environments.c.state != "disposed",
            ).order_by(
                development_environments.c.created_at.desc(),
                development_environments.c.environment_id.desc(),
            ).limit(1)
        ).mappings().one_or_none()
        if env_row is not None:
            extra["environment_id"] = env_row["environment_id"]
            extra["environment_revision"] = env_row["environment_revision"]
            extra["data_revision"] = env_row["data_revision"]
            extra["data_generation"] = env_row["data_generation"]
    if code in _WORKSPACE_CONFLICT_CODES:
        workspace = read_workspace_row(connection, workspace_id)
        binding = WorkspaceBinding.model_validate(workspace["binding_json"])
        extra["workspace_revision"] = binding.workspace_revision
        extra["write_generation"] = binding.write_generation
        if code == "workspace_operation_pending":
            extra["pending_operation_ids"] = _pending_workspace_ids(connection, workspace["task_id"], workspace_id)
    return extra


def _rejection_details(engine, code: str, workspace_id: str | None) -> dict[str, Any]:
    extra: dict[str, Any] = {}
    if workspace_id is not None:
        extra["workspace_id"] = workspace_id
    if workspace_id is None or (code != _DISPOSE_BEFORE_BUILD_CODE and code not in _WORKSPACE_CONFLICT_CODES):
        return extra
    try:
        with UnitOfWork(engine) as uow:
            return _rejection_details_in_uow(uow.connection, code, workspace_id)
    except Exception:
        return extra


def _candidate_receipt(result, **extra: Any):
    if result.outcome != "accepted":
        return rejected_response(result.code, **extra)
    return _receipt(result)


def _build_receipt(result, **extra: Any):
    if result.outcome != "accepted":
        return rejected_response(result.code, **extra)
    reference = EngineeringRef(
        kind="operation",
        object_id=result.operation_id,
        revision=BUILD_REQUEST_SCHEMA,
        authority="builds",
        digest=result.request_digest,
        digest_algorithm="sha256",
    )
    return AcceptedReceipt(
        operation_id=result.operation_id,
        request_digest=result.request_digest,
        query_ref=reference,
        wait_ref=reference,
    ).model_dump(mode="json")


def _previous(uow, actor, task, request, name, query, prefix, key):
    schema = REQUEST_SCHEMAS["candidate"] if name == "workspace.submit_candidate" else BUILD_REQUEST_SCHEMA
    action = "candidate.submit" if name == "workspace.submit_candidate" else "operation.request"
    previous = find_agent_tool_command_in_uow(
        uow,
        actor,
        task,
        prefix,
        key=key,
        expected_action=action,
        expected_schema=schema,
    )
    if previous is None:
        return None
    try:
        if name == "workspace.submit_candidate":
            result = WorkspaceCommandResult.model_validate(previous.result)
            if (result.kind != "candidate" or result.task_id != task["task_id"]
                    or result.workspace_id != query.workspace_id
                    or result.binding is not None and result.binding.work_item_id != request.context.work_item_id):
                raise TaskBoundaryError("agent_tool_call_identity_conflict")
            if result.outcome == "accepted":
                query_workspace_operation_in_uow(uow, actor, query.workspace_id, result.operation_id)
                return _candidate_receipt(result)
            details = _rejection_details_in_uow(uow.connection, result.code, query.workspace_id)
            return _candidate_receipt(result, **details)
        result = BuildCommandResult.model_validate(previous.result)
    except ValidationError:
        raise TaskBoundaryError("agent_tool_call_identity_conflict") from None
    if result.task_id != task["task_id"] or result.project_id != task["project_id"]:
        raise TaskBoundaryError("agent_tool_call_identity_conflict")
    if result.outcome == "accepted":
        _, record = read_build_intent(uow.connection, result.operation_id)
        if record.fixed_inputs.candidate is None:
            raise TaskBoundaryError("agent_tool_call_identity_conflict")
        binding = record.fixed_inputs.candidate.binding
        if (record.fixed_inputs.candidate.candidate_id != query.candidate_id
                or binding.workspace_id != query.workspace_id or binding.work_item_id != request.context.work_item_id):
            raise TaskBoundaryError("agent_tool_call_identity_conflict")
        authorize_current(uow, actor, AuthoritativeResource(
            task["project_id"], "operation", result.operation_id, task_id=task["task_id"]), "operation.query")
        return _build_receipt(result)
    details = _rejection_details_in_uow(uow.connection, result.code, query.workspace_id)
    return _build_receipt(result, **details)


def load_interrupted_build_result_in_uow(uow, task, run, request, call, *, origin=None):
    if "build.request" not in request.context.tool_names or call.tool_name != "build_request":
        return None
    incoming = request.runtime_input
    history_digest = incoming.committed_history.digest
    if origin is None:
        origin = uow.connection.execute(select(agent_runs.c.run_id, agent_runs.c.source_command_id).where(
            agent_runs.c.session_id == incoming.session_id,
            agent_runs.c.state.in_(("failed", "interrupted", "succeeded")),
            agent_runs.c.start_json["context"]["work_item_id"].astext == request.context.work_item_id,
            agent_runs.c.start_json["runtime_input"]["committed_history"]["digest"].astext != history_digest,
            agent_runs.c.result_json["turn"]["history_delta"]["digest"].astext == history_digest,
        ).order_by(agent_runs.c.created_at.desc()).limit(1)).one_or_none()
    if origin is None:
        return None
    actor = actor_for_command(uow, run["source_command_id"])
    if actor.principal != actor_for_command(uow, origin.source_command_id).principal:
        return None
    try:
        query = BuildRequest.model_validate(call.args_as_dict())
    except ValidationError:
        return ToolFailed("tool_execution_interrupted: previous build request arguments invalid")
    prefix, key = agent_tool_idempotency_keys(origin.run_id, call.tool_call_id, ["build.request", query.model_dump(mode="json")])
    previous = _previous(uow, actor, task, request, "build.request", query, prefix, key)
    if previous is not None:
        return previous
    # Acceptance and command receipt commit together, before any build execution.
    return ToolFailed("tool_execution_interrupted: the previous build request was not accepted")


class WorkspaceBuildGateway:
    def __init__(self, engine, client, definition_loader, result_reader):
        self.engine, self.client = engine, client
        self.definition_loader, self.result_reader = definition_loader, result_reader

    def submit(self, run_id, tool_call_id, name, query: WorkspaceSubmitCandidate | BuildRequest):
        try:
            prefix, key = agent_tool_idempotency_keys(run_id, tool_call_id, [name, query.model_dump(mode="json")])
            with UnitOfWork(self.engine) as uow:
                task, _, run, request, _ = current_run(uow, run_id)
                actor = actor_for_command(uow, run["source_command_id"])
                action = "candidate.submit" if name == "workspace.submit_candidate" else "operation.request"
                task, _ = lock_task_access(uow, actor, task["task_id"], action)
                previous = _previous(uow, actor, task, request, name, query, prefix, key)
                if name == "workspace.submit_candidate":
                    workspace = read_workspace_row(uow.connection, query.workspace_id, for_update=True)
                    if (workspace["project_id"] != task["project_id"] or workspace["task_id"] != task["task_id"]
                            or workspace["work_item_id"] != request.context.work_item_id):
                        raise TaskBoundaryError("agent_workspace_not_found", status_code=404)
                else:
                    snapshot = read_physical_candidate_in_uow(
                        uow, actor, query.workspace_id, query.candidate_id).snapshot
                    binding = snapshot.binding
                    if (snapshot.candidate_id != query.candidate_id or binding.workspace_id != query.workspace_id
                            or binding.project_id != task["project_id"] or binding.task_id != task["task_id"]
                            or binding.work_item_id != request.context.work_item_id):
                        raise TaskBoundaryError("agent_workspace_candidate_not_found", status_code=404)
                if previous is not None:
                    return previous
                if name == "workspace.submit_candidate":
                    value = SubmitWorkspaceCandidateRequest(
                        **workspace_guard_for_run(task, request, workspace),
                        expected_manifest_digest=_current_manifest_digest_in_uow(uow.connection, workspace),
                    )
                    result = accept_workspace_command_in_uow(
                        uow, actor, task["task_id"], value,
                        idempotency_key=key, workspace_id=query.workspace_id,
                        runtime_scope_for=workspace_runtime_scope_id,
                        enqueue_operation=engineering_enqueuer(self.client, "workspace"),
                    )
                    if result.body.outcome != "accepted":
                        details = _rejection_details_in_uow(uow.connection, result.body.code, query.workspace_id)
                        return _candidate_receipt(result.body, **details)
                    return _candidate_receipt(result.body)
                if self.definition_loader is None:
                    raise TaskBoundaryError("agent_build_definition_unavailable")
                acceptance_ref = request.context.acceptance_assets_ref
            definition = self.definition_loader(snapshot, acceptance_ref)
            with UnitOfWork(self.engine) as uow:
                task, _, run, request, _ = current_run(uow, run_id)
                actor = actor_for_command(uow, run["source_command_id"])
                task, _ = lock_task_access(uow, actor, task["task_id"], "operation.request")
                previous = _previous(uow, actor, task, request, name, query, prefix, key)
                if previous is not None:
                    return previous
                value = RequestBuildRequest(
                    **task_guard_for_run(task, request),
                    source_kind="candidate",
                    task_id=task["task_id"],
                    candidate_id=query.candidate_id,
                    definition=definition,
                )
                result = accept_build(
                    uow, actor, task["project_id"], value,
                    idempotency_key=key,
                    enqueue_operation=build_enqueuer(self.client),
                )
                if result.body.outcome != "accepted":
                    details = _rejection_details_in_uow(uow.connection, result.body.code, query.workspace_id)
                    return _build_receipt(result.body, **details)
                return _build_receipt(result.body)
        except RunDisqualified:
            raise
        except (TaskBoundaryError, IdentityError, WorkspaceFileError) as error:
            details = _rejection_details(self.engine, error.code, query.workspace_id)
            return rejected_response(error, **details)

    def query(self, run_id, query: BuildResult):
        try:
            with UnitOfWork(self.engine) as uow:
                task, _, run, request, _ = current_run(uow, run_id)
                actor = actor_for_command(uow, run["source_command_id"])
                task, _ = lock_task_access(uow, actor, task["task_id"], "resource.read")
                row, record = read_build_intent(uow.connection, query.operation_id)
                operation_actor = actor_for_command(uow, record.command_id)
                if (row["project_id"] != task["project_id"] or row["task_id"] != task["task_id"]
                        or record.fixed_inputs.candidate is None
                        or record.fixed_inputs.candidate.binding.work_item_id != request.context.work_item_id
                        or operation_actor.principal != actor.principal):
                    raise TaskBoundaryError("agent_operation_not_found", status_code=404)
                authorize_current(uow, actor, AuthoritativeResource(
                    task["project_id"], "operation", query.operation_id, task_id=task["task_id"]), "operation.query")
                view = build_view(uow.connection, record).model_dump(mode="json")
                if self.result_reader is None:
                    raise TaskBoundaryError("agent_build_result_unavailable")
                definition = record.fixed_inputs.definition
                log_role = query.log_role or definition.entry_service or definition.output_roles[0]
                if log_role not in definition.output_roles:
                    raise TaskBoundaryError(
                        "build_log_role_not_found",
                        status_code=422,
                        details={
                            "requested_role": log_role,
                            "available_roles": list(definition.output_roles),
                        },
                    )
            try:
                diagnostics = self.result_reader(
                    record, log_role=log_role, log_offset=query.log_offset, max_bytes=query.max_bytes,
                )
            finally:
                with UnitOfWork(self.engine) as uow:
                    current_run(uow, run_id)
            return {"build": view, "diagnostics": diagnostics}
        except RunDisqualified:
            raise
        except (TaskBoundaryError, IdentityError, WorkspaceFileError) as error:
            return rejected_response(error, operation_id=query.operation_id)
