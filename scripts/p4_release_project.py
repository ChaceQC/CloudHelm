"""在本轮空库创建便签项目和任务，导入平台托管的 Git 示例。"""

from contextlib import ExitStack, contextmanager
from importlib import import_module
import os
from pathlib import Path
from types import SimpleNamespace

from dbos import DBOSClient, DBOSPortableJSONSerializer

from database.connection import create_business_pools, create_engine_from_settings
from modules.agent_runtime.model_config_application import ModelConfigApplication
from modules.agent_runtime.task_entry import TaskAgentApplication
from modules.collaboration.application import TaskApplication
from modules.collaboration.reference_inputs import ReferenceTaskApplication
from modules.identity.bootstrap import IdentityMaintenance
from modules.projects.commands import ProjectApplication
from modules.projects.source_commands import SourceImportApplication
from modules.workflow.engineering_enqueuers import engineering_enqueuer
from modules.workflow.version import APPLICATION_NAME, DBOS_SCHEMA
from modules.workspaces.application import WorkspaceApplication
from packages.contracts.p1.identity_requests import CreateProjectApiRequest, CreateUserRequest
from packages.contracts.p1.source_requests import ImportReferenceSourceRequest
from packages.contracts.p1.task_requests import StartTaskRequest, TaskBudget
from packages.contracts.p1.workspace_candidates import workspace_runtime_scope_id
from packages.contracts.p2.model_configs import UpsertModelConfigRequest
from scripts.p4_permits_fixture import new_session
from scripts.p4_release_versions import REPAIR_VERSIONS, VERSIONS

COMMIT = "7ec1ab83bdc963b4d6521d832f7f53f7a874dc11"


def guard(view):
    return dict(expected_version=view.version, expected_control_revision=view.control_revision,
                expected_input_validity_revision=view.input_validity_revision)


def start_tasks(db, pools, client, actor, engineering):
    project_id = "p4-" + db.project_name[-12:]
    result = ProjectApplication(pools.normal).create_project(
        actor, CreateProjectApiRequest(project_id=project_id, name="便签"), idempotency_key="p4-project")
    assert result.status_code == 201
    sources = SourceImportApplication(pools.normal, pools.control)
    requested = sources.import_reference(actor, project_id,
        ImportReferenceSourceRequest(expected_project_revision=result.body.project.revision),
        idempotency_key="p4-import")
    assert requested.status_code == 202, requested.body.code
    operation = requested.body.operation_id
    engineering.source_import(operation)
    imported = sources.query(actor, project_id, operation)
    assert imported.state == "registered" and imported.registration.source_ref.revision == COMMIT
    app = TaskApplication(pools.normal, pools.control, client)
    tasks = []
    versions = REPAIR_VERSIONS if os.environ.get("P5_REPAIRS") == "1" else VERSIONS
    for version in versions:
        binding = ReferenceTaskApplication(pools.normal, Path.cwd()).create(
            actor, project_id, imported.registration, expected_project_revision=imported.accepted_project_revision,
            title=version.title, goal=version.goal, budget=TaskBudget(amount="1", currency="USD"),
            idempotency_key="p4-create-" + version.key)
        started = app.start(actor, binding.task_id, StartTaskRequest(**guard(binding.bound.body)),
                            idempotency_key="p4-start-" + version.key)
        assert started.status_code == 202 and app.query(actor, binding.task_id).state == "active"
        tasks.append((version, started.body))
    # 登记工作区需要模型配置。全部会话都在启动 Worker 前停止，演练不调用模型。
    config = UpsertModelConfigRequest(config_id="p4-local", display_name="仅登记会话", auth_mode="none",
        base_url="https://p4.invalid/v1", default_model_name="p4-free", set_as_default=True,
        models=({"model_id": "p4-free", "pricing": {"basis": "free"}},))
    status, saved = ModelConfigApplication(pools.normal, pools.control).upsert_config(
        actor, config, project_id=project_id, idempotency_key="p4-model")
    assert status == 201 and saved.default_config_id == config.config_id
    return app, tasks, project_id, imported.registration.source_record.source


@contextmanager
def project(db, registry, worker_client):
    with ExitStack() as resources:
        admin = create_engine_from_settings(db.settings("migrator"), purpose="maintenance")
        resources.callback(admin.dispose)
        maintenance = IdentityMaintenance(admin)
        maintenance.create_user(CreateUserRequest(user_id="owner", display_name="本机演练受托审批"))
        actor = new_session(maintenance, db.runtime_dir / "p4-session")
        pools = create_business_pools(db.settings("api"))
        resources.callback(pools.dispose)
        worker = create_business_pools(db.settings("worker"))
        resources.callback(worker.dispose)
        client = DBOSClient(system_database_engine=pools.normal, dbos_system_schema=DBOS_SCHEMA,
            application_name=APPLICATION_NAME, serializer=DBOSPortableJSONSerializer(),
            use_listen_notify=False, retry_connection_errors=False)
        resources.callback(client.destroy)
        runtime = import_module("services.hub-worker.engineering_runtime")
        engineering = runtime.EngineeringRuntime(worker.normal, worker.control, registry, client=worker_client)
        resources.callback(engineering.close)
        app, tasks, project_id, source = start_tasks(db, pools, client, actor, engineering)
        shared = dict(
            app=app, project_id=project_id, actor=actor, pools=pools, worker=worker,
            client=client, eng=engineering, maintenance_engine=admin, source=source,
            base_commit=COMMIT, worker_running=False,
            agents=TaskAgentApplication(pools.normal, pools.control, client),
            spaces=WorkspaceApplication(pools.normal, pools.control, runtime_scope_for=workspace_runtime_scope_id,
                enqueue_operation=engineering_enqueuer(client, "workspace")))
        yield [SimpleNamespace(**shared, task_id=start.task_id, start=start, version=version)
               for version, start in tasks]
