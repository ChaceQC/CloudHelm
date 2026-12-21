"""审批与实际排队决定分别留档，排队执行状态仍由 DBOS 管理。"""

from sqlalchemy import BigInteger, Column, DateTime, ForeignKey, Index, String, Table
from sqlalchemy.dialects.postgresql import JSONB

from database.metadata import metadata

priority_grants = Table("priority_grants", metadata,
    Column("command_id", String(160), ForeignKey("cloudhelm.commands.command_id",
           deferrable=True, initially="DEFERRED"), primary_key=True),
    Column("task_id", String(160), ForeignKey("cloudhelm.tasks.task_id"), nullable=False),
    Column("incident_id", String(160), ForeignKey("cloudhelm.incidents.incident_id"), nullable=False),
    Column("permission_revision", BigInteger, nullable=False),
    Column("expires_at", DateTime(timezone=True), nullable=False),
    Column("approved_at", DateTime(timezone=True), nullable=False),
    Column("value_json", JSONB, nullable=False),
)
Index("ix_priority_grants_task", priority_grants.c.task_id, priority_grants.c.approved_at)

priority_decisions = Table("priority_decisions", metadata,
    Column("workflow_id", String(160), ForeignKey("cloudhelm.workflow_bindings.workflow_id"), primary_key=True),
    Column("command_id", String(160), ForeignKey("cloudhelm.priority_grants.command_id"), nullable=False),
    Column("waiting_workflow_id", String(160)),
    Column("decision", String(24), nullable=False),
    Column("decided_at", DateTime(timezone=True), nullable=False),
)
Index("ix_priority_waiting", priority_decisions.c.waiting_workflow_id)
