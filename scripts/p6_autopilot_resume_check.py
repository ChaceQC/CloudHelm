"""在隔离的 PostgreSQL、DBOS 和 Git 仓库中验证暂停与工作区交还后的自动续跑。"""

from contextlib import ExitStack, closing, contextmanager
from datetime import UTC, datetime
from functools import partial
import gzip
from importlib import import_module
import json
from threading import Event
from types import SimpleNamespace
from unittest.mock import patch

from dbos import DBOS, DBOSConfig, DBOSPortableJSONSerializer
from fastapi.testclient import TestClient
import httpx
from sqlalchemy import select

from database.connection import create_engine_from_settings
from database.uow import UnitOfWork
from modules.agent_runtime import application
from modules.agent_runtime.application import AgentRuntimeApplication
from modules.collaboration.development_workflow import register_development_autopilot_handlers
from modules.agent_runtime.billing_tables import agent_model_request_results
from modules.agent_runtime.model_config_application import ModelConfigApplication
from modules.agent_runtime.tables import agent_model_requests, agent_runs, agent_sessions
from modules.agent_runtime.workflows import register_agent_workflows
from modules.collaboration.application import TaskApplication
from modules.collaboration.reference_inputs import ReferenceTaskApplication
from modules.collaboration.workflows import register_task_workflows
from modules.delivery.workflows import register_build_workflows
from modules.integration import check_execution, final_verification
from modules.integration.autopilot_handlers import register_integration_autopilot_handlers
from modules.integration.composition_runtime import execute_composition
from modules.integration.merge_tables import merge_queue
from modules.integration.workflows import register_merge_workflows
from modules.projects.commands import ProjectApplication
from modules.projects.source_commands import SourceImportApplication
from modules.workflow import autopilot
from modules.workflow.engineering_enqueuers import engineering_enqueuer
from modules.workflow.tables import autopilot_jobs
from modules.workflow.version import APPLICATION_NAME, APPLICATION_VERSION, DBOS_SCHEMA
from modules.workspaces.application import WorkspaceApplication
from modules.workspaces.file_operations import WorkspaceFileService
from modules.workspaces.handoffs import WorkspaceHandoffApplication
from modules.workspaces.safe_paths import read_regular
from modules.workspaces.tables import workspaces
from modules.workspaces.workflows import register_workspace_workflows
from packages.contracts.p1.identity_requests import CreateProjectApiRequest
from packages.contracts.p1.source_requests import ImportReferenceSourceRequest
from packages.contracts.p2.handoffs import WorkspaceHandoffRequest
from packages.contracts.p2.model_configs import UpsertModelConfigRequest
from scripts.p4_sessions_fixture import PROJECT, ROOT, guard, isolated_hub, services
from scripts.p4_sessions_workspace import TemporaryRegistry, edit, runtime, status, workspace_guard
from scripts.p6_autopilot_completion_check import (
    QUEUES, FastDevRouter, _extract_round_state, _fast_build, _fast_final_verification,
    _sse_tool_call, _target_branch_tip, _task_debug, _wait_until,
)


def _prepare(hub, engineering):
    project = ProjectApplication(hub.api.normal).create_project(
        hub.actor, CreateProjectApiRequest(project_id=PROJECT, name="暂停恢复与人工交还"),
        idempotency_key="resume-project",
    )
    assert project.status_code == 201, project.body.code
    source = SourceImportApplication(hub.api.normal, hub.api.control).import_reference(
        hub.actor, PROJECT, ImportReferenceSourceRequest(expected_project_revision=project.body.project.revision),
        idempotency_key="resume-source",
    )
    assert source.status_code == 202, source.body.code
    imported = engineering.source_import(source.body.operation_id)
    assert imported["state"] == "registered", imported["code"]
    config = UpsertModelConfigRequest(
        config_id="resume-model", display_name="离线续跑检查", auth_mode="none",
        base_url="https://offline.invalid/v1", default_model_name="offline", set_as_default=True,
        models=({"model_id": "offline", "pricing": {"basis": "free"}},),
    )
    code, saved = ModelConfigApplication(hub.api.normal, hub.api.control).upsert_config(
        hub.actor, config, project_id=PROJECT, idempotency_key="resume-model",
    )
    assert code == 201, saved.code
    hub.spaces = WorkspaceApplication(hub.api.normal, hub.api.control)
    hub.handoffs = WorkspaceHandoffApplication(
        hub.api.normal, hub.api.control, enqueue_operation=engineering_enqueuer(hub.client, "workspace"),
        client=hub.client,
    )
    api = import_module("services.hub-api.app")
    app = api.create_app()
    app.state.runtime = SimpleNamespace(
        pools=hub.api, tasks=hub.tasks, handoffs=hub.handoffs,
        reference_tasks=ReferenceTaskApplication(hub.api.normal, ROOT, dbos_client=hub.client),
        preview_environments=SimpleNamespace(installation=engineering.preview_installation),
    )
    http = TestClient(app, headers={
        "Authorization": "Bearer " + (hub.directory / "owner-session").read_text(encoding="utf-8").strip(),
        "X-CloudHelm-Api-Schema": api.API_SCHEMA_REVISION,
    })
    return http, source.body.project_revision


