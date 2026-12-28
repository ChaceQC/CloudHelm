"""子 Agent 状态汇总、等待唤醒、工作项释放与任务级联取消原语。"""

from __future__ import annotations

from collections import deque
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from hashlib import sha256
from typing import Any, Literal

import rfc8785
from pydantic import JsonValue
from sqlalchemy import func, insert, select, update
from sqlalchemy.engine import Connection

from database.notifications import AGENT_STREAM_CHANNEL, notify_in_uow
from database.uow import require_transaction
from modules.common.errors import TaskBoundaryError, WorkspaceFileError
from modules.common.text_safety import safe_context_text
from modules.identity.actors import actor_for_command
from modules.sync.events import append_event
from modules.sync.tables import event_log
from modules.tasks.records import contract_digest
from modules.tasks.store import close_waiting_conditions_in_uow, update_work_item_by_id_in_uow
from modules.tasks.tables import task_wait_conditions, work_items
from modules.tasks.writable_paths import is_glob_allowed
from modules.tool_gateway.web_tools import filter_protocol_tools_in_uow
from modules.workspaces.queries import workspace_read_spec_in_uow
from modules.workspaces.tables import current_workspaces
from packages.contracts.agent.runtime import ContextPackage, RunPolicy, RuntimeStartRequest
from packages.contracts.agent.sessions import AGENT_RUN_EVENT_SCHEMA, AgentRunEventPayload
from packages.contracts.agent.subagents import SubagentSessionStatus
from packages.contracts.agent.tool_protocol import (
    NAMED_SUBAGENT_READONLY_TOOL_PROTOCOL_REVISION,
    NAMED_SUBAGENT_WRITE_TOOL_PROTOCOL_REVISION,
)
from packages.contracts.agent.turns import RuntimeInput, TurnResult
from packages.contracts.common.primitives import Contract, Identifier
from packages.contracts.common.references import EngineeringRef
from packages.contracts.tasks.work_items import WorkItemRunSpec
from .billing_totals import amount, fee_totals
from .model_config_store import (
    ResolvedModelBinding, load_binding_for_policy, resolve_effective_run_options, resolve_selection_in_uow,
)
from .operation_tables import agent_operation_waits
from .registration import enqueue_prepared_run_in_uow
from .session_input_continuation import open_session_wait_id
from .session_inputs import cancel_pending_inputs_in_uow
from .session_store import (
    append_session_turn_in_uow, interrupt_queued_run_in_uow, request_active_run_cancel_in_uow,
)
from .tables import (
    agent_model_requests, agent_run_stream_chunks, agent_runs,
    agent_session_inputs, agent_session_turns, agent_sessions,
)

EMPTY_HISTORY = "sha256:" + sha256(b"[]").hexdigest()
MAX_SUBAGENTS_PER_PRIMARY = 16
SUBAGENT_WAIT_PREFIX = "subagent-wait-"
SUBAGENT_WAIT_SCHEMA = "subagent-wait-r1"
SUBAGENT_WAIT_SETTLED_SCHEMA = "subagent-wait-settled-r1"
_SETTLED_SESSION_STATES = frozenset({"waiting_input", "idle", "paused", "failed", "completed"})
_MAX_SETTLED_PAYLOAD_BYTES = 56_000


class SubagentWaitPayload(Contract):
    """主会话等待一组子 Agent 就绪的持久化事件载荷。"""

    parent_session_id: Identifier
    child_session_ids: tuple[Identifier, ...]
    mode: Literal["all", "any"]
    run_id: Identifier
    tool_call_id: Identifier


class SubagentWaitSettledPayload(Contract):
    """子 Agent 等待满足后的冻结结果，供续跑确定性重放校验。"""

    operation_id: Identifier
    parent_session_id: Identifier
    result: dict[str, JsonValue]


@dataclass(frozen=True, slots=True)
class SubagentStatusSnapshot:
    """事务内采集的单条子会话快照及事务外查询改动文件所需凭据。"""

    status: SubagentSessionStatus
    child_spec: Any | None = None
    base_commit: str | None = None


def access_mode_for_kind(session_kind: str) -> Literal["write_isolated", "read_only"]:
    return "write_isolated" if session_kind == "subagent_write" else "read_only"


def sanitize_subagent_text(content: str, *, max_chars: int = 16384) -> str:
    cleaned = safe_context_text(content).replace("\x00", "").strip()
    return (cleaned or "[REDACTED]")[:max_chars]


def _secret_ref_for_binding(binding: ResolvedModelBinding) -> EngineeringRef | None:
    if binding.auth_mode == "secret_store" and binding.secret_version_id is not None:
        return EngineeringRef(
            kind="secret_version", object_id=binding.config_id,
            revision=binding.secret_version_id, authority="model-configs",
        )
    return None


