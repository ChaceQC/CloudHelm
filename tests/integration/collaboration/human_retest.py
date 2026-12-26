"""DEV-03、DEV-04。合入后由测试账号要求修改同一行，再次合入并复测通过。"""

import json
import os
from tempfile import TemporaryDirectory
import time
from unittest.mock import patch

from sqlalchemy import select

from modules.collaboration.rework import ReworkApplication
from modules.collaboration.tables import task_completion_reports
from modules.integration.human_tests import HumanTestApplication
from modules.integration.merge_tables import merge_queue
from modules.sandboxes.preview_profiles import describe_preview_profile
from modules.sync.tables import event_log
from modules.workflow.tables import autopilot_jobs
from modules.workspaces.tables import workspaces
from packages.contracts.integration.human_tests import (
    HumanTestConclusionRequest,
    HumanTestFeedback,
    StartHumanTestRequest,
)
from packages.contracts.integration.merge_queue import MergeQueueEntry
from packages.contracts.integration.verification import VerificationReport
from tests.integration.collaboration import autopilot_development as development_check
from tests.integration.collaboration.autopilot_development import LOCATION, PAGE, _submit, _wait, _worker
from tests.fixtures.samples.__main__ import git
from tests.fixtures.hub import guard, isolated_hub, services
from tests.fixtures.agent_mock import FastDevRouter, _extract_round_state, _sse_tool_call, _task_debug

FIRST = f"<h1>观星手册</h1><p>{LOCATION}</p>"
REVISED = f"<h1>观星手册 · 选址指南</h1><p>{LOCATION}</p>"
FEEDBACK = "请把首页标题改成“观星手册 · 选址指南”，保留原有观测地点。"


class RetestDeveloper(FastDevRouter):
    def respond(self, request):
        body = json.loads(request.content)
        context, results = _extract_round_state(body["messages"])
        if not results or results[-1][0] != "workspace_read_file":
            return super().respond(request)

        page = results[-1][1]
        status = dict(results)["workspace_status"]
        binding = status["binding"]
        revise = FEEDBACK in (context.get("human_guidance") or {}).get("message", "")
        return _sse_tool_call(body["model"], self._next_id("edit"), "workspace_apply_patch", {
            "workspace_id": binding["workspace_id"], "path": PAGE,
            "expected_workspace_revision": binding["workspace_revision"],
            "expected_write_generation": binding["write_generation"],
            "expected_manifest_digest": status["manifest_digest"], "expected_file_digest": page["digest"],
            "old_text": FIRST if revise else next(line.strip() for line in page["content"].splitlines() if "<h1>" in line),
            "new_text": REVISED if revise else FIRST,
        })


def _wait_review(hub, task_id, round_no):
    # 上一轮等待人工测试的记录还在，按本次合入的命令编号找对应的等待结果。
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        with hub.api.control.connect() as db:
            entries = db.scalars(select(merge_queue.c.record_json).where(
                merge_queue.c.task_id == task_id, merge_queue.c.state == "merged",
            ).order_by(merge_queue.c.position)).all()
            jobs = db.execute(select(autopilot_jobs.c.source_command_id, autopilot_jobs.c.state,
                autopilot_jobs.c.reason_code).where(autopilot_jobs.c.subject_id == task_id)).all()
        if any(job.state == "failed" or (job.state == "waiting_user" and job.reason_code != "human_test_required")
               for job in jobs):
            break
        if len(entries) == round_no:
            entry = MergeQueueEntry.model_validate(entries[-1])
            if (entry.apply_command_id, "waiting_user", "human_test_required") in jobs:
                return entry
        time.sleep(0.2)
    raise AssertionError(_task_debug(hub.api.control, task_id))


