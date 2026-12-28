"""在任务事务中登记候选，按依赖关系更新开发项和组合项。"""

from collections.abc import Iterable, Mapping
from graphlib import TopologicalSorter

from sqlalchemy import select
from sqlalchemy.engine import Connection

from modules.common.errors import TaskBoundaryError
from modules.tasks.guards import read_task
from modules.tasks.tables import work_items
from modules.tasks.work_item_mutations import update_work_item
from packages.contracts.tasks.work_items import WorkItemRequirements
from packages.contracts.workspaces.git import CandidateSnapshot


def waiting_for(requirements: WorkItemRequirements, submitted: Mapping[str, str]) -> tuple[str, ...]:
    assignment = getattr(requirements, "assignment", None)
    if assignment is None:
        return ()
    selected = requirements.dependency_candidates
    return tuple(key for key in assignment.depends_on
                 if key not in selected or selected[key] != submitted.get(key))


def current_submissions(requirements: Iterable[WorkItemRequirements]) -> dict[str, str]:
    """按拓扑顺序检查来源，任何一层过期都不能解锁下游。"""
    plan = {
        assignment.key: (item, assignment)
        for item in requirements
        if (assignment := getattr(item, "assignment", None)) is not None and assignment.transferred_to is None
    }
    if not plan:
        return {}
    graph = TopologicalSorter({key: assignment.depends_on for key, (_, assignment) in plan.items()})
    submitted = {}
    for key in graph.static_order():
        pair = plan.get(key)
        if pair is None:
            continue
        item, _ = pair
        if item.submitted_candidate_id and not waiting_for(item, submitted):
            submitted[key] = item.submitted_candidate_id
    return submitted


def _current_items(connection, task):
    rows = connection.execute(select(work_items).where(
        work_items.c.task_id == task["task_id"], work_items.c.declaration_id == task["declaration_id"],
        work_items.c.state != "cancelled",
    )).mappings()
    return {row["work_item_id"]: (row, WorkItemRequirements.model_validate(row["run_requirements_json"]))
            for row in rows}


def require_current_dependencies(connection: Connection, task_id: str, requirements: WorkItemRequirements) -> None:
    assignment = getattr(requirements, "assignment", None)
    if not assignment or not assignment.depends_on:
        return
    items = _current_items(connection, read_task(connection, task_id))
    submitted = current_submissions(item for _, item in items.values())
    pending = waiting_for(requirements, submitted)
    if pending:
        raise TaskBoundaryError("agent_work_item_dependency_unsatisfied", object_ids=pending)


def _update_waiters(connection, task, items):
    # 先算出整条依赖链上仍有效的候选，再修改各行。不能把旧提交重新绑定到新来源。
    submitted = current_submissions(item for _, item in items.values())
    for row, item in items.values():
        assignment = getattr(item, "assignment", None)
        if not assignment or not assignment.depends_on or row["state"] in {"failed", "pending"}:
            continue
        available = {key: submitted[key] for key in assignment.depends_on if key in submitted}
        if row["state"] == "blocked" and row["blocked_reason"] not in {
            "work_item_dependencies_pending", "work_item_integration_pending",
        }:
            # 等用户决定是否继续返工时，只清理旧候选。
            state, reason = "blocked", row["blocked_reason"]
        elif not all(key in submitted for key in assignment.depends_on):
            state, reason = "blocked", "work_item_dependencies_pending"
        elif available == item.dependency_candidates and row["state"] != "blocked":
            continue
        elif assignment.key == "integration":
            state, reason = "blocked", "work_item_integration_pending"
        else:
            state, reason = "ready", None
        if available == item.dependency_candidates and state == row["state"] and reason == row["blocked_reason"]:
            continue
        updated = item.model_copy(update={"dependency_candidates": available, "submitted_candidate_id": None})
        update_work_item(connection, task, row, state=state, blocked_reason=reason, accepted_input_set_key=None,
            acceptance_evidence_key=None, run_requirements_json=updated.model_dump(mode="json"))


def refresh_work_dependencies(connection: Connection, task_id: str) -> None:
    """候选撤回或分工改变后，重新计算哪些工作项可以开始。"""
    task = read_task(connection, task_id)
    _update_waiters(connection, task, _current_items(connection, task))


def submit_work_item_candidate(connection: Connection, snapshot: CandidateSnapshot) -> bool:
    """调用方持有任务锁并已核对工作区操作。失效的结果只保留历史。"""
    binding = snapshot.binding
    task = read_task(connection, binding.task_id)
    items = _current_items(connection, task)
    if binding.work_item_id not in items:
        return False
    row, item = items[binding.work_item_id]
    if row["state"] not in {"ready", "running", "submitted"}:
        return False
    assignment = getattr(item, "assignment", None)
    values = {}
    if assignment is not None:
        submitted = current_submissions(other for _, other in items.values())
        if assignment.base_commit != binding.base_commit or waiting_for(item, submitted):
            return False
        item = item.model_copy(update={"submitted_candidate_id": snapshot.candidate_id})
        items[binding.work_item_id] = row, item
        values["run_requirements_json"] = item.model_dump(mode="json")
    update_work_item(connection, task, row, state="submitted", **values)
    if assignment is not None:
        _update_waiters(connection, task, items)
    return True


def select_composition_inputs(connection, task, row, plan, candidate_ids):
    if row["state"] == "accepted":
        raise TaskBoundaryError("workspace_work_item_closed")
    if row["blocked_reason"] == "rework_needs_decision":
        raise TaskBoundaryError("rework_needs_decision")
    selected = plan.model_copy(update={"dependency_candidates": candidate_ids, "submitted_candidate_id": None})
    update_work_item(connection, task, row, state="ready", blocked_reason=None,
        accepted_input_set_key=None, acceptance_evidence_key=None, run_requirements_json=selected.model_dump(mode="json"))


def block_composition(connection, task, row):
    if row["state"] in {"ready", "running", "submitted"}:
        update_work_item(connection, task, row, state="blocked", blocked_reason="work_item_integration_pending",
            run_requirements_json=work_items.c.run_requirements_json.delete_path(["submitted_candidate_id"]))


def assign_delivery_paths(connection, task, row, requirements, paths):
    assignment = requirements.assignment.model_copy(update={
        "writable_globs": (*requirements.assignment.writable_globs, *paths), "plan_revision": task["version"],
    })
    updated = requirements.model_copy(update={"assignment": assignment, "submitted_candidate_id": None})
    update_work_item(connection, task, row, state="ready", blocked_reason=None,
        accepted_input_set_key=None, acceptance_evidence_key=None, run_requirements_json=updated.model_dump(mode="json"))
    _update_waiters(connection, task, _current_items(connection, task))
