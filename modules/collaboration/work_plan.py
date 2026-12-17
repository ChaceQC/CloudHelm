"""Save the first developer assignments and reuse the original item for integration."""

from decimal import Decimal
from graphlib import CycleError, TopologicalSorter
import json
from uuid import uuid4

from sqlalchemy import insert, select, update

from modules.collaboration.command_support import TaskCommandContext, command_result, record_event, update_task
from modules.collaboration.errors import TaskBoundaryError
from modules.collaboration.facts import read_declaration
from modules.collaboration.guards import require_ordinary_progress
from modules.collaboration.tables import work_items
from modules.workspaces.tables import workspaces
from packages.contracts.p1.reference_build_scope import REFERENCE_BUILD_MUTABLE_PATHS
from packages.contracts.p1.task_results import TaskBlocker
from packages.contracts.p2.work_item_run import WorkItemRequirements
from packages.contracts.p2.work_plan import Assignment, SetWorkPlanRequest, WorkPlan


def _plan_conflict(plan: WorkPlan, budget: str) -> tuple[str, ...] | None:
    dependencies, owners = {}, {}
    allocated = Decimal(0)
    for developer in plan.developers:
        key = developer.key
        if key == "integration":
            return "work_plan_key_reserved", key
        if key in dependencies:
            return "work_plan_key_duplicate", key
        dependencies[key] = developer.depends_on
        for path in developer.writable_paths:
            name = path.casefold()
            if name in owners:
                return "work_plan_path_conflict", owners[name], key
            owners[name] = key
        if developer.budget_limit is not None:
            allocated += Decimal(developer.budget_limit)
    dependencies["integration"] = tuple(dependencies)
    for developer in plan.developers:
        if any(path not in REFERENCE_BUILD_MUTABLE_PATHS for path in developer.writable_paths):
            return "work_plan_path_not_allowed", developer.key
        for dependency in developer.depends_on:
            if dependency not in dependencies:
                return "work_plan_dependency_unknown", developer.key, dependency
    try:
        TopologicalSorter(dependencies).prepare()
    except CycleError as error:
        return "work_plan_dependency_cycle", *error.args[1][:-1]
    if allocated > Decimal(budget):
        return ("work_plan_budget_exceeded",)
    return None


def _initial_item(connection, task_id):
    items = connection.execute(select(work_items).where(
        work_items.c.task_id == task_id,
    ).limit(2).with_for_update()).mappings().all()
    if len(items) != 1:
        raise TaskBoundaryError("work_plan_already_started")
    item = items[0]
    requirements = WorkItemRequirements.model_validate(item["run_requirements_json"])
    workspace = connection.scalar(select(workspaces.c.workspace_id).where(
        workspaces.c.task_id == task_id,
    ).limit(1))
    if (item["state"] not in {"pending", "ready"} or item["owner_session_id"] is not None
            or requirements.assignment is not None or workspace is not None):
        raise TaskBoundaryError("work_plan_already_started")
    return item, requirements


def _item_values(requirements: WorkItemRequirements, assignment: Assignment):
    payload = requirements.model_copy(update={"assignment": assignment}).model_dump(mode="json")
    if len(json.dumps(payload, ensure_ascii=False).encode("utf-8")) > 32768:
        raise TaskBoundaryError("work_plan_too_large", status_code=422)
    return dict(revision=assignment.plan_revision, run_requirements_json=payload,
                state="blocked" if assignment.depends_on else "ready",
                blocked_reason="work_item_dependencies_pending" if assignment.depends_on else None)


def set_work_plan(context: TaskCommandContext, request: SetWorkPlanRequest):
    connection, plan = context.uow.connection, request.plan
    task = require_ordinary_progress(
        connection, context.task["task_id"], expected_version=request.expected_version,
        expected_control_revision=request.expected_control_revision,
        expected_input_validity_revision=request.expected_input_validity_revision,
    )
    initial, requirements = _initial_item(connection, task["task_id"])
    declaration = read_declaration(connection, task)
    conflict = _plan_conflict(plan, declaration.budget.amount)
    if conflict:
        code, *keys = conflict
        blockers = tuple(TaskBlocker(code=code, object_kind="assignment", object_id=key)
                         for key in dict.fromkeys(keys))
        return command_result(context, "rejected", code, blockers=blockers), 422

    update_task(context)
    common = dict(plan_revision=context.task["version"], base_commit=declaration.source_ref.revision,
                  contract=plan.contract, contract_revision=1,
                  reply_timeout_minutes=plan.reply_timeout_minutes, rework_limit=plan.rework_limit,
                  confirmed_by=context.actor.principal.subject_id, command_id=context.envelope.command_id)
    integration = Assignment(key="integration", writable_paths=(), **common,
        deliverable="可构建的完整版本和各工作项的候选版本记录",
        depends_on=tuple(developer.key for developer in plan.developers))
    connection.execute(update(work_items).where(
        work_items.c.work_item_id == initial["work_item_id"],
    ).values(**_item_values(requirements, integration)))
    rows = []
    for developer in plan.developers:
        assignment = Assignment(**developer.model_dump(exclude={"goal"}), **common)
        rows.append(dict(work_item_id=uuid4().hex, task_id=task["task_id"], declaration_id=task["declaration_id"],
                         goal=developer.goal, required=True, **_item_values(requirements, assignment)))
    connection.execute(insert(work_items), rows)
    result = command_result(context, "planned", "work_plan_saved")
    record_event(context, result, "task.work_plan_saved")
    return result, 200