def resolve_subagent_policy_in_uow(
    connection: Connection, project_id: str, parent_policy: RunPolicy, *,
    access_mode: Literal["write_isolated", "read_only"],
    model_name: str | None, reasoning_effort: str | None,
) -> tuple[RunPolicy, ResolvedModelBinding]:
    """基于父会话策略与可选模型覆写解析子 Agent 的运行策略与模型绑定。"""
    if model_name is not None:
        try:
            binding = resolve_selection_in_uow(
                connection, project_id, model_config_id=parent_policy.model_config_id, model_name=model_name,
            )
        except TaskBoundaryError as error:
            if error.code not in {
                "agent_model_configuration_unsupported",
                "agent_model_configuration_disabled",
                "agent_model_configuration_not_found",
            }:
                raise
            binding = resolve_selection_in_uow(connection, project_id, model_name=model_name)
    else:
        binding = load_binding_for_policy(connection, parent_policy, project_id=project_id, require_enabled=True)

    same_model = binding.config_id == parent_policy.model_config_id and binding.model.model_id == parent_policy.model_name
    req_effort = reasoning_effort if reasoning_effort is not None else (parent_policy.reasoning_effort if same_model else None)
    eff_effort, eff_tier = resolve_effective_run_options(
        binding, reasoning_effort=req_effort, service_tier=parent_policy.service_tier if same_model else None,
    )
    max_output = min(parent_policy.max_output_tokens, binding.model.max_output_tokens) if same_model else binding.model.max_output_tokens
    is_write = access_mode == "write_isolated"
    policy = RunPolicy(
        model_config_id=binding.config_id, model_config_revision=binding.config_revision,
        model_name=binding.model.model_id, secret_version_ref=_secret_ref_for_binding(binding),
        reasoning_effort=eff_effort, service_tier=eff_tier,
        epoch_id="agent-subagent-write-r1" if is_write else "agent-subagent-readonly-r1",
        role="subagent_write" if is_write else "subagent_readonly",
        instruction_revision=parent_policy.instruction_revision,
        tool_protocol_revision=(
            NAMED_SUBAGENT_WRITE_TOOL_PROTOCOL_REVISION if is_write else NAMED_SUBAGENT_READONLY_TOOL_PROTOCOL_REVISION
        ),
        max_duration_seconds=parent_policy.max_duration_seconds,
        max_no_progress_calls=parent_policy.max_no_progress_calls,
        max_output_tokens=max_output, per_request_cost_upper_bound=parent_policy.per_request_cost_upper_bound,
    )
    return policy, binding


def validate_subagent_writable_globs(
    requested: Sequence[str], policy_writable: tuple[str, ...], policy_protected: tuple[str, ...],
) -> tuple[str, ...]:
    """校验写代码子 Agent 的可写路径规则，未指定时继承项目可写范围。"""
    if not requested:
        return tuple(policy_writable)
    validated: list[str] = []
    seen: set[str] = set()
    for pattern in requested:
        if not is_glob_allowed(pattern, policy_writable, policy_protected):
            raise TaskBoundaryError(
                "workspace_path_not_assigned",
                details={
                    "pattern": pattern, "writable_globs": list(policy_writable),
                    "hint": "子 Agent 的 writable_globs 必须在项目允许修改范围内，且不能命中受保护路径。",
                },
            )
        key = pattern.casefold()
        if key not in seen:
            seen.add(key)
            validated.append(pattern)
    return tuple(validated)


def record_subagent_event_in_uow(
    connection: Connection, *, parent_session_id: str, child_session_id: str,
    payload: dict[str, Any], run_id: str | None = None, tool_call_id: str | None = None,
) -> None:
    """在父会话时间线写入子 Agent 进度事件并推送流通知。"""
    append_session_turn_in_uow(
        connection, session_id=parent_session_id, kind="subagent_event",
        run_id=run_id, tool_call_id=tool_call_id, child_session_id=child_session_id, payload=payload,
    )
    notify_in_uow(connection, AGENT_STREAM_CHANNEL, parent_session_id)
    if run_id is not None:
        notify_in_uow(connection, AGENT_STREAM_CHANNEL, run_id)
        return
    active_run = connection.scalar(
        select(agent_runs.c.run_id)
        .where(agent_runs.c.session_id == parent_session_id, agent_runs.c.state.in_(("queued", "running")))
        .limit(1)
    )
    if active_run is not None:
        notify_in_uow(connection, AGENT_STREAM_CHANNEL, active_run)


