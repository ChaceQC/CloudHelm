"""Read feedback from persisted Runs and current fixed-candidate evidence."""

from hashlib import sha256

import rfc8785
from sqlalchemy import select

from modules.agent_runtime.tables import agent_runs, agent_sessions
from modules.collaboration.errors import TaskBoundaryError
from modules.collaboration.records import reference_key
from modules.collaboration.tables import work_items
from modules.delivery.queries import read_build_intent
from modules.integration.candidates import _current_input, _operation_access, _read
from modules.integration.validity import verification_view
from modules.workspaces.tables import workspaces
from packages.contracts.p0.core_contracts import TurnResult
from packages.contracts.p2.review_agent import ReviewFinding
from packages.contracts.p2.runtime import RuntimeStartRequest


def _fingerprint(*parts):
    return "sha256:" + sha256(rfc8785.dumps(list(parts))).hexdigest()


def _run_source(uow, task, run_id):
    row = uow.connection.execute(select(agent_runs).join(
        agent_sessions, agent_sessions.c.session_id == agent_runs.c.session_id,
    ).where(agent_runs.c.run_id == run_id, agent_sessions.c.task_id == task["task_id"])).mappings().one_or_none()
    if row is None:
        raise TaskBoundaryError("rework_source_run_not_found", status_code=404)
    if row["state"] != "succeeded" or row["result_json"] is None:
        raise TaskBoundaryError("rework_source_run_not_ready")
    request = RuntimeStartRequest.model_validate(row["start_json"])
    result = row["result_json"]
    handoff = result.get("handoff") or {}
    reasons = {"agent_review_feedback_ready": ("review", "agent-review-r1"),
               "agent_verification_report_ready": ("verification", "agent-verification-r1")}
    if handoff.get("reason") not in reasons:
        raise TaskBoundaryError("rework_source_run_not_ready")
    kind, revision = reasons[handoff["reason"]]
    turn = TurnResult.model_validate(result["turn"])
    incoming = request.runtime_input
    digest = "sha256:" + sha256(rfc8785.dumps(handoff)).hexdigest()
    if (result.get("state") != "succeeded" or incoming.task_id != task["task_id"]
            or incoming.run_id != run_id or incoming.session_id != row["session_id"]
            or incoming.expected_task_control_revision != task["control_revision"]
            or incoming.expected_input_validity_revision != task["input_validity_revision"]
            or turn.run_id != run_id or turn.outcome != "submitted" or turn.reason_code != handoff["reason"]
            or not any(ref.object_id == run_id and ref.revision == revision
                       and ref.authority == "agent-runtime" and ref.digest == digest
                       for ref in turn.delivery_refs)):
        raise TaskBoundaryError("rework_source_run_binding_mismatch")
    if ((kind == "review" and (request.policy.role != "reviewer" or request.context.review is None))
            or (kind == "verification" and (request.policy.role != "verifier"
                                             or request.context.verification is None))):
        raise TaskBoundaryError("rework_source_run_binding_mismatch")
    return kind, request, handoff


def _work_item(uow, task, snapshot):
    if (snapshot.freeze_operation_id.startswith("merge-attempt-")
            or snapshot.candidate_id.startswith("integration-candidate-")):
        raise TaskBoundaryError("rework_workspace_candidate_required")
    binding = snapshot.binding
    row = uow.connection.execute(select(work_items.c.work_item_id, work_items.c.owner_session_id).select_from(
        workspaces.join(work_items, (workspaces.c.task_id == work_items.c.task_id)
                        & (workspaces.c.work_item_id == work_items.c.work_item_id)),
    ).where(workspaces.c.workspace_id == binding.workspace_id, workspaces.c.project_id == task["project_id"],
            workspaces.c.task_id == task["task_id"], workspaces.c.work_item_id == binding.work_item_id,
            work_items.c.task_id == task["task_id"],
            work_items.c.run_requirements_json["assignment"]["transferred_to"].astext.is_(None))).mappings().one_or_none()
    if row is None or binding.project_id != task["project_id"] or binding.task_id != task["task_id"]:
        raise TaskBoundaryError("rework_source_work_item_unavailable")
    return row["work_item_id"], row["owner_session_id"]


