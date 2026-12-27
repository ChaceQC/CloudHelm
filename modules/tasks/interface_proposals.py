"""多 Agent 开发中途的接口变更提案提交、查询、通知确认与人工处理入口。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
import json
from typing import Any
from uuid import uuid4

from sqlalchemy import func, insert, select, update
from sqlalchemy.engine import Connection

from database.commands import lock_and_get
from database.uow import UnitOfWork, require_transaction
from modules.tasks.autopilot import enqueue_autopilot
from modules.tasks.command_support import (
    TaskCommandContext,
    assert_result_read_access,
    command_result,
    lock_task_access,
    persist_result,
    rejected_result,
)
from modules.common.errors import TaskBoundaryError
from modules.common.text_safety import safe_context_text
from modules.tasks.guards import check_ordinary_progress, read_declaration, read_task, task_resource
from modules.tasks.proposal_tables import interface_change_notices, interface_change_proposals
from modules.tasks.records import contract_digest
from modules.tasks.tables import work_items
from modules.tasks.writable_paths import is_glob_allowed, read_writable_policy
from modules.identity.actors import Actor, validate_actor
from modules.identity.authorization import authorize_current
from modules.sync.events import append_event
from packages.contracts.tasks.proposals import (
    InterfaceChangeDecision, InterfaceChangeNoticeView, InterfaceChangeProposalView,
    InterfaceProposalEvent, ProposeInterfaceChange,
)
from packages.contracts.tasks.work_items import WorkItemRequirements

INTERFACE_PROPOSAL_EVENT_SCHEMA = "interface-proposal-r1"
OPEN_PROPOSAL_STATES = ("open", "reviewing")
DECIDED_PROPOSAL_STATES = ("approved", "rejected", "escalated", "superseded")
TERMINAL_PROPOSAL_STATES = frozenset(DECIDED_PROPOSAL_STATES)


def clean_required_text(value: str, max_length: int) -> str:
    cleaned = safe_context_text(value).strip()
    if not cleaned:
        raise TaskBoundaryError("interface_proposal_text_invalid", status_code=422)
    return cleaned[:max_length]


def clean_optional_text(value: str, max_length: int) -> str:
    return safe_context_text(value).strip()[:max_length] if value else ""


def load_active_plan_items(
    connection: Connection, task: Mapping[str, Any], *, for_update: bool = False,
) -> tuple[
    tuple[Mapping[str, Any], WorkItemRequirements] | None,
    dict[str, tuple[Mapping[str, Any], WorkItemRequirements]],
]:
    """加载当前声明下未取消的集成工作项与各活跃开发者工作项。"""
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
    integration_entry = None
    active_devs: dict[str, tuple[Mapping[str, Any], WorkItemRequirements]] = {}
    for row in connection.execute(stmt).mappings().all():
        req = WorkItemRequirements.model_validate(row["run_requirements_json"])
        assignment = req.assignment
        if assignment is None or assignment.transferred_to is not None:
            continue
        if assignment.key == "integration":
            integration_entry = (row, req)
        else:
            active_devs[assignment.key] = (row, req)
    return integration_entry, active_devs


def _row_to_proposal_view(row: Mapping[str, Any]) -> InterfaceChangeProposalView:
    proposal = row["proposal_json"] if isinstance(row["proposal_json"], Mapping) else {}
    decision_raw = row["decision_json"]
    decision = InterfaceChangeDecision.model_validate(decision_raw) if decision_raw is not None else None
    return InterfaceChangeProposalView(
        proposal_id=row["proposal_id"], task_id=row["task_id"], declaration_id=row["declaration_id"],
        proposer_work_item_id=row["proposer_work_item_id"], proposer_session_id=row["proposer_session_id"],
        proposer_run_id=row["proposer_run_id"], proposer_key=row["proposer_key"],
        proposal_key=row["idempotency_key"], base_plan_revision=row["base_plan_revision"],
        base_contract_revision=row["base_contract_revision"], control_revision=row["control_revision"],
        input_validity_revision=row["input_validity_revision"],
        title=proposal["title"], rationale=proposal["rationale"],
        proposed_contract_delta=proposal["proposed_contract_delta"],
        requested_writable_globs=tuple(proposal.get("requested_writable_globs", ())),
        requested_path_transfers=tuple(proposal.get("requested_path_transfers", ())),
        affected_keys=tuple(proposal.get("affected_keys", ())),
        breaking_change=bool(proposal.get("breaking_change", False)),
        state=row["state"], coordinator_run_id=row["coordinator_run_id"], decision=decision,
        applied_command_id=row["applied_command_id"], decided_at=row["decided_at"],
        created_at=row["created_at"], updated_at=row["updated_at"],
    )


def _row_to_notice_view(row: Mapping[str, Any]) -> InterfaceChangeNoticeView:
    summary = row["summary_json"] if isinstance(row["summary_json"], Mapping) else {}
    return InterfaceChangeNoticeView(
        notice_id=row["notice_id"], proposal_id=row["proposal_id"], task_id=row["task_id"],
        recipient_work_item_id=row["recipient_work_item_id"], recipient_key=row["recipient_key"],
        effect=row["effect"], guidance=str(summary.get("guidance") or ""),
        summary=str(summary.get("summary") or ""), next_action=str(summary.get("next_action") or ""),
        contract_revision=int(summary.get("contract_revision") or 1),
        writable_globs_changed=bool(summary.get("writable_globs_changed", False)),
        state=row["state"], delivered_run_id=row["delivered_run_id"],
        created_at=row["created_at"], updated_at=row["updated_at"],
    )


def _validate_proposal_submission(
    connection: Connection, task: Mapping[str, Any], work_item: Mapping[str, Any],
    session: Mapping[str, Any], request: ProposeInterfaceChange,
) -> tuple[Any, Any]:
    if task["state"] in {"completed", "cancelled"} or task["cancel_requested_at"] is not None or task["ordinary_progress_closed"]:
        raise TaskBoundaryError("task_progress_closed")
    if task["state"] == "paused":
        raise TaskBoundaryError("task_paused")
    if task["state"] != "active" or task["input_status"] != "valid":
        raise TaskBoundaryError("task_not_active")

    proposer_assignment = WorkItemRequirements.model_validate(work_item["run_requirements_json"]).assignment
    if proposer_assignment is None or proposer_assignment.key == "integration" or proposer_assignment.transferred_to is not None:
        raise TaskBoundaryError("interface_proposal_requires_multi_dev")
    if (
        work_item["task_id"] != task["task_id"] or work_item["declaration_id"] != task["declaration_id"]
        or work_item["state"] not in {"ready", "running", "submitted"}
        or work_item["owner_session_id"] != session["session_id"]
    ):
        raise TaskBoundaryError("interface_proposal_proposer_invalid")

    integration_entry, active_devs = load_active_plan_items(connection, task)
    if integration_entry is None or proposer_assignment.key not in active_devs:
        raise TaskBoundaryError("interface_proposal_requires_multi_dev")

    project_globs, protected_globs = read_writable_policy(connection, task["project_id"], read_declaration(connection, task))
    if not project_globs:
        raise TaskBoundaryError("deployment_analysis_read_only", status_code=403)

    for pattern in request.requested_writable_globs:
        if not is_glob_allowed(pattern, project_globs, protected_globs):
            raise TaskBoundaryError("interface_proposal_path_not_allowed", status_code=422, details={"invalid_glob": pattern, "project_globs": list(project_globs)})
    for transfer in request.requested_path_transfers:
        if transfer.from_key not in active_devs or transfer.to_key not in active_devs:
            raise TaskBoundaryError(
                "interface_proposal_transfer_invalid", status_code=422,
                details={"from_key": transfer.from_key, "to_key": transfer.to_key, "valid_keys": sorted(active_devs)},
            )
        if not is_glob_allowed(transfer.pattern, project_globs, protected_globs):
            raise TaskBoundaryError("interface_proposal_path_not_allowed", status_code=422, details={"invalid_glob": transfer.pattern, "project_globs": list(project_globs)})
    invalid_affected = [key for key in request.affected_keys if key not in active_devs]
    if invalid_affected:
        raise TaskBoundaryError("interface_proposal_affected_key_invalid", status_code=422, details={"invalid_keys": invalid_affected, "valid_keys": sorted(active_devs)})
    return proposer_assignment, integration_entry[1].assignment


def _insert_proposal_and_enqueue(
    uow: UnitOfWork, client, task: Mapping[str, Any], work_item: Mapping[str, Any],
    session: Mapping[str, Any], run: Mapping[str, Any], proposer_assignment: Any,
    integration_assignment: Any, proposal_key: str, proposal_payload: dict[str, Any],
) -> Mapping[str, Any]:
    connection = uow.connection
    proposal_id = "prop-" + uuid4().hex[:24]
    inserted = connection.execute(
        insert(interface_change_proposals)
        .values(
            proposal_id=proposal_id, task_id=task["task_id"], declaration_id=task["declaration_id"],
            proposer_work_item_id=work_item["work_item_id"], proposer_session_id=session["session_id"],
            proposer_run_id=run["run_id"], proposer_key=proposer_assignment.key, idempotency_key=proposal_key,
            base_plan_revision=integration_assignment.plan_revision,
            base_contract_revision=integration_assignment.contract_revision,
            control_revision=task["control_revision"], input_validity_revision=task["input_validity_revision"],
            proposal_json=proposal_payload, state="open",
        )
        .returning(*interface_change_proposals.c)
    ).mappings().one()
    append_event(
        connection, command_id=run["source_command_id"], project_id=task["project_id"],
        aggregate_kind="task", aggregate_id=task["task_id"], aggregate_version=task["version"],
        event_type="task.interface_proposal_submitted", schema_version=INTERFACE_PROPOSAL_EVENT_SCHEMA,
        payload=InterfaceProposalEvent(
            proposal_id=proposal_id, task_id=task["task_id"],
            proposer_work_item_id=work_item["work_item_id"], proposer_key=proposer_assignment.key,
            state="open", base_contract_revision=integration_assignment.contract_revision,
            affected_keys=tuple(proposal_payload["affected_keys"]), summary=proposal_payload["title"],
        ),
        correlation_id=proposal_id,
    )
    if client is not None:
        enqueue_autopilot(
            uow, client, "task.review_interface_proposal", task["task_id"], run["source_command_id"],
            f"review-interface-proposal-{proposal_id}", trigger_kind="interface_proposal_submitted",
            related_object_kind="interface_proposal", related_object_id=proposal_id,
        )
    return inserted


def submit_interface_proposal_in_uow(
    uow: UnitOfWork, client, actor: Actor, task: Mapping[str, Any], work_item: Mapping[str, Any],
    session: Mapping[str, Any], run: Mapping[str, Any], request: ProposeInterfaceChange,
) -> dict[str, Any]:
    """在已持有任务锁的事务内提交结构化接口变更提案，并排队触发协调 Agent 复核。"""
    _ = actor
    connection = uow.connection
    require_transaction(connection)
    proposer_assignment, integration_assignment = _validate_proposal_submission(connection, task, work_item, session, request)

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
                "interface_proposal_conflict", status_code=409,
                details={"proposal_id": existing["proposal_id"], "proposal_key": request.proposal_key},
            )
        return _row_to_proposal_view(existing).model_dump(mode="json")

    proposal_payload = {
        "request_digest": digest,
        "title": clean_required_text(request.title, 160),
        "rationale": clean_required_text(request.rationale, 2048),
        "proposed_contract_delta": clean_required_text(request.proposed_contract_delta, 4096),
        "requested_writable_globs": list(request.requested_writable_globs),
        "requested_path_transfers": [item.model_dump(mode="json") for item in request.requested_path_transfers],
        "affected_keys": list(dict.fromkeys(request.affected_keys)),
        "breaking_change": request.breaking_change,
    }
    if len(json.dumps(proposal_payload, ensure_ascii=False).encode("utf-8")) > 32768:
        raise TaskBoundaryError("interface_proposal_too_large", status_code=422)

    inserted = _insert_proposal_and_enqueue(
        uow, client, task, work_item, session, run, proposer_assignment,
        integration_assignment, request.proposal_key, proposal_payload,
    )
    return _row_to_proposal_view(inserted).model_dump(mode="json")


def list_interface_proposals(
    connection: Connection, task_id: str, *, state: str = "all", limit: int = 16,
) -> tuple[InterfaceChangeProposalView, ...]:
    p = interface_change_proposals.c
    stmt = select(interface_change_proposals).where(p.task_id == task_id)
    if state == "open":
        stmt = stmt.where(p.state.in_(OPEN_PROPOSAL_STATES))
    elif state == "decided":
        stmt = stmt.where(p.state.in_(DECIDED_PROPOSAL_STATES))
    elif state != "all":
        raise TaskBoundaryError("interface_proposal_state_invalid", status_code=422)
    rows = connection.execute(stmt.order_by(p.created_at.desc(), p.proposal_id.desc()).limit(limit)).mappings().all()
    return tuple(_row_to_proposal_view(row) for row in rows)


def list_interface_proposals_in_uow(
    uow: UnitOfWork, task_id: str, *, state: str = "all", limit: int = 16,
) -> tuple[InterfaceChangeProposalView, ...]:
    return list_interface_proposals(uow.connection, task_id, state=state, limit=limit)


def read_interface_proposal(connection: Connection, task_id: str, proposal_id: str) -> InterfaceChangeProposalView | None:
    p = interface_change_proposals.c
    row = connection.execute(
        select(interface_change_proposals).where(p.task_id == task_id, p.proposal_id == proposal_id)
    ).mappings().one_or_none()
    return _row_to_proposal_view(row) if row is not None else None


def read_interface_proposal_in_uow(uow: UnitOfWork, task_id: str, proposal_id: str) -> InterfaceChangeProposalView | None:
    return read_interface_proposal(uow.connection, task_id, proposal_id)


def pending_notices_for_work_item(
    connection: Connection, task_id: str, work_item_id: str,
) -> tuple[InterfaceChangeNoticeView, ...]:
    n = interface_change_notices.c
    rows = connection.execute(
        select(interface_change_notices)
        .where(n.task_id == task_id, n.recipient_work_item_id == work_item_id, n.state == "pending")
        .order_by(n.created_at.asc(), n.notice_id.asc())
    ).mappings().all()
    return tuple(_row_to_notice_view(row) for row in rows)


def pending_notices_for_work_item_in_uow(
    uow: UnitOfWork, task_id: str, work_item_id: str,
) -> tuple[InterfaceChangeNoticeView, ...]:
    return pending_notices_for_work_item(uow.connection, task_id, work_item_id)


def acknowledge_notices_in_uow(
    uow: UnitOfWork, task_id: str, work_item_id: str, run_id: str, *, notice_ids: Sequence[str] | None = None,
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
        .values(state="acknowledged", delivered_run_id=run_id, updated_at=func.clock_timestamp())
    )
    return int(result.rowcount or 0)


__all__ = [
    "DECIDED_PROPOSAL_STATES", "INTERFACE_PROPOSAL_EVENT_SCHEMA", "OPEN_PROPOSAL_STATES",
    "TERMINAL_PROPOSAL_STATES", "acknowledge_notices_in_uow",
    "clean_optional_text", "clean_required_text",
    "list_interface_proposals", "list_interface_proposals_in_uow",
    "load_active_plan_items", "pending_notices_for_work_item",
    "pending_notices_for_work_item_in_uow", "read_interface_proposal",
    "read_interface_proposal_in_uow", "submit_interface_proposal_in_uow",
]
