"""Confirm a work plan before development or add colleagues to a solo workspace."""

from decimal import Decimal
from graphlib import CycleError, TopologicalSorter
import json
from uuid import uuid4

from sqlalchemy import insert, select, update

from modules.agent_runtime.task_summary import _read_budgets
from modules.collaboration.command_support import TaskCommandContext, command_result, record_event, update_task
from modules.collaboration.errors import TaskBoundaryError
from modules.collaboration.facts import read_declaration
from modules.collaboration.guards import MAX_REVISION, require_ordinary_progress
from modules.collaboration.path_transfer import _require_idle_items
from modules.collaboration.tables import work_items
from modules.collaboration.writable_paths import (
    globs_overlap, is_glob_allowed, is_path_allowed, read_writable_policy,
)
from modules.sync.tables import event_log
from modules.workspaces.handoff_tables import workspace_handoffs
from modules.workspaces.receipts import RECEIPT_SCHEMA
from modules.workspaces.tables import current_workspaces as workspaces
from packages.contracts.tasks.results import TaskBlocker
from packages.contracts.tasks.work_items import WorkItemRequirements
from packages.contracts.tasks.work_plan import Assignment, ExpandPlanRequest, SetWorkPlanRequest, WorkPlan


def _plan_conflict(
    plan: WorkPlan,
    budget: str | Decimal,
    project_globs: tuple[str, ...],
    protected_globs: tuple[str, ...],
) -> tuple[str, ...] | None:
    dependencies: dict[str, tuple[str, ...]] = {}
    assigned: list[tuple[str, str]] = []
    allocated = Decimal(0)
    for developer in plan.developers:
        key = developer.key
        if key == "integration":
            return "work_plan_key_reserved", key
        if key in dependencies:
            return "work_plan_key_duplicate", key
        dependencies[key] = developer.depends_on
        for pattern in developer.writable_globs:
            for owner_key, owner_pattern in assigned:
                if globs_overlap(pattern, owner_pattern):
                    return "work_plan_path_conflict", owner_key, key
            assigned.append((key, pattern))
        if developer.budget_limit is not None:
            allocated += Decimal(developer.budget_limit)
    dependencies["integration"] = tuple(dependencies)
    for developer in plan.developers:
        if not all(is_glob_allowed(pattern, project_globs, protected_globs) for pattern in developer.writable_globs):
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


def _initial_item(connection, task):
    items = connection.execute(select(work_items).where(
        work_items.c.task_id == task["task_id"],
    ).limit(2).with_for_update()).mappings().all()
    if len(items) != 1:
        raise TaskBoundaryError("work_plan_already_started")
    item = items[0]
    requirements = WorkItemRequirements.model_validate(item["run_requirements_json"])
    if requirements.assignment is not None or item["declaration_id"] != task["declaration_id"]:
        raise TaskBoundaryError("work_plan_already_started")
    workspace = connection.execute(select(workspaces.c.workspace_id, workspaces.c.base_commit).where(
        workspaces.c.task_id == task["task_id"],
    )).first()
    return item, requirements, workspace


def written_paths(connection, workspace_id: str) -> tuple[str, ...]:
    """曾经写入又撤回的文件也留给原开发者，只统计实际写入过的可分工文件。"""
    receipt = event_log.c.payload["receipt"]
    path = receipt["path"].astext
    paths = set(connection.scalars(select(path).where(
        event_log.c.aggregate_id == workspace_id, event_log.c.schema_version == RECEIPT_SCHEMA,
        receipt["outcome"].astext == "applied", path.is_not(None),
    ).distinct()))
    # 用户交还的差异也属于原工作区，不能在增派开发者时交给其他工作项。
    returned = connection.scalars(select(workspace_handoffs.c.record_json["changes"]).where(
        workspace_handoffs.c.workspace_id == workspace_id, workspace_handoffs.c.state == "agent_owned",
    ))
    paths.update(change["path"] for changes in returned for change in changes)
    return tuple(sorted(paths))


