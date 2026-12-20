"""Authoritative Hub resource ledgers; executors own their separate physical facts."""

from sqlalchemy import (
    BigInteger, Boolean, CheckConstraint, Column, DateTime, ForeignKey, Index, Integer, LargeBinary, String, Table,
    UniqueConstraint, text,
)
from sqlalchemy.dialects.postgresql import JSONB

from database.metadata import metadata

resource_pools = Table(
    "resource_pools", metadata,
    Column("host_resource_pool_id", String(160), primary_key=True),
    Column("physical_host_id", String(160), nullable=False, unique=True),
    Column("registration_json", JSONB, nullable=False),
    Column("lock_revision", BigInteger, nullable=False, server_default="1"),
    CheckConstraint("lock_revision BETWEEN 1 AND 9007199254740991", name="lock_revision"),
)
resource_runners = Table(
    "resource_runners", metadata,
    Column("executor_instance_id", String(160), primary_key=True),
    Column("host_resource_pool_id", String(160), ForeignKey("cloudhelm.resource_pools.host_resource_pool_id"), nullable=False),
    Column("registration_json", JSONB, nullable=False),
)
resource_reservations = Table(
    "resource_reservations", metadata,
    Column("reservation_id", String(160), primary_key=True),
    Column("host_resource_pool_id", String(160), ForeignKey("cloudhelm.resource_pools.host_resource_pool_id"), nullable=False),
    Column("executor_instance_id", String(160), ForeignKey("cloudhelm.resource_runners.executor_instance_id"), nullable=False),
    Column("operation_id", String(160), nullable=False, unique=True),
    Column("task_id", String(160), ForeignKey("cloudhelm.tasks.task_id"), nullable=False),
    Column("command_id", String(160), ForeignKey("cloudhelm.commands.command_id", deferrable=True, initially="DEFERRED"), nullable=False, unique=True),
    Column("request_json", JSONB, nullable=False),
    Column("allocation_json", JSONB, nullable=False),
    Column("receipt_json", JSONB(none_as_null=True)),
    Column("receipt_sequence", BigInteger, nullable=False, server_default="0"),
    UniqueConstraint("reservation_id", "host_resource_pool_id", name="uq_resource_reservation_pool"),
    CheckConstraint("receipt_sequence BETWEEN 0 AND 9007199254740991", name="receipt_sequence"),
)
Index(
    "ix_resource_reservations_live_pool",
    resource_reservations.c.host_resource_pool_id,
    postgresql_where=text("(allocation_json ->> 'state') IS DISTINCT FROM 'released'"),
)

resource_adjustments = Table(
    "resource_adjustments", metadata,
    Column("resource_adjustment_id", String(160), primary_key=True),
    Column("reservation_id", String(160), ForeignKey("cloudhelm.resource_reservations.reservation_id"), nullable=False),
    Column("request_digest", String(71), nullable=False),
    Column("request_json", JSONB, nullable=False),
    Column("result_json", JSONB, nullable=False),
)
# Maintenance-owned enrollment of an independent Runner host; one credential serves one pool.
resource_runner_credentials = Table(
    "resource_runner_credentials", metadata,
    Column("credential_id", String(160), primary_key=True),
    Column("host_resource_pool_id", String(160), ForeignKey("cloudhelm.resource_pools.host_resource_pool_id"), nullable=False),
    Column("token_digest", LargeBinary, nullable=False, unique=True),
    Column("expires_at", DateTime(timezone=True), nullable=False),
    Column("revoked", Boolean, nullable=False, server_default="false"),
    Column("lock_revision", Integer, nullable=False, server_default="0"),
)

# 每轮验收只在第一步附上构建和候选。后续步骤沿用预留，结果仅写入一次。
runner_check_steps = Table(
    "runner_check_steps", metadata,
    Column("reservation_id", String(160), ForeignKey("cloudhelm.resource_reservations.reservation_id"), primary_key=True),
    Column("step_key", String(48), primary_key=True),
    Column("run_id", String(160), ForeignKey("cloudhelm.commands.command_id"), nullable=False),
    Column("job_json", JSONB, nullable=False),
    Column("report_json", JSONB(none_as_null=True)),
)
Index("ix_runner_check_steps_pending", runner_check_steps.c.reservation_id, unique=True,
      postgresql_where=text("report_json IS NULL"))
