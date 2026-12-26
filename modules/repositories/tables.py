"""仓库登记、只读源码版本、导入/拉取操作以及加密 Git 凭据表定义。"""

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    LargeBinary,
    String,
    Table,
    UniqueConstraint,
    and_,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB

from database.metadata import metadata


git_credentials = Table(
    "git_credentials",
    metadata,
    Column("credential_id", String(160), primary_key=True),
    Column(
        "project_id",
        String(160),
        ForeignKey("cloudhelm.projects.project_id", name="fk_git_credentials_project"),
        nullable=False,
    ),
    Column("kind", String(32), nullable=False),
    Column("label", String(120), nullable=False),
    Column("key_hint", String(80), nullable=False),
    Column("status", String(16), nullable=False, server_default="active"),
    Column(
        "created_by",
        String(160),
        ForeignKey("cloudhelm.users.user_id", name="fk_git_credentials_created_by"),
        nullable=False,
    ),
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
    "ix_git_credentials_project_created",
    git_credentials.c.project_id,
    git_credentials.c.created_at.desc(),
)


git_credential_payloads = Table(
    "git_credential_payloads",
    metadata,
    Column(
        "credential_id",
        String(160),
        ForeignKey("cloudhelm.git_credentials.credential_id", name="fk_git_credential_payload_credential"),
        primary_key=True,
    ),
    Column("ciphertext", LargeBinary, nullable=False),
    CheckConstraint("octet_length(ciphertext) BETWEEN 54 AND 65589", name="ciphertext_bounded"),
)


