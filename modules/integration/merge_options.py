"""读取任务的合并队列历史与下一步可用输入（候选、验收报告、构建证据）。"""

from sqlalchemy import select

from modules.builds.tables import build_runs
from modules.common.errors import TaskBoundaryError
from modules.tasks.records import reference_key
from modules.repositories.task_source import task_source
from modules.integration.candidates import current_candidate_input
from modules.integration.merge_records import read_attempt
from modules.integration.merge_tables import merge_queue
from modules.integration.merge_validity import (
    current_merge_candidates, merge_composition, require_merged_build, task_acceptance_mode,
    verified_final, verified_final_build,
)
from modules.repositories.revisions import read_source_revision
from modules.repositories.tables import repositories
from modules.sync.tables import event_log
from modules.workspaces.operations import read_workspace_operation
from modules.workspaces.queries import read_task_candidate_snapshot
from modules.workspaces.receipts import read_workspace_registration
from modules.workspaces.tables import current_workspaces as workspaces, workspace_candidates
from packages.contracts.integration.merge_queue import MergeQueueEntry, TaskMergeQueueView
from packages.contracts.workspaces.git import RegisteredGitSource
from packages.contracts.workspaces.records import workspace_metadata_digest

__all__ = [
    "eligible_build_operation_ids",
    "eligible_report_ids",
    "original_candidate",
    "task_acceptance_mode",
    "task_queue_view",
]


def _workspace_candidate(connection, task, candidate_id):
    candidate = read_task_candidate_snapshot(connection, task, candidate_id)
    if task["rework_base_commit"] and candidate.parent_commit != task["rework_base_commit"]:
        raise TaskBoundaryError("merge_source_input_mismatch")
    if candidate.candidate_kind != "workspace_candidate" or candidate.freeze_operation_id.startswith("merge-attempt-"):
        raise TaskBoundaryError("merge_original_candidate_required")
    accepted, _ = read_workspace_operation(connection, candidate.freeze_operation_id)
    receipt = read_workspace_registration(connection, accepted)
    if receipt is None or not receipt.applicable or receipt.receipt.snapshot != candidate:
        raise TaskBoundaryError("merge_candidate_not_fixed")
    try:
        resolved = read_source_revision(connection, task["project_id"], candidate.source_revision_id)
    except TaskBoundaryError:
        raise TaskBoundaryError("merge_source_input_mismatch") from None
    if (
        resolved.record.repository_id != candidate.binding.source_id
        or resolved.record.commit_sha != candidate.binding.base_commit
    ):
        raise TaskBoundaryError("merge_source_input_mismatch")
    source_row = connection.execute(select(repositories).where(
        repositories.c.project_id == task["project_id"],
        repositories.c.repository_id == candidate.binding.source_id,
        repositories.c.source_revision == candidate.binding.source_revision,
    )).mappings().one_or_none()
    if source_row is None:
        raise TaskBoundaryError("merge_source_input_mismatch")
    source = RegisteredGitSource.model_validate(source_row["source_json"])
    if (workspace_metadata_digest(source) != source_row["source_digest"]
            or source.access_mode != "read_write"
            or source.source_id != candidate.binding.source_id
            or source.source_revision != candidate.binding.source_revision
            or source.source_prefix != resolved.record.subdirectory
            or current_candidate_input(connection, task) != reference_key(task["project_id"], accepted.result.input_set_ref)
            or accepted.request.expected_control_revision != task["control_revision"]
            or accepted.request.expected_input_validity_revision != task["input_validity_revision"]):
        raise TaskBoundaryError("merge_source_input_mismatch")
    return candidate, task_source(connection, task["task_id"], source), accepted.result.input_set_ref


def original_candidate(connection, task, candidate_id):
    composition = merge_composition(connection, task)
    if composition is None:
        return _workspace_candidate(connection, task, candidate_id)
    candidate, source, inputs, _ = composition
    if candidate.candidate_id != candidate_id:
        raise TaskBoundaryError("merge_inputs_not_current")
    return candidate, source, inputs


def _task_candidates_page(connection, task):
    try:
        composition = merge_composition(connection, task)
    except TaskBoundaryError as error:
        if error.code != "merge_inputs_not_current":
            raise
        return (), False
    if composition is not None:
        return (composition[0],), False
    statement = select(workspace_candidates.c.candidate_id).join(workspaces).where(
        workspace_candidates.c.project_id == task["project_id"],
        workspace_candidates.c.task_id == task["task_id"],
        workspace_candidates.c.workspace_revision == workspaces.c.workspace_revision,
        workspace_candidates.c.write_generation == workspaces.c.write_generation,
    ).order_by(workspace_candidates.c.created_at.desc(), workspace_candidates.c.candidate_id).execution_options(yield_per=128)
    valid = []
    has_more = False
    with connection.execute(statement) as rows:
        for row in rows:
            try:
                candidate, _, _ = _workspace_candidate(connection, task, row.candidate_id)
            except TaskBoundaryError as error:
                if error.code not in {"merge_candidate_not_fixed", "merge_source_input_mismatch"}:
                    raise
                continue
            if len(valid) == 128:
                has_more = True
                break
            valid.append(candidate)
    return tuple(valid), has_more