def _build_subagent_start_request(
    connection: Connection, *, task: Mapping[str, Any], child_session_id: str, child_run_id: str,
    context_id: str, goal: str, work_item_id: str, work_item_revision: int, inputs,
    policy: RunPolicy, work_item_spec: WorkItemRunSpec, permission_revision: int,
    permission_scopes: tuple[str, ...], budget_limit,
) -> tuple[RuntimeStartRequest, str]:
    tools = filter_protocol_tools_in_uow(connection, task, policy.tool_protocol_revision, declaration=inputs.declaration)
    history_ref = EngineeringRef(
        kind="history", object_id=child_session_id, revision="0", digest=EMPTY_HISTORY, digest_algorithm="sha256",
    )
    safe_goal = sanitize_subagent_text(goal, max_chars=4096)
    decl = inputs.declaration
    package = ContextPackage(
        context_id=context_id, context_revision="1", run_id=child_run_id,
        input_set_ref=inputs.input_set_ref, work_item_id=work_item_id, work_item_revision=work_item_revision,
        requirement_ref=decl.requirement_ref, acceptance_assets_ref=decl.acceptance_assets_ref,
        source_ref=decl.source_ref, baseline_commit=decl.source_ref.revision,
        starting_history_ref=history_ref, tool_names=tools, permission_revision=permission_revision,
        permission_scopes=permission_scopes, budget_limit=budget_limit, budget_currency=decl.budget.currency,
        work_item_spec=work_item_spec, human_message=safe_goal,
    )
    incoming = RuntimeInput(
        task_id=task["task_id"], session_id=child_session_id, run_id=child_run_id, expected_session_version=0,
        expected_task_control_revision=task["control_revision"],
        expected_input_validity_revision=task["input_validity_revision"],
        context_package=EngineeringRef(
            kind="context", object_id=package.context_id, revision="1",
            digest=contract_digest(package), digest_algorithm="sha256",
        ),
        input_set=inputs.input_set_ref, committed_history=history_ref,
    )
    return RuntimeStartRequest(runtime_input=incoming, context=package, policy=policy), safe_goal


def create_and_enqueue_subagent_in_uow(
    uow, client, *, task: Mapping[str, Any], parent_session_id: str, parent_run_id: str,
    source_command_id: str, tool_call_id: str, child_session_id: str, child_run_id: str,
    context_id: str, title: str, goal: str, work_item_id: str, work_item_revision: int,
    inputs, policy: RunPolicy, work_item_spec: WorkItemRunSpec, permission_revision: int,
    permission_scopes: tuple[str, ...], budget_limit, branch_name: str | None = None,
) -> str:
    """插入新子会话行、入队首轮 Run，并写入子会话首条消息与父会话子事件。"""
    child_request, safe_goal = _build_subagent_start_request(
        uow.connection, task=task, child_session_id=child_session_id, child_run_id=child_run_id,
        context_id=context_id, goal=goal, work_item_id=work_item_id, work_item_revision=work_item_revision,
        inputs=inputs, policy=policy, work_item_spec=work_item_spec,
        permission_revision=permission_revision, permission_scopes=permission_scopes, budget_limit=budget_limit,
    )
    session_kind = "subagent_write" if policy.role == "subagent_write" else "subagent_readonly"
    uow.connection.execute(insert(agent_sessions).values(
        session_id=child_session_id, parent_session_id=parent_session_id, session_kind=session_kind,
        title=title, task_id=task["task_id"], work_item_id=work_item_id, source_command_id=source_command_id,
        epoch_id=policy.epoch_id, version=0, history_key=EMPTY_HISTORY, state="idle",
    ))
    workflow_id = enqueue_prepared_run_in_uow(uow, client, source_command_id, child_request, new_session=False)
    append_event(
        uow.connection, command_id=source_command_id, project_id=task["project_id"],
        aggregate_kind="agent_run", aggregate_id=child_run_id, aggregate_version=0,
        event_id="agent-run-queued-" + child_run_id, event_type="agent_run.queued",
        schema_version=AGENT_RUN_EVENT_SCHEMA,
        payload=AgentRunEventPayload(run_id=child_run_id, session_id=child_session_id, task_id=task["task_id"], state="queued"),
    )
    notify_in_uow(uow.connection, AGENT_STREAM_CHANNEL, child_run_id)
    notify_in_uow(uow.connection, AGENT_STREAM_CHANNEL, child_session_id)
    append_session_turn_in_uow(
        uow.connection, session_id=child_session_id, kind="user_message", run_id=child_run_id,
        payload={"text": safe_goal, "sender_kind": "agent", "title": title},
    )
    event_payload: dict[str, Any] = {
        "event": "spawned", "child_session_id": child_session_id, "title": title,
        "access_mode": access_mode_for_kind(session_kind), "state": "queued", "work_item_id": work_item_id,
        "workspace_id": work_item_spec.workspace.workspace_id if work_item_spec.workspace is not None else None,
        "run_id": child_run_id, **({"branch": branch_name} if branch_name is not None else {}),
    }
    record_subagent_event_in_uow(
        uow.connection, parent_session_id=parent_session_id, child_session_id=child_session_id,
        run_id=parent_run_id, tool_call_id=tool_call_id, payload=event_payload,
    )
    return workflow_id


