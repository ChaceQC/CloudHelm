"""将返工核销绑定到当前正式验收报告，或在无独立验收模式下绑定到集成构建证据。"""

from __future__ import annotations

from types import SimpleNamespace

from sqlalchemy import select

from modules.agent_runtime.tables import agent_runs
from modules.collaboration.errors import TaskBoundaryError
from modules.collaboration.facts import read_declaration
from modules.collaboration.records import read_registered_reference
from modules.delivery.queries import read_build_intent
from modules.integration.candidates import _operation_access, _read
from modules.integration.merge_validity import (
    build_completion_projection,
    require_merged_build,
    task_acceptance_mode,
    verified_final_build,
)
from modules.integration.rework_sources import _run_source, load_feedback_source
from modules.integration.validity import require_verified_report, verification_view
from modules.workspaces.tables import workspaces


def _human_test_current(connection, task, report, session_id, expected_evidence=None):
    from modules.collaboration.completion_facts import read_completion_inputs
    from modules.collaboration.fact_reads import FactReader
    from modules.collaboration.human_facts import read_human_fact
    from modules.integration.human_test_records import read_session

    if not session_id:
        return False
    session = read_session(connection, session_id)
    reader = FactReader(connection, task["project_id"], task["task_id"])
    declaration = read_declaration(connection, task)
    inputs = read_completion_inputs(reader, task, declaration)
    fact = read_human_fact(reader, inputs, declaration)
    return bool(
        session.task_id == task["task_id"] and session.project_id == task["project_id"]
        and session.state == "completed" and session.conclusion is not None
        and session.conclusion.conclusion == "passed" and session.verification_report_id == report.report_id
        and session.candidate_id == report.candidate_id and session.final_input_set_ref == report.evidence.input_set_ref
        and fact.authorized_human_conclusion and fact.applicable_to_final_input and fact.conclusion == "passed"
        and fact.session_id == session_id and fact.conclusion_evidence_ref == session.conclusion.evidence_ref
        and (expected_evidence is None or session.conclusion.evidence_ref.model_dump(mode="json") == expected_evidence)
    )


def _human_test_current_for_build(connection, task, build, projection, session_id, expected_evidence=None):
    from modules.collaboration.completion_facts import read_completion_inputs
    from modules.collaboration.fact_reads import FactReader
    from modules.collaboration.human_facts import read_human_fact
    from modules.integration.human_test_records import read_session

    if not session_id:
        return None
    session = read_session(connection, session_id)
    reader = FactReader(connection, task["project_id"], task["task_id"])
    declaration = read_declaration(connection, task)
    inputs = read_completion_inputs(reader, task, declaration)
    fact = read_human_fact(reader, inputs, declaration)
    valid = bool(
        session.task_id == task["task_id"] and session.project_id == task["project_id"]
        and session.state == "completed" and session.conclusion is not None
        and session.conclusion.conclusion == "passed"
        and session.verification_report_id is None
        and session.build_operation_id == build.operation_id
        and session.build_evidence_ref == projection.evidence_ref
        and session.source_input_set_ref == build.fixed_inputs.source_input_set_ref
        and session.final_input_set_ref == projection.input_set_ref
        and fact.authorized_human_conclusion and fact.applicable_to_final_input and fact.conclusion == "passed"
        and fact.session_id == session_id and fact.conclusion_evidence_ref == session.conclusion.evidence_ref
        and (expected_evidence is None or session.conclusion.evidence_ref.model_dump(mode="json") == expected_evidence)
    )
    return session if valid else None


def _binding_snapshot(connection, task, view, snapshot, source_kind, composition_item_id):
    if source_kind == "human_test":
        from modules.integration.merge_validity import require_merged_report

        return require_merged_report(connection, task, view).candidate
    from modules.integration.merge_builds import read_current_integration_snapshot
    from modules.integration.merge_validity import current_merge_candidates

    if task["state"] == "completed":
        # 完成时控制版本会递增，verification_view 已核对完成报告引用了这份验收证据。
        task = {**task, "control_revision": view.report.control_revision}
    _, entry = read_current_integration_snapshot(connection, task, snapshot)
    if entry.source_input_set_ref != view.report.source_input_set_ref:
        raise TaskBoundaryError("rework_candidate_binding_mismatch")
    if composition_item_id is not None:
        original = current_merge_candidates(connection, task, entry.candidate).get(composition_item_id)
        if original is None or original == entry.candidate:
            raise TaskBoundaryError("rework_candidate_binding_mismatch")
        return original
    return entry.candidate