def task_queue_view(connection, task):
    from modules.integration.validity import selected_verification

    records = connection.scalars(select(merge_queue.c.record_json).where(
        merge_queue.c.project_id == task["project_id"], merge_queue.c.task_id == task["task_id"],
    ).order_by(merge_queue.c.position.desc()).limit(129)).all()
    has_more_entries = len(records) > 128
    entries = tuple(MergeQueueEntry.model_validate(raw) for raw in records[:128])
    candidates, has_more_candidates = (), False
    if (task["state"] == "active" and task["input_status"] == "valid"
            and not task["ordinary_progress_closed"] and task["cancel_requested_at"] is None):
        candidates, has_more_candidates = _task_candidates_page(connection, task)
    has_merged = any(entry.state == "merged" for entry in entries)
    selected = selected_verification(connection, task) if has_merged else None
    selected_report_id = selected.report.report_id if selected and selected.usable else None
    selected_build_operation_id = selected.report.build_operation_id if selected and selected.usable else None
    if selected_build_operation_id is None and has_merged:
        merged_entry = next((entry for entry in entries if entry.state == "merged" and entry.build_operation_id), None)
        if merged_entry is not None:
            try:
                require_merged_build(connection, task, merged_entry.build_operation_id)
                selected_build_operation_id = merged_entry.build_operation_id
            except TaskBoundaryError:
                selected_build_operation_id = None
    return TaskMergeQueueView(
        entries=entries,
        candidates=candidates,
        selected_report_id=selected_report_id,
        selected_build_operation_id=selected_build_operation_id,
        has_more_entries=has_more_entries,
        has_more_candidates=has_more_candidates,
    )


def eligible_report_ids(connection, task, entry, attempt):
    if (entry.state != "awaiting_evidence" or attempt is None or attempt.snapshot is None
            or entry.control_revision != task["control_revision"]
            or entry.input_validity_revision != task["input_validity_revision"]):
        return ()
    try:
        current_merge_candidates(connection, task, entry.candidate)
    except TaskBoundaryError as error:
        if error.code != "merge_inputs_not_current":
            raise
        return ()
    # 报告记录的是固定候选编号而非快照编号，通过其实际构建记录关联到当前集成快照。
    ids = connection.scalars(select(event_log.c.event_id).join(build_runs,
        event_log.c.payload["build_operation_id"].astext == build_runs.c.operation_id,
    ).where(
        event_log.c.project_id == entry.project_id, event_log.c.event_type == "verification.reported",
        build_runs.c.project_id == entry.project_id, build_runs.c.task_id == entry.task_id,
        build_runs.c.candidate_id == attempt.snapshot.candidate_id,
    ).order_by(event_log.c.created_at.desc(), event_log.c.event_id.desc()).limit(128))
    eligible = []
    for report_id in ids:
        try:
            verified_final(connection, task, entry, report_id)
        except TaskBoundaryError as error:
            if error.code not in {"verification_not_applicable", "integration_final_evidence_required"}:
                raise
            continue
        eligible.append(report_id)
    return tuple(eligible)


def eligible_build_operation_ids(connection, task, entry, attempt=None):
    """返回适用于当前 attempt.snapshot 的已成功集成构建操作 ID 列表。"""
    if attempt is None:
        attempt = read_attempt(connection, entry.attempt_id)
    if (entry.state != "awaiting_evidence" or attempt is None or attempt.snapshot is None
            or entry.control_revision != task["control_revision"]
            or entry.input_validity_revision != task["input_validity_revision"]):
        return ()
    try:
        current_merge_candidates(connection, task, entry.candidate)
    except TaskBoundaryError as error:
        if error.code != "merge_inputs_not_current":
            raise
        return ()
    ids = connection.scalars(select(build_runs.c.operation_id).where(
        build_runs.c.project_id == entry.project_id,
        build_runs.c.task_id == entry.task_id,
        build_runs.c.candidate_id == attempt.snapshot.candidate_id,
    ).order_by(build_runs.c.accepted_at.desc(), build_runs.c.operation_id.desc()).limit(128))
    eligible = []
    for operation_id in ids:
        try:
            verified_final_build(connection, task, entry, operation_id)
        except TaskBoundaryError as error:
            if error.code not in {"integration_final_evidence_required", "integration_final_candidate_required"}:
                raise
            continue
        eligible.append(operation_id)
    return tuple(eligible)