def _candidate(uow, actor, task, candidate_id):
    candidate = _read(uow.connection, task, candidate_id)
    _operation_access(uow, actor, task, candidate.build_operation_id)
    if (candidate.control_revision != task["control_revision"]
            or candidate.input_validity_revision != task["input_validity_revision"]
            or _current_input(uow.connection, task) != reference_key(task["project_id"], candidate.source_input_set_ref)):
        raise TaskBoundaryError("rework_source_input_stale")
    _, build = read_build_intent(uow.connection, candidate.build_operation_id)
    snapshot = build.fixed_inputs.candidate
    if (build.task_id != task["task_id"] or build.project_id != task["project_id"]
            or build.fixed_inputs.source_input_set_ref != candidate.source_input_set_ref):
        raise TaskBoundaryError("rework_source_candidate_binding_mismatch")
    return candidate, build


def _review(uow, actor, task, run_id, request, handoff):
    from modules.agent_runtime.review import read_review_evidence_in_uow
    from modules.agent_runtime.source_context import secret_context_path

    candidate, build, facts = read_review_evidence_in_uow(uow, actor, task, request)
    stored = handoff.get("review") or {}
    keys = ("candidate_id", "candidate_commit", "baseline_commit", "input_set_ref",
            "source_input_set_ref", "environment_ref", "evidence_refs")
    if (any(stored.get(key) != facts[key] for key in keys)
            or stored.get("build_operation_id") != build.operation_id
            or stored.get("build_state") != facts["build"]["state"]
            or stored.get("verification_report_id") != request.context.review.verification_report_id
            or stored.get("verification_result") != facts["verification"].get("result", "missing")
            or stored.get("verification_applicability") != facts["verification"].get("applicability")
            or stored.get("decision") != "feedback_only"
            or (request.context.review.verification_report_id is not None
                and facts["verification"].get("applicability") != "valid")):
        raise TaskBoundaryError("rework_review_evidence_binding_mismatch")
    if len(handoff["findings"]) > 16:
        raise TaskBoundaryError("rework_source_issue_limit")
    issues = []
    for data in handoff["findings"]:
        finding = ReviewFinding.model_validate(data)
        refs = [ref.model_dump(mode="json") for ref in finding.evidence_refs]
        if secret_context_path(finding.path) or any(ref not in facts["evidence_refs"] for ref in refs):
            raise TaskBoundaryError("rework_review_evidence_binding_mismatch")
        issues.append({"fingerprint": _fingerprint("review", finding.path, str(finding.line), finding.title),
                       "title": finding.title, "reason": finding.reason, "severity": finding.severity,
                       "path": finding.path, "line": finding.line, "check_ids": [], "evidence_refs": refs})
    return candidate, build.fixed_inputs.candidate, {
        "source_id": run_id, "source_kind": "review", "candidate_id": candidate.candidate_id,
        "issues": issues, "evidence_refs": facts["evidence_refs"], "uncovered": handoff["uncovered"]}


def _search_failure(connection, task, snapshot, report, report_refs):
    """只把完整报告中能定位到一份开发代码的搜索失败交回原工作项。"""
    from modules.collaboration.revision_inputs import _SEARCH_CHECKS
    from modules.integration.composition import latest_composition
    from modules.integration.merge_builds import read_current_integration_snapshot
    from modules.integration.merge_validity import merge_composition

    checks = {key for key in report.expected_check_ids if key.startswith("P3-search.")}
    profile = next((name for name, pair in _SEARCH_CHECKS.items() if checks == set(pair)), None)
    failed = set(report.failed_check_ids)
    if (profile is None or report.evidence.result != "failed" or report.integrity_errors
            or report.missing_check_ids or not failed or failed - checks):
        raise TaskBoundaryError("rework_workspace_candidate_required")
    http, page = _SEARCH_CHECKS[profile]
    if http in failed:
        path, check, title = "backend/app/routes.py", http, "便签搜索接口验收失败"
    elif http in report.passed_check_ids:
        path, check, title = "frontend/src/App.tsx", page, "便签搜索接口已通过，页面验收失败"
    else:
        raise TaskBoundaryError("rework_verification_incomplete")

    _, entry = read_current_integration_snapshot(connection, task, snapshot)
    current = merge_composition(connection, task)
    if entry.state != "awaiting_evidence" or current is None:
        raise TaskBoundaryError("rework_workspace_candidate_required")
    combined, _, inputs, by_item = current
    if combined != entry.candidate or inputs != entry.source_input_set_ref or inputs != report.source_input_set_ref:
        raise TaskBoundaryError("rework_verification_binding_mismatch")
    # 同一任务锁下，merge_composition 已核对最新组合、每份开发候选及文件分工。
    sources = latest_composition(connection, task).sources
    owners = [source for source in sources if path in source.writable_paths]
    if len(owners) != 1:
        raise TaskBoundaryError("rework_source_work_item_unavailable")
    original = by_item[owners[0].work_item_id]
    if profile == "keyword":
        steps = "用 keyword 参数分别搜索“周报”和“无匹配”，核对请求、返回的标题和页面列表。"
    else:
        scope = "标题或正文" if profile == "body" else "标题"
        steps = (f"用 q 参数搜索“周报”，应返回{scope}包含该词的便签。把“周报草稿”改为“总结”并保存，"
                 "再新增“旅行安排”，核对每次保存后重新查询的结果，最后清空搜索词。")
    issue = {"fingerprint": _fingerprint("verification", "check", check), "title": title,
        "reason": f"组合 {entry.candidate.candidate_id} 的最终提交 {snapshot.candidate_commit} 未通过 {check}。"
                  f"使用 docs/acceptance/p3/search-cases.json 中的样例。{steps}",
        "severity": "blocking", "path": path, "line": None, "check_ids": list(report.failed_check_ids),
        "evidence_refs": report_refs}
    return original, issue


