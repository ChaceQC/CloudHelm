"""合入和人工复测后，用本次证据逐项解决阻塞任务的返工问题。"""

from database.uow import UnitOfWork
from modules.collaboration.autopilot import task_is_current
from modules.collaboration.errors import TaskBoundaryError
from modules.collaboration.guards import read_task
from modules.collaboration.records import contract_digest
from modules.collaboration.rework import ReworkApplication
from modules.collaboration.rework_records import unresolved_rework
from modules.integration.rework_resolution import current_retest
from modules.workflow.autopilot import AutopilotContext, AutopilotOutcome
from packages.contracts.integration.merge_queue import MergeQueueEntry
from packages.contracts.tasks.rework import ResolveReworkRequest


def resolve_after_merge(ctx: AutopilotContext, entry: MergeQueueEntry) -> AutopilotOutcome | None:
    """审查问题还需要新的独立审查 Run，不能仅凭构建或验收自动关闭。"""
    report_id = entry.verification_report_id
    build_id = entry.build_operation_id if report_id is None else None
    with UnitOfWork(ctx.runtime.control_engine) as uow:
        task = read_task(uow.connection, ctx.subject_id)
        if not task_is_current(task, ctx):
            return AutopilotOutcome("completed", "task_not_current")
        issues = [item for item in unresolved_rework(uow.connection, task) if item["severity"] == "blocking"]
        if not issues:
            return None
        pending = [item for item in issues if item["source_kind"] != "review"]
        if not pending:
            return AutopilotOutcome("waiting_user", "rework_unresolved")
        kind = "human_test" if any(item["source_kind"] == "human_test" for item in pending) else pending[0]["source_kind"]
        try:
            retest = current_retest(uow.connection, task, kind, report_id, build_id)
        except TaskBoundaryError as error:
            if error.code == "rework_human_retest_required":
                return AutopilotOutcome("waiting_user", "human_test_required")
            raise

    app = ReworkApplication(ctx.runtime.engine)
    version = task["version"]
    for issue in pending:
        human = retest and (retest.is_completion_gate or issue["source_kind"] == "human_test")
        request = ResolveReworkRequest(
            expected_version=version, expected_control_revision=task["control_revision"],
            expected_input_validity_revision=task["input_validity_revision"], issue_id=issue["issue_id"],
            verification_report_id=report_id, build_operation_id=build_id,
            human_test_session_id=retest.session_id if human else None,
        )
        try:
            result = app.resolve(ctx.actor, ctx.subject_id, request,
                                 idempotency_key="auto-resolve-" + contract_digest(request)[7:])
        except TaskBoundaryError as error:
            if error.code in {"rework_new_candidate_required", "rework_verification_incomplete"}:
                return AutopilotOutcome("waiting_user", "rework_unresolved")
            raise
        version = result.version
    if len(pending) != len(issues):
        return AutopilotOutcome("waiting_user", "rework_unresolved")
    return None
