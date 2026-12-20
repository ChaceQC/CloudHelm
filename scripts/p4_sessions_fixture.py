"""在临时 PostgreSQL 和独立 Git 目录中创建两个便签开发会话。"""

from contextlib import ExitStack, closing, contextmanager
from multiprocessing import get_context
import os
from pathlib import Path
import signal
import socket
from types import SimpleNamespace

from dbos import DBOSClient, DBOSPortableJSONSerializer

from database.connection import create_business_pools, create_engine_from_settings
from modules.agent_runtime.inbox import InboxGateway
from modules.agent_runtime.model_config_application import ModelConfigApplication
from modules.agent_runtime.task_entry import TaskAgentApplication
from modules.collaboration.application import TaskApplication
from modules.collaboration.reference_inputs import ReferenceTaskApplication
from modules.identity.actors import _authenticated_actor
from modules.identity.bootstrap import IdentityMaintenance
from modules.projects.commands import ProjectApplication
from modules.projects.source_commands import SourceImportApplication
from modules.workflow.recovery import inspect_hub
from modules.workflow.version import APPLICATION_NAME, DBOS_SCHEMA
from modules.workspaces.source_import import ReferenceSourceImporter
from packages.contracts.p1.identity_requests import CreateProjectApiRequest, CreateUserRequest, IssueSessionRequest
from packages.contracts.p1.source_requests import ImportReferenceSourceRequest
from packages.contracts.p1.task_requests import StartTaskRequest, TaskBudget
from packages.contracts.p2.model_configs import UpsertModelConfigRequest
from packages.contracts.p2.task_agent import StartTaskAgentRequest
from packages.contracts.p2.work_plan import SetWorkPlanRequest
from scripts.p1.database_fixture import database_fixture

ROOT = Path(__file__).resolve().parents[1]
PROJECT = "p4-notes"


def guard(view):
    return dict(expected_version=view.version, expected_control_revision=view.control_revision,
                expected_input_validity_revision=view.input_validity_revision)


def client_for(engine):
    return DBOSClient(system_database_engine=engine, dbos_system_schema=DBOS_SCHEMA,
                      application_name=APPLICATION_NAME, serializer=DBOSPortableJSONSerializer(),
                      use_listen_notify=False, retry_connection_errors=False)


@contextmanager
def isolated_hub(*, port=None):
    if port is None:
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
    with database_fixture(port=port) as fixture:
        engine = create_engine_from_settings(fixture.settings("migrator"), purpose="maintenance")
        with ExitStack() as cleanup:
            cleanup.callback(engine.dispose)
            maintenance = IdentityMaintenance(engine)
            maintenance.create_user(CreateUserRequest(user_id="owner", display_name="便签负责人"))
            session = maintenance.issue_session(IssueSessionRequest(
                user_id="owner", credential_file=str(fixture.runtime_dir / "owner-session")))
        (fixture.runtime_dir / "git").mkdir(mode=0o700)
        (fixture.runtime_dir / "workspaces").mkdir(mode=0o700)
        try:
            yield fixture, session.session_id
        finally:
            # 冻结的候选只读。只在所有进程结束后恢复临时目录权限，交给夹具清理。
            for folder in (fixture.runtime_dir / "workspaces" / "candidates").rglob("*/"):
                folder.chmod(0o700)


@contextmanager
def services(fixture, session_id):
    with ExitStack() as cleanup:
        api = create_business_pools(fixture.settings("api"))
        cleanup.callback(api.dispose)
        worker = create_business_pools(fixture.settings("worker"))
        cleanup.callback(worker.dispose)
        client = client_for(api.normal)
        cleanup.callback(client.destroy)
        yield SimpleNamespace(
            api=api, worker=worker, client=client, directory=fixture.runtime_dir,
            actor=_authenticated_actor("owner", session_id, 1),
            tasks=TaskApplication(api.normal, api.control, client),
            agents=TaskAgentApplication(api.normal, api.control, client),
            inbox=InboxGateway(worker.normal, client),
        )


