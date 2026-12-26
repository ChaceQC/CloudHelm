"""RUN-01。在临时 Hub 中核对项目隔离、重复请求和执行后丢失响应的恢复。"""

from contextlib import closing
from unittest.mock import patch

from database.uow import UnitOfWork
from modules.collaboration.errors import TaskBoundaryError
from modules.execution.operation_index import read_operation, register_operation
from modules.operations.project_operations import get_project_operation, list_project_operations
from modules.projects.commands import ProjectApplication
from modules.repositories.commands import RepositoryApplication as SourceImportApplication
from modules.workflow.engineering_enqueuers import engineering_enqueuer
from modules.workspaces.git_url_import import ExternalGitSourceImporter
from packages.contracts.projects.settings import CreateProjectApiRequest
from packages.contracts.projects.sources import ImportGitSourceRequest
from tests.contracts.rules.task import run_checks
from tests.fixtures.hub import isolated_hub, services


def check(hub):
    assert run_checks()["cancellation_respects_independent_ownership"]
    projects = ProjectApplication(hub.api.normal)
    first, second = (
        projects.create_project(hub.actor, CreateProjectApiRequest(project_id=name, name=name),
                                idempotency_key=name).body.project for name in ("operation-a", "operation-b")
    )
    api = SourceImportApplication(hub.api.normal, hub.api.control,
                                  enqueue_operation=engineering_enqueuer(hub.client, "project"))
    request = ImportGitSourceRequest(expected_project_revision=first.revision, source_kind="empty_repo")
    result = api.import_git_repository(hub.actor, first.project_id, request, idempotency_key="import")
    assert result.status_code == 202
    assert api.import_git_repository(hub.actor, first.project_id, request, idempotency_key="import") == result
    operation_id = result.body.operation_id
    assert hub.client.retrieve_workflow("engineering-" + operation_id).get_status().status == "ENQUEUED"
    scope = hub.api.control, hub.actor, first.project_id
    (item,) = list_project_operations(*scope).items
    assert item.operation_id == operation_id and item.owner_kind == "project" and item.owner_id == first.project_id
    assert item.state == "accepted" and item.command_id == result.body.command_id
    try:
        get_project_operation(hub.api.control, hub.actor, second.project_id, operation_id)
    except TaskBoundaryError as error:
        assert error.status_code == 404 and error.code == "operation_not_found"
    else:
        raise AssertionError("查询泄露了另一个项目的操作")
    with UnitOfWork(hub.api.normal) as uow:
        original = dict(read_operation(uow.connection, operation_id, project_id=first.project_id))
        del original["created_at"]
        assert not register_operation(uow.connection, **original)
        try:
            register_operation(uow.connection, **{**original, "request_digest": "sha256:" + "0" * 64})
        except TaskBoundaryError as error:
            assert error.code == "operation_identity_conflict"
        else:
            raise AssertionError("同一操作 ID 接受了不同的请求")

    worker = SourceImportApplication(hub.worker.normal, hub.worker.control)
    with closing(ExternalGitSourceImporter(hub.directory / "git", worker.resolve_import_operation)) as importer:
        with patch.object(importer, "import_repository", wraps=importer.import_repository) as submit:
            # 执行器已写入 Git，但 Hub 未收到响应。恢复时只按原 ID 查询执行结果。
            assert importer.import_repository(operation_id).state == "published"
            assert get_project_operation(*scope, operation_id).summary.state == "accepted"
            registration = worker.finish_import(operation_id, importer)
            submit.assert_called_once_with(operation_id)
    detail = get_project_operation(*scope, operation_id)
    assert detail.summary.state == "registered" and detail.summary == list_project_operations(*scope, kind="source").items[0]
    assert detail.detail["registration"] == registration.model_dump(mode="json")
    print("项目隔离、重复请求、同 ID 不同内容、共享与独立操作取消规则、空仓库执行结果恢复均通过。")


if __name__ == "__main__":
    with isolated_hub() as source, services(*source) as current:
        check(current)
