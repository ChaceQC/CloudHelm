"""PRE-03。在临时 PostgreSQL 和真实 DBOS 队列中核对任务启动、中断恢复与取消。"""

from contextlib import contextmanager
from importlib import import_module
from multiprocessing import get_context
import os
import signal
from tempfile import TemporaryDirectory
import time
from unittest import TestCase
from unittest.mock import patch

from dbos import DBOS
from sqlalchemy import event, func, select

from database.commands import commands
from database.connection import create_engine_from_settings
from database.uow import DatabaseFailure, UnitOfWork
from modules.collaboration import development_workflow
from modules.agent_runtime.admission import RuntimeAdmission
from modules.agent_runtime.application import AgentRuntimeApplication
from modules.agent_runtime.tables import agent_runs, agent_sessions
from modules.collaboration.application import TaskApplication
from modules.collaboration.tables import tasks, work_items
from modules.identity.actors import _authenticated_actor
from modules.identity.bootstrap import IdentityMaintenance
from modules.identity.errors import IdentityError
from modules.projects.commands import ProjectApplication
from modules.queries.application import QueryApplication
from modules.queries.delivery_progress import delivery_progress
from modules.projects.deployment_adoption import create_project_task
from modules.projects.queries import get_project
from modules.projects.tables import project_deliveries
from modules.sync.tables import event_log, outbox
from modules.workflow.autopilot import run_autopilot_job
from modules.workflow.preflight import workflow_inventory
from modules.workflow.tables import autopilot_jobs, workflow_bindings
from modules.workspaces.tables import workspaces
from packages.contracts.agent.sessions import StartTaskAgentRequest
from packages.contracts.identity.sessions import (
    CreateUserRequest,
    DisableUserRequest,
    GrantProjectRoleRequest,
    IssueSessionRequest,
    RevokeProjectRoleRequest,
)
from packages.contracts.tasks.requests import (
    CancelTaskRequest,
    CreateTaskRequest,
    PauseTaskRequest,
    ResumeTaskRequest,
    StartTaskRequest,
)
from packages.contracts.tasks.results import BindInitialTaskInputRequest
from packages.contracts.workspaces.git import WorkspaceBinding
from packages.contracts.workspaces.handoffs import WorkspaceHandoffRequest
from packages.contracts.workspaces.requests import MaterializeWorkspaceRequest
from tests.fixtures.task_project import PROJECT, task_project
from tests.fixtures.hub import guard, isolated_hub, services
from tests.fixtures.workspace import engineering, execute, status, workspace_guard


def _workflows(client):
    return {row.workflow_id: row.status for row in client.list_workflows(load_input=False, load_output=False)}


def _records(hub):
    tables = (commands, tasks, work_items, project_deliveries, workspaces, agent_sessions, agent_runs,
              event_log, outbox, workflow_bindings, autopilot_jobs)
    with hub.api.normal.connect() as db:
        rows = {table.name: db.scalar(select(func.count()).select_from(table)) for table in tables}
    return rows, _workflows(hub.client)


@contextmanager
def _abort_before_commit(hub, event_type):
    before = _records(hub)
    injected = False

    def abort(db):
        nonlocal injected
        if db.scalar(select(event_log.c.event_id).where(event_log.c.event_type == event_type)):
            # 事件和工作流都已写入本事务，在真正的 COMMIT 之前让 PostgreSQL 中止事务。
            assert db.scalar(select(func.count()).select_from(workflow_bindings)) > before[0]["workflow_bindings"]
            injected = True
            db.exec_driver_sql("SELECT 1 / 0")

    event.listen(hub.api.normal, "commit", abort)
    try:
        yield
    except DatabaseFailure as error:
        assert injected and str(error) == "database_commit_unconfirmed", event_type
    else:
        raise AssertionError(f"未触发提交前故障 {event_type}")
    finally:
        event.remove(hub.api.normal, "commit", abort)
    assert _records(hub) == before, event_type


