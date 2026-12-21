"""修复任务和故障一一对应，保留当时核对过的线上版本。"""

from sqlalchemy import Column, ForeignKey, String, Table
from sqlalchemy.dialects.postgresql import JSONB

from database.metadata import metadata

incident_repairs = Table("incident_repairs", metadata,
    Column("incident_id", String(160), ForeignKey("cloudhelm.incidents.incident_id"), primary_key=True),
    Column("task_id", String(160), ForeignKey("cloudhelm.tasks.task_id"), unique=True, nullable=False),
    Column("project_id", String(160), ForeignKey("cloudhelm.projects.project_id"), nullable=False),
    Column("repository_id", String(160), ForeignKey("cloudhelm.project_git_sources.source_id"), nullable=False),
    Column("source_commit", String(64), nullable=False),
    Column("maintenance_branch", String(200), unique=True, nullable=False),
    Column("value_json", JSONB, nullable=False),
    Column("command_id", String(160), ForeignKey("cloudhelm.commands.command_id",
           deferrable=True, initially="DEFERRED"), nullable=False),
)
