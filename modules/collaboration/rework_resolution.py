"""按本次集成的候选、环境和复测结论检查返工是否已经解决。"""

from types import SimpleNamespace

from sqlalchemy import select

from modules.agent_runtime.tables import agent_runs
from modules.collaboration.completion_facts import read_completion_inputs
from modules.common.errors import TaskBoundaryError
from modules.tasks.fact_reads import FactReader
from modules.tasks.guards import read_declaration
from modules.collaboration.human_facts import read_human_fact
from modules.tasks.records import read_registered_reference
from modules.common.errors import BuildBoundaryError
from modules.integration.candidates import candidate_operation_access, read_candidate_record
from modules.integration.merge_records import read_entry
from modules.integration.merge_tables import merge_queue
from modules.integration.merge_validity import (
    build_completion_projection, current_merge_candidates, verified_final, verified_final_build,
)
from modules.collaboration.rework_sources import (
    run_source as _run_source,
    feedback_work_item,
    load_feedback_source,
)
from packages.contracts.tasks.facts import BUILD_VERIFIED_CHECK_ID


def _current_entry(connection, task):
    # 同一任务返工前后的合入记录都会保留，旧记录可能仍有通过的报告。
    entry_id = connection.scalar(select(merge_queue.c.entry_id).where(
        merge_queue.c.task_id == task["task_id"],
    ).order_by(merge_queue.c.position.desc()).limit(1))
    if not entry_id:
        raise TaskBoundaryError("integration_final_candidate_required")
    entry = read_entry(connection, entry_id)
    if (entry.state not in {"awaiting_evidence", "applying", "merged"}
            or entry.project_id != task["project_id"] or entry.task_id != task["task_id"]):
        raise TaskBoundaryError("integration_attempt_not_current")
    return entry


def _evidence(connection, task, work_item_id, report_id, build_id):
    entry = _current_entry(connection, task)
    declaration = read_declaration(connection, task)
    acceptance = read_registered_reference(connection, task["project_id"], declaration.acceptance_assets_ref)
    if entry.acceptance_mode != acceptance.metadata.acceptance_mode:
        raise TaskBoundaryError("rework_candidate_binding_mismatch")
    if acceptance.metadata.acceptance_mode == "none":
        if report_id or not build_id:
            raise TaskBoundaryError("rework_build_required")
        if entry.state == "merged" and entry.build_operation_id != build_id:
            raise TaskBoundaryError("rework_candidate_binding_mismatch")
        build = verified_final_build(connection, task, entry, build_id)
        if build.record.fixed_inputs.definition.acceptance.mode != "none":
            raise TaskBoundaryError("rework_build_required")
        projection = build_completion_projection(build, entry, acceptance)
        candidate_id, commit = projection.candidate_ref.object_id, projection.commit
        evidence, environment = projection.evidence_ref, projection.environment_ref
        passed = {BUILD_VERIFIED_CHECK_ID}
    else:
        if not report_id:
            raise TaskBoundaryError("rework_verification_required")
        if entry.state == "merged" and entry.verification_report_id != report_id:
            raise TaskBoundaryError("rework_verification_not_current")
        attempt, view = verified_final(connection, task, entry, report_id)
        report = view.report
        if (build_id and build_id != report.build_operation_id
                or report.acceptance_assets_ref != acceptance.reference
                or report.evidence.environment_ref not in report.input_set.references):
            raise TaskBoundaryError("rework_candidate_binding_mismatch")
        passed = set(report.passed_check_ids)
        if (report.failed_check_ids or report.missing_check_ids or report.integrity_errors
                or not set(report.expected_check_ids) <= passed
                or not set(acceptance.metadata.required_check_ids) <= passed):
            raise TaskBoundaryError("rework_verification_incomplete")
        candidate_id, commit = report.candidate_id, attempt.snapshot.candidate_commit
        build_id, evidence, environment = report.build_operation_id, view.evidence_ref, report.evidence.environment_ref

    # 完成任务时控制版本会递增，检查历史组合时使用已通过验收的版本。
    effective = {**task, "control_revision": entry.control_revision} if task["state"] == "completed" else task
    developer = current_merge_candidates(connection, effective, entry.candidate).get(work_item_id)
    if developer is None or feedback_work_item(connection, task, developer, submitted=True)[0] != work_item_id:
        raise TaskBoundaryError("rework_candidate_binding_mismatch")
    return developer, passed, {
        "work_item_id": work_item_id, "candidate_id": candidate_id, "candidate_commit": commit,
        "developer_candidate_id": developer.candidate_id, "developer_candidate_commit": developer.candidate_commit,
        "build_operation_id": build_id, "verification_report_id": report_id,
        "evidence_ref": evidence.model_dump(mode="json"), "environment_ref": environment.model_dump(mode="json"),
        "source_input_set_ref": entry.source_input_set_ref.model_dump(mode="json"),
        "control_revision": entry.control_revision, "input_validity_revision": entry.input_validity_revision,
    }


