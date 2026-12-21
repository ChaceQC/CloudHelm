"""故障处置与交付共用环境锁，重启不改部署记录或环境修订。"""

from sqlalchemy import Column, DateTime, ForeignKey, String, Table, select
from sqlalchemy.dialects.postgresql import JSONB

from database.metadata import metadata

incident_restarts = Table("incident_restarts", metadata,
    Column("operation_id", String(160), primary_key=True),
    Column("incident_id", String(160), ForeignKey("cloudhelm.incidents.incident_id"), nullable=False),
    Column("binding_id", String(160), ForeignKey("cloudhelm.environment_bindings.binding_id"), nullable=False),
    Column("status", String(24), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("finished_at", DateTime(timezone=True)),
    Column("value_json", JSONB, nullable=False),
)


def restart_unconfirmed(connection, binding_id):
    records = incident_restarts.c
    return connection.scalar(select(select(records.operation_id).where(
        records.binding_id == binding_id, records.status.in_(("issued", "unknown"))).exists()))
