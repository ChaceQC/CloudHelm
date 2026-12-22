"""按项目登记只读部署分析，进度与费用取自原任务和 Run。"""

from typing import Literal
from uuid import uuid4

from sqlalchemy import insert, select

from database.commands import lock_and_get, save_result
from database.readiness import assert_runtime_ready
from database.uow import UnitOfWork
from modules.agent_runtime.deployment import safe_deployment_text
from modules.agent_runtime.tables import agent_runs
from modules.agent_runtime.task_run_detail import query_agent_run_in_uow
from modules.collaboration.command_support import (
    TaskCommandContext, command_result, lock_task_access, record_event, update_task,
)
from modules.collaboration.errors import TaskBoundaryError
from modules.collaboration.facts import read_declaration
from modules.collaboration.guards import task_resource
from modules.collaboration.project_inputs import ANALYSIS_CHECKS, create_bound_task
from modules.collaboration.records import read_registered_reference
from modules.collaboration.tables import task_reference_records, work_items
from modules.identity.authorization import authorize_current
from modules.projects.deployment_inventory import restricted_path
from modules.projects.deployment_tables import deployment_adoptions, deployment_analyses
from modules.projects.source_commands import current_project_access
from modules.projects.source_import_tables import project_source_imports
from modules.projects.source_producer import source_import_producer_id
from modules.projects.source_receipts import read_source_registration
from modules.sync.events import append_event
from modules.sync.tables import event_log
from packages.contracts.p0.identity_contracts import CommandEnvelope, CommandIntent, request_digest
from packages.contracts.p2.deployment_analysis import (
    AnalysisDetail, AnalysisList, AnalysisStarted, AnalysisSummary, DeploymentAdoption,
)
from packages.contracts.p2.task_agent import StartTaskAgentRequest


class _PlannerRun(StartTaskAgentRequest):
    role: Literal["deployment_planner"] = "deployment_planner"


def project_command(uow, actor, project_id, body, key, schema, *, write=False):
    resource, decision = current_project_access(uow, actor, project_id)
    authorize_current(uow, actor, resource, "operation.query")
    authorize_current(uow, actor, resource, "task.command")
    if write:
        authorize_current(uow, actor, resource, "workspace.write")
    intent = CommandIntent(request_schema_revision=schema, caller=actor.principal,
        scope=resource.scope, target=resource.target_scope, action="project.manage",
        expected_resource_revision=getattr(body, "expected_project_revision", 0))
    envelope = CommandEnvelope(**intent.model_dump(), command_id=uuid4().hex, idempotency_key=key,
                               request_digest=request_digest(intent, body))
    return decision.envelope, envelope, lock_and_get(uow.connection, envelope)


def registered_source(db, project_id, ref=None):
    row = db.execute(select(project_source_imports).where(project_source_imports.c.project_id == project_id,
        project_source_imports.c.failure_code.is_(None))).mappings().one_or_none()
    registration = read_source_registration(db, row) if row else None
    if registration is None:
        raise TaskBoundaryError("source_import_not_registered")
    producer = source_import_producer_id(row["command_id"])
    if ref is not None:
        if (ref.kind != "source" or ref.object_id != registration.source_ref.object_id
                or read_registered_reference(db, project_id, ref).source_id != producer):
            raise TaskBoundaryError("source_commit_not_registered", status_code=404)
    return registration.source_record.source, producer


