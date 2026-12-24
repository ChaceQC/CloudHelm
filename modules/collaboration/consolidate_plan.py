"""把开发工作交给原分工中的一人，保留各会话、工作区和已有差异。"""

from sqlalchemy import select, update

from modules.collaboration.command_support import TaskCommandContext, command_result, record_event, update_task
from modules.collaboration.errors import TaskBoundaryError
from modules.collaboration.guards import MAX_REVISION, check_ordinary_progress
from modules.collaboration.path_transfer import _require_idle_items
from modules.collaboration.rework_records import unresolved_rework
from modules.collaboration.tables import work_items
from modules.collaboration.work_plan import _item_values
from modules.sync.events import append_event
from packages.contracts.p0.decision_common import Contract, Identifier, Revision
from packages.contracts.p1.task_requests import PublicGoal
from packages.contracts.p1.task_results import WorkItemState
from packages.contracts.p2.work_item_run import WorkItemRequirements
from packages.contracts.p2.work_plan import Assignment, AssignmentKey, ConsolidatePlanRequest


class _ArchivedAssignment(Contract):
    work_item_id: Identifier
    revision: Revision
    state: WorkItemState
    goal: PublicGoal
    owner_session_id: Identifier | None
    assignment: Assignment
    submitted_candidate_id: Identifier | None
    dependency_candidates: dict[str, Identifier]
    target_key: AssignmentKey


def _lock_plan(connection, task, target):
    rows = connection.execute(select(work_items).where(
        work_items.c.task_id == task["task_id"], work_items.c.declaration_id == task["declaration_id"],
        work_items.c.run_requirements_json["assignment"].astext.is_not(None),
    ).with_for_update())
    items = {}
    for row in rows:
        requirements = WorkItemRequirements.model_validate(row.run_requirements_json)
        if requirements.assignment.transferred_to is not None:
            continue
        if row.state in {"accepted", "failed", "cancelled"}:
            raise TaskBoundaryError("workspace_work_item_closed")
        if row.revision == MAX_REVISION:
            raise TaskBoundaryError("revision_exhausted")
        items[requirements.assignment.key] = row, requirements
    if len(items) < 3 or "integration" not in items or target == "integration" or target not in items:
        raise TaskBoundaryError("work_plan_consolidation_invalid", status_code=422)
    _require_idle_items(connection, task["task_id"], tuple(row.work_item_id for row, _ in items.values()))

    # 阻断问题必须用原工作项的新候选解决，移交后原工作区不能再交候选。
    retiring = {row.work_item_id for key, (row, _) in items.items() if key not in (target, "integration")}
    if any(issue["severity"] == "blocking" and issue["work_item_id"] in retiring
           for issue in unresolved_rework(connection, task)):
        raise TaskBoundaryError("rework_unresolved")
    return items


def consolidate_plan(context: TaskCommandContext, request: ConsolidatePlanRequest):
    connection, task, target = context.uow.connection, context.task, request.target_key
    check_ordinary_progress(task, expected_version=request.expected_version,
        expected_control_revision=request.expected_control_revision,
        expected_input_validity_revision=request.expected_input_validity_revision)
    items = _lock_plan(connection, task, target)
    integration = items["integration"][1].assignment
    developers = integration.depends_on
    goal = "请对照各工作区的差异，按当前需求合并已有改动，逐项核对以下目标。\n" + "\n".join(
        f"【{key}】{items[key][0].goal}" for key in developers)
    deliverable = "\n".join(f"【{key}】{items[key][1].assignment.deliverable}" for key in developers)
    if max(len(goal), len(deliverable)) > 4096:
        raise TaskBoundaryError("work_plan_too_large", status_code=422)
    globs = tuple(dict.fromkeys(glob for key in developers for glob in items[key][1].assignment.writable_globs))

    update_task(context)
    for key, (row, requirements) in items.items():
        # 每项单独存档，共享的接口说明再长也不会因多人重复而超出事件大小限制。
        append_event(connection, command_id=context.envelope.command_id, project_id=task["project_id"],
            aggregate_kind="task", aggregate_id=task["task_id"], aggregate_version=context.task["version"],
            event_type="task.work_plan_assignment_archived", schema_version="p3-work-plan-assignment-archive-r1",
            payload=_ArchivedAssignment(work_item_id=row.work_item_id, revision=row.revision, state=row.state,
                goal=row.goal, owner_session_id=row.owner_session_id, assignment=requirements.assignment,
                submitted_candidate_id=requirements.submitted_candidate_id,
                dependency_candidates=requirements.dependency_candidates, target_key=target))
        transferred = key not in (target, "integration")
        assignment = requirements.assignment.model_copy(update={
            "plan_revision": context.task["version"], "confirmed_by": context.actor.principal.subject_id,
            "command_id": context.envelope.command_id, "transferred_to": target if transferred else None,
            "writable_globs": globs if key == target else (), "depends_on": (target,) if key == "integration" else (),
            "deliverable": deliverable if key == target else requirements.assignment.deliverable,
            "contract": integration.contract, "contract_revision": integration.contract_revision,
        })
        reset = requirements.model_copy(update={"continued_from": None, "continued_through": None})
        values = _item_values(reset, assignment)
        values.update(revision=row.revision + 1, required=not transferred)
        if transferred:
            values["state"] = "cancelled"
        elif key == target:
            values["goal"] = goal
        connection.execute(update(work_items).where(work_items.c.work_item_id == row.work_item_id).values(**values))
    result = command_result(context, "planned", "work_plan_consolidated")
    record_event(context, result, "task.work_plan_consolidated", consolidation=request)
    return result, 200
