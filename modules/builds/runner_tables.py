"""独立 Runner 的构建派发与巡检上报记录表，每个原始构建操作对应一条派发行。"""

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    String,
    Table,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB

from database.metadata import metadata

# Worker 负责创建和关闭派发；执行器通道只写入经认证 Runner 上报的受理与巡检记录。
build_runner_dispatches = Table(
    "build_runner_dispatches",
    metadata,
    Column("operation_id", String(160), ForeignKey("cloudhelm.build_runs.operation_id"), primary_key=True),
    Column(
        "executor_instance_id",
        String(160),
        ForeignKey("cloudhelm.resource_runners.executor_instance_id"),
        nullable=False,
    ),
    Column("submission_json", JSONB, nullable=False),
    Column("stop_json", JSONB(none_as_null=True)),
    Column("acceptance_json", JSONB(none_as_null=True)),
    Column("state", String(16), nullable=False, server_default="open"),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    CheckConstraint("state IN ('open', 'closed')", name="state"),
    CheckConstraint("octet_length(submission_json::text) <= 131072", name="bounded_submission"),
)
Index(
    "ix_build_runner_dispatches_open",
    build_runner_dispatches.c.executor_instance_id,
    postgresql_where=text("state = 'open'"),
)

# 按 Hub 收到顺序追加保存原始构建尝试的巡检回传记录。
build_runner_inspections = Table(
    "build_runner_inspections",
    metadata,
    Column("position", BigInteger, Identity(always=True), primary_key=True),
    Column(
        "operation_id",
        String(160),
        ForeignKey("cloudhelm.build_runner_dispatches.operation_id"),
        nullable=False,
    ),
    Column("value_json", JSONB, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    CheckConstraint("octet_length(value_json::text) <= 65536", name="bounded_payload"),
)
Index(
    "ix_build_runner_inspections_operation",
    build_runner_inspections.c.operation_id,
    build_runner_inspections.c.position,
)
