"""Read the task's queue history and the exact inputs available for its next command."""

from sqlalchemy import select

from modules.collaboration.errors import TaskBoundaryError
from modules.collaboration.records import reference_key
from modules.delivery.commands import _candidate
from modules.delivery.tables import build_runs
from modules.integration.candidates import _current_input
from modules.integration.merge_tables import merge_queue
from modules.integration.merge_validity import current_merge_candidates, merge_composition, verified_final
from modules.operations.repair_source import task_source
from modules.projects.source_tables import project_git_sources
from modules.sync.tables import event_log
from modules.workspaces.operations import read_workspace_operation
from modules.workspaces.receipts import read_workspace_registration
from modules.workspaces.tables import workspace_candidates, workspaces
from packages.contracts.p1.workspace_git import RegisteredGitSource
from packages.contracts.p1.workspace_records import workspace_metadata_digest
from packages.contracts.p2.merge_queue import MergeQueueEntry, TaskMergeQueueView


def _workspace_candidate(connection, task, candidate_id):
    candidate = _candidate(connection, task, candidate_id)
    if candidate.freeze_operation_id.startswith("merge-attempt-"):
        raise TaskBoundaryError("merge_original_candidate_required")
    accepted, _ = read_workspace_operation(connection, candidate.freeze_operation_id)
    receipt = read_workspace_registration(connection, accepted)
    if receipt is None or not receipt.applicable or receipt.receipt.snapshot != candidate:
        raise TaskBoundaryError("merge_candidate_not_fixed")
    source_row = connection.execute(select(project_git_sources).where(
        project_git_sources.c.project_id == task["project_id"])).mappings().one()
    source = RegisteredGitSource.model_validate(source_row["source_json"])
    if (workspace_metadata_digest(source) != source_row["source_digest"] or source.source_prefix
            or source.access_mode != "read_write"
            or source.source_id != candidate.binding.source_id
            or source.source_revision != candidate.binding.source_revision
            or _current_input(connection, task) != reference_key(task["project_id"], accepted.result.input_set_ref)
            or accepted.request.expected_control_revision != task["control_revision"]
            or accepted.request.expected_input_validity_revision != task["input_validity_revision"]):
        raise TaskBoundaryError("merge_source_input_mismatch")
    return candidate, task_source(connection, task["task_id"], source), accepted.result.input_set_ref


def original_candidate(connection, task, candidate_id):
    composition = merge_composition(connection, task)
    if composition is None:
        return (*_workspace_candidate(connection, task, candidate_id), False)
    candidate, source, inputs, _ = composition
    if candidate.candidate_id != candidate_id:
        raise TaskBoundaryError("merge_inputs_not_current")
    return candidate, source, inputs, True


def _task_candidates(connection, task):
    try:
        composition = merge_composition(connection, task)
    except TaskBoundaryError as error:
        if error.code != "merge_inputs_not_current":
            raise
        return
    if composition is not None:
        yield composition[0]
        return
    candidate_ids = connection.scalars(select(workspace_candidates.c.candidate_id).join(workspaces).where(
        workspace_candidates.c.project_id == task["project_id"],
        workspace_candidates.c.task_id == task["task_id"],
        workspace_candidates.c.workspace_revision == workspaces.c.workspace_revision,
        workspace_candidates.c.write_generation == workspaces.c.write_generation,
    ).order_by(workspace_candidates.c.created_at.desc(), workspace_candidates.c.candidate_id).limit(128))
    for candidate_id in candidate_ids:
        try:
            candidate, _, _ = _workspace_candidate(connection, task, candidate_id)
        except TaskBoundaryError as error:
            if error.code not in {"merge_candidate_not_fixed", "merge_source_input_mismatch"}:
                raise
            continue
        yield candidate


def task_queue_view(connection, task):
    from modules.integration.validity import selected_verification

    records = connection.scalars(select(merge_queue.c.record_json).where(
        merge_queue.c.project_id == task["project_id"], merge_queue.c.task_id == task["task_id"],
    ).order_by(merge_queue.c.position.desc()).limit(128))
    entries = tuple(MergeQueueEntry.model_validate(raw) for raw in records)
    candidates = ()
    if (task["state"] == "active" and task["input_status"] == "valid"
            and not task["ordinary_progress_closed"] and task["cancel_requested_at"] is None):
        candidates = tuple(_task_candidates(connection, task))
    selected = selected_verification(connection, task) if any(e.state == "merged" for e in entries) else None
    return TaskMergeQueueView(entries=entries, candidates=candidates,
        selected_report_id=selected.report.report_id if selected and selected.usable else None)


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
    # A report names the fixed candidate, not the snapshot. Match through its actual build.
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
