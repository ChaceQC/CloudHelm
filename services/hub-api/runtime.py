"""API-only startup: bounded pools and a client, never a workflow runtime."""

from dataclasses import dataclass, field
import re
from uuid import uuid4
from pathlib import Path
from typing import TYPE_CHECKING

from database.connection import BusinessPools, create_business_pools, create_engine_from_settings
from database.notifications import PostgresNotificationHub
from database.readiness import DatabaseNotReady, assert_runtime_ready
from database.settings import DatabaseConfigurationError, DatabaseSettings, load_database_settings
from database.uow import DatabaseFailure, UnitOfWork
from modules.bootstrap_hooks import register_all_hooks
from modules.projects.commands import ProjectApplication
from modules.agent_runtime.model_config_application import ModelConfigApplication
from modules.collaboration.task_entry import TaskAgentApplication
from modules.workspaces.workspace_views import read_task_workspace_descriptor
from modules.agent_runtime.task_files import read_task_workspace_diff
from modules.collaboration.rework import ReworkApplication
from modules.runner_gateway.application import ResourceApplication
from modules.integration.candidates import FixedCandidateApplication
from modules.integration.verification import VerificationApplication
from modules.integration.validity import VerificationImpactApplication
from modules.workspaces.handoffs import WorkspaceHandoffApplication
from modules.integration.merge_queue import MergeQueueApplication
from modules.collaboration.human_test_wiring import human_test_application
from modules.sandboxes.preview_access import PreviewAccessApplication
from modules.sandboxes.preview_environments import PreviewEnvironmentApplication
from modules.sandboxes.preview_timing import PreviewClock
from packages.contracts.sandboxes.preview_policy import PreviewProxyIdentity
from modules.delivery.deployment_application import DeliveryApplication
from modules.delivery.ssh_bootstrap import RemoteBootstrapApplication
from modules.queries.application import QueryApplication
from modules.workflow.version import APPLICATION_NAME, DBOS_SCHEMA

if TYPE_CHECKING:
    from dbos import DBOSClient
    from modules.collaboration.application import TaskApplication
    from modules.builds.commands import BuildApplication
    from modules.releases.commands import ReleaseApplication
    from modules.repositories.commands import RepositoryApplication
    from modules.workspaces.application import WorkspaceApplication
    from modules.sandboxes.development_application import WorkspaceDevelopmentApplication


_SAFE_STARTUP_CODE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")


def _classify_startup_error(error: Exception) -> str:
    if isinstance(error, (ApiStartupError, DatabaseConfigurationError, DatabaseNotReady, DatabaseFailure, ValueError)):
        code = str(error)
        if _SAFE_STARTUP_CODE.fullmatch(code):
            return code
    return "api_startup_failed"


class ApiStartupError(RuntimeError):
    """The original SDK/configuration/driver exception is intentionally hidden."""


@dataclass(slots=True, repr=False)
class ApiRuntime:
    pools: BusinessPools
    client: "DBOSClient"
    projects: ProjectApplication
    tasks: "TaskApplication"
    repositories: "RepositoryApplication"
    workspaces: "WorkspaceApplication"
    builds: "BuildApplication"
    releases: "ReleaseApplication"
    development: "WorkspaceDevelopmentApplication"
    resources: ResourceApplication
    delivery: DeliveryApplication
    remote_bootstrap: RemoteBootstrapApplication
    candidates: FixedCandidateApplication
    verifications: VerificationApplication
    verification_impacts: VerificationImpactApplication
    handoffs: WorkspaceHandoffApplication
    merges: MergeQueueApplication
    rework: ReworkApplication
    agents: TaskAgentApplication
    model_configs: ModelConfigApplication
    previews: PreviewAccessApplication
    preview_environments: PreviewEnvironmentApplication
    human_tests: object
    sync_epoch: str = field(default_factory=lambda: uuid4().hex)
    queries: QueryApplication | None = None
    notifier: PostgresNotificationHub | None = None
    dbos_client_engine: object | None = None

    def close(self) -> None:
        try:
            _cleanup(self.pools, self.client, self.notifier, self.dbos_client_engine)
        except Exception:
            raise ApiStartupError("api_shutdown_failed") from None


def _cleanup(pools, client, notifier=None, dbos_client_engine=None) -> None:
    try:
        if notifier is not None:
            notifier.close()
    finally:
        try:
            if client is not None:
                client.destroy()
        finally:
            try:
                if dbos_client_engine is not None:
                    dbos_client_engine.dispose()
            finally:
                if pools is not None:
                    pools.dispose()


