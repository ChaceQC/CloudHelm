"""Existing-project commands: current access, original result, version, one commit."""

from uuid import uuid4

from sqlalchemy import insert, select, update
from sqlalchemy.engine import Engine

from database.commands import lock_and_get, save_result
from database.readiness import assert_schema_ready
from database.uow import UnitOfWork
from modules.delivery.deployment_tables import environment_bindings
from modules.identity.actors import Actor, AuthenticatedActor, AuthoritativeResource, validate_actor
from modules.identity.authorization import authorize_current
from modules.identity.errors import IdentityError, ManagementRejection
from modules.identity.grants import (
    MAX_REVISION, binding_target_user, grant_project_role, revoke_project_role,
)
from modules.identity.locking import lock_current_subject
from modules.identity.policy import POLICY_REVISION, ROLE_ACTIONS
from modules.identity.tables import project_policies
from modules.projects.queries import project_automation_from_row, project_view_from_row
from modules.projects.tables import projects
from modules.sync.events import append_event
from packages.contracts.identity.auth import CommandEnvelope, CommandIntent, ResourceScope, request_digest
from packages.contracts.identity.sessions import GrantProjectRoleRequest, RevokeProjectRoleRequest
from packages.contracts.projects.settings import (
    CreateProjectApiRequest,
    ProjectAutomationSettings,
    ProjectChangedEvent,
    ProjectCommandResult,
    ProjectHttpResult,
    ProjectView,
    RenameProjectRequest,
    UpdateProjectAutomationRequest,
)

ProjectRequest = (
    RenameProjectRequest
    | UpdateProjectAutomationRequest
    | GrantProjectRoleRequest
    | RevokeProjectRoleRequest
)
_SCHEMAS = {
    RenameProjectRequest: "project-rename-r1",
    UpdateProjectAutomationRequest: "project-automation-r1",
    GrantProjectRoleRequest: "project-role-grant-r1",
    RevokeProjectRoleRequest: "project-role-revoke-r1",
}
PROJECT_EVENT_SCHEMA = "project-event-r1"


def _automation_columns(settings: ProjectAutomationSettings) -> dict[str, object]:
    return {
        "default_budget_amount": settings.default_budget_amount,
        "default_budget_currency": settings.default_budget_currency,
        "default_collaboration_mode": settings.default_collaboration_mode,
        "max_auto_continue_rounds": settings.max_auto_continue_rounds,
        "max_auto_rework_attempts": settings.max_auto_rework_attempts,
        "incident_investigation_budget_amount": settings.incident_investigation_budget_amount,
        "default_deployment_binding_ids": list(settings.default_deployment_binding_ids),
        "delivery_policy": settings.delivery_policy.model_dump(mode="json"),
        "web_access_enabled": settings.web_access_enabled,
        "web_allowed_domains": list(settings.web_allowed_domains) if settings.web_allowed_domains else None,
        "default_human_test": settings.default_human_test,
        "default_human_test_skip_allowed": settings.default_human_test_skip_allowed,
    }


def _check_deployment_bindings(uow: UnitOfWork, project_id: str, binding_ids: tuple[str, ...]) -> None:
    if not binding_ids:
        return
    found = set(uow.connection.scalars(select(environment_bindings.c.binding_id).where(
        environment_bindings.c.project_id == project_id,
        environment_bindings.c.binding_id.in_(binding_ids),
    )).all())
    if found != set(binding_ids):
        raise ManagementRejection("deployment_binding_not_found")


def _projection(uow: UnitOfWork, project_id: str) -> ProjectView:
    row = uow.connection.execute(select(
        projects,
        project_policies.c.authorization_revision.label("permission_revision"),
        project_policies.c.policy_revision,
    ).join(project_policies, project_policies.c.project_id == projects.c.project_id).where(
        projects.c.project_id == project_id,
    )).mappings().one()
    return project_view_from_row(
        row,
        permission_revision=row["permission_revision"],
        policy_revision=row["policy_revision"],
    )


def _target_and_locks(uow: UnitOfWork, actor: Actor, project_id: str, request: ProjectRequest):
    target_user = None
    target = ResourceScope(project_id=project_id, resource_kind="project", resource_id=project_id)
    if isinstance(request, GrantProjectRoleRequest):
        target_user = request.user_id
        target = ResourceScope(project_id=project_id, resource_kind="user", resource_id=request.user_id)
    elif isinstance(request, RevokeProjectRoleRequest):
        target_user = binding_target_user(uow, project_id, request.binding_id)
        target = ResourceScope(project_id=project_id, resource_kind="role_binding", resource_id=request.binding_id)
    lock_current_subject(uow, actor, additional_user_ids=(target_user,) if target_user else ())
    return AuthoritativeResource(project_id, "project", project_id, target=target)