def _review(hub, tests, task_id, bare, round_no, base, expected, feedback=None):
    entry = _wait_review(hub, task_id, round_no)
    task = hub.tasks.query(hub.actor, task_id)
    assert task.state == "active" and task.completion_report_id is None
    assert task.attention is not None and task.attention.kind == "human_test", {
        "round": round_no, "attention": task.attention,
        "blockers": [blocker.code for blocker in task.blockers],
        "work_items": [item.state for item in task.work_items],
    }
    assert task.declaration.target_branch == entry.source.target_branch == "refs/heads/delivery"
    with hub.api.control.connect() as db:
        assert db.scalar(select(task_completion_reports.c.report_id)) is None
        report = VerificationReport.model_validate(db.scalars(select(event_log.c.payload).where(
            event_log.c.event_type == "verification.reported", event_log.c.event_id == entry.verification_report_id,
        )).one())
        profile = describe_preview_profile(db, report)
    assert report.evidence.result == "passed" and "site.home" in report.passed_check_ids
    commit = git(bare, "rev-parse", task.declaration.target_branch)
    candidate = entry.candidate
    assert report.source_ref.revision == commit
    assert git(bare, "rev-parse", commit + "^1") == base
    assert git(bare, "rev-parse", commit + "^2") == candidate.candidate_commit
    assert git(bare, "rev-parse", candidate.candidate_commit + "^") == candidate.parent_commit == base
    assert candidate.binding.base_commit == base
    title, = (line.strip() for line in git(bare, "show", f"{commit}:{PAGE}").splitlines() if "<h1>" in line)
    assert title == expected
    request = StartHumanTestRequest(**guard(task), tester_id=hub.actor.principal.subject_id,
        candidate_id=report.candidate_id, test_config_ref=profile.test_config_ref, dataset_ref=profile.dataset_ref)
    session = tests.start(hub.actor, task_id, request, idempotency_key=f"start-{round_no}").session
    assert session.state == "awaiting_human" and session.verification_report_id == report.report_id
    assert report.source_ref in session.input_set.references
    assert session.final_input_set_ref == report.evidence.input_set_ref
    decision = HumanTestConclusionRequest(**guard(hub.tasks.query(hub.actor, task_id)),
        expected_session_revision=session.revision, conclusion="changes_requested" if feedback else "passed",
        feedback=feedback)
    result = tests.conclude(hub.actor, session.session_id, decision, idempotency_key=f"conclude-{round_no}")
    assert result.session.conclusion.concluded_by == hub.actor.principal
    assert result.session.conclusion.conclusion == decision.conclusion
    return candidate, report, session.session_id


def check(fixture, hub):
    created, bare = _submit(hub, human=True)
    task_id = created.task.task_id
    source = hub.tasks.query(hub.actor, task_id).declaration.source_ref
    assert git(bare, "rev-parse", "delivery") == source.revision == git(bare, "rev-parse", "main")
    tests = HumanTestApplication(hub.api.normal, hub.api.control, prepare=None, readiness=None, stop=None,
        can_renew=None, create_repair=None, preview_blocker=None, client=hub.client)
    with patch.object(development_check, "SiteDeveloper", RetestDeveloper), _worker(fixture, hub):
        original, first, rejected = _review(hub, tests, task_id, bare, 1, source.revision, FIRST,
                                            HumanTestFeedback(summary=FEEDBACK))
        revised, second, passed = _review(hub, tests, task_id, bare, 2, first.source_ref.revision, REVISED)
        _wait(hub, task_id)

    assert rejected != passed and first.report_id != second.report_id
    assert first.source_ref.revision != second.source_ref.revision
    assert first.asset_bundle_digest == second.asset_bundle_digest
    assert original.binding.workspace_id != revised.binding.workspace_id
    with hub.api.control.connect() as db:
        assert set(db.execute(select(workspaces.c.workspace_id, workspaces.c.base_commit).where(
            workspaces.c.task_id == task_id))) == {
                (original.binding.workspace_id, source.revision), (revised.binding.workspace_id, first.source_ref.revision),
            }
        assert db.scalars(select(merge_queue.c.state).order_by(merge_queue.c.position)).all() == ["merged", "merged"]
        report_id = db.scalars(select(task_completion_reports.c.report_id)).one()
    issue, = ReworkApplication(hub.api.control).query(hub.actor, task_id)
    assert issue["source_kind"] == "human_test" and issue["source_id"] == rejected
    assert issue["candidate_commit"] == first.source_ref.revision and issue["state"] == "resolved"
    assert issue["resolution"]["verification_report_id"] == second.report_id
    assert issue["resolution"]["human_test_session_id"] == passed
    task = hub.tasks.query(hub.actor, task_id)
    report = hub.tasks.report(hub.actor, task_id)
    assert task.state == "completed" and task.completion_report_id == report_id == report.report_id
    assert task.declaration.source_ref == source and git(bare, "rev-parse", "main") == source.revision
    assert report.basis.integrated_source_ref == second.source_ref
    assert report.basis.input_set_ref == second.evidence.input_set_ref
    fact = report.basis.human_test
    assert fact.session_id == passed and fact.conclusion == "passed" and fact.authorized_human_conclusion
    print("测试账号退回后从受测提交新建工作区，修改同一行并再次合入 delivery，复测通过后只生成一份完成报告。")
    print("两轮受测提交", first.source_ref.revision, second.source_ref.revision)


if __name__ == "__main__":
    with TemporaryDirectory(prefix="ch-human-retest-") as root, patch.dict(os.environ, CLOUDHELM_STATE_ROOT=root):
        with isolated_hub() as source, services(*source) as hub:
            check(source[0], hub)
