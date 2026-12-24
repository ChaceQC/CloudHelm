"""Hub 托管的环境密钥（元数据/密文分表）与环境配置文件表。"""

from sqlalchemy import (
    BigInteger, CheckConstraint, Column, DateTime, ForeignKey, Index,
    Integer, LargeBinary, String, Table, Text, UniqueConstraint, func,
)

from database.metadata import metadata


environment_secrets = Table(
    "environment_secrets", metadata,
    Column("secret_version_id", String(160), primary_key=True),
    Column("project_id", String(160), ForeignKey("cloudhelm.projects.project_id"), nullable=False),
    Column("binding_id", String(160), ForeignKey("cloudhelm.environment_bindings.binding_id"), nullable=False),
    Column("name", String(80), nullable=False),
    Column("version", BigInteger, nullable=False),
    Column("secret_ref", String(256), nullable=False, unique=True),
    Column("kind", String(16), nullable=False),
    Column("content_sha256", String(71), nullable=False),
    Column("size_bytes", Integer, nullable=False),
    Column("filename", String(255)),
    Column("created_by", String(160), ForeignKey("cloudhelm.users.user_id"), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Column("revoked_at", DateTime(timezone=True)),
    UniqueConstraint("binding_id", "name", "version", name="uq_environment_secrets_binding_name_version"),
    CheckConstraint("version BETWEEN 1 AND 9007199254740991", name="version_positive"),
    CheckConstraint("kind IN ('env', 'file')", name="kind"),
    CheckConstraint("content_sha256 ~ '^sha256:[0-9a-f]{64}$'", name="content_sha256"),
    CheckConstraint("size_bytes BETWEEN 1 AND 262144", name="size_bounded"),
)
Index(
    "ix_environment_secrets_binding_name_version",
    environment_secrets.c.project_id,
    environment_secrets.c.binding_id,
    environment_secrets.c.name,
    environment_secrets.c.version.desc(),
)


environment_secret_payloads = Table(
    "environment_secret_payloads", metadata,
    Column(
        "secret_version_id",
        String(160),
        ForeignKey("cloudhelm.environment_secrets.secret_version_id"),
        primary_key=True,
    ),
    Column("ciphertext", LargeBinary, nullable=False),
    CheckConstraint("octet_length(ciphertext) BETWEEN 54 AND 262197", name="ciphertext_bounded"),
)


environment_config_files = Table(
    "environment_config_files", metadata,
    Column("file_version_id", String(160), primary_key=True),
    Column("project_id", String(160), ForeignKey("cloudhelm.projects.project_id"), nullable=False),
    Column("binding_id", String(160), ForeignKey("cloudhelm.environment_bindings.binding_id"), nullable=False),
    Column("slot_name", String(80), nullable=False),
    Column("version", BigInteger, nullable=False),
    Column("content_sha256", String(71), nullable=False),
    Column("size_bytes", Integer, nullable=False),
    Column("content_utf8", Text, nullable=False),
    Column("created_by", String(160), ForeignKey("cloudhelm.users.user_id"), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    UniqueConstraint("binding_id", "slot_name", "version", name="uq_environment_config_files_binding_slot_version"),
    CheckConstraint("version BETWEEN 1 AND 9007199254740991", name="version_positive"),
    CheckConstraint("content_sha256 ~ '^sha256:[0-9a-f]{64}$'", name="content_sha256"),
    CheckConstraint("size_bytes BETWEEN 0 AND 65536", name="size_bounded"),
    CheckConstraint("octet_length(content_utf8) <= 65536", name="content_bounded"),
)
Index(
    "ix_environment_config_files_binding_slot_version",
    environment_config_files.c.project_id,
    environment_config_files.c.binding_id,
    environment_config_files.c.slot_name,
    environment_config_files.c.version.desc(),
)


registry_credentials = Table(
    "registry_credentials", metadata,
    Column("credential_id", String(160), primary_key=True),
    Column("project_id", String(160), ForeignKey("cloudhelm.projects.project_id"), nullable=False),
    Column("name", String(80), nullable=False),
    Column("registry_host", String(255), nullable=False),
    Column("auth_kind", String(16), nullable=False),
    Column("username", String(255)),
    Column("secret_sha256", String(71), nullable=False),
    Column("status", String(16), nullable=False, server_default="active"),
    Column("created_by", String(160), ForeignKey("cloudhelm.users.user_id"), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Column("revoked_at", DateTime(timezone=True)),
    UniqueConstraint("project_id", "name", name="uq_registry_credentials_project_name"),
    CheckConstraint("auth_kind IN ('basic', 'bearer')", name="auth_kind"),
    CheckConstraint("status IN ('active', 'revoked')", name="status"),
    CheckConstraint("secret_sha256 ~ '^sha256:[0-9a-f]{64}$'", name="secret_sha256"),
)
Index(
    "ix_registry_credentials_project_host",
    registry_credentials.c.project_id,
    registry_credentials.c.registry_host,
)


registry_credential_payloads = Table(
    "registry_credential_payloads", metadata,
    Column(
        "credential_id",
        String(160),
        ForeignKey("cloudhelm.registry_credentials.credential_id"),
        primary_key=True,
    ),
    Column("ciphertext", LargeBinary, nullable=False),
    CheckConstraint("octet_length(ciphertext) BETWEEN 54 AND 16437", name="ciphertext_bounded"),
)