def _submit(hub):
    with task_project(hub) as body:
        with _abort_before_commit(hub, "task.started"):
            create_project_task(hub.agents, hub.actor, PROJECT, body, "create")
        created = create_project_task(hub.agents, hub.actor, PROJECT, body, "create")
        before = _records(hub)
        replay = create_project_task(hub.agents, hub.actor, PROJECT, body, "create")
    assert replay == created and created.delivery_id
    assert _records(hub) == before
    assert before[1] == {created.task.workflow_id: "ENQUEUED"}
    with hub.api.normal.connect() as db:
        assert db.execute(select(project_deliveries.c.task_id, project_deliveries.c.delivery_id)).one() == (
            created.task.task_id, created.delivery_id,
        )
    task = hub.tasks.query(hub.actor, created.task.task_id)
    queries = QueryApplication(hub.api.normal, "pre03")
    overview = queries.overview(hub.actor, PROJECT)
    task_page = queries.list_tasks(hub.actor, PROJECT)
    assert overview.counts.tasks_total == 1 and overview.counts.tasks_active == 1
    assert len(task_page.items) == 1 and task_page.items[0].task_id == task.task_id
    assert task_page.items[0].delivery_id == task.delivery_id == created.delivery_id
    item, = task.work_items
    request = StartTaskAgentRequest(**guard(task), work_item_id=item.work_item_id)
    with _abort_before_commit(hub, "task.agent_run_queued"):
        hub.agents.start(hub.actor, task.task_id, request, idempotency_key="start")
    assert hub.tasks.query(hub.actor, task.task_id).version == task.version
    print("任务和 Run 的提交前故障均已回滚，重复提交只创建一份任务、交付记录和启动工作流。", flush=True)
    return created, body


@contextmanager
def _worker(fixture, hub):
    runtime = import_module("services.hub-worker.runtime")
    tasks_app = TaskApplication(hub.worker.normal, hub.worker.control, hub.client)
    agents = AgentRuntimeApplication(hub.worker.normal, hub.client, control_engine=hub.worker.control)
    system = create_engine_from_settings(fixture.settings("worker"), purpose="dbos")
    # 沿用 Worker 的处理器装配，只消费启动所需的队列。模型工作流保持排队。
    with engineering(hub) as executor, patch.multiple(
        runtime, WORKER_QUEUES=("orchestration", "autopilot"), MAINTENANCE_SCHEDULES={},
    ):
        try:
            runtime._start_dbos(tasks_app, system, fixture.baseline.installation_id, executor, agents,
                                experimental_parallel_models=False)
            yield tasks_app, agents
        finally:
            DBOS.destroy(destroy_registry=True, workflow_completion_timeout_sec=5)
            system.dispose()


def _crash_after_dispatch(fixture, session):
    with services(fixture, session) as hub:
        @event.listens_for(hub.worker.control, "commit")
        def interrupt(db):
            # Run 已单独提交，这时自动启动作业尚未提交处理结果。
            if db.scalar(select(autopilot_jobs.c.workflow_id).where(
                autopilot_jobs.c.action == "task.start_initial", autopilot_jobs.c.state == "waiting_external",
            )):
                os.kill(os.getpid(), signal.SIGKILL)

        with _worker(fixture, hub):
            time.sleep(30)
            with hub.worker.normal.connect() as db:
                raise AssertionError(db.execute(select(autopilot_jobs.c.state, autopilot_jobs.c.reason_code)).all())


