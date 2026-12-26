"""登记返工问题，退回责任工作项，并根据新候选的验收结果解决问题。"""

from hashlib import sha256
from uuid import uuid4

from sqlalchemy import func, select

from database.commands import get_by_id, lock_and_get, save_result
from database.uow import UnitOfWork
from modules.collaboration.command_support import TaskCommandContext, lock_task_access, update_task
from modules.collaboration.errors import TaskBoundaryError
from modules.collaboration.guards import require_ordinary_progress, task_resource
from modules.collaboration.rework_records import read_rework_issues, rework_needs_decision, rework_view
from modules.collaboration.tables import work_items
from modules.collaboration.work_dependencies import refresh_work_dependencies
from modules.collaboration.work_item_mutations import update_work_item
from modules.identity.actors import actor_for_command
from modules.integration.rework_resolution import verify_rework_resolution_in_uow
from modules.integration.rework_sources import human_rework_composition, load_feedback_source, load_human_feedback_source
from modules.sync.events import append_event
from modules.sync.tables import event_log
from packages.contracts.identity.auth import CommandEnvelope, CommandIntent, request_digest
from packages.contracts.tasks.rework import (
    REWORK_SCHEMA,
    ReceiveReworkRequest,
    ReworkIssue,
    ReworkReceipt,
    ReworkResolutionEvent,
    ReworkResolutionReceipt,
)
from packages.contracts.tasks.work_items import WorkItemRequirements


def receive_feedback_in_uow(context, *, source_run_id=None, verification_report_id=None, human_session=None):
    """调用方负责检查任务权限和当前版本。"""
    uow, task = context.uow, context.task
    source = (load_human_feedback_source(uow, task, human_session) if human_session is not None else
              load_feedback_source(uow, context.actor, task, source_run_id=source_run_id,
                                   verification_report_id=verification_report_id))
    return record_feedback_in_uow(context, source, human_session=human_session)


def _return_work_item(connection, task, previous, blocking, human_session):
    item = connection.execute(select(work_items).where(
        work_items.c.task_id == task["task_id"], work_items.c.declaration_id == task["declaration_id"],
        work_items.c.work_item_id == blocking[0].work_item_id,
    ).with_for_update()).mappings().one()
    requirements = WorkItemRequirements.model_validate(item["run_requirements_json"])
    assignment = requirements.assignment
    stalled = assignment is not None and rework_needs_decision(
        connection, task, previous, blocking, assignment.rework_limit)
    updated = requirements.model_copy(update={"submitted_candidate_id": None})
    if human_session and assignment:
        updated = updated.model_copy(update={
            "assignment": assignment.model_copy(update={"base_commit": blocking[0].candidate_commit}),
            "dependency_candidates": {},
        })
    update_work_item(connection, task, item, state="blocked" if stalled else "ready", required=True,
        blocked_reason="rework_needs_decision" if stalled else None,
        accepted_input_set_key=None, acceptance_evidence_key=None,
        run_requirements_json=updated.model_dump(mode="json"))
    if assignment is None:
        return
    if human_session and assignment.key == "integration":
        composition = human_rework_composition(connection, task, human_session.session_id)
        if composition is None or composition.candidate_id != requirements.submitted_candidate_id:
            raise TaskBoundaryError("rework_source_work_item_unavailable")
        # 人工反馈记在集成项，参与本轮的开发项按依赖顺序重提。
        sources = connection.execute(select(work_items).where(
            work_items.c.task_id == task["task_id"],
            work_items.c.work_item_id.in_([src.work_item_id for src in composition.sources]),
            work_items.c.state.in_(("submitted", "accepted")),
        ).with_for_update()).mappings()
        for source in sources:
            plan = WorkItemRequirements.model_validate(source["run_requirements_json"])
            plan = plan.model_copy(update={
                "assignment": plan.assignment.model_copy(update={"base_commit": blocking[0].candidate_commit}),
                "submitted_candidate_id": None, "dependency_candidates": {},
            })
            update_work_item(connection, task, source, state="ready",
                accepted_input_set_key=None, acceptance_evidence_key=None,
                run_requirements_json=plan.model_dump(mode="json"))
    refresh_work_dependencies(connection, task["task_id"])


def record_feedback_in_uow(context, source, *, human_session=None):
    """同一次检查可能需要多个工作项分别修复，按来源、工作项和问题序号去重。"""
    uow, task = context.uow, context.task
    previous = read_rework_issues(uow.connection, task)
    existing_ids = {issue.issue_id for issue in previous}
    common = {key: source[key] for key in (
        "source_id", "source_kind", "candidate_id", "candidate_commit", "source_input_set_ref",
        "evidence_refs", "work_item_id", "owner_session_id", "control_revision", "input_validity_revision")}
    issues = []
    for index, finding in enumerate(source["issues"]):
        identity = f"{source['source_kind']}:{source['source_id']}:{index}"
        if source["source_kind"] == "integration":
            identity += ":" + source["work_item_id"]
        issue_id = "rework-issue-" + sha256(identity.encode("utf-8")).hexdigest()
        recurrence = tuple(issue.issue_id for issue in previous
            if issue.work_item_id == source["work_item_id"] and issue.fingerprint == finding["fingerprint"]
            and issue.source_id != source["source_id"])
        issues.append(ReworkIssue(**{**common, **finding, "issue_id": issue_id,
            "task_id": task["task_id"], "previous_issue_ids": recurrence}))
    new = [issue for issue in issues if issue.issue_id not in existing_ids]
    if len(previous) + len(new) > 128:
        raise TaskBoundaryError("rework_projection_scope_too_large")
    if new:
        blocking = [issue for issue in new if issue.severity == "blocking"]
        if blocking:
            _return_work_item(uow.connection, task, previous, blocking, human_session)
        if human_session and blocking:
            update_task(context, rework_base_commit=blocking[0].candidate_commit)
        else:
            update_task(context)
        for issue in new:
            append_event(uow.connection, command_id=context.envelope.command_id,
                project_id=task["project_id"], aggregate_kind="rework_issue", aggregate_id=issue.issue_id,
                aggregate_version=1, event_type="rework.issue_received", schema_version=REWORK_SCHEMA,
                event_id=issue.issue_id, payload=issue)
    return ReworkReceipt(command_id=context.envelope.command_id, task_id=task["task_id"],
        version=context.task["version"], source_id=source["source_id"],
        issue_ids=tuple(issue.issue_id for issue in issues), work_item_id=source["work_item_id"],
        owner_session_id=source["owner_session_id"])


