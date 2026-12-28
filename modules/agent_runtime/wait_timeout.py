"""记录带截止时间等待条件的首次超时，保留原等待供后续结果唤醒。"""

from sqlalchemy import func, select, update
from sqlalchemy.engine import Engine

from database.uow import UnitOfWork
from modules.tasks.tables import task_wait_conditions, tasks
from .operation_tables import agent_operation_waits


def mark_reply_timeouts(engine: Engine) -> int:
    wait, condition, task = agent_operation_waits.c, task_wait_conditions.c, tasks.c
    pending = (
        wait.reply_deadline.is_not(None),
        wait.timed_out_at.is_(None),
        wait.continuation_run_id.is_(None),
    )
    due = (
        select(wait.wait_condition_id)
        .select_from(agent_operation_waits.join(task_wait_conditions).join(tasks))
        .where(
            *pending,
            wait.reply_deadline <= func.statement_timestamp(),
            condition.state == "waiting",
            task.state.in_(("active", "paused", "waiting_input")),
            task.deleted_at.is_(None),
            task.ordinary_progress_closed.is_(False),
            task.control_revision == wait.control_revision,
            task.input_validity_revision == wait.input_validity_revision,
        )
        .order_by(wait.reply_deadline, wait.wait_condition_id)
        .limit(32)
        .with_for_update(of=tasks, skip_locked=True)
    )
    with UnitOfWork(engine) as uow:
        ids = uow.connection.scalars(due).all()
        if not ids:
            return 0
        return uow.connection.execute(
            update(agent_operation_waits)
            .where(wait.wait_condition_id.in_(ids), *pending)
            .values(timed_out_at=func.statement_timestamp())
        ).rowcount
