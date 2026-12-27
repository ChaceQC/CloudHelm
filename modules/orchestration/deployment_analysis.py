"""按项目登记只读部署分析，源码、环境和预算由分析记录指定。"""

from uuid import uuid4

from sqlalchemy import insert, select, update

from database.commands import lock_and_get, save_result
from database.readiness import assert_runtime_ready
from database.uow import UnitOfWork, require_transaction
from modules.agent_runtime.deployment import safe_deployment_text
from modules.orchestration.deployment_results import check_selection
from modules.agent_runtime.session_store import update_agent_run_analysis_state_in_uow
from modules.agent_runtime.tables import agent_runs, agent_sessions
from modules.agent_runtime.task_run_detail import query_agent_run_in_uow
from modules.common.errors import TaskBoundaryError
from modules.tasks.records import read_registered_reference
from modules.tasks.tables import task_reference_records
from modules.identity.actors import AuthoritativeResource
from modules.identity.authorization import authorize_current
from modules.compose.deployment_inventory import restricted_path
from modules.projects.deployment_store import (
    insert_deployment_analysis_in_uow,
    update_deployment_analysis_result_in_uow,
)
from modules.projects.deployment_tables import deployment_adoptions, deployment_analyses
from modules.repositories.commands import current_project_access
from modules.repositories.producer import source_import_producer_id
from modules.repositories.receipts import latest_registered_import_row, read_source_registration
from modules.sync.events import append_event
from packages.contracts.common.primitives import Contract, Identifier
from packages.contracts.common.references import EngineeringRef
from packages.contracts.identity.auth import CommandEnvelope, CommandIntent, request_digest
from packages.contracts.projects.deployment_analysis import (
    AnalysisDetail,
    AnalysisList,
    AnalysisStarted,
    AnalysisSummary,
    DeploymentAdoption,
)
from packages.contracts.tasks.requests import TaskBudget


class _CancelAnalysis(Contract):
    analysis_id: Identifier


def project_command(uow, actor, project_id, body, key, schema, *, write=False):
    resource, decision = current_project_access(uow, actor, project_id)
    if write:
        authorize_current(uow, actor, resource, "task.command")
        authorize_current(uow, actor, resource, "workspace.write")
    intent = CommandIntent(request_schema_revision=schema, caller=actor.principal,
        scope=resource.scope, target=resource.target_scope, action="project.manage",
        expected_resource_revision=getattr(body, "expected_project_revision", 0))
    envelope = CommandEnvelope(**intent.model_dump(), command_id=uuid4().hex, idempotency_key=key,
                               request_digest=request_digest(intent, body))
    return decision.envelope, envelope, lock_and_get(uow.connection, envelope)


def registered_source(db, project_id, ref=None):
    target_repo = ref.object_id if ref is not None else None
    row = latest_registered_import_row(db, project_id, repository_id=target_repo)
    registration = read_source_registration(db, row) if row else None
    if registration is None:
        raise TaskBoundaryError("source_import_not_registered")
    producer = source_import_producer_id(registration.source_record.registered_by_command_id)
    if ref is not None:
        if (ref.kind != "source" or ref.object_id != registration.source_ref.object_id
                or read_registered_reference(db, project_id, ref).source_id != producer):
            raise TaskBoundaryError("source_commit_not_registered", status_code=404)
    return registration.source_record.source, producer


def authorize_analysis(uow, actor, analysis_id):
    """首次入队和运行中按原命令重新核对授权及所选资料。"""
    db, project_id = uow.connection, actor.source_scope.project_id
    resource = AuthoritativeResource(project_id, "project", project_id)
    decision = authorize_current(uow, actor, resource, "project.manage")
    authorize_current(uow, actor, resource, "resource.read")
    a = deployment_analyses.c
    row = db.execute(select(deployment_analyses).where(
        a.project_id == project_id, a.analysis_id == analysis_id, a.command_id == actor.command_id,
    ).with_for_update()).mappings().one_or_none()
    if row is None:
        raise TaskBoundaryError("deployment_analysis_not_found", status_code=404)
    source, _ = registered_source(db, project_id, EngineeringRef.model_validate(row["source_ref_json"]))
    check_selection(db, project_id, row["binding_id"], row["result_id"])
    return {**row, "source": source}, decision