def _envelope(actor: Actor, resource: AuthoritativeResource, request: ProjectRequest, key: str):
    try:
        intent = CommandIntent(
            request_schema_revision=_SCHEMAS[type(request)], caller=actor.principal,
            scope=resource.scope, target=resource.target_scope, action="project.manage",
            expected_resource_revision=request.expected_project_revision,
        )
        return CommandEnvelope(
            **intent.model_dump(), command_id=uuid4().hex, idempotency_key=key,
            request_digest=request_digest(intent, request),
        )
    except (ValueError, TypeError):
        raise ValueError("project_command_identity_invalid") from None


def _apply(uow: UnitOfWork, project, request: ProjectRequest):
    if project["revision"] != request.expected_project_revision:
        raise ManagementRejection("resource_revision_conflict")
    if project["revision"] >= MAX_REVISION:
        raise ManagementRejection("revision_limit_reached")
    binding = None
    values: dict[str, object] = {}
    if isinstance(request, RenameProjectRequest):
        changed, outcome = project["name"] != request.name, "renamed"
        if changed:
            values["name"] = request.name
    elif isinstance(request, UpdateProjectAutomationRequest):
        _check_deployment_bindings(uow, project["project_id"], request.automation.default_deployment_binding_ids)
        changed = project_automation_from_row(project) != request.automation
        outcome = "automation_updated"
        if changed:
            values.update(_automation_columns(request.automation))
    elif isinstance(request, GrantProjectRoleRequest):
        binding, changed = grant_project_role(uow, project["project_id"], request)
        outcome = "role_granted"
    else:
        binding, changed = revoke_project_role(uow, project["project_id"], request)
        outcome = "role_revoked"
    if changed:
        values["revision"] = project["revision"] + 1
        uow.connection.execute(update(projects).where(
            projects.c.project_id == project["project_id"],
        ).values(**values))
        uow.invalidate_auth_cache(project_id=project["project_id"])
    return outcome if changed else "unchanged", binding


