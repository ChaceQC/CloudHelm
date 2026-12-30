"""Identity-owned tables on the single Hub metadata and transaction."""

from sqlalchemy import (
    BigInteger, CheckConstraint, Column, DateTime, ForeignKey, Index, Integer, LargeBinary, String,
    Table, UniqueConstraint, func,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB

from database.metadata import metadata


users = Table(
    "users", metadata,
    Column("user_id", String(160), primary_key=True),
    Column("display_name", String(160), nullable=False),
    Column("status", String(16), nullable=False, server_default="active"),
    Column("revision", BigInteger, nullable=False, server_default="1"),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    CheckConstraint("status IN ('active', 'disabled')", name="user_status"),
    CheckConstraint("revision BETWEEN 1 AND 9007199254740991", name="user_revision_positive"),
    CheckConstraint("length(display_name) BETWEEN 1 AND 160", name="user_display_name_length"),
)

device_sessions = Table(
    "device_sessions", metadata,
    Column("session_id", String(160), primary_key=True),
    Column("user_id", String(160), ForeignKey("cloudhelm.users.user_id"), nullable=False),
    Column("refresh_token_digest", LargeBinary(32), nullable=False, unique=True),
    Column("previous_refresh_token_digest", LargeBinary(32), unique=True),
    Column("issued_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Column("expires_at", DateTime(timezone=True), nullable=False),
    Column("last_refreshed_at", DateTime(timezone=True)),
    Column("revoked_at", DateTime(timezone=True)),
    Column("revision", BigInteger, nullable=False, server_default="1"),
    CheckConstraint("octet_length(refresh_token_digest) = 32", name="refresh_digest_length"),
    CheckConstraint(
        "previous_refresh_token_digest IS NULL OR octet_length(previous_refresh_token_digest) = 32",
        name="previous_refresh_digest_length",
    ),
    CheckConstraint("expires_at > issued_at", name="session_valid_interval"),
    CheckConstraint("revision BETWEEN 1 AND 9007199254740991", name="session_revision_positive"),
)

session_access_tokens = Table(
    "session_access_tokens", metadata,
    Column("access_token_id", String(160), primary_key=True),
    Column("session_id", String(160), ForeignKey("cloudhelm.device_sessions.session_id"), nullable=False),
    Column("token_digest", LargeBinary(32), nullable=False, unique=True),
    Column("issued_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Column("expires_at", DateTime(timezone=True), nullable=False),
    CheckConstraint("octet_length(token_digest) = 32", name="access_digest_length"),
    CheckConstraint("expires_at > issued_at", name="access_valid_interval"),
)
Index(
    "ix_session_access_tokens_session_expires",
    session_access_tokens.c.session_id,
    session_access_tokens.c.expires_at.desc(),
)

user_credentials = Table(
    "user_credentials", metadata,
    Column("user_id", String(160), ForeignKey("cloudhelm.users.user_id"), primary_key=True),
    Column("username", String(160), nullable=False, unique=True),
    Column("password_hash", String(512), nullable=False),
    Column("failed_attempts", Integer, nullable=False, server_default="0"),
    Column("locked_until", DateTime(timezone=True)),
    Column("password_updated_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    CheckConstraint("length(username) BETWEEN 1 AND 160", name="username_length"),
    CheckConstraint("length(password_hash) BETWEEN 1 AND 512", name="password_hash_nonempty"),
    CheckConstraint("failed_attempts >= 0", name="failed_attempts_nonnegative"),
)

login_pairing_codes = Table(
    "login_pairing_codes", metadata,
    Column("pairing_id", String(160), primary_key=True),
    Column("user_id", String(160), ForeignKey("cloudhelm.users.user_id"), nullable=False),
    Column("code_digest", LargeBinary(32), nullable=False, unique=True),
    Column("lifetime_seconds", Integer, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Column("expires_at", DateTime(timezone=True), nullable=False),
    Column("consumed_at", DateTime(timezone=True)),
    Column("consumed_session_id", String(160), ForeignKey("cloudhelm.device_sessions.session_id")),
    CheckConstraint("octet_length(code_digest) = 32", name="digest_length"),
    CheckConstraint("lifetime_seconds BETWEEN 60 AND 2592000", name="lifetime_range"),
    CheckConstraint("expires_at > created_at", name="valid_interval"),
    CheckConstraint(
        "(consumed_at IS NULL AND consumed_session_id IS NULL) "
        "OR (consumed_at IS NOT NULL AND consumed_session_id IS NOT NULL)",
        name="consumed_pair",
    ),
)
Index(
    "ix_login_pairing_codes_user_expires",
    login_pairing_codes.c.user_id,
    login_pairing_codes.c.expires_at.desc(),
)

project_policies = Table(
    "project_policies", metadata,
    Column("project_id", String(160), ForeignKey("cloudhelm.projects.project_id"), primary_key=True),
    Column("policy_revision", BigInteger, nullable=False, server_default="1"),
    Column("authorization_revision", BigInteger, nullable=False, server_default="1"),
    CheckConstraint("policy_revision BETWEEN 1 AND 9007199254740991", name="policy_revision_positive"),
    CheckConstraint(
        "authorization_revision BETWEEN 1 AND 9007199254740991",
        name="authorization_revision_positive",
    ),
)

role_bindings = Table(
    "role_bindings", metadata,
    Column("binding_id", String(160), primary_key=True),
    Column("project_id", String(160), ForeignKey("cloudhelm.projects.project_id"), nullable=False),
    Column("user_id", String(160), ForeignKey("cloudhelm.users.user_id"), nullable=False),
    Column("role", String(32), nullable=False),
    Column("actions", ARRAY(String(48)), nullable=False),
    Column("revision", BigInteger, nullable=False, server_default="1"),
    Column("revoked_at", DateTime(timezone=True)),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    CheckConstraint("role IN ('developer', 'reviewer', 'tester', 'deployment_approver')", name="binding_supported_role"),
    CheckConstraint("cardinality(actions) BETWEEN 1 AND 20", name="binding_action_count"),
    CheckConstraint("array_position(actions, NULL) IS NULL", name="binding_actions_not_null"),
    CheckConstraint("revision BETWEEN 1 AND 9007199254740991", name="binding_revision_positive"),
    UniqueConstraint("project_id", "user_id", "role", name="uq_role_binding_subject_role"),
)

delegations = Table(
    "delegations", metadata,
    Column("delegation_id", String(160), primary_key=True),
    Column("agent_subject_id", String(160), nullable=False),
    Column("delegator_user_id", String(160), ForeignKey("cloudhelm.users.user_id"), nullable=False),
    Column("project_id", String(160), ForeignKey("cloudhelm.projects.project_id"), nullable=False),
    Column("task_id", String(160), ForeignKey("cloudhelm.tasks.task_id"), nullable=False),
    Column("actions", ARRAY(String(48)), nullable=False),
    Column("issued_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Column("expires_at", DateTime(timezone=True), nullable=False),
    Column("revoked_at", DateTime(timezone=True)),
    Column("revision", BigInteger, nullable=False, server_default="1"),
    CheckConstraint("expires_at > issued_at", name="delegation_valid_interval"),
    CheckConstraint("cardinality(actions) BETWEEN 1 AND 20", name="delegation_action_count"),
    CheckConstraint("array_position(actions, NULL) IS NULL", name="delegation_actions_not_null"),
    CheckConstraint("revision BETWEEN 1 AND 9007199254740991", name="delegation_revision_positive"),
)

audit_records = Table(
    "audit_records", metadata,
    Column("decision_id", String(160), primary_key=True),
    Column("audit_session_id", String(160), nullable=False),
    Column("authentication_source", String(32), nullable=False),
    Column("caller_kind", String(16)),
    Column("subject_id", String(160)),
    Column("delegator_id", String(160)),
    Column("device_session_id", String(160), ForeignKey("cloudhelm.device_sessions.session_id")),
    Column("delegation_id", String(160), ForeignKey("cloudhelm.delegations.delegation_id")),
    Column("source_command_id", String(160)),
    Column("project_id", String(160), ForeignKey("cloudhelm.projects.project_id")),
    Column("scope_json", JSONB),
    Column("target_json", JSONB),
    Column("action", String(48), nullable=False),
    Column("role", String(32)),
    Column("role_binding_id", String(160), ForeignKey("cloudhelm.role_bindings.binding_id")),
    Column("permission_revision", BigInteger),
    Column("policy_revision", BigInteger),
    Column("resource_revision", BigInteger),
    Column("outcome", String(16), nullable=False),
    Column("reason_code", String(64), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    CheckConstraint("outcome IN ('allowed', 'denied')", name="audit_outcome"),
    CheckConstraint(
        "authentication_source IN ('device_session', 'recorded_command', 'maintenance', 'anonymous')",
        name="audit_authentication_source",
    ),
    CheckConstraint(
        "caller_kind IS NULL OR caller_kind IN ('human', 'agent')", name="audit_caller_kind",
    ),
    CheckConstraint(
        "outcome <> 'allowed' OR (subject_id IS NOT NULL "
        "AND scope_json IS NOT NULL AND target_json IS NOT NULL "
        "AND (authentication_source = 'maintenance' "
        "OR (authentication_source = 'device_session' AND device_session_id IS NOT NULL AND action LIKE 'auth.%') "
        "OR (project_id IS NOT NULL "
        "AND permission_revision IS NOT NULL AND policy_revision IS NOT NULL)))",
        name="audit_allowed_identity_bound",
    ),
)
