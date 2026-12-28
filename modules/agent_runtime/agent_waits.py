"""操作结果写入后，用原会话启动一次续跑。"""

from sqlalchemy import select, update

from database.uow import require_transaction
from modules.agent_runtime.operation_tables import agent_operation_waits
from modules.agent_runtime.session_store import bind_wait_continuation_run_in_uow
from modules.agent_runtime.tables import agent_runs
from modules.common.errors import TaskBoundaryError
from modules.tasks.store import set_wait_resume_blocked_reason_in_uow
from modules.tasks.tables import task_wait_conditions
from modules.tasks.wait_conditions import finish_wait
from modules.common.errors import IdentityError
from packages.contracts.agent.runtime import RuntimeStartRequest


def has_open_agent_wait(connection, task_id: str, work_item_id: str | None = None) -> bool:
    wait, condition = agent_operation_waits.c, task_wait_conditions.c
    query = select(wait.wait_condition_id).join(task_wait_conditions).where(
        condition.task_id == task_id, condition.state != "closed", wait.continuation_run_id.is_(None),
    )
    if work_item_id is not None:
        query = query.join(agent_runs, agent_runs.c.run_id == wait.from_run_id).where(
            agent_runs.c.start_json["context"]["work_item_id"].astext == work_item_id,
        )
    return connection.scalar(query.limit(1)) is not None


def resume_ready_waits_in_uow(uow, client, session_id, *,
                              engineering_registration=None, preview_installation=None, subagent_bridge=None):
    from modules.agent_runtime.operations import operation_payload_digest, read_wait_result_in_uow
    from modules.agent_runtime.registration import enqueue_wait_continuation_in_uow

    require_transaction(uow.connection)
    wait, condition = agent_operation_waits.c, task_wait_conditions.c
    waits = uow.connection.execute(select(agent_operation_waits, condition.resume_blocked_reason)
        .join(task_wait_conditions).where(
            wait.session_id == session_id, wait.continuation_run_id.is_(None), condition.state == "waiting",
        ).order_by(wait.wait_condition_id)).mappings().all()
    for pending in waits:
        wait_id = pending["wait_condition_id"]
        try:
            with uow.connection.begin_nested():
                run = uow.connection.execute(select(agent_runs).where(
                    agent_runs.c.run_id == pending["from_run_id"],
                )).mappings().one()
                request = RuntimeStartRequest.model_validate(run["start_json"])
                result = read_wait_result_in_uow(
                    uow, run, request, pending["operation_id"], subagent_bridge=subagent_bridge,
                )
                if result is None:
                    continue
                continuation = enqueue_wait_continuation_in_uow(
                    uow, client, pending, run, request, operation_payload_digest({pending["tool_call_id"]: result}),
                    engineering_registration=engineering_registration, preview_installation=preview_installation,
                )
                if continuation is None:
                    return None
                bind_wait_continuation_run_in_uow(
                    uow.connection,
                    wait_condition_id=wait_id,
                    continuation_run_id=continuation,
                )
                finish_wait(uow.connection, wait_id)
                return continuation
        except (IdentityError, TaskBoundaryError) as error:
            if pending["resume_blocked_reason"] != error.code:
                set_wait_resume_blocked_reason_in_uow(uow.connection, wait_id, error.code)
    return None


def notify_operation_in_uow(uow, client, operation_id, *, engineering_registration=None, preview_installation=None):
    require_transaction(uow.connection)
    wait = agent_operation_waits.c
    sessions = uow.connection.scalars(select(wait.session_id).join(task_wait_conditions).where(
        wait.operation_id == operation_id, wait.continuation_run_id.is_(None),
        task_wait_conditions.c.state == "waiting",
    ).distinct()).all()
    for session_id in sessions:
        resume_ready_waits_in_uow(uow, client, session_id, engineering_registration=engineering_registration,
                                  preview_installation=preview_installation)


def resume_task_waits_in_uow(uow, client, task_id: str, *, engineering_registration, preview_installation):
    wait, condition = agent_operation_waits.c, task_wait_conditions.c
    sessions = uow.connection.scalars(select(wait.session_id).join(task_wait_conditions).where(
        condition.task_id == task_id, condition.state == "waiting", wait.continuation_run_id.is_(None),
    ).distinct()).all()
    resumed = [resume_ready_waits_in_uow(
        uow, client, session_id, engineering_registration=engineering_registration,
        preview_installation=preview_installation,
    ) for session_id in sessions]
    if any(resumed):
        return "agent_wait_continuation_queued"
    return uow.connection.scalar(select(condition.resume_blocked_reason).where(
        condition.task_id == task_id, condition.state == "waiting", condition.resume_blocked_reason.is_not(None),
    ).order_by(condition.wait_condition_id).limit(1))