def is_subagent_settled_in_uow(connection: Connection, child_session_id: str) -> bool:
    """判断子会话是否已结束当前阶段（无活跃 Run、无未结等待、无待消费输入且处于非活跃态）。"""
    require_transaction(connection)
    row = connection.execute(
        select(agent_sessions.c.state, agent_sessions.c.deleted_at)
        .where(agent_sessions.c.session_id == child_session_id)
    ).mappings().one_or_none()
    if row is None or row["deleted_at"] is not None:
        return True
    if row["state"] not in _SETTLED_SESSION_STATES:
        return False
    if connection.scalar(select(agent_runs.c.run_id).where(
        agent_runs.c.session_id == child_session_id, agent_runs.c.state.in_(("queued", "running")),
    ).limit(1)) is not None:
        return False
    if open_session_wait_id(connection, child_session_id) is not None:
        return False
    return connection.scalar(select(agent_session_inputs.c.input_id).where(
        agent_session_inputs.c.session_id == child_session_id, agent_session_inputs.c.state == "pending",
    ).limit(1)) is None


def _read_current_tool_in_uow(connection: Connection, session_id: str) -> str | None:
    running_run_id = connection.scalar(select(agent_runs.c.run_id).where(
        agent_runs.c.session_id == session_id, agent_runs.c.state == "running",
    ).limit(1))
    if running_run_id is None:
        return None
    rows = connection.execute(
        select(agent_run_stream_chunks.c.kind, agent_run_stream_chunks.c.payload_json)
        .where(
            agent_run_stream_chunks.c.run_id == running_run_id,
            agent_run_stream_chunks.c.kind.in_(("tool_call", "tool_result")),
        )
        .order_by(agent_run_stream_chunks.c.seq.asc())
    ).mappings().all()
    active_calls: dict[str, str] = {}
    order: list[str] = []
    for row in rows:
        payload = row["payload_json"] if isinstance(row["payload_json"], dict) else {}
        call_id = payload.get("tool_call_id")
        if not isinstance(call_id, str) or not call_id:
            continue
        if row["kind"] == "tool_call":
            tool_name = payload.get("tool_name") or payload.get("action")
            if isinstance(tool_name, str) and 1 <= len(tool_name) <= 160:
                active_calls[call_id] = tool_name
                order.append(call_id)
        else:
            active_calls.pop(call_id, None)
    return next((active_calls[cid] for cid in reversed(order) if cid in active_calls), None)


def _read_last_summary_in_uow(connection: Connection, session_id: str) -> str | None:
    result_json = connection.scalar(
        select(agent_runs.c.result_json)
        .where(
            agent_runs.c.session_id == session_id,
            agent_runs.c.state.in_(("succeeded", "failed", "interrupted")),
            agent_runs.c.result_json.is_not(None),
        )
        .order_by(agent_runs.c.created_at.desc(), agent_runs.c.run_id.desc()).limit(1)
    )
    if isinstance(result_json, dict):
        summary = (result_json.get("handoff") or {}).get("summary") if isinstance(result_json.get("handoff"), dict) else None
        if isinstance(summary, str) and summary.strip():
            return safe_context_text(summary.strip())[:1024]
    turn_payload = connection.scalar(
        select(agent_session_turns.c.payload_json)
        .where(agent_session_turns.c.session_id == session_id, agent_session_turns.c.kind == "assistant_text")
        .order_by(agent_session_turns.c.turn_seq.desc()).limit(1)
    )
    if isinstance(turn_payload, dict) and isinstance(turn_payload.get("text"), str) and turn_payload["text"].strip():
        return safe_context_text(turn_payload["text"].strip())[:1024]
    return None


def _read_session_costs_in_uow(connection: Connection, session_id: str, currency: str) -> tuple[str | None, str]:
    requests = (
        select(agent_model_requests.c.request_record_id, agent_model_requests.c.reserved_cost)
        .select_from(agent_model_requests.join(agent_runs))
        .where(agent_runs.c.session_id == session_id).subquery()
    )
    totals = connection.execute(fee_totals(requests, currency)).one()
    known = amount(totals.known_calculated_cost) if totals.known_calculated_cost is not None else None
    effective = amount(totals.effective_budget_cost) if totals.effective_budget_cost is not None else "0"
    return known, effective


