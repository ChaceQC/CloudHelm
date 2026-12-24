"""同一环境每个服务只收一批半分钟日志，资源和探测按分钟归并。"""

from sqlalchemy import BigInteger, Boolean, Column, DateTime, ForeignKey, Integer, String, Table
from sqlalchemy.dialects.postgresql import JSONB

from database.metadata import metadata

evidence_logs = Table("evidence_logs", metadata,
    Column("binding_id", String(160), ForeignKey("cloudhelm.environment_bindings.binding_id"), primary_key=True),
    Column("service", String(63), primary_key=True),
    Column("at", DateTime(timezone=True), primary_key=True),
    Column("lines_json", JSONB, nullable=False),
    Column("truncated", Boolean, nullable=False),
    Column("gap", Boolean, nullable=False),
)

evidence_metrics = Table("evidence_metrics", metadata,
    Column("binding_id", String(160), ForeignKey("cloudhelm.environment_bindings.binding_id"), primary_key=True),
    Column("period_seconds", Integer, primary_key=True),
    Column("at", DateTime(timezone=True), primary_key=True),
    Column("source", String(160), primary_key=True),
    Column("last_at", DateTime(timezone=True), nullable=False),
    Column("samples", Integer, nullable=False),
    Column("state", String(16)),
    Column("cpu_millicores", BigInteger),
    Column("memory_bytes", BigInteger),
    Column("duration_ms", BigInteger),
    Column("failures", Integer, nullable=False),
    Column("gap", Boolean, nullable=False),
)