repositories = Table(
    "repositories",
    metadata,
    Column("repository_id", String(160), primary_key=True),
    Column(
        "project_id",
        String(160),
        ForeignKey("cloudhelm.projects.project_id", name="fk_repositories_project"),
        nullable=False,
    ),
    Column("source_revision", BigInteger, nullable=False),
    Column("kind", String(32), nullable=False),
    Column("repository_url", String(1024)),
    Column(
        "credential_id",
        String(160),
        ForeignKey("cloudhelm.git_credentials.credential_id", name="fk_repositories_credential"),
    ),
    Column("target_branch", String(200), nullable=False),
    Column("subdirectory", String(512), nullable=False, server_default=""),
    Column("latest_source_revision_id", String(160)),
    Column("latest_commit", String(64)),
    Column("source_json", JSONB, nullable=False),
    Column("source_digest", String(71), nullable=False),
    Column(
        "registered_by_command_id",
        String(160),
        ForeignKey(
            "cloudhelm.commands.command_id",
            name="fk_repositories_command",
            deferrable=True,
            initially="DEFERRED",
        ),
        nullable=False,
        unique=True,
    ),
    Column(
        "authorization_decision_id",
        String(160),
        ForeignKey("cloudhelm.audit_records.decision_id", name="fk_repositories_authorization"),
        nullable=False,
    ),
    Column("registered_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    UniqueConstraint("project_id", "repository_id", name="uq_repositories_project_repo"),
    CheckConstraint("source_revision BETWEEN 0 AND 9007199254740991", name="source_revision"),
    CheckConstraint("kind IN ('managed_bare', 'external')", name="kind"),
    CheckConstraint("source_digest ~ '^sha256:[0-9a-f]{64}$'", name="source_digest"),
    CheckConstraint(
        "latest_commit IS NULL OR latest_commit ~ '^([0-9a-f]{40}|[0-9a-f]{64})$'",
        name="latest_commit",
    ),
    CheckConstraint(
        "jsonb_typeof(source_json) = 'object' AND octet_length(source_json::text) <= 16384",
        name="source_bounded",
    ),
    CheckConstraint(
        "(source_json ->> 'project_id') IS NOT DISTINCT FROM project_id AND "
        "(source_json ->> 'source_id') IS NOT DISTINCT FROM repository_id AND "
        "(source_json ->> 'source_revision') IS NOT DISTINCT FROM source_revision::text AND "
        "(source_json ->> 'kind') IS NOT DISTINCT FROM kind AND "
        "(source_json ->> 'target_branch') IS NOT DISTINCT FROM target_branch AND "
        "(source_json ->> 'source_prefix') IS NOT DISTINCT FROM subdirectory",
        name="source_identity",
    ),
)
Index(
    "ix_repositories_project_registered",
    repositories.c.project_id,
    repositories.c.registered_at.desc(),
    repositories.c.repository_id.desc(),
)


source_revisions = Table(
    "source_revisions",
    metadata,
    Column("source_revision_id", String(160), primary_key=True),
    Column(
        "project_id",
        String(160),
        ForeignKey("cloudhelm.projects.project_id", name="fk_source_revisions_project"),
        nullable=False,
    ),
    Column(
        "repository_id",
        String(160),
        ForeignKey("cloudhelm.repositories.repository_id", name="fk_source_revisions_repository"),
        nullable=False,
    ),
    Column("branch", String(200), nullable=False),
    Column("commit_sha", String(64), nullable=False),
    Column("subdirectory", String(512), nullable=False, server_default=""),
    Column("tree_id", String(64), nullable=False),
    Column("file_manifest_digest", String(71), nullable=False),
    Column("git_ref", String(256), nullable=False),
    Column("origin_kind", String(32), nullable=False),
    Column("origin_operation_id", String(160)),
    Column("value_json", JSONB, nullable=False),
    Column("digest", String(71), nullable=False),
    Column(
        "command_id",
        String(160),
        ForeignKey(
            "cloudhelm.commands.command_id",
            name="fk_source_revisions_command",
            deferrable=True,
            initially="DEFERRED",
        ),
        nullable=False,
    ),
    Column(
        "authorization_decision_id",
        String(160),
        ForeignKey("cloudhelm.audit_records.decision_id", name="fk_source_revisions_authorization"),
        nullable=False,
    ),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    ForeignKeyConstraint(
        ["project_id", "repository_id"],
        ["cloudhelm.repositories.project_id", "cloudhelm.repositories.repository_id"],
        name="fk_source_revisions_project_repo",
    ),
    UniqueConstraint("project_id", "repository_id", "source_revision_id", name="uq_source_revisions_owner"),
    UniqueConstraint("repository_id", "commit_sha", "subdirectory", name="uq_source_revisions_commit"),
    CheckConstraint("commit_sha ~ '^([0-9a-f]{40}|[0-9a-f]{64})$'", name="commit_sha"),
    CheckConstraint("tree_id ~ '^([0-9a-f]{40}|[0-9a-f]{64})$'", name="tree_id"),
    CheckConstraint("file_manifest_digest ~ '^sha256:[0-9a-f]{64}$'", name="file_manifest_digest"),
    CheckConstraint("digest ~ '^sha256:[0-9a-f]{64}$'", name="digest"),
    CheckConstraint("origin_kind IN ('git_url', 'empty_repo', 'git_fetch', 'merge')", name="origin_kind"),
    CheckConstraint("git_ref = 'refs/cloudhelm/revisions/' || source_revision_id", name="git_ref_identity"),
    CheckConstraint(
        "jsonb_typeof(value_json) = 'object' AND octet_length(value_json::text) <= 16384",
        name="value_bounded",
    ),
    CheckConstraint(
        "(value_json ->> 'source_revision_id') IS NOT DISTINCT FROM source_revision_id AND "
        "(value_json ->> 'project_id') IS NOT DISTINCT FROM project_id AND "
        "(value_json ->> 'repository_id') IS NOT DISTINCT FROM repository_id AND "
        "(value_json ->> 'branch') IS NOT DISTINCT FROM branch AND "
        "(value_json ->> 'commit_sha') IS NOT DISTINCT FROM commit_sha AND "
        "(value_json ->> 'subdirectory') IS NOT DISTINCT FROM subdirectory AND "
        "(value_json ->> 'tree_id') IS NOT DISTINCT FROM tree_id AND "
        "(value_json ->> 'file_manifest_digest') IS NOT DISTINCT FROM file_manifest_digest AND "
        "(value_json ->> 'git_ref') IS NOT DISTINCT FROM git_ref",
        name="value_identity",
    ),
)
Index(
    "ix_source_revisions_project_created",
    source_revisions.c.project_id,
    source_revisions.c.created_at.desc(),
    source_revisions.c.source_revision_id.desc(),
)
Index(
    "ix_source_revisions_repo_created",
    source_revisions.c.repository_id,
    source_revisions.c.created_at.desc(),
    source_revisions.c.source_revision_id.desc(),
)


repository_operations = Table(
    "repository_operations",
    metadata,
    Column("operation_id", String(160), primary_key=True),
    Column(
        "project_id",
        String(160),
        ForeignKey("cloudhelm.projects.project_id", name="fk_repository_operations_project"),
        nullable=False,
    ),
    Column("repository_id", String(160), nullable=False),
    Column(
        "command_id",
        String(160),
        ForeignKey(
            "cloudhelm.commands.command_id",
            name="fk_repository_operations_command",
            deferrable=True,
            initially="DEFERRED",
        ),
        nullable=False,
        unique=True,
    ),
    Column(
        "authorization_decision_id",
        String(160),
        ForeignKey("cloudhelm.audit_records.decision_id", name="fk_repository_operations_authorization"),
        nullable=False,
    ),
    Column("expected_project_revision", BigInteger, nullable=False),
    Column("accepted_project_revision", BigInteger, nullable=False),
    Column("request_json", JSONB, nullable=False),
    Column("command_request_digest", String(71), nullable=False),
    Column("spec_json", JSONB, nullable=False),
    Column("request_digest", String(71), nullable=False),
    Column(
        "source_revision_id",
        String(160),
        ForeignKey("cloudhelm.source_revisions.source_revision_id", name="fk_repository_operations_source_revision"),
    ),
    Column("accepted_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Column("registered_at", DateTime(timezone=True)),
    Column("failure_code", String(80)),
    Column("failed_at", DateTime(timezone=True)),
    CheckConstraint(
        "(failure_code IS NULL AND failed_at IS NULL) OR "
        "(failure_code IN ('git_import_fetch_failed', 'source_import_verification_failed') "
        "AND failed_at IS NOT NULL AND registered_at IS NULL AND source_revision_id IS NULL)",
        name="confirmed_failure",
    ),
    CheckConstraint(
        "(registered_at IS NULL AND source_revision_id IS NULL) OR "
        "(registered_at IS NOT NULL AND source_revision_id IS NOT NULL "
        "AND failure_code IS NULL AND failed_at IS NULL)",
        name="registration_complete",
    ),
    CheckConstraint(
        "expected_project_revision BETWEEN 1 AND 9007199254740990 "
        "AND accepted_project_revision = expected_project_revision + 1",
        name="project_revision",
    ),
    CheckConstraint(
        "operation_id = 'source-import-' || command_id AND ("
        "((spec_json ->> 'kind') IN ('git_url', 'empty_repo') "
        "AND repository_id IN ('repo-' || command_id, 'source-' || command_id)) OR "
        "((spec_json ->> 'kind') = 'git_fetch' AND repository_id <> ''))",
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
        "AND (spec_json #>> '{source,source_id}') IS NOT DISTINCT FROM repository_id "
        "AND (((spec_json ->> 'kind') = 'empty_repo' "
        "AND (spec_json -> 'repository_url') IS NOT DISTINCT FROM 'null'::jsonb) "
        "OR ((spec_json ->> 'kind') IN ('git_url', 'git_fetch') "
        "AND jsonb_typeof(spec_json -> 'repository_url') = 'string' "
        "AND jsonb_typeof(spec_json -> 'git_ref') = 'string'))",
        name="spec_binding",
    ),
)

Index(
    "uq_repository_operations_inflight_repo",
    repository_operations.c.project_id,
    repository_operations.c.repository_id,
    unique=True,
    postgresql_where=and_(
        repository_operations.c.failure_code.is_(None),
        repository_operations.c.registered_at.is_(None),
    ),
)
Index(
    "ix_repository_operations_project_accepted",
    repository_operations.c.project_id,
    repository_operations.c.accepted_at.desc(),
    repository_operations.c.operation_id.desc(),
)
Index(
    "ix_repository_operations_repo_accepted",
    repository_operations.c.repository_id,
    repository_operations.c.accepted_at.desc(),
    repository_operations.c.operation_id.desc(),
)