def _snapshot_one_subagent_in_uow(
    uow, *, actor, task_id: str, parent_session_id: str, currency: str, child: Mapping[str, Any],
) -> SubagentStatusSnapshot:
    child_id = child["session_id"]
    workspace_id = child_spec = base_commit = None
    if child["session_kind"] == "subagent_write" and child["work_item_id"] is not None:
        workspace_id = uow.connection.scalar(select(current_workspaces.c.workspace_id).where(
            current_workspaces.c.task_id == task_id, current_workspaces.c.work_item_id == child["work_item_id"],
        ))
        req_json = uow.connection.scalar(select(work_items.c.run_requirements_json).where(
            work_items.c.task_id == task_id, work_items.c.work_item_id == child["work_item_id"],
        ))
        sub_meta = req_json.get("subagent") if isinstance(req_json, dict) else None
        if isinstance(sub_meta, dict) and isinstance(sub_meta.get("base_commit"), str):
            base_commit = sub_meta["base_commit"]
        if workspace_id is not None and actor is not None:
            try:
                child_spec = workspace_read_spec_in_uow(uow, actor, workspace_id)
                base_commit = base_commit or child_spec.binding.base_commit
            except (TaskBoundaryError, WorkspaceFileError):
                child_spec = None

    known_cost, effective_cost = _read_session_costs_in_uow(uow.connection, child_id, currency)
    status = SubagentSessionStatus(
        session_id=child_id, parent_session_id=parent_session_id, title=(child["title"] or child_id)[:160],
        access_mode=access_mode_for_kind(child["session_kind"]), state=child["state"],
        work_item_id=child["work_item_id"], workspace_id=workspace_id,
        current_tool=_read_current_tool_in_uow(uow.connection, child_id), changed_files=(),
        last_activity_at=child["last_activity_at"], last_summary=_read_last_summary_in_uow(uow.connection, child_id),
        known_calculated_cost=known_cost, effective_budget_cost=effective_cost,
    )
    return SubagentStatusSnapshot(status=status, child_spec=child_spec, base_commit=base_commit)


def build_subagent_status_snapshots_in_uow(
    uow, *, actor, task_id: str, parent_session_id: str, currency: str,
    child_session_ids: Sequence[str] | None = None, include_deleted: bool = False,
) -> list[SubagentStatusSnapshot]:
    """在事务内读取子会话状态、当前工具、最新摘要与费用，并附带改动查询凭据。"""
    require_transaction(uow.connection)
    stmt = select(agent_sessions).where(
        agent_sessions.c.parent_session_id == parent_session_id,
        agent_sessions.c.task_id == task_id,
    )
    if not include_deleted:
        stmt = stmt.where(agent_sessions.c.deleted_at.is_(None))
    if child_session_ids is not None:
        stmt = stmt.where(agent_sessions.c.session_id.in_(list(child_session_ids)))
    rows = uow.connection.execute(
        stmt.order_by(agent_sessions.c.created_at.asc(), agent_sessions.c.session_id.asc())
    ).mappings().all()
    if child_session_ids is not None:
        by_id = {row["session_id"]: row for row in rows}
        ordered_rows = [by_id[cid] for cid in child_session_ids if cid in by_id]
        if len(ordered_rows) != len(child_session_ids):
            raise TaskBoundaryError("subagent_not_found", status_code=404)
    else:
        ordered_rows = list(rows)
    return [
        _snapshot_one_subagent_in_uow(
            uow, actor=actor, task_id=task_id, parent_session_id=parent_session_id, currency=currency, child=child,
        )
        for child in ordered_rows
    ]


def attach_changed_files(snapshots: Sequence[SubagentStatusSnapshot], subagent_bridge) -> list[SubagentSessionStatus]:
    """在事务外按需补充写代码子 Agent 相对基准提交的改动文件列表。"""
    results: list[SubagentSessionStatus] = []
    for snap in snapshots:
        changed: tuple[str, ...] = ()
        if subagent_bridge is not None and snap.child_spec is not None and snap.base_commit:
            try:
                raw_files = subagent_bridge.list_changed_files(child_spec=snap.child_spec, base_commit=snap.base_commit)
                changed = tuple(str(path) for path in raw_files[:256])
            except (WorkspaceFileError, TaskBoundaryError):
                changed = ()
        results.append(snap.status.model_copy(update={"changed_files": changed}))
    return results


