"""用户确认通用需求变更时，切换任务输入版本并保留未受影响的开发工作。"""

from __future__ import annotations

from uuid import uuid4

from sqlalchemy import func, insert, select, update

from modules.agent_runtime.operation_tables import agent_operation_waits
from modules.agent_runtime.tables import agent_runs
from modules.tasks.command_support import command_result, update_task, visible_blockers
from modules.common.errors import TaskBoundaryError
from modules.collaboration.facts import _read_task_operation_projection
from modules.tasks.guards import read_declaration
from modules.tasks.guards import MAX_REVISION, check_ordinary_progress
from modules.tasks.initial_inputs import validate_initial_input_set
from modules.tasks.records import contract_digest, reference_key
from modules.collaboration.revision_inputs import register_revision_inputs
from modules.tasks.store import (
    close_waiting_conditions_in_uow,
    insert_task_declaration_in_uow,
    insert_task_input_in_uow,
    update_work_item_by_id_in_uow,
)
from modules.tasks.tables import task_declarations, task_inputs, task_wait_conditions, work_items
from modules.tasks.work_dependencies import refresh_work_dependencies
from modules.tasks.writable_paths import glob_covered_by, is_glob_allowed, path_matches_any, read_writable_policy
from modules.sync.events import append_event
from packages.contracts.tasks.control import _settled
from packages.contracts.tasks.results import TaskBlocker
from packages.contracts.tasks.work_items import WorkItemRequirements
from packages.contracts.tasks.work_plan import RequirementChange, ReviseWorkPlanRequest
from packages.contracts.workflow.commands import MAX_RESULT_BYTES


def _has_wildcard(pattern: str) -> bool:
    return any(ch in pattern for ch in "*?[")


def _path_covered_by_globs(path_or_glob: str, globs: tuple[str, ...]) -> bool:
    if not globs:
        return False
    if _has_wildcard(path_or_glob):
        return glob_covered_by(path_or_glob, globs)
    return path_matches_any(path_or_glob, globs)


def _review_scope(connection, task, request: ReviseWorkPlanRequest):
    rows = connection.execute(select(work_items).where(
        work_items.c.task_id == task["task_id"],
        work_items.c.declaration_id == task["declaration_id"],
        work_items.c.state != "cancelled",
    ).with_for_update()).mappings().all()
    items = {}
    solo = False
    for row in rows:
        spec = WorkItemRequirements.model_validate(row["run_requirements_json"])
        if row["revision"] == MAX_REVISION:
            raise TaskBoundaryError("revision_exhausted")
        assignment = getattr(spec, "assignment", None)
        if assignment is None:
            if len(rows) != 1:
                raise TaskBoundaryError("requirement_plan_required")
            solo = True
            items["solo"] = row, spec
        else:
            items[assignment.key] = row, spec
    if not solo and "integration" not in items:
        raise TaskBoundaryError("requirement_plan_required")

    changes = {change.key: change for change in request.changes}
    if len(changes) != len(request.changes) or changes.keys() != items.keys() - {"integration"}:
        raise TaskBoundaryError("requirement_scope_incomplete", status_code=422)
    unchanged = {key for key, change in changes.items() if change.action == "unchanged"}
    if len(unchanged) == len(changes):
        raise TaskBoundaryError("requirement_change_invalid", status_code=422)

    if solo:
        if request.affected_paths:
            declaration = read_declaration(connection, task)
            writable, protected = read_writable_policy(connection, task["project_id"], declaration)
            if any(not is_glob_allowed(path, writable, protected) for path in request.affected_paths):
                raise TaskBoundaryError("requirement_affected_path_not_covered", status_code=422)
        return items, changes

    active_globs: list[str] = []
    for key, change in changes.items():
        row, spec = items[key]
        if key in unchanged:
            if change.goal != row["goal"] or not unchanged.issuperset(spec.assignment.depends_on):
                raise TaskBoundaryError("requirement_assignment_changed", status_code=422)
        else:
            active_globs.extend(spec.assignment.writable_globs)

    if request.affected_paths:
        globs_tuple = tuple(active_globs)
        for path in request.affected_paths:
            if not _path_covered_by_globs(path, globs_tuple):
                raise TaskBoundaryError("requirement_affected_path_not_covered", status_code=422)
    return items, changes


