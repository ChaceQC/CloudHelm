"""只补记停写前已经提交的任务完成。原命令、报告、事件编号保持不变。"""

from contextlib import closing

from sqlalchemy import insert, select, update

from database.commands import get_by_id, lock_and_get, save_result
from database.readiness import DatabaseNotReady
from modules.collaboration.command_support import TaskCommandContext, lock_task_access
from modules.collaboration.control_commands import _completion_command, fence_dependents
from modules.collaboration.facts import load_task_control_facts
from modules.collaboration.records import contract_digest
from modules.collaboration.tables import task_completion_reports, tasks
from modules.identity.actors import actor_for_command
from modules.identity.audit import record_restored_authorization
from modules.identity.tables import audit_records
from modules.integration.git_merge import MergeGitStore
from modules.integration.merge_validity import (
    latest_merged_build_entry, require_merged_build, require_merged_report, task_acceptance_mode,
)
from modules.integration.validity import selected_verification
from modules.sync.events import append_event
from modules.sync.tables import event_log
from modules.workspaces.git_objects import GitObjectStore
from packages.contracts.p0.decision_common import Contract, Identifier
from packages.contracts.p0.identity_contracts import AuthorizationEnvelope
from packages.contracts.p0.task_control_contracts import TaskCompletionReport, decide_completion
from packages.contracts.p1.task_internal import TaskChangedEvent
from packages.contracts.p1.task_requests import CompleteTaskRequest
from packages.contracts.p1.task_results import TaskCommandResult


class CompletionRecord(Contract):
    report: TaskCompletionReport
    authorization: AuthorizationEnvelope
    event_id: Identifier


def completion_record(connection, report):
    envelope = report.completion_command.envelope
    command = get_by_id(connection, envelope.command_id)
    if command is None or command.status_code != 200 or command.envelope != envelope:
        raise DatabaseNotReady("recovery_completion_command_mismatch")
    audit = connection.execute(select(audit_records).where(
        audit_records.c.decision_id == command.authorization_decision_id,
        audit_records.c.outcome == "allowed",
    )).one()
    event = connection.execute(select(event_log).where(
        event_log.c.command_id == envelope.command_id, event_log.c.event_type == "task.completed",
    )).one()
    if (audit.audit_session_id != command.audit_session_id or audit.subject_id != envelope.caller.subject_id
            or audit.caller_kind != envelope.caller.kind or audit.action != envelope.action
            or audit.scope_json != envelope.scope.model_dump(mode="json")
            or audit.target_json != envelope.target.model_dump(mode="json")
            or event.aggregate_id != report.task_id or event.aggregate_version != report.committed_version
            or event.payload["result"] != command.result or command.result["completion_report_id"] != report.report_id):
        raise DatabaseNotReady("recovery_completion_command_mismatch")
    grant = AuthorizationEnvelope(caller=envelope.caller, role=audit.role, scope=envelope.scope,
        target=envelope.target, action=envelope.action, permission_revision=audit.permission_revision,
        policy_revision=audit.policy_revision, resource_revision=audit.resource_revision,
        audit_session_id=audit.audit_session_id, decision_id=audit.decision_id, allowed=True)
    return CompletionRecord(report=report, authorization=grant, event_id=event.event_id)


def _restore_command(connection, record):
    report, grant = record.report, record.authorization
    envelope = report.completion_command.envelope
    if grant.caller.kind != "human" or lock_and_get(connection, envelope) is not None:
        raise DatabaseNotReady("recovery_completion_command_conflict")
    record_restored_authorization(connection, grant, "restored_completion_authorization")
    result = TaskCommandResult(command_id=envelope.command_id, task_id=report.task_id, state="completed",
        outcome="completed", code="task_completed", version=report.committed_version,
        control_revision=report.committed_control_revision, input_validity_revision=report.basis.input_validity_revision,
        completion_report_id=report.report_id)
    save_result(connection, envelope, result, status_code=200, authorization=grant)
    return result


def restore_completion(uow, record, git_root):
    db, report = uow.connection, record.report
    original = report.completion_command
    result = _restore_command(db, record)
    actor = actor_for_command(uow, result.command_id)
    task, authorization = lock_task_access(uow, actor, report.task_id, "task.command")
    context = TaskCommandContext(uow, actor, task, authorization, original.envelope)
    request = CompleteTaskRequest(expected_version=task["version"], expected_control_revision=task["control_revision"],
                                  expected_input_validity_revision=task["input_validity_revision"])
    command, access = _completion_command(context, request)
    facts = load_task_control_facts(db, report.task_id).facts
    if (command != original or facts.basis != report.basis
            or decide_completion(command, facts, access).outcome != "completion_eligible"):
        raise DatabaseNotReady("recovery_completion_basis_mismatch")

    selected = selected_verification(db, task)
    if selected is not None:
        entry = require_merged_report(db, task, selected)
    elif task_acceptance_mode(db, task) == "none":
        merged_entry = latest_merged_build_entry(db, report.task_id)
        if merged_entry is None or merged_entry.build_operation_id is None:
            raise DatabaseNotReady("recovery_completion_git_mismatch")
        entry = require_merged_build(db, task, merged_entry.build_operation_id)
    else:
        raise DatabaseNotReady("recovery_completion_git_mismatch")
    with closing(GitObjectStore(git_root)) as git:
        source = git.register_source(entry.source)
        store = MergeGitStore(git)
        merged = store.query(source, entry.attempt_id)
        commit = report.basis.integrated_source_ref.revision
        # query 会核对提交仍在目标分支历史中，之后还可能有其他任务合入。
        if not merged or merged.apply_state != "applied" or merged.integrated_commit != commit:
            raise DatabaseNotReady("recovery_completion_git_mismatch")

    context.task = db.execute(update(tasks).where(tasks.c.task_id == report.task_id).values(
        version=report.committed_version, control_revision=report.committed_control_revision,
        state="completed", ordinary_progress_closed=True, completion_report_id=report.report_id,
    ).returning(*tasks.c)).mappings().one()
    db.execute(insert(task_completion_reports).values(
        report_id=report.report_id, task_id=report.task_id, command_id=result.command_id,
        report_json=report.model_dump(mode="json"), report_digest=contract_digest(report),
    ))
    fence_dependents(context)
    append_event(db, event_id=record.event_id, command_id=result.command_id, project_id=task["project_id"],
        aggregate_kind="task", aggregate_id=report.task_id, aggregate_version=report.committed_version,
        event_type="task.completed", schema_version="p1-task-event-r1", payload=TaskChangedEvent(result=result))
