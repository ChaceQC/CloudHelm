"""只有尚未得到明确结果的触发操作占用仓库和工作流的并发额度。"""

from sqlalchemy import CheckConstraint, Column, ForeignKey, Index, String, Table
from sqlalchemy.dialects.postgresql import JSONB

from database.metadata import metadata

github_actions_operations = Table(
    "github_actions_operations", metadata,
    Column("operation_id", String(160), primary_key=True),
    Column("project_id", String(160), ForeignKey("cloudhelm.projects.project_id"), nullable=False),
    Column("command_id", String(160), ForeignKey("cloudhelm.commands.command_id",
        deferrable=True, initially="DEFERRED"), nullable=False, unique=True),
    Column("active_target", String(160), unique=True),
    Column("record_json", JSONB, nullable=False),
    CheckConstraint("jsonb_typeof(record_json) = 'object' AND octet_length(record_json::text) <= 16384 "
                    "AND (record_json ->> 'operation_id') IS NOT DISTINCT FROM operation_id "
                    "AND (record_json ->> 'project_id') IS NOT DISTINCT FROM project_id", name="record"),
)

Index("ix_github_actions_project", github_actions_operations.c.project_id)
