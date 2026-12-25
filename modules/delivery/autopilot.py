"""发布后的自动部署准备和返工，按发布所属项目检查权限。"""

from collections.abc import Mapping
from typing import Any

from dbos import DBOSClient
from sqlalchemy import select

from database.uow import UnitOfWork
from modules.delivery.deployment_tables import releases
from modules.identity.actors import AuthoritativeResource, RecordedCommandActor
from modules.identity.autopilot import authorize_autopilot, lock_autopilot_actor, source_permission_revision
from modules.workflow.autopilot import AutopilotOutcome, bind_autopilot_job


def enqueue_autopilot(
    uow: UnitOfWork, client: DBOSClient, action: str, subject_id: str, source_command_id: str, dedupe_key: str,
) -> str:
    if action not in {"release.prepare_deployments", "release.deployment_rework"}:
        raise ValueError("autopilot_action_invalid")
    project_id = uow.connection.scalar(select(releases.c.project_id).where(releases.c.release_id == subject_id))
    if project_id is None:
        raise ValueError("autopilot_subject_not_found")
    return bind_autopilot_job(
        uow, client, action, subject_id, source_command_id, dedupe_key,
        subject_kind="release", project_id=project_id,
        permission_revision=source_permission_revision(uow, project_id, source_command_id),
    )


def admit_release(uow: UnitOfWork, job: Mapping[str, Any]) -> RecordedCommandActor | AutopilotOutcome:
    actor = lock_autopilot_actor(uow, job)
    if isinstance(actor, AutopilotOutcome):
        return actor
    project_id = uow.connection.scalar(select(releases.c.project_id).where(releases.c.release_id == job["subject_id"]))
    if project_id != job["project_id"]:
        return AutopilotOutcome("failed", "release_not_found")
    resource = AuthoritativeResource(project_id, "release", job["subject_id"], task_id=actor.source_scope.resource_id)
    authorize_autopilot(uow, actor, resource, "project.manage")
    return actor
