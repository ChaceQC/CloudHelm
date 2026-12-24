"""自动推进最终构建/验收后的合入、工作项接受与任务完成。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from sqlalchemy import select

from database.commands import get_by_id
from database.uow import UnitOfWork, require_transaction
from modules.agent_runtime.autopilot_handlers import _has_active_handoff, _task_app, _task_is_current
from modules.collaboration.errors import TaskBoundaryError
from modules.collaboration.facts import project_task_control_facts, read_control_head, read_declaration
from modules.collaboration.records import read_registered_reference
from modules.collaboration.rework_records import read_rework_issues
from modules.collaboration.tables import tasks, work_items
from modules.integration.autopilot_rework import merge_app, short_hash, trigger_auto_rework
from modules.integration.human_test_records import read_session
from modules.integration.merge_records import entry_for_attempt, queue_head
from modules.integration.merge_tables import merge_queue
from modules.integration.merge_validity import (
    build_completion_projection, current_merge_candidates, require_merged_build,
    verified_final, verified_final_build,
)
from modules.integration.rework_sources import human_rework_composition
from modules.integration.validity import require_verified_report, selected_verification
from modules.integration.verification import VerificationApplication
from modules.workflow.autopilot import AutopilotContext, AutopilotOutcome, enqueue_autopilot
from packages.contracts.p0.task_control_contracts import _human_gate_problem
from packages.contracts.p1.task_requests import AcceptWorkItemResultRequest, CompleteTaskRequest
from packages.contracts.p2.merge_queue import AdvanceMergeRequest, MergeQueueEntry
from packages.contracts.p2.verification import AcceptVerificationRequest

_REPO_ROOT = Path(__file__).resolve().parents[2]


def trigger_auto_merge_after_final_check(
    ctx: AutopilotContext,
    entry: MergeQueueEntry,
    report_id: str | None = None,
    *,
    build_operation_id: str | None = None,
) -> AutopilotOutcome:
    """队首具备通过的正式验收报告，或在 acceptance_mode=='none' 下具备有效构建时，自动发起合入。"""
    with UnitOfWork(ctx.runtime.control_engine) as uow:
        task = uow.connection.execute(select(tasks).where(
            tasks.c.task_id == ctx.subject_id,
        )).mappings().one_or_none()
        if not _task_is_current(task, ctx):
            return AutopilotOutcome("skipped", "task_not_current")
        if _has_active_handoff(uow.connection, ctx.subject_id):
            return AutopilotOutcome("skipped", "workspace_handoff_active")
        head = queue_head(
            uow.connection, entry.project_id, entry.source.source_id, entry.source.target_branch,
        )
        if (head is None or head.entry_id != entry.entry_id
                or head.attempt_id != entry.attempt_id or head.state != "awaiting_evidence"):
            return AutopilotOutcome("skipped", "merge_entry_not_head")
        if report_id is not None:
            try:
                _, view = verified_final(uow.connection, task, head, report_id)
            except TaskBoundaryError as error:
                return AutopilotOutcome("skipped", error.code)
            if not view.usable or len(view.report.failed_check_ids) != 0:
                return AutopilotOutcome("skipped", "verification_not_applicable")
            evidence_tag = report_id
            request = AdvanceMergeRequest(
                expected_version=task["version"],
                expected_control_revision=task["control_revision"],
                expected_input_validity_revision=task["input_validity_revision"],
                attempt_id=head.attempt_id,
                action="merge",
                verification_report_id=report_id,
            )
        elif head.acceptance_mode == "none" and build_operation_id is not None:
            try:
                verified_final_build(uow.connection, task, head, build_operation_id)
            except TaskBoundaryError as error:
                return AutopilotOutcome("skipped", error.code)
            evidence_tag = build_operation_id
            request = AdvanceMergeRequest(
                expected_version=task["version"],
                expected_control_revision=task["control_revision"],
                expected_input_validity_revision=task["input_validity_revision"],
                attempt_id=head.attempt_id,
                action="merge",
                build_operation_id=build_operation_id,
            )
        else:
            return AutopilotOutcome("skipped", "integration_final_evidence_required")

    merge_app(ctx).advance(
        ctx.actor, head.entry_id, request,
        idempotency_key=f"auto-merge-{short_hash(head.attempt_id + ':' + evidence_tag)}",
    )
    return AutopilotOutcome("succeeded", "merge_apply_queued")


def _latest_merged_entry(connection, task_id: str) -> MergeQueueEntry | None:
    raw = connection.scalar(select(merge_queue.c.record_json).where(
        merge_queue.c.task_id == task_id,
        merge_queue.c.state == "merged",
    ).order_by(merge_queue.c.position.desc()).limit(1))
    return MergeQueueEntry.model_validate(raw) if raw is not None else None


def _select_report_if_needed(
    ctx: AutopilotContext,
    entry: MergeQueueEntry,
    report_id: str,
) -> AutopilotOutcome | None:
    runtime = ctx.runtime
    with UnitOfWork(runtime.control_engine) as uow:
        task = uow.connection.execute(select(tasks).where(
            tasks.c.task_id == ctx.subject_id,
        )).mappings().one_or_none()
        if not _task_is_current(task, ctx):
            return AutopilotOutcome("skipped", "task_not_current")
        if _has_active_handoff(uow.connection, ctx.subject_id):
            return AutopilotOutcome("skipped", "workspace_handoff_active")
        selected = selected_verification(uow.connection, task)
        if selected is not None and selected.usable and selected.report.report_id == report_id:
            return None
        request = AcceptVerificationRequest(
            expected_version=task["version"],
            expected_control_revision=task["control_revision"],
            expected_input_validity_revision=task["input_validity_revision"],
            report_id=report_id,
        )

    verifier = VerificationApplication(runtime.engine, runtime.control_engine, _REPO_ROOT)
    verifier.accept(
        ctx.actor, ctx.subject_id, request,
        idempotency_key=f"auto-select-report-{short_hash(entry.attempt_id + ':' + report_id)}",
    )
    return None


def _accept_required_work_items(
    ctx: AutopilotContext,
    entry: MergeQueueEntry,
    report_id: str | None = None,
    *,
    build_operation_id: str | None = None,
) -> AutopilotOutcome | None:
    runtime = ctx.runtime
    app = _task_app(ctx)
    while True:
        next_request: tuple[AcceptWorkItemResultRequest, str] | None = None
        with UnitOfWork(runtime.control_engine) as uow:
            task = uow.connection.execute(select(tasks).where(
                tasks.c.task_id == ctx.subject_id,
            )).mappings().one_or_none()
            if not _task_is_current(task, ctx):
                return AutopilotOutcome("skipped", "task_not_current")
            if _has_active_handoff(uow.connection, ctx.subject_id):
                return AutopilotOutcome("skipped", "workspace_handoff_active")
            if report_id is not None:
                view = require_verified_report(uow.connection, task, report_id)
                input_set_ref = view.report.evidence.input_set_ref
            elif build_operation_id is not None:
                merged_entry = require_merged_build(uow.connection, task, build_operation_id)
                bview = verified_final_build(uow.connection, task, merged_entry, build_operation_id)
                declaration = read_declaration(uow.connection, task)
                acceptance = read_registered_reference(
                    uow.connection, task["project_id"], declaration.acceptance_assets_ref,
                )
                input_set_ref = build_completion_projection(bview, merged_entry, acceptance).input_set_ref
            else:
                return AutopilotOutcome("skipped", "merge_not_completed")
            by_item = current_merge_candidates(uow.connection, task, entry.candidate)
            rows = uow.connection.execute(select(work_items).where(
                work_items.c.task_id == ctx.subject_id,
                work_items.c.declaration_id == task["declaration_id"],
                work_items.c.required.is_(True),
                work_items.c.state != "accepted",
            ).order_by(work_items.c.work_item_id)).mappings().all()
            if not rows:
                return None
            item = rows[0]
            candidate = by_item.get(item["work_item_id"])
            if item["state"] != "submitted" or candidate is None:
                return AutopilotOutcome("skipped", "required_work_items_unaccepted")
            req = AcceptWorkItemResultRequest(
                expected_version=task["version"],
                expected_control_revision=task["control_revision"],
                expected_input_validity_revision=task["input_validity_revision"],
                work_item_id=item["work_item_id"],
                expected_work_item_revision=item["revision"],
                expected_candidate_id=candidate.candidate_id,
                report_id=report_id,
                build_operation_id=None if report_id is not None else build_operation_id,
                input_set_ref=input_set_ref,
            )
            key = f"auto-accept-wi-{short_hash(entry.attempt_id + ':' + item['work_item_id'] + ':r' + str(item['revision']))}"
            next_request = (req, key)

        assert next_request is not None
        req, key = next_request
        accepted = app.accept_work_item(ctx.actor, ctx.subject_id, req, idempotency_key=key)
        if accepted.status_code != 200:
            return AutopilotOutcome("skipped", accepted.body.code)


def _complete_after_merge(
    ctx: AutopilotContext,
    *,
    attempt_id: str | None = None,
    key_tag: str,
) -> AutopilotOutcome:
    runtime = ctx.runtime
    if runtime is None:
        raise RuntimeError("autopilot_runtime_missing")

    with UnitOfWork(runtime.control_engine) as uow:
        task = uow.connection.execute(select(tasks).where(
            tasks.c.task_id == ctx.subject_id,
        )).mappings().one_or_none()
        if not _task_is_current(task, ctx):
            return AutopilotOutcome("skipped", "task_not_current")
        if _has_active_handoff(uow.connection, ctx.subject_id):
            return AutopilotOutcome("skipped", "workspace_handoff_active")
        entry = (
            entry_for_attempt(uow.connection, attempt_id)
            if attempt_id is not None
            else _latest_merged_entry(uow.connection, ctx.subject_id)
        )
        has_report = bool(entry and entry.verification_report_id)
        has_build = bool(entry and entry.acceptance_mode == "none" and entry.build_operation_id)
        if entry is None or entry.task_id != ctx.subject_id or entry.state != "merged" or not (has_report or has_build):
            return AutopilotOutcome("skipped", "merge_not_completed")
        report_id = entry.verification_report_id
        build_op_id = entry.build_operation_id

    if report_id is not None:
        stopped = _select_report_if_needed(ctx, entry, report_id)
        if stopped is not None:
            return stopped

    stopped = _accept_required_work_items(ctx, entry, report_id, build_operation_id=build_op_id)
    if stopped is not None:
        return stopped

    with UnitOfWork(runtime.control_engine) as uow:
        task = uow.connection.execute(select(tasks).where(
            tasks.c.task_id == ctx.subject_id,
        )).mappings().one_or_none()
        if not _task_is_current(task, ctx):
            return AutopilotOutcome("skipped", "task_not_current")
        if _has_active_handoff(uow.connection, ctx.subject_id):
            return AutopilotOutcome("skipped", "workspace_handoff_active")
        declaration = read_declaration(uow.connection, task)
        snapshot = project_task_control_facts(
            uow.connection, task, declaration, read_control_head(uow.connection, task),
        )
        if snapshot.facts.basis is not None:
            human_problem = _human_gate_problem(snapshot.facts.basis.human_test)
            if human_problem is not None:
                return AutopilotOutcome("skipped", "human_test_required")
        complete_request = CompleteTaskRequest(
            expected_version=task["version"],
            expected_control_revision=task["control_revision"],
            expected_input_validity_revision=task["input_validity_revision"],
        )

    completed = _task_app(ctx).complete(
        ctx.actor, ctx.subject_id, complete_request,
        idempotency_key=f"auto-complete-{short_hash(key_tag + ':' + entry.attempt_id)}",
    )
    if completed.status_code == 200:
        return AutopilotOutcome("succeeded", "task_completed")
    return AutopilotOutcome("skipped", completed.body.code)


def handle_after_merge_applied(ctx: AutopilotContext) -> AutopilotOutcome:
    if not ctx.dedupe_key.startswith("auto-after-merge-"):
        return AutopilotOutcome("skipped", "autopilot_merge_key_unrecognized")
    attempt_id = ctx.dedupe_key.removeprefix("auto-after-merge-")
    return _complete_after_merge(ctx, attempt_id=attempt_id, key_tag=f"merge:{attempt_id}")


def _handle_human_test_rework(ctx: AutopilotContext) -> AutopilotOutcome:
    runtime = ctx.runtime
    if runtime is None:
        raise RuntimeError("autopilot_runtime_missing")
    suffix = ctx.dedupe_key.removeprefix("auto-human-test-rework-")
    session_id, sep, _ = suffix.rpartition("-")
    if not sep or not session_id:
        return AutopilotOutcome("skipped", "autopilot_human_test_key_unrecognized")

    with UnitOfWork(runtime.control_engine) as uow:
        task = uow.connection.execute(select(tasks).where(
            tasks.c.task_id == ctx.subject_id,
        )).mappings().one_or_none()
        if not _task_is_current(task, ctx):
            return AutopilotOutcome("skipped", "task_not_current")
        session = read_session(uow.connection, session_id)
        if session.task_id != ctx.subject_id:
            return AutopilotOutcome("skipped", "human_test_not_found")
        if (session.conclusion is None or session.conclusion.conclusion != "changes_requested"
                or session.feedback is None):
            return AutopilotOutcome("skipped", "human_test_rework_not_requested")

        issue = next((item for item in read_rework_issues(uow.connection, task)
                      if item.source_kind == "human_test" and item.source_id == session_id), None)
        if issue is None:
            return AutopilotOutcome("skipped", "human_test_rework_issue_not_found")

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
            return AutopilotOutcome("skipped", "auto_rework_limit_reached")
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
    if ctx.dedupe_key.startswith("auto-human-test-rework-"):
        return _handle_human_test_rework(ctx)
    if not ctx.dedupe_key.startswith(("auto-after-human-test-", "auto-after-human-preview-stopped-")):
        return AutopilotOutcome("skipped", "autopilot_human_test_key_unrecognized")
    return _complete_after_merge(ctx, attempt_id=None, key_tag=ctx.dedupe_key)


def enqueue_after_human_test_in_uow(
    uow: UnitOfWork,
    client: Any,
    task: dict[str, Any] | Any,
    *,
    session_command_id: str | None,
    dedupe_key: str,
) -> str | None:
    """使用同一任务已授权的任务级命令入队 task.after_human_test。"""
    require_transaction(uow.connection)
    if (client is None or task is None or task["deleted_at"] is not None
            or task["is_internal"] or task["state"] != "active"
            or task["ordinary_progress_closed"] or task["cancel_requested_at"] is not None):
        return None
    merged = _latest_merged_entry(uow.connection, task["task_id"])
    has_evidence = bool(
        merged and (merged.verification_report_id or (merged.acceptance_mode == "none" and merged.build_operation_id))
    )
    if not has_evidence:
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
        uow, client, "task.after_human_test",
        task["task_id"], source_command_id, dedupe_key,
    )
