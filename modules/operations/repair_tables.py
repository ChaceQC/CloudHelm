"""记录故障修复任务与当时核对过的线上版本，同一故障可关联多次修复尝试。"""

from sqlalchemy import Column, DateTime, ForeignKey, Index, String, Table, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import JSONB

from database.metadata import metadata

incident_repairs = Table("incident_repairs", metadata,
    Column("response_id", String(160), ForeignKey("cloudhelm.incident_responses.response_id"), primary_key=True),
    Column("incident_id", String(160), ForeignKey("cloudhelm.incidents.incident_id"), nullable=False),
    Column("task_id", String(160), ForeignKey("cloudhelm.tasks.task_id"), unique=True, nullable=False),
    Column("project_id", String(160), ForeignKey("cloudhelm.projects.project_id"), nullable=False),
    Column("repository_id", String(160), ForeignKey("cloudhelm.repositories.repository_id"), nullable=False),
    Column("source_commit", String(64), nullable=False),
    Column("maintenance_branch", String(200), unique=True, nullable=False),
    Column("value_json", JSONB, nullable=False),
    Column("command_id", String(160), ForeignKey("cloudhelm.commands.command_id",
           deferrable=True, initially="DEFERRED"), nullable=False),
    Column("delivery_id", String(160), ForeignKey("cloudhelm.project_deliveries.delivery_id"), nullable=True),
    Column("origin", String(16), nullable=False, server_default="manual"),
    Column("created_by", String(160), nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    UniqueConstraint("incident_id", "task_id", name="uq_incident_repairs_incident_task"),
)
Index("ix_incident_repairs_incident", incident_repairs.c.incident_id, incident_repairs.c.created_at)