def start_analysis(agents, actor, project_id, body, key):
    if restricted_path(body.app_directory) or safe_deployment_text(body.reason) != body.reason:
        raise TaskBoundaryError("deployment_sensitive_content", status_code=422)
    with UnitOfWork(agents.engine) as uow:
        db = uow.connection
        auth, command, previous = project_command(uow, actor, project_id, body, key, "deployment-analysis-r1")
        if previous:
            return AnalysisStarted.model_validate(previous.result)
        assert_runtime_ready(db, role=agents.runtime_role)
        registered_source(db, project_id, body.source_ref)
        from modules.agent_runtime.deployment_results import check_selection

        check_selection(db, project_id, body.binding_id, body.result_id)
        goal = f"分析 {body.app_directory} 的部署要求。{body.reason}"
        bound = create_bound_task(uow, actor, project_id, auth.resource_revision, command.command_id,
            body.source_ref, ANALYSIS_CHECKS, title="分析部署要求", goal=goal, budget=body.budget)
        task_id = bound.task.task_id
        task, decision = lock_task_access(uow, actor, task_id, "task.command")
        resource = task_resource(task)
        intent = CommandIntent(request_schema_revision="deployment-run-r1", caller=actor.principal,
            scope=resource.scope, target=resource.target_scope, action="task.command",
            expected_resource_revision=task["version"])
        run_command = CommandEnvelope(**intent.model_dump(), command_id=uuid4().hex,
            idempotency_key="planner-" + command.command_id, request_digest=request_digest(intent, body))
        context = TaskCommandContext(uow, actor, task, decision, run_command)
        update_task(context, state="active")
        item_id = "analysis-item-" + command.command_id
        db.execute(insert(work_items).values(work_item_id=item_id, task_id=task_id,
            declaration_id=task["declaration_id"], state="ready", goal=goal))
        result = AnalysisStarted(analysis_id="analysis-" + command.command_id, task_id=task_id,
                                 run_id="agent-run-" + run_command.command_id,
                                 binding_id=body.binding_id, result_id=body.result_id)
        db.execute(insert(deployment_analyses).values(**result.model_dump(exclude={"binding_id", "result_id"}), work_item_id=item_id,
            source_ref_json=body.source_ref.model_dump(mode="json"), project_id=project_id,
            app_directory=body.app_directory, reason=body.reason, created_by=actor.principal.subject_id))
        record_event(context, command_result(context, "started", "task_started"), "task.started")
        agents.queue_run_in_uow(context, _PlannerRun(work_item_id=item_id, expected_version=context.task["version"],
            expected_control_revision=task["control_revision"], expected_input_validity_revision=task["input_validity_revision"],
            model_config_id=body.model_config_id, model_name=body.model_name, max_output_tokens=body.max_output_tokens))
        save_result(db, command, result, status_code=202, authorization=auth)
        append_event(db, command_id=command.command_id, project_id=project_id, aggregate_kind="deployment_analysis",
            aggregate_id=result.analysis_id, aggregate_version=1, event_type="project.deployment_analysis_requested",
            schema_version="deployment-analysis-r1", payload=result)
        return result


def _summaries(project_id):
    a = deployment_analyses.c
    e = event_log.c
    return select(a.analysis_id, a.task_id, a.run_id, a.source_ref_json.label("source_ref"), a.app_directory,
        a.reason, a.created_at, agent_runs.c.state, e.payload["binding_id"].astext.label("binding_id"),
        e.payload["result_id"].astext.label("result_id")).select_from(deployment_analyses.join(agent_runs).join(
            event_log, (e.project_id == a.project_id) & (e.aggregate_id == a.analysis_id)
            & (e.event_type == "project.deployment_analysis_requested"))).where(a.project_id == project_id)


def analyses(engine, actor, project_id):
    with UnitOfWork(engine) as uow:
        resource, _ = current_project_access(uow, actor, project_id)
        authorize_current(uow, actor, resource, "operation.query")
        _, producer = registered_source(uow.connection, project_id)
        refs = task_reference_records.c
        sources = uow.connection.scalars(select(refs.record_json["reference"]).where(
            refs.project_id == project_id, refs.source_id == producer, refs.reference_kind == "source",
        ).order_by(refs.registered_at.desc()).limit(128))
        rows = uow.connection.execute(_summaries(project_id).order_by(deployment_analyses.c.created_at.desc()).limit(50))
        return AnalysisList(items=tuple(AnalysisSummary(**row) for row in rows.mappings()), sources=tuple(sources))


def read_adoption(db, analysis_id):
    a = deployment_adoptions.c
    row = db.execute(select(a.adoption_id, a.analysis_id, a.decision, a.selected_paths_json.label("selected_paths"),
        a.task_id, a.work_item_id).where(a.analysis_id == analysis_id)).mappings().one_or_none()
    return DeploymentAdoption(**row) if row else None


def analysis_detail(engine, actor, project_id, analysis_id):
    with UnitOfWork(engine) as uow:
        current_project_access(uow, actor, project_id)
        a = deployment_analyses.c
        row = uow.connection.execute(_summaries(project_id).where(a.analysis_id == analysis_id)
            .add_columns(a.handoff_json.label("handoff"))).mappings().one_or_none()
        if row is None:
            raise TaskBoundaryError("deployment_analysis_not_found", status_code=404)
        task, _ = lock_task_access(uow, actor, row["task_id"], "resource.read")
        authorize_current(uow, actor, task_resource(task), "operation.query")
        run = query_agent_run_in_uow(uow, task, row["run_id"])
        return AnalysisDetail(**row, run=run, task_state=task["state"], version=task["version"],
            control_revision=task["control_revision"], input_validity_revision=task["input_validity_revision"],
            completion_report_id=task["completion_report_id"], budget=read_declaration(uow.connection, task).budget,
            adoption=read_adoption(uow.connection, analysis_id))
