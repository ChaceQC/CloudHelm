"""执行源码操作，并按原操作编号核对推送结果。"""

from datetime import datetime

from dbos import DBOS, WorkflowSerializationFormat
from sqlalchemy import select

from modules.sync.tables import event_log
from modules.workflow.preflight import PUSH_RECONCILIATION_WORKFLOW

_engineering = None


@DBOS.step(name="projects.source_import.apply.v1", retries_allowed=False)
def _source_import_step(operation_id: str):
    if _engineering is None:
        raise RuntimeError("source_workflow_not_configured")
    return _engineering.source_import(operation_id)


@DBOS.workflow(name="projects.source_import.v1", serialization_type=WorkflowSerializationFormat.PORTABLE,
               max_recovery_attempts=3)
def source_import(operation_id: str):
    return _source_import_step(operation_id)


def reconcile_pending_push(engineering, scheduled_at: datetime):
    from modules.projects.source_push import PUSH_FINISHED_EVENT, PUSH_UNKNOWN_EVENT, execute_source_push

    pending, finished = event_log.c, event_log.alias("finished").c
    with engineering.engine.connect() as db:
        operations = db.scalars(select(pending.aggregate_id).where(
            pending.event_type == PUSH_UNKNOWN_EVENT,
            ~select(finished.event_id).where(
                finished.event_type == PUSH_FINISHED_EVENT, finished.aggregate_id == pending.aggregate_id,
            ).exists(),
        ).order_by(pending.created_at, pending.aggregate_id)).all()
    if not operations:
        return
    # 每分钟轮到一个结果不明的操作。只查远端引用，单次查询最多 30 秒。
    index = int(scheduled_at.timestamp() // 60) % len(operations)
    return execute_source_push(engineering, operations[index])


@DBOS.step(name="projects.reconcile_push.query.v1", retries_allowed=False)
def _query_remote(scheduled_at: datetime):
    return reconcile_pending_push(_engineering, scheduled_at)


@DBOS.workflow(name=PUSH_RECONCILIATION_WORKFLOW, serialization_type=WorkflowSerializationFormat.PORTABLE,
               max_recovery_attempts=3)
def reconcile_push(scheduled_at: datetime, context):
    return _query_remote(scheduled_at)


def register_source_workflows(engineering):
    global _engineering
    _engineering = engineering