def receive_run_feedback_in_uow(uow, run_id, source_command_id):
    """Join the Run result transaction, so a crash cannot lose the developer notification."""
    from modules.agent_runtime.tables import agent_sessions, agent_runs

    task_id = uow.connection.scalar(select(agent_sessions.c.task_id).join(agent_runs).where(
        agent_runs.c.run_id == run_id))
    actor = actor_for_command(uow, source_command_id)
    task, authorization = lock_task_access(uow, actor, task_id, "task.command")
    require_ordinary_progress(uow.connection, task_id, expected_version=task["version"],
        expected_control_revision=task["control_revision"],
        expected_input_validity_revision=task["input_validity_revision"])
    context = TaskCommandContext(uow, actor, task, authorization,
                                 get_by_id(uow.connection, source_command_id).envelope)
    return receive_feedback_in_uow(context, source_run_id=run_id)


class ReworkApplication:
    def __init__(self, engine):
        self.engine = engine

    def _prepare(self, uow, actor, task_id, request, key):
        task, authorization = lock_task_access(uow, actor, task_id, "task.command")
        resource = task_resource(task)
        schema = REWORK_SCHEMA + ("-receive" if isinstance(request, ReceiveReworkRequest) else "-resolve")
        intent = CommandIntent(request_schema_revision=schema, caller=actor.principal,
            scope=resource.scope, target=resource.target_scope, action="task.command",
            expected_resource_revision=request.expected_version)
        command = CommandEnvelope(**intent.model_dump(), command_id=uuid4().hex, idempotency_key=key,
                                   request_digest=request_digest(intent, request))
        context = TaskCommandContext(uow, actor, task, authorization, command)
        return context, lock_and_get(uow.connection, command)

    def receive(self, actor, task_id, request, *, idempotency_key):
        with UnitOfWork(self.engine) as uow:
            context, existing = self._prepare(uow, actor, task_id, request, idempotency_key)
            if existing is not None:
                return ReworkReceipt.model_validate(existing.result)
            require_ordinary_progress(uow.connection, task_id, expected_version=request.expected_version,
                expected_control_revision=request.expected_control_revision,
                expected_input_validity_revision=request.expected_input_validity_revision)
            result = receive_feedback_in_uow(context, source_run_id=request.source_run_id,
                                            verification_report_id=request.verification_report_id)
            save_result(uow.connection, context.envelope, result, status_code=200,
                        authorization=context.authorization.envelope)
            return result

    def resolve(self, actor, task_id, request, *, idempotency_key):
        with UnitOfWork(self.engine) as uow:
            context, existing = self._prepare(uow, actor, task_id, request, idempotency_key)
            if existing is not None:
                return ReworkResolutionReceipt.model_validate(existing.result)
            require_ordinary_progress(uow.connection, task_id, expected_version=request.expected_version,
                expected_control_revision=request.expected_control_revision,
                expected_input_validity_revision=request.expected_input_validity_revision)
            issue = next((issue for issue in read_rework_issues(uow.connection, context.task)
                          if issue.issue_id == request.issue_id), None)
            if issue is None:
                raise TaskBoundaryError("rework_issue_not_found", status_code=404)
            resolution = verify_rework_resolution_in_uow(uow, actor, context.task, issue, request)
            revision = uow.connection.scalar(select(func.max(event_log.c.aggregate_version)).where(
                event_log.c.aggregate_kind == "rework_issue", event_log.c.aggregate_id == issue.issue_id)) + 1
            update_task(context)
            append_event(uow.connection, command_id=context.envelope.command_id,
                project_id=context.task["project_id"], aggregate_kind="rework_issue", aggregate_id=issue.issue_id,
                aggregate_version=revision, event_type="rework.issue_resolved", schema_version=REWORK_SCHEMA,
                payload=ReworkResolutionEvent(issue_id=issue.issue_id, resolution=resolution))
            result = ReworkResolutionReceipt(command_id=context.envelope.command_id, task_id=task_id,
                version=context.task["version"], issue_id=issue.issue_id, resolution=resolution)
            save_result(uow.connection, context.envelope, result, status_code=200,
                        authorization=context.authorization.envelope)
            return result

    def query(self, actor, task_id):
        with UnitOfWork(self.engine) as uow:
            task, _ = lock_task_access(uow, actor, task_id, "resource.read")
            return rework_view(uow.connection, task)
