"""Fast single-DB real-PostgreSQL + DBOS verification for Stage 1.2 autopilot development loop."""

from __future__ import annotations

from contextlib import closing
from datetime import UTC, datetime
from functools import partial
import importlib
import json
import time
from types import SimpleNamespace
from unittest.mock import patch

from dbos import DBOS, DBOSConfig, DBOSPortableJSONSerializer
from fastapi.testclient import TestClient
import httpx
from sqlalchemy import select

from database.connection import create_engine_from_settings
from database.uow import UnitOfWork
from modules.agent_runtime import application as runtime_app_module
from modules.agent_runtime.application import AgentRuntimeApplication
from modules.agent_runtime.autopilot_handlers import register_agent_autopilot_handlers
from modules.agent_runtime.model_config_application import ModelConfigApplication
from modules.agent_runtime.tables import agent_runs, agent_sessions
from modules.agent_runtime.workflows import register_agent_workflows
from modules.collaboration.application import TaskApplication
from modules.collaboration.reference_inputs import ReferenceTaskApplication
from modules.collaboration.workflows import register_task_workflows
from modules.projects.commands import ProjectApplication
from modules.projects.source_commands import SourceImportApplication
from modules.workflow.autopilot import AutopilotRuntime, clear_autopilot_handlers, register_autopilot_workflows
from modules.workflow.tables import autopilot_jobs
from modules.workflow.version import APPLICATION_NAME, APPLICATION_VERSION, AUTOPILOT_QUEUE, DBOS_SCHEMA
from modules.workspaces.source_import import ReferenceSourceImporter
from modules.workspaces.tables import workspace_candidates
from modules.workspaces.workflows import register_workspace_workflows
from packages.contracts.p1.identity_requests import CreateProjectApiRequest
from packages.contracts.p1.projects import ProjectAutomationSettings, UpdateProjectAutomationRequest
from packages.contracts.p1.source_requests import ImportReferenceSourceRequest
from packages.contracts.p1.task_requests import CancelTaskRequest, PauseTaskRequest
from packages.contracts.p2.model_configs import UpsertModelConfigRequest
from scripts.p4_sessions_fixture import PROJECT, ROOT, guard, isolated_hub, services
from scripts.p4_sessions_workspace import TemporaryRegistry, runtime as eng_runtime_module

QUEUES = ("orchestration", "control", "engineering", "models", "autopilot")


def _sse_tool_call(model: str, call_id: str, name: str, arguments: dict) -> httpx.Response:
    call = {
        "index": 0,
        "id": call_id,
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(arguments, ensure_ascii=False)},
    }
    chunk = {"id": f"mock-{call_id}", "object": "chat.completion.chunk", "created": int(time.time()), "model": model}
    frames = [
        {**chunk, "choices": [{"index": 0, "delta": {"role": "assistant", "tool_calls": [call]}, "finish_reason": None}]},
        {**chunk, "choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]},
        {**chunk, "choices": [], "usage": {"prompt_tokens": 120, "completion_tokens": 30, "total_tokens": 150}},
    ]
    data = "".join("data: " + json.dumps(frame, ensure_ascii=False) + "\n\n" for frame in frames) + "data: [DONE]\n\n"
    return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, content=data)


def _extract_context(messages: list[dict]) -> dict:
    for msg in messages:
        if msg.get("role") == "user" and isinstance(msg.get("content"), str):
            text = msg["content"]
            start = text.find("{")
            if start >= 0:
                try:
                    return json.loads(text[start:])
                except json.JSONDecodeError:
                    pass
    return {}


def _tool_returns(messages: list[dict]) -> list[tuple[str, dict]]:
    by_id: dict[str, str] = {}
    out: list[tuple[str, dict]] = []
    for msg in messages:
        for tc in msg.get("tool_calls") or ():
            by_id[tc["id"]] = tc["function"]["name"]
        if msg.get("role") == "tool":
            name = by_id.get(msg.get("tool_call_id", ""), "")
            try:
                content = json.loads(msg["content"])
            except Exception:
                content = {}
            out.append((name, content))
    return out


