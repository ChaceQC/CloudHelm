"""会话输入队列：模型覆写解析、续跑请求装配与收尾事务兜底续跑。"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from uuid import uuid4

from sqlalchemy import case, func, select, update
from sqlalchemy.engine import Connection

from database.notifications import AGENT_STREAM_CHANNEL, notify_in_uow
from database.uow import require_transaction
from modules.common.errors import IdentityError, TaskBoundaryError
from modules.common.text_safety import safe_context_text
from modules.identity.actors import actor_for_command
from modules.identity.authorization import authorize_current
from modules.sync.events import append_event
from modules.tasks.guards import check_ordinary_progress, task_resource
from modules.tasks.records import contract_digest
from modules.tasks.tables import task_wait_conditions
from modules.tasks.work_item_mutations import start_developer_work
from modules.tool_gateway.web_tools import filter_protocol_tools_in_uow
from modules.workspaces.handoff_gates import has_active_handoff
from modules.workspaces.tables import current_workspaces
from packages.contracts.workspaces.git import WorkspaceBinding
from packages.contracts.agent.runtime import ReadonlyRuntimeInput, RunPolicy, RuntimeStartRequest
from packages.contracts.agent.sessions import (
    AGENT_RUN_EVENT_SCHEMA,
    TASK_AGENT_EVENT_SCHEMA,
    AgentRunEventPayload,
    AgentSessionInputView,
    SessionModelOverride,
    TaskAgentCommandResult,
)
from packages.contracts.common.references import EngineeringRef
from .admission import check_new_run_budget
from .compaction import next_epoch_id
from .input_scope import request_for_current_input
from .model_config_store import (
    ResolvedModelBinding,
    load_binding_for_policy,
    resolve_effective_run_options,
    resolve_selection_in_uow,
)
from .operation_tables import agent_operation_waits
from .registration import (
    active_work_item_run,
    enqueue_prepared_run_in_uow,
    lock_run_work_item,
    read_agent_workspace,
)
from .session_store import append_session_turn_in_uow
from .tables import agent_session_inputs, agent_sessions
from .work_item_capabilities import require_formal_preview_in_uow
from .work_item_run import build_work_item_run_spec, read_work_item_run_inputs

_MAX_HUMAN_MESSAGE_CHARS = 4096
_OVERRIDE_FIELDS = ("model_config_id", "model_name", "reasoning_effort", "service_tier", "max_output_tokens")


def parse_model_override(raw: Any) -> SessionModelOverride | None:
    return SessionModelOverride.model_validate(raw) if raw is not None else None


def dump_model_override(override: SessionModelOverride | None) -> dict[str, Any] | None:
    if override is None:
        return None
    return override.model_dump(mode="json", exclude_none=True) or None


def model_override_differs(policy: RunPolicy, override: SessionModelOverride | None) -> bool:
    """判断模型覆写中的非空字段是否与当前 RunPolicy 存在差异。"""
    if override is None:
        return False
    return any(
        getattr(override, field) is not None and getattr(override, field) != getattr(policy, field)
        for field in _OVERRIDE_FIELDS
    )


def _human_message_excerpt(content: str) -> str | None:
    return safe_context_text(content)[:_MAX_HUMAN_MESSAGE_CHARS].strip() or None


def _resolve_override_binding(
    connection: Connection, project_id: str, base_policy: RunPolicy, override: SessionModelOverride,
) -> ResolvedModelBinding:
    if override.model_config_id is not None:
        same_cfg = override.model_config_id == base_policy.model_config_id
        target_model = (
            override.model_name
            if override.model_name is not None
            else (base_policy.model_name if same_cfg else None)
        )
        return resolve_selection_in_uow(
            connection, project_id, model_config_id=override.model_config_id, model_name=target_model,
        )
    if override.model_name is not None:
        try:
            return resolve_selection_in_uow(
                connection, project_id, model_config_id=base_policy.model_config_id, model_name=override.model_name,
            )
        except TaskBoundaryError as error:
            if error.code != "agent_model_configuration_unsupported":
                raise
        return resolve_selection_in_uow(connection, project_id, model_name=override.model_name)
    return resolve_selection_in_uow(
        connection, project_id, model_config_id=base_policy.model_config_id, model_name=base_policy.model_name,
    )


def resolve_session_policy_with_override_in_uow(
    connection: Connection,
    project_id: str,
    base_policy: RunPolicy,
    session_epoch_id: str,
    override: SessionModelOverride | None,
) -> tuple[RunPolicy, ResolvedModelBinding]:
    """按模型覆写解析新 RunPolicy 与模型绑定；有变化时推进会话 epoch_id。"""
    require_transaction(connection)
    if override is None or not model_override_differs(base_policy, override):
        unchanged = base_policy.model_copy(update={"epoch_id": session_epoch_id})
        return unchanged, load_binding_for_policy(connection, unchanged, project_id=project_id)

    binding = _resolve_override_binding(connection, project_id, base_policy, override)
    same_model = binding.config_id == base_policy.model_config_id and binding.model.model_id == base_policy.model_name
    req_effort = (
        override.reasoning_effort if override.reasoning_effort is not None
        else (base_policy.reasoning_effort if same_model else None)
    )
    req_tier = (
        override.service_tier if override.service_tier is not None
        else (base_policy.service_tier if same_model else None)
    )
    eff_effort, eff_tier = resolve_effective_run_options(binding, reasoning_effort=req_effort, service_tier=req_tier)
    if override.max_output_tokens is not None:
        if override.max_output_tokens > binding.model.max_output_tokens:
            raise TaskBoundaryError("agent_model_output_limit_exceeded", status_code=422)
        resolved_max_output = override.max_output_tokens
    else:
        resolved_max_output = (
            min(base_policy.max_output_tokens, binding.model.max_output_tokens)
            if same_model else binding.model.max_output_tokens
        )
    secret_ref = (
        EngineeringRef(
            kind="secret_version", object_id=binding.config_id,
            revision=binding.secret_version_id, authority="model-configs",
        )
        if binding.auth_mode == "secret_store" and binding.secret_version_id is not None else None
    )
    new_policy = base_policy.model_copy(update={
        "model_config_id": binding.config_id, "model_config_revision": binding.config_revision,
        "model_name": binding.model.model_id, "secret_version_ref": secret_ref,
        "reasoning_effort": eff_effort, "service_tier": eff_tier,
        "max_output_tokens": resolved_max_output, "epoch_id": next_epoch_id(session_epoch_id),
    })
    return new_policy, binding


def open_session_wait_id(connection: Connection, session_id: str) -> str | None:
    return connection.scalar(
        select(agent_operation_waits.c.wait_condition_id)
        .join(task_wait_conditions, task_wait_conditions.c.wait_condition_id == agent_operation_waits.c.wait_condition_id)
        .where(
            agent_operation_waits.c.session_id == session_id,
            agent_operation_waits.c.continuation_run_id.is_(None),
            task_wait_conditions.c.state != "closed",
        )
        .limit(1)
    )


def _resolve_continuation_workspace(
    uow, *, actor, task: Mapping[str, Any], session: Mapping[str, Any],
    item: Mapping[str, Any], old: RuntimeStartRequest, policy: RunPolicy, force_start: bool,
) -> tuple[Any, int]:
    if policy.role == "developer":
        authorize_current(uow, actor, task_resource(task), "workspace.write")
        workspace = read_agent_workspace(uow.connection, task["task_id"], item["work_item_id"])
        if workspace is None:
            raise TaskBoundaryError("agent_workspace_not_found", status_code=404)
        if item["owner_session_id"] not in {None, session["session_id"]}:
            raise TaskBoundaryError("agent_session_work_item_mismatch")
        if force_start or item["state"] != "running" or item["owner_session_id"] is None:
            return workspace, start_developer_work(uow.connection, task, item, session["session_id"], new_session=False)
        return workspace, item["revision"]
    if policy.role == "subagent_write":
        authorize_current(uow, actor, task_resource(task), "workspace.write")
        workspace = read_agent_workspace(uow.connection, task["task_id"], item["work_item_id"])
        if workspace is None:
            raise TaskBoundaryError("agent_workspace_not_found", status_code=404)
        if item["owner_session_id"] not in {None, session["session_id"]}:
            raise TaskBoundaryError("agent_session_work_item_mismatch")
        return workspace, item["revision"]
    if policy.role == "subagent_readonly":
        if old.context.work_item_spec is not None and old.context.work_item_spec.workspace is not None:
            raw_ws = uow.connection.scalar(select(current_workspaces.c.binding_json).where(
                current_workspaces.c.task_id == task["task_id"],
                current_workspaces.c.work_item_id == item["work_item_id"],
            ))
            if raw_ws is not None:
                return WorkspaceBinding.model_validate(raw_ws), item["revision"]
        return None, item["revision"]
    return None, item["revision"]


def _assemble_continuation_request(
    connection: Connection, *, task: Mapping[str, Any], session: Mapping[str, Any], authorization,
    item: Mapping[str, Any], inputs, workspace, work_item_revision: int,
    old: RuntimeStartRequest, policy: RunPolicy, new_run_id: str, content: str,
) -> RuntimeStartRequest:
    declaration = inputs.declaration
    tools = filter_protocol_tools_in_uow(connection, task, policy.tool_protocol_revision, declaration=declaration)
    history = EngineeringRef(
        kind="history", object_id=session["session_id"], revision=str(session["version"]),
        digest=session["history_key"], digest_algorithm="sha256",
    )
    work_item_spec = build_work_item_run_spec(connection, item, inputs, workspace)
    if policy.role == "subagent_readonly":
        subagent_goal = old.context.work_item_spec.goal if old.context.work_item_spec is not None else item["goal"]
        work_item_spec = work_item_spec.model_copy(update={"goal": subagent_goal, "writable_globs": ()})
    context_pkg = old.context.model_copy(update={
        "context_id": "context-" + new_run_id.removeprefix("agent-msg-"), "context_revision": "1",
        "run_id": new_run_id, "input_set_ref": inputs.input_set_ref,
        "requirement_ref": declaration.requirement_ref, "acceptance_assets_ref": declaration.acceptance_assets_ref,
        "source_ref": declaration.source_ref, "baseline_commit": declaration.source_ref.revision,
        "starting_history_ref": history, "work_item_revision": work_item_revision, "tool_names": tools,
        "permission_revision": authorization.envelope.permission_revision,
        "work_item_spec": work_item_spec,
        "human_message": _human_message_excerpt(content),
    })
    context_ref = EngineeringRef(
        kind="context", object_id=context_pkg.context_id, revision=context_pkg.context_revision,
        digest=contract_digest(context_pkg), digest_algorithm="sha256",
    )
    incoming = old.runtime_input.model_copy(update={
        "run_id": new_run_id, "expected_session_version": session["version"],
        "expected_task_control_revision": task["control_revision"],
        "expected_input_validity_revision": task["input_validity_revision"],
        "context_package": context_ref, "input_set": inputs.input_set_ref,
        "committed_history": history, "pending_messages": None, "deferred_results": None,
    })
    return RuntimeStartRequest(runtime_input=incoming, context=context_pkg, policy=policy)


def build_continuation_request_in_uow(
    uow, *, actor, task: Mapping[str, Any], session: Mapping[str, Any], authorization,
    old: RuntimeStartRequest, new_run_id: str, content: str, override: SessionModelOverride | None,
    sender_is_human: bool, force_start_developer_work: bool,
    engineering_registration=None, preview_installation=None,
) -> RuntimeStartRequest:
    """在同一事务内校验权限、输入、预算和工作区，构造会话续跑请求。"""
    if isinstance(old.runtime_input, ReadonlyRuntimeInput):
        raise TaskBoundaryError("agent_owner_mismatch")
    if has_active_handoff(uow.connection, task["task_id"]):
        raise TaskBoundaryError("workspace_write_ownership_conflict")
    decision_sid = session["session_id"] if old.policy.role == "developer" and sender_is_human else None
    item = lock_run_work_item(
        uow.connection, task["task_id"], old.context.work_item_id,
        starting=True, role=old.policy.role, decision_session_id=decision_sid,
    )
    if active_work_item_run(
        uow.connection, task["task_id"], item["work_item_id"], session["session_id"], role=old.policy.role,
    ) is not None:
        raise TaskBoundaryError("agent_work_item_has_active_run")
    authorize_current(uow, actor, task_resource(task), "operation.query")
    inputs = read_work_item_run_inputs(uow.connection, task, item, role=old.policy.role)
    old = request_for_current_input(uow.connection, task, old, item=item, inputs=inputs)
    declaration = inputs.declaration
    if (old.context.input_set_ref != inputs.input_set_ref or old.context.requirement_ref != declaration.requirement_ref
            or old.context.acceptance_assets_ref != declaration.acceptance_assets_ref
            or old.context.source_ref != declaration.source_ref):
        raise TaskBoundaryError("agent_input_not_current")
    policy, binding = resolve_session_policy_with_override_in_uow(
        uow.connection, task["project_id"], old.policy, session["epoch_id"], override,
    )
    require_formal_preview_in_uow(
        uow, inputs.requirements, engineering_registration=engineering_registration, preview_installation=preview_installation,
    )
    check_new_run_budget(
        uow.connection, task, declaration.budget, policy,
        item=item, assignment=None, context_limit=old.context.budget_limit, binding=binding,
    )
    workspace, work_item_revision = _resolve_continuation_workspace(
        uow, actor=actor, task=task, session=session, item=item, old=old,
        policy=policy, force_start=force_start_developer_work,
    )
    return _assemble_continuation_request(
        uow.connection, task=task, session=session, authorization=authorization, item=item,
        inputs=inputs, workspace=workspace, work_item_revision=work_item_revision,
        old=old, policy=policy, new_run_id=new_run_id, content=content,
    )


def enqueue_and_emit_run_in_uow(
    uow, client, *, command_id: str, task: Mapping[str, Any], session: Mapping[str, Any],
    next_request: RuntimeStartRequest,
) -> str:
    """入队新 Run，同步推进会话 epoch_id、写入业务事件并通知流频道。"""
    session_id = session["session_id"]
    run_id = next_request.runtime_input.run_id
    workflow_id = enqueue_prepared_run_in_uow(uow, client, command_id, next_request)
    if next_request.policy.epoch_id != session["epoch_id"]:
        uow.connection.execute(
            update(agent_sessions).where(agent_sessions.c.session_id == session_id)
            .values(epoch_id=next_request.policy.epoch_id)
        )
    append_event(
        uow.connection, command_id=command_id, project_id=task["project_id"],
        aggregate_kind="task", aggregate_id=task["task_id"], aggregate_version=task["version"],
        event_id="task-agent-msg-queued-" + run_id, event_type="task.agent_run_queued",
        schema_version=TASK_AGENT_EVENT_SCHEMA,
        payload=TaskAgentCommandResult(
            command_id=command_id, task_id=task["task_id"], code="agent_run_queued",
            state="queued", session_id=session_id, run_id=run_id, workflow_id=workflow_id,
        ),
    )
    append_event(
        uow.connection, command_id=command_id, project_id=task["project_id"],
        aggregate_kind="agent_run", aggregate_id=run_id, aggregate_version=0,
        event_id="agent-run-queued-" + run_id, event_type="agent_run.queued",
        schema_version=AGENT_RUN_EVENT_SCHEMA,
        payload=AgentRunEventPayload(run_id=run_id, session_id=session_id, task_id=task["task_id"], state="queued"),
    )
    notify_in_uow(uow.connection, AGENT_STREAM_CHANNEL, run_id)
    notify_in_uow(uow.connection, AGENT_STREAM_CHANNEL, session_id)
    return workflow_id


def _lock_next_pending_input(connection: Connection, session_id: str) -> Mapping[str, Any] | None:
    return connection.execute(
        select(agent_session_inputs)
        .where(agent_session_inputs.c.session_id == session_id, agent_session_inputs.c.state == "pending")
        .order_by(
            case((agent_session_inputs.c.mode == "steer", 0), else_=1).asc(),
            agent_session_inputs.c.created_at.asc(),
            agent_session_inputs.c.input_id.asc(),
        )
        .limit(1)
        .with_for_update()
    ).mappings().one_or_none()


def enqueue_pending_input_continuation_in_uow(
    uow, client, *, task: Mapping[str, Any], session: Mapping[str, Any],
    previous_run: Mapping[str, Any], previous_request: RuntimeStartRequest,
    engineering_registration=None, preview_installation=None,
) -> str | None:
    """在 Run 收尾事务中兜底检查待消费消息，若有则入队一条新的续跑 Run。"""
    require_transaction(uow.connection)
    if isinstance(previous_request.runtime_input, ReadonlyRuntimeInput):
        return None
    session_id = session["session_id"]
    current_session = uow.connection.execute(
        select(agent_sessions).where(agent_sessions.c.session_id == session_id).with_for_update()
    ).mappings().one_or_none()
    if current_session is None or current_session.get("deleted_at") is not None:
        return None
    if open_session_wait_id(uow.connection, session_id) is not None:
        return None
    pending_row = _lock_next_pending_input(uow.connection, session_id)
    if pending_row is None:
        return None

    check_ordinary_progress(
        task, expected_version=task["version"],
        expected_control_revision=task["control_revision"],
        expected_input_validity_revision=task["input_validity_revision"],
    )
    command_id = pending_row["source_command_id"] or previous_run["source_command_id"]
    new_run_id = "agent-msg-" + uuid4().hex
    try:
        actor = actor_for_command(uow, command_id)
        authorization = authorize_current(uow, actor, task_resource(task), "task.command")
        authorize_current(uow, actor, task_resource(task), "resource.read")
        next_request = build_continuation_request_in_uow(
            uow, actor=actor, task=task, session=current_session, authorization=authorization,
            old=previous_request, new_run_id=new_run_id, content=pending_row["content"],
            override=parse_model_override(pending_row["model_override_json"]),
            sender_is_human=pending_row["sender_kind"] == "human", force_start_developer_work=False,
            engineering_registration=engineering_registration, preview_installation=preview_installation,
        )
    except IdentityError as error:
        raise TaskBoundaryError(error.code, status_code=error.status_code) from None

    enqueue_and_emit_run_in_uow(
        uow, client, command_id=command_id, task=task, session=current_session, next_request=next_request,
    )
    now = uow.connection.scalar(select(func.clock_timestamp()))
    uow.connection.execute(
        update(agent_session_inputs)
        .where(agent_session_inputs.c.input_id == pending_row["input_id"])
        .values(state="consumed", consumed_by_run_id=new_run_id, consumed_at=now, updated_at=now)
    )
    sender_kind = "agent" if pending_row["sender_kind"] == "parent_agent" else pending_row["sender_kind"]
    if pending_row["mode"] == "steer":
        kind = "steer_message"
        payload: dict[str, Any] = {
            "text": pending_row["content"], "sender_kind": sender_kind,
            "interrupt_streaming": bool(pending_row["interrupt_streaming"]),
        }
    else:
        kind = "user_message"
        payload = {"text": pending_row["content"], "sender_kind": sender_kind, "mode": "queue"}
    append_session_turn_in_uow(
        uow.connection, session_id=session_id, kind=kind, run_id=new_run_id,
        input_id=pending_row["input_id"], payload=payload,
    )
    return new_run_id
