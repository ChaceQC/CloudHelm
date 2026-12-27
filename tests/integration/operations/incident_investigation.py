"""用部署分析检查中的同一项目验证自动调查、人工重试和迟到的费用记录。"""

import asyncio
from datetime import UTC, datetime
from functools import partial
import json
from unittest.mock import patch

import httpx
from sqlalchemy import insert, select, update

from database.uow import UnitOfWork
from modules.agent_runtime import application as runtime
from modules.agent_runtime.billing import RuntimeBilling
from modules.delivery.deployment_tables import environment_bindings
from packages.contracts.common.primitives import delivery_digest
from modules.identity.actors import actor_for_command
from modules.orchestration.operations_handlers import register_operations_autopilot_handlers
from modules.operations.incident_store import persist_incident
from modules.queries.application import QueryApplication
from modules.workflow.autopilot import run_autopilot_job
from modules.workflow.tables import autopilot_jobs
from packages.contracts.deployments.records import EnvironmentBinding
from packages.contracts.operations.incidents import Incident
from tests.e2e.universal_compose_release import _seed_release
from tests.fixtures.agent_mock import _sse_tool_call


def exercise_investigation(hub, agent, http, post, command_id):
    binding = EnvironmentBinding(binding_id="binding-live", project_id="handbook", environment_id="live",
        installation_id="installation-live", target_id="target-live", namespace="ch-" + "1" * 32)
    now = datetime.now(UTC)
    incident = Incident(incident_id="incident-site", project_id="handbook", binding_id=binding.binding_id,
        environment_id="live", group_key="site", source="container", reason="stopped", severity="critical",
        impact="站点未响应", status="investigating", opened_at=now, updated_at=now, first_failed_at=now,
        affected_services=("site",))
    register_operations_autopilot_handlers()
    with UnitOfWork(hub.api.normal) as uow:
        manifest = _seed_release(uow, project_id="handbook", actor=hub.actor, command_id=command_id,
            role_images={"site": ("site", "sha256:" + "1" * 64)}, descriptor=None, with_migrations=False,
            compose_source="services:\n  site:\n    build: ./site\n")
        uow.connection.execute(insert(environment_bindings).values(
            binding_id=binding.binding_id, project_id="handbook", environment_id="live",
            value_json=binding.model_dump(mode="json"), digest=delivery_digest(binding),
            confirmed_release_id=manifest.release_id, environment_revision=1))
    with UnitOfWork(hub.worker.normal) as uow:
        persist_incident(uow.connection, incident, "opened", command_id=command_id, client=hub.client)
        workflow_id = uow.connection.scalar(select(autopilot_jobs.c.workflow_id).where(
            autopilot_jobs.c.subject_id == incident.incident_id))
    outcome = run_autopilot_job(hub.worker.normal, hub.worker.control, hub.client, workflow_id)
    assert outcome["reason_code"] == "incident_investigation_queued", outcome
    url = "/api/projects/handbook/incidents/incident-site/investigation"
    queued = http.get(url).json()
    assert queued["run_state"] == "queued" and not queued["can_start"]
    assert queued["run"]["incident_id"] == incident.incident_id and "task_id" not in queued["run"]
    assert queued["report"]["release_id"] == manifest.release_id
    body = {"budget": queued["budget"]}
    assert post(url, body, "overlap", 409)["code"] == "agent_session_has_active_run"
    calls = iter((
        ("incident_read", {}),
        ("incident_version", {}),
        ("incident_evidence", {"service": "other"}),
        ("incident_evidence", {"service": "site"}),
        ("final_result", {"evidence": "站点未响应", "inferences": "服务可能停止", "unknowns": "未核实退出原因",
                          "suggestions": "核对日志后申请重启", "requested_action": "request_restart"}),
    ))

    def respond(request):
        payload = json.loads(request.content)
        tools = {tool["function"]["name"] for tool in payload["tools"]}
        assert tools == {"incident_read", "incident_version", "incident_evidence", "final_result"}
        name, arguments = next(calls)
        if name == "final_result":
            messages = str(payload["messages"])
            assert all(field in messages for field in (
                "站点未响应", manifest.source_commit, "incident_service_unavailable", "log_gap",
            ))
        return _sse_tool_call("offline", "call-" + name + arguments.get("service", ""), name, arguments)

    with patch.object(runtime, "run_turn", partial(runtime.run_turn, transport=httpx.MockTransport(respond))):
        completed = agent.advance_session(queued["run_id"])
    assert completed["state"] == "succeeded", completed["turn"]["reason_code"]
    view = http.get(url).json()
    assert view["agent_requested_action"] == "request_restart" and view["can_start"]
    assert view["run"]["budget"]["known_calculated_cost"] == "0.0075"
    queries = QueryApplication(hub.api.normal, "investigation")
    item, = queries.inbox(hub.actor, "handbook").incident_actions
    assert item.investigation_state == "succeeded" and item.suggested_action == "request_restart"
    different = {"budget": {"currency": "USD", "amount": "50"}}
    assert post(url, different, "different", 409)["code"] == "investigation_budget_mismatch"
    # 线上版本已移除，排队中的调查不能继续使用之前的诊断。
    stale = post(url, body, "stale-investigation", 202)
    change = update(environment_bindings).where(environment_bindings.c.binding_id == binding.binding_id)
    with hub.api.normal.begin() as db:
        db.execute(change.values(confirmed_release_id=None))
    assert agent.advance_session(stale["run_id"])["state"] == "interrupted"
    assert post(url, body, "missing-release", 409)["code"] == "investigation_release_changed"
    with hub.api.normal.begin() as db:
        db.execute(change.values(confirmed_release_id=manifest.release_id))
    manual = post(url, body, "manual", 202)
    assert post(url, body, "manual", 202) == manual
    item, = queries.inbox(hub.actor, "handbook").incident_actions
    assert item.investigation_state == "queued" and item.agent_summary is None
    assert http.get(url).json()["run"]["budget"] == view["run"]["budget"]

    # 请求已登记，Worker 在保存响应前中断。恢复时只核对原请求。
    admission = runtime.RuntimeAdmission(hub.worker.normal, manual["run_id"])
    request, owner, _ = admission.begin()
    record_id = asyncio.run(admission.model_request("sha256:" + "2" * 64, 100, read_spec=None))
    failed = agent.advance_session(manual["run_id"])
    assert failed["turn"]["reason_code"] == "model_request_reconciliation_required"
    investigation = http.get(url).json()
    assert not investigation["can_start"]
    pending = investigation["run"]
    assert pending["request_count"] == 1 and pending["budget"]["unknown_request_count"] == 1
    assert pending["requests"][0]["calculated_cost"] is None
    assert post(url, body, "pending", 409)["code"] == "model_request_reconciliation_required"
    scope = dict(incident_id=incident.incident_id, session_id=pending["session_id"], run_id=manual["run_id"],
                 permission_revision=request.context.permission_revision)
    usage = {"response_model": "offline", "usage": {"input_tokens": 100, "output_tokens": 20},
             "billed_currency": "USD", "billed_amount": "2", "bill_evidence_ref": "provider-bill"}
    with UnitOfWork(hub.worker.normal) as uow:
        actor = actor_for_command(uow, owner["command_id"])
    billing = RuntimeBilling(hub.worker.normal)
    asyncio.run(billing.reconcile(record_id, usage, actor=actor, scope=scope, evidence_ref="provider-bill"))
    assert agent.advance_session(manual["run_id"]) == failed
    archived = http.get(url).json()
    assert archived["run_state"] == "failed" and archived["agent_summary"] is None and not archived["can_start"]
    assert archived["run"]["budget"]["unknown_request_count"] == 0
    assert archived["run"]["budget"]["known_calculated_cost"] == "0.0087"
    assert archived["run"]["requests"][0]["request_record_id"] == record_id
    assert post(url, body, "exhausted", 409)["code"] == "model_budget_exhausted"