def _resolve_build_entry(connection, task, build, source_kind):
    if source_kind == "human_test":
        entry = require_merged_build(connection, task, build.operation_id)
        bview = verified_final_build(connection, task, entry, build.operation_id)
        return entry, bview
    from modules.integration.merge_builds import read_current_integration_snapshot

    effective_task = {**task, "control_revision": build.control_revision} if task["state"] == "completed" else task
    _, entry = read_current_integration_snapshot(connection, effective_task, build.fixed_inputs.candidate)
    if entry.source_input_set_ref != build.fixed_inputs.source_input_set_ref:
        raise TaskBoundaryError("rework_candidate_binding_mismatch")
    bview = verified_final_build(connection, task, entry, build.operation_id)
    return entry, bview


def _verify_build_resolution_in_uow(uow, actor, task, issue, request):
    connection = uow.connection
    if issue.source_kind not in {"review", "human_test"}:
        raise TaskBoundaryError("rework_verification_required")
    if task_acceptance_mode(connection, task) != "none":
        raise TaskBoundaryError("rework_verification_required")

    _, build = read_build_intent(connection, request.build_operation_id)
    _operation_access(uow, actor, task, build.operation_id)
    if (build.project_id != task["project_id"] or build.task_id != task["task_id"]
            or build.fixed_inputs.definition.acceptance.mode != "none"):
        raise TaskBoundaryError("rework_candidate_binding_mismatch")

    entry, bview = _resolve_build_entry(connection, task, build, issue.source_kind)
    snapshot = build.fixed_inputs.candidate
    original = entry.candidate
    binding = original.binding
    _operation_access(uow, actor, task, original.freeze_operation_id)
    workspace = connection.execute(select(
        workspaces.c.project_id, workspaces.c.task_id, workspaces.c.work_item_id,
    ).where(workspaces.c.workspace_id == binding.workspace_id)).mappings().one_or_none()
    if (workspace is None or workspace["project_id"] != task["project_id"]
            or workspace["task_id"] != task["task_id"] or workspace["work_item_id"] != issue.work_item_id
            or binding.project_id != task["project_id"] or binding.task_id != task["task_id"]
            or binding.work_item_id != issue.work_item_id):
        raise TaskBoundaryError("rework_candidate_binding_mismatch")

    if (snapshot.candidate_id == issue.candidate_id or snapshot.candidate_commit == issue.candidate_commit
            or original.candidate_id == issue.candidate_id or original.candidate_commit == issue.candidate_commit):
        raise TaskBoundaryError("rework_new_candidate_required")

    declaration = read_declaration(connection, task)
    acceptance = read_registered_reference(connection, task["project_id"], declaration.acceptance_assets_ref)
    projection = build_completion_projection(bview, entry, acceptance)

    resolved_candidate_id = snapshot.candidate_id
    human_evidence = None
    if issue.source_kind == "human_test":
        session = _human_test_current_for_build(
            connection, task, build, projection, request.human_test_session_id,
        )
        if session is None:
            raise TaskBoundaryError("rework_human_retest_required")
        human_evidence = session.conclusion.evidence_ref
        resolved_candidate_id = session.candidate_id
    else:
        if request.human_test_session_id is not None:
            raise TaskBoundaryError("rework_human_retest_unexpected")
        if request.review_run_id is None:
            raise TaskBoundaryError("rework_review_required")

    if request.review_run_id is not None:
        feedback = load_feedback_source(uow, actor, task, source_run_id=request.review_run_id)
        review_candidate = _read(connection, task, feedback["candidate_id"])
        review_session = connection.scalar(select(agent_runs.c.session_id).where(
            agent_runs.c.run_id == request.review_run_id,
        ))
        if (feedback["source_kind"] != "review"
                or review_candidate.build_operation_id != build.operation_id
                or feedback["candidate_commit"] != snapshot.candidate_commit
                or feedback["source_input_set_ref"] != build.fixed_inputs.source_input_set_ref.model_dump(mode="json")
                or feedback["work_item_id"] != issue.work_item_id
                or review_session in {issue.owner_session_id, feedback["owner_session_id"]}
                or feedback["uncovered"]
                or any(item["severity"] == "blocking"
                       or (issue.source_kind == "review" and item["fingerprint"] == issue.fingerprint)
                       for item in feedback["issues"])):
            raise TaskBoundaryError("rework_review_incomplete")
        resolved_candidate_id = review_candidate.candidate_id

    return {
        "issue_id": issue.issue_id,
        "source_kind": issue.source_kind,
        "work_item_id": issue.work_item_id,
        "candidate_id": resolved_candidate_id,
        "candidate_commit": snapshot.candidate_commit,
        "build_operation_id": build.operation_id,
        "verification_report_id": None,
        "evidence_ref": projection.evidence_ref.model_dump(mode="json"),
        "review_run_id": request.review_run_id,
        "human_test_session_id": request.human_test_session_id,
        "human_test_evidence_ref": human_evidence.model_dump(mode="json") if human_evidence else None,
        "source_input_set_ref": build.fixed_inputs.source_input_set_ref.model_dump(mode="json"),
        "control_revision": build.control_revision,
        "input_validity_revision": build.input_validity_revision,
    }


