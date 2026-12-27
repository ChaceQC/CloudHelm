"""Hub projections of executor facts and maintenance-owned channel enrollment."""

from sqlalchemy import Boolean, CheckConstraint, Column, DateTime, ForeignKey, Index, Integer, LargeBinary, String, Table, func
from sqlalchemy.dialects.postgresql import JSONB

from database.metadata import metadata

remote_credentials = Table("delivery_remote_credentials", metadata,
    Column("credential_id", String(160), primary_key=True),
    Column("project_id", String(160), ForeignKey("cloudhelm.projects.project_id"), nullable=False),
    Column("target_id", String(160), nullable=False),
    Column("installation_id", String(160), nullable=False),
    Column("token_digest", LargeBinary, nullable=False, unique=True),
    Column("expires_at", DateTime(timezone=True), nullable=False),
    Column("revoked", Boolean, nullable=False, server_default="false"),
    Column("lock_revision", Integer, nullable=False, server_default="0"),
)


def _projection(name, *extra_columns):
    return Table(name, metadata,
        Column("id", String(160), primary_key=True),
        Column("credential_id", String(160), ForeignKey("cloudhelm.delivery_remote_credentials.credential_id"), nullable=False),
        Column("operation_id", String(160)),
        Column("step_id", String(160)),
        Column("digest", String(71), nullable=False),
        Column("value_json", JSONB, nullable=False),
        *extra_columns,
        CheckConstraint("octet_length(value_json::text) <= 262144", name="bounded_payload"),
    )


remote_samples = _projection(
    "delivery_remote_samples",
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
)
Index("ix_delivery_remote_samples_created_at", remote_samples.c.created_at)
remote_grants = _projection("delivery_remote_grants")
remote_results = _projection("delivery_remote_results")
Index("ix_delivery_remote_results_operation_step", remote_results.c.operation_id, remote_results.c.step_id)
remote_closeouts = _projection("delivery_remote_closeouts")
