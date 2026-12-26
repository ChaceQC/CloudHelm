"""工程操作的归属和原始输入。执行进度与结果由各业务模块保存。"""

from sqlalchemy import (
    BigInteger, CheckConstraint, Column, DateTime, ForeignKey, ForeignKeyConstraint,
    Index, String, Table, func, select,
)
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.engine import Connection, RowMapping

from database.metadata import metadata
from database.uow import require_transaction
from modules.collaboration.errors import TaskBoundaryError

engineering_operations = Table(
    "engineering_operations", metadata,
    Column("operation_id", String(160), primary_key=True),
    Column("project_id", String(160), ForeignKey("cloudhelm.projects.project_id"), nullable=False),
    Column("kind", String(64), nullable=False),
    Column("owner_kind", String(64), nullable=False),
    Column("owner_id", String(160), nullable=False),
    Column("command_id", String(160), ForeignKey(
        "cloudhelm.commands.command_id", deferrable=True, initially="DEFERRED",
    ), nullable=False),
    Column("request_digest", String(71), nullable=False),
    Column("record_id", String(160), nullable=False),
    Column("authorization_action", String(64), nullable=False),
    Column("input_version", String(160), nullable=False),
    Column("task_id", String(160)),
    Column("control_revision", BigInteger),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    ForeignKeyConstraint(["project_id", "task_id"], ["cloudhelm.tasks.project_id", "cloudhelm.tasks.task_id"]),
    CheckConstraint("request_digest ~ '^sha256:[0-9a-f]{64}$'", name="request_digest"),
    CheckConstraint(
        "owner_kind <> 'task' OR (task_id IS NOT NULL AND owner_id = task_id AND control_revision IS NOT NULL)",
        name="task_owner",
    ),
)
Index("ix_engineering_operations_project", engineering_operations.c.project_id,
      engineering_operations.c.created_at, engineering_operations.c.operation_id)
Index("ix_engineering_operations_task", engineering_operations.c.task_id, engineering_operations.c.owner_kind)


def read_operation(db: Connection, operation_id: str, *, project_id: str | None = None) -> RowMapping | None:
    """内部按 ID 读取。项目入口传入当前已授权的项目 ID。"""
    query = select(engineering_operations).where(engineering_operations.c.operation_id == operation_id)
    if project_id is not None:
        query = query.where(engineering_operations.c.project_id == project_id)
    return db.execute(query).mappings().one_or_none()


def register_operation(
    db: Connection, *, operation_id: str, project_id: str, kind: str, owner_kind: str, owner_id: str,
    command_id: str, request_digest: str, record_id: str, authorization_action: str, input_version: str,
    task_id: str | None = None, control_revision: int | None = None,
) -> bool:
    """随受理事务登记一次。只有归属任务的操作受任务控制，其他操作的 task_id 仅供追溯。"""
    require_transaction(db)
    values = dict(
        operation_id=operation_id, project_id=project_id, kind=kind, owner_kind=owner_kind,
        owner_id=owner_id, command_id=command_id, request_digest=request_digest, record_id=record_id,
        authorization_action=authorization_action, input_version=input_version,
        task_id=task_id, control_revision=control_revision,
    )
    inserted = db.scalar(insert(engineering_operations).values(**values)
        .on_conflict_do_nothing(index_elements=["operation_id"]).returning(engineering_operations.c.operation_id))
    if inserted is not None:
        return True
    previous = read_operation(db, operation_id)
    if any(previous[key] != value for key, value in values.items()):
        raise TaskBoundaryError("operation_identity_conflict")
    return False
