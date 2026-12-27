"""多 Agent 开发中途的公共接口变更提案、轻量复核裁决与通知流转。"""

from __future__ import annotations

from collections.abc import Mapping
import json
from typing import Any
from uuid import uuid4

from sqlalchemy import func, insert, select, update
from sqlalchemy.engine import Connection

from database.commands import lock_and_get
from database.uow import UnitOfWork, require_transaction
from modules.agent_runtime.source_context import safe_context_text
from modules.agent_runtime.tables import agent_runs
from modules.collaboration.agent_waits import notify_operation_in_uow
from modules.collaboration.autopilot import enqueue_autopilot
from modules.collaboration.command_support import (
    TaskCommandContext,
    assert_result_read_access,
    command_result,
    lock_task_access,
    persist_result,
    rejected_result,
)
from modules.collaboration.errors import TaskBoundaryError
from modules.collaboration.facts import read_declaration
from modules.collaboration.guards import MAX_REVISION, check_ordinary_progress, read_task, task_resource
from modules.collaboration.proposal_tables import interface_change_notices, interface_change_proposals
from modules.collaboration.records import contract_digest
from modules.collaboration.tables import tasks, work_items
from modules.collaboration.work_dependencies import refresh_work_dependencies
from modules.collaboration.writable_paths import (
    glob_covered_by,
    globs_overlap,
    is_glob_allowed,
    path_matches_any,
    read_writable_policy,
)
from modules.identity.actors import Actor, validate_actor
from modules.identity.authorization import authorize_current
from modules.sandboxes.development_tables import (
    workspace_development_environment_operations as dev_operations,
)
from modules.sync.events import append_event
from modules.workspaces.operations import pending_workspace_operations, read_workspace_operation
from modules.workspaces.tables import current_workspaces as workspaces
from packages.contracts.identity.auth import CommandEnvelope, CommandIntent, request_digest
from packages.contracts.tasks.proposals import (
    InterfaceChangeDecision,
    InterfaceChangeNoticeView,
    InterfaceChangeProposalView,
    InterfaceProposalEvent,
    InterfaceWorkItemEffect,
    ProposeInterfaceChange,
    ResolveInterfaceProposalRequest,
)
from packages.contracts.tasks.results import TaskCommandResult, TaskHttpResult
from packages.contracts.tasks.work_items import WorkItemRequirements

INTERFACE_PROPOSAL_EVENT_SCHEMA = "interface-proposal-r1"
OPEN_PROPOSAL_STATES = ("open", "reviewing")
DECIDED_PROPOSAL_STATES = ("approved", "rejected", "escalated", "superseded")
TERMINAL_PROPOSAL_STATES = frozenset(DECIDED_PROPOSAL_STATES)


def _clean_required_text(value: str, max_length: int) -> str:
    cleaned = safe_context_text(value).strip()
    if not cleaned:
        raise TaskBoundaryError("interface_proposal_text_invalid", status_code=422)
    return cleaned[:max_length]


def _clean_optional_text(value: str, max_length: int) -> str:
    if not value:
        return ""
    return safe_context_text(value).strip()[:max_length]