def _check_expansion(connection, item, workspace, declaration, plan, protected_globs, base_commit):
    if workspace is None:
        raise TaskBoundaryError("work_plan_not_started")
    if item["state"] not in {"ready", "running", "submitted"}:
        raise TaskBoundaryError("agent_work_item_not_current")
    if workspace.base_commit != base_commit:
        raise TaskBoundaryError("workspace_source_input_mismatch")
    if item["revision"] == MAX_REVISION:
        raise TaskBoundaryError("revision_exhausted")
    task_id, item_id = item["task_id"], item["work_item_id"]
    _require_idle_items(connection, task_id, (item_id,))

    first = plan.developers[0]
    if not all(
        is_path_allowed(path, first.writable_globs, protected_globs)
        for path in written_paths(connection, workspace.workspace_id)
    ):
        raise TaskBoundaryError("work_plan_path_already_changed")

    # 单项上限包含之前的费用。只有首项设了上限时，这笔费用才已经包含在分工总额里。
    task_budget, items = _read_budgets(connection, task_id, declaration.budget, {item_id: None})
    remaining = Decimal(declaration.budget.amount) - Decimal(task_budget.effective_budget_cost)
    if first.budget_limit is not None:
        spent = Decimal(items[item_id].effective_budget_cost)
        if Decimal(first.budget_limit) < spent:
            raise TaskBoundaryError("work_plan_budget_exceeded", status_code=422)
        remaining += spent
    return remaining


def _item_values(requirements: WorkItemRequirements, assignment: Assignment):
    payload = requirements.model_copy(update={
        "assignment": assignment, "submitted_candidate_id": None, "dependency_candidates": {},
    }).model_dump(mode="json")
    if len(json.dumps(payload, ensure_ascii=False).encode("utf-8")) > 32768:
        raise TaskBoundaryError("work_plan_too_large", status_code=422)
    return dict(revision=assignment.plan_revision, run_requirements_json=payload,
                state="blocked" if assignment.depends_on else "ready",
                blocked_reason="work_item_dependencies_pending" if assignment.depends_on else None)


def set_work_plan(context: TaskCommandContext, request: SetWorkPlanRequest):
    return _save_plan(context, request, expanding=False)


def expand_plan(context: TaskCommandContext, request: ExpandPlanRequest):
    return _save_plan(context, request, expanding=True)


def _save_plan(context, request, *, expanding):
    connection, plan = context.uow.connection, request.plan
    task = require_ordinary_progress(
        connection, context.task["task_id"], expected_version=request.expected_version,
        expected_control_revision=request.expected_control_revision,
        expected_input_validity_revision=request.expected_input_validity_revision,
    )
    declaration = read_declaration(connection, task)
    project_globs, protected_globs = read_writable_policy(connection, task["project_id"], declaration)
    if not project_globs:
        raise TaskBoundaryError("deployment_analysis_read_only", status_code=403)
    initial, requirements, workspace = _initial_item(connection, task)
    base_commit = task["rework_base_commit"] or declaration.source_ref.revision
    budget = declaration.budget.amount
    if expanding:
        budget = _check_expansion(connection, initial, workspace, declaration, plan, protected_globs, base_commit)
    elif initial["state"] not in {"pending", "ready"} or initial["owner_session_id"] or workspace is not None:
        raise TaskBoundaryError("work_plan_already_started")
    conflict = _plan_conflict(plan, budget, project_globs, protected_globs)
    if conflict:
        code, *keys = conflict
        blockers = tuple(TaskBlocker(code=code, object_kind="assignment", object_id=key)
                         for key in dict.fromkeys(keys))
        return command_result(context, "rejected", code, blockers=blockers), 422

    update_task(context)
    common = dict(plan_revision=context.task["version"], base_commit=base_commit,
                  contract=plan.contract, contract_revision=1,
                  reply_timeout_minutes=plan.reply_timeout_minutes, rework_limit=plan.rework_limit,
                  confirmed_by=context.actor.principal.subject_id, command_id=context.envelope.command_id)
    integration = Assignment(key="integration", writable_globs=(), **common,
        deliverable="可构建的完整版本和各工作项的候选版本记录",
        depends_on=tuple(developer.key for developer in plan.developers))
    integration_item = dict(goal=initial["goal"], **_item_values(requirements, integration))
    rows = []
    for developer in plan.developers:
        assignment = Assignment(**developer.model_dump(exclude={"goal"}), **common)
        rows.append(dict(goal=developer.goal, **_item_values(requirements, assignment)))
    if expanding:
        # 原项保留会话和工作区，集成另建一项。
        original = rows.pop(0)
        original["revision"] = initial["revision"] + 1
        rows.append(integration_item)
    else:
        original = integration_item
    connection.execute(update(work_items).where(
        work_items.c.work_item_id == initial["work_item_id"],
    ).values(**original))
    connection.execute(insert(work_items), [
        dict(work_item_id=uuid4().hex, task_id=task["task_id"], declaration_id=task["declaration_id"],
             required=True, **row) for row in rows
    ])
    code = "work_plan_expanded" if expanding else "work_plan_saved"
    result = command_result(context, "planned", code)
    record_event(context, result, "task." + code)
    return result, 200
