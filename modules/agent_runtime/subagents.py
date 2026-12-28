"""主会话动态子 Agent 编排网关：派生、消息投递、状态查询、等待唤醒、三方合并与取消。"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from pydantic_ai.exceptions import CallDeferred
from sqlalchemy import func, insert, select, update

from database.commands import lock_and_get, save_result
from database.notifications import AGENT_INPUTS_CHANNEL, AGENT_STREAM_CHANNEL, notify_in_uow
from database.uow import UnitOfWork
from modules.common.errors import IdentityError, RunDisqualified, TaskBoundaryError, WorkspaceFileError
from modules.common.text_safety import safe_context_text
from modules.identity.actors import actor_for_command
from modules.identity.authorization import authorize_current
from modules.sync.events import append_event
from modules.sync.tables import event_log
from modules.tasks.command_support import TaskCommandContext, lock_task_access
from modules.tasks.guards import read_declaration, task_resource
from modules.tasks.store import insert_work_item_in_uow, update_work_item_by_id_in_uow
from modules.tasks.tables import work_items
from modules.tasks.writable_paths import is_path_allowed, read_writable_policy
from modules.workflow.engineering_enqueuers import engineering_enqueuer
from modules.workspaces.commands import accept_workspace_command_in_uow, create_workspace_in_uow
from modules.workspaces.handoff_gates import active_handoff, read_returned_handoff_spec
from modules.workspaces.operations import (
    REQUEST_SCHEMAS, current_engineering_input, pending_workspace_operations, read_workspace_operation,
)
from modules.workspaces.queries import workspace_read_spec_in_uow
from modules.workspaces.receipts import read_workspace_registration
from modules.workspaces.tables import current_workspaces
from packages.contracts.agent.runtime import RuntimeStartRequest
from packages.contracts.agent.subagents import (
    AgentCancelRequest, AgentIntegrateRequest, AgentSendRequest, AgentSpawnRequest,
    AgentStatusRequest, AgentWaitRequest, SubagentConflictFile, SubagentIntegrateResult,
)
from packages.contracts.identity.auth import CommandEnvelope, CommandIntent, request_digest
from packages.contracts.tasks.work_items import WorkItemRunSpec
from packages.contracts.workspaces.git import WorkspaceBinding, WorkspaceFile, content_digest
from packages.contracts.workspaces.requests import (
    CreateWorkspaceRequest, MaterializeWorkspaceRequest, MutateWorkspaceFileRequest, WorkspaceCommandResult,
)
from .admission import check_new_run_budget, current_run
from .command_idempotency import agent_tool_identity, find_agent_tool_command_in_uow
from .registration import read_agent_workspace
from .session_input_continuation import (
    build_continuation_request_in_uow, enqueue_and_emit_run_in_uow, open_session_wait_id,
)
from .session_store import append_session_turn_in_uow
from .subagent_ops import (
    MAX_SUBAGENTS_PER_PRIMARY, SUBAGENT_WAIT_PREFIX, SUBAGENT_WAIT_SCHEMA, SubagentWaitPayload,
    access_mode_for_kind, attach_changed_files, best_effort_cancel_workflows,
    build_subagent_status_snapshots_in_uow, cancel_single_session_in_uow, cancel_task_sessions_in_uow,
    collect_descendant_session_ids_in_uow, create_and_enqueue_subagent_in_uow, is_subagent_settled_in_uow,
    notify_parent_subagent_waits_in_uow, read_subagent_wait_result_in_uow, record_subagent_event_in_uow,
    release_cancelled_subagent_work_item_in_uow, resolve_subagent_policy_in_uow,
    sanitize_subagent_text, validate_subagent_writable_globs,
)
from .tables import agent_runs, agent_session_inputs, agent_sessions
from .tool_errors import rejected_response
from .work_item_capabilities import require_formal_preview_in_uow
from .work_item_run import build_work_item_run_spec, read_work_item_run_inputs

__all__ = (
    "SubagentGateway",
    "read_subagent_wait_result_in_uow",
    "notify_parent_subagent_waits_in_uow",
    "release_cancelled_subagent_work_item_in_uow",
    "cancel_task_sessions_in_uow",
)

_ACTIVE_STATES = frozenset({"queued", "running", "waiting_external"})
_IDLE_STATES = frozenset({"waiting_input", "idle", "paused", "failed"})
_MAX_PENDING_INPUTS = 64


def _noop_enqueue(*_args, **_kwargs) -> None:
    return None


def _require_primary_session(session: Mapping[str, Any], request: RuntimeStartRequest) -> None:
    if session["session_kind"] != "primary" or request.policy.role != "developer":
        raise TaskBoundaryError("subagent_spawn_only_primary_allowed", status_code=403)


def _existing_spawn_response_in_uow(
    connection, *, task_id: str, parent_session_id: str, child_session_id: str, default_branch: str,
) -> dict[str, Any] | None:
    existing = connection.execute(select(agent_sessions).where(agent_sessions.c.session_id == child_session_id)).mappings().one_or_none()
    if existing is None:
        return None
    if existing["parent_session_id"] != parent_session_id or existing["task_id"] != task_id:
        raise TaskBoundaryError("agent_tool_call_identity_conflict")
    latest_run_id = connection.scalar(
        select(agent_runs.c.run_id).where(agent_runs.c.session_id == child_session_id)
        .order_by(agent_runs.c.created_at.desc(), agent_runs.c.run_id.desc()).limit(1)
    )
    is_write = existing["session_kind"] == "subagent_write"
    workspace_id, branch = None, default_branch
    if is_write and existing["work_item_id"] is not None:
        workspace_id = connection.scalar(select(current_workspaces.c.workspace_id).where(
            current_workspaces.c.task_id == task_id, current_workspaces.c.work_item_id == existing["work_item_id"],
        ))
        req_json = connection.scalar(select(work_items.c.run_requirements_json).where(
            work_items.c.task_id == task_id, work_items.c.work_item_id == existing["work_item_id"],
        ))
        sub_meta = req_json.get("subagent") if isinstance(req_json, dict) else None
        if isinstance(sub_meta, dict) and isinstance(sub_meta.get("branch"), str):
            branch = sub_meta["branch"]
    elif not is_write and latest_run_id is not None:
        start_json = connection.scalar(select(agent_runs.c.start_json).where(agent_runs.c.run_id == latest_run_id))
        ws_json = ((start_json or {}).get("context") or {}).get("work_item_spec", {}).get("workspace")
        if isinstance(ws_json, dict):
            workspace_id = ws_json.get("workspace_id")
    payload: dict[str, Any] = {
        "status": "spawned", "child_session_id": existing["session_id"],
        "title": existing["title"] or existing["session_id"],
        "access_mode": access_mode_for_kind(existing["session_kind"]), "state": existing["state"],
        "work_item_id": existing["work_item_id"], "workspace_id": workspace_id, "run_id": latest_run_id,
    }
    if is_write:
        payload["branch"] = branch
    return payload


def _load_owned_child_session(
    connection, *, task_id: str, parent_session_id: str, child_session_id: str, for_update: bool = False,
) -> Mapping[str, Any]:
    stmt = select(agent_sessions).where(
        agent_sessions.c.session_id == child_session_id,
        agent_sessions.c.parent_session_id == parent_session_id,
        agent_sessions.c.task_id == task_id, agent_sessions.c.deleted_at.is_(None),
    )
    child = connection.execute(stmt.with_for_update() if for_update else stmt).mappings().one_or_none()
    if child is None:
        raise TaskBoundaryError("subagent_not_found", status_code=404)
    return child


def _normalize_conflicts(raw_conflicts: Any) -> tuple[SubagentConflictFile, ...]:
    items: list[SubagentConflictFile] = []
    for entry in (raw_conflicts or ())[:128]:
        if isinstance(entry, SubagentConflictFile):
            items.append(entry)
            continue
        path = entry["path"] if isinstance(entry, Mapping) else getattr(entry, "path", "")
        excerpt = entry.get("excerpt", "") if isinstance(entry, Mapping) else getattr(entry, "excerpt", "")
        items.append(SubagentConflictFile(path=str(path)[:1024], excerpt=safe_context_text(str(excerpt or ""))[:8192]))
    return tuple(items)


def _normalize_expected_file(value: Any) -> WorkspaceFile | None:
    if value is None or isinstance(value, WorkspaceFile):
        return value
    return WorkspaceFile.model_validate(value)


def _has_pending_workspace_ops(connection, task_id: str, workspace_id: str) -> bool:
    for item in pending_workspace_operations(connection, task_id):
        intent, _ = read_workspace_operation(connection, item.operation_ref.object_id)
        if intent.result.workspace_id == workspace_id:
            return True
    return False


def _insert_subagent_input_row(
    connection, *, input_id: str, child_id: str, task_id: str, source_command_id: str,
    parent_session_id: str, request: AgentSendRequest, content: str, state: str,
    run_id: str | None = None,
):
    now = connection.scalar(select(func.clock_timestamp()))
    connection.execute(insert(agent_session_inputs).values(
        input_id=input_id, session_id=child_id, task_id=task_id, source_command_id=source_command_id,
        sender_kind="parent_agent", sender_id=parent_session_id, mode=request.mode,
        interrupt_streaming=request.interrupt_streaming, content=content, model_override_json=None,
        state=state, consumed_by_run_id=run_id, created_at=now, updated_at=now,
        consumed_at=now if state == "consumed" else None,
    ))
    return now


class SubagentGateway:
    """为主会话提供动态子 Agent 编排的 6 个工具。"""

    def __init__(
        self, engine, client, *, subagent_bridge=None, stage_workspace_content=None,
        apply_workspace_edit=None, engineering_registration=None, preview_installation=None,
    ):
        self.engine, self.client = engine, client
        self.subagent_bridge = subagent_bridge
        self.stage_workspace_content = stage_workspace_content
        self.apply_workspace_edit = apply_workspace_edit
        self.engineering_registration = engineering_registration
        self.preview_installation = preview_installation

    def spawn(self, run_id: str, tool_call_id: str, request: AgentSpawnRequest) -> dict[str, Any]:
        try:
            if request.access_mode == "write_isolated":
                return self._spawn_write_isolated(run_id, tool_call_id, request)
            return self._spawn_read_only(run_id, tool_call_id, request)
        except (RunDisqualified, CallDeferred):
            raise
        except (TaskBoundaryError, IdentityError, WorkspaceFileError) as error:
            return rejected_response(error)

    def _spawn_read_only(self, run_id: str, tool_call_id: str, request: AgentSpawnRequest) -> dict[str, Any]:
        stable_id = agent_tool_identity(run_id, tool_call_id)
        child_session_id, child_run_id = f"subagent-{stable_id[:24]}", f"agent-sub-{stable_id[:32]}"
        with UnitOfWork(self.engine) as uow:
            task, parent_session, run, parent_request, _ = current_run(uow, run_id)
            _require_primary_session(parent_session, parent_request)
            parent_session_id = parent_session["session_id"]
            replayed = _existing_spawn_response_in_uow(
                uow.connection, task_id=task["task_id"], parent_session_id=parent_session_id,
                child_session_id=child_session_id, default_branch="",
            )
            if replayed is not None:
                return replayed
            self._enforce_spawn_limit_in_uow(uow.connection, parent_session_id)

            actor = actor_for_command(uow, run["source_command_id"])
            authorization = authorize_current(uow, actor, task_resource(task), "task.command")
            parent_wi_id = parent_request.context.work_item_id
            parent_item = uow.connection.execute(select(work_items).where(
                work_items.c.task_id == task["task_id"], work_items.c.work_item_id == parent_wi_id,
            )).mappings().one()
            inputs = read_work_item_run_inputs(uow.connection, task, parent_item, role=parent_request.policy.role)
            _, policy_protected = read_writable_policy(uow.connection, task["project_id"], inputs.declaration)
            child_policy, binding = resolve_subagent_policy_in_uow(
                uow.connection, task["project_id"], parent_request.policy,
                access_mode="read_only", model_name=request.model_name, reasoning_effort=request.reasoning_effort,
            )
            check_new_run_budget(
                uow.connection, task, inputs.declaration.budget, child_policy,
                item=parent_item, assignment=None, context_limit=parent_request.context.budget_limit, binding=binding,
            )
            readonly_ws = handoff = None
            if request.base_from == "parent_current":
                raw_ws = uow.connection.scalar(select(current_workspaces.c.binding_json).where(
                    current_workspaces.c.task_id == task["task_id"], current_workspaces.c.work_item_id == parent_wi_id,
                ))
                if raw_ws is not None:
                    readonly_ws = WorkspaceBinding.model_validate(raw_ws)
                    handoff = read_returned_handoff_spec(uow.connection, readonly_ws)
            spec = WorkItemRunSpec(
                goal=request.goal, acceptance_method_ref=inputs.acceptance.method_ref,
                required_check_ids=inputs.acceptance.required_check_ids, prerequisites=(), workspace=readonly_ws,
                writable_globs=(), protected_globs=policy_protected, dependency_candidates={}, handoff=handoff,
            )
            create_and_enqueue_subagent_in_uow(
                uow, self.client, task=task, parent_session_id=parent_session_id, parent_run_id=run_id,
                source_command_id=run["source_command_id"], tool_call_id=tool_call_id,
                child_session_id=child_session_id, child_run_id=child_run_id,
                context_id=f"context-sub-{stable_id[:32]}", title=request.title, goal=request.goal,
                work_item_id=parent_wi_id, work_item_revision=parent_item["revision"], inputs=inputs,
                policy=child_policy, work_item_spec=spec, permission_revision=authorization.envelope.permission_revision,
                permission_scopes=("task.command", "resource.read", "operation.query"),
                budget_limit=parent_request.context.budget_limit,
            )
            return {
                "status": "spawned", "child_session_id": child_session_id, "title": request.title,
                "access_mode": "read_only", "state": "queued", "work_item_id": parent_wi_id,
                "workspace_id": readonly_ws.workspace_id if readonly_ws is not None else None, "run_id": child_run_id,
            }

    def _spawn_write_isolated(self, run_id: str, tool_call_id: str, request: AgentSpawnRequest) -> dict[str, Any]:
        stable_id = agent_tool_identity(run_id, tool_call_id)
        short_id = stable_id[:12]
        ids = {
            "stable_id": stable_id, "child_session_id": f"subagent-{stable_id[:24]}",
            "child_run_id": f"agent-sub-{stable_id[:32]}", "work_item_id": f"subagent-wi-{short_id}",
            "branch_name": f"cloudhelm/subagent/{short_id}",
        }
        replayed, prep = self._prepare_write_isolated_in_uow(run_id, request, ids)
        if replayed is not None:
            return replayed

        def _load_child_spec():
            with UnitOfWork(self.engine) as spec_uow:
                return workspace_read_spec_in_uow(
                    spec_uow, actor_for_command(spec_uow, prep["source_command_id"]), prep["child_workspace_id"],
                )

        try:
            prepared = self.subagent_bridge.prepare_subagent_workspace(
                materialize_operation_id=prep["materialize_op_id"], parent_spec=prep["parent_spec"],
                child_spec_loader=_load_child_spec, branch_name=ids["branch_name"], base_from=request.base_from,
            )
        except Exception:
            self._mark_work_item_failed(ids["work_item_id"], "subagent_workspace_prepare_failed")
            raise
        try:
            return self._finalize_write_isolated_in_uow(run_id, tool_call_id, request, ids, prep, prepared)
        except Exception:
            self._mark_work_item_failed(ids["work_item_id"], "subagent_spawn_enqueue_failed")
            raise

    def _prepare_write_isolated_in_uow(
        self, run_id: str, request: AgentSpawnRequest, ids: dict[str, str],
    ) -> tuple[dict[str, Any] | None, dict[str, Any]]:
        with UnitOfWork(self.engine) as uow:
            task, parent_session, run, parent_request, _ = current_run(uow, run_id)
            _require_primary_session(parent_session, parent_request)
            parent_session_id = parent_session["session_id"]
            replayed = _existing_spawn_response_in_uow(
                uow.connection, task_id=task["task_id"], parent_session_id=parent_session_id,
                child_session_id=ids["child_session_id"], default_branch=ids["branch_name"],
            )
            if replayed is not None:
                return replayed, {}
            if self.subagent_bridge is None:
                raise TaskBoundaryError("subagent_bridge_unavailable")
            self._enforce_spawn_limit_in_uow(uow.connection, parent_session_id)
            actor = actor_for_command(uow, run["source_command_id"])
            write_access = authorize_current(uow, actor, task_resource(task), "workspace.write")
            inputs, child_policy, effective_globs = self._validate_write_spawn_inputs_in_uow(
                uow, task=task, parent_request=parent_request, request=request, work_item_id=ids["work_item_id"],
            )
            parent_spec = self._load_parent_spec_in_uow(
                uow, actor, task["task_id"], parent_request.context.work_item_id, required=request.base_from == "parent_current",
            )
            insert_work_item_in_uow(uow.connection, {
                "work_item_id": ids["work_item_id"], "task_id": task["task_id"],
                "declaration_id": task["declaration_id"], "revision": 1, "state": "running", "required": False,
                "goal": request.goal, "owner_session_id": ids["child_session_id"],
                "run_requirements_json": {
                    "writable_globs": list(effective_globs),
                    "subagent": {
                        "parent_session_id": parent_session_id, "access_mode": "write_isolated",
                        "branch": ids["branch_name"], "base_from": request.base_from,
                        "base_commit": task["rework_base_commit"] or inputs.declaration.source_ref.revision,
                        "title": request.title,
                    },
                },
            })
            child_ws_id, mat_op_id = self._create_and_accept_child_workspace_in_uow(
                uow, actor=actor, task=task, write_access=write_access, inputs=inputs,
                work_item_id=ids["work_item_id"], goal=request.goal, stable_id=ids["stable_id"],
            )
            return None, {
                "source_command_id": run["source_command_id"], "child_workspace_id": child_ws_id,
                "materialize_op_id": mat_op_id, "parent_spec": parent_spec, "child_policy": child_policy,
            }

    def _validate_write_spawn_inputs_in_uow(
        self, uow, *, task, parent_request: RuntimeStartRequest, request: AgentSpawnRequest, work_item_id: str,
    ):
        parent_item = uow.connection.execute(select(work_items).where(
            work_items.c.task_id == task["task_id"], work_items.c.work_item_id == parent_request.context.work_item_id,
        )).mappings().one()
        inputs = read_work_item_run_inputs(uow.connection, task, parent_item, role=parent_request.policy.role)
        policy_writable, policy_protected = read_writable_policy(uow.connection, task["project_id"], inputs.declaration)
        effective_globs = validate_subagent_writable_globs(request.writable_globs, policy_writable, policy_protected)
        child_policy, binding = resolve_subagent_policy_in_uow(
            uow.connection, task["project_id"], parent_request.policy,
            access_mode="write_isolated", model_name=request.model_name, reasoning_effort=request.reasoning_effort,
        )
        require_formal_preview_in_uow(
            uow, inputs.requirements,
            engineering_registration=self.engineering_registration, preview_installation=self.preview_installation,
        )
        check_new_run_budget(
            uow.connection, task, inputs.declaration.budget, child_policy,
            item=parent_item, assignment=None, context_limit=parent_request.context.budget_limit, binding=binding,
        )
        if uow.connection.scalar(select(work_items.c.work_item_id).where(work_items.c.work_item_id == work_item_id)) is not None:
            raise TaskBoundaryError(
                "subagent_workspace_prepare_failed", details={"hint": "上次准备隔离工作区未完成，请重新发起派生请求。"},
            )
        return inputs, child_policy, effective_globs

    def _finalize_write_isolated_in_uow(
        self, run_id: str, tool_call_id: str, request: AgentSpawnRequest,
        ids: dict[str, str], prep: dict[str, Any], prepared,
    ) -> dict[str, Any]:
        with UnitOfWork(self.engine) as uow:
            task, parent_session, run, parent_request, _ = current_run(uow, run_id)
            actor = actor_for_command(uow, run["source_command_id"])
            authorization = authorize_current(uow, actor, task_resource(task), "task.command")
            child_item = uow.connection.execute(select(work_items).where(
                work_items.c.task_id == task["task_id"], work_items.c.work_item_id == ids["work_item_id"],
            ).with_for_update()).mappings().one()
            updated_req = dict(child_item["run_requirements_json"] or {})
            sub_meta = {**dict(updated_req.get("subagent") or {}), "base_commit": prepared.base_commit,
                        "branch": prepared.branch_name or ids["branch_name"]}
            updated_req["subagent"] = sub_meta
            update_work_item_by_id_in_uow(uow.connection, ids["work_item_id"], {"run_requirements_json": updated_req})
            child_item_view = {**child_item, "run_requirements_json": updated_req}
            inputs = read_work_item_run_inputs(uow.connection, task, child_item_view, role="subagent_write")
            child_binding = read_agent_workspace(uow.connection, task["task_id"], ids["work_item_id"])
            if child_binding is None:
                raise TaskBoundaryError("agent_workspace_not_found", status_code=404)
            child_spec = build_work_item_run_spec(uow.connection, child_item_view, inputs, child_binding)
            create_and_enqueue_subagent_in_uow(
                uow, self.client, task=task, parent_session_id=parent_session["session_id"], parent_run_id=run_id,
                source_command_id=run["source_command_id"], tool_call_id=tool_call_id,
                child_session_id=ids["child_session_id"], child_run_id=ids["child_run_id"],
                context_id=f"context-sub-{ids['stable_id'][:32]}", title=request.title, goal=request.goal,
                work_item_id=ids["work_item_id"], work_item_revision=child_item["revision"], inputs=inputs,
                policy=prep["child_policy"], work_item_spec=child_spec,
                permission_revision=authorization.envelope.permission_revision,
                permission_scopes=("task.command", "workspace.write", "resource.read", "operation.query"),
                budget_limit=parent_request.context.budget_limit, branch_name=sub_meta["branch"],
            )
            return {
                "status": "spawned", "child_session_id": ids["child_session_id"], "title": request.title,
                "access_mode": "write_isolated", "state": "queued", "work_item_id": ids["work_item_id"],
                "workspace_id": child_binding.workspace_id, "branch": sub_meta["branch"], "run_id": ids["child_run_id"],
            }

    def _enforce_spawn_limit_in_uow(self, connection, parent_session_id: str) -> None:
        count = int(connection.scalar(select(func.count()).select_from(agent_sessions).where(
            agent_sessions.c.parent_session_id == parent_session_id,
        )) or 0)
        if count >= MAX_SUBAGENTS_PER_PRIMARY:
            raise TaskBoundaryError(
                "subagent_limit_exceeded",
                details={"limit": MAX_SUBAGENTS_PER_PRIMARY, "hint": "单个主会话最多派生 16 个子 Agent。"},
            )

    def _load_parent_spec_in_uow(self, uow, actor, task_id: str, parent_work_item_id: str, *, required: bool):
        parent_ws_id = uow.connection.scalar(select(current_workspaces.c.workspace_id).where(
            current_workspaces.c.task_id == task_id, current_workspaces.c.work_item_id == parent_work_item_id,
        ))
        if parent_ws_id is None:
            if required:
                raise TaskBoundaryError("agent_workspace_not_found", status_code=404)
            return None
        try:
            return workspace_read_spec_in_uow(uow, actor, parent_ws_id)
        except (TaskBoundaryError, WorkspaceFileError):
            if required:
                raise
            return None

    def _create_and_accept_child_workspace_in_uow(
        self, uow, *, actor, task, write_access, inputs, work_item_id: str, goal: str, stable_id: str,
    ) -> tuple[str, str]:
        resource = task_resource(task)
        create_req = CreateWorkspaceRequest(
            expected_version=task["version"], expected_control_revision=task["control_revision"],
            expected_input_validity_revision=task["input_validity_revision"],
            input_set_ref=inputs.input_set_ref, goal=goal,
        )
        ws_intent = CommandIntent(
            request_schema_revision=REQUEST_SCHEMAS["create"], caller=actor.principal,
            scope=resource.scope, target=resource.target_scope, action="workspace.write",
            expected_resource_revision=task["version"],
        )
        ws_envelope = CommandEnvelope(
            **ws_intent.model_dump(), command_id=f"subws-{stable_id[:32]}",
            idempotency_key=f"subagent-create-ws-{stable_id}", request_digest=request_digest(ws_intent, create_req),
        )
        if lock_and_get(uow.connection, ws_envelope) is not None:
            raise TaskBoundaryError("subagent_workspace_prepare_failed")
        ws_ctx = TaskCommandContext(uow, actor, task, write_access, ws_envelope)
        registration = current_engineering_input(uow.connection, task, inputs.input_set_ref)
        ws_result, status_code = create_workspace_in_uow(ws_ctx, create_req, registration, work_item={"work_item_id": work_item_id})
        save_result(uow.connection, ws_envelope, ws_result, status_code=status_code, authorization=write_access.envelope)
        binding = ws_result.binding
        mat_req = MaterializeWorkspaceRequest(
            expected_version=ws_ctx.task["version"], expected_control_revision=ws_ctx.task["control_revision"],
            expected_input_validity_revision=ws_ctx.task["input_validity_revision"],
            input_set_ref=inputs.input_set_ref,
            expected_workspace_revision=binding.workspace_revision, expected_write_generation=binding.write_generation,
        )
        mat_result = accept_workspace_command_in_uow(
            uow, actor, task["task_id"], mat_req, idempotency_key=f"subagent-mat-{stable_id}",
            workspace_id=binding.workspace_id, enqueue_operation=_noop_enqueue,
        ).body
        if mat_result.outcome != "accepted":
            raise TaskBoundaryError(mat_result.code)
        return binding.workspace_id, mat_result.operation_id

    def _mark_work_item_failed(self, work_item_id: str, reason: str) -> None:
        try:
            with UnitOfWork(self.engine) as fail_uow:
                update_work_item_by_id_in_uow(
                    fail_uow.connection, work_item_id,
                    {"state": "failed", "owner_session_id": None, "blocked_reason": reason},
                )
        except Exception:
            pass

    def send(self, run_id: str, tool_call_id: str, request: AgentSendRequest) -> dict[str, Any]:
        try:
            stable_id = agent_tool_identity(run_id, tool_call_id)
            input_id, sanitized = "submsg-" + stable_id[:32], sanitize_subagent_text(request.content)
            with UnitOfWork(self.engine) as uow:
                task, parent_session, run, _, _ = current_run(uow, run_id)
                parent_session_id = parent_session["session_id"]
                child = _load_owned_child_session(
                    uow.connection, task_id=task["task_id"], parent_session_id=parent_session_id,
                    child_session_id=request.child_session_id, for_update=True,
                )
                replayed = self._replay_send_in_uow(uow.connection, input_id=input_id, parent_session_id=parent_session_id, child=child)
                if replayed is not None:
                    return replayed
                item_state = uow.connection.scalar(select(work_items.c.state).where(
                    work_items.c.task_id == task["task_id"], work_items.c.work_item_id == child["work_item_id"],
                ))
                if item_state is None or item_state == "cancelled":
                    raise TaskBoundaryError("subagent_work_item_cancelled")
                active_run_id = uow.connection.scalar(select(agent_runs.c.run_id).where(
                    agent_runs.c.session_id == child["session_id"], agent_runs.c.state.in_(("queued", "running")),
                ).limit(1))
                if active_run_id is not None or open_session_wait_id(uow.connection, child["session_id"]) is not None or child["state"] in _ACTIVE_STATES:
                    return self._queue_subagent_input_in_uow(
                        uow.connection, task=task, parent_session_id=parent_session_id, parent_run_id=run_id,
                        source_command_id=run["source_command_id"], tool_call_id=tool_call_id, child=child,
                        input_id=input_id, request=request, sanitized=sanitized, active_run_id=active_run_id,
                    )
                if child["state"] not in _IDLE_STATES:
                    raise TaskBoundaryError("agent_session_not_accepting_input", status_code=409)
                return self._start_idle_subagent_in_uow(
                    uow, task=task, parent_session_id=parent_session_id, parent_run_id=run_id,
                    source_command_id=run["source_command_id"], tool_call_id=tool_call_id, child=child,
                    input_id=input_id, new_run_id="agent-msg-" + stable_id[:32], request=request, sanitized=sanitized,
                )
        except (RunDisqualified, CallDeferred):
            raise
        except (TaskBoundaryError, IdentityError, WorkspaceFileError) as error:
            return rejected_response(error)

    def _replay_send_in_uow(self, connection, *, input_id: str, parent_session_id: str, child) -> dict[str, Any] | None:
        existing = connection.execute(select(agent_session_inputs).where(
            agent_session_inputs.c.input_id == input_id,
        )).mappings().one_or_none()
        if existing is None:
            return None
        if existing["session_id"] != child["session_id"] or existing["sender_id"] != parent_session_id:
            raise TaskBoundaryError("agent_tool_call_identity_conflict")
        status = "started" if existing["state"] == "consumed" else "queued"
        run_id = existing["consumed_by_run_id"]
        if run_id is None and status == "queued":
            run_id = connection.scalar(select(agent_runs.c.run_id).where(
                agent_runs.c.session_id == child["session_id"], agent_runs.c.state.in_(("queued", "running")),
            ).limit(1))
        return {"status": status, "child_session_id": child["session_id"], "input_id": input_id, "mode": existing["mode"], "run_id": run_id}

    def _queue_subagent_input_in_uow(
        self, connection, *, task, parent_session_id: str, parent_run_id: str, source_command_id: str,
        tool_call_id: str, child, input_id: str, request: AgentSendRequest, sanitized: str, active_run_id: str | None,
    ) -> dict[str, Any]:
        child_id = child["session_id"]
        pending_count = int(connection.scalar(select(func.count()).select_from(agent_session_inputs).where(
            agent_session_inputs.c.session_id == child_id, agent_session_inputs.c.state == "pending",
        )) or 0)
        if pending_count >= _MAX_PENDING_INPUTS:
            raise TaskBoundaryError("agent_session_input_queue_full", status_code=409)
        now = _insert_subagent_input_row(
            connection, input_id=input_id, child_id=child_id, task_id=task["task_id"],
            source_command_id=source_command_id, parent_session_id=parent_session_id,
            request=request, content=sanitized, state="pending",
        )
        connection.execute(update(agent_sessions).where(agent_sessions.c.session_id == child_id).values(last_activity_at=now))
        notify_in_uow(connection, AGENT_INPUTS_CHANNEL, child_id)
        notify_in_uow(connection, AGENT_STREAM_CHANNEL, child_id)
        if active_run_id is not None:
            notify_in_uow(connection, AGENT_STREAM_CHANNEL, active_run_id)
        record_subagent_event_in_uow(
            connection, parent_session_id=parent_session_id, child_session_id=child_id,
            run_id=parent_run_id, tool_call_id=tool_call_id,
            payload={"event": "message_queued", "child_session_id": child_id, "input_id": input_id, "mode": request.mode, "run_id": active_run_id},
        )
        return {"status": "queued", "child_session_id": child_id, "input_id": input_id, "mode": request.mode, "run_id": active_run_id}

    def _start_idle_subagent_in_uow(
        self, uow, *, task, parent_session_id: str, parent_run_id: str, source_command_id: str,
        tool_call_id: str, child, input_id: str, new_run_id: str, request: AgentSendRequest, sanitized: str,
    ) -> dict[str, Any]:
        child_id = child["session_id"]
        previous_start = uow.connection.scalar(
            select(agent_runs.c.start_json).where(agent_runs.c.session_id == child_id)
            .order_by(agent_runs.c.created_at.desc(), agent_runs.c.run_id.desc()).limit(1)
        )
        if previous_start is None:
            raise TaskBoundaryError("agent_session_has_no_previous_run", status_code=409)
        actor = actor_for_command(uow, source_command_id)
        authorization = authorize_current(uow, actor, task_resource(task), "task.command")
        next_request = build_continuation_request_in_uow(
            uow, actor=actor, task=task, session=child, authorization=authorization,
            old=RuntimeStartRequest.model_validate(previous_start), new_run_id=new_run_id, content=sanitized,
            override=None, sender_is_human=False, force_start_developer_work=False,
            engineering_registration=self.engineering_registration, preview_installation=self.preview_installation,
        )
        enqueue_and_emit_run_in_uow(
            uow, self.client, command_id=source_command_id, task=task, session=child, next_request=next_request,
        )
        _insert_subagent_input_row(
            uow.connection, input_id=input_id, child_id=child_id, task_id=task["task_id"],
            source_command_id=source_command_id, parent_session_id=parent_session_id,
            request=request, content=sanitized, state="consumed", run_id=new_run_id,
        )
        append_session_turn_in_uow(
            uow.connection, session_id=child_id, kind="user_message", run_id=new_run_id, input_id=input_id,
            payload={"text": sanitized, "sender_kind": "agent", "mode": request.mode},
        )
        record_subagent_event_in_uow(
            uow.connection, parent_session_id=parent_session_id, child_session_id=child_id,
            run_id=parent_run_id, tool_call_id=tool_call_id,
            payload={"event": "message_started", "child_session_id": child_id, "input_id": input_id, "mode": request.mode, "run_id": new_run_id},
        )
        return {"status": "started", "child_session_id": child_id, "input_id": input_id, "mode": request.mode, "run_id": new_run_id}

    def status(self, run_id: str, request: AgentStatusRequest) -> dict[str, Any]:
        try:
            with UnitOfWork(self.engine) as uow:
                task, parent_session, run, parent_request, _ = current_run(uow, run_id)
                actor = actor_for_command(uow, run["source_command_id"])
                target_ids = (request.child_session_id,) if request.child_session_id is not None else None
                snapshots = build_subagent_status_snapshots_in_uow(
                    uow, actor=actor, task_id=task["task_id"], parent_session_id=parent_session["session_id"],
                    currency=parent_request.context.budget_currency, child_session_ids=target_ids,
                )
            return {"subagents": [item.model_dump(mode="json") for item in attach_changed_files(snapshots, self.subagent_bridge)]}
        except (RunDisqualified, CallDeferred):
            raise
        except (TaskBoundaryError, IdentityError, WorkspaceFileError) as error:
            return rejected_response(error)

    def wait(self, run_id: str, tool_call_id: str, request: AgentWaitRequest) -> dict[str, Any]:
        try:
            operation_id = SUBAGENT_WAIT_PREFIX + agent_tool_identity(run_id, tool_call_id)[:40]
            snapshots, ready_ids = None, []
            with UnitOfWork(self.engine) as uow:
                task, parent_session, run, parent_request, _ = current_run(uow, run_id)
                parent_session_id = parent_session["session_id"]
                for child_id in request.child_session_ids:
                    _load_owned_child_session(
                        uow.connection, task_id=task["task_id"],
                        parent_session_id=parent_session_id, child_session_id=child_id,
                    )
                ready_ids = [cid for cid in request.child_session_ids if is_subagent_settled_in_uow(uow.connection, cid)]
                satisfied = (len(ready_ids) == len(request.child_session_ids)) if request.mode == "all" else bool(ready_ids)
                if satisfied:
                    snapshots = build_subagent_status_snapshots_in_uow(
                        uow, actor=actor_for_command(uow, run["source_command_id"]),
                        task_id=task["task_id"], parent_session_id=parent_session_id,
                        currency=parent_request.context.budget_currency, child_session_ids=request.child_session_ids,
                    )
                else:
                    existing = uow.connection.scalar(select(event_log.c.payload).where(event_log.c.event_id == operation_id))
                    if existing is None:
                        append_event(
                            uow.connection, command_id=run["source_command_id"], project_id=task["project_id"],
                            aggregate_kind="agent_session", aggregate_id=parent_session_id,
                            aggregate_version=int(parent_session["version"]), event_id=operation_id,
                            event_type="agent_session.subagent_wait_registered", schema_version=SUBAGENT_WAIT_SCHEMA,
                            payload=SubagentWaitPayload(
                                parent_session_id=parent_session_id, child_session_ids=request.child_session_ids,
                                mode=request.mode, run_id=run_id, tool_call_id=tool_call_id,
                            ),
                        )
                    elif (
                        not isinstance(existing, dict) or existing.get("parent_session_id") != parent_session_id
                        or tuple(existing.get("child_session_ids") or ()) != request.child_session_ids
                        or existing.get("mode") != request.mode
                    ):
                        raise TaskBoundaryError("agent_tool_call_identity_conflict")

            if snapshots is None:
                raise CallDeferred(metadata={"operation_id": operation_id})
            return {
                "status": "ready", "mode": request.mode, "ready_session_ids": ready_ids,
                "subagents": [item.model_dump(mode="json") for item in attach_changed_files(snapshots, self.subagent_bridge)],
            }
        except (RunDisqualified, CallDeferred):
            raise
        except (TaskBoundaryError, IdentityError, WorkspaceFileError) as error:
            return rejected_response(error)

    def integrate(self, run_id: str, tool_call_id: str, request: AgentIntegrateRequest) -> dict[str, Any]:
        try:
            stable_id = agent_tool_identity(run_id, tool_call_id)
            prep = self._prepare_integrate_inputs(run_id, request.child_session_id)
            plan = self.subagent_bridge.plan_three_way_merge(
                base_commit=prep["base_commit"], parent_spec=prep["parent_spec"],
                child_spec=prep["child_spec"], child_branch=prep["branch"],
            )
            conflicts = _normalize_conflicts(plan.conflicts)
            if conflicts:
                return SubagentIntegrateResult(
                    child_session_id=request.child_session_id, merged=False, changed_files=(), conflicts=conflicts,
                    summary=f"合并子 Agent「{prep['child_title']}」改动时有 {len(conflicts)} 个文件冲突，未修改主工作区。",
                ).model_dump(mode="json")
            if not plan.operations:
                return SubagentIntegrateResult(
                    child_session_id=request.child_session_id, merged=True, changed_files=(), conflicts=(),
                    summary="子 Agent 相对基准无新文件改动。",
                ).model_dump(mode="json")
            for op in plan.operations:
                if (
                    not is_path_allowed(op.path, prep["policy_writable"], prep["parent_protected"])
                    or not is_path_allowed(op.path, prep["parent_writable"], prep["parent_protected"])
                ):
                    raise TaskBoundaryError(
                        "workspace_path_not_assigned",
                        details={"path": op.path, "hint": "子 Agent 改动包含主工作区禁止修改或受保护的路径，已拒绝合并。"},
                    )
            self._apply_merge_operations(
                run_id=run_id, stable_id=stable_id, parent_workspace_id=prep["parent_spec"].binding.workspace_id,
                initial_manifest_digest=plan.parent_manifest_digest, operations=plan.operations,
            )
            changed_files = tuple(str(p) for p in plan.changed_files[:256])
            with UnitOfWork(self.engine) as uow:
                task, parent_session, _, _, _ = current_run(uow, run_id)
                child_item = uow.connection.execute(select(work_items).where(
                    work_items.c.task_id == task["task_id"], work_items.c.work_item_id == prep["child_work_item_id"],
                ).with_for_update()).mappings().one()
                updated_req = dict(child_item["run_requirements_json"] or {})
                updated_req["subagent"] = {**dict(updated_req.get("subagent") or {}), "integrated_commit": plan.child_head_commit}
                update_work_item_by_id_in_uow(uow.connection, prep["child_work_item_id"], {"run_requirements_json": updated_req})
                record_subagent_event_in_uow(
                    uow.connection, parent_session_id=parent_session["session_id"],
                    child_session_id=request.child_session_id, run_id=run_id, tool_call_id=tool_call_id,
                    payload={
                        "event": "integrated", "child_session_id": request.child_session_id,
                        "title": prep["child_title"], "changed_files": list(changed_files),
                        "integrated_commit": plan.child_head_commit,
                    },
                )
            return SubagentIntegrateResult(
                child_session_id=request.child_session_id, merged=True, changed_files=changed_files, conflicts=(),
                summary=f"已将子 Agent「{prep['child_title']}」的 {len(changed_files)} 个文件改动合并回主工作区。",
            ).model_dump(mode="json")
        except (RunDisqualified, CallDeferred):
            raise
        except (TaskBoundaryError, IdentityError, WorkspaceFileError) as error:
            return rejected_response(error)

    def _resolve_parent_write_rules(self, connection, task, parent_request: RuntimeStartRequest):
        policy_writable, policy_protected = read_writable_policy(
            connection, task["project_id"], read_declaration(connection, task),
        )
        spec_obj = parent_request.context.work_item_spec
        effective_writable = tuple(spec_obj.writable_globs) if spec_obj and spec_obj.writable_globs else tuple(policy_writable)
        protected = list(policy_protected)
        seen = {p.casefold() for p in protected}
        for pattern in (spec_obj.protected_globs if spec_obj is not None else ()):
            if pattern.casefold() not in seen:
                seen.add(pattern.casefold())
                protected.append(pattern)
        return tuple(policy_writable), effective_writable, tuple(protected)

    def _prepare_integrate_inputs(self, run_id: str, child_session_id: str) -> dict[str, Any]:
        if self.subagent_bridge is None:
            raise TaskBoundaryError("subagent_bridge_unavailable")
        if self.stage_workspace_content is None or self.apply_workspace_edit is None:
            raise TaskBoundaryError("agent_workspace_editor_unavailable")
        with UnitOfWork(self.engine) as uow:
            task, parent_session, run, parent_request, _ = current_run(uow, run_id)
            actor = actor_for_command(uow, run["source_command_id"])
            task, _ = lock_task_access(uow, actor, task["task_id"], "workspace.write")
            child = _load_owned_child_session(
                uow.connection, task_id=task["task_id"],
                parent_session_id=parent_session["session_id"], child_session_id=child_session_id,
            )
            if child["session_kind"] != "subagent_write":
                raise TaskBoundaryError("subagent_integrate_requires_write_isolated", status_code=422)
            if uow.connection.scalar(select(agent_runs.c.run_id).where(
                agent_runs.c.session_id == child_session_id, agent_runs.c.state.in_(("queued", "running")),
            ).limit(1)) is not None:
                raise TaskBoundaryError(
                    "subagent_still_running",
                    details={"child_session_id": child_session_id, "hint": "该子 Agent 仍在执行中，请先调用 agent_wait 等待其完成当前阶段后再合并。"},
                )
            req_json = uow.connection.scalar(select(work_items.c.run_requirements_json).where(
                work_items.c.task_id == task["task_id"], work_items.c.work_item_id == child["work_item_id"],
            ))
            sub_meta = (req_json or {}).get("subagent") or {}
            branch = sub_meta.get("branch")
            if not isinstance(branch, str) or not branch:
                raise TaskBoundaryError("subagent_branch_missing")
            child_ws_id = uow.connection.scalar(select(current_workspaces.c.workspace_id).where(
                current_workspaces.c.task_id == task["task_id"], current_workspaces.c.work_item_id == child["work_item_id"],
            ))
            parent_ws_id = uow.connection.scalar(select(current_workspaces.c.workspace_id).where(
                current_workspaces.c.task_id == task["task_id"], current_workspaces.c.work_item_id == parent_request.context.work_item_id,
            ))
            if child_ws_id is None or parent_ws_id is None:
                raise TaskBoundaryError("agent_workspace_not_found", status_code=404)
            if active_handoff(uow.connection, parent_ws_id) is not None:
                raise TaskBoundaryError("workspace_write_ownership_conflict")
            if _has_pending_workspace_ops(uow.connection, task["task_id"], parent_ws_id):
                raise TaskBoundaryError("workspace_operation_pending")
            child_spec = workspace_read_spec_in_uow(uow, actor, child_ws_id)
            parent_spec = workspace_read_spec_in_uow(uow, actor, parent_ws_id)
            policy_writable, effective_writable, protected = self._resolve_parent_write_rules(uow.connection, task, parent_request)
            return {
                "child_title": (child["title"] or child_session_id)[:160], "child_work_item_id": child["work_item_id"],
                "branch": branch, "child_spec": child_spec, "parent_spec": parent_spec,
                "base_commit": sub_meta.get("integrated_commit") or sub_meta.get("base_commit") or child_spec.binding.base_commit,
                "policy_writable": policy_writable, "parent_writable": effective_writable, "parent_protected": protected,
            }

    def _enqueue_workspace_fallback(self, fallback_meta: tuple[str, str, str, int, str]) -> None:
        if self.client is None:
            return
        try:
            with UnitOfWork(self.engine) as uow:
                intent, _ = read_workspace_operation(uow.connection, fallback_meta[0])
                if read_workspace_registration(uow.connection, intent) is None:
                    engineering_enqueuer(self.client, "workspace")(uow, *fallback_meta)
        except Exception:
            pass

    def _accept_merge_op_in_uow(
        self, *, run_id: str, parent_workspace_id: str, idem_key: str,
        current_manifest: str, op, expected_file: WorkspaceFile | None, replacement: WorkspaceFile | None,
    ) -> tuple[str | None, str | None, tuple[str, str, str, int, str] | None]:
        from .operations import workspace_guard_for_run

        with UnitOfWork(self.engine) as uow:
            task, _, run, parent_request, _ = current_run(uow, run_id)
            actor = actor_for_command(uow, run["source_command_id"])
            task, _ = lock_task_access(uow, actor, task["task_id"], "workspace.write")
            previous = find_agent_tool_command_in_uow(
                uow, actor, task, idem_key, key=idem_key,
                expected_action="workspace.write", expected_schema=REQUEST_SCHEMAS["mutate"],
            )
            if previous is not None:
                prev_res = WorkspaceCommandResult.model_validate(previous.result)
                if prev_res.outcome != "accepted":
                    raise TaskBoundaryError(prev_res.code, details={"path": op.path})
                intent, _ = read_workspace_operation(uow.connection, prev_res.operation_id)
                reg = read_workspace_registration(uow.connection, intent)
                if reg is not None:
                    if reg.receipt.outcome != "applied":
                        raise TaskBoundaryError("workspace_file_not_applied", details={"path": op.path})
                    return reg.receipt.after_manifest_digest, None, None
                meta = (prev_res.operation_id, prev_res.command_id, prev_res.workspace_id, prev_res.version, prev_res.request_digest)
                return None, prev_res.operation_id, meta

            latest_spec = workspace_read_spec_in_uow(uow, actor, parent_workspace_id)
            mutate_req = MutateWorkspaceFileRequest(
                **workspace_guard_for_run(task, parent_request, latest_spec.binding),
                expected_manifest_digest=current_manifest, action=op.action, path=op.path,
                expected_file=expected_file, replacement=replacement, create_parents=op.action == "write",
            )
            accepted = accept_workspace_command_in_uow(
                uow, actor, task["task_id"], mutate_req, idempotency_key=idem_key,
                workspace_id=parent_workspace_id, enqueue_operation=_noop_enqueue,
            ).body
            if accepted.outcome != "accepted":
                raise TaskBoundaryError(accepted.code, details={"path": op.path, "workspace_id": parent_workspace_id})
            meta = (accepted.operation_id, accepted.command_id, accepted.workspace_id, accepted.version, accepted.request_digest)
            return None, accepted.operation_id, meta

    def _apply_merge_operations(
        self, *, run_id: str, stable_id: str, parent_workspace_id: str, initial_manifest_digest: str, operations,
    ) -> None:
        current_manifest = initial_manifest_digest
        for idx, op in enumerate(operations):
            expected_file = _normalize_expected_file(op.expected_file)
            replacement: WorkspaceFile | None = None
            if op.action == "write":
                data = bytes(op.content or b"")
                staged_digest = self.stage_workspace_content(data)
                if staged_digest != content_digest(data):
                    raise WorkspaceFileError("workspace_mutation_content_mismatch", details={"path": op.path})
                mode = op.mode or (expected_file.mode if expected_file is not None else "100644")
                try:
                    replacement = WorkspaceFile(path=op.path, mode=mode, size_bytes=len(data), content_digest=staged_digest)
                except ValueError:
                    raise WorkspaceFileError("workspace_mutation_content_mismatch", details={"path": op.path}) from None
                if replacement == expected_file:
                    continue
            elif expected_file is None:
                continue

            already_manifest, op_id, fallback_meta = self._accept_merge_op_in_uow(
                run_id=run_id, parent_workspace_id=parent_workspace_id, idem_key=f"subint-{stable_id}-{idx}",
                current_manifest=current_manifest, op=op, expected_file=expected_file, replacement=replacement,
            )
            if already_manifest is not None:
                current_manifest = already_manifest
                continue
            try:
                apply_result = self.apply_workspace_edit(op_id)
            except Exception:
                self._enqueue_workspace_fallback(fallback_meta)
                raise
            if isinstance(apply_result, dict) and apply_result.get("state") != "registered":
                self._enqueue_workspace_fallback(fallback_meta)
                raise TaskBoundaryError(
                    apply_result.get("code") or "workspace_mutation_unsettled",
                    details={"path": op.path, "operation_id": op_id},
                )
            with UnitOfWork(self.engine) as uow:
                current_run(uow, run_id)
                intent, _ = read_workspace_operation(uow.connection, op_id)
                reg = read_workspace_registration(uow.connection, intent)
                if reg is None:
                    self._enqueue_workspace_fallback(fallback_meta)
                    raise TaskBoundaryError("workspace_mutation_unsettled", details={"path": op.path, "operation_id": op_id})
                if reg.receipt.outcome != "applied":
                    raise TaskBoundaryError("workspace_file_not_applied", details={"path": op.path, "operation_id": op_id})
                current_manifest = reg.receipt.after_manifest_digest

    def cancel(self, run_id: str, tool_call_id: str, request: AgentCancelRequest) -> dict[str, Any]:
        try:
            queued_workflows: list[str] = []
            with UnitOfWork(self.engine) as uow:
                task, parent_session, run, _, _ = current_run(uow, run_id)
                parent_session_id = parent_session["session_id"]
                _load_owned_child_session(
                    uow.connection, task_id=task["task_id"],
                    parent_session_id=parent_session_id, child_session_id=request.child_session_id,
                )
                affected_ids = collect_descendant_session_ids_in_uow(
                    uow.connection, task_id=task["task_id"], root_session_id=request.child_session_id,
                )
                locked_rows = uow.connection.execute(
                    select(agent_sessions).where(agent_sessions.c.session_id.in_(affected_ids))
                    .order_by(agent_sessions.c.session_id.asc()).with_for_update()
                ).mappings().all()
                rows_by_id = {row["session_id"]: row for row in locked_rows}
                cancel_reason = safe_context_text(request.reason)[:256] if request.reason else "主会话已停止该子 Agent。"
                any_running = False
                for sid in affected_ids:
                    row = rows_by_id.get(sid)
                    if row is None:
                        continue
                    had_running, wf_id = cancel_single_session_in_uow(
                        uow, task=task, session=row, cancel_reason=cancel_reason,
                        event_command_id=run["source_command_id"],
                    )
                    any_running = any_running or had_running
                    if wf_id is not None:
                        queued_workflows.append(wf_id)

                status = "cancel_requested" if any_running else "cancelled"
                record_subagent_event_in_uow(
                    uow.connection, parent_session_id=parent_session_id, child_session_id=request.child_session_id,
                    run_id=run_id, tool_call_id=tool_call_id,
                    payload={
                        "event": status, "child_session_id": request.child_session_id,
                        "affected_session_ids": affected_ids, "reason": cancel_reason,
                    },
                )
                if self.client is not None:
                    from .agent_waits import resume_ready_waits_in_uow

                    resume_ready_waits_in_uow(
                        uow, self.client, parent_session_id,
                        engineering_registration=self.engineering_registration,
                        preview_installation=self.preview_installation,
                        subagent_bridge=self.subagent_bridge,
                    )
            best_effort_cancel_workflows(self.client, queued_workflows)
            return {"status": status, "child_session_id": request.child_session_id, "affected_session_ids": affected_ids}
        except (RunDisqualified, CallDeferred):
            raise
        except (TaskBoundaryError, IdentityError, WorkspaceFileError) as error:
            return rejected_response(error)
