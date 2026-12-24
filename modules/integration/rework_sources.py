"""读取审查 Run、正式验收报告和人工测试中的返工来源事实。"""

from __future__ import annotations

from hashlib import sha256

import rfc8785
from sqlalchemy import select

from modules.agent_runtime.source_context import safe_context_text
from modules.agent_runtime.tables import agent_runs, agent_sessions
from modules.collaboration.errors import TaskBoundaryError
from modules.collaboration.facts import read_declaration
from modules.collaboration.records import read_registered_reference, reference_key
from modules.collaboration.tables import work_items
from modules.delivery.queries import build_view, read_build_intent
from modules.integration.candidates import _current_input, _operation_access, _read
from modules.integration.validity import verification_view
from modules.workspaces.tables import workspaces
from packages.contracts.p0.core_contracts import TurnResult
from packages.contracts.p1.task_facts import AcceptanceMetadata
from packages.contracts.p2.review_agent import ReviewFinding
from packages.contracts.p2.runtime import RuntimeStartRequest

_MAX_REASON_BYTES = 16 * 1024
_MAX_REASON_CHARS = 16384
_MAX_LOG_SNIPPET = 4096
_MAX_CHANGED_PATHS = 64


def _fingerprint(*parts):
    return "sha256:" + sha256(rfc8785.dumps(list(parts))).hexdigest()


def _truncate_reason(text: str) -> str:
    cleaned = safe_context_text(text).replace("\x00", "").strip()
    if not cleaned:
        return "验收检查未通过。"
    if len(cleaned) > _MAX_REASON_CHARS:
        cleaned = cleaned[: _MAX_REASON_CHARS - 1] + "…"
    encoded = cleaned.encode("utf-8")
    if len(encoded) <= _MAX_REASON_BYTES:
        return cleaned
    ellipsis = "…".encode("utf-8")
    trimmed = encoded[: _MAX_REASON_BYTES - len(ellipsis)].decode("utf-8", errors="ignore")
    return trimmed + "…"


def _format_changed_paths(paths: tuple[str, ...]) -> str:
    if not paths:
        return ""
    shown = list(paths[:_MAX_CHANGED_PATHS])
    text = "候选变更文件：\n" + "\n".join(f"- {path}" for path in shown)
    if len(paths) > _MAX_CHANGED_PATHS:
        text += f"\n（其余 {len(paths) - _MAX_CHANGED_PATHS} 个文件已省略）"
    return text


def _clip_log(text: str | None, *, limit: int = _MAX_LOG_SNIPPET) -> str | None:
    if not text:
        return None
    cleaned = safe_context_text(text).replace("\x00", "").strip()
    if not cleaned:
        return None
    if len(cleaned) <= limit:
        return cleaned
    marker = "[...截断]\n"
    return marker + cleaned[-(limit - len(marker)):]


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
    reasons = {
        "agent_review_feedback_ready": ("review", "agent-review-r1"),
        "agent_verification_report_ready": ("verification", "agent-verification-r1"),
    }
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
    binding = snapshot.binding
    row = uow.connection.execute(select(work_items.c.work_item_id, work_items.c.owner_session_id).select_from(
        workspaces.join(work_items, (workspaces.c.task_id == work_items.c.task_id)
                        & (workspaces.c.work_item_id == work_items.c.work_item_id)),
    ).where(
        workspaces.c.workspace_id == binding.workspace_id,
        workspaces.c.project_id == task["project_id"],
        workspaces.c.task_id == task["task_id"],
        workspaces.c.work_item_id == binding.work_item_id,
        work_items.c.task_id == task["task_id"],
        work_items.c.run_requirements_json["assignment"]["transferred_to"].astext.is_(None),
    )).mappings().one_or_none()
    if row is None or binding.project_id != task["project_id"] or binding.task_id != task["task_id"]:
        raise TaskBoundaryError("rework_source_work_item_unavailable")
    return row["work_item_id"], row["owner_session_id"]


