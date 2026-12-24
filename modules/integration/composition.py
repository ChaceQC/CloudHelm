"""保存用户选定的开发候选。运行时和合入时都核对原选择。"""

from sqlalchemy import select, update

from modules.collaboration.command_support import TaskCommandContext, command_result, update_task
from modules.collaboration.errors import TaskBoundaryError
from modules.collaboration.facts import read_declaration
from modules.collaboration.guards import check_ordinary_progress, task_resource
from modules.collaboration.records import contract_digest
from modules.collaboration.tables import work_items
from modules.collaboration.work_dependencies import current_submissions
from modules.collaboration.writable_paths import assigned_paths, is_path_allowed, read_writable_policy
from modules.identity.authorization import authorize_current
from modules.sync.events import append_event
from modules.sync.tables import event_log
from modules.workflow.engineering_enqueuers import engineering_enqueuer
from modules.workspaces.commands import _create
from modules.workspaces.operations import current_engineering_input, pending_workspace_operations
from modules.workspaces.tables import workspaces
from packages.contracts.p1.task_results import TaskBlocker
from packages.contracts.p1.workspace_requests import CreateWorkspaceRequest
from packages.contracts.p2.composition import CompositionSource, CompositionView
from packages.contracts.p2.work_item_run import WorkItemRequirements


SCHEMA = "p3-composition-r1"


def latest_composition(connection, task, *, candidate_id=None):
    query = select(event_log.c.payload).where(
        event_log.c.project_id == task["project_id"], event_log.c.aggregate_id == task["task_id"],
        event_log.c.schema_version == SCHEMA)
    if candidate_id is not None:
        query = query.where(event_log.c.payload["candidate_id"].astext == candidate_id)
    raw = connection.scalar(query.order_by(event_log.c.aggregate_version.desc()).limit(1))
    return CompositionView.model_validate(raw) if raw else None


def record_composition(connection, task, view):
    append_event(connection, command_id=view.command_id, project_id=view.project_id, aggregate_kind="task",
        aggregate_id=view.task_id, aggregate_version=task["version"], schema_version=SCHEMA,
        event_type="task.composition_" + view.state, payload=view,
        event_id=view.operation_id if view.state == "queued" else view.operation_id + "-result")


def current_selection(connection, task, candidate_ids):
    """只使用列出的候选，绝不把任务里较新的提交自动换进来。"""
    from .developer_candidate import read_developer_candidate

    rows = connection.execute(select(work_items).where(work_items.c.task_id == task["task_id"],
        work_items.c.declaration_id == task["declaration_id"], work_items.c.state != "cancelled")).mappings()
    items = {}
    for row in rows:
        spec = WorkItemRequirements.model_validate(row["run_requirements_json"])
        if spec.assignment and not spec.assignment.transferred_to:
            items[spec.assignment.key] = row, spec
    if "integration" not in items:
        raise TaskBoundaryError("composition_sources_missing")
    integration, plan = items["integration"]
    needed = plan.assignment.depends_on
    submitted = current_submissions(spec for _, spec in items.values())
    missing = tuple(key for key in needed if key not in submitted or key not in candidate_ids)
    if missing:
        raise TaskBoundaryError("composition_sources_missing", object_ids=missing)
    if set(candidate_ids) != set(needed) or any(submitted[key] != candidate_ids[key] for key in needed):
        raise TaskBoundaryError("composition_inputs_changed")
    project_globs, _ = read_writable_policy(connection, task["project_id"], read_declaration(connection, task))
    sources, selections = [], {}
    for key in needed:
        row, spec = items[key]
        data = spec.assignment
        writable = assigned_paths(project_globs, data)
        snapshot, source, input_ref = read_developer_candidate(connection, task, candidate_ids[key])
        if (snapshot.binding.work_item_id != row["work_item_id"] or row["state"] not in ("submitted", "accepted")
                or snapshot.parent_commit != plan.assignment.base_commit or data.base_commit != snapshot.parent_commit
                or data.contract_revision != plan.assignment.contract_revision and
                spec.continued_through != task["input_validity_revision"]):
            raise TaskBoundaryError("composition_inputs_changed")
        sources.append(CompositionSource(key=key, work_item_id=row["work_item_id"],
            workspace_id=snapshot.binding.workspace_id, owner_session_id=row["owner_session_id"],
            candidate_id=snapshot.candidate_id, candidate_commit=snapshot.candidate_commit,
            plan_revision=data.plan_revision, contract_revision=data.contract_revision, writable_globs=writable))
        selections[key] = snapshot, writable
    return integration, plan, tuple(sources), selections, source, input_ref


