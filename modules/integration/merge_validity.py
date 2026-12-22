"""Exact final-commit admission, shared by merge, completion and delivery."""

from sqlalchemy import select

from modules.collaboration.errors import TaskBoundaryError
from modules.collaboration.tables import work_items
from modules.delivery.queries import read_build_intent
from modules.integration.composition import current_selection, latest_composition
from modules.integration.developer_candidate import read_developer_candidate
from modules.integration.merge_records import entry_for_attempt, read_attempt, read_review
from modules.integration.merge_tables import merge_queue
from packages.contracts.p1.workspace_git import CandidateSnapshot


def merge_composition(connection, task):
    """单人任务沿用工作区候选。有集成分工时，只认本次组合及其原始来源。"""
    item_id = connection.scalar(select(work_items.c.work_item_id).where(
        work_items.c.task_id == task["task_id"], work_items.c.declaration_id == task["declaration_id"],
        work_items.c.run_requirements_json["assignment"]["key"].astext == "integration"))
    if item_id is None:
        return None
    composition = latest_composition(connection, task)
    if (composition is None or composition.state != "ready" or not composition.candidate_id
            or composition.work_item_id != item_id or composition.control_revision != task["control_revision"]
            or composition.input_validity_revision != task["input_validity_revision"]):
        raise TaskBoundaryError("merge_inputs_not_current")

    selected = {item.key: item.candidate_id for item in composition.sources}
    try:
        row, plan, sources, selections, source, inputs = current_selection(connection, task, selected)
        candidate, registered, frozen_inputs = read_developer_candidate(connection, task, composition.candidate_id)
    except TaskBoundaryError:
        # Worker 用此错误码在写入分支前停止已经受理的合入。
        raise TaskBoundaryError("merge_inputs_not_current") from None
    if (row["state"] not in {"submitted", "accepted"} or plan.submitted_candidate_id != candidate.candidate_id
            or plan.dependency_candidates != selected or sources != composition.sources
            or plan.assignment.contract_revision != composition.contract_revision
            or candidate.binding.work_item_id != item_id or candidate.binding.workspace_id != composition.workspace_id
            or candidate.candidate_commit != composition.candidate_commit or candidate.parent_commit != composition.base_commit
            or inputs != composition.input_set_ref or frozen_inputs != inputs
            or registered != source or source.access_mode != "read_write"):
        raise TaskBoundaryError("merge_inputs_not_current")
    by_item = {snapshot.binding.work_item_id: snapshot for snapshot, _ in selections.values()}
    by_item[item_id] = candidate
    return candidate, source, inputs, by_item


def current_merge_candidates(connection, task, candidate: CandidateSnapshot) -> dict[str, CandidateSnapshot]:
    """按工作项查本条队列记录实际使用的工作区候选。"""
    composition = merge_composition(connection, task)
    if composition is None:
        return {candidate.binding.work_item_id: candidate}
    current, _, _, by_item = composition
    if current != candidate:
        raise TaskBoundaryError("merge_inputs_not_current")
    return by_item


def verified_final(connection, task, entry, report_id):
    from modules.integration.validity import require_verified_report

    attempt = read_attempt(connection, entry.attempt_id)
    if attempt is None or attempt.state != "prepared" or attempt.snapshot is None:
        raise TaskBoundaryError("integration_final_candidate_required")
    view = require_verified_report(connection, task, report_id)
    if not view.usable or len(view.report.failed_check_ids) != 0:
        raise TaskBoundaryError("verification_not_applicable", object_ids=(report_id,))
    _, build = read_build_intent(connection, view.report.build_operation_id)
    if (build.fixed_inputs.candidate != attempt.snapshot
            or view.report.source_ref.revision != attempt.snapshot.candidate_commit
            or view.report.source_input_set_ref != entry.source_input_set_ref
            or entry.control_revision != view.report.control_revision
            or entry.input_validity_revision != task["input_validity_revision"]):
        raise TaskBoundaryError("integration_final_evidence_required")
    return attempt, view


def require_merged_report(connection, task, view):
    """A legacy candidate cannot bypass the project queue at a final consumer."""
    _, build = read_build_intent(connection, view.report.build_operation_id)
    snapshot = build.fixed_inputs.candidate
    if not snapshot.freeze_operation_id.startswith("merge-attempt-"):
        raise TaskBoundaryError("project_integration_required")
    entry = entry_for_attempt(connection, snapshot.freeze_operation_id)
    attempt, checked = verified_final(connection, task, entry, view.report.report_id)
    review = read_review(connection, entry.review_id)
    review_rejected = (
        review is not None
        and review.attempt_id == attempt.attempt_id
        and review.conclusion != "approved"
    )
    if (entry.state != "merged" or entry.verification_report_id != checked.report.report_id
            or not checked.usable or len(checked.report.failed_check_ids) != 0
            or attempt.snapshot.candidate_commit != snapshot.candidate_commit
            or review_rejected):
        raise TaskBoundaryError("project_integration_not_accepted")
    return entry


def pending_merges(connection, task_id):
    from packages.contracts.p0.engineering_contracts import EngineeringRef
    from packages.contracts.p0.task_control_contracts import OperationClosureFact
    from packages.contracts.p1.build_records import build_digest
    from packages.contracts.p2.merge_queue import MERGE_SCHEMA, MergeQueueEntry

    records = connection.scalars(select(merge_queue.c.record_json).where(
        merge_queue.c.task_id == task_id,
        merge_queue.c.state == "applying",
    ).order_by(merge_queue.c.position).limit(129)).all()
    return tuple(OperationClosureFact(operation_ref=EngineeringRef(kind="operation",
        object_id=entry.entry_id, revision=MERGE_SCHEMA, authority="integration",
        digest=build_digest(entry.candidate), digest_algorithm="sha256"), owner_kind="task",
        owner_id=task_id, affects_completion=True, closure="unknown")
        for entry in (MergeQueueEntry.model_validate(raw) for raw in records))
