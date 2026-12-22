"""临时 PostgreSQL、托管 Git、Hub 与离线模型的部署分析联验。"""

from contextlib import closing
from datetime import UTC, datetime
from functools import partial
from importlib import import_module
import json
import subprocess
from types import SimpleNamespace
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from database.connection import create_engine_from_settings
from database.uow import UnitOfWork
from modules.agent_runtime import application as runtime
from modules.agent_runtime.context import read_context_spec_in_uow
from modules.agent_runtime.model_config_application import ModelConfigApplication
from modules.collaboration.application import TaskApplication
from modules.collaboration.facts import read_declaration
from modules.collaboration.guards import read_task
from modules.collaboration.records import read_registered_reference
from modules.collaboration.reference_inputs import ReferenceTaskApplication
from modules.collaboration.tables import task_inputs, tasks, work_items
from modules.identity.actors import AuthoritativeResource
from modules.identity.authorization import authorize_current
from modules.identity.bootstrap import IdentityMaintenance
from modules.operations.repair_source import register_task_commit
from modules.projects.deployment_tables import deployment_adoptions
from modules.projects.tables import projects
from modules.workflow.tables import workflow_bindings
from modules.workspaces.git_objects import managed_repository_slot
from modules.workspaces.tables import workspaces
from packages.contracts.p1.identity_requests import DisableUserRequest
from packages.contracts.p2.model_configs import UpsertModelConfigRequest
from packages.contracts.p2.task_agent import StartTaskAgentRequest
from scripts.p1.check_deployment_requirements import _import
from scripts.p4_sessions_fixture import ROOT, guard, isolated_hub, services
from scripts.p4_sessions_workspace import engineering
from scripts.p6_autopilot_dev_check import _sse_tool_call
from scripts.static_site.prepare import prepare


