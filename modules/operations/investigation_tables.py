"""故障保存初诊报告与每次调查执行记录，首次调查确定该故障共用预算。"""

from sqlalchemy import Column, DateTime, ForeignKey, Index, String, Table, func
from sqlalchemy.dialects.postgresql import JSONB

from database.metadata import metadata

incident_investigations = Table("incident_investigations", metadata,
    Column("incident_id", String(160), ForeignKey("cloudhelm.incidents.incident_id"), primary_key=True),
    Column("project_id", String(160), ForeignKey("cloudhelm.projects.project_id"), nullable=False),
    Column("release_id", String(160), ForeignKey("cloudhelm.releases.release_id")),
    Column("command_id", String(160), ForeignKey("cloudhelm.commands.command_id"), unique=True),
    Column("latest_response_id", String(160), nullable=True),
    Column("budget_amount", String(25)),
    Column("budget_currency", String(3)),
    Column("report_json", JSONB, nullable=False),
)

incident_investigation_runs = Table("incident_investigation_runs", metadata,
    Column("response_id", String(160), ForeignKey("cloudhelm.incident_responses.response_id"), primary_key=True),
    Column("incident_id", String(160), ForeignKey("cloudhelm.incidents.incident_id"), nullable=False),
    Column("project_id", String(160), ForeignKey("cloudhelm.projects.project_id"), nullable=False),
    Column("release_id", String(160), ForeignKey("cloudhelm.releases.release_id"), nullable=True),
    Column("observation_id", String(160), nullable=True),
    Column(
        "command_id",
        String(160),
        ForeignKey("cloudhelm.commands.command_id", deferrable=True, initially="DEFERRED"),
        unique=True,
        nullable=False,
    ),
    Column("session_id", String(160), nullable=True),
    Column("run_id", String(160), nullable=False, unique=True),
    Column("origin", String(16), nullable=False, server_default="manual"),
    Column("budget_amount", String(25), nullable=False),
    Column("budget_currency", String(3), nullable=False),
    Column("created_by", String(160), nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
)
Index("ix_incident_investigation_runs_incident", incident_investigation_runs.c.incident_id, incident_investigation_runs.c.created_at)