class ScenarioRouter:
    """Deterministic in-memory scripted responses keyed by task goal marker."""

    def __init__(self) -> None:
        self.seq = 0
        self.seen_turns: dict[str, int] = {}

    def _next_id(self, prefix: str) -> str:
        self.seq += 1
        return f"{prefix}-{self.seq}"

    def respond(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        model = body["model"]
        messages = body["messages"]
        ctx = _extract_context(messages)
        goal = str(ctx.get("task_goal") or ctx.get("work_item_goal") or "")
        returns = _tool_returns(messages)
        tool_names = {tool["function"]["name"] for tool in body.get("tools", ())}
        is_coordinator = "workspace_submit_candidate" not in tool_names

        if is_coordinator:
            if "[AMBIGUOUS]" in goal:
                return _sse_tool_call(model, self._next_id("amb"), "final_result", {
                    "reason": "human_decision_required",
                    "summary": "搜索范围不明确：方案 A 仅按标题匹配；方案 B 同时按标题和正文全文匹配。",
                    "next_action": "请确认采用方案 A 还是方案 B，确认后即可自动分工开发。",
                })
            if "[MULTI_PARALLEL]" in goal:
                return _sse_tool_call(model, self._next_id("plan-par"), "final_result", {
                    "reason": "plan_ready",
                    "summary": "拆分为前后端两个无依赖工作项并行开发。",
                    "next_action": "并行启动前后端开发并提交候选。",
                    "plan": {
                        "contract": "GET /api/notes?q=keyword 返回筛选结果。",
                        "developers": [
                            {
                                "key": "backend",
                                "goal": "[MULTI_PARALLEL] 实现后端搜索参数",
                                "deliverable": "后端接口",
                                "writable_paths": ["backend/app/routes.py"],
                                "depends_on": [],
                            },
                            {
                                "key": "frontend",
                                "goal": "[MULTI_PARALLEL] 实现前端搜索输入",
                                "deliverable": "前端页面",
                                "writable_paths": ["frontend/src/App.tsx"],
                                "depends_on": [],
                            },
                        ],
                    },
                })
            return _sse_tool_call(model, self._next_id("plan-dep"), "final_result", {
                "reason": "plan_ready",
                "summary": "先由后端交付接口候选，再唤醒前端接入。",
                "next_action": "启动后端开发，候选就绪后自动唤醒前端。",
                "plan": {
                    "contract": "GET /api/notes?q=keyword 返回按标题匹配的便签。",
                    "developers": [
                        {
                            "key": "backend",
                            "goal": "[MULTI_DEP] 后端提供搜索接口",
                            "deliverable": "后端接口候选",
                            "writable_paths": ["backend/app/routes.py"],
                            "depends_on": [],
                        },
                        {
                            "key": "frontend",
                            "goal": "[MULTI_DEP] 前端接入后端搜索接口",
                            "deliverable": "前端页面候选",
                            "writable_paths": ["frontend/src/App.tsx"],
                            "depends_on": ["backend"],
                        },
                    ],
                },
            })

        # Developer role scripts
        work_item_id = (ctx.get("work_item") or {}).get("id", "unknown")
        workspace_id = (ctx.get("workspace") or {}).get("workspace_id")

        if "[CONTINUE_LIMIT]" in goal:
            return _sse_tool_call(model, self._next_id("cont-only"), "final_result", {
                "reason": "continue_required",
                "summary": "继续梳理实现细节，留待下一轮完成。",
                "next_action": "下一轮继续开发。",
            })

        if "[NO_PROGRESS]" in goal:
            return _sse_tool_call(model, self._next_id("noprog"), "workspace_status", {
                "workspace_id": workspace_id,
            })

        # First round of [SINGLE_AUTO] returns continue_required to exercise cross-round auto-continue.
        if "[SINGLE_AUTO]" in goal and not returns:
            prior_continues = sum(
                1 for msg in messages
                for tc in (msg.get("tool_calls") or ())
                if tc["function"]["name"] == "final_result" and "continue_required" in tc["function"]["arguments"]
            )
            if prior_continues == 0:
                return _sse_tool_call(model, self._next_id("s-cont"), "final_result", {
                    "reason": "continue_required",
                    "summary": "已完成初步分析，下一轮提交候选。",
                    "next_action": "自动续跑并提交候选。",
                })

        # Standard developer completion script: status -> submit_candidate -> await_operation -> candidate_ready
        last_status = next((c for name, c in reversed(returns) if name == "workspace_status"), None)
        last_submit = next((c for name, c in reversed(returns) if name == "workspace_submit_candidate"), None)
        last_await = next((c for name, c in reversed(returns) if name == "await_operation"), None)

        if last_await is not None and last_submit is not None:
            op_id = last_submit["operation_id"]
            return _sse_tool_call(model, self._next_id(f"done-{work_item_id[:6]}"), "final_result", {
                "reason": "candidate_ready",
                "summary": "已冻结并核对有效候选版本。",
                "next_action": "进入下一阶段。",
                "candidate_operation_id": op_id,
            })
        if last_submit is not None:
            return _sse_tool_call(model, self._next_id("await-cand"), "await_operation", {
                "operation_id": last_submit["operation_id"],
            })
        if last_status is not None:
            binding = last_status["binding"]
            return _sse_tool_call(model, self._next_id("submit-cand"), "workspace_submit_candidate", {
                "workspace_id": binding["workspace_id"],
                "expected_workspace_revision": binding["workspace_revision"],
                "expected_write_generation": binding["write_generation"],
                "expected_manifest_digest": last_status["manifest_digest"],
            })
        return _sse_tool_call(model, self._next_id("ws-status"), "workspace_status", {
            "workspace_id": workspace_id,
        })


def _wait_until(predicate, *, timeout: float = 20.0, label: str = "condition"):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.05)
    raise AssertionError(f"timeout_waiting_for_{label}")


