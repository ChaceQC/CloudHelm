"""在便签项目合入后确认工作项，分两步演练备份前后的任务完成。"""

from pathlib import Path

from sqlalchemy import Engine, select

from modules.collaboration.facts import read_completion_report
from modules.collaboration.guards import read_task
from modules.integration.verification import VerificationApplication
from modules.sync.tables import event_log
from packages.contracts.p0.task_control_contracts import TaskCompletionReport
from packages.contracts.p1.task_requests import AcceptWorkItemResultRequest, CompleteTaskRequest
from packages.contracts.p1.task_results import TaskView
from packages.contracts.p2.verification import AcceptVerificationRequest, VerificationView
from scripts.p4_release_project import guard


def accept_items(task, ids: dict[str, str], view: VerificationView) -> TaskView:
    """用已合入提交的正式验收报告确认本次开发和集成工作项。"""
    app, actor, tid = task.app, task.actor, task.task_id
    current = app.query(actor, tid)
    candidates = ids | {"integration": current.latest_composition.candidate_id}
    items = {item.assignment.key: item for item in current.work_items}
    assert items.keys() == candidates.keys() == set(task.version.paths) | {"integration"}
    versions = guard(current)
    report = view.report
    verification = VerificationApplication(task.pools.normal, task.pools.control, Path.cwd())
    selected = verification.accept(actor, tid, AcceptVerificationRequest(
        **versions, report_id=report.report_id), idempotency_key="p4-select-report")
    versions["expected_version"] = selected.version
    for key, candidate_id in candidates.items():
        item = items[key]
        request = AcceptWorkItemResultRequest(**versions, work_item_id=item.work_item_id,
            expected_work_item_revision=item.revision, expected_candidate_id=candidate_id,
            report_id=report.report_id, input_set_ref=report.evidence.input_set_ref)
        result = app.accept_work_item(actor, tid, request, idempotency_key="p4-accept-" + key)
        assert result.status_code == 200 and result.body.outcome == "work_item_accepted", result.body.code
        versions["expected_version"] = result.body.version
    ready = app.query(actor, tid)
    assert ready.state == "active" and ready.completion_report_id is None
    assert all(item.state == "accepted" and item.accepted_input_set_ref == report.evidence.input_set_ref
               for item in ready.work_items)
    return ready


def complete_task(task) -> TaskCompletionReport:
    """从原库读取当前版本，提交完成命令并取回只读报告。"""
    app, actor, tid = task.app, task.actor, task.task_id
    request = CompleteTaskRequest(**guard(app.query(actor, tid)))
    result = app.complete(actor, tid, request, idempotency_key="p4-complete")
    assert result.status_code == 200 and result.body.outcome == "completed", (result.body.code, result.body.blockers)
    report = app.report(actor, tid)
    assert report.report_id == result.body.completion_report_id
    assert report.completion_command.envelope.command_id == result.body.command_id
    human = report.basis.human_test
    assert human.policy_current and not human.is_completion_gate and human.conclusion is None
    check_completed_task(task.pools.normal, report)
    return report


def check_completed_task(engine: Engine, report: TaskCompletionReport) -> None:
    """在原库或完成后备份的还原库中核对任务、整份报告和唯一的完成事件。"""
    with engine.begin() as db:
        task = read_task(db, report.task_id)
        assert task["state"] == "completed" and task["ordinary_progress_closed"]
        assert task["version"] == report.committed_version
        assert task["control_revision"] == report.committed_control_revision
        assert task["input_validity_revision"] == report.basis.input_validity_revision
        assert read_completion_report(db, task) == report
        event = event_log.c
        completed = db.execute(select(event.command_id, event.aggregate_version,
            event.payload["result"]["completion_report_id"].astext).where(
            event.aggregate_kind == "task", event.aggregate_id == report.task_id,
            event.event_type == "task.completed")).one()
        assert completed == (report.completion_command.envelope.command_id, report.committed_version, report.report_id)
