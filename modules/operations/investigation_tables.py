"""正式探测触发诊断，只有用户选择运行模型时才关联独立的调查任务。"""

from sqlalchemy import Column, ForeignKey, String, Table
from sqlalchemy.dialects.postgresql import JSONB

from database.metadata import metadata

incident_investigations = Table("incident_investigations", metadata,
    Column("incident_id", String(160), ForeignKey("cloudhelm.incidents.incident_id"), primary_key=True),
    Column("task_id", String(160), ForeignKey("cloudhelm.tasks.task_id"), unique=True),
    Column("report_json", JSONB, nullable=False),
)