def _check_restart(fixture, hub, task):
    with hub.worker.normal.connect() as db:
        inventory = workflow_inventory(db, hub.client, fixture.baseline.installation_id)
        assert not inventory["issues"], inventory["issues"]
        job = db.execute(select(autopilot_jobs)).one()
        assert job.state == "running" and job.attempts == 1 and job.source_command_id == task.command_id
        run = db.execute(select(agent_runs.c.run_id, agent_runs.c.workflow_id)).one()
    expected = {task.workflow_id: "SUCCESS", job.workflow_id: "PENDING", run.workflow_id: "ENQUEUED"}
    assert _workflows(hub.client) == expected
    with _worker(fixture, hub) as (tasks_app, agents):
        expected[job.workflow_id] = "SUCCESS"
        until = time.monotonic() + 30
        while _workflows(hub.client) != expected:
            assert time.monotonic() < until, _workflows(hub.client)
            time.sleep(0.1)
        with hub.worker.normal.connect() as db:
            result = db.execute(select(autopilot_jobs)).one()
            assert result.workflow_id == job.workflow_id and result.attempts == 2
            assert (result.state, result.reason_code) == ("waiting_external", "initial_developer_queued")
            assert db.execute(select(agent_runs.c.run_id, agent_runs.c.workflow_id)).one() == run
            assert db.scalars(select(event_log.c.aggregate_id).where(
                event_log.c.event_type == "task.agent_run_queued",
            )).one() == task.task_id
        print("Worker 中断后按原命令找到已入队的 Run，重启后未重复派发。", flush=True)
        _check_late_result(hub, tasks_app, agents, task.task_id, run.run_id)


def _check_late_result(hub, tasks_app, agents, task_id, run_id):
    RuntimeAdmission(hub.worker.normal, run_id).begin()
    task = hub.tasks.query(hub.actor, task_id)
    stop = CancelTaskRequest(expected_version=task.version, expected_control_revision=task.control_revision,
                             cancel_reason="user_stopped")
    cancelled = hub.tasks.cancel(hub.actor, task_id, stop, idempotency_key="cancel")
    assert cancelled.status_code == 202 and cancelled.body.control_revision == task.control_revision + 1
    before = _workflows(hub.client)
    # 直接向运行时提交原 Run 的继续请求，模拟模型在用户取消之后返回。
    handoff = {"reason": "agent_continue_required", "summary": "观测地点说明待补充"}
    result = agents._finish(run_id, None, None, handoff=handoff)
    assert result["state"] == "interrupted" and result["turn"]["reason_code"] == "agent_result_requires_review"
    assert result["fenced_control_revision"] == cancelled.body.control_revision
    # 等原 Run 有结果后再执行取消核对，随后重送同一条回报。
    assert tasks_app.run_control(cancelled.body.command_id).outcome == "cancelled"
    assert agents._finish(run_id, None, None, handoff=handoff) == result
    with hub.worker.normal.connect() as db:
        assert db.scalars(select(agent_runs.c.result_json)).one() == result
        assert db.scalars(select(event_log.c.aggregate_id).where(
            event_log.c.event_type == "agent_run.finished",
        )).one() == run_id
        assert db.scalars(select(autopilot_jobs.c.action)).one() == "task.start_initial"
        assert db.execute(select(tasks.c.state, tasks.c.ordinary_progress_closed)).one() == ("cancelled", True)
    assert _workflows(hub.client) == before
    print("取消后的迟到回报只归档一次，没有生成新的 Run 或后续工作流。")


def _check_run_progress(hub, body):
    worker = TaskApplication(hub.worker.normal, hub.worker.control, hub.client)
    agents = AgentRuntimeApplication(hub.worker.normal, hub.client, control_engine=hub.worker.control)
    registry = import_module("services.dev-runner.engineering_registry")
    with engineering(hub) as executor, patch.object(registry, "EngineeringRegistry", return_value=executor.registry):
        for reason, state in (("agent_human_decision_required", "waiting_user"), ("model_request_failed", "failed")):
            created = create_project_task(hub.agents, hub.actor, PROJECT, body, reason)
            assert worker.run_initial(created.task.command_id).outcome == "ready"
            with hub.worker.control.connect() as db:
                job = db.scalars(select(autopilot_jobs.c.workflow_id).where(
                    autopilot_jobs.c.subject_id == created.task.task_id,
                )).one()
            run_autopilot_job(hub.worker.normal, hub.worker.control, hub.client, job)
            run = delivery_progress(hub.api.control, hub.actor, PROJECT, created.delivery_id).current
            assert run.kind == "agent_run" and run.state == "queued"
            RuntimeAdmission(hub.worker.normal, run.object_id).begin()
            if state == "waiting_user":
                agents._finish(run.object_id, None, None, handoff={"reason": reason, "summary": "请确认观测地点"})
            else:
                agents._finish(run.object_id, None, reason)
            current = delivery_progress(hub.api.control, hub.actor, PROJECT, created.delivery_id).current
            assert current.object_id == run.object_id and current.state == state
            assert current.reason_code == reason and current.resume_by
    print("首轮需要用户决定或模型请求失败时，交付进度给出本轮原因和继续方式。")


