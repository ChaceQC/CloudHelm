"""故障保存初诊报告，首次调查确定该故障所有调查共用的预算。"""

from sqlalchemy import Column, ForeignKey, String, Table
from sqlalchemy.dialects.postgresql import JSONB

from database.metadata import metadata

incident_investigations = Table("incident_investigations", metadata,
    Column("incident_id", String(160), ForeignKey("cloudhelm.incidents.incident_id"), primary_key=True),
    Column("project_id", String(160), ForeignKey("cloudhelm.projects.project_id"), nullable=False),
    Column("release_id", String(160), ForeignKey("cloudhelm.releases.release_id")),
    Column("command_id", String(160), ForeignKey("cloudhelm.commands.command_id"), unique=True),
    Column("budget_amount", String(25)),
    Column("budget_currency", String(3)),
    Column("report_json", JSONB, nullable=False),
)
