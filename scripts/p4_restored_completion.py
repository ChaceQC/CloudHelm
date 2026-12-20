"""比较已完成任务在备份前和恢复后的事件与工作流，排除重派。"""

from dbos import DBOSClient
from sqlalchemy import Engine, select

from modules.agent_runtime.tables import agent_runs, agent_sessions
from modules.sync.tables import event_log
from modules.workflow.tables import workflow_bindings
from modules.workflow.version import INITIAL_WORKFLOW
from packages.contracts.p0.task_control_contracts import TaskCompletionReport
from scripts.p4_completed_task import check_completed_task


def completion_history(engine: Engine, client: DBOSClient, report: TaskCompletionReport):
    """停写后读取一次，恢复和每次 Worker 退出后再次读取并比较返回值。"""
    check_completed_task(engine, report)
    task_id = report.task_id
    event, binding = event_log.c, workflow_bindings.c
    with engine.connect() as db:
        events = db.execute(select(event.event_id, event.event_type, event.aggregate_version, event.command_id)
            .where(event.aggregate_kind == "task", event.aggregate_id == task_id)
            .order_by(event.aggregate_version, event.event_id)).all()
        initial, = db.scalars(select(binding.workflow_id).where(
            binding.business_kind == "task", binding.business_id == task_id))
        runs = select(agent_runs.c.workflow_id).join(agent_sessions).where(agent_sessions.c.task_id == task_id)
        ids = [initial, *db.scalars(runs)]
    workflows = client.list_workflows(workflow_ids=ids, load_input=False, load_output=False)
    assert {item.workflow_id for item in workflows} == set(ids)
    started = next(item for item in workflows if item.workflow_id == initial)
    assert started.name == INITIAL_WORKFLOW and started.status == "SUCCESS"
    assert all(item.status in {"SUCCESS", "CANCELLED"} for item in workflows)
    return events, {item.workflow_id: (item.status, item.updated_at) for item in workflows}
