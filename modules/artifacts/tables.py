"""制品内容与多副本存放位置表定义。"""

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
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB

from database.metadata import metadata

artifact_contents = Table(
    "artifact_contents",
    metadata,
    Column("project_id", String(160), ForeignKey("cloudhelm.projects.project_id"), primary_key=True),
    Column("archive_digest", String(71), primary_key=True),
    Column("storage_id", String(160), nullable=False),
    Column("platform", String(32), nullable=False),
    Column("size_bytes", BigInteger, nullable=False),
    Column("manifest_digest", String(71), nullable=False),
    Column("config_digest", String(71), nullable=False),
    Column("image_id", String(71), nullable=False),
    Column("layers_json", JSONB, nullable=False),
    Column("content_json", JSONB, nullable=False),
    Column("content_digest", String(71), nullable=False),
    Column("source_kind", String(32), nullable=False),
    Column("source_operation_id", String(160)),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    UniqueConstraint("project_id", "storage_id", name="uq_artifact_contents_project_storage"),
    CheckConstraint(
        "archive_digest ~ '^sha256:[0-9a-f]{64}$' "
        "AND manifest_digest ~ '^sha256:[0-9a-f]{64}$' "
        "AND config_digest ~ '^sha256:[0-9a-f]{64}$' "
        "AND image_id ~ '^sha256:[0-9a-f]{64}$' "
        "AND content_digest ~ '^sha256:[0-9a-f]{64}$'",
        name="digests",
    ),
    CheckConstraint("storage_id = 'oci-' || substring(archive_digest FROM 8)", name="storage_identity"),
    CheckConstraint("platform IN ('linux/amd64', 'linux/arm64')", name="platform"),
    CheckConstraint("size_bytes BETWEEN 1024 AND 2147483648", name="size_bytes"),
    CheckConstraint("source_kind IN ('build', 'registry_download')", name="source_kind"),
    CheckConstraint(
        "jsonb_typeof(layers_json) = 'array' AND octet_length(layers_json::text) <= 524288",
        name="bounded_layers",
    ),
    CheckConstraint(
        "jsonb_typeof(content_json) = 'object' AND octet_length(content_json::text) <= 1048576",
        name="bounded_content",
    ),
)

artifact_locations = Table(
    "artifact_locations",
    metadata,
    Column("location_id", String(160), primary_key=True),
    Column("project_id", String(160), nullable=False),
    Column("archive_digest", String(71), nullable=False),
    Column("storage_id", String(160), nullable=False),
    Column("store_kind", String(32), nullable=False),
    Column("archive_store_id", String(160), ForeignKey("cloudhelm.delivery_archive_stores.archive_store_id")),
    Column("runner_id", String(160), ForeignKey("cloudhelm.resource_runners.executor_instance_id")),
    Column("physical_host_id", String(160)),
    Column("status", String(32), nullable=False, server_default="verified"),
    Column("last_verified_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Column("last_error_code", String(160)),
    Column("metadata_json", JSONB, nullable=False, server_default=text("'{}'::jsonb")),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    ForeignKeyConstraint(
        ["project_id", "archive_digest"],
        ["cloudhelm.artifact_contents.project_id", "cloudhelm.artifact_contents.archive_digest"],
        name="fk_artifact_locations_content",
    ),
    CheckConstraint("archive_digest ~ '^sha256:[0-9a-f]{64}$'", name="archive_digest"),
    CheckConstraint("storage_id = 'oci-' || substring(archive_digest FROM 8)", name="storage_identity"),
    CheckConstraint("store_kind IN ('hub', 'node_archive_store')", name="store_kind"),
    CheckConstraint("status IN ('verified', 'corrupted', 'disabled')", name="status"),
    CheckConstraint(
        "(store_kind = 'hub' AND archive_store_id IS NULL AND runner_id IS NULL) "
        "OR (store_kind = 'node_archive_store' AND archive_store_id IS NOT NULL)",
        name="store_scope",
    ),
    CheckConstraint(
        "jsonb_typeof(metadata_json) = 'object' AND octet_length(metadata_json::text) <= 16384",
        name="bounded_metadata",
    ),
)

Index(
    "uq_artifact_locations_hub",
    artifact_locations.c.project_id,
    artifact_locations.c.archive_digest,
    unique=True,
    postgresql_where=text("store_kind = 'hub'"),
)
Index(
    "uq_artifact_locations_node_store",
    artifact_locations.c.project_id,
    artifact_locations.c.archive_digest,
    artifact_locations.c.archive_store_id,
    unique=True,
    postgresql_where=text("store_kind = 'node_archive_store'"),
)
Index(
    "ix_artifact_locations_lookup",
    artifact_locations.c.project_id,
    artifact_locations.c.archive_digest,
    artifact_locations.c.status,
)
