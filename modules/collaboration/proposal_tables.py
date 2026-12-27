"""多 Agent 开发中途的接口变更提案与受影响工作项通知表。"""

from sqlalchemy import (
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Table,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB

from database.metadata import metadata


interface_change_proposals = Table(
    "interface_change_proposals",
    metadata,
    Column("proposal_id", String(128), primary_key=True),
    Column("task_id", String(160), ForeignKey("cloudhelm.tasks.task_id"), nullable=False),
    Column("declaration_id", String(160), ForeignKey("cloudhelm.task_declarations.declaration_id"), nullable=False),
    Column("proposer_work_item_id", String(160), ForeignKey("cloudhelm.work_items.work_item_id"), nullable=False),
    Column(
        "proposer_session_id",
        String(160),
        ForeignKey(
            "cloudhelm.agent_sessions.session_id",
            name="fk_interface_change_proposals_proposer_session",
        ),
        nullable=False,
    ),
    Column("proposer_run_id", String(160), ForeignKey("cloudhelm.agent_runs.run_id"), nullable=False),
    Column("proposer_key", String(64), nullable=False),
    Column("idempotency_key", String(128), nullable=False),
    Column("base_plan_revision", Integer, nullable=False),
    Column("base_contract_revision", Integer, nullable=False),
    Column("control_revision", Integer, nullable=False),
    Column("input_validity_revision", Integer, nullable=False),
    Column("proposal_json", JSONB, nullable=False),
    Column("state", String(32), nullable=False, server_default="open"),
    Column("coordinator_run_id", String(160), ForeignKey("cloudhelm.agent_runs.run_id")),
    Column("decision_json", JSONB(none_as_null=True)),
    Column(
        "applied_command_id",
        String(160),
        ForeignKey("cloudhelm.commands.command_id", deferrable=True, initially="DEFERRED"),
    ),
    Column("decided_at", DateTime(timezone=True)),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    UniqueConstraint(
        "task_id",
        "proposer_work_item_id",
        "idempotency_key",
        name="uq_interface_change_proposals_idempotency",
    ),
    CheckConstraint("octet_length(proposal_json::text) <= 32768", name="proposal_bounded"),
    CheckConstraint(
        "state IN ('open', 'reviewing', 'approved', 'rejected', 'escalated', 'superseded')",
        name="state",
    ),
    CheckConstraint(
        "decision_json IS NULL OR octet_length(decision_json::text) <= 32768",
        name="decision_bounded",
    ),
)

Index(
    "ix_interface_change_proposals_task_state",
    interface_change_proposals.c.task_id,
    interface_change_proposals.c.state,
    interface_change_proposals.c.created_at,
)
Index(
    "ix_interface_change_proposals_task_created",
    interface_change_proposals.c.task_id,
    interface_change_proposals.c.created_at,
)


interface_change_notices = Table(
    "interface_change_notices",
    metadata,
    Column("notice_id", String(128), primary_key=True),
    Column(
        "proposal_id",
        String(128),
        ForeignKey(
            "cloudhelm.interface_change_proposals.proposal_id",
            name="fk_interface_change_notices_proposal",
        ),
        nullable=False,
    ),
    Column("task_id", String(160), ForeignKey("cloudhelm.tasks.task_id"), nullable=False),
    Column("recipient_work_item_id", String(160), ForeignKey("cloudhelm.work_items.work_item_id"), nullable=False),
    Column("recipient_key", String(64), nullable=False),
    Column("effect", String(32), nullable=False),
    Column("summary_json", JSONB, nullable=False),
    Column("state", String(32), nullable=False, server_default="pending"),
    Column("delivered_run_id", String(160), ForeignKey("cloudhelm.agent_runs.run_id")),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    UniqueConstraint(
        "proposal_id",
        "recipient_work_item_id",
        name="uq_interface_change_notices_proposal_recipient",
    ),
    CheckConstraint("effect IN ('modify', 'recheck', 'unchanged')", name="effect"),
    CheckConstraint("octet_length(summary_json::text) <= 8192", name="summary_bounded"),
    CheckConstraint("state IN ('pending', 'delivered', 'acknowledged')", name="state"),
)

Index(
    "ix_interface_change_notices_recipient_state",
    interface_change_notices.c.task_id,
    interface_change_notices.c.recipient_work_item_id,
    interface_change_notices.c.state,
    interface_change_notices.c.created_at,
)
