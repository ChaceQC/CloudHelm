"""在临时 bare 仓库里合入组合候选，中断后核对原尝试。"""

import os

from sqlalchemy import select

from database.commands import save_result
from database.uow import UnitOfWork
from modules.collaboration.command_support import update_task
from modules.integration.git_merge import MergeGitStore
from modules.integration.merge_queue import MergeQueueApplication, dispatch_merge
from modules.integration.merge_records import save_entry
from modules.integration.merge_validity import pending_merges
from modules.sync.tables import event_log
from modules.workflow.engineering_enqueuers import engineering_enqueuer
from modules.workflow.tables import workflow_bindings
from packages.contracts.p2.merge_queue import AdvanceMergeRequest, EnqueueMergeRequest
from scripts.p4_sessions_fixture import guard, interrupt, isolated_hub, services
from scripts.p4_sessions_workspace import compose, engineering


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


def publish(hub):
    task, _, _ = compose(hub)
    view = hub.tasks.query(hub.actor, task)
    request = EnqueueMergeRequest(**guard(view), candidate_id=view.latest_composition.candidate_id)
    queue = queue_for(hub)
    entry = queue.enqueue(hub.actor, task, request, idempotency_key="enqueue")
    with engineering(hub) as worker:
        result = worker.merge_operation("merge-prepare-" + entry.attempt_id)
        assert result["state"] == "awaiting_evidence"
        prepared = queue.query(hub.actor, entry.entry_id)
        attempt = prepared.attempt
        commit = attempt.snapshot.candidate_commit
        assert attempt.candidate_commit == view.latest_composition.candidate_commit
        assert commit not in (attempt.base_commit, attempt.candidate_commit)
        seed_applying(hub, queue, prepared.entry)
        with worker.registry.admit(0) as storage, worker._git(storage, entry.project_id) as git:
            store = MergeGitStore(git)
            assert store.current_tip(entry.source) == attempt.base_commit
            outcome = store.apply(entry.source, entry.attempt_id, attempt.base_commit, commit)
            assert outcome == "merged"
            # 返回后夹具立即 SIGKILL，Hub 尚未登记合入结果。
            return task, entry.entry_id, entry.attempt_id, commit


def branch_state(worker, entry, commit):
    with worker.registry.admit(0) as storage, worker._git(storage, entry.project_id) as git:
        store = MergeGitStore(git)
        recorded = store.query(entry.source, entry.attempt_id)
        assert recorded.apply_state == "applied" and recorded.integrated_commit == commit
        assert store.current_tip(entry.source) == commit
        with git.integration_repository(entry.source) as directory:
            ref = os.stat(entry.source.target_branch, dir_fd=directory)
            return ref.st_ino, ref.st_mtime_ns


def recover(hub, task, entry_id, attempt_id, commit):
    queue = queue_for(hub)
    before = queue.query(hub.actor, entry_id)
    assert before.entry.state == "applying" and before.entry.attempt_id == attempt_id
    assert before.attempt.snapshot.candidate_commit == commit
    events = select(event_log.c.event_id).where(
        event_log.c.aggregate_id == entry_id, event_log.c.event_type == "integration.merged")
    with hub.api.normal.connect() as db:
        assert db.scalar(events) is None
    with engineering(hub) as worker:
        original = branch_state(worker, before.entry, commit)
        request = AdvanceMergeRequest(**guard(hub.tasks.query(hub.actor, task)), action="reconcile",
                                      attempt_id=attempt_id)
        queue.advance(hub.actor, entry_id, request, idempotency_key="reconcile")
        with hub.api.normal.connect() as db:
            operation = db.scalars(select(workflow_bindings.c.business_id).where(
                workflow_bindings.c.business_id.startswith("merge-reconcile-"))).one()
        assert operation.endswith("-" + attempt_id)
        assert worker.merge_operation(operation)["state"] == "merged"
        # 同一条核对消息和原合入消息都可能再次送达。
        for duplicate in (operation, "merge-apply-" + attempt_id):
            assert worker.merge_operation(duplicate) == {"entry_id": entry_id, "state": "merged"}
        assert branch_state(worker, before.entry, commit) == original
    result = queue.query(hub.actor, entry_id)
    assert result.entry.state == "merged" and result.attempt == before.attempt
    assert result.review is None and result.entry.verification_report_id is None
    assert not queue.list(hub.actor, result.entry.project_id)
    with hub.api.normal.connect() as db:
        assert not pending_merges(db, task)
        assert db.scalars(events).one() == "merge-completed-" + attempt_id
    print("原尝试已登记。重复核对、重送合入后，分支引用未重写，合入事件共 1 条。")


if __name__ == "__main__":
    with isolated_hub(port=55553) as source:
        print("临时项目", source[0].project_name, flush=True)
        saved, report = interrupt(source, publish)
        task, entry, attempt, commit = saved
        assert {"task_id": task, "operation_id": entry, "state": "unknown"} in report["blockers"]["operations"]
        assert any(row["business_id"] == "merge-apply-" + attempt and row["state"] == "ENQUEUED"
                   for row in report["workflows"])
        print("中断后，Hub 待核对", entry, attempt, "Git 提交", commit, flush=True)
        with services(*source) as hub:
            recover(hub, *saved)
