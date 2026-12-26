"""每笔应急预算对应一次审批。实际支出从原始模型请求和结算记录汇总。"""

from sqlalchemy import CheckConstraint, Column, DateTime, ForeignKey, ForeignKeyConstraint, Numeric, String, Table

from database.metadata import metadata

emergency_budgets = Table("emergency_budgets", metadata,
    Column("budget_id", String(160), primary_key=True),
    Column("incident_id", String(160), ForeignKey("cloudhelm.incidents.incident_id"), nullable=False),
    Column("task_id", String(160), ForeignKey("cloudhelm.incident_repairs.task_id"), nullable=False),
    Column("amount", Numeric(24, 8), nullable=False),
    Column("currency", String(3), nullable=False),
    Column("expires_at", DateTime(timezone=True), nullable=False),
    Column("reason", String(512), nullable=False),
    Column("command_id", String(160), ForeignKey("cloudhelm.commands.command_id",
           deferrable=True, initially="DEFERRED"), nullable=False),
    Column("requested_by", String(160), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("status", String(16), nullable=False),
    Column("decision_command_id", String(160), ForeignKey("cloudhelm.commands.command_id",
           deferrable=True, initially="DEFERRED")),
    Column("decided_by", String(160)),
    Column("decided_at", DateTime(timezone=True)),
    ForeignKeyConstraint(
        ["incident_id", "task_id"],
        ["cloudhelm.incident_repairs.incident_id", "cloudhelm.incident_repairs.task_id"],
        name="fk_emergency_budgets_repair",
    ),
    CheckConstraint("amount > 0 AND currency IN ('USD', 'CNY')", name="amount"),
    CheckConstraint("status IN ('pending', 'approved', 'rejected')", name="status"),
)
