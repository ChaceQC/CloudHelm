"""登记任务在等什么，以及等到结果后能否继续。"""

from sqlalchemy import insert, update

from modules.collaboration.tables import task_wait_conditions


def open_wait(connection, task_id: str, wait_id: str, input_set_key: str) -> None:
    connection.execute(insert(task_wait_conditions).values(
        wait_condition_id=wait_id, task_id=task_id, required_for_completion=False, input_set_key=input_set_key,
    ))


def finish_wait(connection, wait_id: str, *, evidence_key: str | None = None) -> None:
    connection.execute(update(task_wait_conditions).where(
        task_wait_conditions.c.wait_condition_id == wait_id, task_wait_conditions.c.state == "waiting",
    ).values(state="satisfied" if evidence_key is not None else "closed",
             conclusion_evidence_key=evidence_key, resume_blocked_reason=None))