def _candidate(uow, actor, task, candidate_id):
    candidate = _read(uow.connection, task, candidate_id)
    _operation_access(uow, actor, task, candidate.build_operation_id)
    if (candidate.control_revision != task["control_revision"]
            or candidate.input_validity_revision != task["input_validity_revision"]
            or _current_input(uow.connection, task) != reference_key(
                task["project_id"], candidate.source_input_set_ref)):
        raise TaskBoundaryError("rework_source_input_stale")
    _, build = read_build_intent(uow.connection, candidate.build_operation_id)
    if (build.task_id != task["task_id"] or build.project_id != task["project_id"]
            or build.fixed_inputs.source_input_set_ref != candidate.source_input_set_ref):
        raise TaskBoundaryError("rework_source_candidate_binding_mismatch")
    return candidate, build


def _review(uow, actor, task, run_id, request, handoff):
    from modules.agent_runtime.review import read_review_evidence_in_uow
    from modules.agent_runtime.source_context import secret_context_path

    candidate, build, facts = read_review_evidence_in_uow(uow, actor, task, request)
    stored = handoff.get("review") or {}
    keys = (
        "candidate_id", "candidate_commit", "baseline_commit", "input_set_ref",
        "source_input_set_ref", "environment_ref", "evidence_refs",
    )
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
        issues.append({
            "fingerprint": _fingerprint("review", finding.path, str(finding.line), finding.title),
            "title": finding.title, "reason": finding.reason, "severity": finding.severity,
            "path": finding.path, "line": finding.line, "check_ids": [], "evidence_refs": refs,
        })
    from modules.integration.merge_builds import read_current_integration_snapshot

    _, entry = read_current_integration_snapshot(uow.connection, task, build.fixed_inputs.candidate)
    return candidate, build.fixed_inputs.candidate, entry.candidate, {
        "source_id": run_id, "source_kind": "review", "candidate_id": candidate.candidate_id,
        "issues": issues, "evidence_refs": facts["evidence_refs"], "uncovered": handoff["uncovered"],
    }


def _verification_issue_reason(
    check_id: str, status: str, phase, check, changed_paths: tuple[str, ...],
) -> str:
    status_label = "未通过" if status == "failed" else "缺少结果"
    sections = [f"检查项：{check_id}（状态：{status_label}）"]
    if check is not None:
        meta = [f"摘要：{check.summary}"]
        if check.exit_code is not None:
            meta.append(f"退出码：{check.exit_code}")
        if check.http_status is not None:
            meta.append(f"HTTP 状态码：{check.http_status}")
        if check.duration_ms is not None:
            meta.append(f"耗时：{check.duration_ms} ms")
        sections.append("；".join(meta))
    elif phase is not None and phase.failure_detail:
        sections.append(f"失败摘要：{phase.failure_detail}")

    err_tail = _clip_log(
        (check.stderr_tail if check is not None else None)
        or (phase.stderr_tail if phase is not None else None),
    )
    out_tail = _clip_log(
        (check.stdout_tail if check is not None else None)
        or (phase.stdout_tail if phase is not None else None),
    )
    if err_tail:
        sections.append("错误输出片段：\n" + err_tail)
    if out_tail:
        sections.append("标准输出片段：\n" + out_tail)
    changed_text = _format_changed_paths(changed_paths)
    if changed_text:
        sections.append(changed_text)
    return _truncate_reason("\n\n".join(sections))


