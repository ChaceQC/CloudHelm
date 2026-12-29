"""更新任务展示标题与置顶状态，不干预任务状态机、控制修订与声明不可变性。"""

from sqlalchemy import func

from modules.common.errors import TaskBoundaryError
from modules.tasks.command_support import (
    TaskCommandContext,
    command_result,
    record_event,
    update_task,
)
from packages.contracts.tasks.requests import UpdateTaskMetadataRequest


def update_task_metadata(context: TaskCommandContext, request: UpdateTaskMetadataRequest):
    task = context.task
    if task["version"] != request.expected_version:
        raise TaskBoundaryError("resource_revision_conflict")

    updates: dict[str, object] = {}
    if request.title is not None:
        cleaned_title = request.title.strip()
        if not cleaned_title or "\x00" in cleaned_title:
            raise TaskBoundaryError("task_title_required", status_code=422)
        updates["display_title"] = cleaned_title
    if request.pinned is True:
        updates["pinned_at"] = func.clock_timestamp()
    elif request.pinned is False:
        updates["pinned_at"] = None

    if not updates:
        raise TaskBoundaryError("task_metadata_update_empty", status_code=422)

    update_task(context, **updates)
    result = command_result(context, "updated", "task_updated")
    record_event(context, result, "task.updated")
    return result, 200