class ProjectApplication:
    def __init__(self, engine: Engine) -> None:
        self.engine = engine

    def create_project(
        self, actor: Actor, request: CreateProjectApiRequest, *, idempotency_key: str
    ) -> ProjectHttpResult:
        if type(request) is not CreateProjectApiRequest:
            raise ValueError("project_request_schema_invalid")
        validate_actor(actor)
        if not isinstance(actor, AuthenticatedActor):
            raise IdentityError("authentication_failed")
        with UnitOfWork(self.engine) as uow:
            lock_current_subject(uow, actor)
            assert_schema_ready(uow.connection)
            scope = ResourceScope(project_id=request.project_id, resource_kind="project", resource_id=request.project_id)
            intent = CommandIntent(
                request_schema_revision="project-create-r1", caller=actor.principal,
                scope=scope, target=scope, action="project.manage", expected_resource_revision=1,
            )
            envelope = CommandEnvelope(
                **intent.model_dump(), command_id=uuid4().hex, idempotency_key=idempotency_key,
                request_digest=request_digest(intent, request),
            )
            existing_cmd = lock_and_get(uow.connection, envelope)
            if existing_cmd is not None:
                return ProjectHttpResult(
                    status_code=existing_cmd.status_code,
                    body=ProjectCommandResult.model_validate(existing_cmd.result),
                )
            existing = uow.connection.execute(select(projects).where(
                projects.c.project_id == request.project_id,
            ).with_for_update()).mappings().one_or_none()
            if existing is not None:
                from modules.collaboration.errors import TaskBoundaryError

                raise TaskBoundaryError("project_already_exists", status_code=409)
            automation = request.automation or ProjectAutomationSettings()
            if automation.default_deployment_binding_ids:
                from modules.collaboration.errors import TaskBoundaryError

                raise TaskBoundaryError("deployment_binding_not_found", status_code=409)
            owner_user_id = actor.principal.subject_id
            uow.connection.execute(insert(projects).values(
                project_id=request.project_id, owner_user_id=owner_user_id, name=request.name, revision=1,
                **_automation_columns(automation),
            ))
            uow.connection.execute(insert(project_policies).values(
                project_id=request.project_id, authorization_revision=1, policy_revision=POLICY_REVISION,
            ))
            resource = AuthoritativeResource(request.project_id, "project", request.project_id)
            authorization = authorize_current(uow, actor, resource, "project.manage")
            authorize_current(uow, actor, resource, "resource.read")
            binding = None
            if request.grant_owner_developer:
                grant_req = GrantProjectRoleRequest(
                    expected_project_revision=1,
                    expected_permission_revision=1,
                    user_id=owner_user_id,
                    role="developer",
                    actions=tuple(sorted(ROLE_ACTIONS["developer"])),
                )
                binding, _ = grant_project_role(uow, request.project_id, grant_req)
                uow.connection.execute(update(projects).where(
                    projects.c.project_id == request.project_id,
                ).values(revision=2))
                uow.invalidate_auth_cache(project_id=request.project_id)
            view = _projection(uow, request.project_id)
            result = ProjectCommandResult(
                command_id=envelope.command_id, project_id=request.project_id,
                outcome="created", code="project_created", project=view, role_binding=binding,
            )
            append_event(
                uow.connection, command_id=envelope.command_id, project_id=request.project_id,
                aggregate_kind="project", aggregate_id=request.project_id,
                aggregate_version=view.revision, event_type="project.created",
                schema_version=PROJECT_EVENT_SCHEMA,
                payload=ProjectChangedEvent(project=view, change="created", role_binding=binding),
            )
            save_result(uow.connection, envelope, result, status_code=201, authorization=authorization.envelope)
            return ProjectHttpResult(status_code=201, body=result)

    def rename(self, actor: Actor, project_id: str, request: RenameProjectRequest, *, idempotency_key: str) -> ProjectHttpResult:
        return self._execute(actor, project_id, request, RenameProjectRequest, idempotency_key)

    def update_automation(
        self, actor: Actor, project_id: str, request: UpdateProjectAutomationRequest, *, idempotency_key: str,
    ) -> ProjectHttpResult:
        return self._execute(actor, project_id, request, UpdateProjectAutomationRequest, idempotency_key)

    def grant_role(self, actor: Actor, project_id: str, request: GrantProjectRoleRequest, *, idempotency_key: str) -> ProjectHttpResult:
        return self._execute(actor, project_id, request, GrantProjectRoleRequest, idempotency_key)

    def revoke_role(self, actor: Actor, project_id: str, request: RevokeProjectRoleRequest, *, idempotency_key: str) -> ProjectHttpResult:
        return self._execute(actor, project_id, request, RevokeProjectRoleRequest, idempotency_key)

    def _execute(self, actor, project_id, request, schema, key) -> ProjectHttpResult:
        if type(request) is not schema:
            raise ValueError("project_request_schema_invalid")
        validate_actor(actor)
        with UnitOfWork(self.engine) as uow:
            resource = _target_and_locks(uow, actor, project_id, request)
            authorization = authorize_current(uow, actor, resource, "project.manage")
            # Keep the separate read decision/audit for the returned projection.
            # T-SIM-07b retains both actions; policy does not imply one from the other.
            authorize_current(uow, actor, resource, "resource.read")
            project = uow.connection.execute(select(projects).where(
                projects.c.project_id == project_id,
            ).with_for_update()).mappings().one()
            envelope = _envelope(actor, resource, request, key)
            existing = lock_and_get(uow.connection, envelope)
            if existing is not None:
                return ProjectHttpResult(status_code=existing.status_code, body=ProjectCommandResult.model_validate(existing.result))
            result, status = self._apply_and_record(uow, envelope, project, request)
            save_result(uow.connection, envelope, result, status_code=status, authorization=authorization.envelope)
            return ProjectHttpResult(status_code=status, body=result)

    def _apply_and_record(self, uow, envelope, project, request):
        binding, status = None, 200
        try:
            outcome, binding = _apply(uow, project, request)
            code = f"project_{outcome}"
        except ManagementRejection as error:
            outcome, code, status = "rejected", error.code, 409
        view = _projection(uow, project["project_id"])
        result = ProjectCommandResult(
            command_id=envelope.command_id, project_id=project["project_id"],
            outcome=outcome, code=code, project=view, role_binding=binding,
        )
        if outcome not in {"unchanged", "rejected"}:
            append_event(
                uow.connection, command_id=envelope.command_id, project_id=project["project_id"],
                aggregate_kind="project", aggregate_id=project["project_id"],
                aggregate_version=view.revision, event_type=f"project.{outcome}",
                schema_version=PROJECT_EVENT_SCHEMA,
                payload=ProjectChangedEvent(project=view, change=outcome, role_binding=binding),
            )
        return result, status
