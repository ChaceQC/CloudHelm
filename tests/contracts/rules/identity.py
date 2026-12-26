"""Canonical request identity and current authorization gates."""

from datetime import datetime, timezone

from pydantic import Field, JsonValue, ValidationError

from packages.contracts.common.primitives import Contract
from packages.contracts.common.references import EngineeringRef
from packages.contracts.deployments.preauthorization import EnvironmentScope
from packages.contracts.execution.resources import ResourceVector
from packages.contracts.identity.auth import (
    AuthorizationEnvelope,
    CommandEnvelope,
    CommandIntent,
    IdempotencyRecord,
    Principal,
    ResourceScope,
    canonical_json,
    check_command,
    parse_request,
    request_digest,
)


class PublicRequest(Contract):
    options: dict[str, JsonValue] = Field(default_factory=dict)


def _reject(action, reason: str | None = None) -> None:
    try:
        action()
    except (ValueError, ValidationError) as error:
        if reason is not None and reason not in str(error):
            raise AssertionError(f"unexpected rejection: {reason}") from error
        return
    raise AssertionError(f"missing rejection: {reason or 'invalid request'}")


def run_checks() -> dict[str, bool]:
    person = Principal(kind="human", subject_id="person")
    scope = ResourceScope(project_id="project", resource_kind="task", resource_id="task")
    intent = CommandIntent(
        request_schema_revision="public-r1", caller=person, scope=scope, target=scope,
        action="task.command", expected_resource_revision=3,
    )
    first = parse_request('{"options":{"b":2,"a":1}}', PublicRequest)
    reordered = parse_request('{"options":{"a":1,"b":2}}', PublicRequest)
    changed = parse_request('{"options":{"a":1,"b":3}}', PublicRequest)
    digest = request_digest(intent, first)
    assert request_digest(intent, reordered) == digest
    assert request_digest(intent, changed) != digest
    assert canonical_json('{"value":-0.0}') == b'{"value":0}'
    _reject(lambda: canonical_json('{"x":1,"x":2}'))

    secret = EngineeringRef(kind="secret_version", object_id="secret-ref", revision="r1",
                            authority="secret-store")
    _reject(lambda: EngineeringRef.model_validate({**secret.model_dump(), "value": "synthetic-secret"}))

    command = CommandEnvelope(**intent.model_dump(), command_id="command", idempotency_key="key",
                              request_digest=digest)
    authorization = AuthorizationEnvelope(
        caller=person, role="developer", scope=scope, target=scope, action="task.command",
        permission_revision=1, policy_revision=1, resource_revision=3,
        audit_session_id="audit", decision_id="decision", allowed=True,
    )
    prior = IdempotencyRecord(
        caller=person, scope=scope, idempotency_key="key", command_id="command",
        request_digest=digest, operation_id="operation", result_ref="result",
    )
    assert check_command(command, authorization) == "new"
    assert check_command(command, authorization, prior) == "replay"
    denied = authorization.model_copy(update={"allowed": False})
    _reject(lambda: check_command(command, denied, prior), "permission_denied")

    env_scope = ResourceScope(project_id="project", resource_kind="environment", resource_id="env-1")
    agent = Principal(kind="agent", subject_id="agent-1", delegator_id="person")
    for action in ("maintenance.request", "maintenance.approve"):
        for allowed_role in ("project_owner", "deployment_approver"):
            maint_intent = CommandIntent(
                request_schema_revision="public-r1", caller=person, scope=env_scope, target=env_scope,
                action=action, expected_resource_revision=1,
            )
            maint_cmd = CommandEnvelope(
                **maint_intent.model_dump(), command_id=f"cmd-{allowed_role}-{action}",
                idempotency_key=f"key-{allowed_role}-{action}", request_digest=request_digest(maint_intent, first),
            )
            maint_auth = AuthorizationEnvelope(
                caller=person, role=allowed_role, scope=env_scope, target=env_scope, action=action,
                permission_revision=1, policy_revision=1, resource_revision=1,
                audit_session_id="audit", decision_id="decision", allowed=True,
            )
            assert check_command(maint_cmd, maint_auth) == "new"

        dev_intent = CommandIntent(
            request_schema_revision="public-r1", caller=person, scope=env_scope, target=env_scope,
            action=action, expected_resource_revision=1,
        )
        dev_cmd = CommandEnvelope(
            **dev_intent.model_dump(), command_id=f"cmd-dev-{action}",
            idempotency_key=f"key-dev-{action}", request_digest=request_digest(dev_intent, first),
        )
        dev_auth = AuthorizationEnvelope(
            caller=person, role="developer", scope=env_scope, target=env_scope, action=action,
            permission_revision=1, policy_revision=1, resource_revision=1,
            audit_session_id="audit", decision_id="decision", allowed=True,
        )
        _reject(lambda: check_command(dev_cmd, dev_auth), "role_action_denied")

        agent_intent = CommandIntent(
            request_schema_revision="public-r1", caller=agent, scope=env_scope, target=env_scope,
            action=action, expected_resource_revision=1,
        )
        agent_cmd = CommandEnvelope(
            **agent_intent.model_dump(), command_id=f"cmd-agent-{action}",
            idempotency_key=f"key-agent-{action}", request_digest=request_digest(agent_intent, first),
        )
        agent_auth = AuthorizationEnvelope(
            caller=agent, role="agent", scope=env_scope, target=env_scope, action=action,
            permission_revision=1, policy_revision=1, resource_revision=1,
            audit_session_id="audit", decision_id="decision", allowed=True, delegation_current=True,
        )
        _reject(lambda: check_command(agent_cmd, agent_auth), "role_action_denied")

    limits = ResourceVector(memory_mib=512, cpu_millicores=500, disk_bytes=1024 * 1024, pids=64)
    expires = datetime(2027, 1, 1, tzinfo=timezone.utc)
    backup_scope = EnvironmentScope(
        source_id="repo-1", target_branch="main", actions=("deploy", "rollback", "restart", "backup"),
        resources=limits, migration="none", expires_at=expires,
    )
    assert "backup" in backup_scope.actions
    _reject(
        lambda: EnvironmentScope(
            source_id="repo-1", target_branch="main", actions=("restore",),
            resources=limits, migration="none", expires_at=expires,
        ),
        "literal_error",
    )
    return {
        "canonical_digest_and_secret_reference": True,
        "authorization_precedes_replay": True,
        "maintenance_role_and_preauthorization_boundaries": True,
    }
