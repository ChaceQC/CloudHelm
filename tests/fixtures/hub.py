"""在临时 PostgreSQL 和独立 Git 目录中创建隔离的 Hub 测试夹具。"""

from contextlib import ExitStack, contextmanager
from pathlib import Path
import socket
from types import SimpleNamespace

from dbos import DBOSClient, DBOSPortableJSONSerializer

from database.connection import create_business_pools, create_engine_from_settings
from database.uow import UnitOfWork
from modules.agent_runtime.inbox import InboxGateway
from modules.agent_runtime.task_entry import TaskAgentApplication
from modules.collaboration.application import TaskApplication
from modules.identity.actors import _authenticated_actor
from modules.identity.bootstrap import IdentityMaintenance
from modules.workflow.version import APPLICATION_NAME, DBOS_SCHEMA
from packages.contracts.identity.sessions import CreateUserRequest, IssueSessionRequest
from tests.fixtures.database import database_fixture
from tests.fixtures.target import register_target_pool

ROOT = Path(__file__).resolve().parents[2]
PROJECT = "reference-notes"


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
    def register_target_hosts(*targets):
        with ExitStack() as setup:
            engine = create_engine_from_settings(fixture.settings("migrator"), purpose="maintenance")
            setup.callback(engine.dispose)
            with UnitOfWork(engine) as uow:
                for target in targets:
                    register_target_pool(uow, target)

    with ExitStack() as cleanup:
        api = create_business_pools(fixture.settings("api"))
        cleanup.callback(api.dispose)
        worker = create_business_pools(fixture.settings("worker"))
        cleanup.callback(worker.dispose)
        client = client_for(api.normal)
        cleanup.callback(client.destroy)
        yield SimpleNamespace(
            api=api, worker=worker, client=client, directory=fixture.runtime_dir,
            register_target_hosts=register_target_hosts,
            actor=_authenticated_actor("owner", session_id, 1),
            tasks=TaskApplication(api.normal, api.control, client),
            agents=TaskAgentApplication(api.normal, api.control, client),
            inbox=InboxGateway(worker.normal, client),
        )
