"""故障调查按事件入队，执行前重查故障归属和处置权限。"""

from collections.abc import Mapping
from typing import Any

from dbos import DBOSClient
from sqlalchemy import select

from database.uow import UnitOfWork
from modules.identity.actors import AuthoritativeResource, RecordedCommandActor
from modules.identity.autopilot import authorize_autopilot, lock_autopilot_actor, source_permission_revision
from modules.operations.tables import incidents
from modules.workflow.autopilot import AutopilotOutcome, bind_autopilot_job


def enqueue_autopilot(
    uow: UnitOfWork, client: DBOSClient, action: str, subject_id: str, source_command_id: str, dedupe_key: str,
) -> str:
    if action != "incident.auto_investigate":
        raise ValueError("autopilot_action_invalid")
    project_id = uow.connection.scalar(select(incidents.c.project_id).where(incidents.c.incident_id == subject_id))
    if project_id is None:
        raise ValueError("autopilot_subject_not_found")
    return bind_autopilot_job(
        uow, client, action, subject_id, source_command_id, dedupe_key,
        subject_kind="incident", project_id=project_id,
        permission_revision=source_permission_revision(uow, project_id, source_command_id),
    )


def admit_incident(uow: UnitOfWork, job: Mapping[str, Any]) -> RecordedCommandActor | AutopilotOutcome:
    actor = lock_autopilot_actor(uow, job)
    if isinstance(actor, AutopilotOutcome):
        return actor
    incident = uow.connection.execute(select(incidents.c.project_id, incidents.c.status).where(
        incidents.c.incident_id == job["subject_id"],
    ).with_for_update()).one_or_none()
    if incident is None or incident.project_id != job["project_id"]:
        return AutopilotOutcome("failed", "incident_not_found")
    if incident.status == "closed":
        return AutopilotOutcome("completed", "incident_closed")
    resource = AuthoritativeResource(
        incident.project_id, "incident", job["subject_id"], task_id=actor.source_scope.resource_id,
    )
    authorize_autopilot(uow, actor, resource, "incident.respond")
    return actor
