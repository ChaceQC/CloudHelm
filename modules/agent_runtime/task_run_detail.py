"""Read a single owned Run and project its bounded public facts."""

from sqlalchemy import and_, func, select

from modules.common.errors import TaskBoundaryError
from modules.tasks.tables import task_wait_conditions
from modules.common.url_safety import sanitize_url_for_display
from packages.contracts.agent.sessions import (
    ReadonlyAgentRunDetail,
    TaskAgentHandoffFinding,
    TaskAgentHandoffSummary,
    TaskAgentRunDetail,
)
from .billing_tables import agent_model_request_results
from .billing_totals import budget_summary, readonly_totals
from .operation_tables import agent_operation_waits
from modules.common.text_safety import safe_context_text
from .sse_parser import safe_identifier
from .tables import agent_histories, agent_model_requests, agent_run_stream_chunks, agent_runs, agent_sessions
from .task_queries import (
    _EMPTY_HISTORY, _tool_call_events, _tool_history_boundaries, _tool_history_messages,
)
from .tool_summaries import summarize_tool_arguments, summarize_tool_output


_TOOL_LIMIT = 256
_REQUEST_LIMIT = 128
_WAIT_LIMIT = 64
_OPERATION_LIMIT = 128
_EVIDENCE_LIMIT = 64
_TOOL_SUMMARY_MAX_CHARS = 512
_TOOL_ARGUMENTS_SUMMARY_MAX_CHARS = 512
_TOOL_OUTPUT_SUMMARY_MAX_CHARS = 1024

_OPERATION_TOOLS = {
    "submit_operation", "query_operation", "await_operation", "workspace.create_file", "workspace.apply_patch",
    "workspace.delete_file", "workspace.submit_candidate", "workspace.prepare_environment",
    "workspace.control_environment", "build.request",
}
_RESULT_SUMMARIES = {
    "accepted": "operation_accepted", "registered": "operation_result_registered", "rejected": "tool_request_rejected",
    "unknown": "tool_result_unknown", "running": "operation_running", "succeeded": "operation_succeeded",
    "failed": "operation_failed", "passed": "check_passed",
}
_WORKSPACE_REJECTIONS = frozenset({
    "workspace_not_materialized", "workspace_operation_pending", "workspace_already_materialized",
    "agent_workspace_environment_not_ready", "workspace_development_environment_must_be_disposed_before_build",
})
_BUILD_PREFLIGHT_REJECTIONS = frozenset({
    "project_descriptor_required", "workspace_project_descriptor_invalid",
    "build_project_delivery_required", "build_acceptance_unsupported",
    "build_candidate_compose_missing", "build_candidate_file_missing",
    "build_migration_chain_unsupported", "build_frontend_source_metadata_mismatch",
    "backend_source_members_or_bounds_mismatch", "backend_fixed_source_digest_mismatch",
    "backend_source_file_unsupported", "backend_source_changed_during_read",
    "frontend_source_members_or_bounds_mismatch", "frontend_fixed_source_digest_mismatch",
    "frontend_recipe_seed_install_options_mismatch",
})