def create_pair(hub):
    actor, api, worker = hub.actor, hub.api, hub.worker
    project = ProjectApplication(api.normal).create_project(actor, CreateProjectApiRequest(
        project_id=PROJECT, name="便签"), idempotency_key="project").body.project
    imports = SourceImportApplication(api.normal, api.control)
    accepted = imports.import_reference(actor, PROJECT,
        ImportReferenceSourceRequest(expected_project_revision=project.revision), idempotency_key="import")
    assert accepted.status_code == 202, accepted.body.code
    operation = accepted.body.operation_id
    executor = SourceImportApplication(worker.normal, worker.control)
    with closing(ReferenceSourceImporter(hub.directory / "git", ROOT, executor.resolve_import_operation)) as importer:
        importer.import_reference(operation)
        executor.finish_import(operation, importer)
    source = imports.query(actor, PROJECT, operation)
    assert source.state == "registered", source.code
    binding = ReferenceTaskApplication(api.normal, ROOT).create(
        actor, PROJECT, source.registration, expected_project_revision=source.accepted_project_revision,
        title="便签搜索", goal="按标题搜索便签。", budget=TaskBudget(amount="1", currency="USD"), idempotency_key="task")
    task = binding.task_id
    started = hub.tasks.start(actor, task, StartTaskRequest(**guard(binding.bound.body)), idempotency_key="start")
    assert started.status_code == 202, started.body.code
    developers = [
        dict(key="frontend", goal="输入搜索词", deliverable="页面",
             writable_paths=["frontend/src/App.tsx", "frontend/src/api.ts"]),
        dict(key="backend", goal="按标题搜索", deliverable="接口",
             writable_paths=["backend/app/routes.py", "backend/openapi.json"]),
    ]
    request = SetWorkPlanRequest(**guard(hub.tasks.query(actor, task)),
                                 plan=dict(contract="GET /api/notes?q=周报", developers=developers))
    saved = hub.tasks.set_work_plan(actor, task, request, idempotency_key="plan")
    assert saved.status_code == 200, saved.body.code
    config = UpsertModelConfigRequest(config_id="drill", display_name="离线费用核对", auth_mode="none",
        base_url="https://drill.invalid/v1", default_model_name="offline", set_as_default=True,
        models=({"model_id": "offline", "pricing": {"basis": "custom", "token_unit": 10000,
                 "short": {"input_rate": "1", "output_rate": "0"}}},))
    status, result = ModelConfigApplication(api.normal, api.control).upsert_config(
        actor, config, project_id=PROJECT, idempotency_key="model")
    assert status == 201, result.code
    pair = {}
    for key in ("frontend", "backend"):
        view = hub.tasks.query(actor, task)
        item = next(item for item in view.work_items if item.assignment.key == key)
        start = StartTaskAgentRequest(**guard(view), work_item_id=item.work_item_id)
        status, run = hub.agents.start(actor, task, start, idempotency_key=key)
        assert status == 202 and run.state == "queued", run.code
        pair[key] = run
    return task, pair


def _run_until_interruption(source, phase, previous, sender):
    with services(*source) as hub:
        sender.send(phase(hub, *previous))
        os.kill(os.getpid(), signal.SIGKILL)


def interrupt(source, phase, *previous):
    """提交后强制停止子进程。父进程只接收下次核对用的标识和摘要。"""
    context = get_context("spawn")
    reader, writer = context.Pipe(duplex=False)
    with reader, writer:
        process = context.Process(target=_run_until_interruption, args=(source, phase, previous, writer))
        process.start()
        process.join()
        assert process.exitcode == -signal.SIGKILL, phase.__name__
        expected = reader.recv()
    fixture, _ = source
    admin = create_engine_from_settings(fixture.settings("migrator"), purpose="maintenance")
    with ExitStack() as cleanup:
        cleanup.callback(admin.dispose)
        client = client_for(admin)
        cleanup.callback(client.destroy)
        with admin.begin() as connection:
            report = inspect_hub(connection, client, switching=True)
    return expected, report