def _start_worker(fixture, hub, engineering, system):
    tasks = TaskApplication(hub.worker.normal, hub.worker.control, hub.client, build_control=engineering)
    agents = AgentRuntimeApplication(
        hub.worker.normal, hub.client, control_engine=hub.worker.control,
        source_loader=engineering.load_source_context, handoff_loader=engineering.load_handoff_context,
        workspace_reader=engineering.read_workspace_code, workspace_editor=engineering.read_workspace_code,
        stage_workspace_content=engineering.stage_mutation_content, development_application=engineering.development,
        environment_log_reader=engineering._development.read_logs, build_definition_loader=engineering.build_definition,
        build_result_reader=engineering.read_build_result, workspace_check_runner=engineering._development.run_check,
        workspace_sandbox_runner=engineering._development.run_sandbox_tool, candidate_reader=engineering.read_candidate_code,
        engineering_registration=engineering.registry.registration, preview_installation=engineering.preview_installation,
    )
    DBOS(config=DBOSConfig(
        name=APPLICATION_NAME, application_version=APPLICATION_VERSION,
        executor_id=f"cloudhelm-hub-{fixture.baseline.installation_id}",
        system_database_engine=system, dbos_system_schema=DBOS_SCHEMA,
        run_migrations=False, serializer=DBOSPortableJSONSerializer(),
        use_listen_notify=True, max_executor_threads=4, sys_db_polling_concurrency=1,
        enable_otlp=False, enable_patching=False, log_level="CRITICAL", console_log_level="CRITICAL",
    ))
    check = partial(check_execution.execute_check, engineering)
    register_task_workflows(tasks)
    register_workspace_workflows(engineering.workspace_operation)
    register_build_workflows(partial(_fast_build, engineering), check)
    register_agent_workflows(agents)
    register_merge_workflows(engineering.merge_operation, check, partial(execute_composition, engineering))
    register_development_autopilot_handlers()
    register_integration_autopilot_handlers()
    autopilot.register_autopilot_workflows(autopilot.AutopilotRuntime(
        hub.worker.normal, hub.worker.control, hub.client, tasks, engineering, agents,
    ))
    DBOS.listen_queues(QUEUES)
    DBOS.launch()
    for queue in QUEUES:
        DBOS.register_queue(queue, worker_concurrency=1, global_concurrency=1, polling_interval_sec=0.1)


@contextmanager
def _before_dispatch(action):
    """只控制 Worker 开始检查作业的时点，仍由原处理器决定跳过或执行。"""
    proceed = Event()
    dispatch = autopilot.run_autopilot_job

    def delayed(engine, control_engine, client, workflow_id, **kwargs):
        with UnitOfWork(control_engine) as uow:
            current = uow.connection.scalar(select(autopilot_jobs.c.action).where(
                autopilot_jobs.c.workflow_id == workflow_id))
        if current == action:
            assert proceed.wait(60), action
        return dispatch(engine, control_engine, client, workflow_id, **kwargs)

    with patch.object(autopilot, "run_autopilot_job", delayed):
        try:
            yield
        finally:
            proceed.set()


def _jobs(hub, task_id, action):
    with UnitOfWork(hub.api.control) as uow:
        return uow.connection.execute(select(
            autopilot_jobs.c.state, autopilot_jobs.c.reason_code, autopilot_jobs.c.source_command_id,
        ).where(autopilot_jobs.c.subject_id == task_id, autopilot_jobs.c.action == action)).all()


def _runs(hub, task_id):
    with UnitOfWork(hub.api.control) as uow:
        return uow.connection.execute(select(
            agent_runs.c.run_id, agent_runs.c.session_id, agent_runs.c.source_command_id, agent_runs.c.state,
            agent_runs.c.result_json["turn"]["reason_code"].astext.label("reason"),
        ).join(agent_sessions).where(agent_sessions.c.task_id == task_id).order_by(agent_runs.c.created_at)).all()


