"""通过只读工具网关访问当前工作项文件，短数据库事务限流，磁盘读取并发执行。"""

import threading

from database.uow import UnitOfWork
from modules.common.errors import TaskBoundaryError
from modules.identity.actors import actor_for_command
from modules.common.errors import IdentityError
from modules.workspaces.operations import read_workspace_row
from modules.workspaces.queries import workspace_read_spec_in_uow
from modules.common.errors import WorkspaceFileError
from packages.contracts.agent.workspace_tools import WorkspaceToolRequest
from modules.common.errors import RunDisqualified
from modules.agent_runtime.admission import current_run
from .tool_errors import rejected_response

_MAX_CONCURRENT_DB_UOW = 3


class WorkspaceCodeGateway:
    def __init__(self, engine, reader, *, db_semaphore: threading.Semaphore | None = None):
        self.engine, self.reader = engine, reader
        self._db_semaphore = db_semaphore if db_semaphore is not None else threading.Semaphore(_MAX_CONCURRENT_DB_UOW)

    def query(self, run_id, name, query: WorkspaceToolRequest):
        try:
            with self._db_semaphore:
                with UnitOfWork(self.engine) as uow:
                    task, _, run, request, _ = current_run(uow, run_id)
                    workspace = read_workspace_row(uow.connection, query.workspace_id)
                    if (workspace["project_id"] != task["project_id"]
                            or workspace["task_id"] != task["task_id"]
                            or workspace["work_item_id"] != request.context.work_item_id):
                        raise TaskBoundaryError("agent_workspace_not_found", status_code=404)
                    actor = actor_for_command(uow, run["source_command_id"])
                    spec = workspace_read_spec_in_uow(uow, actor, query.workspace_id)
                    if self.reader is None:
                        raise TaskBoundaryError("agent_workspace_reader_unavailable")
            try:
                result = self.reader(spec, name, query)
            finally:
                with self._db_semaphore:
                    with UnitOfWork(self.engine) as uow:
                        task, _, run, _, _ = current_run(uow, run_id)
                        actor = actor_for_command(uow, run["source_command_id"])
                        current_spec = workspace_read_spec_in_uow(uow, actor, query.workspace_id)
                        if current_spec != spec:
                            raise TaskBoundaryError(
                                "workspace_revision_conflict",
                                details={
                                    "workspace_id": query.workspace_id,
                                    "workspace_revision": current_spec.binding.workspace_revision,
                                    "write_generation": current_spec.binding.write_generation,
                                },
                            )
            return result
        except RunDisqualified:
            raise
        except (TaskBoundaryError, IdentityError, WorkspaceFileError) as error:
            extra = {"workspace_id": query.workspace_id}
            query_path = getattr(query, "path", None)
            if query_path and "path" not in getattr(error, "details", {}):
                extra["path"] = query_path
            return rejected_response(error, **extra)