def _fit_settled_wait_result(result: dict[str, Any]) -> dict[str, Any]:
    if len(rfc8785.dumps(result)) <= _MAX_SETTLED_PAYLOAD_BYTES:
        return result
    trimmed = {**result, "subagents": [dict(item) for item in result.get("subagents", ())]}
    for limit in (256, 64, 0):
        for item in trimmed["subagents"]:
            summary = item.get("last_summary")
            if isinstance(summary, str) and len(summary) > limit:
                item["last_summary"] = summary[:limit] if limit > 0 else None
        if len(rfc8785.dumps(trimmed)) <= _MAX_SETTLED_PAYLOAD_BYTES:
            return trimmed
    for item in trimmed["subagents"]:
        if isinstance(item.get("changed_files"), list) and len(item["changed_files"]) > 32:
            item["changed_files"] = item["changed_files"][:32]
    return trimmed


def read_subagent_wait_result_in_uow(
    uow, run, request, operation_id: str, *, subagent_bridge=None,
) -> dict[str, Any] | None:
    """读取或冻结子 Agent 等待结果：未就绪返回 None，首次就绪写入 settled 事件供后续重放。"""
    require_transaction(uow.connection)
    parent_session_id = request.runtime_input.session_id
    registered = uow.connection.execute(select(event_log).where(event_log.c.event_id == operation_id)).mappings().one_or_none()
    if (
        registered is None or registered["event_type"] != "agent_session.subagent_wait_registered"
        or registered["schema_version"] != SUBAGENT_WAIT_SCHEMA
    ):
        raise TaskBoundaryError("agent_operation_not_found", status_code=404)
    wait_payload = registered["payload"] if isinstance(registered["payload"], dict) else {}
    parent_row = uow.connection.execute(select(agent_sessions.c.task_id, agent_sessions.c.version).where(
        agent_sessions.c.session_id == parent_session_id,
    )).mappings().one_or_none()
    if (
        wait_payload.get("parent_session_id") != parent_session_id
        or parent_row is None or parent_row["task_id"] != request.runtime_input.task_id
    ):
        raise TaskBoundaryError("agent_operation_not_found", status_code=404)

    settled_event_id = f"{operation_id}:settled"
    settled = uow.connection.execute(select(event_log).where(event_log.c.event_id == settled_event_id)).mappings().one_or_none()
    if settled is not None:
        return (settled["payload"] or {}).get("result") if isinstance(settled["payload"], dict) else None

    child_ids = tuple(wait_payload.get("child_session_ids") or ())
    mode = wait_payload.get("mode", "all")
    ready_ids = [cid for cid in child_ids if is_subagent_settled_in_uow(uow.connection, cid)]
    if not ((len(ready_ids) == len(child_ids)) if mode == "all" else bool(ready_ids)):
        return None

    actor = actor_for_command(uow, run["source_command_id"])
    snapshots = build_subagent_status_snapshots_in_uow(
        uow, actor=actor, task_id=request.runtime_input.task_id, parent_session_id=parent_session_id,
        currency=request.context.budget_currency, child_session_ids=child_ids, include_deleted=True,
    )
    result = _fit_settled_wait_result({
        "status": "ready", "mode": mode, "ready_session_ids": ready_ids,
        "subagents": [item.model_dump(mode="json") for item in attach_changed_files(snapshots, subagent_bridge)],
    })
    append_event(
        uow.connection, command_id=run["source_command_id"], project_id=registered["project_id"],
        aggregate_kind="agent_session", aggregate_id=parent_session_id, aggregate_version=int(parent_row["version"]),
        event_id=settled_event_id, event_type="agent_session.subagent_wait_settled",
        schema_version=SUBAGENT_WAIT_SETTLED_SCHEMA,
        payload=SubagentWaitSettledPayload(operation_id=operation_id, parent_session_id=parent_session_id, result=result),
    )
    return result