def _check_permission_change(hub, original):
    with UnitOfWork(hub.api.normal) as uow:
        project = get_project(uow, hub.actor, PROJECT)
    declaration = hub.tasks.query(hub.actor, original.task.task_id).declaration
    draft = hub.tasks.create(hub.actor, PROJECT, CreateTaskRequest(
        declaration=declaration, expected_project_revision=project.revision,
    ), idempotency_key="draft")
    assert draft.status_code == 201
    task_id = draft.body.task_id
    bound = hub.tasks.bind_initial_input(hub.actor, task_id, BindInitialTaskInputRequest(
        **guard(draft.body), input_set_ref=original.input_set_ref,
    ), idempotency_key="bind")
    assert bound.status_code == 200
    request = StartTaskRequest(**guard(bound.body))
    started = hub.tasks.start(hub.actor, task_id, request, idempotency_key="manual")
    assert started.status_code == 202
    assert hub.tasks.start(hub.actor, task_id, request, idempotency_key="manual") == started
    worker = TaskApplication(hub.worker.normal, hub.worker.control, hub.client)
    ready = worker.run_initial(started.body.command_id)
    assert ready.outcome == "ready" and worker.run_initial(started.body.command_id) == ready
    with hub.worker.normal.connect() as db:
        job = db.scalars(select(autopilot_jobs.c.workflow_id).where(autopilot_jobs.c.subject_id == task_id)).one()

    # 在 Worker 领取作业后、实际派发前修改权限，原用户仍有启动权限，只有版本发生变化。
    start = development_workflow.start_work_item_run

    def change_role(*args, **kwargs):
        grant = ProjectApplication(hub.api.normal).grant_role(hub.actor, PROJECT, GrantProjectRoleRequest(
            expected_project_revision=project.revision, expected_permission_revision=project.permission_revision,
            user_id=hub.actor.principal.subject_id, role="reviewer", actions=("resource.read",),
        ), idempotency_key="add-reviewer")
        assert grant.body.project.permission_revision == project.permission_revision + 1
        return start(*args, **kwargs)

    with patch.object(development_workflow, "start_work_item_run", change_role):
        outcome = run_autopilot_job(hub.worker.normal, hub.worker.control, hub.client, job)
    assert (outcome["state"], outcome["reason_code"]) == ("waiting_user", "permission_revision_changed")
    with hub.worker.normal.connect() as db:
        assert db.scalar(select(agent_sessions.c.session_id).where(agent_sessions.c.task_id == task_id)) is None
    print("手动启动和 Worker 重放都只生效一次。派发前权限版本改变，原作业等待用户处理。")
    return task_id


def _pause_and_resume(hub, task_id, key):
    pause = PauseTaskRequest(**guard(hub.tasks.query(hub.actor, task_id)))
    paused = hub.tasks.pause(hub.actor, task_id, pause, idempotency_key="pause-" + key)
    assert paused.status_code == 202
    resume = ResumeTaskRequest(**guard(paused.body))
    resumed = hub.tasks.resume(hub.actor, task_id, resume, idempotency_key="resume-" + key)
    assert resumed.status_code == 200
    with hub.worker.normal.connect() as db:
        job = db.scalars(select(autopilot_jobs.c.workflow_id).where(
            autopilot_jobs.c.source_command_id == resumed.body.command_id,
        )).one()
    return resumed.body, job


