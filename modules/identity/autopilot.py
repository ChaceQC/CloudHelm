"""自动执行时核对来源命令、项目权限版本和当前操作人。"""

from collections.abc import Mapping
from typing import Any

from sqlalchemy import select

from database.commands import get_by_id
from database.uow import UnitOfWork
from modules.identity.actors import AuthoritativeResource, RecordedCommandActor, actor_for_command
from modules.identity.authorization import authorize_current
from modules.identity.errors import IdentityError
from modules.identity.locking import lock_current_subject, lock_project_policy
from modules.identity.tables import project_policies
from modules.workflow.autopilot import AutopilotOutcome
from packages.contracts.p0.identity_contracts import Action


def source_permission_revision(
    uow: UnitOfWork, project_id: str, command_id: str, *, task_id: str | None = None,
) -> int:
    command = get_by_id(uow.connection, command_id)
    if command is None or not 200 <= command.status_code < 300:
        raise ValueError("autopilot_source_command_not_found")
    scope = command.envelope.scope
    if scope.project_id != project_id or (
        task_id is not None and scope.resource_kind == "task" and scope.resource_id != task_id
    ):
        raise ValueError("autopilot_source_scope_mismatch")
    revision = uow.connection.scalar(select(project_policies.c.authorization_revision).where(
        project_policies.c.project_id == project_id,
    ))
    if revision is None:
        raise ValueError("autopilot_project_policy_missing")
    return revision


def lock_autopilot_actor(
    uow: UnitOfWork, job: Mapping[str, Any],
) -> RecordedCommandActor | AutopilotOutcome:
    actor = actor_for_command(uow, job["source_command_id"])
    lock_current_subject(uow, actor)
    policy = lock_project_policy(uow, job["project_id"])
    if policy["authorization_revision"] != job["expected_permission_revision"]:
        return AutopilotOutcome("waiting_user", "permission_revision_changed")
    return actor


def authorize_autopilot(
    uow: UnitOfWork, actor: RecordedCommandActor, resource: AuthoritativeResource, action: Action,
) -> None:
    if actor.source_scope.resource_kind == "project":
        resource = AuthoritativeResource(resource.project_id, "project", resource.project_id)
    elif actor.source_scope.resource_kind != "task":
        raise IdentityError("authorization_binding_mismatch")
    authorize_current(uow, actor, resource, action)
    authorize_current(uow, actor, resource, "resource.read")