def start_runtime(settings: DatabaseSettings | None = None, *, preview_clock: PreviewClock | None = None) -> ApiRuntime:
    """Called by lifespan only; imports and OpenAPI export do not invoke this."""
    register_all_hooks()
    pools, client, notifier, dbos_client_engine = None, None, None, None
    try:
        from dbos import DBOSClient, DBOSPortableJSONSerializer
        from modules.collaboration.application import TaskApplication
        from modules.builds.commands import BuildApplication
        from modules.releases.commands import ReleaseApplication
        from modules.repositories.commands import RepositoryApplication
        from modules.workflow.engineering_enqueuers import build_enqueuer, engineering_enqueuer
        from modules.workflow.engineering_enqueuers import development_environment_enqueuer
        from modules.execution import engineering_registry
        from modules.workspaces.application import WorkspaceApplication
        from modules.sandboxes.development_application import WorkspaceDevelopmentApplication
        from packages.contracts.workspaces.candidates import workspace_runtime_scope_id
        from importlib import import_module

        development_registry = import_module("services.dev-runner.workspace_development_registry")

        selected = settings if settings is not None else load_database_settings("api")
        if selected.role != "api":
            raise ApiStartupError("api_database_role_required")
        pools = create_business_pools(selected)
        with UnitOfWork(pools.normal) as uow:
            assert_runtime_ready(uow.connection, role="api")
        with UnitOfWork(pools.control) as uow:
            assert_runtime_ready(uow.connection, role="api")
        dbos_client_engine = create_engine_from_settings(selected, purpose="dbos_client")
        client = DBOSClient(
            system_database_engine=dbos_client_engine, dbos_system_schema=DBOS_SCHEMA,
            application_name=APPLICATION_NAME, serializer=DBOSPortableJSONSerializer(),
            use_listen_notify=False, retry_connection_errors=False,
            system_database_polling_concurrency=1, observability_query_timeout_sec=5,
        )
        from modules.workflow.engineering_enqueuers import preview_environment_enqueuer

        proxy_identity = PreviewProxyIdentity(proxy_id="hub-preview", boot_id=uuid4().hex)
        clock = preview_clock if preview_clock is not None else PreviewClock()
        previews = PreviewAccessApplication(pools.normal, pools.control, proxy_identity=proxy_identity, clock=clock)
        engineering_registration = engineering_registry.load_registration()
        preview_environments = PreviewEnvironmentApplication(pools.normal, pools.control,
            enqueue=preview_environment_enqueuer(client), proxy_identity=proxy_identity, clock=clock,
            engineering_registration=engineering_registration)
        sync_epoch = uuid4().hex
        notifier = PostgresNotificationHub(selected.url.get_secret_value())
        queries = QueryApplication(pools.normal, sync_epoch)
        return ApiRuntime(
            pools=pools, client=client, projects=ProjectApplication(pools.normal),
            tasks=TaskApplication(pools.normal, pools.control, client),
            repositories=RepositoryApplication(
                pools.normal, pools.control,
                enqueue_operation=engineering_enqueuer(client, "project"),
                engineering_registration=engineering_registration,
            ),
            workspaces=WorkspaceApplication(pools.normal, pools.control,
                runtime_scope_for=workspace_runtime_scope_id,
                enqueue_operation=engineering_enqueuer(client, "workspace")),
            builds=BuildApplication(pools.normal, pools.control, enqueue_operation=build_enqueuer(client)),
            releases=ReleaseApplication(
                pools.normal,
                pools.control,
                enqueue_build=build_enqueuer(client),
                enqueue_validation=engineering_enqueuer(client, "release_check"),
                autopilot_client=client,
                engineering_registration=engineering_registration,
            ),
            development=WorkspaceDevelopmentApplication(
                pools.normal, pools.control, prepared_spec_for=development_registry.registered_development_spec,
                enqueue_operation=development_environment_enqueuer(client),
            ),
            resources=ResourceApplication(pools.normal, pools.control),
            delivery=DeliveryApplication(pools.normal, pools.control,
                enqueue_deployment=engineering_enqueuer(client, "deployment"),
                autopilot_client=client),
            remote_bootstrap=RemoteBootstrapApplication(pools.normal, pools.control, client=client),
            candidates=FixedCandidateApplication(pools.normal, pools.control),
            verifications=VerificationApplication(pools.normal, pools.control, Path(__file__).resolve().parents[2]),
            verification_impacts=VerificationImpactApplication(pools.normal),
            handoffs=WorkspaceHandoffApplication(pools.normal, pools.control,
                enqueue_operation=engineering_enqueuer(client, "workspace"), client=client),
            merges=MergeQueueApplication(pools.normal, pools.control,
                enqueue_operation=engineering_enqueuer(client, "integration")),
            rework=ReworkApplication(pools.normal),
            agents=TaskAgentApplication(pools.normal, pools.control, client,
                diff_reader=lambda spec: read_task_workspace_diff(pools.control, spec),
                descriptor_reader=read_task_workspace_descriptor,
                engineering_registration=engineering_registration,
                preview_installation=preview_environments.installation),
            model_configs=ModelConfigApplication(pools.normal, pools.control, client=client),
            previews=previews, preview_environments=preview_environments,
            human_tests=human_test_application(pools.normal, pools.control, preview_environments, client=client),
            sync_epoch=sync_epoch,
            queries=queries,
            notifier=notifier,
            dbos_client_engine=dbos_client_engine,
        )
    except Exception as error:
        code = _classify_startup_error(error)
        try:
            _cleanup(pools, client, notifier, dbos_client_engine)
        except Exception:
            pass
        raise ApiStartupError(code) from None