def start_analysis(agents, actor, project_id, body, key):
    if restricted_path(body.app_directory) or safe_deployment_text(body.reason) != body.reason:
        raise TaskBoundaryError("deployment_sensitive_content", status_code=422)
    with UnitOfWork(agents.engine) as uow:
        db = uow.connection
        auth, command, previous = project_command(uow, actor, project_id, body, key, "deployment-analysis-r2")
        if previous:
            return AnalysisStarted.model_validate(previous.result)
        assert_runtime_ready(db, role=agents.runtime_role)
        result = AnalysisStarted(analysis_id="analysis-" + command.command_id,
                                 run_id="agent-run-" + command.command_id,
                                 binding_id=body.binding_id, result_id=body.result_id)
        save_result(db, command, result, status_code=202, authorization=auth)
        insert_deployment_analysis_in_uow(db, {
            **result.model_dump(exclude={"run_id"}),
            "command_id": command.command_id, "budget_amount": body.budget.amount, "budget_currency": body.budget.currency,
            "source_ref_json": body.source_ref.model_dump(mode="json"), "project_id": project_id,
            "app_directory": body.app_directory, "reason": body.reason, "created_by": actor.principal.subject_id,
        })
        agents.queue_readonly_run_in_uow(uow, command.command_id, body, analysis_id=result.analysis_id)
        append_event(db, command_id=command.command_id, project_id=project_id, aggregate_kind="deployment_analysis",
            aggregate_id=result.analysis_id, aggregate_version=1, event_type="project.deployment_analysis_requested",
            schema_version="deployment-analysis-r2", payload=result)
        return result


def _summaries(project_id):
    a, r = deployment_analyses.c, agent_runs.c
    return select(a.analysis_id, r.run_id, a.source_ref_json.label("source_ref"), a.app_directory,
        a.reason, a.created_at, r.state, r.cancel_requested_at, a.binding_id, a.result_id
    ).select_from(deployment_analyses.join(agent_sessions).join(agent_runs)).where(
        a.project_id == project_id, r.source_command_id == a.command_id)


def cancel_analysis(engine, actor, project_id, analysis_id, key):
    with UnitOfWork(engine) as uow:
        db = uow.connection
        auth, command, previous = project_command(
            uow, actor, project_id, _CancelAnalysis(analysis_id=analysis_id), key, "deployment-analysis-cancel-r1")
        if previous:
            return AnalysisStarted.model_validate(previous.result)
        row = db.execute(_summaries(project_id).where(
            deployment_analyses.c.analysis_id == analysis_id).with_for_update()).one_or_none()
        if row is None:
            raise TaskBoundaryError("deployment_analysis_not_found", status_code=404)
        if row.state not in {"queued", "running"}:
            raise TaskBoundaryError("agent_run_already_finished")
        result = AnalysisStarted(analysis_id=analysis_id, run_id=row.run_id,
                                 binding_id=row.binding_id, result_id=row.result_id)
        save_result(db, command, result, status_code=202, authorization=auth)
        if row.cancel_requested_at is None:
            update_agent_run_analysis_state_in_uow(
                db,
                run_id=row.run_id,
                cancel_reason="用户取消部署分析",
            )
            append_event(db, command_id=command.command_id, project_id=project_id,
                aggregate_kind="deployment_analysis", aggregate_id=analysis_id, aggregate_version=2,
                event_type="project.deployment_analysis_cancel_requested",
                schema_version="deployment-analysis-cancel-r1", payload=result)
        return result


def analyses(engine, actor, project_id):
    with UnitOfWork(engine) as uow:
        current_project_access(uow, actor, project_id)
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
            .add_columns(a.handoff_json.label("handoff"), a.budget_amount, a.budget_currency)).mappings().one_or_none()
        if row is None:
            raise TaskBoundaryError("deployment_analysis_not_found", status_code=404)
        run = query_agent_run_in_uow(uow, None, row["run_id"], analysis_id=analysis_id)
        values = dict(row)
        budget = TaskBudget(amount=values.pop("budget_amount"), currency=values.pop("budget_currency"))
        return AnalysisDetail(**values, run=run, budget=budget, adoption=read_adoption(uow.connection, analysis_id))
