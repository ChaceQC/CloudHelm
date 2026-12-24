"""Source import/fetch intents and hosted encrypted Git credentials (metadata/payload split)."""

from sqlalchemy import (
    BigInteger, CheckConstraint, Column, DateTime, ForeignKey, Index, LargeBinary, String, Table, and_, func,
)
from sqlalchemy.dialects.postgresql import JSONB

from database.metadata import metadata


project_git_credentials = Table(
    "project_git_credentials", metadata,
    Column("credential_id", String(160), primary_key=True),
    Column("project_id", String(160), ForeignKey("cloudhelm.projects.project_id", name="fk_git_credentials_project"),
           nullable=False),
    Column("kind", String(32), nullable=False),
    Column("label", String(120), nullable=False),
    Column("key_hint", String(80), nullable=False),
    Column("status", String(16), nullable=False, server_default="active"),
    Column("created_by", String(160), ForeignKey("cloudhelm.users.user_id", name="fk_git_credentials_created_by"),
           nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Column("revoked_at", DateTime(timezone=True)),
    CheckConstraint("kind IN ('https_basic', 'ssh_key')", name="kind"),
    CheckConstraint("status IN ('active', 'revoked')", name="status"),
    CheckConstraint(
        "(status = 'active' AND revoked_at IS NULL) OR (status = 'revoked' AND revoked_at IS NOT NULL)",
        name="revocation_state",
    ),
)
Index(
    "ix_project_git_credentials_project_created",
    project_git_credentials.c.project_id,
    project_git_credentials.c.created_at.desc(),
)


project_git_credential_payloads = Table(
    "project_git_credential_payloads", metadata,
    Column(
        "credential_id",
        String(160),
        ForeignKey("cloudhelm.project_git_credentials.credential_id", name="fk_git_credential_payload_credential"),
        primary_key=True,
    ),
    Column("ciphertext", LargeBinary, nullable=False),
    CheckConstraint("octet_length(ciphertext) BETWEEN 54 AND 65589", name="ciphertext_bounded"),
)


project_source_imports = Table(
    "project_source_imports", metadata,
    Column("operation_id", String(160), primary_key=True),
    Column("project_id", String(160), ForeignKey("cloudhelm.projects.project_id", name="fk_source_import_project"),
           nullable=False),
    Column("source_id", String(160), nullable=False),
    Column("command_id", String(160), ForeignKey(
        "cloudhelm.commands.command_id", name="fk_source_import_command", deferrable=True, initially="DEFERRED",
    ), nullable=False, unique=True),
    Column("authorization_decision_id", String(160), ForeignKey(
        "cloudhelm.audit_records.decision_id", name="fk_source_import_authorization",
    ), nullable=False),
    Column("expected_project_revision", BigInteger, nullable=False),
    Column("accepted_project_revision", BigInteger, nullable=False),
    Column("request_json", JSONB, nullable=False),
    Column("command_request_digest", String(71), nullable=False),
    Column("spec_json", JSONB, nullable=False),
    Column("request_digest", String(71), nullable=False),
    Column("accepted_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Column("registered_at", DateTime(timezone=True)),
    Column("failure_code", String(80)),
    Column("failed_at", DateTime(timezone=True)),
    CheckConstraint(
        "(failure_code IS NULL AND failed_at IS NULL) OR "
        "(failure_code IS NOT DISTINCT FROM 'git_import_fetch_failed' AND failed_at IS NOT NULL "
        "AND registered_at IS NULL AND (spec_json ->> 'kind') IN ('git_url', 'git_fetch'))",
        name="confirmed_failure",
    ),
    CheckConstraint(
        "expected_project_revision BETWEEN 1 AND 9007199254740990 "
        "AND accepted_project_revision = expected_project_revision + 1",
        name="project_revision",
    ),
    CheckConstraint(
        "operation_id = 'source-import-' || command_id AND ("
        "((spec_json ->> 'kind') IN ('git_url', 'empty_repo') AND source_id = 'source-' || command_id) OR "
        "((spec_json ->> 'kind') = 'git_fetch' AND source_id <> ''))",
        name="operation_identity",
    ),
    CheckConstraint(
        "command_request_digest ~ '^sha256:[0-9a-f]{64}$' "
        "AND request_digest ~ '^sha256:[0-9a-f]{64}$'",
        name="request_digests",
    ),
    CheckConstraint(
        "jsonb_typeof(request_json) = 'object' AND octet_length(request_json::text) <= 4096 "
        "AND (request_json ->> 'expected_project_revision') IS NOT DISTINCT FROM expected_project_revision::text",
        name="request_binding",
    ),
    CheckConstraint(
        "jsonb_typeof(spec_json) = 'object' AND octet_length(spec_json::text) <= 16384 "
        "AND (spec_json ->> 'kind') IN ('git_url', 'empty_repo', 'git_fetch') "
        "AND (spec_json #>> '{source,project_id}') IS NOT DISTINCT FROM project_id "
        "AND (spec_json #>> '{source,source_id}') IS NOT DISTINCT FROM source_id "
        "AND (((spec_json ->> 'kind') = 'empty_repo' "
        "AND (spec_json -> 'repository_url') IS NOT DISTINCT FROM 'null'::jsonb) "
        "OR ((spec_json ->> 'kind') IN ('git_url', 'git_fetch') "
        "AND jsonb_typeof(spec_json -> 'repository_url') = 'string' "
        "AND jsonb_typeof(spec_json -> 'git_ref') = 'string'))",
        name="spec_binding",
    ),
)

Index(
    "uq_project_source_imports_inflight_project",
    project_source_imports.c.project_id,
    unique=True,
    postgresql_where=and_(
        project_source_imports.c.failure_code.is_(None),
        project_source_imports.c.registered_at.is_(None),
    ),
)
Index(
    "ix_project_source_imports_project_accepted",
    project_source_imports.c.project_id,
    project_source_imports.c.accepted_at.desc(),
    project_source_imports.c.operation_id.desc(),
)