def _verification(uow, actor, task, report_id, request=None, handoff=None):
    view = verification_view(uow.connection, task, report_id)
    report = view.report
    if view.applicability != "valid":
        raise TaskBoundaryError("rework_verification_not_current")
    candidate, build = _candidate(uow, actor, task, report.candidate_id)
    snapshot = build.fixed_inputs.candidate
    if (report.report_id != report_id or report.build_operation_id != build.operation_id
            or report.source_ref.revision != snapshot.candidate_commit
            or report.source_input_set_ref != candidate.source_input_set_ref
            or report.control_revision != candidate.control_revision
            or report.input_validity_revision != candidate.input_validity_revision):
        raise TaskBoundaryError("rework_verification_binding_mismatch")
    if request is not None:
        from modules.agent_runtime.verification import read_verification_candidate_in_uow

        checked, checked_build = read_verification_candidate_in_uow(uow, actor, task, request)
        stored = handoff.get("verification") or {}
        if (checked != candidate or checked_build != build or request.context.verification.round_id != report.round_id
                or handoff.get("report_id") != report_id or stored.get("report_id") != report_id
                or stored.get("candidate_id") != candidate.candidate_id
                or stored.get("candidate_commit") != snapshot.candidate_commit
                or stored.get("evidence_ref") != view.evidence_ref.model_dump(mode="json")
                or stored.get("applicability") != "valid"):
            raise TaskBoundaryError("rework_verification_binding_mismatch")
    report_refs = [view.evidence_ref.model_dump(mode="json")]
    refs = [item.evidence_ref.model_dump(mode="json") for item in candidate.evidence] + report_refs
    source = {"source_id": report_id, "source_kind": "verification", "evidence_refs": refs, "uncovered": []}
    if snapshot.freeze_operation_id.startswith("merge-attempt-"):
        original, issue = _search_failure(uow.connection, task, snapshot, report, report_refs)
        return candidate, original, {**source, "candidate_id": original.candidate_id, "issues": [issue]}
    issues = []
    for status, ids in (("failed", report.failed_check_ids), ("missing", report.missing_check_ids)):
        for check_id in ids:
            issues.append({"fingerprint": _fingerprint("verification", "check", check_id),
                "title": "Verification check " + status, "reason": f"Check {check_id}: {status}.",
                "severity": "blocking", "path": None, "line": None, "check_ids": [check_id],
                "evidence_refs": report_refs})
    if (report.integrity_errors or report.evidence.result in {"unknown", "not_run"}
            or (report.evidence.result == "failed" and not report.failed_check_ids)):
        detail = "Report result: " + report.evidence.result + "."
        if report.integrity_errors:
            detail += " Integrity errors: " + ", ".join(report.integrity_errors) + "."
        if report.evidence.result in {"unknown", "not_run"}:
            detail += " Phase exit codes: " + (", ".join(
                f"{phase.phase}={phase.exit_code}" for phase in report.phases) or "none") + "."
        issues.append({"fingerprint": _fingerprint("verification", "integrity_or_unknown"),
            "title": "Verification integrity or result unresolved", "reason": detail,
            "severity": "blocking", "path": None, "line": None, "check_ids": list(report.expected_check_ids),
            "evidence_refs": report_refs})
    if len(issues) > 128:
        raise TaskBoundaryError("rework_source_issue_limit")
    return candidate, snapshot, {**source, "candidate_id": candidate.candidate_id, "issues": issues}