def verify_rework_resolution_in_uow(uow, actor, task, issue, request):
    """在调用方锁住 Task 的事务内校验核销证据。"""
    connection = uow.connection
    if issue.task_id != task["task_id"] or request.issue_id != issue.issue_id:
        raise TaskBoundaryError("rework_issue_not_found", status_code=404)
    if request.verification_report_id is None:
        if request.build_operation_id is None:
            raise TaskBoundaryError("rework_resolution_evidence_required", status_code=422)
        return _verify_build_resolution_in_uow(uow, actor, task, issue, request)

    view = require_verified_report(connection, task, request.verification_report_id)
    report = view.report
    if request.build_operation_id is not None and report.build_operation_id != request.build_operation_id:
        raise TaskBoundaryError("rework_candidate_binding_mismatch")
    candidate = _read(connection, task, report.candidate_id)
    _, build = read_build_intent(connection, report.build_operation_id)
    snapshot = build.fixed_inputs.candidate
    # 组合失败记录责任工作项的开发候选，单人验收记录构建后的 fixed-candidate。
    composed = issue.source_kind == "verification" and issue.candidate_id.startswith("candidate-")
    original = _binding_snapshot(
        connection, task, view, snapshot, issue.source_kind,
        issue.work_item_id if composed else None,
    )
    binding = original.binding
    _operation_access(uow, actor, task, build.operation_id)
    _operation_access(uow, actor, task, original.freeze_operation_id)
    workspace = connection.execute(select(
        workspaces.c.project_id, workspaces.c.task_id, workspaces.c.work_item_id,
    ).where(workspaces.c.workspace_id == binding.workspace_id)).mappings().one_or_none()
    if (workspace is None or workspace["project_id"] != task["project_id"]
            or workspace["task_id"] != task["task_id"] or workspace["work_item_id"] != issue.work_item_id
            or binding.project_id != task["project_id"] or binding.task_id != task["task_id"]
            or binding.work_item_id != issue.work_item_id
            or build.project_id != task["project_id"] or build.task_id != task["task_id"]
            or build.operation_id != candidate.build_operation_id
            or build.fixed_inputs.source_input_set_ref != candidate.source_input_set_ref
            or candidate.source_input_set_ref != report.source_input_set_ref
            or candidate.control_revision != report.control_revision
            or candidate.input_validity_revision != report.input_validity_revision
            or report.source_ref.revision != snapshot.candidate_commit):
        raise TaskBoundaryError("rework_candidate_binding_mismatch")
    new_id = original.candidate_id if composed else candidate.candidate_id
    new_commit = original.candidate_commit if composed else snapshot.candidate_commit
    if new_id == issue.candidate_id or new_commit == issue.candidate_commit:
        raise TaskBoundaryError("rework_new_candidate_required")
    passed = set(report.passed_check_ids)
    if (report.failed_check_ids or report.missing_check_ids or report.integrity_errors
            or not set(report.expected_check_ids) <= passed or not set(issue.check_ids) <= passed):
        raise TaskBoundaryError("rework_verification_incomplete")

    if issue.source_kind == "review" and request.review_run_id is None:
        raise TaskBoundaryError("rework_review_required")
    if issue.source_kind == "human_test":
        if not _human_test_current(connection, task, report, request.human_test_session_id):
            raise TaskBoundaryError("rework_human_retest_required")
        from modules.integration.human_test_records import read_session

        human_evidence = read_session(connection, request.human_test_session_id).conclusion.evidence_ref
    else:
        if request.human_test_session_id is not None:
            raise TaskBoundaryError("rework_human_retest_unexpected")
        human_evidence = None
    if request.review_run_id is not None:
        feedback = load_feedback_source(uow, actor, task, source_run_id=request.review_run_id)
        review_session = connection.scalar(select(agent_runs.c.session_id).where(
            agent_runs.c.run_id == request.review_run_id,
        ))
        if (feedback["source_kind"] != "review" or feedback["candidate_id"] != candidate.candidate_id
                or feedback["candidate_commit"] != snapshot.candidate_commit
                or feedback["source_input_set_ref"] != report.source_input_set_ref.model_dump(mode="json")
                or feedback["work_item_id"] != issue.work_item_id
                or review_session in {issue.owner_session_id, feedback["owner_session_id"]}
                or feedback["uncovered"]
                or any(item["severity"] == "blocking"
                       or (issue.source_kind == "review" and item["fingerprint"] == issue.fingerprint)
                       for item in feedback["issues"])):
            raise TaskBoundaryError("rework_review_incomplete")

    resolution = {
        "issue_id": issue.issue_id, "source_kind": issue.source_kind, "work_item_id": issue.work_item_id,
        "candidate_id": candidate.candidate_id, "candidate_commit": snapshot.candidate_commit,
        "build_operation_id": build.operation_id, "verification_report_id": report.report_id,
        "evidence_ref": view.evidence_ref.model_dump(mode="json"), "review_run_id": request.review_run_id,
        "human_test_session_id": request.human_test_session_id,
        "human_test_evidence_ref": human_evidence.model_dump(mode="json") if human_evidence else None,
        "source_input_set_ref": report.source_input_set_ref.model_dump(mode="json"),
        "control_revision": report.control_revision, "input_validity_revision": report.input_validity_revision,
    }
    if composed:
        resolution.update(
            failed_report_id=issue.source_id, developer_candidate_id=new_id,
            developer_candidate_commit=new_commit,
        )
    return resolution


