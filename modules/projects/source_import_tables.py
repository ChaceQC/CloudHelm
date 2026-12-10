"""Immutable source import intents; acceptance is separate from physical publication."""

from sqlalchemy import BigInteger, CheckConstraint, Column, DateTime, ForeignKey, Index, String, Table, func
from sqlalchemy.dialects.postgresql import JSONB

from database.metadata import metadata


project_source_imports = Table(
    "project_source_imports", metadata,
    Column("operation_id", String(160), primary_key=True),
    Column("project_id", String(160), ForeignKey("cloudhelm.projects.project_id", name="fk_source_import_project"),
           nullable=False),
    Column("source_id", String(160), nullable=False, unique=True),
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
    Column("failure_code", String(80)),
    Column("failed_at", DateTime(timezone=True)),
    CheckConstraint("(failure_code IS NULL AND failed_at IS NULL) OR "
                    "(failure_code IS NOT DISTINCT FROM 'git_import_fetch_failed' AND failed_at IS NOT NULL "
                    "AND (spec_json ->> 'kind') IS NOT DISTINCT FROM 'git_url')", name="confirmed_failure"),
    CheckConstraint("expected_project_revision BETWEEN 1 AND 9007199254740990 "
                    "AND accepted_project_revision = expected_project_revision + 1", name="project_revision"),
    CheckConstraint("operation_id = 'source-import-' || command_id AND source_id = 'source-' || command_id",
                    name="operation_identity"),
    CheckConstraint("command_request_digest ~ '^sha256:[0-9a-f]{64}$' "
                    "AND request_digest ~ '^sha256:[0-9a-f]{64}$'", name="request_digests"),
    CheckConstraint("jsonb_typeof(request_json) = 'object' AND octet_length(request_json::text) <= 4096 "
                    "AND (request_json ->> 'expected_project_revision') IS NOT DISTINCT FROM expected_project_revision::text "
                    "AND CASE WHEN spec_json ->> 'kind' = 'git_url' THEN "
                    "jsonb_typeof(request_json -> 'repository_url') IS NOT DISTINCT FROM 'string' "
                    "AND jsonb_typeof(request_json -> 'git_ref') IS NOT DISTINCT FROM 'string' "
                    "AND NOT (request_json ? 'reference_revision') "
                    "ELSE (request_json ->> 'reference_revision') IS NOT DISTINCT FROM 'p0-reference-input-set-r1' END",
                    name="request_binding"),
    CheckConstraint("jsonb_typeof(spec_json) = 'object' AND octet_length(spec_json::text) <= 16384 "
                    "AND (spec_json #>> '{source,project_id}') IS NOT DISTINCT FROM project_id "
                    "AND (spec_json #>> '{source,source_id}') IS NOT DISTINCT FROM source_id "
                    "AND (spec_json #>> '{source,source_revision}') IS NOT DISTINCT FROM '1' "
                    "AND CASE WHEN spec_json ->> 'kind' = 'git_url' THEN "
                    "(spec_json -> 'repository_url') IS NOT DISTINCT FROM (request_json -> 'repository_url') "
                    "AND (spec_json -> 'git_ref') IS NOT DISTINCT FROM (request_json -> 'git_ref') "
                    "AND NOT (spec_json ? 'reference_revision') "
                    "ELSE NOT (spec_json ? 'kind') "
                    "AND (spec_json ->> 'reference_revision') IS NOT DISTINCT FROM 'p0-reference-input-set-r1' END",
                    name="spec_binding"),
)

Index("uq_project_source_imports_nonfailed_project", project_source_imports.c.project_id,
      unique=True, postgresql_where=project_source_imports.c.failure_code.is_(None))