def notify_parent_subagent_waits_in_uow(
    uow, client, *, child_session, task, child_state: str, child_summary: str | None,
    engineering_registration=None, preview_installation=None, subagent_bridge=None,
) -> str | None:
    """子会话阶段结束时记录父会话事件、推送流通知并唤醒挂起中的子 Agent 等待。"""
    del task
    require_transaction(uow.connection)
    parent_session_id = child_session.get("parent_session_id")
    if not parent_session_id:
        return None
    if uow.connection.scalar(select(agent_sessions.c.session_id).where(
        agent_sessions.c.session_id == parent_session_id, agent_sessions.c.deleted_at.is_(None),
    )) is None:
        return None

    record_subagent_event_in_uow(
        uow.connection, parent_session_id=parent_session_id, child_session_id=child_session["session_id"],
        payload={
            "event": "settled", "child_session_id": child_session["session_id"],
            "title": (child_session.get("title") or child_session["session_id"])[:160],
            "access_mode": access_mode_for_kind(child_session.get("session_kind", "subagent_readonly")),
            "state": child_state, "summary": safe_context_text(child_summary)[:1024] if child_summary else None,
        },
    )
    if client is None:
        return None
    has_wait = uow.connection.scalar(
        select(agent_operation_waits.c.wait_condition_id)
        .join(task_wait_conditions, task_wait_conditions.c.wait_condition_id == agent_operation_waits.c.wait_condition_id)
        .where(
            agent_operation_waits.c.session_id == parent_session_id,
            agent_operation_waits.c.continuation_run_id.is_(None),
            agent_operation_waits.c.operation_id.startswith(SUBAGENT_WAIT_PREFIX),
            task_wait_conditions.c.state == "waiting",
        ).limit(1)
    )
    if has_wait is None:
        return None
    from .agent_waits import resume_ready_waits_in_uow

    return resume_ready_waits_in_uow(
        uow, client, parent_session_id,
        engineering_registration=engineering_registration, preview_installation=preview_installation,
        subagent_bridge=subagent_bridge,
    )


def release_cancelled_subagent_work_item_in_uow(uow, *, task, session) -> None:
    """释放已取消写代码子 Agent 持有的非必需子工作项锁并将工作项标为 cancelled。"""
    require_transaction(uow.connection)
    if session.get("session_kind") != "subagent_write" or not session.get("work_item_id"):
        return
    work_item_id = session["work_item_id"]
    item = uow.connection.execute(select(work_items).where(
        work_items.c.task_id == task["task_id"], work_items.c.work_item_id == work_item_id,
    ).with_for_update()).mappings().one_or_none()
    if item is None or item["required"]:
        return
    if item["state"] not in {"accepted", "failed", "cancelled"}:
        update_work_item_by_id_in_uow(uow.connection, work_item_id, {
            "state": "cancelled", "owner_session_id": None, "blocked_reason": None, "revision": item["revision"] + 1,
        })
    elif item["owner_session_id"] is not None:
        update_work_item_by_id_in_uow(
            uow.connection, work_item_id, {"owner_session_id": None, "revision": item["revision"] + 1},
        )


def collect_descendant_session_ids_in_uow(connection: Connection, *, task_id: str, root_session_id: str) -> list[str]:
    """按层级递归收集目标子会话及其全部未删除后代子会话编号。"""
    rows = connection.execute(select(agent_sessions.c.session_id, agent_sessions.c.parent_session_id).where(
        agent_sessions.c.task_id == task_id, agent_sessions.c.deleted_at.is_(None),
    )).mappings().all()
    children_by_parent: dict[str | None, list[str]] = {}
    for row in rows:
        children_by_parent.setdefault(row["parent_session_id"], []).append(row["session_id"])
    for child_list in children_by_parent.values():
        child_list.sort()
    visited, seen, queue = [], set(), deque([root_session_id])
    while queue:
        current = queue.popleft()
        if current in seen:
            continue
        seen.add(current)
        visited.append(current)
        queue.extend(nxt for nxt in children_by_parent.get(current, ()) if nxt not in seen)
    return visited


def _interrupt_queued_session_run_in_uow(
    uow, *, task: Mapping[str, Any], session: Mapping[str, Any],
    run_row: Mapping[str, Any], cancel_reason: str, event_command_id: str,
) -> str:
    history_ref = EngineeringRef(
        kind="history", object_id=session["session_id"], revision=str(session["version"] + 1),
        digest=session["history_key"] or EMPTY_HISTORY, digest_algorithm="sha256",
    )
    turn = TurnResult(
        run_id=run_row["run_id"], outcome="continue_required", history_delta=history_ref,
        request_records=(), wait_condition_refs=(), delivery_refs=(), reason_code="agent_run_cancelled",
    )
    run_result = {
        "state": "interrupted", "turn": turn.model_dump(mode="json"),
        "fenced_control_revision": task["control_revision"],
        "handoff": {
            "reason": "agent_run_cancelled", "summary": f"本轮执行尚未启动即已取消：{cancel_reason}",
            "next_action": "如需继续执行请重新派发或发送消息。", "candidate_operation_id": None,
        },
    }
    interrupt_queued_run_in_uow(
        uow.connection, run_id=run_row["run_id"], session_id=session["session_id"],
        session_version=session["version"], cancel_reason=cancel_reason, run_result=run_result,
    )
    notify_in_uow(uow.connection, AGENT_STREAM_CHANNEL, run_row["run_id"])
    notify_in_uow(uow.connection, AGENT_STREAM_CHANNEL, session["session_id"])
    append_event(
        uow.connection, command_id=event_command_id, project_id=task["project_id"],
        aggregate_kind="agent_run", aggregate_id=run_row["run_id"], aggregate_version=run_row["request_count"] + 2,
        event_id="agent-run-finished-" + run_row["run_id"], event_type="agent_run.finished",
        schema_version=AGENT_RUN_EVENT_SCHEMA,
        payload=AgentRunEventPayload(
            run_id=run_row["run_id"], session_id=session["session_id"], task_id=task["task_id"],
            state="interrupted", outcome="continue_required", reason_code="agent_run_cancelled",
        ),
    )
    return run_row["workflow_id"]