def _verification(uow, actor, task, report_id, request=None, handoff=None):
    from modules.integration.merge_builds import read_current_integration_snapshot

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

    attempt, entry = read_current_integration_snapshot(uow.connection, task, snapshot)
    changed_paths = attempt.changed_paths if attempt is not None else ()
    report_refs = [view.evidence_ref.model_dump(mode="json")]
    refs = [item.evidence_ref.model_dump(mode="json") for item in candidate.evidence] + report_refs
    source = {"source_id": report_id, "source_kind": "verification", "evidence_refs": refs, "uncovered": []}

    check_lookup: dict[str, tuple[object, object | None]] = {}
    for phase in report.phases:
        for item in phase.checks:
            check_lookup[item.check_id] = (phase, item)
        for cid in (*phase.failed_check_ids, *phase.passed_check_ids):
            check_lookup.setdefault(cid, (phase, None))

    issues = []
    for status, ids in (("failed", report.failed_check_ids), ("missing", report.missing_check_ids)):
        for check_id in ids:
            phase, check = check_lookup.get(check_id, (None, None))
            title = f"验收检查 {check_id} {'未通过' if status == 'failed' else '缺少结果'}"[:160]
            issues.append({
                "fingerprint": _fingerprint("verification", "check", check_id),
                "title": title,
                "reason": _verification_issue_reason(check_id, status, phase, check, changed_paths),
                "severity": "blocking", "path": None, "line": None,
                "check_ids": [check_id], "evidence_refs": report_refs,
            })

    if (report.integrity_errors or report.evidence.result in {"unknown", "not_run"}
            or (report.evidence.result == "failed" and not report.failed_check_ids)):
        parts = [f"验收结论：{report.evidence.result}。"]
        if report.integrity_errors:
            parts.append("完整性异常：" + ", ".join(report.integrity_errors) + "。")
        if report.evidence.result in {"unknown", "not_run"}:
            phase_codes = ", ".join(f"{phase.phase}={phase.exit_code}" for phase in report.phases) or "无"
            parts.append(f"各阶段退出码：{phase_codes}。")
        changed_text = _format_changed_paths(changed_paths)
        if changed_text:
            parts.append(changed_text)
        issues.append({
            "fingerprint": _fingerprint("verification", "integrity_or_unknown"),
            "title": "验收结果不完整或存在完整性异常",
            "reason": _truncate_reason("\n\n".join(parts)),
            "severity": "blocking", "path": None, "line": None,
            "check_ids": list(report.expected_check_ids), "evidence_refs": report_refs,
        })
    if len(issues) > 128:
        raise TaskBoundaryError("rework_source_issue_limit")
    return candidate, snapshot, entry.candidate, {**source, "candidate_id": candidate.candidate_id, "issues": issues}


def load_feedback_source(uow, actor, task, *, source_run_id=None, verification_report_id=None):
    """在调用方持有的 Task 锁与授权下读取原始返工来源。"""
    if (source_run_id is None) == (verification_report_id is None):
        raise TaskBoundaryError("rework_exactly_one_source_required", status_code=422)
    if task["input_status"] != "valid" or task["cancel_requested_at"] is not None:
        raise TaskBoundaryError("rework_source_input_stale")
    if source_run_id is not None:
        kind, request, handoff = _run_source(uow, task, source_run_id)
        if kind == "review":
            candidate, snapshot, original, result = _review(uow, actor, task, source_run_id, request, handoff)
        else:
            candidate, snapshot, original, result = _verification(
                uow, actor, task, handoff["report_id"], request, handoff,
            )
    else:
        candidate, snapshot, original, result = _verification(uow, actor, task, verification_report_id)
    work_item_id, owner_session_id = _work_item(uow, task, original)
    result.update(
        candidate_commit=snapshot.candidate_commit,
        source_input_set_ref=candidate.source_input_set_ref.model_dump(mode="json"),
        work_item_id=work_item_id, owner_session_id=owner_session_id,
        control_revision=candidate.control_revision, input_validity_revision=candidate.input_validity_revision,
    )
    return result


def human_rework_composition(connection, task, session_id):
    """按本轮人工测试绑定的验收报告或构建记录找到原组合，后续合入不改变归属。"""
    from modules.integration.composition import latest_composition
    from modules.integration.human_test_tables import human_test_sessions
    from modules.integration.merge_tables import merge_queue

    session_json = connection.scalar(select(human_test_sessions.c.record_json).where(
        human_test_sessions.c.task_id == task["task_id"],
        human_test_sessions.c.session_id == session_id,
    ))
    if not isinstance(session_json, dict):
        return None
    report_id = session_json.get("verification_report_id")
    build_op_id = session_json.get("build_operation_id")
    if report_id:
        condition = merge_queue.c.record_json["verification_report_id"].astext == report_id
    elif build_op_id:
        condition = merge_queue.c.record_json["build_operation_id"].astext == build_op_id
    else:
        return None
    candidate_id = connection.scalar(
        select(merge_queue.c.record_json["candidate"]["candidate_id"].astext)
        .where(merge_queue.c.task_id == task["task_id"], merge_queue.c.state == "merged", condition)
        .order_by(merge_queue.c.position.desc())
        .limit(1)
    )
    return latest_composition(connection, task, candidate_id=candidate_id) if candidate_id else None