def _row_to_proposal_view(row: Mapping[str, Any]) -> InterfaceChangeProposalView:
    proposal = row["proposal_json"] if isinstance(row["proposal_json"], Mapping) else {}
    decision_raw = row["decision_json"]
    decision = InterfaceChangeDecision.model_validate(decision_raw) if decision_raw is not None else None
    return InterfaceChangeProposalView(
        proposal_id=row["proposal_id"],
        task_id=row["task_id"],
        declaration_id=row["declaration_id"],
        proposer_work_item_id=row["proposer_work_item_id"],
        proposer_session_id=row["proposer_session_id"],
        proposer_run_id=row["proposer_run_id"],
        proposer_key=row["proposer_key"],
        proposal_key=row["idempotency_key"],
        base_plan_revision=row["base_plan_revision"],
        base_contract_revision=row["base_contract_revision"],
        control_revision=row["control_revision"],
        input_validity_revision=row["input_validity_revision"],
        title=proposal["title"],
        rationale=proposal["rationale"],
        proposed_contract_delta=proposal["proposed_contract_delta"],
        requested_writable_globs=tuple(proposal.get("requested_writable_globs", ())),
        requested_path_transfers=tuple(proposal.get("requested_path_transfers", ())),
        affected_keys=tuple(proposal.get("affected_keys", ())),
        breaking_change=bool(proposal.get("breaking_change", False)),
        state=row["state"],
        coordinator_run_id=row["coordinator_run_id"],
        decision=decision,
        applied_command_id=row["applied_command_id"],
        decided_at=row["decided_at"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def _row_to_notice_view(row: Mapping[str, Any]) -> InterfaceChangeNoticeView:
    summary = row["summary_json"] if isinstance(row["summary_json"], Mapping) else {}
    return InterfaceChangeNoticeView(
        notice_id=row["notice_id"],
        proposal_id=row["proposal_id"],
        task_id=row["task_id"],
        recipient_work_item_id=row["recipient_work_item_id"],
        recipient_key=row["recipient_key"],
        effect=row["effect"],
        guidance=str(summary.get("guidance") or ""),
        summary=str(summary.get("summary") or ""),
        next_action=str(summary.get("next_action") or ""),
        contract_revision=int(summary.get("contract_revision") or 1),
        writable_globs_changed=bool(summary.get("writable_globs_changed", False)),
        state=row["state"],
        delivered_run_id=row["delivered_run_id"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def _load_active_plan_items(
    connection: Connection,
    task: Mapping[str, Any],
    *,
    for_update: bool = False,
) -> tuple[tuple[Mapping[str, Any], WorkItemRequirements] | None, dict[str, tuple[Mapping[str, Any], WorkItemRequirements]]]:
    stmt = (
        select(work_items)
        .where(
            work_items.c.task_id == task["task_id"],
            work_items.c.declaration_id == task["declaration_id"],
            work_items.c.state != "cancelled",
        )
        .order_by(work_items.c.work_item_id)
    )
    if for_update:
        stmt = stmt.with_for_update()
    rows = connection.execute(stmt).mappings().all()
    integration_entry = None
    active_devs: dict[str, tuple[Mapping[str, Any], WorkItemRequirements]] = {}
    for row in rows:
        req = WorkItemRequirements.model_validate(row["run_requirements_json"])
        assignment = req.assignment
        if assignment is None or assignment.transferred_to is not None:
            continue
        if assignment.key == "integration":
            integration_entry = (row, req)
        else:
            active_devs[assignment.key] = (row, req)
    return integration_entry, active_devs


def _has_pending_workspace_ops(connection: Connection, task_id: str, work_item_id: str) -> bool:
    workspace_id = connection.scalar(
        select(workspaces.c.workspace_id).where(
            workspaces.c.task_id == task_id,
            workspaces.c.work_item_id == work_item_id,
        )
    )
    for operation in pending_workspace_operations(connection, task_id):
        intent, _ = read_workspace_operation(connection, operation.operation_ref.object_id)
        if intent.result.binding.work_item_id == work_item_id:
            return True
        if workspace_id is not None and intent.result.workspace_id == workspace_id:
            return True
    if workspace_id is not None:
        if connection.scalar(
            select(dev_operations.c.operation_id)
            .where(
                dev_operations.c.workspace_id == workspace_id,
                dev_operations.c.operation_state.in_(("pending", "unknown")),
            )
            .limit(1)
        ) is not None:
            return True
    return False


def _merge_glob(existing: list[str], pattern: str) -> list[str]:
    if glob_covered_by(pattern, existing):
        return existing
    kept = [item for item in existing if not glob_covered_by(item, (pattern,))]
    kept.append(pattern)
    return kept


def _clean_decision(decision: InterfaceChangeDecision) -> InterfaceChangeDecision:
    cleaned_effects = tuple(
        InterfaceWorkItemEffect(
            key=item.key,
            effect=item.effect,
            guidance=_clean_optional_text(item.guidance, 1024),
        )
        for item in decision.work_item_effects
    )
    cleaned_contract = (
        _clean_required_text(decision.updated_contract, 8192)
        if decision.updated_contract is not None
        else None
    )
    cleaned = InterfaceChangeDecision(
        proposal_id=decision.proposal_id,
        outcome=decision.outcome,
        updated_contract=cleaned_contract,
        path_grants=decision.path_grants,
        path_transfers=decision.path_transfers,
        work_item_effects=cleaned_effects,
        summary=_clean_required_text(decision.summary, 1024),
        next_action=_clean_required_text(decision.next_action, 512),
    )
    if len(cleaned.model_dump_json().encode("utf-8")) > 32768:
        raise TaskBoundaryError("interface_proposal_decision_too_large", status_code=422)
    return cleaned


def _resolve_event_command_id(
    connection: Connection,
    proposal_row: Mapping[str, Any],
    *,
    coordinator_run_id: str | None,
    applied_command_id: str | None,
) -> str:
    if applied_command_id:
        return applied_command_id
    for run_id in (coordinator_run_id, proposal_row["coordinator_run_id"], proposal_row["proposer_run_id"]):
        if not run_id:
            continue
        cmd_id = connection.scalar(
            select(agent_runs.c.source_command_id).where(agent_runs.c.run_id == run_id)
        )
        if cmd_id:
            return cmd_id
    raise TaskBoundaryError("interface_proposal_command_not_found")


def submit_interface_proposal_in_uow(
    uow: UnitOfWork,
    client,
    actor: Actor,
    task: Mapping[str, Any],
    work_item: Mapping[str, Any],
    session: Mapping[str, Any],
    run: Mapping[str, Any],
    request: ProposeInterfaceChange,
) -> dict[str, Any]:
    """在已持有任务锁的事务内提交一条结构化接口变更提案，并排队触发 Coordinator 复核。"""
    _ = actor
    connection = uow.connection
    require_transaction(connection)

    if (
        task["state"] in {"completed", "cancelled"}
        or task["cancel_requested_at"] is not None
        or task["ordinary_progress_closed"]
    ):
        raise TaskBoundaryError("task_progress_closed")
    if task["state"] == "paused":
        raise TaskBoundaryError("task_paused")
    if task["state"] != "active" or task["input_status"] != "valid":
        raise TaskBoundaryError("task_not_active")

    proposer_req = WorkItemRequirements.model_validate(work_item["run_requirements_json"])
    proposer_assignment = proposer_req.assignment
    if (
        proposer_assignment is None
        or proposer_assignment.key == "integration"
        or proposer_assignment.transferred_to is not None
    ):
        raise TaskBoundaryError("interface_proposal_requires_multi_dev")
    if (
        work_item["task_id"] != task["task_id"]
        or work_item["declaration_id"] != task["declaration_id"]
        or work_item["state"] not in {"ready", "running", "submitted"}
        or work_item["owner_session_id"] != session["session_id"]
    ):
        raise TaskBoundaryError("interface_proposal_proposer_invalid")

    integration_entry, active_devs = _load_active_plan_items(connection, task)
    if integration_entry is None or proposer_assignment.key not in active_devs:
        raise TaskBoundaryError("interface_proposal_requires_multi_dev")

    declaration = read_declaration(connection, task)
    project_globs, protected_globs = read_writable_policy(connection, task["project_id"], declaration)
    if not project_globs:
        raise TaskBoundaryError("deployment_analysis_read_only", status_code=403)

    for pattern in request.requested_writable_globs:
        if not is_glob_allowed(pattern, project_globs, protected_globs):
            raise TaskBoundaryError(
                "interface_proposal_path_not_allowed",
                status_code=422,
                details={"invalid_glob": pattern, "project_globs": list(project_globs)},
            )
    for transfer in request.requested_path_transfers:
        if transfer.from_key not in active_devs or transfer.to_key not in active_devs:
            raise TaskBoundaryError(
                "interface_proposal_transfer_invalid",
                status_code=422,
                details={
                    "from_key": transfer.from_key,
                    "to_key": transfer.to_key,
                    "valid_keys": sorted(active_devs),
                },
            )
        if not is_glob_allowed(transfer.pattern, project_globs, protected_globs):
            raise TaskBoundaryError(
                "interface_proposal_path_not_allowed",
                status_code=422,
                details={"invalid_glob": transfer.pattern, "project_globs": list(project_globs)},
            )
    invalid_affected = [key for key in request.affected_keys if key not in active_devs]
    if invalid_affected:
        raise TaskBoundaryError(
            "interface_proposal_affected_key_invalid",
            status_code=422,
            details={"invalid_keys": invalid_affected, "valid_keys": sorted(active_devs)},
        )

    digest = contract_digest(request)
    p = interface_change_proposals.c
    existing = connection.execute(
        select(interface_change_proposals).where(
            p.task_id == task["task_id"],
            p.proposer_work_item_id == work_item["work_item_id"],
            p.idempotency_key == request.proposal_key,
        )
    ).mappings().one_or_none()
    if existing is not None:
        if existing["proposal_json"].get("request_digest") != digest:
            raise TaskBoundaryError(
                "interface_proposal_conflict",
                status_code=409,
                details={"proposal_id": existing["proposal_id"], "proposal_key": request.proposal_key},
            )
        return _row_to_proposal_view(existing).model_dump(mode="json")

    proposal_payload = {
        "request_digest": digest,
        "title": _clean_required_text(request.title, 160),
        "rationale": _clean_required_text(request.rationale, 2048),
        "proposed_contract_delta": _clean_required_text(request.proposed_contract_delta, 4096),
        "requested_writable_globs": list(request.requested_writable_globs),
        "requested_path_transfers": [item.model_dump(mode="json") for item in request.requested_path_transfers],
        "affected_keys": list(dict.fromkeys(request.affected_keys)),
        "breaking_change": request.breaking_change,
    }
    if len(json.dumps(proposal_payload, ensure_ascii=False).encode("utf-8")) > 32768:
        raise TaskBoundaryError("interface_proposal_too_large", status_code=422)

    integration_assignment = integration_entry[1].assignment
    proposal_id = "prop-" + uuid4().hex[:24]
    inserted = connection.execute(
        insert(interface_change_proposals)
        .values(
            proposal_id=proposal_id,
            task_id=task["task_id"],
            declaration_id=task["declaration_id"],
            proposer_work_item_id=work_item["work_item_id"],
            proposer_session_id=session["session_id"],
            proposer_run_id=run["run_id"],
            proposer_key=proposer_assignment.key,
            idempotency_key=request.proposal_key,
            base_plan_revision=integration_assignment.plan_revision,
            base_contract_revision=integration_assignment.contract_revision,
            control_revision=task["control_revision"],
            input_validity_revision=task["input_validity_revision"],
            proposal_json=proposal_payload,
            state="open",
        )
        .returning(*interface_change_proposals.c)
    ).mappings().one()

    append_event(
        connection,
        command_id=run["source_command_id"],
        project_id=task["project_id"],
        aggregate_kind="task",
        aggregate_id=task["task_id"],
        aggregate_version=task["version"],
        event_type="task.interface_proposal_submitted",
        schema_version=INTERFACE_PROPOSAL_EVENT_SCHEMA,
        payload=InterfaceProposalEvent(
            proposal_id=proposal_id,
            task_id=task["task_id"],
            proposer_work_item_id=work_item["work_item_id"],
            proposer_key=proposer_assignment.key,
            state="open",
            base_contract_revision=integration_assignment.contract_revision,
            affected_keys=tuple(proposal_payload["affected_keys"]),
            summary=proposal_payload["title"],
        ),
        correlation_id=proposal_id,
    )

    if client is not None:
        enqueue_autopilot(
            uow,
            client,
            "task.review_interface_proposal",
            task["task_id"],
            run["source_command_id"],
            f"review-interface-proposal-{proposal_id}",
            trigger_kind="interface_proposal_submitted",
            related_object_kind="interface_proposal",
            related_object_id=proposal_id,
        )

    return _row_to_proposal_view(inserted).model_dump(mode="json")


def list_interface_proposals(
    connection: Connection,
    task_id: str,
    *,
    state: str = "all",
    limit: int = 16,
) -> tuple[InterfaceChangeProposalView, ...]:
    p = interface_change_proposals.c
    stmt = select(interface_change_proposals).where(p.task_id == task_id)
    if state == "open":
        stmt = stmt.where(p.state.in_(OPEN_PROPOSAL_STATES))
    elif state == "decided":
        stmt = stmt.where(p.state.in_(DECIDED_PROPOSAL_STATES))
    elif state != "all":
        raise TaskBoundaryError("interface_proposal_state_invalid", status_code=422)
    rows = (
        connection.execute(stmt.order_by(p.created_at.desc(), p.proposal_id.desc()).limit(limit))
        .mappings()
        .all()
    )
    return tuple(_row_to_proposal_view(row) for row in rows)


def list_interface_proposals_in_uow(
    uow: UnitOfWork,
    task_id: str,
    *,
    state: str = "all",
    limit: int = 16,
) -> tuple[InterfaceChangeProposalView, ...]:
    return list_interface_proposals(uow.connection, task_id, state=state, limit=limit)


def read_interface_proposal(
    connection: Connection,
    task_id: str,
    proposal_id: str,
) -> InterfaceChangeProposalView | None:
    p = interface_change_proposals.c
    row = connection.execute(
        select(interface_change_proposals).where(p.task_id == task_id, p.proposal_id == proposal_id)
    ).mappings().one_or_none()
    return _row_to_proposal_view(row) if row is not None else None


def read_interface_proposal_in_uow(
    uow: UnitOfWork,
    task_id: str,
    proposal_id: str,
) -> InterfaceChangeProposalView | None:
    return read_interface_proposal(uow.connection, task_id, proposal_id)


def pending_notices_for_work_item(
    connection: Connection,
    task_id: str,
    work_item_id: str,
) -> tuple[InterfaceChangeNoticeView, ...]:
    n = interface_change_notices.c
    rows = (
        connection.execute(
            select(interface_change_notices)
            .where(
                n.task_id == task_id,
                n.recipient_work_item_id == work_item_id,
                n.state == "pending",
            )
            .order_by(n.created_at.asc(), n.notice_id.asc())
        )
        .mappings()
        .all()
    )
    return tuple(_row_to_notice_view(row) for row in rows)


def pending_notices_for_work_item_in_uow(
    uow: UnitOfWork,
    task_id: str,
    work_item_id: str,
) -> tuple[InterfaceChangeNoticeView, ...]:
    return pending_notices_for_work_item(uow.connection, task_id, work_item_id)


def acknowledge_notices_in_uow(
    uow: UnitOfWork,
    task_id: str,
    work_item_id: str,
    run_id: str,
    *,
    notice_ids: Sequence[str] | None = None,
) -> int:
    require_transaction(uow.connection)
    n = interface_change_notices.c
    conditions = [
        n.task_id == task_id,
        n.recipient_work_item_id == work_item_id,
        n.state.in_(("pending", "delivered")),
    ]
    if notice_ids is not None:
        ids = tuple(notice_ids)
        if not ids:
            return 0
        conditions.append(n.notice_id.in_(ids))
    result = uow.connection.execute(
        update(interface_change_notices)
        .where(*conditions)
        .values(
            state="acknowledged",
            delivered_run_id=run_id,
            updated_at=func.clock_timestamp(),
        )
    )
    return int(result.rowcount or 0)


def _escalate_proposal_in_uow(
    uow: UnitOfWork,
    client,
    task: Mapping[str, Any],
    proposal_row: Mapping[str, Any],
    decision: InterfaceChangeDecision,
    *,
    event_command_id: str,
    coordinator_run_id: str | None,
    applied_command_id: str | None,
    escalation_reason: str | None = None,
    conflicting_paths: list[str] | None = None,
    engineering_registration=None,
    preview_installation=None,
) -> dict[str, Any]:
    connection = uow.connection
    now = connection.scalar(select(func.clock_timestamp()))
    connection.execute(
        update(interface_change_proposals)
        .where(interface_change_proposals.c.proposal_id == proposal_row["proposal_id"])
        .values(
            state="escalated",
            coordinator_run_id=coordinator_run_id or proposal_row["coordinator_run_id"],
            decision_json=decision.model_dump(mode="json"),
            applied_command_id=applied_command_id,
            decided_at=now,
            updated_at=now,
        )
    )
    append_event(
        connection,
        command_id=event_command_id,
        project_id=task["project_id"],
        aggregate_kind="task",
        aggregate_id=task["task_id"],
        aggregate_version=task["version"],
        event_type="task.interface_proposal_escalated",
        schema_version=INTERFACE_PROPOSAL_EVENT_SCHEMA,
        payload=InterfaceProposalEvent(
            proposal_id=proposal_row["proposal_id"],
            task_id=task["task_id"],
            proposer_work_item_id=proposal_row["proposer_work_item_id"],
            proposer_key=proposal_row["proposer_key"],
            state="escalated",
            base_contract_revision=proposal_row["base_contract_revision"],
            outcome="human_decision_required",
            summary=decision.summary,
            escalation_reason=escalation_reason,
        ),
        correlation_id=proposal_row["proposal_id"],
    )
    if client is not None and task["state"] == "active":
        notify_operation_in_uow(
            uow,
            client,
            proposal_row["proposal_id"],
            engineering_registration=engineering_registration,
            preview_installation=preview_installation,
        )
    result: dict[str, Any] = {
        "proposal_id": proposal_row["proposal_id"],
        "state": "escalated",
        "affected_work_item_ids": [],
        "escalated": True,
    }
    if escalation_reason is not None:
        result["escalation_reason"] = escalation_reason
    if conflicting_paths:
        result["conflicting_paths"] = conflicting_paths
    return result


def apply_interface_proposal_decision_in_uow(
    uow: UnitOfWork,
    client,
    actor: Actor,
    task: Mapping[str, Any],
    decision: InterfaceChangeDecision,
    *,
    coordinator_run_id: str | None = None,
    applied_command_id: str | None = None,
    allow_human_override: bool = False,
    engineering_registration=None,
    preview_installation=None,
) -> dict[str, Any]:
    """在已持有任务锁的事务内落地接口变更提案裁决，增量更新共享契约与受影响工作项。"""
    connection = uow.connection
    require_transaction(connection)

    p = interface_change_proposals.c
    proposal_row = connection.execute(
        select(interface_change_proposals)
        .where(p.task_id == task["task_id"], p.proposal_id == decision.proposal_id)
        .with_for_update()
    ).mappings().one_or_none()
    if proposal_row is None:
        raise TaskBoundaryError(
            "interface_proposal_not_found",
            status_code=404,
            details={"proposal_id": decision.proposal_id},
        )
    allowed_states = {"open", "reviewing", "escalated"} if allow_human_override else {"open", "reviewing"}
    if proposal_row["state"] not in allowed_states:
        raise TaskBoundaryError(
            "interface_proposal_already_decided",
            status_code=409,
            details={"proposal_id": decision.proposal_id, "state": proposal_row["state"]},
        )

    clean_decision = _clean_decision(decision)
    event_command_id = _resolve_event_command_id(
        connection,
        proposal_row,
        coordinator_run_id=coordinator_run_id,
        applied_command_id=applied_command_id,
    )

    if clean_decision.outcome == "rejected":
        now = connection.scalar(select(func.clock_timestamp()))
        connection.execute(
            update(interface_change_proposals)
            .where(p.proposal_id == proposal_row["proposal_id"])
            .values(
                state="rejected",
                coordinator_run_id=coordinator_run_id or proposal_row["coordinator_run_id"],
                decision_json=clean_decision.model_dump(mode="json"),
                applied_command_id=applied_command_id,
                decided_at=now,
                updated_at=now,
            )
        )
        append_event(
            connection,
            command_id=event_command_id,
            project_id=task["project_id"],
            aggregate_kind="task",
            aggregate_id=task["task_id"],
            aggregate_version=task["version"],
            event_type="task.interface_proposal_rejected",
            schema_version=INTERFACE_PROPOSAL_EVENT_SCHEMA,
            payload=InterfaceProposalEvent(
                proposal_id=proposal_row["proposal_id"],
                task_id=task["task_id"],
                proposer_work_item_id=proposal_row["proposer_work_item_id"],
                proposer_key=proposal_row["proposer_key"],
                state="rejected",
                base_contract_revision=proposal_row["base_contract_revision"],
                outcome="rejected",
                summary=clean_decision.summary,
            ),
            correlation_id=proposal_row["proposal_id"],
        )
        if client is not None and task["state"] == "active":
            notify_operation_in_uow(
                uow,
                client,
                proposal_row["proposal_id"],
                engineering_registration=engineering_registration,
                preview_installation=preview_installation,
            )
        return {
            "proposal_id": proposal_row["proposal_id"],
            "state": "rejected",
            "affected_work_item_ids": [],
            "escalated": False,
        }

    if clean_decision.outcome == "human_decision_required":
        return _escalate_proposal_in_uow(
            uow,
            client,
            task,
            proposal_row,
            clean_decision,
            event_command_id=event_command_id,
            coordinator_run_id=coordinator_run_id,
            applied_command_id=applied_command_id,
            engineering_registration=engineering_registration,
            preview_installation=preview_installation,
        )

    integration_entry, active_devs = _load_active_plan_items(connection, task, for_update=True)
    if integration_entry is None or not active_devs:
        raise TaskBoundaryError("interface_proposal_requires_multi_dev")
    integration_row, integration_req = integration_entry
    integration_assignment = integration_req.assignment

    declaration = read_declaration(connection, task)
    project_globs, protected_globs = read_writable_policy(connection, task["project_id"], declaration)
    if not project_globs:
        raise TaskBoundaryError("deployment_analysis_read_only", status_code=403)

    globs_by_key: dict[str, list[str]] = {
        key: list(req.assignment.writable_globs) for key, (_, req) in active_devs.items()
    }

    written_conflicts: list[str] = []
    for transfer in clean_decision.path_transfers:
        if transfer.from_key not in active_devs or transfer.to_key not in active_devs:
            raise TaskBoundaryError(
                "interface_proposal_transfer_invalid",
                status_code=422,
                details={
                    "from_key": transfer.from_key,
                    "to_key": transfer.to_key,
                    "valid_keys": sorted(active_devs),
                },
            )
        if not is_glob_allowed(transfer.pattern, project_globs, protected_globs):
            raise TaskBoundaryError(
                "interface_proposal_path_not_allowed",
                status_code=422,
                details={"invalid_glob": transfer.pattern, "project_globs": list(project_globs)},
            )
        if not is_glob_allowed(transfer.pattern, tuple(globs_by_key[transfer.from_key]), protected_globs):
            raise TaskBoundaryError(
                "interface_proposal_path_not_owned",
                status_code=422,
                details={"from_key": transfer.from_key, "pattern": transfer.pattern},
            )
        if not allow_human_override:
            from_item_id = active_devs[transfer.from_key][0]["work_item_id"]
            from_workspace_id = connection.scalar(
                select(workspaces.c.workspace_id).where(
                    workspaces.c.task_id == task["task_id"],
                    workspaces.c.work_item_id == from_item_id,
                )
            )
            if from_workspace_id is not None:
                from modules.collaboration.work_plan import written_paths

                matched = [
                    path
                    for path in written_paths(connection, from_workspace_id)
                    if path_matches_any(path, (transfer.pattern,))
                ]
                for path in matched:
                    written_conflicts.append(f"{transfer.from_key}:{path}")
        globs_by_key[transfer.from_key] = [
            item for item in globs_by_key[transfer.from_key] if not glob_covered_by(item, (transfer.pattern,))
        ]
        globs_by_key[transfer.to_key] = _merge_glob(globs_by_key[transfer.to_key], transfer.pattern)

    if written_conflicts and not allow_human_override:
        conflict_text = "、".join(written_conflicts[:8])
        escalated_decision = InterfaceChangeDecision(
            proposal_id=clean_decision.proposal_id,
            outcome="human_decision_required",
            updated_contract=clean_decision.updated_contract,
            path_grants=clean_decision.path_grants,
            path_transfers=clean_decision.path_transfers,
            work_item_effects=clean_decision.work_item_effects,
            summary=_clean_required_text(
                f"路径转移涉及原开发者已修改的文件（{conflict_text}），不能自动移交，请人工拍板。",
                1024,
            ),
            next_action="核对冲突文件改动，由人工确认是否强行移交路径、改由原开发者修改或驳回提案。",
        )
        return _escalate_proposal_in_uow(
            uow,
            client,
            task,
            proposal_row,
            escalated_decision,
            event_command_id=event_command_id,
            coordinator_run_id=coordinator_run_id,
            applied_command_id=applied_command_id,
            escalation_reason="interface_proposal_written_path_conflict",
            conflicting_paths=written_conflicts,
            engineering_registration=engineering_registration,
            preview_installation=preview_installation,
        )

    for grant in clean_decision.path_grants:
        if grant.work_item_key not in active_devs:
            raise TaskBoundaryError(
                "interface_proposal_grant_invalid",
                status_code=422,
                details={"work_item_key": grant.work_item_key, "valid_keys": sorted(active_devs)},
            )
        for pattern in grant.globs:
            if not is_glob_allowed(pattern, project_globs, protected_globs):
                raise TaskBoundaryError(
                    "interface_proposal_path_not_allowed",
                    status_code=422,
                    details={"invalid_glob": pattern, "project_globs": list(project_globs)},
                )
            globs_by_key[grant.work_item_key] = _merge_glob(globs_by_key[grant.work_item_key], pattern)

    assigned_pairs: list[tuple[str, str]] = []
    for key, globs in globs_by_key.items():
        if not globs:
            raise TaskBoundaryError(
                "interface_proposal_empty_writable_globs",
                status_code=422,
                details={"work_item_key": key},
            )
        if len(globs) > 128:
            raise TaskBoundaryError("work_plan_too_large", status_code=422)
        for pattern in globs:
            for owner_key, owner_pattern in assigned_pairs:
                if owner_key != key and globs_overlap(pattern, owner_pattern):
                    raise TaskBoundaryError(
                        "interface_proposal_path_overlap",
                        status_code=422,
                        details={"keys": [owner_key, key], "patterns": [owner_pattern, pattern]},
                    )
            assigned_pairs.append((key, pattern))

    effect_by_key: dict[str, InterfaceWorkItemEffect] = {}
    for eff in clean_decision.work_item_effects:
        if eff.key not in active_devs:
            raise TaskBoundaryError(
                "interface_proposal_effect_key_invalid",
                status_code=422,
                details={"work_item_key": eff.key, "valid_keys": sorted(active_devs)},
            )
        effect_by_key[eff.key] = eff

    if task["version"] >= MAX_REVISION:
        raise TaskBoundaryError("revision_exhausted")
    updated_task = connection.execute(
        update(tasks)
        .where(
            tasks.c.task_id == task["task_id"],
            tasks.c.version == task["version"],
            tasks.c.control_revision == task["control_revision"],
            tasks.c.input_validity_revision == task["input_validity_revision"],
        )
        .values(version=task["version"] + 1)
        .returning(*tasks.c)
    ).mappings().one_or_none()
    if updated_task is None:
        raise TaskBoundaryError("resource_revision_conflict")

    new_task_version = updated_task["version"]
    new_contract_revision = integration_assignment.contract_revision + 1
    if new_contract_revision > MAX_REVISION:
        raise TaskBoundaryError("revision_exhausted")

    common_updates: dict[str, Any] = {
        "contract": clean_decision.updated_contract,
        "contract_revision": new_contract_revision,
        "plan_revision": new_task_version,
    }
    if applied_command_id is not None:
        common_updates["command_id"] = applied_command_id
        common_updates["confirmed_by"] = actor.principal.subject_id

    affected_work_item_ids: list[str] = []
    affected_keys: list[str] = []
    notice_rows: list[dict[str, Any]] = []
    any_candidate_cleared = False

    for key, (row, req) in active_devs.items():
        old_globs = req.assignment.writable_globs
        new_globs = tuple(globs_by_key[key])
        globs_changed = new_globs != old_globs
        explicit_effect = effect_by_key.get(key)
        if explicit_effect is not None:
            effect = explicit_effect.effect
            guidance = explicit_effect.guidance
        elif globs_changed:
            effect = "modify"
            guidance = clean_decision.next_action
        else:
            effect = "unchanged"
            guidance = ""

        is_affected = globs_changed or effect in {"modify", "recheck"}
        new_assignment = req.assignment.model_copy(
            update={**common_updates, "writable_globs": new_globs}
        )
        req_updates: dict[str, Any] = {"assignment": new_assignment}
        col_values: dict[str, Any] = {}

        if is_affected:
            affected_work_item_ids.append(row["work_item_id"])
            affected_keys.append(key)
            if req.submitted_candidate_id is not None:
                any_candidate_cleared = True
            req_updates["submitted_candidate_id"] = None
            if row["state"] == "submitted":
                col_values["state"] = "ready"
            elif row["state"] == "accepted":
                col_values["state"] = "ready"
                col_values["accepted_input_set_key"] = None
                col_values["acceptance_evidence_key"] = None
            if not _has_pending_workspace_ops(connection, task["task_id"], row["work_item_id"]):
                if row["revision"] >= MAX_REVISION:
                    raise TaskBoundaryError("revision_exhausted")
                col_values["revision"] = row["revision"] + 1

        new_req = req.model_copy(update=req_updates)
        req_payload = new_req.model_dump(mode="json")
        if len(json.dumps(req_payload, ensure_ascii=False).encode("utf-8")) > 32768:
            raise TaskBoundaryError("work_plan_too_large", status_code=422)
        col_values["run_requirements_json"] = req_payload
        connection.execute(
            update(work_items)
            .where(work_items.c.work_item_id == row["work_item_id"])
            .values(**col_values)
        )

        if is_affected or (explicit_effect is not None and guidance):
            notice_summary = {
                "guidance": guidance,
                "summary": clean_decision.summary,
                "next_action": clean_decision.next_action,
                "contract_revision": new_contract_revision,
                "writable_globs_changed": globs_changed,
            }
            if len(json.dumps(notice_summary, ensure_ascii=False).encode("utf-8")) > 8192:
                notice_summary["guidance"] = guidance[:512]
                notice_summary["summary"] = clean_decision.summary[:512]
                notice_summary["next_action"] = clean_decision.next_action[:256]
            notice_rows.append(
                {
                    "notice_id": "notice-" + uuid4().hex[:24],
                    "proposal_id": proposal_row["proposal_id"],
                    "task_id": task["task_id"],
                    "recipient_work_item_id": row["work_item_id"],
                    "recipient_key": key,
                    "effect": effect,
                    "summary_json": notice_summary,
                    "state": "pending",
                }
            )

    new_integration_assignment = integration_assignment.model_copy(update=common_updates)
    integration_req_updates: dict[str, Any] = {"assignment": new_integration_assignment}
    integration_values: dict[str, Any] = {}
    if any_candidate_cleared:
        integration_req_updates["submitted_candidate_id"] = None
        if not _has_pending_workspace_ops(connection, task["task_id"], integration_row["work_item_id"]):
            if integration_row["revision"] >= MAX_REVISION:
                raise TaskBoundaryError("revision_exhausted")
            integration_values["revision"] = integration_row["revision"] + 1
    new_integration_req = integration_req.model_copy(update=integration_req_updates)
    integration_payload = new_integration_req.model_dump(mode="json")
    if len(json.dumps(integration_payload, ensure_ascii=False).encode("utf-8")) > 32768:
        raise TaskBoundaryError("work_plan_too_large", status_code=422)
    integration_values["run_requirements_json"] = integration_payload
    connection.execute(
        update(work_items)
        .where(work_items.c.work_item_id == integration_row["work_item_id"])
        .values(**integration_values)
    )

    if affected_work_item_ids:
        refresh_work_dependencies(connection, task["task_id"])

    if notice_rows:
        connection.execute(insert(interface_change_notices), notice_rows)

    now = connection.scalar(select(func.clock_timestamp()))
    connection.execute(
        update(interface_change_proposals)
        .where(p.proposal_id == proposal_row["proposal_id"])
        .values(
            state="approved",
            coordinator_run_id=coordinator_run_id or proposal_row["coordinator_run_id"],
            decision_json=clean_decision.model_dump(mode="json"),
            applied_command_id=applied_command_id,
            decided_at=now,
            updated_at=now,
        )
    )

    append_event(
        connection,
        command_id=event_command_id,
        project_id=updated_task["project_id"],
        aggregate_kind="task",
        aggregate_id=updated_task["task_id"],
        aggregate_version=new_task_version,
        event_type="task.interface_proposal_approved",
        schema_version=INTERFACE_PROPOSAL_EVENT_SCHEMA,
        payload=InterfaceProposalEvent(
            proposal_id=proposal_row["proposal_id"],
            task_id=updated_task["task_id"],
            proposer_work_item_id=proposal_row["proposer_work_item_id"],
            proposer_key=proposal_row["proposer_key"],
            state="approved",
            base_contract_revision=proposal_row["base_contract_revision"],
            new_contract_revision=new_contract_revision,
            outcome="approved",
            affected_keys=tuple(affected_keys),
            summary=clean_decision.summary,
        ),
        correlation_id=proposal_row["proposal_id"],
    )

    if client is not None and updated_task["state"] == "active":
        notify_operation_in_uow(
            uow,
            client,
            proposal_row["proposal_id"],
            engineering_registration=engineering_registration,
            preview_installation=preview_installation,
        )

    return {
        "proposal_id": proposal_row["proposal_id"],
        "state": "approved",
        "task_version": new_task_version,
        "contract_revision": new_contract_revision,
        "affected_work_item_ids": affected_work_item_ids,
        "escalated": False,
    }


def resolve_interface_proposal_in_uow(
    uow: UnitOfWork,
    client,
    actor: Actor,
    task_id: str,
    proposal_id: str,
    request: ResolveInterfaceProposalRequest,
    *,
    idempotency_key: str,
) -> TaskHttpResult:
    """人工处理已升级或待复核的接口变更提案，同事务记命令、校验权限与乐观锁。"""
    validate_actor(actor)
    task, authorization = lock_task_access(uow, actor, task_id, "task.command")
    resource = task_resource(task)
    authorize_current(uow, actor, resource, "workspace.write")
    if actor.principal.kind != "human":
        raise TaskBoundaryError("interface_proposal_human_required", status_code=403)

    intent = CommandIntent(
        request_schema_revision="interface-proposal-resolve-r1",
        caller=actor.principal,
        scope=resource.scope,
        target=resource.target_scope,
        action="task.command",
        expected_resource_revision=request.expected_version,
    )
    envelope = CommandEnvelope(
        **intent.model_dump(),
        command_id=uuid4().hex,
        idempotency_key=idempotency_key,
        request_digest=request_digest(intent, request),
    )
    context = TaskCommandContext(uow, actor, task, authorization, envelope)
    existing = lock_and_get(uow.connection, envelope)
    if existing is not None:
        result = TaskCommandResult.model_validate(existing.result)
        assert_result_read_access(context, result)
        return TaskHttpResult(status_code=existing.status_code, body=result)

    applied: dict[str, Any] | None = None
    try:
        with uow.connection.begin_nested():
            if request.decision.proposal_id != proposal_id:
                raise TaskBoundaryError("interface_proposal_id_mismatch", status_code=422)
            check_ordinary_progress(
                task,
                expected_version=request.expected_version,
                expected_control_revision=request.expected_control_revision,
                expected_input_validity_revision=request.expected_input_validity_revision,
                allowed_states=("active", "paused"),
            )
            applied = apply_interface_proposal_decision_in_uow(
                uow,
                client,
                actor,
                task,
                request.decision,
                applied_command_id=envelope.command_id,
                allow_human_override=True,
            )
            context.task = read_task(uow.connection, task_id, for_update=True)
            result = command_result(
                context,
                "proposal_resolved",
                f"interface_proposal_{applied['state']}",
            )
            status = 200
    except TaskBoundaryError as error:
        context.task = read_task(uow.connection, task_id, for_update=True)
        result, status = rejected_result(context, error)

    http_result = persist_result(context, result, status)
    if (
        status == 200
        and applied is not None
        and applied["state"] == "approved"
        and applied["affected_work_item_ids"]
        and client is not None
        and context.task["state"] == "active"
    ):
        enqueue_autopilot(
            uow,
            client,
            "task.resume_progress",
            task_id,
            envelope.command_id,
            f"resume-after-proposal-{proposal_id}-{envelope.command_id}",
            trigger_kind="interface_proposal_resolved",
            related_object_kind="interface_proposal",
            related_object_id=proposal_id,
        )
    return http_result
