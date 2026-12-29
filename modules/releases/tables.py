"""发布模块归属表：直接提交独立验收、发布验证记录与不可变 Release 清单。"""

from sqlalchemy import (
    CheckConstraint, Column, DateTime, ForeignKey, Index, String, Table, Text, UniqueConstraint, func, text,
)
from sqlalchemy.dialects.postgresql import JSONB

from database.metadata import metadata

source_acceptances = Table(
    "source_acceptances", metadata,
    Column("acceptance_id", String(160), primary_key=True),
    Column("project_id", String(160), ForeignKey("cloudhelm.projects.project_id"), nullable=False),
    Column("source_revision_id", String(160), ForeignKey("cloudhelm.source_revisions.source_revision_id"), nullable=False),
    Column("build_operation_id", String(160), ForeignKey("cloudhelm.build_runs.operation_id"), nullable=False),
    Column("command_id", String(160), ForeignKey(
        "cloudhelm.commands.command_id", deferrable=True, initially="DEFERRED",
    ), nullable=False, unique=True),
    Column("status", String(16), nullable=False),
    Column("required_checks_json", JSONB, nullable=False),
    Column("test_environment_json", JSONB, nullable=False),
    Column("result_json", JSONB, nullable=False),
    Column("digest", String(71), nullable=False),
    Column("authorization_decision_id", String(160), ForeignKey("cloudhelm.audit_records.decision_id"), nullable=False),
    Column("revoked_at", DateTime(timezone=True)),
    Column("revoked_reason", String(160)),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    CheckConstraint("status IN ('passed', 'failed', 'revoked')", name="source_acceptance_status"),
    CheckConstraint("digest ~ '^sha256:[0-9a-f]{64}$'", name="source_acceptance_digest"),
    CheckConstraint(
        "jsonb_typeof(result_json) = 'object' AND octet_length(result_json::text) <= 131072",
        name="source_acceptance_bounded",
    ),
)
Index(
    "ix_source_acceptances_project_build",
    source_acceptances.c.project_id,
    source_acceptances.c.build_operation_id,
    source_acceptances.c.created_at.desc(),
)

release_validations = Table(
    "release_validations", metadata,
    Column("operation_id", String(160), primary_key=True),
    Column("command_id", String(160), ForeignKey(
        "cloudhelm.commands.command_id", deferrable=True, initially="DEFERRED",
    ), nullable=False, unique=True),
    Column("project_id", String(160), ForeignKey("cloudhelm.projects.project_id"), nullable=False),
    Column("source_kind", String(32), nullable=False),
    Column("source_revision_id", String(160), ForeignKey("cloudhelm.source_revisions.source_revision_id"), nullable=False),
    Column("build_operation_id", String(160), ForeignKey("cloudhelm.build_runs.operation_id"), nullable=False),
    Column("task_id", String(160), ForeignKey("cloudhelm.tasks.task_id")),
    Column("delivery_id", String(160), ForeignKey("cloudhelm.project_deliveries.delivery_id")),
    Column("acceptance_ref_json", JSONB(none_as_null=True)),
    Column("human_test_ref_json", JSONB(none_as_null=True)),
    Column("state", String(16), nullable=False, server_default="queued"),
    Column("stage", String(16), nullable=False, server_default="queued"),
    Column("reservation_id", String(160)),
    Column("artifacts_digest", String(71)),
    Column("verification_config_digest", String(71)),
    Column("value_json", JSONB, nullable=False),
    Column("digest", String(71), nullable=False),
    Column("authorization_decision_id", String(160), ForeignKey("cloudhelm.audit_records.decision_id"), nullable=False),
    Column("revoked_at", DateTime(timezone=True)),
    Column("revoked_reason", String(160)),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Column("finished_at", DateTime(timezone=True)),
    CheckConstraint("source_kind IN ('source_revision', 'task_merge')", name="release_validation_source_kind"),
    CheckConstraint(
        "(source_kind = 'source_revision' AND task_id IS NULL) OR (source_kind = 'task_merge' AND task_id IS NOT NULL)",
        name="release_validation_source_task",
    ),
    CheckConstraint("state IN ('queued', 'running', 'succeeded', 'failed', 'revoked')", name="release_validation_state"),
    CheckConstraint("stage IN ('queued', 'running', 'cleanup', 'finished')", name="release_validation_stage"),
    CheckConstraint("digest ~ '^sha256:[0-9a-f]{64}$'", name="release_validation_digest"),
    CheckConstraint(
        "jsonb_typeof(value_json) = 'object' AND octet_length(value_json::text) <= 262144",
        name="release_validation_bounded",
    ),
)
Index(
    "ix_release_validations_project_build",
    release_validations.c.project_id,
    release_validations.c.build_operation_id,
    release_validations.c.created_at.desc(),
)
Index(
    "ix_release_validations_project_source",
    release_validations.c.project_id,
    release_validations.c.source_revision_id,
    release_validations.c.created_at.desc(),
)

