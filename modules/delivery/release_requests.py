"""完成开发时登记本次交付。需要推送的项目由 Git 结果唤醒发布。"""

from sqlalchemy import or_, select

from modules.collaboration.autopilot import enqueue_autopilot
from modules.collaboration.tables import task_completion_reports, tasks
from modules.integration.merge_tables import merge_queue
from modules.projects.source_push import PUSH_ACCEPTED_EVENT, PUSH_FINISHED_EVENT
from modules.projects.tables import project_deliveries
from modules.sync.events import append_event
from modules.sync.tables import event_log
from packages.contracts.p0.decision_common import Contract, Identifier
from packages.contracts.p1.workspace_git import GitObjectId


class DevelopmentResult(Contract):
    task_id: Identifier
    completion_report_id: Identifier
    attempt_id: Identifier
    integrated_commit: GitObjectId
    wait_for_push: bool


def _enqueue_release(uow, client, task_id, command_id):
    enqueue_autopilot(uow, client, "task.after_completed", task_id, command_id, f"auto-after-completed-{task_id}")


def record_development_result(uow, client, task, command_id):
    db, task_id = uow.connection, task["task_id"]
    d, m, r = project_deliveries.c, merge_queue.c, task_completion_reports.c
    row = db.execute(select(
        d.delivery_id, d.policy_json["release"].astext.label("policy"), d.source_id, d.target_branch,
        m.record_json["attempt_id"].astext.label("attempt"),
        r.report_json["basis"]["integrated_source_ref"]["revision"].astext.label("commit"),
    ).select_from(project_deliveries.join(merge_queue, m.task_id == d.task_id)
                  .join(task_completion_reports, r.task_id == d.task_id)).where(
        d.task_id == task_id, m.state == "merged",
    ).order_by(m.position.desc()).limit(1)).one_or_none()
    if row is None:
        return
    result = DevelopmentResult(
        task_id=task_id, completion_report_id=task["completion_report_id"], attempt_id=row.attempt,
        integrated_commit=row.commit, wait_for_push=row.policy == "after_push",
    )
    append_event(db, command_id=command_id, project_id=task["project_id"], aggregate_kind="delivery",
                 aggregate_id=row.delivery_id, aggregate_version=1, schema_version="development-result-r1",
                 event_type="delivery.development_completed" if row.policy == "manual" else "delivery.release_requested",
                 payload=result)
    if row.policy == "manual":
        return
    if result.wait_for_push:
        # 推送可能在人工测试期间就已经成功。
        accepted, finished = event_log.alias("accepted"), event_log.alias("finished")
        intent = accepted.c.payload
        pushed = db.scalar(select(finished.c.event_id).join_from(
            accepted, finished, finished.c.aggregate_id == accepted.c.aggregate_id,
        ).where(
            accepted.c.project_id == task["project_id"], accepted.c.event_type == PUSH_ACCEPTED_EVENT,
            intent["project_destination"].as_boolean(), intent["source"]["source_id"].astext == row.source_id,
            intent["source_branch"].astext == row.target_branch, intent["source_commit"].astext == row.commit,
            or_(intent["attempt_id"].astext == row.attempt, intent["trigger"].astext == "manual"),
            finished.c.event_type == PUSH_FINISHED_EVENT, finished.c.payload["pushed_commit"].astext == row.commit,
        ).limit(1))
        if not pushed:
            return
    _enqueue_release(uow, client, task_id, command_id)


def resume_after_push_in_uow(uow, client, *, project_id, source_id, source_commit, target_branch, attempt_id):
    # 与完成命令按同一任务串行处理。无论哪个结果先到，后提交的一方都能看到前一个结果。
    m, d, t, e = merge_queue.c, project_deliveries.c, tasks.c, event_log.c
    attempt = m.record_json["attempt_id"].astext
    matches = select(t.task_id, t.state, d.delivery_id, attempt.label("attempt")).select_from(
        tasks.join(project_deliveries, d.task_id == t.task_id).join(merge_queue, m.task_id == t.task_id)
        .join(event_log, e.event_id == attempt)
    ).where(
        d.project_id == project_id, d.source_id == source_id, d.target_branch == target_branch,
        d.policy_json["release"].astext == "after_push", m.state == "merged", t.deleted_at.is_(None),
        e.payload["snapshot"]["candidate_commit"].astext == source_commit,
    )
    if attempt_id is not None:
        matches = matches.where(attempt == attempt_id)
    for row in uow.connection.execute(matches.with_for_update(of=tasks)):
        if row.state != "completed":
            continue
        command_id = uow.connection.scalar(select(e.command_id).where(
            e.aggregate_id == row.delivery_id, e.event_type == "delivery.release_requested",
            e.payload["attempt_id"].astext == row.attempt, e.payload["integrated_commit"].astext == source_commit,
        ))
        if command_id:
            _enqueue_release(uow, client, row.task_id, command_id)