def exercise(hub, worker, maintenance):
    repo = hub.directory / "handbook"
    prepare(repo)
    entry = _import(hub, repo)
    source = entry.source_ref.model_dump(mode="json")
    app = import_module("services.hub-api.app").create_app()
    auth = import_module("services.hub-api.auth")
    installation = SimpleNamespace(management_origin="http://testserver", preview_domain="preview.invalid")
    app.state.runtime = SimpleNamespace(pools=hub.api, agents=hub.agents, tasks=hub.tasks,
        reference_tasks=ReferenceTaskApplication(hub.api.normal, ROOT, dbos_client=hub.client),
        preview_environments=SimpleNamespace(installation=installation))
    app.dependency_overrides[auth.normal_actor] = app.dependency_overrides[auth.control_actor] = lambda: hub.actor
    config = UpsertModelConfigRequest(config_id="analysis", display_name="部署分析离线验证", auth_mode="none",
        api_protocol="openai_chat_completions", base_url="https://offline.invalid/v1",
        default_model_name="offline", set_as_default=True,
        models=({"model_id": "offline", "pricing": {"basis": "custom", "currency": "USD", "token_unit": 1000,
                 "short": {"input_rate": "0.01", "output_rate": "0.01"}}},))
    code, saved = ModelConfigApplication(hub.api.normal, hub.api.control).upsert_config(
        hub.actor, config, project_id="handbook", idempotency_key="config")
    assert code == 201, saved.code
    model_calls = []
    path = "site/package.json"

    def reply(request):
        payload = json.loads(request.content)
        tools = {tool["function"]["name"] for tool in payload["tools"]}
        assert tools == {"deployment_read_source", "deployment_check_spec", "deployment_read_target",
                         "deployment_read_result", "final_result"}, tools
        model_calls.append(len(model_calls) + 1)
        calls = (
            ("deployment_read_source", {"path": ".env"}),
            ("deployment_read_target", {"binding_id": "unassigned"}),
            ("deployment_read_result", {"result_id": "verification-unassigned"}),
            ("deployment_read_source", {"path": path}),
            ("deployment_check_spec", {"path": "compose.yaml", "content": "services:\n  site:\n    build: site\n"}),
            ("final_result", {"summary": "仅有站点，缺少 Compose 和项目描述。", "findings": [
                {"description": "站点使用 npm。", "evidence": [{"path": path, "start_line": 1, "end_line": 1}]}],
                "proposed_changes": [{"path": "site/Dockerfile", "reason": "构建静态页面", "content": "FROM scratch\n"},
                    {"path": "compose.yaml", "reason": "声明站点", "content": "services:\n  site:\n    build: site\n"}],
                "required_inputs": [], "questions": [], "unsupported": [], "checks_to_repeat": ["site.home"]}),
        )
        if len(model_calls) == 2:
            assert "deployment_source_unavailable" in str(payload["messages"])
        if len(model_calls) in (3, 4):
            assert "deployment_reference_unavailable" in str(payload["messages"])
        return _sse_tool_call("offline", f"call-{len(model_calls)}", *calls[len(model_calls) - 1])

    agent = runtime.AgentRuntimeApplication(hub.worker.normal, hub.client, control_engine=hub.worker.control,
                                           deployment_loader=worker.load_deployment_materials)
    registry = import_module("services.dev-runner.engineering_registry")
    with closing(TestClient(app)) as http, patch.object(registry, "EngineeringRegistry", return_value=worker.registry), \
            patch.object(runtime, "run_turn", partial(runtime.run_turn, transport=httpx.MockTransport(reply))):
        base = "/api/projects/handbook/deployment-analyses"

        def post(route, body, key, status):
            response = http.post(route, json=body, headers={"Idempotency-Key": key})
            data = response.json()
            assert response.status_code == status, (route, response.status_code, data.get("code"))
            return data

        body = {"source_ref": source, "reason": "检查站点部署文件", "budget": {"amount": "1", "currency": "USD"}}
        assert http.get(base).json()["sources"] == [source]
        post(base, dict(body, reason="PASSWORD=fixture"), "secret", 422)
        denied = post(base, {**body, "budget": {"amount": "0", "currency": "USD"}}, "budget", 409)
        assert "budget" in denied["code"], denied["code"]
        with UnitOfWork(hub.api.normal) as uow:
            assert not uow.connection.scalar(select(func.count()).select_from(tasks))
        started = post(base, body, "start", 202)
        assert post(base, body, "start", 202) == started
        post(base, dict(body, reason="变更"), "start", 409)
        detail = base + "/" + started["analysis_id"]
        queued = http.get(detail).json()
        assert queued["state"] == "queued" and queued["run"]["workspace_id"] is None
        view = hub.tasks.query(hub.actor, started["task_id"])
        attempt = StartTaskAgentRequest(**guard(view), work_item_id=queued["run"]["work_item_id"])
        code, refusal = hub.agents.start(hub.actor, started["task_id"], attempt, idempotency_key="develop")
        assert code == 403 and refusal.code == "deployment_analysis_role_mismatch"
        result = agent.advance_session(started["run_id"])
        assert result["state"] == "succeeded", (result["turn"]["reason_code"], len(model_calls))
        view = http.get(detail).json()
        assert view["task_state"] == "completed" and view["completion_report_id"]
        assert view["run"]["outcome"] == "submitted" and len(view["run"]["evidence_refs"]) == 1
        assert hub.tasks.report(hub.actor, started["task_id"]).basis.required_check_ids[0] == "deployment.structure"
        assert view["handoff"]["proposed_changes"][0]["diff"].startswith("--- /dev/null")
        assert len(view["run"]["requests"]) == 6 and all(r["calculated_cost"] for r in view["run"]["requests"])
        with UnitOfWork(hub.api.normal) as uow:
            db = uow.connection
            assert not db.scalar(select(func.count()).select_from(workspaces))
            assert list(db.scalars(select(workflow_bindings.c.workflow_name))) == ["agent_runtime.advance.v1"]
        adoption = {"expected_source_ref": source, "decision": "create_work_item", "selected_paths": ["site/Dockerfile"],
            "development": {"title": "补齐构建文件", "goal": "为观星手册补齐构建文件", "budget": body["budget"],
                "acceptance": "handbook-v2", "resource_policy": "project-development", "human_test": "disabled"}}
        url = detail + "/adoptions"
        post(url, dict(adoption, expected_source_ref=dict(source, revision="0" * 40)), "old", 409)
        post(url, dict(adoption, selected_paths=["site/other"]), "other", 422)
        saved = post(url, adoption, "adopt", 201)
        assert post(url, adoption, "adopt", 201) == saved
        post(url, adoption, "second", 409)
        assert http.get(detail).json()["adoption"] == saved
        with UnitOfWork(hub.api.normal) as uow:
            db = uow.connection
            assert db.scalar(select(func.count()).select_from(deployment_adoptions)) == 1
            task = read_task(db, saved["task_id"])
            declaration = read_declaration(db, task)
            policy = read_registered_reference(db, "handbook", declaration.resource_scope_ref).metadata
            assert policy.writable_paths == ("site/Dockerfile",)
            key = db.scalar(select(task_inputs.c.input_set_key).where(task_inputs.c.task_id == saved["task_id"]))
            refs = read_registered_reference(db, "handbook", key).metadata.input_set.references
            assert len(refs) == 6 and all("reference-" not in ref.object_id for ref in refs)
            assert db.scalar(select(work_items.c.work_item_id).where(work_items.c.task_id == saved["task_id"])) == saved["work_item_id"]
        task = hub.tasks.query(hub.actor, saved["task_id"])
        code, developer = hub.agents.start(hub.actor, task.task_id, StartTaskAgentRequest(
            **guard(task), work_item_id=saved["work_item_id"]), idempotency_key="start-selected")
        assert code == 202, developer.code
        with UnitOfWork(hub.worker.normal) as uow:
            current, _, run, request, _ = runtime.current_run(uow, developer.run_id)
            spec = read_context_spec_in_uow(uow, current, run, request)
            assert [change["path"] for change in spec.deployment_changes] == ["site/Dockerfile"]
            assert spec.workspace.base_commit == source["revision"]

        cancel = post(base, body, "cancel-analysis", 202)
        waiting = http.get(base + "/" + cancel["analysis_id"]).json()
        stop = post("/api/tasks/" + cancel["task_id"] + "/cancel", {"expected_version": waiting["version"],
             "expected_control_revision": waiting["control_revision"], "cancel_reason": "停止分析"}, "stop", 202)
        result = agent.advance_session(cancel["run_id"])
        assert result["state"] == "interrupted" and result["turn"]["reason_code"] == "agent_run_cancelled"
        assert len(model_calls) == 6
        control = TaskApplication(hub.worker.normal, hub.worker.control, hub.client)
        assert control.run_control(stop["command_id"]).state == "cancelled"

        model_calls.clear()
        another = post(base, body, "source-only", 202)
        assert agent.advance_session(another["run_id"])["state"] == "succeeded"
        record = {"expected_source_ref": source, "decision": "record_source"}
        origin = base + "/" + another["analysis_id"] + "/adoptions"
        registered = post(origin, record, "only", 201)
        assert registered["task_id"] is None and registered["work_item_id"] is None
        model_calls.clear()
        stale = post(base, body, "before-change", 202)
        assert agent.advance_session(stale["run_id"])["state"] == "succeeded"
        git = entry.source_record.source
        bare = hub.directory / "git" / managed_repository_slot(git)
        first = subprocess.check_output(["git", "rev-parse", "HEAD~2"], cwd=repo, encoding="utf-8").strip()
        subprocess.run(["git", "update-ref", git.target_branch, first, source["revision"]], cwd=bare, check=True)
        assert post(base + "/" + stale["analysis_id"] + "/adoptions", adoption, "stale", 409)["code"] == "deployment_source_changed"
        assert post(url, adoption, "adopt", 201) == saved
        with UnitOfWork(hub.api.normal) as uow:
            auth = authorize_current(uow, hub.actor, AuthoritativeResource("handbook", "project", "handbook"),
                                     "fact.archive")
            latest = register_task_commit(uow.connection, "handbook", git.source_id, first,
                                          datetime.now(UTC), auth.envelope)
            revision = uow.connection.scalar(select(projects.c.revision).where(projects.c.project_id == "handbook"))
        development = dict(adoption["development"], acceptance="handbook-v1", expected_project_revision=revision,
            source_ref=latest.model_dump(mode="json"), writable_paths=["site/Dockerfile"])
        project_tasks = "/api/projects/handbook/project-tasks"
        wrong = post("/api/projects/handbook/reference-tasks", {
            "expected_project_revision": revision, "title": "观星手册", "goal": "防止使用便签输入",
        }, "wrong-project", 422)
        assert wrong["code"] == "project_task_inputs_required"
        post(project_tasks, dict(development, writable_paths=["acceptance/test.py"]), "protected", 422)
        created = post(project_tasks, development, "project-task", 201)
        assert post(project_tasks, development, "project-task", 201) == created
        new_task = hub.tasks.query(hub.actor, created["task"]["task_id"])
        caps = hub.agents.capabilities(hub.actor, new_task.task_id, new_task.work_items[0].work_item_id)
        assert caps.managed_source.available and caps.build_candidate_mutable_paths == ("site/Dockerfile",)

        revoked = post(base, dict(body, source_ref=development["source_ref"]), "revoked", 202)
        calls = []

        def revoke(request):
            calls.append(request.method)
            maintenance.disable_user(DisableUserRequest(user_id="owner"))
            return _sse_tool_call("offline", "call-revoked", "deployment_read_source", {"path": path})

        with patch.object(runtime, "run_turn", partial(runtime.run_turn, transport=httpx.MockTransport(revoke))):
            result = agent.advance_session(revoked["run_id"])
        assert calls == ["POST"] and result["state"] != "succeeded"
        print("部署分析、独立报告、请求计费、撤权、预算回滚、采纳去重、分支变化、六项输入、开发上下文与取消通过。")


if __name__ == "__main__":
    with isolated_hub() as (fixture, session), services(fixture, session) as hub, engineering(hub) as worker:
        engine = create_engine_from_settings(fixture.settings("migrator"), purpose="maintenance")
        try:
            exercise(hub, worker, IdentityMaintenance(engine))
        finally:
            engine.dispose()