def _human_build_source(uow, task, session):
    """当 acceptance_mode 为 none 时，按合并队列的 build_operation_id 校验人工测试返工来源。"""
    from modules.integration.merge_records import entry_for_attempt

    declaration = read_declaration(uow.connection, task)
    acceptance = read_registered_reference(uow.connection, task["project_id"], declaration.acceptance_assets_ref).metadata
    if not isinstance(acceptance, AcceptanceMetadata) or acceptance.acceptance_mode != "none":
        raise TaskBoundaryError("human_test_candidate_not_current")
    if (task["input_status"] != "valid" or task["cancel_requested_at"] is not None
            or task["input_validity_revision"] != session.input_validity_revision
            or _current_input(uow.connection, task) != reference_key(task["project_id"], session.source_input_set_ref)
            or (task["state"] != "completed" and task["control_revision"] != session.control_revision)
            or session.build_operation_id is None or session.build_evidence_ref is None):
        raise TaskBoundaryError("human_test_candidate_not_current")
    _, build = read_build_intent(uow.connection, session.build_operation_id)
    bview = build_view(uow.connection, build)
    if (build.task_id != task["task_id"] or build.project_id != task["project_id"]
            or build.fixed_inputs.source_input_set_ref != session.source_input_set_ref
            or bview.state != "succeeded" or bview.content is None or not bview.content.applicable
            or bview.execution is None or not bview.execution.applicable):
        raise TaskBoundaryError("human_test_candidate_not_current")
    snapshot = build.fixed_inputs.candidate
    entry = entry_for_attempt(uow.connection, snapshot.freeze_operation_id)
    if (entry.state != "merged" or entry.task_id != task["task_id"]
            or entry.build_operation_id != session.build_operation_id):
        raise TaskBoundaryError("rework_source_work_item_unavailable")
    return snapshot, entry, [
        session.conclusion.evidence_ref.model_dump(mode="json"),
        session.build_evidence_ref.model_dump(mode="json"),
    ], build.control_revision, build.input_validity_revision


def load_human_feedback_source(uow, task, session):
    """按已保存的人工测试结论和合并队列原开发工作项构造返工来源。"""
    from modules.integration.human_test_records import current_verification
    from modules.integration.merge_records import entry_for_attempt

    if (session.task_id != task["task_id"] or session.project_id != task["project_id"]
            or session.state != "completed" or session.conclusion is None
            or session.conclusion.conclusion != "changes_requested" or session.feedback is None):
        raise TaskBoundaryError("rework_human_conclusion_required")

    if session.verification_report_id is not None:
        view = current_verification(uow.connection, task, session)
        candidate = _read(uow.connection, task, session.candidate_id)
        _, build = read_build_intent(uow.connection, candidate.build_operation_id)
        snapshot = build.fixed_inputs.candidate
        entry = entry_for_attempt(uow.connection, snapshot.freeze_operation_id)
        if entry.state != "merged" or entry.task_id != task["task_id"]:
            raise TaskBoundaryError("rework_source_work_item_unavailable")
        evidence_refs = [
            session.conclusion.evidence_ref.model_dump(mode="json"),
            view.evidence_ref.model_dump(mode="json"),
        ]
        control_revision = candidate.control_revision
        input_validity_revision = candidate.input_validity_revision
        source_input_set_ref = candidate.source_input_set_ref
    else:
        snapshot, entry, evidence_refs, control_revision, input_validity_revision = _human_build_source(
            uow, task, session,
        )
        source_input_set_ref = session.source_input_set_ref

    work_item_id, owner_session_id = _work_item(uow, task, entry.candidate)
    feedback = session.feedback
    detail = "\n".join(text for text in (
        feedback.summary,
        "复现步骤：" + feedback.steps if feedback.steps else "",
        "预期结果：" + feedback.expected if feedback.expected else "",
        "实际结果：" + feedback.actual if feedback.actual else "",
    ) if text)
    issue = {
        "fingerprint": _fingerprint("human_test", feedback.summary),
        "title": safe_context_text(feedback.summary)[:160],
        "reason": _truncate_reason(detail),
        "severity": "blocking", "path": None, "line": None,
        "check_ids": [], "evidence_refs": evidence_refs,
    }
    return {
        "source_id": session.session_id, "source_kind": "human_test", "issues": [issue],
        "candidate_id": session.candidate_id, "candidate_commit": snapshot.candidate_commit,
        "source_input_set_ref": source_input_set_ref.model_dump(mode="json"),
        "evidence_refs": evidence_refs, "work_item_id": work_item_id, "owner_session_id": owner_session_id,
        "control_revision": control_revision, "input_validity_revision": input_validity_revision,
    }
