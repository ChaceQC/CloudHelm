"""Bounded project projections with current, transaction-scoped authorization."""

from collections.abc import Mapping
from typing import Any

from sqlalchemy import exists, or_, select

from database.uow import UnitOfWork
from modules.identity.actors import Actor, AuthenticatedActor, AuthoritativeResource
from modules.identity.authorization import authorize_current
from modules.identity.errors import IdentityError
from modules.identity.locking import lock_current_subject
from modules.identity.tables import role_bindings
from modules.projects.tables import projects
from packages.contracts.p1.identity_contracts import ProjectPage, ProjectView
from packages.contracts.p1.projects import ProjectAutomationSettings, ProjectAutomationSettingsView


def project_automation_from_row(row: Mapping[str, Any]) -> ProjectAutomationSettings:
    return ProjectAutomationSettings(
        default_budget_amount=row["default_budget_amount"],
        default_budget_currency=row["default_budget_currency"],
        default_collaboration_mode=row["default_collaboration_mode"],
        max_auto_continue_rounds=row["max_auto_continue_rounds"],
        max_auto_rework_attempts=row["max_auto_rework_attempts"],
        incident_investigation_budget_amount=row["incident_investigation_budget_amount"],
        default_deployment_binding_ids=tuple(row["default_deployment_binding_ids"] or ()),
        delivery_policy=row["delivery_policy"],
        web_access_enabled=bool(row.get("web_access_enabled", False)),
        web_allowed_domains=tuple(row.get("web_allowed_domains") or ()),
        default_human_test=row.get("default_human_test") or "disabled",
        default_human_test_skip_allowed=bool(row.get("default_human_test_skip_allowed", False)),
    )


def project_view_from_row(
    row: Mapping[str, Any], *, permission_revision: int, policy_revision: int,
) -> ProjectView:
    return ProjectView(
        project_id=row["project_id"], name=row["name"], owner_user_id=row["owner_user_id"],
        revision=row["revision"], permission_revision=permission_revision,
        policy_revision=policy_revision, automation=project_automation_from_row(row),
    )


def get_project(uow: UnitOfWork, actor: Actor, project_id: str) -> ProjectView:
    decision = authorize_current(
        uow, actor, AuthoritativeResource(project_id, "project", project_id), "resource.read",
    )
    row = uow.connection.execute(select(projects).where(
        projects.c.project_id == project_id,
    )).mappings().one()
    return project_view_from_row(
        row,
        permission_revision=decision.envelope.permission_revision,
        policy_revision=decision.envelope.policy_revision,
    )


def get_project_automation(
    uow: UnitOfWork, actor: Actor, project_id: str,
) -> ProjectAutomationSettingsView:
    view = get_project(uow, actor, project_id)
    return ProjectAutomationSettingsView(
        project_id=view.project_id,
        project_revision=view.revision,
        automation=view.automation,
    )


def list_projects(
    uow: UnitOfWork, actor: AuthenticatedActor, *, after: str | None = None, limit: int = 50,
) -> ProjectPage:
    if type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError("project_page_limit_invalid")
    if after is not None and (not isinstance(after, str) or not 1 <= len(after) <= 160):
        raise ValueError("project_page_cursor_invalid")
    if not isinstance(actor, AuthenticatedActor):
        raise IdentityError("permission_denied")
    user_id = lock_current_subject(uow, actor)
    readable_binding = exists(select(role_bindings.c.binding_id).where(
        role_bindings.c.project_id == projects.c.project_id,
        role_bindings.c.user_id == user_id, role_bindings.c.revoked_at.is_(None),
        role_bindings.c.actions.any("resource.read"),
    ))
    query = select(projects.c.project_id).where(or_(
        projects.c.owner_user_id == user_id, readable_binding,
    )).order_by(projects.c.project_id).limit(limit + 1)
    if after is not None:
        query = query.where(projects.c.project_id > after)
    identifiers = uow.connection.execute(query).scalars().all()
    items = tuple(get_project(uow, actor, identifier) for identifier in identifiers[:limit])
    return ProjectPage(
        items=items, next_cursor=items[-1].project_id if len(identifiers) > limit else None,
    )
