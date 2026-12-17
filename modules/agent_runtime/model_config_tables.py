"""Versioned global/project model provider configurations and encrypted secret storage."""

from sqlalchemy import (
    BigInteger, Boolean, CheckConstraint, Column, DateTime, ForeignKey, Index,
    LargeBinary, SmallInteger, String, Table, UniqueConstraint, func,
)
from sqlalchemy.dialects.postgresql import JSONB

from database.metadata import metadata


model_config_secrets = Table(
    "model_config_secrets", metadata,
    Column("secret_version_id", String(160), primary_key=True),
    Column("scope_kind", String(16), nullable=False),
    Column("project_id", String(160), ForeignKey("cloudhelm.projects.project_id")),
    Column("config_id", String(80), nullable=False),
    Column("algorithm", String(32), nullable=False),
    Column("nonce", LargeBinary, nullable=False),
    Column("ciphertext", LargeBinary, nullable=False),
    Column("tag", LargeBinary, nullable=False),
    Column("key_hint", String(32), nullable=False),
    Column("status", String(16), nullable=False, server_default="active"),
    Column("created_by_user_id", String(160), ForeignKey("cloudhelm.users.user_id"), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    CheckConstraint("scope_kind IN ('global', 'project')", name="scope_kind"),
    CheckConstraint(
        "(scope_kind = 'global' AND project_id IS NULL) OR (scope_kind = 'project' AND project_id IS NOT NULL)",
        name="scope_project_binding",
    ),
    CheckConstraint("status IN ('active', 'revoked')", name="status"),
    CheckConstraint("octet_length(nonce) = 16", name="nonce_length"),
    CheckConstraint("octet_length(ciphertext) BETWEEN 1 AND 8192", name="ciphertext_bounded"),
    CheckConstraint("octet_length(tag) = 32", name="tag_length"),
)
Index("ix_model_config_secrets_scope_config", model_config_secrets.c.scope_kind,
      model_config_secrets.c.project_id, model_config_secrets.c.config_id)


model_config_revisions = Table(
    "model_config_revisions", metadata,
    Column("config_id", String(80), primary_key=True),
    Column("revision", BigInteger, primary_key=True),
    Column("scope_kind", String(16), nullable=False),
    Column("project_id", String(160), ForeignKey("cloudhelm.projects.project_id")),
    Column("display_name", String(160), nullable=False),
    Column("api_protocol", String(32), nullable=False),
    Column("base_url", String(512), nullable=False),
    Column("auth_mode", String(16), nullable=False),
    Column("secret_version_id", String(160), ForeignKey("cloudhelm.model_config_secrets.secret_version_id")),
    Column("key_file_path", String(512)),
    Column("request_options_json", JSONB, nullable=False),
    Column("models_json", JSONB, nullable=False),
    Column("default_model_name", String(160), nullable=False),
    Column("price_revision", String(80), nullable=False),
    Column("enabled", Boolean, nullable=False, server_default="true"),
    Column("created_by_user_id", String(160), ForeignKey("cloudhelm.users.user_id"), nullable=False),
    Column("source_command_id", String(160)),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Column("deleted_at", DateTime(timezone=True)),
    CheckConstraint("revision BETWEEN 1 AND 9007199254740991", name="revision_positive"),
    CheckConstraint("scope_kind IN ('global', 'project')", name="scope_kind"),
    CheckConstraint(
        "(scope_kind = 'global' AND project_id IS NULL) OR (scope_kind = 'project' AND project_id IS NOT NULL)",
        name="scope_project_binding",
    ),
    CheckConstraint("api_protocol IN ('openai_responses', 'openai_chat_completions')", name="api_protocol"),
    CheckConstraint("auth_mode IN ('secret_store', 'key_file', 'none')", name="auth_mode"),
    CheckConstraint(
        "(auth_mode = 'secret_store' AND secret_version_id IS NOT NULL AND key_file_path IS NULL) "
        "OR (auth_mode = 'key_file' AND key_file_path IS NOT NULL AND secret_version_id IS NULL) "
        "OR (auth_mode = 'none' AND secret_version_id IS NULL AND key_file_path IS NULL)",
        name="auth_binding",
    ),
    CheckConstraint("octet_length(request_options_json::text) <= 4096", name="request_options_bounded"),
    CheckConstraint("octet_length(models_json::text) <= 65536", name="models_bounded"),
)
Index("ix_model_config_revisions_scope", model_config_revisions.c.scope_kind,
      model_config_revisions.c.project_id, model_config_revisions.c.config_id,
      model_config_revisions.c.revision.desc())


model_config_defaults = Table(
    "model_config_defaults", metadata,
    Column("scope_key", String(200), primary_key=True),
    Column("scope_kind", String(16), nullable=False),
    Column("project_id", String(160), ForeignKey("cloudhelm.projects.project_id")),
    Column("config_id", String(80), nullable=False),
    Column("updated_by_user_id", String(160), ForeignKey("cloudhelm.users.user_id"), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    CheckConstraint("scope_kind IN ('global', 'project')", name="scope_kind"),
    CheckConstraint(
        "(scope_kind = 'global' AND project_id IS NULL AND scope_key = 'global') "
        "OR (scope_kind = 'project' AND project_id IS NOT NULL AND scope_key = 'project:' || project_id)",
        name="scope_key_binding",
    ),
)


model_config_commands = Table(
    "model_config_commands", metadata,
    Column("command_id", String(160), primary_key=True),
    Column("scope_key", String(200), nullable=False),
    Column("user_id", String(160), ForeignKey("cloudhelm.users.user_id"), nullable=False),
    Column("action", String(48), nullable=False),
    Column("idempotency_key", String(160), nullable=False),
    Column("request_digest", String(71), nullable=False),
    Column("status_code", SmallInteger, nullable=False),
    Column("result_json", JSONB, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    UniqueConstraint("scope_key", "user_id", "action", "idempotency_key", name="uq_model_config_commands_scope_key"),
    CheckConstraint("status_code >= 200 AND status_code < 500", name="result_status"),
    CheckConstraint("octet_length(result_json::text) <= 65536", name="result_bounded"),
)