def select_composition(context, request, client):
    uow, task = context.uow, context.task
    check_ordinary_progress(task, expected_version=request.expected_version,
        expected_control_revision=request.expected_control_revision,
        expected_input_validity_revision=request.expected_input_validity_revision)
    previous = latest_composition(uow.connection, task)
    if previous and previous.state == "queued":
        raise TaskBoundaryError("composition_pending")
    try:
        row, plan, sources, _, _, input_ref = current_selection(uow.connection, task, request.candidate_ids)
    except TaskBoundaryError as error:
        if error.code != "composition_sources_missing":
            raise
        missing = tuple(TaskBlocker(code=error.code, object_kind="assignment", object_id=key)
                        for key in error.object_ids)
        return command_result(context, "blocked", error.code, blockers=missing), 409
    if row["state"] == "accepted":
        raise TaskBoundaryError("workspace_work_item_closed")
    if previous and previous.state == "ready" and previous.sources == sources and (
            previous.candidate_id == plan.submitted_candidate_id):
        return command_result(context, "ready", "composition_ready",
                              workflow_id="engineering-" + previous.operation_id), 200
    if pending_workspace_operations(uow.connection, task["task_id"]):
        raise TaskBoundaryError("workspace_operation_pending")
    workspace_id = uow.connection.scalar(select(workspaces.c.workspace_id).where(
        workspaces.c.work_item_id == row["work_item_id"]))
    if workspace_id is None:
        grant = authorize_current(uow, context.actor, task_resource(task), "workspace.write")
        creation = TaskCommandContext(uow, context.actor, task, grant, context.envelope)
        checkout = CreateWorkspaceRequest(expected_version=task["version"], input_set_ref=input_ref,
            expected_control_revision=task["control_revision"], expected_input_validity_revision=task["input_validity_revision"])
        result, _ = _create(creation, checkout, current_engineering_input(uow.connection, task, input_ref), work_item=row)
        context.task, workspace_id = creation.task, result.workspace_id
    else:
        update_task(context)
    operation_id = "compose-" + context.envelope.command_id
    selection = CompositionView(operation_id=operation_id, command_id=context.envelope.command_id,
        project_id=task["project_id"], task_id=task["task_id"], version=context.task["version"],
        control_revision=task["control_revision"], input_validity_revision=task["input_validity_revision"],
        input_set_ref=input_ref, contract_revision=plan.assignment.contract_revision,
        base_commit=plan.assignment.base_commit, work_item_id=row["work_item_id"], workspace_id=workspace_id,
        sources=sources, state="queued", code="composition_queued")
    selected = plan.model_copy(update={"dependency_candidates": request.candidate_ids, "submitted_candidate_id": None})
    uow.connection.execute(update(work_items).where(work_items.c.work_item_id == row["work_item_id"]).values(
        revision=row["revision"] + 1, state="ready", blocked_reason=None,
        run_requirements_json=selected.model_dump(mode="json")))
    record_composition(uow.connection, context.task, selection)
    workflow_id = engineering_enqueuer(client, "composition")(uow, operation_id, selection.command_id,
        operation_id, selection.version, contract_digest(selection))
    return command_result(context, "planned", selection.code, workflow_id=workflow_id), 202


def require_composition_workspace(connection, task, binding, command_id, *, path=None):
    plan = latest_composition(connection, task)
    if (plan is None or plan.state != "queued" or command_id != plan.command_id
            or binding.workspace_id != plan.workspace_id or binding.work_item_id != plan.work_item_id
            or task["input_validity_revision"] != plan.input_validity_revision):
        raise TaskBoundaryError("composition_workspace_mismatch")
    inputs = {item.key: item.candidate_id for item in plan.sources}
    if current_selection(connection, task, inputs)[2] != plan.sources:
        raise TaskBoundaryError("composition_inputs_changed")
    if path is not None:
        _, protected_globs = read_writable_policy(connection, task["project_id"], read_declaration(connection, task))
        if not any(is_path_allowed(path, source.writable_globs, protected_globs) for source in plan.sources):
            raise TaskBoundaryError("workspace_path_not_assigned")