def current_retest(connection, task, source_kind, report_id, build_id):
    """复用完成任务时的权限审计和输入检查，只读取测试人员已经提交的结论。"""
    declaration = read_declaration(connection, task)
    reader = FactReader(connection, task["project_id"], task["task_id"])
    policy = reader.read(declaration.human_test_policy_ref, "human_policy")
    if policy is None:
        raise TaskBoundaryError("human_test_policy_invalid")
    if source_kind != "human_test" and not policy.metadata.is_completion_gate:
        return None
    inputs = read_completion_inputs(reader, task, declaration)
    fact = read_human_fact(reader, inputs, declaration)
    if (inputs.merge is None or inputs.merge.verification_report_id != report_id
            or report_id is None and inputs.merge.build_operation_id != build_id
            or not fact.authorized_human_conclusion or not fact.applicable_to_final_input
            or not (fact.conclusion == "passed" or fact.conclusion == "skipped" and fact.skip_allowed)):
        raise TaskBoundaryError("rework_human_retest_required")
    return fact


def _retest_evidence(connection, task, source_kind, session_id, proof):
    fact = current_retest(connection, task, source_kind, proof["verification_report_id"], proof["build_operation_id"])
    if fact is None:
        if session_id is not None:
            raise TaskBoundaryError("rework_human_retest_unexpected")
        return None
    if fact.session_id != session_id:
        raise TaskBoundaryError("rework_human_retest_required")
    return fact.conclusion_evidence_ref.model_dump(mode="json")


def _verify_review(uow, actor, task, issue, run_id, proof):
    feedback = load_feedback_source(uow, actor, task, source_run_id=run_id)
    candidate = read_candidate_record(uow.connection, task, feedback["candidate_id"])
    reviewer = uow.connection.scalar(select(agent_runs.c.session_id).where(agent_runs.c.run_id == run_id))
    if (feedback["source_kind"] != "review" or candidate.build_operation_id != proof["build_operation_id"]
            or proof["verification_report_id"] and candidate.candidate_id != proof["candidate_id"]
            or feedback["candidate_commit"] != proof["candidate_commit"]
            or feedback["source_input_set_ref"] != proof["source_input_set_ref"]
            or feedback["work_item_id"] != issue.work_item_id
            or reviewer in {issue.owner_session_id, feedback["owner_session_id"]}
            or feedback["uncovered"]
            or any(item["severity"] == "blocking"
                   or (issue.source_kind == "review" and item["fingerprint"] == issue.fingerprint)
                   for item in feedback["issues"])):
        raise TaskBoundaryError("rework_review_incomplete")
    return candidate.candidate_id


def verify_rework_resolution_in_uow(uow, actor, task, issue, request):
    """调用方已锁定任务。每条返工项都必须有新候选和覆盖原失败项的证据。"""
    if issue.task_id != task["task_id"] or request.issue_id != issue.issue_id:
        raise TaskBoundaryError("rework_issue_not_found", status_code=404)
    developer, passed, proof = _evidence(
        uow.connection, task, issue.work_item_id, request.verification_report_id, request.build_operation_id,
    )
    candidate_operation_access(uow, actor, task, proof["build_operation_id"])
    candidate_operation_access(uow, actor, task, developer.freeze_operation_id)
    if issue.source_kind == "integration" or issue.candidate_id.startswith("candidate-"):
        new_id, new_commit = developer.candidate_id, developer.candidate_commit
    else:
        new_id, new_commit = proof["candidate_id"], proof["candidate_commit"]
    if new_id == issue.candidate_id or new_commit == issue.candidate_commit:
        raise TaskBoundaryError("rework_new_candidate_required")
    if not set(issue.check_ids) <= passed:
        raise TaskBoundaryError("rework_verification_incomplete")
    if issue.source_kind == "review" and request.review_run_id is None:
        raise TaskBoundaryError("rework_review_required")
    if request.review_run_id:
        proof["review_candidate_id"] = _verify_review(uow, actor, task, issue, request.review_run_id, proof)
    human = _retest_evidence(uow.connection, task, issue.source_kind, request.human_test_session_id, proof)
    return {
        **proof, "issue_id": issue.issue_id, "source_kind": issue.source_kind, "source_id": issue.source_id,
        "review_run_id": request.review_run_id, "human_test_session_id": request.human_test_session_id,
        "human_test_evidence_ref": human,
    }


def resolution_is_current(connection, task, resolution: dict) -> bool:
    """查看问题和完成任务时都要重新核对本次集成，避免沿用旧的解决记录。"""
    if resolution["source_kind"] == "review" and not resolution["review_run_id"]:
        return False
    try:
        _, _, current = _evidence(connection, task, resolution["work_item_id"],
                                  resolution["verification_report_id"], resolution["build_operation_id"])
        if any(resolution.get(key) != value for key, value in current.items()):
            return False
        human = _retest_evidence(
            connection, task, resolution["source_kind"], resolution["human_test_session_id"], current,
        )
        if human != resolution["human_test_evidence_ref"]:
            return False
        if resolution["review_run_id"]:
            effective = {**task, "control_revision": current["control_revision"]}
            kind, request, handoff = _run_source(
                SimpleNamespace(connection=connection), effective, resolution["review_run_id"],
            )
            review = handoff.get("review") or {}
            if (kind != "review" or request.context.review.candidate_id != resolution["review_candidate_id"]
                    or request.context.input_set_ref.model_dump(mode="json") != current["source_input_set_ref"]
                    or review.get("candidate_id") != resolution["review_candidate_id"]
                    or any(review.get(key) != current[key] for key in (
                        "candidate_commit", "source_input_set_ref", "build_operation_id"))):
                return False
    except (TaskBoundaryError, BuildBoundaryError):
        return False
    return True
