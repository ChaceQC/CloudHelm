"""接口变更提案审批与落地：校验可写范围、增量更新共享契约、重置受影响工作项并发送通知。"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
import json
from typing import Any
from uuid import uuid4

from sqlalchemy import func, insert, select, update
from sqlalchemy.engine import Connection

from database.commands import lock_and_get
from database.uow import UnitOfWork, require_transaction
from modules.agent_runtime.tables import agent_runs
from modules.agent_runtime.agent_waits import notify_operation_in_uow
from modules.common.errors import TaskBoundaryError
from modules.tasks.autopilot import enqueue_autopilot
from modules.tasks.command_support import (
    TaskCommandContext,
    assert_result_read_access,
    command_result,
    lock_task_access,
    persist_result,
    rejected_result,
)
from modules.tasks.guards import MAX_REVISION, check_ordinary_progress, read_declaration, read_task, task_resource
from modules.tasks.interface_proposals import (
    DECIDED_PROPOSAL_STATES,
    INTERFACE_PROPOSAL_EVENT_SCHEMA,
    OPEN_PROPOSAL_STATES,
    TERMINAL_PROPOSAL_STATES,
    clean_optional_text,
    clean_required_text,
    load_active_plan_items,
)
from modules.tasks.proposal_tables import interface_change_notices, interface_change_proposals
from modules.tasks.store import (
    bump_task_version_in_uow,
    insert_proposal_notices_in_uow,
    update_proposal_decision_in_uow,
    update_work_item_by_id_in_uow,
)
from modules.tasks.tables import tasks, work_items
from modules.tasks.work_dependencies import refresh_work_dependencies
from modules.tasks.writable_paths import (
    glob_covered_by,
    globs_overlap,
    is_glob_allowed,
    path_matches_any,
    read_writable_policy,
)
from modules.identity.actors import Actor, validate_actor
from modules.identity.authorization import authorize_current
from modules.sandboxes.development_tables import workspace_development_environment_operations as dev_operations
from modules.sync.events import append_event
from modules.workspaces.operations import pending_workspace_operations, read_workspace_operation
from modules.workspaces.tables import current_workspaces as workspaces
from packages.contracts.identity.auth import CommandEnvelope, CommandIntent, request_digest
from packages.contracts.tasks.proposals import (
    InterfaceChangeDecision,
    InterfaceProposalEvent,
    InterfaceWorkItemEffect,
    ResolveInterfaceProposalRequest,
)
from packages.contracts.tasks.results import TaskCommandResult, TaskHttpResult
from packages.contracts.tasks.work_items import WorkItemRequirements


@dataclass(frozen=True, slots=True)
class _DecisionContext:
    uow: UnitOfWork
    client: Any
    actor: Actor
    task: Mapping[str, Any]
    proposal_row: Mapping[str, Any]
    event_command_id: str
    coordinator_run_id: str | None
    applied_command_id: str | None
    allow_human_override: bool
    engineering_registration: Any
    preview_installation: Any


def _has_pending_workspace_ops(connection: Connection, task_id: str, work_item_id: str) -> bool:
    workspace_id = connection.scalar(
        select(workspaces.c.workspace_id).where(
            workspaces.c.task_id == task_id, workspaces.c.work_item_id == work_item_id,
        )
    )
    for operation in pending_workspace_operations(connection, task_id):
        intent, _ = read_workspace_operation(connection, operation.operation_ref.object_id)
        if intent.result.binding.work_item_id == work_item_id:
            return True
        if workspace_id is not None and intent.result.workspace_id == workspace_id:
            return True
    if workspace_id is not None:
        return connection.scalar(
            select(dev_operations.c.operation_id).where(
                dev_operations.c.workspace_id == workspace_id,
                dev_operations.c.operation_state.in_(("pending", "unknown")),
            ).limit(1)
        ) is not None
    return False


def _merge_glob(existing: list[str], pattern: str) -> list[str]:
    if glob_covered_by(pattern, existing):
        return existing
    return [item for item in existing if not glob_covered_by(item, (pattern,))] + [pattern]


def _clean_decision(decision: InterfaceChangeDecision) -> InterfaceChangeDecision:
    cleaned = InterfaceChangeDecision(
        proposal_id=decision.proposal_id,
        outcome=decision.outcome,
        updated_contract=clean_required_text(decision.updated_contract, 8192) if decision.updated_contract is not None else None,
        path_grants=decision.path_grants,
        path_transfers=decision.path_transfers,
        work_item_effects=tuple(
            InterfaceWorkItemEffect(key=item.key, effect=item.effect, guidance=clean_optional_text(item.guidance, 1024))
            for item in decision.work_item_effects
        ),
        summary=clean_required_text(decision.summary, 1024),
        next_action=clean_required_text(decision.next_action, 512),
    )
    if len(cleaned.model_dump_json().encode("utf-8")) > 32768:
        raise TaskBoundaryError("interface_proposal_decision_too_large", status_code=422)
    return cleaned


def _resolve_event_command_id(
    connection: Connection, proposal_row: Mapping[str, Any], *,
    coordinator_run_id: str | None, applied_command_id: str | None,
) -> str:
    if applied_command_id:
        return applied_command_id
    for run_id in (coordinator_run_id, proposal_row["coordinator_run_id"], proposal_row["proposer_run_id"]):
        if run_id and (cmd_id := connection.scalar(select(agent_runs.c.source_command_id).where(agent_runs.c.run_id == run_id))):
            return cmd_id
    raise TaskBoundaryError("interface_proposal_command_not_found")


def _load_locked_proposal(connection: Connection, task_id: str, proposal_id: str, *, allow_human_override: bool) -> Mapping[str, Any]:
    p = interface_change_proposals.c
    row = connection.execute(
        select(interface_change_proposals).where(p.task_id == task_id, p.proposal_id == proposal_id).with_for_update()
    ).mappings().one_or_none()
    if row is None:
        raise TaskBoundaryError("interface_proposal_not_found", status_code=404, details={"proposal_id": proposal_id})
    allowed_states = {"open", "reviewing", "escalated"} if allow_human_override else {"open", "reviewing"}
    if row["state"] not in allowed_states:
        raise TaskBoundaryError("interface_proposal_already_decided", status_code=409, details={"proposal_id": proposal_id, "state": row["state"]})
    return row


def _record_non_approved_outcome(
    ctx: _DecisionContext,
    decision: InterfaceChangeDecision,
    *,
    state: str,
    event_type: str,
    outcome: str,
    escalation_reason: str | None = None,
    conflicting_paths: list[str] | None = None,
) -> dict[str, Any]:
    connection = ctx.uow.connection
    proposal_row = ctx.proposal_row
    now = connection.scalar(select(func.clock_timestamp()))
    update_proposal_decision_in_uow(connection, proposal_row["proposal_id"], {
        "state": state,
        "coordinator_run_id": ctx.coordinator_run_id or proposal_row["coordinator_run_id"],
        "decision_json": decision.model_dump(mode="json"),
        "applied_command_id": ctx.applied_command_id,
        "decided_at": now,
        "updated_at": now,
    })
    append_event(
        connection, command_id=ctx.event_command_id, project_id=ctx.task["project_id"],
        aggregate_kind="task", aggregate_id=ctx.task["task_id"], aggregate_version=ctx.task["version"],
        event_type=event_type, schema_version=INTERFACE_PROPOSAL_EVENT_SCHEMA,
        payload=InterfaceProposalEvent(
            proposal_id=proposal_row["proposal_id"], task_id=ctx.task["task_id"],
            proposer_work_item_id=proposal_row["proposer_work_item_id"], proposer_key=proposal_row["proposer_key"],
            state=state, base_contract_revision=proposal_row["base_contract_revision"],
            outcome=outcome, summary=decision.summary, escalation_reason=escalation_reason,
        ),
        correlation_id=proposal_row["proposal_id"],
    )
    if ctx.client is not None and ctx.task["state"] == "active":
        notify_operation_in_uow(
            ctx.uow, ctx.client, proposal_row["proposal_id"],
            engineering_registration=ctx.engineering_registration, preview_installation=ctx.preview_installation,
        )
    result: dict[str, Any] = {
        "proposal_id": proposal_row["proposal_id"], "state": state,
        "affected_work_item_ids": [], "escalated": state == "escalated",
    }
    if escalation_reason is not None:
        result["escalation_reason"] = escalation_reason
    if conflicting_paths:
        result["conflicting_paths"] = conflicting_paths
    return result


def _apply_path_transfers(
    connection: Connection, task_id: str,
    active_devs: Mapping[str, tuple[Mapping[str, Any], WorkItemRequirements]],
    globs_by_key: dict[str, list[str]], transfers: tuple[Any, ...],
    project_globs: tuple[str, ...], protected_globs: tuple[str, ...], *, allow_human_override: bool,
) -> list[str]:
    written_conflicts: list[str] = []
    for transfer in transfers:
        if transfer.from_key not in active_devs or transfer.to_key not in active_devs:
            raise TaskBoundaryError(
                "interface_proposal_transfer_invalid", status_code=422,
                details={"from_key": transfer.from_key, "to_key": transfer.to_key, "valid_keys": sorted(active_devs)},
            )
        if not is_glob_allowed(transfer.pattern, project_globs, protected_globs):
            raise TaskBoundaryError(
                "interface_proposal_path_not_allowed", status_code=422,
                details={"invalid_glob": transfer.pattern, "project_globs": list(project_globs)},
            )
        if not is_glob_allowed(transfer.pattern, tuple(globs_by_key[transfer.from_key]), protected_globs):
            raise TaskBoundaryError(
                "interface_proposal_path_not_owned", status_code=422,
                details={"from_key": transfer.from_key, "pattern": transfer.pattern},
            )
        if not allow_human_override:
            from_item_id = active_devs[transfer.from_key][0]["work_item_id"]
            from_workspace_id = connection.scalar(
                select(workspaces.c.workspace_id).where(
                    workspaces.c.task_id == task_id, workspaces.c.work_item_id == from_item_id,
                )
            )
            if from_workspace_id is not None:
                from modules.workspaces.queries import written_paths

                for path in written_paths(connection, from_workspace_id):
                    if path_matches_any(path, (transfer.pattern,)):
                        written_conflicts.append(f"{transfer.from_key}:{path}")
        globs_by_key[transfer.from_key] = [
            item for item in globs_by_key[transfer.from_key] if not glob_covered_by(item, (transfer.pattern,))
        ]
        globs_by_key[transfer.to_key] = _merge_glob(globs_by_key[transfer.to_key], transfer.pattern)
    return written_conflicts


def _apply_path_grants_and_validate(
    active_devs: Mapping[str, tuple[Mapping[str, Any], WorkItemRequirements]],
    globs_by_key: dict[str, list[str]], grants: tuple[Any, ...],
    project_globs: tuple[str, ...], protected_globs: tuple[str, ...],
) -> None:
    for grant in grants:
        if grant.work_item_key not in active_devs:
            raise TaskBoundaryError(
                "interface_proposal_grant_invalid", status_code=422,
                details={"work_item_key": grant.work_item_key, "valid_keys": sorted(active_devs)},
            )
        for pattern in grant.globs:
            if not is_glob_allowed(pattern, project_globs, protected_globs):
                raise TaskBoundaryError(
                    "interface_proposal_path_not_allowed", status_code=422,
                    details={"invalid_glob": pattern, "project_globs": list(project_globs)},
                )
            globs_by_key[grant.work_item_key] = _merge_glob(globs_by_key[grant.work_item_key], pattern)

    assigned_pairs: list[tuple[str, str]] = []
    for key, globs in globs_by_key.items():
        if not globs:
            raise TaskBoundaryError("interface_proposal_empty_writable_globs", status_code=422, details={"work_item_key": key})
        if len(globs) > 128:
            raise TaskBoundaryError("work_plan_too_large", status_code=422)
        for pattern in globs:
            for owner_key, owner_pattern in assigned_pairs:
                if owner_key != key and globs_overlap(pattern, owner_pattern):
                    raise TaskBoundaryError(
                        "interface_proposal_path_overlap", status_code=422,
                        details={"keys": [owner_key, key], "patterns": [owner_pattern, pattern]},
                    )
            assigned_pairs.append((key, pattern))


def _validate_work_item_effects(
    active_devs: Mapping[str, tuple[Mapping[str, Any], WorkItemRequirements]],
    effects: tuple[InterfaceWorkItemEffect, ...],
) -> dict[str, InterfaceWorkItemEffect]:
    effect_by_key: dict[str, InterfaceWorkItemEffect] = {}
    for eff in effects:
        if eff.key not in active_devs:
            raise TaskBoundaryError(
                "interface_proposal_effect_key_invalid", status_code=422,
                details={"work_item_key": eff.key, "valid_keys": sorted(active_devs)},
            )
        effect_by_key[eff.key] = eff
    return effect_by_key


def _bump_task_version(connection: Connection, task: Mapping[str, Any]) -> Mapping[str, Any]:
    return bump_task_version_in_uow(connection, task)


def _update_single_dev_item(
    connection: Connection, task_id: str, key: str, row: Mapping[str, Any], req: WorkItemRequirements,
    new_globs: tuple[str, ...], explicit_effect: InterfaceWorkItemEffect | None,
    common_updates: Mapping[str, Any], clean_decision: InterfaceChangeDecision,
    proposal_id: str, new_contract_revision: int,
) -> tuple[bool, bool, dict[str, Any] | None]:
    globs_changed = new_globs != req.assignment.writable_globs
    if explicit_effect is not None:
        effect, guidance = explicit_effect.effect, explicit_effect.guidance
    elif globs_changed:
        effect, guidance = "modify", clean_decision.next_action
    else:
        effect, guidance = "unchanged", ""

    is_affected = globs_changed or effect in {"modify", "recheck"}
    new_assignment = req.assignment.model_copy(update={**common_updates, "writable_globs": new_globs})
    req_updates: dict[str, Any] = {"assignment": new_assignment}
    col_values: dict[str, Any] = {}
    candidate_cleared = False

    if is_affected:
        candidate_cleared = req.submitted_candidate_id is not None
        req_updates["submitted_candidate_id"] = None
        if row["state"] == "submitted":
            col_values["state"] = "ready"
        elif row["state"] == "accepted":
            col_values.update({"state": "ready", "accepted_input_set_key": None, "acceptance_evidence_key": None})
        if not _has_pending_workspace_ops(connection, task_id, row["work_item_id"]):
            if row["revision"] >= MAX_REVISION:
                raise TaskBoundaryError("revision_exhausted")
            col_values["revision"] = row["revision"] + 1

    req_payload = req.model_copy(update=req_updates).model_dump(mode="json")
    if len(json.dumps(req_payload, ensure_ascii=False).encode("utf-8")) > 32768:
        raise TaskBoundaryError("work_plan_too_large", status_code=422)
    col_values["run_requirements_json"] = req_payload
    update_work_item_by_id_in_uow(connection, row["work_item_id"], col_values)

    notice_row = None
    if is_affected or (explicit_effect is not None and guidance):
        notice_summary = {
            "guidance": guidance, "summary": clean_decision.summary, "next_action": clean_decision.next_action,
            "contract_revision": new_contract_revision, "writable_globs_changed": globs_changed,
        }
        if len(json.dumps(notice_summary, ensure_ascii=False).encode("utf-8")) > 8192:
            notice_summary["guidance"] = guidance[:512]
            notice_summary["summary"] = clean_decision.summary[:512]
            notice_summary["next_action"] = clean_decision.next_action[:256]
        notice_row = {
            "notice_id": "notice-" + uuid4().hex[:24], "proposal_id": proposal_id, "task_id": task_id,
            "recipient_work_item_id": row["work_item_id"], "recipient_key": key,
            "effect": effect, "summary_json": notice_summary, "state": "pending",
        }
    return is_affected, candidate_cleared, notice_row


def _update_integration_work_item(
    connection: Connection, task_id: str, integration_row: Mapping[str, Any],
    integration_req: WorkItemRequirements, common_updates: Mapping[str, Any], *, any_candidate_cleared: bool,
) -> None:
    req_updates: dict[str, Any] = {"assignment": integration_req.assignment.model_copy(update=dict(common_updates))}
    values: dict[str, Any] = {}
    if any_candidate_cleared:
        req_updates["submitted_candidate_id"] = None
        if not _has_pending_workspace_ops(connection, task_id, integration_row["work_item_id"]):
            if integration_row["revision"] >= MAX_REVISION:
                raise TaskBoundaryError("revision_exhausted")
            values["revision"] = integration_row["revision"] + 1
    payload = integration_req.model_copy(update=req_updates).model_dump(mode="json")
    if len(json.dumps(payload, ensure_ascii=False).encode("utf-8")) > 32768:
        raise TaskBoundaryError("work_plan_too_large", status_code=422)
    values["run_requirements_json"] = payload
    update_work_item_by_id_in_uow(connection, integration_row["work_item_id"], values)


def _finalize_approved_proposal(
    ctx: _DecisionContext, updated_task: Mapping[str, Any], clean_decision: InterfaceChangeDecision, *,
    new_task_version: int, new_contract_revision: int, affected_work_item_ids: list[str],
    affected_keys: list[str], notice_rows: list[dict[str, Any]],
) -> dict[str, Any]:
    connection = ctx.uow.connection
    proposal_row = ctx.proposal_row
    if affected_work_item_ids:
        refresh_work_dependencies(connection, updated_task["task_id"])
    if notice_rows:
        insert_proposal_notices_in_uow(connection, notice_rows)
    now = connection.scalar(select(func.clock_timestamp()))
    update_proposal_decision_in_uow(connection, proposal_row["proposal_id"], {
        "state": "approved",
        "coordinator_run_id": ctx.coordinator_run_id or proposal_row["coordinator_run_id"],
        "decision_json": clean_decision.model_dump(mode="json"),
        "applied_command_id": ctx.applied_command_id,
        "decided_at": now,
        "updated_at": now,
    })
    append_event(
        connection, command_id=ctx.event_command_id, project_id=updated_task["project_id"],
        aggregate_kind="task", aggregate_id=updated_task["task_id"], aggregate_version=new_task_version,
        event_type="task.interface_proposal_approved", schema_version=INTERFACE_PROPOSAL_EVENT_SCHEMA,
        payload=InterfaceProposalEvent(
            proposal_id=proposal_row["proposal_id"], task_id=updated_task["task_id"],
            proposer_work_item_id=proposal_row["proposer_work_item_id"], proposer_key=proposal_row["proposer_key"],
            state="approved", base_contract_revision=proposal_row["base_contract_revision"],
            new_contract_revision=new_contract_revision, outcome="approved",
            affected_keys=tuple(affected_keys), summary=clean_decision.summary,
        ),
        correlation_id=proposal_row["proposal_id"],
    )
    if ctx.client is not None and updated_task["state"] == "active":
        notify_operation_in_uow(
            ctx.uow, ctx.client, proposal_row["proposal_id"],
            engineering_registration=ctx.engineering_registration, preview_installation=ctx.preview_installation,
        )
    return {
        "proposal_id": proposal_row["proposal_id"], "state": "approved",
        "task_version": new_task_version, "contract_revision": new_contract_revision,
        "affected_work_item_ids": affected_work_item_ids, "escalated": False,
    }


def _apply_approved_decision(ctx: _DecisionContext, clean_decision: InterfaceChangeDecision) -> dict[str, Any]:
    connection, task = ctx.uow.connection, ctx.task
    integration_entry, active_devs = load_active_plan_items(connection, task, for_update=True)
    if integration_entry is None or not active_devs:
        raise TaskBoundaryError("interface_proposal_requires_multi_dev")
    integration_row, integration_req = integration_entry
    declaration = read_declaration(connection, task)
    project_globs, protected_globs = read_writable_policy(connection, task["project_id"], declaration)
    if not project_globs:
        raise TaskBoundaryError("deployment_analysis_read_only", status_code=403)

    globs_by_key = {key: list(req.assignment.writable_globs) for key, (_, req) in active_devs.items()}
    written_conflicts = _apply_path_transfers(
        connection, task["task_id"], active_devs, globs_by_key, clean_decision.path_transfers,
        project_globs, protected_globs, allow_human_override=ctx.allow_human_override,
    )
    if written_conflicts and not ctx.allow_human_override:
        conflict_text = "、".join(written_conflicts[:8])
        escalated = InterfaceChangeDecision(
            proposal_id=clean_decision.proposal_id, outcome="human_decision_required",
            updated_contract=clean_decision.updated_contract, path_grants=clean_decision.path_grants,
            path_transfers=clean_decision.path_transfers, work_item_effects=clean_decision.work_item_effects,
            summary=clean_required_text(f"路径转移涉及原开发者已修改的文件（{conflict_text}），不能自动移交，请人工拍板。", 1024),
            next_action="核对冲突文件改动，由人工确认是否强行移交路径、改由原开发者修改或驳回提案。",
        )
        return _record_non_approved_outcome(
            ctx, escalated, state="escalated", event_type="task.interface_proposal_escalated",
            outcome="human_decision_required", escalation_reason="interface_proposal_written_path_conflict",
            conflicting_paths=written_conflicts,
        )

    _apply_path_grants_and_validate(active_devs, globs_by_key, clean_decision.path_grants, project_globs, protected_globs)
    effect_by_key = _validate_work_item_effects(active_devs, clean_decision.work_item_effects)
    updated_task = _bump_task_version(connection, task)
    new_task_version = updated_task["version"]
    new_contract_revision = integration_req.assignment.contract_revision + 1
    if new_contract_revision > MAX_REVISION:
        raise TaskBoundaryError("revision_exhausted")

    common_updates: dict[str, Any] = {
        "contract": clean_decision.updated_contract,
        "contract_revision": new_contract_revision,
        "plan_revision": new_task_version,
    }
    if ctx.applied_command_id is not None:
        common_updates.update({"command_id": ctx.applied_command_id, "confirmed_by": ctx.actor.principal.subject_id})

    affected_ids: list[str] = []
    affected_keys: list[str] = []
    notice_rows: list[dict[str, Any]] = []
    any_candidate_cleared = False
    for key, (row, req) in active_devs.items():
        is_affected, cleared, notice = _update_single_dev_item(
            connection, task["task_id"], key, row, req, tuple(globs_by_key[key]),
            effect_by_key.get(key), common_updates, clean_decision, ctx.proposal_row["proposal_id"], new_contract_revision,
        )
        if is_affected:
            affected_ids.append(row["work_item_id"])
            affected_keys.append(key)
        any_candidate_cleared = any_candidate_cleared or cleared
        if notice is not None:
            notice_rows.append(notice)

    _update_integration_work_item(
        connection, task["task_id"], integration_row, integration_req,
        common_updates, any_candidate_cleared=any_candidate_cleared,
    )
    return _finalize_approved_proposal(
        ctx, updated_task, clean_decision, new_task_version=new_task_version,
        new_contract_revision=new_contract_revision, affected_work_item_ids=affected_ids,
        affected_keys=affected_keys, notice_rows=notice_rows,
    )


def apply_interface_proposal_decision_in_uow(
    uow: UnitOfWork, client, actor: Actor, task: Mapping[str, Any], decision: InterfaceChangeDecision, *,
    coordinator_run_id: str | None = None, applied_command_id: str | None = None,
    allow_human_override: bool = False, engineering_registration=None, preview_installation=None,
) -> dict[str, Any]:
    """在已持有任务锁的事务内落地接口变更提案结论，增量更新共享契约与受影响工作项。"""
    connection = uow.connection
    require_transaction(connection)
    proposal_row = _load_locked_proposal(connection, task["task_id"], decision.proposal_id, allow_human_override=allow_human_override)
    clean_decision = _clean_decision(decision)
    event_command_id = _resolve_event_command_id(
        connection, proposal_row, coordinator_run_id=coordinator_run_id, applied_command_id=applied_command_id,
    )
    ctx = _DecisionContext(
        uow=uow, client=client, actor=actor, task=task, proposal_row=proposal_row,
        event_command_id=event_command_id, coordinator_run_id=coordinator_run_id,
        applied_command_id=applied_command_id, allow_human_override=allow_human_override,
        engineering_registration=engineering_registration, preview_installation=preview_installation,
    )
    if clean_decision.outcome == "rejected":
        return _record_non_approved_outcome(
            ctx, clean_decision, state="rejected", event_type="task.interface_proposal_rejected", outcome="rejected",
        )
    if clean_decision.outcome == "human_decision_required":
        return _record_non_approved_outcome(
            ctx, clean_decision, state="escalated", event_type="task.interface_proposal_escalated",
            outcome="human_decision_required",
        )
    return _apply_approved_decision(ctx, clean_decision)


def _execute_resolve_in_savepoint(
    context: TaskCommandContext, client, task_id: str, proposal_id: str, request: ResolveInterfaceProposalRequest,
) -> tuple[TaskCommandResult, int, dict[str, Any] | None]:
    applied: dict[str, Any] | None = None
    try:
        with context.uow.connection.begin_nested():
            if request.decision.proposal_id != proposal_id:
                raise TaskBoundaryError("interface_proposal_id_mismatch", status_code=422)
            check_ordinary_progress(
                context.task,
                expected_version=request.expected_version,
                expected_control_revision=request.expected_control_revision,
                expected_input_validity_revision=request.expected_input_validity_revision,
                allowed_states=("active", "paused"),
            )
            applied = apply_interface_proposal_decision_in_uow(
                context.uow, client, context.actor, context.task, request.decision,
                applied_command_id=context.envelope.command_id, allow_human_override=True,
            )
            context.task = read_task(context.uow.connection, task_id, for_update=True)
            return command_result(context, "proposal_resolved", f"interface_proposal_{applied['state']}"), 200, applied
    except TaskBoundaryError as error:
        context.task = read_task(context.uow.connection, task_id, for_update=True)
        result, status = rejected_result(context, error)
        return result, status, None


def resolve_interface_proposal_in_uow(
    uow: UnitOfWork, client, actor: Actor, task_id: str, proposal_id: str,
    request: ResolveInterfaceProposalRequest, *, idempotency_key: str,
) -> TaskHttpResult:
    """人工处理已升级或待复核的接口变更提案，同事务记命令并校验权限与版本。"""
    validate_actor(actor)
    task, authorization = lock_task_access(uow, actor, task_id, "task.command")
    resource = task_resource(task)
    authorize_current(uow, actor, resource, "workspace.write")
    if actor.principal.kind != "human":
        raise TaskBoundaryError("interface_proposal_human_required", status_code=403)

    intent = CommandIntent(
        request_schema_revision="interface-proposal-resolve-r1", caller=actor.principal,
        scope=resource.scope, target=resource.target_scope, action="task.command",
        expected_resource_revision=request.expected_version,
    )
    envelope = CommandEnvelope(
        **intent.model_dump(), command_id=uuid4().hex, idempotency_key=idempotency_key,
        request_digest=request_digest(intent, request),
    )
    context = TaskCommandContext(uow, actor, task, authorization, envelope)
    existing = lock_and_get(uow.connection, envelope)
    if existing is not None:
        result = TaskCommandResult.model_validate(existing.result)
        assert_result_read_access(context, result)
        return TaskHttpResult(status_code=existing.status_code, body=result)

    result, status, applied = _execute_resolve_in_savepoint(context, client, task_id, proposal_id, request)
    http_result = persist_result(context, result, status)
    if (
        status == 200 and applied is not None and applied["state"] == "approved"
        and applied["affected_work_item_ids"] and client is not None and context.task["state"] == "active"
    ):
        enqueue_autopilot(
            uow, client, "task.resume_progress", task_id, envelope.command_id,
            f"resume-after-proposal-{proposal_id}-{envelope.command_id}",
            trigger_kind="interface_proposal_resolved",
            related_object_kind="interface_proposal", related_object_id=proposal_id,
        )
    return http_result
