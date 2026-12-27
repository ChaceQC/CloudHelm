"""合并队列测试夹具：创建队列应用并构造应用中的受理状态。"""

from database.commands import save_result
from database.uow import UnitOfWork
from modules.bootstrap_hooks import register_all_hooks
from modules.tasks.command_support import update_task

register_all_hooks()
from modules.integration.merge_queue import MergeQueueApplication, dispatch_merge
from modules.integration.merge_records import save_entry
from modules.workflow.engineering_enqueuers import engineering_enqueuer
from packages.contracts.integration.merge_queue import AdvanceMergeRequest
from tests.fixtures.hub import guard


def queue_for(hub):
    return MergeQueueApplication(hub.api.normal, hub.api.control,
        enqueue_operation=engineering_enqueuer(hub.client, "integration"))


def seed_applying(hub, queue, entry):
    """只构造中断前的受理状态。临时库内没有验收报告或人工审查。"""
    request = AdvanceMergeRequest(**guard(hub.tasks.query(hub.actor, entry.task_id)),
                                  action="merge", attempt_id=entry.attempt_id)
    with UnitOfWork(queue.engine) as uow:
        context, previous = queue._prepare(uow, hub.actor, entry.task_id, request, "drill-apply", entry.entry_id)
        assert previous is None and entry.state == "awaiting_evidence"
        update_task(context)
        command = context.envelope
        applying = save_entry(uow.connection, entry, version=context.task["version"],
                              state="applying", apply_command_id=command.command_id)
        save_result(uow.connection, command, applying, status_code=202, authorization=context.authorization.envelope)
        dispatch_merge(uow, queue.enqueue_operation, applying, "apply", command)