def _check_initial_permission(fixture, hub, original):
    worker = TaskApplication(hub.worker.normal, hub.worker.control, hub.client)
    projects = ProjectApplication(hub.api.normal)
    declaration = hub.tasks.query(hub.actor, original.task.task_id).declaration
    engine = create_engine_from_settings(fixture.settings("migrator"), purpose="maintenance")
    try:
        maintenance = IdentityMaintenance(engine)
        maintenance.create_user(CreateUserRequest(user_id="starter", display_name="启动任务的开发者"))
        session = maintenance.issue_session(IssueSessionRequest(
            user_id="starter", credential_file=str(hub.directory / "starter-session"),
        ))
        actor = _authenticated_actor("starter", session.session_id, 1)
        for code in ("permission_denied", "identity_not_current"):
            with UnitOfWork(hub.api.normal) as uow:
                project = get_project(uow, hub.actor, PROJECT)
            grant = projects.grant_role(hub.actor, PROJECT, GrantProjectRoleRequest(
                expected_project_revision=project.revision, expected_permission_revision=project.permission_revision,
                user_id="starter", role="developer", actions=("resource.read", "task.command"),
            ), idempotency_key="grant-" + code).body
            draft = hub.tasks.create(hub.actor, PROJECT, CreateTaskRequest(
                declaration=declaration, expected_project_revision=grant.project.revision,
            ), idempotency_key="draft-" + code).body
            task_id = draft.task_id
            bound = hub.tasks.bind_initial_input(hub.actor, task_id, BindInitialTaskInputRequest(
                **guard(draft), input_set_ref=original.input_set_ref,
            ), idempotency_key="bind")
            started = hub.tasks.start(actor, task_id, StartTaskRequest(**guard(bound.body)), idempotency_key="start")
            assert started.status_code == 202
            if code == "permission_denied":
                revoked = projects.revoke_role(hub.actor, PROJECT, RevokeProjectRoleRequest(
                    expected_project_revision=grant.project.revision,
                    expected_permission_revision=grant.project.permission_revision,
                    binding_id=grant.role_binding.binding_id,
                ), idempotency_key="revoke-starter")
                assert revoked.status_code == 200
            else:
                maintenance.disable_user(DisableUserRequest(user_id="starter"))
            for _ in range(2):
                with TestCase().assertRaisesRegex(IdentityError, f"^{code}$"):
                    worker.run_initial(started.body.command_id)
            task = hub.tasks.query(hub.actor, task_id)
            assert task.stage == "needs_attention" and task.attention.code == code
            assert task.version == started.body.version and task.work_items[0].state == "pending"
            with hub.worker.normal.connect() as db:
                assert db.scalars(select(event_log.c.command_id).where(
                    event_log.c.aggregate_id == task_id, event_log.c.event_type == "task.initial_permission_denied",
                )).one() == started.body.command_id
                assert db.scalar(select(autopilot_jobs.c.workflow_id).where(autopilot_jobs.c.subject_id == task_id)) is None
            _, job = _pause_and_resume(hub, task_id, code)
            outcome = run_autopilot_job(hub.worker.normal, hub.worker.control, hub.client, job)
            assert outcome["reason_code"] == "initial_developer_queued"
            assert hub.tasks.query(hub.actor, task_id).stage == "developing"
    finally:
        engine.dispose()
    print("首次执行前撤权或停用发起人，重复执行只记录一次原因，项目负责人暂停再恢复后成功派发。")


