"""部署分析保存授权、源码和选定的环境，采纳决定可关联下一步开发工作项。"""

from sqlalchemy import CheckConstraint, Column, DateTime, ForeignKey, Integer, String, Table, Text, func
from sqlalchemy.dialects.postgresql import JSONB

from database.metadata import metadata


deployment_analyses = Table(
    "deployment_analyses", metadata,
    Column("analysis_id", String(160), primary_key=True),
    Column("project_id", String(160), ForeignKey("cloudhelm.projects.project_id"), nullable=False),
    Column("source_ref_json", JSONB, nullable=False),
    Column("app_directory", Text, nullable=False),
    Column("reason", Text, nullable=False),
    Column("binding_id", String(160), ForeignKey("cloudhelm.environment_bindings.binding_id")),
    Column("result_id", String(160)),
    Column("command_id", String(160), ForeignKey("cloudhelm.commands.command_id"), nullable=False, unique=True),
    Column("budget_amount", String(25), nullable=False),
    Column("budget_currency", String(3), nullable=False),
    Column("created_by", String(160), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Column("handoff_json", JSONB(none_as_null=True)),
    Column("evidence_json", JSONB(none_as_null=True)),
    Column("output_ref_json", JSONB(none_as_null=True)),
    Column("lock_revision", Integer, nullable=False, server_default="0"),
)

deployment_adoptions = Table(
    "deployment_adoptions", metadata,
    Column("adoption_id", String(160), primary_key=True),
    Column("analysis_id", String(160), ForeignKey("cloudhelm.deployment_analyses.analysis_id"),
           nullable=False, unique=True),
    Column("project_id", String(160), ForeignKey("cloudhelm.projects.project_id"), nullable=False),
    Column("expected_source_ref_json", JSONB, nullable=False),
    Column("selected_paths_json", JSONB, nullable=False),
    Column("decision", String(24), nullable=False),
    Column("task_id", String(160), ForeignKey("cloudhelm.tasks.task_id")),
    Column("work_item_id", String(160), ForeignKey("cloudhelm.work_items.work_item_id")),
    Column("created_by", String(160), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    CheckConstraint(
        "(decision = 'record_source' AND task_id IS NULL AND work_item_id IS NULL) OR "
        "(decision = 'create_work_item' AND task_id IS NOT NULL AND work_item_id IS NOT NULL)",
        name="decision",
    ),
)
