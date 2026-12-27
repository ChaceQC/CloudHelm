"""发布与交付自动推进的入队与权限准入检查。"""

from __future__ import annotations

from collections.abc import Mapping
import hashlib
from typing import Any

from dbos import DBOSClient
from sqlalchemy import select

from database.uow import UnitOfWork
from modules.identity.actors import AuthoritativeResource, RecordedCommandActor
from modules.identity.autopilot import authorize_autopilot, lock_autopilot_actor, source_permission_revision
from modules.projects.tables import project_deliveries
from modules.releases.tables import releases
from modules.workflow.autopilot import AutopilotOutcome, bind_autopilot_job

_MAX_DEDUPE_KEY_LENGTH = 160


def make_bounded_dedupe_key(prefix: str, *parts: str) -> str:
    """构造不超过 160 字符的确定性去重键，过长时保留前缀与首段并附内容摘要。"""
    raw = "-".join((prefix, *(str(part) for part in parts if part)))
    if len(raw) <= _MAX_DEDUPE_KEY_LENGTH:
        return raw
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]
    if parts and len(prefix) + len(parts[0]) + 34 <= _MAX_DEDUPE_KEY_LENGTH:
        return f"{prefix}-{parts[0]}-{digest}"
    return f"{prefix}-{digest}"[:_MAX_DEDUPE_KEY_LENGTH]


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
    if action not in {"release.prepare_deployments", "release.deployment_rework"}:
        raise ValueError("autopilot_action_invalid")
    project_id = uow.connection.scalar(select(releases.c.project_id).where(releases.c.release_id == subject_id))
    if project_id is None:
        raise ValueError("autopilot_subject_not_found")
    return bind_autopilot_job(
        uow, client, action, subject_id, source_command_id, dedupe_key,
        subject_kind="release", project_id=project_id,
        permission_revision=source_permission_revision(uow, project_id, source_command_id),
        trigger_kind=trigger_kind,
        related_object_kind=related_object_kind,
        related_object_id=related_object_id,
    )


def enqueue_delivery_advance(
    uow: UnitOfWork,
    client: DBOSClient | None,
    *,
    action: str,
    source_command_id: str,
    dedupe_key: str,
    delivery_id: str | None = None,
    release_id: str | None = None,
    project_id: str | None = None,
    trigger_kind: str | None = None,
    related_object_kind: str | None = None,
    related_object_id: str | None = None,
) -> str | None:
    """统一通过发布模块的交付推进入口入队，确保同事务去重与唤醒。"""
    from modules.releases.requests import enqueue_delivery_advance_in_uow

    resolved_project_id = project_id
    if resolved_project_id is None and delivery_id is not None:
        resolved_project_id = uow.connection.scalar(select(project_deliveries.c.project_id).where(
            project_deliveries.c.delivery_id == delivery_id,
        ))
    if resolved_project_id is None and release_id is not None:
        resolved_project_id = uow.connection.scalar(select(releases.c.project_id).where(
            releases.c.release_id == release_id,
        ))
    if resolved_project_id is None:
        raise ValueError("autopilot_subject_not_found")

    if delivery_id is not None:
        subject_kind = "delivery"
        subject_id = delivery_id
    elif release_id is not None:
        subject_kind = "release"
        subject_id = release_id
    else:
        raise ValueError("autopilot_subject_not_found")

    permission_revision = source_permission_revision(uow, resolved_project_id, source_command_id)
    return enqueue_delivery_advance_in_uow(
        uow,
        client,
        project_id=resolved_project_id,
        delivery_id=delivery_id or subject_id,
        source_command_id=source_command_id,
        permission_revision=permission_revision,
        action=action,
        dedupe_key=dedupe_key,
        subject_kind=subject_kind,
        subject_id=subject_id,
        trigger_kind=trigger_kind,
        related_object_kind=related_object_kind,
        related_object_id=related_object_id,
    )


def admit_delivery(uow: UnitOfWork, job: Mapping[str, Any]) -> RecordedCommandActor | AutopilotOutcome:
    """按交付记录所属项目核对自动推进权限，区分项目级和任务级来源。"""
    actor = lock_autopilot_actor(uow, job)
    if isinstance(actor, AutopilotOutcome):
        return actor
    row = uow.connection.execute(select(
        project_deliveries.c.project_id,
        project_deliveries.c.task_id,
    ).where(project_deliveries.c.delivery_id == job["subject_id"])).one_or_none()
    if row is None or row.project_id != job["project_id"]:
        return AutopilotOutcome("failed", "delivery_not_found")
    bound_task_id = row.task_id if actor.source_scope.resource_kind == "task" else None
    resource = AuthoritativeResource(row.project_id, "delivery", job["subject_id"], task_id=bound_task_id)
    authorize_autopilot(uow, actor, resource, "project.manage")
    return actor


def admit_release(uow: UnitOfWork, job: Mapping[str, Any]) -> RecordedCommandActor | AutopilotOutcome:
    """按发布或交付对象核对权限，避免把项目 ID 误填为任务 ID。"""
    if job.get("subject_kind") == "delivery":
        return admit_delivery(uow, job)
    actor = lock_autopilot_actor(uow, job)
    if isinstance(actor, AutopilotOutcome):
        return actor
    row = uow.connection.execute(select(
        releases.c.project_id,
        releases.c.task_id,
    ).where(releases.c.release_id == job["subject_id"])).one_or_none()
    if row is None or row.project_id != job["project_id"]:
        return AutopilotOutcome("failed", "release_not_found")
    bound_task_id = row.task_id if actor.source_scope.resource_kind == "task" else None
    resource = AuthoritativeResource(row.project_id, "release", job["subject_id"], task_id=bound_task_id)
    authorize_autopilot(uow, actor, resource, "project.manage")
    return actor