def _check_resume_replay(hub, task_id):
    resumed, job = _pause_and_resume(hub, task_id, "before-first-run")

    def abort(db):
        if db.scalar(select(autopilot_jobs.c.state).where(autopilot_jobs.c.workflow_id == job)) == "waiting_external":
            db.exec_driver_sql("SELECT 1 / 0")

    event.listen(hub.worker.control, "commit", abort)
    try:
        run_autopilot_job(hub.worker.normal, hub.worker.control, hub.client, job)
    except DatabaseFailure as error:
        assert str(error) == "database_commit_unconfirmed"
    else:
        raise AssertionError("未触发恢复作业提交前故障")
    finally:
        event.remove(hub.worker.control, "commit", abort)
    with hub.worker.normal.connect() as db:
        run_id, key = db.execute(select(agent_runs.c.run_id, commands.c.idempotency_key).join(
            commands, commands.c.command_id == agent_runs.c.source_command_id,
        ).join(agent_sessions, agent_sessions.c.session_id == agent_runs.c.session_id).where(
            agent_sessions.c.task_id == task_id,
        )).one()
    # 从手动入口重发同一启动请求，随后让原 Run 在恢复作业重放之前先结束。
    item, = hub.tasks.query(hub.actor, task_id).work_items
    request = StartTaskAgentRequest(**guard(resumed), work_item_id=item.work_item_id)
    code, run = hub.agents.start(hub.actor, task_id, request, idempotency_key=key)
    assert code == 202 and run.run_id == run_id
    RuntimeAdmission(hub.worker.normal, run_id).begin()
    agents = AgentRuntimeApplication(hub.worker.normal, hub.client, control_engine=hub.worker.control)
    result = agents._finish(run_id, None, None)
    assert result["state"] == "succeeded"
    outcome = run_autopilot_job(hub.worker.normal, hub.worker.control, hub.client, job)
    assert (outcome["state"], outcome["reason_code"]) == ("completed", result["turn"]["reason_code"])
    print("恢复作业重放时原 Run 已结束，手动入口和 Worker 都找到了同一轮。")
    return run


def _check_handoff(hub, task_id, inputs, run):
    with hub.worker.normal.connect() as db:
        workspace = WorkspaceBinding.model_validate(db.scalars(select(workspaces.c.binding_json).where(
            workspaces.c.task_id == task_id,
        )).one())
    with engineering(hub) as executor:
        checkout = MaterializeWorkspaceRequest(**workspace_guard(hub, workspace, inputs))
        execute(hub, executor, hub.spaces.materialize(
            hub.actor, workspace.workspace_id, checkout, idempotency_key="open",
        ))
        current = status(hub, workspace.workspace_id)
        takeover = WorkspaceHandoffRequest(
            **workspace_guard(hub, current.binding, inputs), action="takeover", reason="检查观测地点说明",
            expected_manifest_digest=current.current_manifest_digest,
        )
        taken = hub.handoffs.request(hub.actor, workspace.workspace_id, takeover, idempotency_key="takeover")
        assert executor.workspace_operation("workspace-handoff-takeover-" + taken.command_id)["ownership"] == "human_owned"

    resumed, job = _pause_and_resume(hub, task_id, "during-handoff")
    outcome = run_autopilot_job(hub.worker.normal, hub.worker.control, hub.client, job)
    assert (outcome["state"], outcome["reason_code"]) == ("waiting_user", "workspace_handoff_active")
    manual = StartTaskAgentRequest(**guard(resumed), work_item_id=workspace.work_item_id)
    code, refused = hub.agents.start(hub.actor, task_id, manual, idempotency_key="during-handoff")
    assert code == 409 and refused.code == "workspace_write_ownership_conflict"
    with hub.worker.normal.connect() as db:
        assert db.scalars(select(agent_runs.c.run_id).join(agent_sessions).where(
            agent_sessions.c.task_id == task_id,
        )).one() == run.run_id
    print("人工接管后，恢复任务和手动启动均未派发新 Run。")


if __name__ == "__main__":
    with TemporaryDirectory(prefix="ch-pre03-") as root, patch.dict(os.environ, CLOUDHELM_STATE_ROOT=root):
        with isolated_hub() as source:
            with services(*source) as hub:
                created, body = _submit(hub)
            process = get_context("spawn").Process(target=_crash_after_dispatch, args=source)
            process.start()
            process.join()
            assert process.exitcode == -signal.SIGKILL
            with services(*source) as hub:
                _check_restart(source[0], hub, created.task)
                _check_run_progress(hub, body)
                task_id = _check_permission_change(hub, created)
                run = _check_resume_replay(hub, task_id)
                _check_handoff(hub, task_id, created.input_set_ref, run)
                _check_initial_permission(source[0], hub, created)
