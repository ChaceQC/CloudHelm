"""项目级只读查询应用入口：所有概览、待办、分页列表与交付进度统一使用普通连接池。"""

from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.engine import Engine

from database.uow import UnitOfWork
from modules.identity.actors import Actor
from modules.projects.queries import get_project
from modules.queries.deliveries import list_deliveries as query_deliveries
from modules.queries.delivery_progress import delivery_progress_in_uow
from modules.queries.deployments import list_deployment_plans as query_deployment_plans
from modules.queries.inbox import build_project_inbox
from modules.queries.incidents import list_incidents as query_incidents
from modules.queries.operations import get_project_operation_in_uow, list_project_operations_in_uow
from modules.queries.overview import build_project_overview
from modules.queries.releases import list_releases as query_releases
from modules.queries.tasks import list_tasks as query_tasks
from modules.sync.dispatch import public_stream_id, stream_head
from packages.contracts.queries.delivery_progress import DeliveryProgress
from packages.contracts.queries.inbox import ProjectInbox
from packages.contracts.queries.overview import ProjectOverview
from packages.contracts.queries.pages import (
    DeliveryPage,
    DeploymentPlanPage,
    IncidentPage,
    ReleasePage,
    TaskPage,
)
from packages.contracts.queries.project_operations import (
    ProjectOperationDetailView,
    ProjectOperationKind,
    ProjectOperationListView,
)


class QueryApplication:
    """封装项目级所有只读查询，绑定普通连接池与当前同步纪元。"""

    def __init__(self, engine: Engine, epoch: str) -> None:
        self.engine = engine
        self.epoch = epoch

    def overview(self, actor: Actor, project_id: str) -> ProjectOverview:
        with UnitOfWork(self.engine) as uow:
            uow.connection.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ"))
            project = get_project(uow, actor, project_id)
            head = stream_head(uow.connection, project_id)
            stream_id = public_stream_id(head, self.epoch)
            return build_project_overview(uow, actor, project, head, stream_id)

    def inbox(self, actor: Actor, project_id: str) -> ProjectInbox:
        with UnitOfWork(self.engine) as uow:
            project = get_project(uow, actor, project_id)
            return build_project_inbox(uow, actor, project)

    def list_tasks(
        self,
        actor: Actor,
        project_id: str,
        *,
        limit: int = 20,
        after: str | None = None,
        state: str | None = None,
        search: str | None = None,
    ) -> TaskPage:
        with UnitOfWork(self.engine) as uow:
            return query_tasks(uow, actor, project_id, limit=limit, after=after, state=state, search=search)

    def list_releases(
        self,
        actor: Actor,
        project_id: str,
        *,
        limit: int = 20,
        after: str | None = None,
    ) -> ReleasePage:
        with UnitOfWork(self.engine) as uow:
            return query_releases(uow, actor, project_id, limit=limit, after=after)

    def list_deployment_plans(
        self,
        actor: Actor,
        project_id: str,
        *,
        limit: int = 20,
        after: str | None = None,
        binding_id: str | None = None,
        status: str | None = None,
    ) -> DeploymentPlanPage:
        with UnitOfWork(self.engine) as uow:
            return query_deployment_plans(
                uow,
                actor,
                project_id,
                limit=limit,
                after=after,
                binding_id=binding_id,
                status=status,
            )

    def list_incidents(
        self,
        actor: Actor,
        project_id: str,
        *,
        limit: int = 20,
        after: str | None = None,
        state: str | None = None,
        binding_id: str | None = None,
    ) -> IncidentPage:
        with UnitOfWork(self.engine) as uow:
            return query_incidents(
                uow,
                actor,
                project_id,
                limit=limit,
                after=after,
                state=state,
                binding_id=binding_id,
            )

    def list_operations(
        self,
        actor: Actor,
        project_id: str,
        *,
        limit: int = 25,
        after: str | None = None,
        kind: ProjectOperationKind | None = None,
    ) -> ProjectOperationListView:
        with UnitOfWork(self.engine) as uow:
            return list_project_operations_in_uow(
                uow, actor, project_id, limit=limit, after=after, kind=kind,
            )

    def get_operation(
        self,
        actor: Actor,
        project_id: str,
        operation_id: str,
    ) -> ProjectOperationDetailView:
        with UnitOfWork(self.engine) as uow:
            return get_project_operation_in_uow(uow, actor, project_id, operation_id)

    def list_deliveries(
        self,
        actor: Actor,
        project_id: str,
        *,
        limit: int = 20,
        after: str | None = None,
        task_id: str | None = None,
        release_id: str | None = None,
        binding_id: str | None = None,
        incident_id: str | None = None,
    ) -> DeliveryPage:
        with UnitOfWork(self.engine) as uow:
            return query_deliveries(
                uow,
                actor,
                project_id,
                limit=limit,
                after=after,
                task_id=task_id,
                release_id=release_id,
                binding_id=binding_id,
                incident_id=incident_id,
            )

    def delivery_progress(
        self,
        actor: Actor,
        project_id: str,
        delivery_id: str,
    ) -> DeliveryProgress:
        with UnitOfWork(self.engine) as uow:
            return delivery_progress_in_uow(uow, actor, project_id, delivery_id)