def _post(http, path, key, body, expected=200):
    response = http.post("/api/" + path, headers={"Idempotency-Key": key}, json=body)
    assert response.status_code == expected, (path, response.status_code, response.json().get("code"))
    return response.json()


def _transfer(hub, http, workspace_id, inputs, handoff_id=None):
    current = status(hub, workspace_id)
    action, target = ("return", "agent_owned") if handoff_id else ("takeover", "human_owned")
    request = WorkspaceHandoffRequest(
        **workspace_guard(hub, current.binding, inputs), action=action, handoff_id=handoff_id,
        reason="核对便签接口说明", expected_manifest_digest=current.current_manifest_digest,
    )
    accepted = _post(http, f"workspaces/{workspace_id}/handoffs", f"{action}-{workspace_id}",
                     request.model_dump(mode="json"), 202)
    handoff_id = accepted["handoff"]["handoff_id"]

    def registered():
        record = hub.handoffs.query(hub.actor, workspace_id, handoff_id)
        return record if record.state == target else None

    return _wait_until(registered, label=target)


def _confirm_return(hub, http, engineering, taken, inputs, paused):
    task_id, workspace_id = taken.task_id, taken.workspace_id
    # 各任务共用导入时的源代码，两个交还场景分别改不同文件，避免彼此造成合并冲突。
    path = "backend/app/database.py" if paused else "backend/app/routes.py"
    spec = hub.spaces.read_spec(hub.actor, workspace_id)
    with closing(WorkspaceFileService(hub.directory / "workspaces", None, lambda _: spec)) as files:
        with files.open_read(spec.materialization_operation_id) as (directory, _):
            original = read_regular(directory, path, 1024 * 1024)
    edit(hub, engineering, workspace_id, inputs, path, original + f"\n# 已核对便签接口 {task_id}\n".encode("utf-8"))
    if paused:
        _post(http, f"tasks/{task_id}/pause", f"pause-{task_id}", guard(hub.tasks.query(hub.actor, task_id)), 202)
    returned = _transfer(hub, http, workspace_id, inputs, taken.handoff_id)
    assert [(change.path, change.kind) for change in returned.changes] == [(path, "modified")]
    view = hub.tasks.query(hub.actor, task_id)
    assert view.state == ("paused" if paused else "active")
    assert view.input_status == "needs_review" and view.work_items[0].state == "ready"
    confirmed = _post(http, f"workspaces/{workspace_id}/handoffs/{taken.handoff_id}/confirm-input",
                      f"confirm-{task_id}", {
                          **guard(view), "returned_snapshot": returned.returned.snapshot.model_dump(mode="json"),
                      })
    assert confirmed["input_status"] == "valid"
    assert confirmed["input_validity_revision"] == view.input_validity_revision + 1
    return confirmed["command_id"]


