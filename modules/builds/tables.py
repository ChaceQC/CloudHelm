"""构建模块的不可变构建运行表定义，支持只读源码版本构建与开发候选构建。"""

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    String,
    Table,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB

from database.metadata import metadata

build_runs = Table(
    "build_runs",
    metadata,
    Column("build_run_id", String(160), primary_key=True),
    Column("operation_id", String(160), nullable=False, unique=True),
    Column(
        "command_id",
        String(160),
        ForeignKey(
            "cloudhelm.commands.command_id",
            name="fk_build_runs_command",
            deferrable=True,
            initially="DEFERRED",
        ),
        nullable=False,
        unique=True,
    ),
    Column(
        "project_id",
        String(160),
        ForeignKey("cloudhelm.projects.project_id", name="fk_build_runs_project"),
        nullable=False,
    ),
    Column("source_kind", String(32), nullable=False),
    Column(
        "repository_id",
        String(160),
        ForeignKey("cloudhelm.repositories.repository_id", name="fk_build_runs_repository"),
        nullable=False,
    ),
    Column(
        "source_revision_id",
        String(160),
        ForeignKey("cloudhelm.source_revisions.source_revision_id", name="fk_build_runs_source_revision"),
        nullable=False,
    ),
    Column("source_commit", String(64), nullable=False),
    Column("source_manifest_digest", String(71), nullable=False),
    Column("variant_digest", String(71), nullable=False),
    Column("task_id", String(160), nullable=True),
    Column("candidate_id", String(160), nullable=True),
    Column("expected_task_version", BigInteger, nullable=True),
    Column("accepted_task_version", BigInteger, nullable=True),
    Column("control_revision", BigInteger, nullable=True),
    Column("input_validity_revision", BigInteger, nullable=True),
    Column(
        "input_set_key",
        String(71),
        ForeignKey("cloudhelm.task_reference_records.reference_key", name="fk_build_runs_input_set"),
        nullable=True,
    ),
    Column("request_json", JSONB, nullable=False),
    Column("command_request_digest", String(71), nullable=False),
    Column("request_digest", String(71), nullable=False),
    Column("fixed_inputs_json", JSONB, nullable=False),
    Column("build_input_digest", String(71), nullable=False),
    Column(
        "authorization_decision_id",
        String(160),
        ForeignKey("cloudhelm.audit_records.decision_id", name="fk_build_runs_authorization"),
        nullable=False,
    ),
    Column("accepted_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    ForeignKeyConstraint(
        ["project_id", "repository_id", "source_revision_id"],
        [
            "cloudhelm.source_revisions.project_id",
            "cloudhelm.source_revisions.repository_id",
            "cloudhelm.source_revisions.source_revision_id",
        ],
        name="fk_build_runs_source_revision_owner",
    ),
    ForeignKeyConstraint(
        ["project_id", "task_id"],
        ["cloudhelm.tasks.project_id", "cloudhelm.tasks.task_id"],
        name="fk_build_runs_task",
    ),
    ForeignKeyConstraint(
        ["task_id", "input_validity_revision"],
        ["cloudhelm.task_inputs.task_id", "cloudhelm.task_inputs.input_validity_revision"],
        name="fk_build_runs_task_input_revision",
    ),
    CheckConstraint(
        "build_run_id = 'build-' || command_id AND operation_id = 'build-operation-' || command_id",
        name="operation_identity",
    ),
    CheckConstraint("source_kind IN ('source_revision', 'candidate')", name="source_kind"),
    CheckConstraint(
        "source_commit ~ '^([0-9a-f]{40}|[0-9a-f]{64})$' "
        "AND source_manifest_digest ~ '^sha256:[0-9a-f]{64}$' "
        "AND variant_digest ~ '^sha256:[0-9a-f]{64}$'",
        name="source_identity",
    ),
    CheckConstraint(
        "(source_kind = 'source_revision' "
        "AND task_id IS NULL AND candidate_id IS NULL "
        "AND expected_task_version IS NULL AND accepted_task_version IS NULL "
        "AND control_revision IS NULL AND input_validity_revision IS NULL "
        "AND input_set_key IS NULL) "
        "OR (source_kind = 'candidate' "
        "AND task_id IS NOT NULL AND candidate_id IS NOT NULL "
        "AND expected_task_version IS NOT NULL AND accepted_task_version IS NOT NULL "
        "AND control_revision IS NOT NULL AND input_validity_revision IS NOT NULL "
        "AND input_set_key IS NOT NULL "
        "AND expected_task_version BETWEEN 1 AND 9007199254740990 "
        "AND accepted_task_version = expected_task_version + 1 "
        "AND control_revision BETWEEN 0 AND 9007199254740991 "
        "AND input_validity_revision BETWEEN 1 AND 9007199254740991)",
        name="source_task_fields",
    ),
    CheckConstraint(
        "command_request_digest ~ '^sha256:[0-9a-f]{64}$' "
        "AND request_digest ~ '^sha256:[0-9a-f]{64}$' "
        "AND build_input_digest ~ '^sha256:[0-9a-f]{64}$'",
        name="digests",
    ),
    CheckConstraint(
        "jsonb_typeof(request_json) = 'object' AND octet_length(request_json::text) <= 65536 "
        "AND (request_json ->> 'source_kind') IS NOT DISTINCT FROM source_kind "
        "AND ((source_kind = 'source_revision' "
        "AND (request_json ->> 'source_revision_id') IS NOT DISTINCT FROM source_revision_id "
        "AND (request_json ->> 'task_id') IS NULL "
        "AND (request_json ->> 'candidate_id') IS NULL "
        "AND (request_json ->> 'expected_version') IS NULL "
        "AND (request_json ->> 'expected_control_revision') IS NULL "
        "AND (request_json ->> 'expected_input_validity_revision') IS NULL) "
        "OR (source_kind = 'candidate' "
        "AND (request_json ->> 'source_revision_id') IS NULL "
        "AND (request_json ->> 'task_id') IS NOT DISTINCT FROM task_id "
        "AND (request_json ->> 'candidate_id') IS NOT DISTINCT FROM candidate_id "
        "AND (request_json ->> 'expected_version') IS NOT DISTINCT FROM expected_task_version::text "
        "AND (request_json ->> 'expected_control_revision') IS NOT DISTINCT FROM control_revision::text "
        "AND (request_json ->> 'expected_input_validity_revision') "
        "IS NOT DISTINCT FROM input_validity_revision::text))",
        name="request_binding",
    ),
    CheckConstraint(
        "jsonb_typeof(fixed_inputs_json) = 'object' "
        "AND octet_length(fixed_inputs_json::text) <= 131072 "
        "AND (fixed_inputs_json ->> 'source_kind') IS NOT DISTINCT FROM source_kind "
        "AND (fixed_inputs_json #>> '{source,source_kind}') IS NOT DISTINCT FROM source_kind "
        "AND (fixed_inputs_json #>> '{source,repository_id}') IS NOT DISTINCT FROM repository_id "
        "AND (fixed_inputs_json #>> '{source,source_revision_id}') IS NOT DISTINCT FROM source_revision_id "
        "AND (fixed_inputs_json #>> '{source,commit_sha}') IS NOT DISTINCT FROM source_commit "
        "AND (fixed_inputs_json #>> '{source,file_manifest_digest}') IS NOT DISTINCT FROM source_manifest_digest "
        "AND (fixed_inputs_json ->> 'variant_digest') IS NOT DISTINCT FROM variant_digest "
        "AND (fixed_inputs_json -> 'definition') IS NOT DISTINCT FROM (request_json -> 'definition') "
        "AND ((source_kind = 'source_revision' "
        "AND ((fixed_inputs_json -> 'task_context') IS NULL "
        "OR (fixed_inputs_json -> 'task_context') = 'null'::jsonb)) "
        "OR (source_kind = 'candidate' "
        "AND (fixed_inputs_json #>> '{task_context,task_id}') IS NOT DISTINCT FROM task_id "
        "AND (fixed_inputs_json #>> '{task_context,candidate,candidate_id}') IS NOT DISTINCT FROM candidate_id "
        "AND (fixed_inputs_json #>> '{task_context,candidate,binding,project_id}') IS NOT DISTINCT FROM project_id "
        "AND (fixed_inputs_json #>> '{task_context,candidate,binding,task_id}') IS NOT DISTINCT FROM task_id "
        "AND (fixed_inputs_json #> '{task_context,source_input_set_ref}') "
        "IS NOT DISTINCT FROM (request_json -> 'input_set_ref')))",
        name="fixed_inputs_binding",
    ),
)

Index(
    "ix_build_runs_project_accepted",
    build_runs.c.project_id,
    build_runs.c.accepted_at.desc(),
)
Index(
    "ix_build_runs_reusable",
    build_runs.c.project_id,
    build_runs.c.source_revision_id,
    build_runs.c.build_input_digest,
)