def _project_handoff(raw_handoff) -> TaskAgentHandoffSummary | None:
    if not isinstance(raw_handoff, dict):
        return None
    reason = raw_handoff.get("reason")
    summary = raw_handoff.get("summary")
    next_action = raw_handoff.get("next_action")
    if not (isinstance(reason, str) and reason and isinstance(summary, str) and summary
            and isinstance(next_action, str) and next_action):
        return None
    findings = []
    raw_findings = raw_handoff.get("findings")
    if isinstance(raw_findings, list):
        for item in raw_findings[:32]:
            if not isinstance(item, dict):
                continue
            severity = item.get("severity")
            path = item.get("path")
            line = item.get("line")
            title = item.get("title")
            item_reason = item.get("reason")
            if (severity in {"blocking", "advisory"} and isinstance(path, str) and path
                    and type(line) is int and line >= 1
                    and isinstance(title, str) and title and isinstance(item_reason, str) and item_reason):
                findings.append(TaskAgentHandoffFinding(
                    severity=severity,
                    path=safe_context_text(path)[:512],
                    line=line,
                    title=safe_context_text(title)[:160],
                    reason=safe_context_text(item_reason)[:1024],
                ))
    uncovered = []
    raw_uncovered = raw_handoff.get("uncovered")
    if isinstance(raw_uncovered, list):
        for entry in raw_uncovered[:16]:
            if isinstance(entry, str) and entry.strip():
                uncovered.append(safe_context_text(entry.strip())[:256])
    cand_op = raw_handoff.get("candidate_operation_id")
    report_id = raw_handoff.get("report_id")
    tool_calls = raw_handoff.get("tool_calls")
    repeated = raw_handoff.get("repeated_feedback_calls")
    max_no_progress = raw_handoff.get("max_no_progress_calls")
    try:
        return TaskAgentHandoffSummary(
            reason=reason,
            summary=safe_context_text(summary)[:2048],
            next_action=safe_context_text(next_action)[:1024],
            candidate_operation_id=cand_op if isinstance(cand_op, str) and 1 <= len(cand_op) <= 160 else None,
            report_id=report_id if isinstance(report_id, str) and 1 <= len(report_id) <= 160 else None,
            tool_calls=tool_calls if type(tool_calls) is int and tool_calls >= 0 else None,
            repeated_feedback_calls=repeated if type(repeated) is int and repeated >= 0 else None,
            max_no_progress_calls=max_no_progress if type(max_no_progress) is int and max_no_progress >= 1 else None,
            findings=tuple(findings),
            uncovered=tuple(uncovered),
        )
    except ValueError:
        return None


def _read_waits(connection, task_id, run, deferred_result):
    waits, conditions = agent_operation_waits, task_wait_conditions
    scope = waits.c.from_run_id == run["run_id"]
    ordering = [waits.c.wait_condition_id.desc()]
    if deferred_result is not None:
        incoming = and_(waits.c.continuation_run_id == run["run_id"],
                        waits.c.wait_condition_id == deferred_result["object_id"])
        scope = scope | incoming
        # Keep the exact continuation wait even if the outgoing wait list fills its limit.
        ordering.insert(0, incoming.desc())
    return connection.execute(select(
        waits.c.wait_condition_id, waits.c.from_run_id, waits.c.tool_call_id, waits.c.operation_id,
        waits.c.reply_deadline, waits.c.timed_out_at,
        waits.c.continuation_run_id, conditions.c.state, conditions.c.required_for_completion,
        conditions.c.resume_blocked_reason,
    ).select_from(waits.join(conditions)).where(
        scope, waits.c.session_id == run["session_id"], conditions.c.task_id == task_id,
    ).order_by(*ordering).limit(_WAIT_LIMIT + 1)).mappings().all()


def _non_negative_int(value) -> int | None:
    return value if type(value) is int and value >= 0 else None


def _bounded_ms(value) -> int | None:
    return value if type(value) is int and 0 <= value <= 86_400_000 else None


def _clip_summary(value: str | None, limit: int) -> str | None:
    if not isinstance(value, str) or not value:
        return None
    if len(value) <= limit:
        return value
    if limit <= 1:
        return value[:limit]
    return value[: limit - 1].rstrip() + "…"


def _read_requests(connection, run_id, *, default_model_name: str | None = None):
    requests, observations = agent_model_requests, agent_model_request_results
    latest = select(func.max(observations.c.revision)).where(
        observations.c.request_record_id == requests.c.request_record_id,
    ).correlate(requests).scalar_subquery()
    rows = connection.execute(select(
        requests.c.request_record_id, requests.c.reserved_cost, requests.c.created_at,
        observations.c.calculated_cost, observations.c.billed_amount, observations.c.billed_currency,
        observations.c.result_json, observations.c.revision.label("observation_revision"),
        observations.c.reconciliation_evidence_ref,
    ).select_from(requests.outerjoin(observations, and_(
        observations.c.request_record_id == requests.c.request_record_id, observations.c.revision == latest,
    ))).where(requests.c.run_id == run_id).order_by(requests.c.request_sequence.desc()).limit(
        _REQUEST_LIMIT + 1)).mappings().all()
    fallback_model = safe_identifier(default_model_name)
    projected = []
    for row in rows[:_REQUEST_LIMIT]:
        res_json = row["result_json"] if isinstance(row["result_json"], dict) else {}
        usage = res_json.get("usage") if isinstance(res_json.get("usage"), dict) else {}
        raw_tier = res_json.get("service_tier")
        service_tier = raw_tier if isinstance(raw_tier, str) and raw_tier else None
        model_name = safe_identifier(res_json.get("response_model")) or fallback_model
        projected.append({
            "request_record_id": row["request_record_id"],
            "state": "observed" if row["observation_revision"] is not None else "unknown",
            "service_tier": service_tier,
            "reserved_cost": format(row["reserved_cost"], "f"),
            "calculated_cost": format(row["calculated_cost"], "f") if row["calculated_cost"] is not None else None,
            "billed_amount": format(row["billed_amount"], "f") if row["billed_amount"] is not None else None,
            "billed_currency": row["billed_currency"],
            "observation_revision": row["observation_revision"],
            "reconciliation_evidence_ref": row["reconciliation_evidence_ref"],
            "model_name": model_name,
            "input_tokens": _non_negative_int(usage.get("input_tokens")),
            "cached_input_tokens": _non_negative_int(usage.get("cached_input_tokens")),
            "output_tokens": _non_negative_int(usage.get("output_tokens")),
            "latency_ms": _bounded_ms(res_json.get("latency_ms")),
            "created_at": row["created_at"],
        })
    return projected, len(rows) > _REQUEST_LIMIT