def cancel_single_session_in_uow(
    uow, *, task: Mapping[str, Any], session: Mapping[str, Any],
    cancel_reason: str, event_command_id: str | None = None,
    pause_idle: bool = True, mark_running_run_cancelled: bool = True,
) -> tuple[bool, str | None]:
    """在单事务内取消指定会话的输入、等待和活跃 Run；无运行中 Run 时释放写子工作项。"""
    require_transaction(uow.connection)
    session_id = session["session_id"]
    cancel_pending_inputs_in_uow(uow.connection, session_id=session_id)
    waiting_ids = uow.connection.scalars(
        select(agent_operation_waits.c.wait_condition_id)
        .join(task_wait_conditions, task_wait_conditions.c.wait_condition_id == agent_operation_waits.c.wait_condition_id)
        .where(agent_operation_waits.c.session_id == session_id, task_wait_conditions.c.state == "waiting")
    ).all()
    if waiting_ids:
        close_waiting_conditions_in_uow(
            uow.connection, task_id=task["task_id"],
            wait_condition_ids=list(waiting_ids), control_revision=task["control_revision"],
        )

    active_run = uow.connection.execute(
        select(agent_runs).where(agent_runs.c.session_id == session_id, agent_runs.c.state.in_(("queued", "running")))
        .order_by(agent_runs.c.created_at.desc(), agent_runs.c.run_id.desc()).limit(1).with_for_update()
    ).mappings().one_or_none()
    if active_run is not None:
        if active_run["state"] == "queued":
            wf_id = _interrupt_queued_session_run_in_uow(
                uow, task=task, session=session, run_row=active_run, cancel_reason=cancel_reason,
                event_command_id=event_command_id or active_run["source_command_id"],
            )
            release_cancelled_subagent_work_item_in_uow(uow, task=task, session=session)
            return False, wf_id
        if mark_running_run_cancelled:
            request_active_run_cancel_in_uow(uow.connection, run_id=active_run["run_id"], cancel_reason=cancel_reason)
        notify_in_uow(uow.connection, AGENT_STREAM_CHANNEL, active_run["run_id"])
        notify_in_uow(uow.connection, AGENT_STREAM_CHANNEL, session_id)
        return True, None

    if pause_idle and session["state"] != "paused":
        uow.connection.execute(update(agent_sessions).where(agent_sessions.c.session_id == session_id).values(
            state="paused", last_activity_at=func.clock_timestamp(),
        ))
        notify_in_uow(uow.connection, AGENT_STREAM_CHANNEL, session_id)
    release_cancelled_subagent_work_item_in_uow(uow, task=task, session=session)
    return False, None


def cancel_task_sessions_in_uow(uow, *, task, reason: str) -> tuple[str, ...]:
    """任务取消时递归停止该任务下全部未删除会话，返回需事务外取消的排队 workflow_id 列表。"""
    require_transaction(uow.connection)
    cancel_reason = safe_context_text(reason)[:256] if reason else "任务已请求取消。"
    sessions = uow.connection.execute(
        select(agent_sessions)
        .where(agent_sessions.c.task_id == task["task_id"], agent_sessions.c.deleted_at.is_(None))
        .order_by(agent_sessions.c.session_id.asc()).with_for_update()
    ).mappings().all()
    queued_workflows: list[str] = []
    event_command_id = task.get("cancel_command_id")
    for session in sessions:
        _, wf_id = cancel_single_session_in_uow(
            uow, task=task, session=session, cancel_reason=cancel_reason, event_command_id=event_command_id,
            pause_idle=session["parent_session_id"] is not None or session["state"] != "completed",
            mark_running_run_cancelled=False,
        )
        if wf_id is not None:
            queued_workflows.append(wf_id)
    return tuple(queued_workflows)


def best_effort_cancel_workflows(client, workflow_ids: Sequence[str]) -> None:
    if client is None or not hasattr(client, "cancel_workflow"):
        return
    for wf_id in workflow_ids:
        try:
            client.cancel_workflow(wf_id)
        except Exception:
            pass
