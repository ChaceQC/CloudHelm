"""故障调查与自动处置按事件入队，执行前重查故障归属、状态和当前处置权限。"""

from collections.abc import Mapping
from typing import Any

from dbos import DBOSClient
from sqlalchemy import func, select, update

from database.uow import UnitOfWork
from modules.identity.actors import AuthoritativeResource, RecordedCommandActor
from modules.identity.autopilot import authorize_autopilot, lock_autopilot_actor, source_permission_revision
from modules.operations.response_tables import incident_remediation_states
from modules.operations.tables import incidents
from modules.common.outcomes import AutopilotOutcome
from modules.workflow.autopilot import bind_autopilot_job

_SUPPORTED_ACTIONS = frozenset({"incident.auto_investigate", "incident.auto_remediate"})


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
    if action not in _SUPPORTED_ACTIONS:
        raise ValueError("autopilot_action_invalid")
    project_id = uow.connection.scalar(select(incidents.c.project_id).where(incidents.c.incident_id == subject_id))
    if project_id is None:
        raise ValueError("autopilot_subject_not_found")
    return bind_autopilot_job(
        uow, client, action, subject_id, source_command_id, dedupe_key,
        subject_kind="incident", project_id=project_id,
        permission_revision=source_permission_revision(uow, project_id, source_command_id),
        trigger_kind=trigger_kind,
        related_object_kind=related_object_kind,
        related_object_id=related_object_id,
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
    resource = AuthoritativeResource(incident.project_id, "incident", job["subject_id"])
    authorize_autopilot(uow, actor, resource, "incident.respond")
    return actor


def admit_incident_remediation(uow: UnitOfWork, job: Mapping[str, Any]) -> RecordedCommandActor | AutopilotOutcome:
    """自动处置执行前核对故障状态与授权人当前权限；已恢复或已关闭时同步状态后结束。"""
    actor = lock_autopilot_actor(uow, job)
    if isinstance(actor, AutopilotOutcome):
        return actor
    incident = uow.connection.execute(select(incidents.c.project_id, incidents.c.status).where(
        incidents.c.incident_id == job["subject_id"],
    ).with_for_update()).one_or_none()
    if incident is None or incident.project_id != job["project_id"]:
        return AutopilotOutcome("failed", "incident_not_found")
    if incident.status in {"resolved", "closed"}:
        now = uow.connection.scalar(select(func.clock_timestamp()))
        uow.connection.execute(
            update(incident_remediation_states)
            .where(incident_remediation_states.c.incident_id == job["subject_id"])
            .values(
                status="recovered",
                stop_reason=None,
                pending_todo_kind=None,
                pending_target_id=None,
                updated_at=now,
            )
        )
        return AutopilotOutcome("completed", "incident_recovered")
    resource = AuthoritativeResource(incident.project_id, "incident", job["subject_id"])
    authorize_autopilot(uow, actor, resource, "incident.respond")
    return actor