def _tool_return_summary(tool, value):
    if not isinstance(value, dict):
        return "tool_result_recorded", None
    # Only these Gateway routes return authoritative operation references at these paths.
    operation = value if tool in _OPERATION_TOOLS else None
    if tool in {"build.result", "review.evidence"}:
        operation = value.get("build")
    operation_id = operation.get("operation_id") if isinstance(operation, dict) else None
    state_source = operation if isinstance(operation, dict) else value
    status = state_source.get("status") or state_source.get("state")
    if tool == "build.result" and isinstance(state_source.get("record"), dict):
        operation_id = state_source["record"].get("operation_id")
    if tool in {"await_operation", "query_operation"} and status == "registered" and isinstance(operation_id, str):
        result = value.get("result") if tool == "query_operation" else value
        registration = result.get("registration") if isinstance(result, dict) else None
        if isinstance(registration, dict):
            if operation_id.startswith("build-operation-"):
                status = registration.get("state")
            elif operation_id.startswith("workspace-candidate-"):
                status = "succeeded" if registration.get("applicable") else "unknown"
    if tool == "web.search":
        status = value.get("status")
        query = safe_context_text(str(value.get("query") or ""))[:120]
        if status == "ok":
            count = value.get("result_count")
            count_text = f"results={count}" if type(count) is int else "ok"
            summary = f"web_search_ok ({count_text}): {query}" if query else f"web_search_ok ({count_text})"
            return summary[:240], None
        code = value.get("code") if isinstance(value.get("code"), str) else "web_search_rejected"
        summary = f"{code}: {query}" if query else code
        return summary[:240], None
    if tool == "web.fetch":
        status = value.get("status")
        target = sanitize_url_for_display(str(value.get("final_url") or value.get("url") or ""))
        if status == "ok":
            http_status = value.get("status_code")
            http_part = f"HTTP {http_status}" if type(http_status) is int else "ok"
            summary = f"web_fetch_ok ({http_part}): {target}" if target else f"web_fetch_ok ({http_part})"
            return summary[:240], None
        code = value.get("code") if isinstance(value.get("code"), str) else "web_fetch_rejected"
        summary = f"{code}: {target}" if target else code
        return summary[:240], None
    if tool in {"verification.finalize", "verification.result"} and "usable" in value:
        if value["usable"] and value.get("result") == "passed":
            return "verification_passed", None
        return ("verification_failed" if value.get("result") == "failed" else "verification_unusable"), None
    if tool.startswith("subagent."):
        if tool == "subagent.integrate" and isinstance(value.get("merged"), bool):
            return ("subagent_merged" if value["merged"] else "subagent_merge_conflict"), None
        status_text = value.get("status")
        if isinstance(status_text, str) and status_text:
            return f"subagent_{status_text}", None
    summary = _RESULT_SUMMARIES.get(status, "tool_result_recorded") if isinstance(status, str) else "tool_result_recorded"
    code = value.get("code")
    if status == "rejected" and isinstance(code, str) and (
            code in _WORKSPACE_REJECTIONS or tool == "build.request" and code in _BUILD_PREFLIGHT_REJECTIONS):
        summary = code
    return summary, operation_id if isinstance(operation_id, str) and 1 <= len(operation_id) <= 160 else None