def _build_resolution_is_current(connection, task, resolution: dict) -> bool:
    if resolution.get("source_kind") not in {"review", "human_test"} or not resolution.get("build_operation_id"):
        return False
    if task_acceptance_mode(connection, task) != "none":
        return False
    _, build = read_build_intent(connection, resolution["build_operation_id"])
    if (build.project_id != task["project_id"] or build.task_id != task["task_id"]
            or build.fixed_inputs.definition.acceptance.mode != "none"):
        return False
    entry, bview = _resolve_build_entry(connection, task, build, resolution["source_kind"])
    declaration = read_declaration(connection, task)
    acceptance = read_registered_reference(connection, task["project_id"], declaration.acceptance_assets_ref)
    projection = build_completion_projection(bview, entry, acceptance)

    snapshot = build.fixed_inputs.candidate
    binding = entry.candidate.binding
    workspace = connection.execute(select(
        workspaces.c.project_id, workspaces.c.task_id, workspaces.c.work_item_id,
    ).where(workspaces.c.workspace_id == binding.workspace_id)).mappings().one_or_none()
    if (snapshot.candidate_commit != resolution.get("candidate_commit")
            or build.fixed_inputs.source_input_set_ref.model_dump(mode="json") != resolution.get("source_input_set_ref")
            or projection.evidence_ref.model_dump(mode="json") != resolution.get("evidence_ref")
            or build.control_revision != resolution.get("control_revision")
            or build.input_validity_revision != resolution.get("input_validity_revision")
            or binding.task_id != task["task_id"] or binding.project_id != task["project_id"]
            or binding.work_item_id != resolution.get("work_item_id")
            or workspace is None or workspace["task_id"] != task["task_id"]
            or workspace["project_id"] != task["project_id"]
            or workspace["work_item_id"] != binding.work_item_id):
        return False
    if resolution["source_kind"] == "human_test":
        session = _human_test_current_for_build(
            connection, task, build, projection,
            resolution.get("human_test_session_id"), resolution.get("human_test_evidence_ref"),
        )
        if session is None or session.candidate_id != resolution.get("candidate_id"):
            return False
    if resolution.get("review_run_id") is not None:
        kind, request, handoff = _run_source(
            SimpleNamespace(connection=connection), task, resolution["review_run_id"],
        )
        review = handoff.get("review") or {}
        if (kind != "review" or request.context.review.candidate_id != resolution.get("candidate_id")
                or request.context.input_set_ref != build.fixed_inputs.source_input_set_ref
                or review.get("candidate_id") != resolution.get("candidate_id")
                or review.get("candidate_commit") != snapshot.candidate_commit
                or review.get("source_input_set_ref") != resolution.get("source_input_set_ref")
                or review.get("build_operation_id") != build.operation_id):
            return False
    return True


