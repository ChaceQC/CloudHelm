"""保存 Run 的会话历史与请求引用，分析和调查的结果不进入开发任务流程。"""

from hashlib import sha256
import json
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert

from database.notifications import AGENT_STREAM_CHANNEL, notify_in_uow
from modules.common.errors import TaskBoundaryError
from modules.tasks.records import contract_digest
from modules.projects.deployment_store import update_deployment_analysis_result_in_uow
from modules.sync.events import append_event
from packages.contracts.agent.sessions import AGENT_RUN_EVENT_SCHEMA, AgentRunEventPayload
from packages.contracts.agent.turns import TurnResult
from packages.contracts.common.references import EngineeringRef
from modules.common.errors import RunDisqualified
from modules.agent_runtime.admission import check_readonly_budget, current_run
from .operations import operation_payload_digest
from .stream_store import mark_archived_stream_seq_in_uow
from .tables import agent_histories, agent_model_requests, agent_runs, agent_sessions


def _strip_json_nul(value: Any) -> Any:
    """递归移除 JSON 字符串与字典键中的 NUL 空字节（\\x00），避免 PostgreSQL JSONB 写入报错。"""
    if isinstance(value, str):
        return value.replace("\x00", "") if "\x00" in value else value
    if isinstance(value, list):
        return [_strip_json_nul(item) for item in value]
    if isinstance(value, dict):
        return {
            (k.replace("\x00", "") if isinstance(k, str) and "\x00" in k else k): _strip_json_nul(v)
            for k, v in value.items()
        }
    return value


def archive_history(db, incoming, history):
    key = incoming.committed_history.digest
    if history is not None:
        cleaned = _strip_json_nul(json.loads(history))
        cleaned_raw = json.dumps(cleaned, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        key = "sha256:" + sha256(cleaned_raw).hexdigest()
        db.execute(insert(agent_histories).values(history_key=key, session_id=incoming.session_id,
            value_json=cleaned).on_conflict_do_nothing())
    # 每次请求都留在费用记录中，工作流只存最近的请求引用。
    ids = tuple(db.scalars(select(agent_model_requests.c.request_record_id)
        .where(agent_model_requests.c.run_id == incoming.run_id)
        .order_by(agent_model_requests.c.request_sequence.desc()).limit(12)))
    reference = EngineeringRef(kind="history", object_id=incoming.session_id,
        revision=str(incoming.expected_session_version + 1), digest=key, digest_algorithm="sha256")
    return reference, ids[::-1]


def _resolve_autopilot_client(explicit_client):
    if explicit_client is not None:
        return explicit_client
    from modules.agent_runtime import workflows as agent_workflows

    app = getattr(agent_workflows, "_application", None)
    if app is not None and getattr(app, "client", None) is not None:
        return app.client
    from modules.workflow import autopilot as wf_autopilot

    runtime = getattr(wf_autopilot, "_runtime", None)
    if runtime is not None and getattr(runtime, "client", None) is not None:
        return runtime.client
    return None


def finish_readonly(uow, stored, request, history, failure, handoff, checked, epoch_id, *, client=None):
    """结束原 Run。权限、委托或输入已变化时仅归档历史，不发布分析或诊断。"""
    if stored["result_json"] is not None:
        return stored["result_json"]
    db, incoming = uow.connection, request.runtime_input
    interruption = None
    try:
        _, session, run, _, _ = current_run(uow, incoming.run_id)
        check_readonly_budget(db, request, finishing=True)
    except RunDisqualified:
        session = db.execute(select(agent_sessions).where(
            agent_sessions.c.session_id == incoming.session_id).with_for_update()).mappings().one()
        run = db.execute(select(agent_runs).where(
            agent_runs.c.run_id == incoming.run_id).with_for_update()).mappings().one()
        if run["result_json"] is not None:
            return run["result_json"]
        interruption = "agent_run_cancelled" if run["cancel_requested_at"] else "agent_result_requires_review"
    except TaskBoundaryError as error:
        failure = error.code
    reference, ids = archive_history(db, incoming, history)
    state = "interrupted" if interruption else "failed" if failure else "succeeded"
    refs = ()
    if state == "succeeded" and checked is not None:
        verified, evidence = checked
        output = EngineeringRef(kind="delivery", object_id=incoming.run_id, revision="deployment-analysis-r1",
            authority="agent-runtime", digest=contract_digest(verified), digest_algorithm="sha256")
        refs = (output,)
        update_deployment_analysis_result_in_uow(
            db,
            analysis_id=incoming.analysis_id,
            handoff_json=verified.model_dump(mode="json"),
            evidence_json=evidence,
            output_ref_json=output.model_dump(mode="json"),
        )
    elif state == "succeeded":
        refs = (EngineeringRef(kind="delivery", object_id=incoming.run_id, revision="incident-investigation-r1",
            authority="agent-runtime", digest=operation_payload_digest(handoff), digest_algorithm="sha256"),)
    turn = TurnResult(run_id=incoming.run_id, outcome="submitted" if refs else "continue_required",
        history_delta=reference, request_records=ids, delivery_refs=refs,
        reason_code=interruption or failure or handoff["reason"])
    result = {"state": state, "turn": turn.model_dump(mode="json")}
    if state == "succeeded":
        result["handoff"] = handoff
    db.execute(update(agent_runs).where(agent_runs.c.run_id == incoming.run_id).values(
        state=state, result_json=result))
    db.execute(update(agent_sessions).where(agent_sessions.c.session_id == incoming.session_id).values(
        state="completed" if state == "succeeded" else "paused", version=session["version"] + 1,
        history_key=reference.digest, epoch_id=epoch_id or request.policy.epoch_id))
    mark_archived_stream_seq_in_uow(db, incoming.session_id)
    notify_in_uow(db, AGENT_STREAM_CHANNEL, incoming.run_id)
    append_event(db, command_id=run["source_command_id"], project_id=request.context.project_id,
        aggregate_kind="agent_run", aggregate_id=incoming.run_id, aggregate_version=run["request_count"] + 2,
        event_id="agent-run-finished-" + incoming.run_id, event_type="agent_run.finished",
        schema_version=AGENT_RUN_EVENT_SCHEMA, payload=AgentRunEventPayload(
            run_id=incoming.run_id, session_id=incoming.session_id, **request.owner_ids,
            state=state, outcome=turn.outcome, reason_code=turn.reason_code))
    if incoming.incident_id:
        effective_client = _resolve_autopilot_client(client)
        if effective_client is not None:
            from modules.workflow.hooks import call_hook

            call_hook(
                "operations.enqueue_auto_remediation",
                db,
                client=effective_client,
                project_id=request.context.project_id,
                incident_id=incoming.incident_id,
                trigger_key=f"after-inv-{incoming.run_id}",
                command_id=run["source_command_id"],
                trigger_kind="investigation_finished",
                related_object_kind="agent_run",
                related_object_id=incoming.run_id,
            )
    return result