def _post_reference_task(client: TestClient, headers: dict, payload: dict, key: str):
    return client.post(
        f"/api/projects/{PROJECT}/reference-tasks",
        headers={**headers, "Idempotency-Key": key},
        json=payload,
    )


def _run(fixture, owner_session_id: str) -> dict[str, object]:
    router = ScenarioRouter()
    transport = httpx.MockTransport(router.respond)

    with services(fixture, owner_session_id) as hub:
        owner_token = (fixture.runtime_dir / "owner-session").read_text(encoding="utf-8").strip()
        projects_app = ProjectApplication(hub.api.normal)
        created_project = projects_app.create_project(
            hub.actor, CreateProjectApiRequest(project_id=PROJECT, name="全自动开发验证"),
            idempotency_key="p6-12-project",
        )
        assert created_project.status_code == 201, created_project.body.code
        project_rev = created_project.body.project.revision

        imports = SourceImportApplication(hub.api.normal, hub.api.control)
        accepted = imports.import_reference(
            hub.actor, PROJECT, ImportReferenceSourceRequest(expected_project_revision=project_rev),
            idempotency_key="p6-12-import",
        )
        assert accepted.status_code == 202, accepted.body.code
        worker_imports = SourceImportApplication(hub.worker.normal, hub.worker.control)
        with closing(ReferenceSourceImporter(
            hub.directory / "git", ROOT, worker_imports.resolve_import_operation,
        )) as importer:
            importer.import_reference(accepted.body.operation_id)
            worker_imports.finish_import(accepted.body.operation_id, importer)
        project_rev = accepted.body.project_revision

        # Register a default project model config (custom pricing so tiny budget triggers model_budget_exhausted).
        model_cfg = UpsertModelConfigRequest(
            config_id="p6-auto-model",
            display_name="离线自动流水线模型",
            api_protocol="openai_chat_completions",
            auth_mode="none",
            base_url="https://offline.invalid/v1",
            default_model_name="offline-auto",
            set_as_default=True,
            models=({
                "model_id": "offline-auto",
                "pricing": {
                    "basis": "custom",
                    "currency": "USD",
                    "token_unit": 1000,
                    "short": {"input_rate": "0.01", "output_rate": "0.01"},
                },
            },),
        )
        m_status, m_result = ModelConfigApplication(hub.api.normal, hub.api.control).upsert_config(
            hub.actor, model_cfg, project_id=PROJECT, idempotency_key="p6-12-model",
        )
        assert m_status == 201, m_result.code

        # Build HTTP TestClient wired to real ReferenceTaskApplication(dbos_client=hub.client).
        app = importlib.import_module("services.hub-api.app").create_app()
        preview_installation = SimpleNamespace(management_origin="http://testserver", preview_domain="preview.invalid")
        app.state.runtime = SimpleNamespace(
            pools=hub.api,
            client=hub.client,
            projects=projects_app,
            tasks=hub.tasks,
            sources=imports,
            reference_tasks=ReferenceTaskApplication(hub.api.normal, ROOT, dbos_client=hub.client),
            sync_epoch="p6-12-epoch",
            preview_environments=SimpleNamespace(installation=preview_installation),
        )
        http = TestClient(app)
        headers = {
            "Authorization": f"Bearer {owner_token}",
            "X-CloudHelm-Api-Schema": "p1-hub-api-r26",
        }

        # Wire in-process real DBOS worker sharing the isolated PostgreSQL & TemporaryRegistry.
        registry = TemporaryRegistry(hub.directory)
        worker_eng = eng_runtime_module.EngineeringRuntime(
            hub.worker.normal, hub.worker.control, registry, client=hub.client,
            preview_installation=preview_installation,
        )
        worker_tasks = TaskApplication(hub.worker.normal, hub.worker.control, hub.client, build_control=worker_eng)
        worker_agent_runtime = AgentRuntimeApplication(
            hub.worker.normal, hub.client, control_engine=hub.worker.control,
            source_loader=worker_eng.load_source_context,
            handoff_loader=worker_eng.load_handoff_context,
            workspace_reader=worker_eng.read_workspace_code,
            workspace_editor=worker_eng.read_workspace_code,
            stage_workspace_content=worker_eng.stage_mutation_content,
            development_application=worker_eng.development,
            candidate_reader=worker_eng.read_candidate_code,
            engineering_registration=registry.registration,
            preview_installation=preview_installation,
        )
        system_engine = create_engine_from_settings(fixture.settings("worker"), purpose="dbos")

        try:
            with patch.object(
                runtime_app_module, "run_turn", partial(runtime_app_module.run_turn, transport=transport),
            ):
                DBOS(config=DBOSConfig(
                    name=APPLICATION_NAME,
                    application_version=APPLICATION_VERSION,
                    executor_id=f"cloudhelm-hub-{fixture.baseline.installation_id}",
                    system_database_engine=system_engine,
                    dbos_system_schema=DBOS_SCHEMA,
                    run_migrations=False,
                    serializer=DBOSPortableJSONSerializer(),
                    use_listen_notify=True,
                    max_executor_threads=4,
                    sys_db_polling_concurrency=1,
                    enable_otlp=False,
                    enable_patching=False,
                    log_level="CRITICAL",
                    console_log_level="CRITICAL",
                ))
                try:
                    clear_autopilot_handlers()
                    register_task_workflows(worker_tasks)
                    register_workspace_workflows(worker_eng.workspace_operation)
                    register_agent_workflows(worker_agent_runtime)
                    register_agent_autopilot_handlers()
                    register_autopilot_workflows(AutopilotRuntime(
                        engine=hub.worker.normal,
                        control_engine=hub.worker.control,
                        client=hub.client,
                        tasks=worker_tasks,
                        engineering=worker_eng,
                        agent_runtime=worker_agent_runtime,
                    ))
                    DBOS.listen_queues(QUEUES)
                    DBOS.launch()
                    for q in QUEUES:
                        DBOS.register_queue(q, worker_concurrency=1, global_concurrency=1, polling_interval_sec=0.1)

                    def _run_reasons(tid: str) -> list[str | None]:
                        with UnitOfWork(hub.api.control) as uow:
                            rows = uow.connection.execute(
                                select(agent_runs.c.result_json)
                                .join(agent_sessions)
                                .where(agent_sessions.c.task_id == tid)
                                .order_by(agent_runs.c.created_at)
                            ).scalars().all()
                            return [
                                (row or {}).get("turn", {}).get("reason_code") if isinstance(row, dict) else None
                                for row in rows
                            ]

                    def _no_active_runs(tid: str) -> bool:
                        with UnitOfWork(hub.api.control) as uow:
                            return uow.connection.scalar(
                                select(agent_runs.c.run_id)
                                .join(agent_sessions)
                                .where(
                                    agent_sessions.c.task_id == tid,
                                    agent_runs.c.state.in_(("queued", "running")),
                                )
                                .limit(1)
                            ) is None

                    def _wait_attention(tid: str, *, kind: str | None = None, code: str | None = None, label: str):
                        def _probe():
                            view = hub.tasks.query(hub.actor, tid)
                            if view.stage != "needs_attention" or view.attention is None:
                                return None
                            if kind is not None and view.attention.kind != kind:
                                return None
                            if code is not None and view.attention.code != code:
                                return None
                            return view
                        return _wait_until(_probe, label=label)

                    # 1. Single-developer direct start + default source/budget/mode + auto-continue -> valid candidate.
                    single_payload = {
                        "expected_project_revision": project_rev,
                        "title": "单人自动开发任务",
                        "goal": "[SINGLE_AUTO] 自动直启、自动续跑并提交有效候选。",
                    }
                    r1 = _post_reference_task(http, headers, single_payload, "auto-single-1")
                    assert r1.status_code == 201, r1.text
                    r1_replay = _post_reference_task(http, headers, single_payload, "auto-single-1")
                    assert r1_replay.status_code == 201 and r1_replay.json() == r1.json()
                    single_task_id = r1.json()["task"]["task_id"]
                    assert r1.json()["task"]["state"] == "active" and r1.json()["task"]["outcome"] == "started"
                    assert r1.json()["task"]["workflow_id"]

                    def _single_done():
                        view = hub.tasks.query(hub.actor, single_task_id)
                        if (len(view.work_items) == 1 and view.work_items[0].state == "submitted"
                                and "agent_candidate_ready" in _run_reasons(single_task_id)):
                            return view
                        return None

                    single_view = _wait_until(_single_done, label="single_candidate_submitted")
                    assert single_view.declaration.budget.amount == "10" and single_view.declaration.budget.currency == "USD"
                    assert single_view.collaboration_mode == "single"
                    single_reasons = _run_reasons(single_task_id)
                    assert "agent_continue_required" in single_reasons, single_reasons
                    assert "agent_candidate_ready" in single_reasons, single_reasons
                    with UnitOfWork(hub.api.control) as uow:
                        assert uow.connection.scalar(select(workspace_candidates.c.candidate_id).where(
                            workspace_candidates.c.task_id == single_task_id,
                        )) is not None

                    # 2. Multi-agent with dependency: coordinator -> auto plan -> backend first -> unlock frontend -> both submitted.
                    dep_resp = _post_reference_task(http, headers, {
                        "expected_project_revision": project_rev,
                        "title": "双人依赖协作任务",
                        "goal": "[MULTI_DEP] 协调拆分前后端依赖并自动交付双候选。",
                        "collaboration_mode": "multi",
                    }, "auto-multi-dep")
                    assert dep_resp.status_code == 201, dep_resp.text
                    dep_task_id = dep_resp.json()["task"]["task_id"]

                    def _all_devs_submitted(tid: str):
                        view = hub.tasks.query(hub.actor, tid)
                        devs = [w for w in view.work_items if w.assignment and w.assignment.key != "integration"]
                        if (len(devs) == 2
                                and all(w.state == "submitted" and w.submitted_candidate_id for w in devs)
                                and _no_active_runs(tid)):
                            return view
                        return None

                    dep_view = _wait_until(lambda: _all_devs_submitted(dep_task_id), timeout=25.0, label="multi_dep_submitted")
                    by_key = {w.assignment.key: w for w in dep_view.work_items if w.assignment}
                    assert by_key["frontend"].dependency_candidates.get("backend") == by_key["backend"].submitted_candidate_id

                    # 3. Multi-agent parallel: coordinator -> auto plan -> both unblocked devs launched at once -> both submitted.
                    par_resp = _post_reference_task(http, headers, {
                        "expected_project_revision": project_rev,
                        "title": "双人并行协作任务",
                        "goal": "[MULTI_PARALLEL] 协调拆分并行前后端并一次性开工。",
                        "collaboration_mode": "multi",
                    }, "auto-multi-par")
                    assert par_resp.status_code == 201, par_resp.text
                    par_task_id = par_resp.json()["task"]["task_id"]
                    par_view = _wait_until(lambda: _all_devs_submitted(par_task_id), timeout=25.0, label="multi_par_submitted")
                    assert len([w for w in par_view.work_items if w.assignment and w.assignment.key != "integration"]) == 2

                    # 4. Ambiguous requirement: coordinator returns human_decision_required -> stops with readable attention.
                    amb_resp = _post_reference_task(http, headers, {
                        "expected_project_revision": project_rev,
                        "title": "歧义需求任务",
                        "goal": "[AMBIGUOUS] 给便签加搜索功能。",
                        "collaboration_mode": "multi",
                    }, "auto-ambiguous")
                    assert amb_resp.status_code == 201, amb_resp.text
                    amb_task_id = amb_resp.json()["task"]["task_id"]
                    amb_view = _wait_attention(amb_task_id, kind="human_decision", label="ambiguous_needs_attention")
                    assert amb_view.attention.code == "agent_human_decision_required"
                    assert "方案 A" in amb_view.attention.summary and "方案 B" in amb_view.attention.summary
                    assert len(amb_view.work_items) == 1 and amb_view.work_items[0].assignment is None

                    # 5. No-progress loop stops immediately without auto-continue.
                    noprog_resp = _post_reference_task(http, headers, {
                        "expected_project_revision": project_rev,
                        "title": "无进展刹停任务",
                        "goal": "[NO_PROGRESS] 验证连续无进展立即刹停。",
                    }, "auto-no-progress")
                    assert noprog_resp.status_code == 201, noprog_resp.text
                    noprog_task_id = noprog_resp.json()["task"]["task_id"]
                    noprog_view = _wait_attention(noprog_task_id, code="agent_no_progress", label="no_progress_stopped")
                    assert noprog_view.attention.kind == "blocked"

                    # 6. Budget exhaustion stops immediately with budget_exhausted attention.
                    budget_resp = _post_reference_task(http, headers, {
                        "expected_project_revision": project_rev,
                        "title": "预算耗尽刹停任务",
                        "goal": "[SINGLE_AUTO] 验证极小预算立即刹停。",
                        "budget": {"amount": "0.0001", "currency": "USD"},
                    }, "auto-budget-exhausted")
                    assert budget_resp.status_code == 201, budget_resp.text
                    budget_task_id = budget_resp.json()["task"]["task_id"]
                    budget_view = _wait_attention(budget_task_id, kind="budget_exhausted", label="budget_exhausted_stopped")
                    assert budget_view.attention.code == "model_budget_exhausted"

                    # 7. Auto-continue round limit (set project max_auto_continue_rounds = 1) stops at auto_continue_limit_reached.
                    upd = projects_app.update_automation(
                        hub.actor, PROJECT,
                        UpdateProjectAutomationRequest(
                            expected_project_revision=project_rev,
                            automation=ProjectAutomationSettings(max_auto_continue_rounds=1),
                        ),
                        idempotency_key="p6-12-limit-1",
                    )
                    assert upd.status_code == 200, upd.body.code
                    project_rev = upd.body.project.revision
                    limit_resp = _post_reference_task(http, headers, {
                        "expected_project_revision": project_rev,
                        "title": "续跑上限刹停任务",
                        "goal": "[CONTINUE_LIMIT] 验证达到连续续跑上限后立即停住。",
                    }, "auto-continue-limit")
                    assert limit_resp.status_code == 201, limit_resp.text
                    limit_task_id = limit_resp.json()["task"]["task_id"]
                    _wait_attention(limit_task_id, code="auto_continue_limit_reached", label="continue_limit_stopped")
                    continue_count = sum(1 for r in _run_reasons(limit_task_id) if r == "agent_continue_required")
                    assert continue_count == 2, continue_count

                    def _pause_with_retry(tid: str):
                        for attempt in range(8):
                            view = hub.tasks.query(hub.actor, tid)
                            res = hub.tasks.pause(
                                hub.actor, tid, PauseTaskRequest(**guard(view)),
                                idempotency_key=f"p6-12-pause-{tid}-{attempt}",
                            )
                            if res.status_code == 202:
                                return res
                            assert res.body.code == "resource_revision_conflict", res.body.code
                        raise AssertionError("pause_retry_exhausted")

                    def _cancel_with_retry(tid: str):
                        for attempt in range(8):
                            view = hub.tasks.query(hub.actor, tid)
                            res = hub.tasks.cancel(
                                hub.actor, tid,
                                CancelTaskRequest(
                                    expected_version=view.version,
                                    expected_control_revision=view.control_revision,
                                    cancel_reason="user_cancelled",
                                ),
                                idempotency_key=f"p6-12-cancel-{tid}-{attempt}",
                            )
                            if res.status_code == 202:
                                return res
                            assert res.body.code == "resource_revision_conflict", res.body.code
                        raise AssertionError("cancel_retry_exhausted")

                    # 8. Manual pause and cancel immediately stop queued autopilot steps.
                    pause_resp = _post_reference_task(http, headers, {
                        "expected_project_revision": project_rev,
                        "title": "手动暂停刹停任务",
                        "goal": "[CONTINUE_LIMIT] 验证暂停后立即刹停。",
                    }, "auto-pause-stop")
                    assert pause_resp.status_code == 201, pause_resp.text
                    pause_task_id = pause_resp.json()["task"]["task_id"]
                    _pause_with_retry(pause_task_id)
                    _wait_attention(pause_task_id, kind="paused", label="manual_pause_attention")

                    cancel_resp = _post_reference_task(http, headers, {
                        "expected_project_revision": project_rev,
                        "title": "手动取消刹停任务",
                        "goal": "[CONTINUE_LIMIT] 验证取消后立即刹停。",
                    }, "auto-cancel-stop")
                    assert cancel_resp.status_code == 201, cancel_resp.text
                    cancel_task_id = cancel_resp.json()["task"]["task_id"]
                    _cancel_with_retry(cancel_task_id)
                    _wait_until(
                        lambda: hub.tasks.query(hub.actor, cancel_task_id).state == "cancelled",
                        label="manual_cancel_completed",
                    )

                    def _no_pending_autopilot() -> bool:
                        with UnitOfWork(hub.api.control) as uow:
                            return uow.connection.scalar(select(autopilot_jobs.c.workflow_id).where(
                                autopilot_jobs.c.subject_id.in_((pause_task_id, cancel_task_id)),
                                autopilot_jobs.c.state.in_(("queued", "running")),
                            ).limit(1)) is None

                    _wait_until(_no_pending_autopilot, label="stopped_autopilot_drained")

                    return {
                        "direct_start_and_defaults": True,
                        "single_auto_continue_to_candidate": True,
                        "multi_dep_plan_and_unlock_to_candidates": True,
                        "multi_parallel_plan_to_candidates": True,
                        "ambiguous_human_decision_stop": True,
                        "no_progress_stop": True,
                        "budget_exhausted_stop": True,
                        "auto_continue_limit_stop": True,
                        "manual_pause_and_cancel_stop": True,
                    }
                finally:
                    DBOS.destroy(destroy_registry=True, workflow_completion_timeout_sec=5)
        finally:
            clear_autopilot_handlers()
            http.close()
            worker_eng.close()
            system_engine.dispose()


def main() -> int:
    started_at = datetime.now(UTC).isoformat()
    with isolated_hub() as (fixture, owner_session_id):
        result = _run(fixture, owner_session_id)
    print(json.dumps({
        "method": "p6-autopilot-dev-r1",
        "status": "passed",
        "started_at": started_at,
        "finished_at": datetime.now(UTC).isoformat(),
        **result,
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