def load_feedback_source(uow, actor, task, *, source_run_id=None, verification_report_id=None):
    """Read original facts under the caller's Task authorization and row lock."""
    if (source_run_id is None) == (verification_report_id is None):
        raise TaskBoundaryError("rework_exactly_one_source_required", status_code=422)
    if task["input_status"] != "valid" or task["cancel_requested_at"] is not None:
        raise TaskBoundaryError("rework_source_input_stale")
    if source_run_id is not None:
        kind, request, handoff = _run_source(uow, task, source_run_id)
        if kind == "review":
            candidate, snapshot, result = _review(uow, actor, task, source_run_id, request, handoff)
        else:
            candidate, snapshot, result = _verification(uow, actor, task, handoff["report_id"], request, handoff)
    else:
        candidate, snapshot, result = _verification(uow, actor, task, verification_report_id)
    work_item_id, owner_session_id = _work_item(uow, task, snapshot)
    result.update(candidate_commit=snapshot.candidate_commit,
                  source_input_set_ref=candidate.source_input_set_ref.model_dump(mode="json"),
                  work_item_id=work_item_id, owner_session_id=owner_session_id,
                  control_revision=candidate.control_revision, input_validity_revision=candidate.input_validity_revision)
    return result


def human_rework_composition(connection, task, session_id):
    """按本轮人测所用的验收报告找到原组合，后续合入不能改变反馈的归属。"""
    from modules.integration.composition import latest_composition
    from modules.integration.human_test_tables import human_test_sessions
    from modules.integration.merge_tables import merge_queue

    candidate_id = connection.scalar(select(merge_queue.c.record_json["candidate"]["candidate_id"].astext)
        .join(human_test_sessions, human_test_sessions.c.task_id == merge_queue.c.task_id)
        .where(merge_queue.c.task_id == task["task_id"], merge_queue.c.state == "merged",
               human_test_sessions.c.session_id == session_id,
               merge_queue.c.record_json["verification_report_id"].astext
               == human_test_sessions.c.record_json["verification_report_id"].astext))
    return latest_composition(connection, task, candidate_id=candidate_id) if candidate_id else None


def load_human_feedback_source(uow, task, session):
    """Use the saved conclusion and the merge queue's original developer work item."""
    from modules.integration.human_test_records import current_verification
    from modules.integration.merge_records import entry_for_attempt

    if (session.task_id != task["task_id"] or session.project_id != task["project_id"]
            or session.state != "completed" or session.conclusion is None
            or session.conclusion.conclusion != "changes_requested" or session.feedback is None):
        raise TaskBoundaryError("rework_human_conclusion_required")
    view = current_verification(uow.connection, task, session)
    candidate = _read(uow.connection, task, session.candidate_id)
    _, build = read_build_intent(uow.connection, candidate.build_operation_id)
    snapshot = build.fixed_inputs.candidate
    if snapshot.freeze_operation_id.startswith("merge-attempt-"):
        entry = entry_for_attempt(uow.connection, snapshot.freeze_operation_id)
        if entry.state != "merged" or entry.task_id != task["task_id"]:
            raise TaskBoundaryError("rework_source_work_item_unavailable")
        original = entry.candidate
    else:
        original = snapshot
    work_item_id, owner_session_id = _work_item(uow, task, original)
    feedback = session.feedback
    detail = "\n".join(text for text in (
        feedback.summary, "Steps: " + feedback.steps if feedback.steps else "",
        "Expected: " + feedback.expected if feedback.expected else "",
        "Actual: " + feedback.actual if feedback.actual else "",
    ) if text)
    evidence_refs = [session.conclusion.evidence_ref.model_dump(mode="json"), view.evidence_ref.model_dump(mode="json")]
    issue = {"fingerprint": _fingerprint("human_test", feedback.summary), "title": feedback.summary[:160],
             "reason": detail[:16384], "severity": "blocking", "path": None, "line": None,
             "check_ids": [], "evidence_refs": evidence_refs}
    return {"source_id": session.session_id, "source_kind": "human_test", "issues": [issue],
        "candidate_id": session.candidate_id, "candidate_commit": snapshot.candidate_commit,
        "source_input_set_ref": candidate.source_input_set_ref.model_dump(mode="json"),
        "evidence_refs": evidence_refs, "work_item_id": work_item_id, "owner_session_id": owner_session_id,
        "control_revision": candidate.control_revision, "input_validity_revision": candidate.input_validity_revision}