def resolution_is_current(connection, task, resolution: dict) -> bool:
    """重新投影核销证据是否仍然有效，不授新权或替代审批。"""
    if (resolution.get("source_kind") not in {"review", "verification", "human_test"}
            or (resolution.get("source_kind") == "review" and not resolution.get("review_run_id"))):
        return False
    try:
        if not resolution.get("verification_report_id"):
            return _build_resolution_is_current(connection, task, resolution)
        view = verification_view(connection, task, resolution["verification_report_id"])
        if not view.usable:
            return False
        report = view.report
        _, build = read_build_intent(connection, report.build_operation_id)
        snapshot = build.fixed_inputs.candidate
        composed = "developer_candidate_id" in resolution
        original = _binding_snapshot(
            connection, task, view, snapshot, resolution["source_kind"],
            resolution["work_item_id"] if composed else None,
        )
        if composed and (original.candidate_id != resolution["developer_candidate_id"]
                         or original.candidate_commit != resolution.get("developer_candidate_commit")):
            return False
        binding = original.binding
        workspace = connection.execute(select(
            workspaces.c.project_id, workspaces.c.task_id, workspaces.c.work_item_id,
        ).where(workspaces.c.workspace_id == binding.workspace_id)).mappings().one_or_none()
        if (report.candidate_id != resolution.get("candidate_id")
                or report.build_operation_id != resolution.get("build_operation_id")
                or report.source_ref.revision != snapshot.candidate_commit
                or snapshot.candidate_commit != resolution.get("candidate_commit")
                or report.source_input_set_ref.model_dump(mode="json") != resolution.get("source_input_set_ref")
                or view.evidence_ref.model_dump(mode="json") != resolution.get("evidence_ref")
                or report.control_revision != resolution.get("control_revision")
                or report.input_validity_revision != resolution.get("input_validity_revision")
                or build.task_id != task["task_id"] or build.project_id != task["project_id"]
                or binding.task_id != task["task_id"] or binding.project_id != task["project_id"]
                or binding.work_item_id != resolution.get("work_item_id")
                or workspace is None or workspace["task_id"] != task["task_id"]
                or workspace["project_id"] != task["project_id"]
                or workspace["work_item_id"] != binding.work_item_id):
            return False
        if resolution["source_kind"] == "human_test" and not _human_test_current(
            connection, task, report, resolution.get("human_test_session_id"), resolution.get("human_test_evidence_ref"),
        ):
            return False
        if resolution.get("review_run_id") is not None:
            kind, request, handoff = _run_source(
                SimpleNamespace(connection=connection), task, resolution["review_run_id"],
            )
            review = handoff.get("review") or {}
            if (kind != "review" or request.context.review.candidate_id != report.candidate_id
                    or request.context.input_set_ref != report.source_input_set_ref
                    or review.get("candidate_id") != report.candidate_id
                    or review.get("candidate_commit") != snapshot.candidate_commit
                    or review.get("source_input_set_ref") != resolution.get("source_input_set_ref")
                    or review.get("build_operation_id") != report.build_operation_id):
                return False
    except TaskBoundaryError:
        return False
    return True