releases = Table(
    "releases", metadata,
    Column("release_id", String(160), primary_key=True),
    Column("project_id", String(160), ForeignKey("cloudhelm.projects.project_id"), nullable=False),
    Column("source_kind", String(32), nullable=False),
    Column("source_revision_id", String(160), ForeignKey("cloudhelm.source_revisions.source_revision_id"), nullable=False),
    Column("build_operation_id", String(160), ForeignKey("cloudhelm.build_runs.operation_id"), nullable=False),
    Column("validation_operation_id", String(160), ForeignKey("cloudhelm.release_validations.operation_id"), nullable=False),
    Column("variant_digest", String(71), nullable=False),
    Column("release_input_digest", String(71), nullable=False),
    Column("task_id", String(160), ForeignKey("cloudhelm.tasks.task_id")),
    Column("delivery_id", String(160), ForeignKey("cloudhelm.project_deliveries.delivery_id")),
    Column("digest", String(71), nullable=False),
    Column("value_json", JSONB, nullable=False),
    Column("command_id", String(160), ForeignKey(
        "cloudhelm.commands.command_id", deferrable=True, initially="DEFERRED",
    ), nullable=False),
    Column("authorization_decision_id", String(160), ForeignKey("cloudhelm.audit_records.decision_id"), nullable=False),
    Column("revoked_at", DateTime(timezone=True)),
    Column("revoked_reason", String(160)),
    Column("revoked_by_command_id", String(160)),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    UniqueConstraint("project_id", "release_input_digest", name="uq_releases_project_input_digest"),
    CheckConstraint("source_kind IN ('source_revision', 'task_merge')", name="releases_source_kind"),
    CheckConstraint(
        "(source_kind = 'source_revision' AND task_id IS NULL) OR (source_kind = 'task_merge' AND task_id IS NOT NULL)",
        name="releases_source_task",
    ),
    CheckConstraint("digest ~ '^sha256:[0-9a-f]{64}$'", name="digest"),
    CheckConstraint("variant_digest ~ '^sha256:[0-9a-f]{64}$'", name="releases_variant_digest"),
    CheckConstraint("release_input_digest ~ '^sha256:[0-9a-f]{64}$'", name="releases_input_digest"),
    CheckConstraint(
        "jsonb_typeof(value_json) = 'object' AND octet_length(value_json::text) <= 524288",
        name="bounded_payload",
    ),
)
Index("ix_releases_project_created", releases.c.project_id, releases.c.created_at.desc())
Index("ix_releases_project_page", releases.c.project_id, releases.c.created_at, releases.c.release_id)
Index("ix_releases_project_task", releases.c.project_id, releases.c.task_id)
Index("ix_releases_project_source", releases.c.project_id, releases.c.source_revision_id)

source_verifications = Table(
    "source_verifications", metadata,
    Column("verification_id", String(160), primary_key=True),
    Column("project_id", String(160), ForeignKey("cloudhelm.projects.project_id"), nullable=False),
    Column("source_id", String(160), nullable=False),
    Column("source_revision_id", String(160), ForeignKey("cloudhelm.source_revisions.source_revision_id"), nullable=False),
    Column("mode", String(32), nullable=False),
    Column("status", String(16), nullable=False, server_default="queued"),
    Column("commands_json", JSONB, nullable=False, server_default=text("'[]'::jsonb")),
    Column("prompt", String(4096)),
    Column("build_operation_id", String(160), ForeignKey("cloudhelm.build_runs.operation_id")),
    Column("acceptance_id", String(160), ForeignKey("cloudhelm.source_acceptances.acceptance_id")),
    Column("delivery_id", String(160), ForeignKey("cloudhelm.project_deliveries.delivery_id")),
    Column("summary_json", JSONB, nullable=False, server_default=text("'{}'::jsonb")),
    Column("output_markdown", Text),
    Column("error_code", String(160)),
    Column("command_id", String(160), ForeignKey(
        "cloudhelm.commands.command_id", deferrable=True, initially="DEFERRED",
    ), nullable=False, unique=True),
    Column("authorization_decision_id", String(160), ForeignKey("cloudhelm.audit_records.decision_id"), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Column("finished_at", DateTime(timezone=True)),
    CheckConstraint("mode IN ('acceptance', 'commands', 'ai_review')", name="source_verification_mode"),
    CheckConstraint(
        "status IN ('queued', 'running', 'succeeded', 'failed', 'cancelled')",
        name="source_verification_status",
    ),
    CheckConstraint(
        "jsonb_typeof(commands_json) = 'array' AND octet_length(commands_json::text) <= 16384",
        name="source_verification_commands_bounded",
    ),
    CheckConstraint(
        "jsonb_typeof(summary_json) = 'object' AND octet_length(summary_json::text) <= 131072",
        name="source_verification_summary_bounded",
    ),
)
Index(
    "ix_source_verifications_project_created",
    source_verifications.c.project_id,
    source_verifications.c.created_at.desc(),
    source_verifications.c.verification_id.desc(),
)
Index(
    "ix_source_verifications_project_source",
    source_verifications.c.project_id,
    source_verifications.c.source_revision_id,
    source_verifications.c.created_at.desc(),
)