def _read_stream_tool_results(connection, run_id) -> tuple[dict[tuple[str, str], dict], dict[str, dict]]:
    rows = connection.execute(
        select(agent_run_stream_chunks.c.payload_json)
        .where(
            agent_run_stream_chunks.c.run_id == run_id,
            agent_run_stream_chunks.c.kind == "tool_result",
        )
        .order_by(agent_run_stream_chunks.c.seq.asc())
    ).scalars().all()
    by_call_status: dict[tuple[str, str], dict] = {}
    by_call: dict[str, dict] = {}
    for payload in rows:
        if not isinstance(payload, dict):
            continue
        call_id = payload.get("tool_call_id")
        if not isinstance(call_id, str) or not call_id:
            continue
        status = payload.get("tool_status")
        if isinstance(status, str) and status:
            by_call_status[(call_id, status)] = payload
        by_call[call_id] = payload
    return by_call_status, by_call


def _read_tool_timeline(connection, run, waits, continuation_wait):
    boundaries = _tool_history_boundaries(run)
    if not boundaries:
        return [], [], False
    session_id = run["session_id"]
    rows = connection.execute(select(agent_histories.c.history_key, agent_histories.c.value_json).where(
        agent_histories.c.session_id == session_id,
        agent_histories.c.history_key.in_([key for key in boundaries if key != _EMPTY_HISTORY]),
    )).mappings()
    histories = {(session_id, row["history_key"]): row["value_json"] for row in rows}
    messages, previous_count, incomplete = _tool_history_messages(session_id, boundaries, histories)
    permitted = set(run["start_json"]["context"]["tool_names"])
    calls = _tool_call_events(run["run_id"], messages, previous_count, permitted, continuation_wait)
    by_call = {(wait["from_run_id"], wait["tool_call_id"]): wait["operation_id"] for wait in waits}
    stream_by_status, stream_by_call = _read_stream_tool_results(connection, run["run_id"])
    events, operation_ids = [], []
    for call in reversed(calls):
        kind, tool_call_id = call["kind"], call["tool_call_id"]
        if not 1 <= len(tool_call_id) <= 160:
            incomplete = True
            continue
        operation_id = by_call.get((call["call_run_id"], tool_call_id))
        summary = None
        arguments_summary = None
        output_summary = None
        duration_ms = None
        ok = None
        if kind == "call":
            arguments_summary = summarize_tool_arguments(call["tool_name"], call.get("args"))
        elif kind == "return":
            summary, result_operation = _tool_return_summary(call["tool_name"], call["result"])
            operation_id = operation_id or result_operation
            output_summary, ok = summarize_tool_output(call["tool_name"], call["result"], is_retry=False)
            chunk = stream_by_status.get((tool_call_id, "returned")) or stream_by_call.get(tool_call_id)
            if chunk is not None:
                duration_ms = _bounded_ms(chunk.get("duration_ms"))
                if output_summary is None and isinstance(chunk.get("output_summary"), str) and chunk["output_summary"]:
                    output_summary = chunk["output_summary"][:1024]
                if ok is None and isinstance(chunk.get("ok"), bool):
                    ok = chunk["ok"]
        elif kind == "retry":
            summary = call["result"]
            output_summary, ok = summarize_tool_output(
                call["tool_name"], call.get("raw_content", call["result"]), is_retry=True,
            )
            chunk = stream_by_status.get((tool_call_id, "retry")) or stream_by_call.get(tool_call_id)
            if chunk is not None:
                duration_ms = _bounded_ms(chunk.get("duration_ms"))
                if output_summary is None and isinstance(chunk.get("output_summary"), str) and chunk["output_summary"]:
                    output_summary = chunk["output_summary"][:1024]
        if operation_id is not None and operation_id.startswith(("msg-", "prop-", "subagent-wait-")):
            operation_id = None
        if operation_id is not None:
            operation_ids.append(operation_id)
        if len(events) == _TOOL_LIMIT:
            incomplete = True
            continue
        events.append({
            "kind": kind,
            "tool_call_id": tool_call_id,
            "tool_name": call["tool_name"],
            "call_run_id": call["call_run_id"],
            "operation_id": operation_id,
            "summary": _clip_summary(summary, _TOOL_SUMMARY_MAX_CHARS),
            "arguments_summary": _clip_summary(arguments_summary, _TOOL_ARGUMENTS_SUMMARY_MAX_CHARS),
            "output_summary": _clip_summary(output_summary, _TOOL_OUTPUT_SUMMARY_MAX_CHARS),
            "duration_ms": duration_ms,
            "ok": ok,
        })
    return events, operation_ids, incomplete