def _update_items(context, items, changes, new_input: RequirementChange):
    connection, task = context.uow.connection, context.task
    integration = getattr(items["integration"][1], "assignment", None) if "integration" in items else None
    affected = []
    for key, (row, spec) in items.items():
        change = changes.get(key)
        values = {
            "declaration_id": task["declaration_id"],
            "accepted_input_set_key": None,
            "acceptance_evidence_key": None,
        }
        if change and change.action == "unchanged":
            start = spec.continued_from if spec.continued_through == task["input_validity_revision"] - 1 else None
            spec = spec.model_copy(update={
                "continued_from": start or task["input_validity_revision"] - 1,
                "continued_through": task["input_validity_revision"],
            })
            if row["state"] == "accepted":
                values["state"] = "submitted" if spec.submitted_candidate_id else "ready"
        else:
            affected.append(row["work_item_id"])
            assignment = getattr(spec, "assignment", None)
            updates: dict[str, object] = {
                "submitted_candidate_id": None,
                "dependency_candidates": {},
                "continued_from": None,
                "continued_through": None,
            }
            if integration and assignment is not None:
                assignment = assignment.model_copy(update={
                    "plan_revision": task["version"],
                    "contract_revision": integration.contract_revision + 1,
                    "contract": new_input.contract,
                    "confirmed_by": new_input.confirmed_by,
                    "command_id": context.envelope.command_id,
                })
                updates["assignment"] = assignment
            spec = spec.model_copy(update=updates)
            pending = assignment is not None and bool(assignment.depends_on)
            values.update(
                goal=change.goal if change else new_input.goal,
                revision=row["revision"] + 1,
                state="blocked" if pending else "ready",
                blocked_reason="work_item_dependencies_pending" if pending else None,
            )
        update_work_item_by_id_in_uow(
            connection,
            row["work_item_id"],
            {**values, "run_requirements_json": spec.model_dump(mode="json")},
        )
    if integration:
        refresh_work_dependencies(connection, task["task_id"])
    # 原回复和工程记录留在旧轮次。已改需求的会话再次启动时会读回原工具调用及失效原因。
    waits = select(agent_operation_waits.c.wait_condition_id).join(
        agent_runs, agent_runs.c.run_id == agent_operation_waits.c.from_run_id,
    ).where(
        agent_runs.c.start_json["context"]["work_item_id"].astext.in_(affected),
        agent_operation_waits.c.continuation_run_id.is_(None),
    )
    close_waiting_conditions_in_uow(
        connection,
        task_id=task["task_id"],
        wait_condition_ids=waits,
        control_revision=task["control_revision"],
    )


def revise_work_plan(context, request: ReviseWorkPlanRequest):
    connection, task = context.uow.connection, context.task
    check_ordinary_progress(
        task, expected_version=request.expected_version,
        expected_control_revision=request.expected_control_revision,
        allowed_states=("active", "paused"),
        expected_input_validity_revision=request.expected_input_validity_revision,
    )
    items, changes = _review_scope(connection, task, request)
    operations = _read_task_operation_projection(connection, task, None, for_cancellation=True)
    blockers = tuple(
        TaskBlocker(code="writes_unsettled", object_kind="operation", object_id=op.operation_ref.object_id)
        for op in operations if op.owner_kind == "task" and not _settled(op)
    )
    if blockers:
        return command_result(
            context, "blocked", "requirement_current_writes",
            blockers=visible_blockers(context, blockers),
        ), 409

    revision = task["input_validity_revision"] + 1
    declaration_id = uuid4().hex
    change = RequirementChange(
        input_revision=revision,
        previous_goal=read_declaration(connection, task).goal,
        goal=request.goal,
        contract=request.contract,
        summary=request.summary,
        affected_paths=request.affected_paths,
        changes=request.changes,
        previous_declaration_id=task["declaration_id"],
        declaration_id=declaration_id,
        confirmed_by=context.actor.principal.subject_id,
        confirmed_at=connection.scalar(select(func.clock_timestamp())),
    )
    if len(change.model_dump_json().encode("utf-8")) > MAX_RESULT_BYTES:
        raise TaskBoundaryError("work_plan_too_large", status_code=422)

    registered = register_revision_inputs(context, revision=request)
    insert_task_declaration_in_uow(connection, {
        "declaration_id": declaration_id,
        "project_id": task["project_id"],
        "created_by_command_id": context.envelope.command_id,
        "declaration_json": registered.declaration.model_dump(mode="json"),
        "declaration_digest": contract_digest(registered.declaration),
    })
    update_task(context, declaration_id=declaration_id, input_validity_revision=revision)
    inputs, source = validate_initial_input_set(connection, context.task, registered.input_set_ref)
    insert_task_input_in_uow(connection, {
        "task_id": task["task_id"],
        "input_validity_revision": revision,
        "input_set_key": reference_key(task["project_id"], inputs.reference),
        "source_key": reference_key(task["project_id"], source.reference),
    })
    _update_items(context, items, changes, change)
    append_event(
        connection, command_id=context.envelope.command_id, project_id=task["project_id"],
        aggregate_kind="task", aggregate_id=task["task_id"], aggregate_version=context.task["version"],
        event_type="task.requirement_changed", schema_version="requirement-change-r1", payload=change,
    )
    return command_result(context, "input_bound", "task_requirement_changed"), 200
