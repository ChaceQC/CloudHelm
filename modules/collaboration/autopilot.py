"""开发任务入队时记录输入版本，Worker 派发前重新核对权限、任务和写入权。"""

from collections.abc import Mapping
from typing import Any

from dbos import DBOSClient
from sqlalchemy import select
from sqlalchemy.engine import Connection

from database.uow import UnitOfWork
from modules.collaboration.guards import read_task, task_resource
from modules.identity.actors import RecordedCommandActor
from modules.identity.autopilot import authorize_autopilot, lock_autopilot_actor, source_permission_revision
from modules.workflow.autopilot import AutopilotContext, AutopilotOutcome, bind_autopilot_job
from modules.workspaces.handoff_tables import workspace_handoffs

_DEVELOPMENT_ACTIONS = {
    "task.start_initial", "task.resume_progress", "task.after_agent_run", "task.after_candidate", "task.after_composition",
    "task.review_interface_proposal",
    "task.after_merge_prepared", "task.after_dev_env_disposed", "task.after_final_check",
    "task.after_merge_applied", "task.after_human_test",
}
_RELEASE_ACTIONS = {"task.after_completed", "task.after_release_check"}


def task_app(ctx: AutopilotContext):
    from modules.collaboration.application import TaskApplication

    runtime = ctx.runtime
    return runtime.tasks or TaskApplication(runtime.engine, runtime.control_engine, runtime.client)


def enqueue_autopilot(
    uow: UnitOfWork,
    client: DBOSClient,
    action: str,
    subject_id: str,
    source_command_id: str,
    dedupe_key: str,
    *,
    trigger_kind: str | None = None,
    related_object_kind: str | None = None,
    related_object_id: str | None = None,
) -> str:
    if action not in _DEVELOPMENT_ACTIONS and action not in _RELEASE_ACTIONS:
        raise ValueError("autopilot_action_invalid")
    task = read_task(uow.connection, subject_id)
    permission = source_permission_revision(uow, task["project_id"], source_command_id, task_id=subject_id)
    return bind_autopilot_job(
        uow, client, action, subject_id, source_command_id, dedupe_key,
        subject_kind="task", project_id=task["project_id"], permission_revision=permission,
        control_revision=task["control_revision"], input_revision=task["input_validity_revision"],
        trigger_kind=trigger_kind,
        related_object_kind=related_object_kind,
        related_object_id=related_object_id,
    )


def has_active_handoff(connection: Connection, task_id: str) -> bool:
    return connection.scalar(select(workspace_handoffs.c.handoff_id).where(
        workspace_handoffs.c.task_id == task_id,
        workspace_handoffs.c.state != "agent_owned",
    ).limit(1)) is not None


def progress_blocker(
    task: Mapping[str, Any], control_revision: int | None, input_revision: int | None,
) -> AutopilotOutcome | None:
    if task["cancel_requested_at"] is not None or task["state"] == "cancelled":
        return AutopilotOutcome("completed", "task_cancelled")
    if task["state"] == "completed":
        return AutopilotOutcome("completed", "task_already_completed")
    if task["state"] == "failed":
        return AutopilotOutcome("failed", "task_failed")
    if task["state"] == "paused":
        return AutopilotOutcome("waiting_user", "task_paused")
    if task["state"] == "waiting_input":
        return AutopilotOutcome("waiting_user", "task_waiting_input")
    if task["ordinary_progress_closed"]:
        return AutopilotOutcome("completed", "task_progress_closed")
    if task["state"] != "active":
        return AutopilotOutcome("failed", "task_not_active")
    if task["control_revision"] != control_revision:
        return AutopilotOutcome("completed", "control_revision_changed")
    if task["input_status"] != "valid":
        return AutopilotOutcome("waiting_user", "input_not_current")
    if task["input_validity_revision"] != input_revision:
        return AutopilotOutcome("completed", "input_validity_revision_changed")
    return None


def task_is_current(task: Mapping[str, Any] | None, ctx: AutopilotContext) -> bool:
    return task is not None and task["deleted_at"] is None and progress_blocker(
        task, ctx.expected_control_revision, ctx.expected_input_validity_revision,
    ) is None


def admit_task(uow: UnitOfWork, job: Mapping[str, Any]) -> RecordedCommandActor | AutopilotOutcome:
    actor = lock_autopilot_actor(uow, job)
    if isinstance(actor, AutopilotOutcome):
        return actor
    task = read_task(uow.connection, job["subject_id"], for_update=True)
    if task["project_id"] != job["project_id"]:
        return AutopilotOutcome("failed", "task_ownership_changed")
    preparing_release = job["action"] in _RELEASE_ACTIONS
    authorize_autopilot(uow, actor, task_resource(task), "project.manage" if preparing_release else "task.command")
    if preparing_release:
        if task["cancel_requested_at"] is not None or task["state"] == "cancelled":
            return AutopilotOutcome("completed", "task_cancelled")
        if task["state"] != "completed":
            return AutopilotOutcome("failed", "task_not_completed")
        if task["control_revision"] != job["expected_control_revision"]:
            return AutopilotOutcome("completed", "control_revision_changed")
        return actor
    blocked = progress_blocker(task, job["expected_control_revision"], job["expected_input_validity_revision"])
    if blocked is not None:
        return blocked
    if has_active_handoff(uow.connection, task["task_id"]):
        return AutopilotOutcome("waiting_user", "workspace_handoff_active")
    return actor
