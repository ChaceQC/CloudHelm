"""合入后按本轮证据解决返工、接受工作项并申请完成任务。"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from sqlalchemy import select

from database.commands import get_by_id
from database.uow import UnitOfWork, require_transaction
from modules.tasks.autopilot import enqueue_autopilot, progress_blocker
from modules.workspaces.handoff_gates import has_active_handoff
from modules.orchestration.task_app import task_app
from modules.collaboration.completion_facts import read_completion_inputs
from modules.orchestration.development_rework import trigger_auto_rework
from modules.tasks.fact_reads import FactReader
from modules.collaboration.facts import project_task_control_facts
from modules.tasks.guards import read_control_head, read_declaration
from modules.tasks.guards import read_task
from modules.tasks.records import contract_digest
from modules.tasks.rework_records import read_rework_issues, unresolved_rework
from modules.tasks.tables import work_items
from modules.orchestration.integration_resolution import resolve_after_merge
from modules.orchestration.integration_rework import merge_app, short_hash
from modules.integration.human_test_records import read_session
from modules.integration.merge_records import queue_head
from modules.integration.merge_tables import merge_queue
from modules.integration.merge_validity import current_merge_candidates, verified_final, verified_final_build
from modules.integration.workflow_evidence import verified_code_only_merge, workflow_skips_build
from modules.collaboration.rework_sources import human_rework_composition
from modules.integration.validity import selected_verification
from modules.integration.verification import VerificationApplication
from modules.workflow.autopilot import AutopilotContext
from modules.common.outcomes import AutopilotOutcome
from packages.contracts.integration.merge_queue import AdvanceMergeRequest, MergeQueueEntry
from packages.contracts.integration.verification import AcceptVerificationRequest
from packages.contracts.tasks.control import _human_gate_problem
from packages.contracts.tasks.requests import AcceptWorkItemResultRequest, CompleteTaskRequest

_REPO_ROOT = Path(__file__).resolve().parents[2]


def _task_guard(task: Mapping[str, Any]) -> dict[str, int]:
    return {
        "expected_version": task["version"],
        "expected_control_revision": task["control_revision"],
        "expected_input_validity_revision": task["input_validity_revision"],
    }


def _current_task(connection, ctx: AutopilotContext) -> Mapping[str, Any] | AutopilotOutcome:
    task = read_task(connection, ctx.subject_id, for_update=True)
    blocked = progress_blocker(task, ctx.expected_control_revision, ctx.expected_input_validity_revision)
    if blocked is not None:
        return blocked
    if has_active_handoff(connection, ctx.subject_id):
        return AutopilotOutcome("waiting_user", "workspace_handoff_active")
    return task


def trigger_auto_merge_after_final_check(
    ctx: AutopilotContext,
    entry: MergeQueueEntry,
    report_id: str | None = None,
    *,
    build_operation_id: str | None = None,
    skip_build: bool = False,
) -> AutopilotOutcome:
    """队首通过正式验收、构建通过或跳过构建直接合入策略满足时，自动发起合入。"""
    with UnitOfWork(ctx.runtime.control_engine) as uow:
        task = _current_task(uow.connection, ctx)
        if isinstance(task, AutopilotOutcome):
            return task
        head = queue_head(
            uow.connection, entry.project_id, entry.source.source_id, entry.source.target_branch,
        )
        if (head is None or head.entry_id != entry.entry_id
                or head.attempt_id != entry.attempt_id or head.state != "awaiting_evidence"):
            return AutopilotOutcome("waiting_external", "merge_entry_not_head")
        if report_id is not None:
            verified_final(uow.connection, task, head, report_id)
        elif head.acceptance_mode == "none" and build_operation_id is not None:
            verified_final_build(uow.connection, task, head, build_operation_id)
        elif skip_build and head.acceptance_mode == "none" and workflow_skips_build(uow.connection, task):
            verified_code_only_merge(uow.connection, task, head)
        else:
            return AutopilotOutcome("failed", "integration_final_evidence_required")
        request = AdvanceMergeRequest(
            **_task_guard(task),
            attempt_id=head.attempt_id, action="merge", verification_report_id=report_id,
            build_operation_id=None if report_id is not None else build_operation_id,
        )

    merge_app(ctx).advance(
        ctx.actor, head.entry_id, request,
        idempotency_key="auto-merge-" + contract_digest(request)[7:],
    )
    return AutopilotOutcome("waiting_external", "merge_apply_queued")


def _latest_merged_entry(connection, task_id: str) -> MergeQueueEntry | None:
    # 返工已经再次入队时，旧合入记录不能再用于选择报告或完成任务。
    raw = connection.scalar(select(merge_queue.c.record_json).where(
        merge_queue.c.task_id == task_id,
    ).order_by(merge_queue.c.position.desc()).limit(1))
    if raw is None:
        return None
    entry = MergeQueueEntry.model_validate(raw)
    if entry.state != "merged":
        return None
    if entry.verification_report_id or (entry.acceptance_mode == "none" and entry.build_operation_id):
        return entry
    if entry.acceptance_mode == "none" and workflow_skips_build(connection, read_task(connection, task_id)):
        return entry
    return None


def _accept_required_work_items(
    ctx: AutopilotContext,
    entry: MergeQueueEntry,
) -> AutopilotOutcome | None:
    app = task_app(ctx)
    while True:
        with UnitOfWork(ctx.runtime.control_engine) as uow:
            task = _current_task(uow.connection, ctx)
            if isinstance(task, AutopilotOutcome):
                return task
            item = uow.connection.execute(select(work_items).where(
                work_items.c.task_id == ctx.subject_id,
                work_items.c.declaration_id == task["declaration_id"],
                work_items.c.required.is_(True),
                work_items.c.state != "accepted",
            ).order_by(work_items.c.work_item_id).limit(1)).mappings().one_or_none()
            if item is None:
                return None
            reader = FactReader(uow.connection, task["project_id"], ctx.subject_id)
            inputs = read_completion_inputs(reader, task, read_declaration(uow.connection, task))
            if not inputs.current or inputs.merge.attempt_id != entry.attempt_id:
                return AutopilotOutcome("waiting_user", "work_item_acceptance_evidence_not_current")
            by_item = current_merge_candidates(uow.connection, task, entry.candidate)
            candidate = by_item.get(item["work_item_id"])
            if item["state"] != "submitted" or candidate is None:
                return AutopilotOutcome("waiting_user", "required_work_items_unaccepted")
            use_code_merge = entry.verification_report_id is None and entry.build_operation_id is None
            request = AcceptWorkItemResultRequest(
                **_task_guard(task),
                work_item_id=item["work_item_id"],
                expected_work_item_revision=item["revision"],
                expected_candidate_id=candidate.candidate_id,
                report_id=entry.verification_report_id,
                build_operation_id=None if entry.verification_report_id else entry.build_operation_id,
                merge_attempt_id=entry.attempt_id if use_code_merge else None,
                input_set_ref=inputs.input_set.reference,
            )

        accepted = app.accept_work_item(
            ctx.actor, ctx.subject_id, request,
            idempotency_key="auto-accept-wi-" + contract_digest(request)[7:],
        )
        if accepted.status_code != 200:
            return AutopilotOutcome("failed", accepted.body.code)


def _complete_after_merge(ctx: AutopilotContext, *, attempt_id: str | None = None) -> AutopilotOutcome:
    runtime = ctx.runtime
    selection = None
    with UnitOfWork(runtime.control_engine) as uow:
        task = _current_task(uow.connection, ctx)
        if isinstance(task, AutopilotOutcome):
            return task
        entry = _latest_merged_entry(uow.connection, ctx.subject_id)
        if entry is None:
            return AutopilotOutcome("waiting_external", "merge_not_completed")
        if (attempt_id is not None and entry.attempt_id != attempt_id
                or task["rework_base_commit"] and entry.candidate.parent_commit != task["rework_base_commit"]
                or entry.control_revision != task["control_revision"]
                or entry.input_validity_revision != task["input_validity_revision"]):
            return AutopilotOutcome("completed", "integration_attempt_not_current")
        if entry.verification_report_id is not None:
            selected = selected_verification(uow.connection, task)
            if selected is None or not selected.usable or selected.report.report_id != entry.verification_report_id:
                selection = AcceptVerificationRequest(
                    **_task_guard(task),
                    report_id=entry.verification_report_id,
                )

    # 人工复测按已选报告核对输入。阻塞返工解决后，才能接受工作项。
    if selection is not None:
        verifier = VerificationApplication(runtime.engine, runtime.control_engine, _REPO_ROOT)
        verifier.accept(ctx.actor, ctx.subject_id, selection,
                        idempotency_key="auto-select-report-" + contract_digest(selection)[7:])
    if entry.verification_report_id is not None or entry.build_operation_id is not None:
        if stopped := resolve_after_merge(ctx, entry):
            return stopped
    else:
        with UnitOfWork(runtime.control_engine) as uow:
            task = _current_task(uow.connection, ctx)
            if isinstance(task, AutopilotOutcome):
                return task
            if any(issue["severity"] == "blocking" for issue in unresolved_rework(uow.connection, task)):
                return AutopilotOutcome("waiting_user", "rework_unresolved")
    if stopped := _accept_required_work_items(ctx, entry):
        return stopped

    with UnitOfWork(runtime.control_engine) as uow:
        task = _current_task(uow.connection, ctx)
        if isinstance(task, AutopilotOutcome):
            return task
        snapshot = project_task_control_facts(
            uow.connection, task, read_declaration(uow.connection, task), read_control_head(uow.connection, task),
        )
        basis = snapshot.facts.basis
        if basis is None:
            return AutopilotOutcome("waiting_user", "input_not_current")
        if _human_gate_problem(basis.human_test) is not None:
            return AutopilotOutcome("waiting_user", "human_test_required")
        for blocker in snapshot.blockers:
            if blocker.code == "rework_unresolved":
                return AutopilotOutcome("waiting_user", blocker.code)
            if blocker.object_kind == "operation":
                return AutopilotOutcome("waiting_external", blocker.code)
        request = CompleteTaskRequest(**_task_guard(task))

    key = short_hash(f"{entry.attempt_id}:{contract_digest(request)}:{contract_digest(basis)}")
    completed = task_app(ctx).complete(ctx.actor, ctx.subject_id, request, idempotency_key=f"auto-complete-{key}")
    return AutopilotOutcome("completed" if completed.status_code == 200 else "failed", completed.body.code)


def handle_after_merge_applied(ctx: AutopilotContext) -> AutopilotOutcome:
    if (
        ctx.trigger_kind not in {"merge_applied", "merge_cleanup"}
        or ctx.related_object_kind != "merge_attempt"
        or not ctx.related_object_id
    ):
        return AutopilotOutcome("failed", "autopilot_merge_key_unrecognized")
    return _complete_after_merge(ctx, attempt_id=ctx.related_object_id)


def enqueue_after_cleanup_in_uow(uow, client, task, operation_id):
    """合入后仍有预览或验收实例时，每次停止都用原合入命令重新检查完成条件。"""
    if task["cancel_requested_at"] is not None:
        from modules.collaboration.engineering_operations import enqueue_cancellation_if_ready

        enqueue_cancellation_if_ready(uow, client, task)
        return
    if (client is None or task["state"] != "active"
            or task["deleted_at"] is not None or task["ordinary_progress_closed"]):
        return
    merged = _latest_merged_entry(uow.connection, task["task_id"])
    if merged is None:
        return
    return enqueue_autopilot(
        uow,
        client,
        "task.after_merge_applied",
        task["task_id"],
        merged.apply_command_id,
        f"auto-after-merge-{merged.attempt_id}:{operation_id}",
        trigger_kind="merge_cleanup",
        related_object_kind="merge_attempt",
        related_object_id=merged.attempt_id,
    )


def _handle_human_test_rework(ctx: AutopilotContext, *, session_id: str | None = None) -> AutopilotOutcome:
    if session_id is None:
        if ctx.related_object_kind != "human_test_session" or not ctx.related_object_id:
            return AutopilotOutcome("failed", "autopilot_human_test_key_unrecognized")
        session_id = ctx.related_object_id

    with UnitOfWork(ctx.runtime.control_engine) as uow:
        task = _current_task(uow.connection, ctx)
        if isinstance(task, AutopilotOutcome):
            return task
        session = read_session(uow.connection, session_id)
        if session.task_id != ctx.subject_id:
            return AutopilotOutcome("failed", "human_test_not_found")
        if (session.conclusion is None or session.conclusion.conclusion != "changes_requested"
                or session.feedback is None):
            return AutopilotOutcome("completed", "human_test_rework_not_requested")

        issue = next((item for item in read_rework_issues(uow.connection, task)
                      if item.source_kind == "human_test" and item.source_id == session_id), None)
        if issue is None:
            return AutopilotOutcome("failed", "human_test_rework_issue_not_found")

        owners = {issue.work_item_id: issue.owner_session_id}
        if issue.owner_session_id is None:
            composition = human_rework_composition(uow.connection, task, session_id)
            if composition is not None:
                owners = {src.work_item_id: src.owner_session_id for src in composition.sources}
        rows = uow.connection.execute(select(
            work_items.c.work_item_id, work_items.c.owner_session_id, work_items.c.state, work_items.c.blocked_reason,
        ).where(work_items.c.task_id == ctx.subject_id,
                work_items.c.work_item_id.in_([issue.work_item_id, *owners]))).all()
        if any(row.state == "blocked" and row.blocked_reason == "rework_needs_decision" for row in rows):
            return AutopilotOutcome("waiting_user", "auto_rework_limit_reached")
        ready_ids = tuple(row.work_item_id for row in rows if row.state == "ready"
                          and row.owner_session_id and row.owner_session_id == owners.get(row.work_item_id))

    feedback = session.feedback
    details = [f"{label}：{value}" for label, value in (
        ("测试反馈摘要", feedback.summary), ("复现步骤", feedback.steps),
        ("预期结果", feedback.expected), ("实际结果", feedback.actual),
    ) if value]
    # 返工消息有长度上限，长复现步骤不能挤掉预期和实际结果。
    if sum(map(len, details)) > 3500:
        width = 3500 // len(details)
        details = [line if len(line) <= width else line[:width - 1] + "…" for line in details]
    return trigger_auto_rework(
        ctx,
        trigger_id=ctx.dedupe_key,
        reason_title="人工测试未通过，请按测试反馈返工修复",
        details=details,
        target_work_item_ids=ready_ids,
    )


def handle_after_human_test(ctx: AutopilotContext) -> AutopilotOutcome:
    if ctx.trigger_kind == "human_test_rework":
        return _handle_human_test_rework(ctx)
    if ctx.trigger_kind == "human_preview_stopped":
        if ctx.related_object_kind != "preview_environment" or not ctx.related_object_id:
            return AutopilotOutcome("failed", "autopilot_human_test_key_unrecognized")
        from modules.sandboxes.preview_access import read_preview_environment_row

        with UnitOfWork(ctx.runtime.control_engine) as uow:
            env = read_preview_environment_row(uow.connection, ctx.related_object_id)
            session_id = env.human_test_session_id if env is not None else None
            session = read_session(uow.connection, session_id) if session_id else None
        if (
            session is not None
            and session.conclusion is not None
            and session.conclusion.conclusion == "changes_requested"
        ):
            return _handle_human_test_rework(ctx, session_id=session.session_id)
        return _complete_after_merge(ctx)
    if ctx.trigger_kind == "human_test_concluded":
        return _complete_after_merge(ctx)
    return AutopilotOutcome("failed", "autopilot_human_test_key_unrecognized")


def enqueue_after_human_test_in_uow(
    uow: UnitOfWork,
    client: Any,
    task: Mapping[str, Any] | None,
    *,
    session_command_id: str | None,
    dedupe_key: str,
    trigger_kind: str | None = None,
    related_object_kind: str | None = None,
    related_object_id: str | None = None,
) -> str | None:
    """使用同一任务已授权的任务级命令入队 task.after_human_test。"""
    require_transaction(uow.connection)
    if (client is None or task is None or task["deleted_at"] is not None
            or task["state"] != "active"
            or task["ordinary_progress_closed"] or task["cancel_requested_at"] is not None):
        return None
    merged = _latest_merged_entry(uow.connection, task["task_id"])
    if merged is None:
        return None

    source_command_id = None
    for candidate_cmd in (session_command_id, merged.apply_command_id):
        if not candidate_cmd:
            continue
        stored = get_by_id(uow.connection, candidate_cmd)
        if stored is None or not 200 <= stored.status_code < 300:
            continue
        scope = stored.envelope.scope
        if scope.project_id != task["project_id"]:
            continue
        if scope.resource_kind == "task" and scope.resource_id == task["task_id"]:
            source_command_id = candidate_cmd
            break
    if source_command_id is None:
        return None

    return enqueue_autopilot(
        uow,
        client,
        "task.after_human_test",
        task["task_id"],
        source_command_id,
        dedupe_key,
        trigger_kind=trigger_kind,
        related_object_kind=related_object_kind,
        related_object_id=related_object_id,
    )