def query_agent_run_in_uow(uow, task, run_id, *, analysis_id=None, incident_id=None):
    """调用方已在同一事务内检查业务对象的读取权限。"""
    connection, task_id = uow.connection, task["task_id"] if task else None
    run = connection.execute(select(agent_runs).join(agent_sessions).where(
        agent_runs.c.run_id == run_id,
        agent_sessions.c.task_id == task_id,
        agent_sessions.c.analysis_id == analysis_id,
        agent_sessions.c.incident_id == incident_id,
        agent_sessions.c.deleted_at.is_(None),
    )).mappings().one_or_none()
    if run is None:
        raise TaskBoundaryError("agent_run_not_found", status_code=404)

    start, result = run["start_json"], run["result_json"] or {}
    incoming, context = start["runtime_input"], start["context"]
    turn = result.get("turn", {})
    deferred_result = incoming.get("deferred_results")
    waits = _read_waits(connection, task_id, run, deferred_result) if task_id else ()
    continuation_wait = None
    if deferred_result is not None:
        continuation_wait = next((wait for wait in waits if wait["wait_condition_id"] == deferred_result["object_id"]
                                  and wait["continuation_run_id"] == run_id), None)
    events, tool_operations, timeline_truncated = _read_tool_timeline(
        connection, run, waits[:_WAIT_LIMIT], continuation_wait)
    requests, requests_truncated = _read_requests(
        connection, run_id, default_model_name=start.get("policy", {}).get("model_name"),
    )

    evidence = turn.get("delivery_refs", ())
    # Resolved handoff facts are written by the Runtime after checking domain ownership and applicability.
    handoff = result.get("handoff", {}) if evidence else {}
    projected_handoff = _project_handoff(result.get("handoff"))
    detail = dict(
        session_id=run["session_id"], run_id=run_id, state=run["state"], request_count=run["request_count"],
        reserved_cost=format(run["reserved_cost"], "f"), created_at=run["created_at"],
        started_at=run["started_at"], deadline_at=run["deadline_at"],
        tool_protocol_revision=start["policy"]["tool_protocol_revision"],
        reason_code=turn.get("reason_code"), outcome=turn.get("outcome"),
        handoff_summary=projected_handoff.summary[:240] if projected_handoff else None,
        tool_timeline=events, requests=requests, evidence_refs=evidence[:_EVIDENCE_LIMIT], handoff=projected_handoff,
    )
    truncated = timeline_truncated or requests_truncated or len(evidence) > _EVIDENCE_LIMIT
    if not task_id:
        currency = context["budget_currency"]
        totals = readonly_totals(connection, analysis_id, incident_id, currency)
        return ReadonlyAgentRunDetail(**detail, analysis_id=analysis_id, incident_id=incident_id,
            budget=budget_summary(totals, currency, context["budget_limit"]), truncated=truncated)
    candidate, review = handoff.get("candidate", {}), handoff.get("review") or {}
    workspace = (context.get("work_item_spec") or {}).get("workspace")
    operations = tuple(dict.fromkeys(operation_id for operation_id in (
        *(wait["operation_id"] for wait in waits[:_WAIT_LIMIT]),
        candidate.get("freeze_operation_id"), review.get("build_operation_id"), *tool_operations,
    ) if operation_id is not None and not operation_id.startswith(("msg-", "prop-", "subagent-wait-"))))
    return TaskAgentRunDetail(
        **detail, task_id=task_id, work_item_id=context["work_item_id"],
        workspace_id=workspace["workspace_id"] if workspace else None,
        work_item_revision=context["work_item_revision"], input_set_ref=incoming["input_set"],
        waits=waits[:_WAIT_LIMIT], operation_ids=operations[:_OPERATION_LIMIT],
        verification_report_id=handoff.get("verification", {}).get("report_id") or review.get("verification_report_id"),
        truncated=truncated or len(waits) > _WAIT_LIMIT or len(operations) > _OPERATION_LIMIT,
    )
