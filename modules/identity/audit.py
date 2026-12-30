"""Append safe authorization facts on the caller's transaction only."""

from typing import Literal
from uuid import uuid4

from sqlalchemy import delete, func, insert, update

from database.uow import UnitOfWork, require_transaction
from modules.identity.actors import (
    Actor, AuthenticatedActor, AuthoritativeResource, AuthorizationDecision,
    RecordedCommandActor, validate_actor,
)
from modules.common.errors import IdentityError
from modules.identity.tables import audit_records, delegations, device_sessions, session_access_tokens
from packages.contracts.identity.auth import Action, AuthorizationEnvelope


def _actor_fields(actor: Actor) -> dict[str, object]:
    validate_actor(actor)
    return {
        "caller_kind": actor.principal.kind,
        "subject_id": actor.principal.subject_id,
        "delegator_id": actor.principal.delegator_id,
        "authentication_source": actor.authentication_source,
        "device_session_id": actor.session_id if isinstance(actor, AuthenticatedActor) else None,
        "delegation_id": actor.delegation_id if isinstance(actor, RecordedCommandActor) else None,
        "source_command_id": actor.command_id if isinstance(actor, RecordedCommandActor) else None,
    }


def record_authorization(uow: UnitOfWork, actor: Actor, decision: AuthorizationDecision) -> None:
    envelope = decision.envelope
    uow.connection.execute(insert(audit_records).values(
        **_actor_fields(actor), decision_id=envelope.decision_id,
        audit_session_id=envelope.audit_session_id,
        project_id=envelope.scope.project_id,
        scope_json=envelope.scope.model_dump(mode="json"),
        target_json=envelope.target.model_dump(mode="json"), action=envelope.action,
        role=envelope.role, role_binding_id=decision.role_binding_id,
        permission_revision=envelope.permission_revision,
        policy_revision=envelope.policy_revision, resource_revision=envelope.resource_revision,
        outcome="allowed", reason_code="authorization_granted",
    ))


def record_restored_authorization(connection, grant: AuthorizationEnvelope, reason: str) -> None:
    """补记原命令的授权依据，不恢复设备会话。调用方仍须重新核对当前权限。"""
    connection.execute(insert(audit_records).values(
        decision_id=grant.decision_id, audit_session_id=grant.audit_session_id,
        authentication_source="maintenance", caller_kind=grant.caller.kind, subject_id=grant.caller.subject_id,
        project_id=grant.scope.project_id, scope_json=grant.scope.model_dump(mode="json"),
        target_json=grant.target.model_dump(mode="json"), action=grant.action, role=grant.role,
        permission_revision=grant.permission_revision, policy_revision=grant.policy_revision,
        resource_revision=grant.resource_revision, outcome="allowed", reason_code=reason,
    ))


def record_denial(
    uow: UnitOfWork, *, error: IdentityError, audit_session_id: str,
    actor: Actor | None = None, resource: AuthoritativeResource | None = None,
    action: Action | Literal["auth.authenticate"] = "auth.authenticate",
) -> str:
    """Call in a fresh outer UoW after rollback; pass only server-resolved context."""
    decision_id = str(uuid4())
    fields = _actor_fields(actor) if actor is not None else {"authentication_source": "anonymous"}
    uow.connection.execute(insert(audit_records).values(
        **fields, decision_id=decision_id, audit_session_id=audit_session_id,
        project_id=resource.project_id if resource is not None else None,
        scope_json=resource.scope.model_dump(mode="json") if resource is not None else None,
        target_json=resource.target_scope.model_dump(mode="json") if resource is not None else None,
        action=action, outcome="denied", reason_code=error.code,
    ))
    return decision_id


def record_maintenance_audit_in_uow(
    connection,
    *,
    recovery_id: str,
    action: str,
    installation_id: str,
    scope: dict,
    subject_id: str,
) -> None:
    """在调用方事务内记录离线恢复与维护操作的审计记录。"""
    require_transaction(connection)
    connection.execute(
        insert(audit_records).values(
            decision_id=uuid4().hex,
            audit_session_id=recovery_id,
            action=action,
            authentication_source="maintenance",
            caller_kind="human",
            subject_id=subject_id,
            scope_json=scope,
            target_json={"installation_id": installation_id},
            outcome="allowed",
            reason_code="maintenance_applied",
        )
    )


def revoke_all_active_sessions_and_delegations_in_uow(connection) -> dict[str, int]:
    """隔离还原库时，在同一事务内吊销全部未撤销的设备会话与委托，并清理短访问令牌。"""
    require_transaction(connection)
    revoked: dict[str, int] = {}
    for table in (device_sessions, delegations):
        revoked[table.name] = connection.execute(
            update(table)
            .where(table.c.revoked_at.is_(None))
            .values(revoked_at=func.now(), revision=table.c.revision + 1)
        ).rowcount
    connection.execute(delete(session_access_tokens))
    return revoked
