"""Track submitted candidates and the exact versions chosen for dependent work."""

from collections.abc import Iterable, Mapping
from graphlib import TopologicalSorter

from sqlalchemy import select, update
from sqlalchemy.engine import Connection

from modules.collaboration.errors import TaskBoundaryError
from modules.collaboration.tables import work_items
from packages.contracts.p1.workspace_git import CandidateSnapshot
from packages.contracts.p2.work_item_run import WorkItemRequirements


def waiting_for(requirements: WorkItemRequirements, submitted: Mapping[str, str]) -> tuple[str, ...]:
    assignment = requirements.assignment
    if assignment is None:
        return ()
    selected = requirements.dependency_candidates
    return tuple(key for key in assignment.depends_on
                 if key not in selected or selected[key] != submitted.get(key))


def current_submissions(requirements: Iterable[WorkItemRequirements]) -> dict[str, str]:
    """A candidate made with an outdated dependency cannot satisfy the next item."""
    plan = {item.assignment.key: item for item in requirements
            if item.assignment and item.assignment.transferred_to is None}
    graph = TopologicalSorter({key: item.assignment.depends_on for key, item in plan.items()})
    submitted = {}
    for key in graph.static_order():
        item = plan.get(key)
        if item and item.submitted_candidate_id and not waiting_for(item, submitted):
            submitted[key] = item.submitted_candidate_id
    return submitted


def _planned_items(connection, task_id):
    rows = connection.execute(select(
        work_items.c.work_item_id, work_items.c.state, work_items.c.blocked_reason, work_items.c.run_requirements_json,
    ).where(work_items.c.task_id == task_id, work_items.c.run_requirements_json["assignment"].astext.is_not(None)))
    return {row.work_item_id: (row, WorkItemRequirements.model_validate(row.run_requirements_json)) for row in rows}


def require_current_dependencies(connection: Connection, task_id: str, requirements: WorkItemRequirements) -> None:
    if not requirements.assignment or not requirements.assignment.depends_on:
        return
    submitted = current_submissions(item for _, item in _planned_items(connection, task_id).values())
    pending = waiting_for(requirements, submitted)
    if pending:
        raise TaskBoundaryError("agent_work_item_dependency_unsatisfied", object_ids=pending)


def _update_waiters(connection, items):
    submitted = current_submissions(item for _, item in items.values())
    for row, item in items.values():
        assignment = item.assignment
        integration = assignment.key == "integration"
        if not assignment.depends_on or (not integration and row.state not in {"ready", "blocked"}):
            continue
        if row.state == "blocked" and row.blocked_reason not in {
            "work_item_dependencies_pending", "work_item_integration_pending",
        }:
            continue
        available = {key: submitted[key] for key in assignment.depends_on if key in submitted}
        # 来源未变时保留正在组合或已经保存的结果。
        if integration and row.state in {"running", "ready", "submitted", "accepted"} and (
                available == item.dependency_candidates):
            continue
        selected = available if integration else available | item.dependency_candidates
        updated = item.model_copy(update={"dependency_candidates": selected,
            "submitted_candidate_id": None if integration else item.submitted_candidate_id})
        reason = "work_item_integration_pending" if integration else None
        if waiting_for(updated, submitted):
            reason = "work_item_dependencies_pending"
        if selected == item.dependency_candidates and reason == row.blocked_reason:
            continue
        connection.execute(update(work_items).where(work_items.c.work_item_id == row.work_item_id).values(
            revision=work_items.c.revision + 1, state="blocked" if reason else "ready", blocked_reason=reason,
            accepted_input_set_key=None, acceptance_evidence_key=None,
            run_requirements_json=updated.model_dump(mode="json"),
        ))


def refresh_work_dependencies(connection: Connection, task_id: str) -> None:
    """Recompute readiness when a developer starts changing submitted code."""
    _update_waiters(connection, _planned_items(connection, task_id))


def submit_work_item_candidate(connection: Connection, snapshot: CandidateSnapshot) -> bool:
    """Publish a verified snapshot under the owning task lock, or leave it archived."""
    binding = snapshot.binding
    items = _planned_items(connection, binding.task_id)
    values = {}
    if items:
        if binding.work_item_id not in items:
            return False
        row, item = items[binding.work_item_id]
        submitted = current_submissions(other for _, other in items.values())
        if item.assignment.base_commit != binding.base_commit or waiting_for(item, submitted):
            return False
        item = item.model_copy(update={"submitted_candidate_id": snapshot.candidate_id})
        items[binding.work_item_id] = row, item
        values["run_requirements_json"] = item.model_dump(mode="json")
    result = connection.execute(update(work_items).where(
        work_items.c.work_item_id == binding.work_item_id, work_items.c.state.in_(("ready", "running", "submitted")),
    ).values(revision=work_items.c.revision + 1, state="submitted", **values))
    if result.rowcount and items:
        _update_waiters(connection, items)
    return result.rowcount == 1
