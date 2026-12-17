"""Soft-delete a Task with live-resource, active-run, and Release dependency guards."""

from sqlalchemy import func, select, update

from modules.agent_runtime.tables import agent_runs, agent_sessions
from modules.collaboration.command_support import (
    TaskCommandContext, command_result, record_event, update_task, visible_blockers,
)
from modules.collaboration.errors import TaskBoundaryError
from modules.collaboration.facts import _read_task_operation_projection
from modules.collaboration.guards import check_task_revisions
from modules.delivery.deployment_tables import releases
from modules.integration.human_test_tables import human_test_sessions
from modules.integration.merge_tables import merge_queue
from modules.workspaces.development_tables import workspace_development_environments
from modules.workspaces.preview_access_tables import preview_environments
from packages.contracts.p0.task_control_contracts import _settled
from packages.contracts.p1.task_requests import DeleteTaskRequest
from packages.contracts.p1.task_results import TaskBlocker


def _deletion_blockers(context: TaskCommandContext) -> tuple[str, tuple[TaskBlocker, ...]] | None:
    connection = context.uow.connection
    task_id = context.task["task_id"]
    active_runs = connection.scalars(
        select(agent_runs.c.run_id)
        .join(agent_sessions, agent_runs.c.session_id == agent_sessions.c.session_id)
        .where(
            agent_sessions.c.task_id == task_id,
            agent_runs.c.state.in_(("queued", "running")),
        ).limit(8)
    ).all()
    if active_runs:
        return "task_has_active_agent_runs", tuple(
            TaskBlocker(code="task_has_active_agent_runs", object_kind="agent_run", object_id=run_id)
            for run_id in active_runs
        )

    active_dev_envs = connection.scalars(
        select(workspace_development_environments.c.environment_id).where(
            workspace_development_environments.c.task_id == task_id,
            workspace_development_environments.c.state != "disposed",
        ).limit(8)
    ).all()
    if active_dev_envs:
        return "task_has_active_dev_environments", tuple(
            TaskBlocker(code="task_has_active_dev_environments", object_kind="development_environment", object_id=eid)
            for eid in active_dev_envs
        )

    active_previews = connection.scalars(
        select(preview_environments.c.environment_id).where(
            preview_environments.c.task_id == task_id,
            preview_environments.c.state.notin_(("stopped", "failed")),
        ).limit(8)
    ).all()
    if active_previews:
        return "task_has_active_previews", tuple(
            TaskBlocker(code="task_has_active_previews", object_kind="preview_environment", object_id=eid)
            for eid in active_previews
        )

    active_human_tests = connection.scalars(
        select(human_test_sessions.c.session_id).where(
            human_test_sessions.c.task_id == task_id,
            human_test_sessions.c.state.in_(("preparing", "awaiting_human", "testing")),
        ).limit(8)
    ).all()
    if active_human_tests:
        return "task_has_active_human_tests", tuple(
            TaskBlocker(code="task_has_active_human_tests", object_kind="human_test_session", object_id=sid)
            for sid in active_human_tests
        )

    active_queue = connection.scalars(
        select(merge_queue.c.entry_id).where(
            merge_queue.c.task_id == task_id,
            merge_queue.c.state.in_(("queued", "preparing", "awaiting_evidence", "applying")),
        ).limit(8)
    ).all()
    if active_queue:
        return "task_has_active_merge_queue", tuple(
            TaskBlocker(code="task_has_active_merge_queue", object_kind="merge_queue", object_id=eid)
            for eid in active_queue
        )

    # Completion and cancellation advance control_revision without invalidating physical closure.
    operations = _read_task_operation_projection(connection, context.task, None, for_cancellation=True)
    unsettled = [fact for fact in operations if fact.affects_completion and not _settled(fact)]
    if unsettled:
        return "task_has_unreleased_resources", tuple(
            TaskBlocker(code="task_has_unreleased_resources", object_kind="operation",
                        object_id=fact.operation_ref.object_id)
            for fact in unsettled[:8]
        )

    release_rows = connection.execute(
        select(releases.c.release_id, releases.c.value_json).where(releases.c.project_id == context.task["project_id"])
    ).mappings().all()
    referencing_releases = [
        row["release_id"]
        for row in release_rows
        if isinstance(row["value_json"], dict) and row["value_json"].get("task_id") == task_id
    ]
    if referencing_releases:
        return "task_referenced_by_release", tuple(
            TaskBlocker(code="task_referenced_by_release", object_kind="release", object_id=rid)
            for rid in referencing_releases[:8]
        )
    return None


def delete_task(context: TaskCommandContext, request: DeleteTaskRequest):
    task = context.task
    if task.get("deleted_at") is not None:
        raise TaskBoundaryError("task_not_found", status_code=404)
    check_task_revisions(
        task,
        expected_version=request.expected_version,
        expected_control_revision=request.expected_control_revision,
        expected_input_validity_revision=request.expected_input_validity_revision,
    )
    connection = context.uow.connection
    blocked = _deletion_blockers(context)
    if blocked is not None:
        code, blockers = blocked
        return command_result(
            context, "blocked", code, blockers=visible_blockers(context, blockers),
        ), 409

    now = connection.scalar(select(func.clock_timestamp()))
    update_task(context, ordinary_progress_closed=True, deleted_at=now)
    connection.execute(
        update(agent_sessions).where(
            agent_sessions.c.task_id == task["task_id"],
            agent_sessions.c.deleted_at.is_(None),
        ).values(deleted_at=now)
    )
    result = command_result(context, "deleted", "task_deleted")
    record_event(context, result, "task.deleted")
    return result, 200