def _scenario(hub, http, engineering, revision, case):
    initial = case == "initial_pause"
    handoff = case in {"active_handoff", "paused_handoff"}
    paused = case != "active_handoff"
    action = "task.start_initial" if initial else "task.after_agent_run"
    tip = _target_branch_tip(hub.directory / "git", hub.api.control, PROJECT)
    with _before_dispatch(action):
        created = _post(http, f"projects/{PROJECT}/reference-tasks", case, {
            "expected_project_revision": revision, "title": "便签开发续跑检查",
            "goal": "首轮分析后继续开发" if case == "mid_pause" else "调整便签接口说明",
        }, 201)
        task_id = created["task"]["task_id"]
        debug = partial(_task_debug, hub.api.control, task_id)
        _wait_until(lambda: _jobs(hub, task_id, action), label=action, on_timeout=debug)
        before = _runs(hub, task_id)
        if handoff:
            assert before[-1].reason == "agent_candidate_ready", before
            with UnitOfWork(hub.api.control) as uow:
                workspace_id = uow.connection.execute(select(workspaces.c.workspace_id).where(
                    workspaces.c.task_id == task_id)).scalar_one()
            taken = _transfer(hub, http, workspace_id, created["input_set_ref"])
        else:
            if initial:
                assert not before, before
            else:
                assert before[-1].reason == "agent_continue_required", before
                with UnitOfWork(hub.api.control) as uow:
                    usage = uow.connection.execute(select(agent_model_request_results.c.result_json["usage"])
                        .join(agent_model_requests).where(agent_model_requests.c.run_id == before[-1].run_id)).scalar_one()
                assert (usage["input_tokens"], usage["output_tokens"]) == (100, 25)
            _post(http, f"tasks/{task_id}/pause", f"pause-{task_id}", guard(hub.tasks.query(hub.actor, task_id)), 202)
    reason = "workspace_handoff_active" if handoff else "task_paused"
    _wait_until(lambda: _jobs(hub, task_id, action)[0][:2] == ("waiting_user", reason), label=reason, on_timeout=debug)
    if handoff:
        command_id = _confirm_return(hub, http, engineering, taken, created["input_set_ref"], paused)
    if paused:
        view = hub.tasks.query(hub.actor, task_id)
        assert view.state == "paused" and view.input_status == "valid"
        assert not _jobs(hub, task_id, "task.resume_progress") and _runs(hub, task_id) == before
        resumed = _post(http, f"tasks/{task_id}/resume", f"resume-{task_id}", guard(view))
        assert resumed["outcome"] == "resumed"
        command_id = resumed["command_id"]

    _wait_until(lambda: hub.tasks.query(hub.actor, task_id).state == "completed", label=case, on_timeout=debug)
    expected = "initial_developer_queued" if initial else "developer_continuation_queued"
    assert _jobs(hub, task_id, "task.resume_progress") == [("waiting_external", expected, command_id)]
    after = _runs(hub, task_id)
    assert len({run.session_id for run in after}) == 1 and all(run.state == "succeeded" for run in after), after
    assert after[:len(before)] == before and len(after) > len(before)
    # 等待工具后可自动产生多个 Run，但这一段只能来自一次新的开发启动命令。
    commands = {run.source_command_id for run in after[len(before):]}
    assert len(commands) == 1 and commands.isdisjoint(run.source_command_id for run in before), after
    assert after[-1].reason == "agent_candidate_ready"
    with UnitOfWork(hub.api.control) as uow:
        assert uow.connection.scalar(select(merge_queue.c.state).where(merge_queue.c.task_id == task_id)) == "merged"
    assert _target_branch_tip(hub.directory / "git", hub.api.control, PROJECT) != tip
    return {"waiting_user": reason, "runs_before": len(before), "runs_after": len(after), "completed": True}


def main() -> int:
    started = datetime.now(UTC).isoformat()
    router = FastDevRouter()
    continued = False

    def respond(request):
        nonlocal continued
        body = json.loads(request.content)
        ctx, _ = _extract_round_state(body["messages"])
        if not continued and ctx.get("task_goal") == "首轮分析后继续开发":
            continued = True
            result = _sse_tool_call(body["model"], "first-round", "final_result", {
                "reason": "continue_required", "summary": "已完成初步分析。", "next_action": "下一轮提交候选。",
            })
            # 原生联调时上游按 gzip 返回事件流，首次交接和用量都需在解压后读取。
            return httpx.Response(200, headers={"Content-Type": "text/event-stream", "Content-Encoding": "gzip"},
                                  stream=httpx.ByteStream(gzip.compress(result.content)))
        return router.respond(request)

    with isolated_hub() as (fixture, session), services(fixture, session) as hub, ExitStack() as cleanup:
        registry = TemporaryRegistry(hub.directory)
        registry.storage.observe = lambda: None
        engineering = runtime.EngineeringRuntime(
            hub.worker.normal, hub.worker.control, registry, client=hub.client,
            preview_installation=SimpleNamespace(management_origin="http://testserver", preview_domain="preview.invalid"),
        )
        cleanup.callback(engineering.close)
        engineering._development.registered_readers = lambda binding: ()
        http, revision = _prepare(hub, engineering)
        cleanup.callback(http.close)
        system = create_engine_from_settings(fixture.settings("worker"), purpose="dbos")
        cleanup.callback(system.dispose)
        turn = partial(application.run_turn, transport=httpx.MockTransport(respond))
        cleanup.enter_context(patch.object(application, "run_turn", turn))
        cleanup.enter_context(patch.object(final_verification, "run_final_verification", _fast_final_verification))
        cleanup.enter_context(patch("modules.workspaces.candidate_freeze._container_ids", lambda: ()))
        cleanup.callback(autopilot.clear_autopilot_handlers)
        cleanup.callback(DBOS.destroy, destroy_registry=True, workflow_completion_timeout_sec=5)
        _start_worker(fixture, hub, engineering, system)
        results = {}
        for case in ("initial_pause", "mid_pause", "active_handoff", "paused_handoff"):
            results[case] = _scenario(hub, http, engineering, revision, case)
    print(json.dumps({"method": "p6-autopilot-resume-r1", "status": "passed", "started_at": started,
                      "finished_at": datetime.now(UTC).isoformat(), **results}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
