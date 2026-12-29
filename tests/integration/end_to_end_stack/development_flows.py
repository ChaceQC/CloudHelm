"""研发协作端到端验证：无部署目标非默认分支流式暂停恢复，以及主会话动态子 Agent 合并、接管交还与返工复测。"""

from __future__ import annotations

from contextlib import ExitStack
import json, os, threading, time
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from sqlalchemy import func, select

from modules.agent_runtime.registration import read_agent_workspace
from modules.agent_runtime.subagents import SubagentGateway
from modules.agent_runtime.tables import agent_runs, agent_sessions
from modules.collaboration.application import TaskApplication
from modules.common.errors import TaskBoundaryError
from modules.collaboration.rework import ReworkApplication
from modules.tasks.tables import task_completion_reports, tasks as tasks_tbl
from modules.delivery.deployment_tables import deployment_plans
from modules.integration import final_verification
from modules.orchestration.integration_handlers import register_integration_autopilot_handlers
from modules.integration.check_execution import execute_check
from modules.integration.human_tests import HumanTestApplication
from modules.integration.product_checks import last_check
from modules.projects.commands import ProjectApplication
from modules.orchestration.deployment_adoption import create_project_task
from modules.projects.tables import projects
from modules.repositories.tables import repositories
from modules.builds.preview_profiles import describe_preview_profile
from modules.sync.tables import event_log
from modules.workflow.autopilot import AutopilotRuntime, run_autopilot_job
from modules.workflow.tables import autopilot_jobs
from modules.common.git_objects import managed_repository_slot
from modules.workspaces.tables import workspaces as workspaces_tbl
from packages.contracts.agent.sessions import StartTaskAgentRequest, StopAgentSessionRequest
from packages.contracts.agent.subagents import AgentIntegrateRequest, AgentSpawnRequest
from packages.contracts.integration.human_tests import HumanTestConclusionRequest, HumanTestFeedback, StartHumanTestRequest
from packages.contracts.integration.merge_queue import EnqueueMergeRequest
from packages.contracts.integration.verification import VerificationReport
from packages.contracts.projects.settings import DeliveryPolicy, ProjectAutomationSettings, UpdateProjectAutomationRequest
from packages.contracts.tasks.requests import CompleteTaskRequest, PauseTaskRequest, ResumeTaskRequest
from packages.contracts.tasks.rework import ResolveReworkRequest
from packages.contracts.workspaces.git import RegisteredGitSource
from packages.contracts.workspaces.handoffs import WorkspaceHandoffInputConfirmationRequest, WorkspaceHandoffRequest
from packages.contracts.workspaces.requests import MaterializeWorkspaceRequest, SubmitWorkspaceCandidateRequest
from tests.fixtures.agent_mock import _task_debug
from tests.fixtures.hub import guard, isolated_hub, services
from tests.fixtures.merge_queue import queue_for
from tests.fixtures.samples.__main__ import git
import tests.fixtures.task_project as task_fixture
from tests.fixtures.task_project import PROJECT, task_project
from tests.fixtures.workspace import edit, engineering, execute, status, workspace_guard
from tests.integration.collaboration.autopilot_development import LOCATION, PAGE, _serve_site, _start_site
from tests.integration.previews.preview_modes_and_review import _fast_build
from ._harness import pick_free_port
from ._helpers import (
    StreamingPauseRouter, count_task_active_runs, count_task_text_chunks,
    make_result, start_mock_dev_worker, utc_now_iso, wait_until,
)

EDITION, APP_JS = "site/src/edition.js", "site/src/app.js"
FIRST_H1 = f"<h1>观星手册</h1><p>{LOCATION}</p>"
REVISED_H1 = f"<h1>观星手册 · 返工终版</h1><p>{LOCATION}</p>"


def _setup_scenario_a_task(hub, op_ids: list[str]):
    with patch.object(task_fixture, "start", _start_site), task_project(hub) as body:
        with hub.api.control.connect() as db:
            bare = hub.directory / "git" / managed_repository_slot(RegisteredGitSource.model_validate(db.scalar(select(repositories.c.source_json))))
        git(bare, "branch", "delivery", "main")
        initial_sha = git(bare, "rev-parse", "refs/heads/main")
        assert git(bare, "rev-parse", "refs/heads/delivery") == initial_sha
        upd = ProjectApplication(hub.api.normal).update_automation(
            hub.actor, PROJECT, UpdateProjectAutomationRequest(
                expected_project_revision=body.expected_project_revision,
                automation=ProjectAutomationSettings(
                    default_deployment_binding_ids=(),
                    delivery_policy=DeliveryPolicy(acceptance="required", release="manual", target_branch="delivery"),
                )), idempotency_key="scen-a-auto")
        assert upd.status_code == 200, upd.body
        created = create_project_task(hub.agents, hub.actor, PROJECT, body.model_copy(update={
            "expected_project_revision": upd.body.project.revision, "target_branch": "delivery", "writable_globs": (PAGE,), "human_test": "disabled",
        }), "scen-a-task")
    op_ids.append(created.task.command_id)
    return created.task.task_id, bare, initial_sha


def _drive_pause_and_resume_a(fixture, hub, task_id: str, init_ref, op_ids: list[str]) -> tuple[int, int]:
    pause_done, max_active = threading.Event(), [0]

    def _trigger_pause() -> None:
        res = hub.tasks.pause(hub.actor, task_id, PauseTaskRequest(**guard(hub.tasks.query(hub.actor, task_id))), idempotency_key="scen-a-pause")
        assert res.status_code == 202, res.body
        op_ids.append(res.body.command_id)
        pause_done.set()

    def _check_paused() -> bool:
        max_active[0] = max(max_active[0], count_task_active_runs(hub.api.control, task_id))
        assert max_active[0] <= 1
        if not pause_done.is_set():
            return False
        with hub.api.control.connect() as db:
            st = db.scalar(select(tasks_tbl.c.state).where(tasks_tbl.c.task_id == task_id))
            intr = db.scalar(select(func.count()).select_from(agent_runs).join(agent_sessions).where(
                agent_sessions.c.task_id == task_id, agent_runs.c.state == "interrupted"))
        return st == "paused" and int(intr or 0) >= 1

    def _check_done() -> bool:
        max_active[0] = max(max_active[0], count_task_active_runs(hub.api.control, task_id))
        assert max_active[0] <= 1
        with hub.api.control.connect() as db:
            return db.scalar(select(tasks_tbl.c.state).where(tasks_tbl.c.task_id == task_id)) == "completed"

    router = StreamingPauseRouter(page_path=PAGE, replacement_h1=FIRST_H1,
                                  count_text_chunks=lambda: count_task_text_chunks(hub.api.control, task_id), on_trigger_pause=_trigger_pause)
    with ExitStack() as worker_stack:
        start_mock_dev_worker(fixture, hub, router, worker_stack)
        wait_until(_check_paused, timeout=60.0, label="scen_a_paused", on_timeout=lambda: _task_debug(hub.api.control, task_id))
        chunks_at_pause = count_task_text_chunks(hub.api.control, task_id)
        assert chunks_at_pause >= 2, chunks_at_pause
        pv = hub.tasks.query(hub.actor, task_id)
        assert pv.state == "paused" and count_task_active_runs(hub.api.control, task_id) == 0
        assert pv.declaration.source_ref == init_ref and pv.declaration.target_branch == "refs/heads/delivery"
        resumed = hub.tasks.resume(hub.actor, task_id, ResumeTaskRequest(**guard(pv)), idempotency_key="scen-a-resume")
        assert resumed.status_code == 200, resumed.body
        op_ids.append(resumed.body.command_id)
        wait_until(_check_done, timeout=90.0, label="scen_a_completed", on_timeout=lambda: _task_debug(hub.api.control, task_id))
    return chunks_at_pause, max_active[0]


def run_dev_streaming_pause() -> dict[str, object]:
    """无部署目标 + 非默认分支 delivery + 流式输出 2 条 chunk 后中途暂停与恢复完成。"""
    started_mono, started_at, op_ids = time.monotonic(), utc_now_iso(), []
    with TemporaryDirectory(prefix="ch-e2e-dev-pause-") as root, patch.dict(os.environ, CLOUDHELM_STATE_ROOT=root):
        with isolated_hub(port=pick_free_port()) as source, services(*source) as hub:
            task_id, bare, initial_sha = _setup_scenario_a_task(hub, op_ids)
            init_ref = hub.tasks.query(hub.actor, task_id).declaration.source_ref
            chunks_at_pause, max_active = _drive_pause_and_resume_a(source[0], hub, task_id, init_ref, op_ids)
            delivery_tip, main_tip = git(bare, "rev-parse", "refs/heads/delivery"), git(bare, "rev-parse", "refs/heads/main")
            assert delivery_tip != initial_sha and main_tip == initial_sha
            with hub.api.control.connect() as db:
                plans_cnt = int(db.scalar(select(func.count()).select_from(deployment_plans)) or 0)
                bindings = db.scalar(select(projects.c.default_deployment_binding_ids).where(projects.c.project_id == PROJECT))
                reports_cnt = int(db.scalar(select(func.count()).select_from(task_completion_reports)) or 0)
            assert plans_cnt == 0 and not bindings and reports_cnt == 1
            return make_result(
                group="dev_streaming_pause", title="无部署目标 + 非默认分支 delivery 流式暂停恢复开发完成",
                started_monotonic=started_mono, started_at=started_at, operation_ids=op_ids,
                details={"task_id": task_id, "chunks_before_pause": chunks_at_pause, "max_active_runs": max_active,
                         "initial_sha": initial_sha, "delivery_tip": delivery_tip,
                         "main_tip_unchanged": main_tip == initial_sha, "deployment_plans": plans_cnt},
            )


def _freeze_ws(hub, worker, workspace_id: str, inputs, key: str, op_ids: list[str]):
    cur = status(hub, workspace_id)
    accepted = hub.spaces.submit_candidate(
        hub.actor, workspace_id,
        SubmitWorkspaceCandidateRequest(**workspace_guard(hub, cur.binding, inputs), expected_manifest_digest=cur.current_manifest_digest),
        idempotency_key=key,
    )
    assert accepted.status_code == 202, accepted.body.code
    op_ids.append(accepted.body.operation_id)
    return execute(hub, worker, accepted).snapshot


def _subagent_gateway(hub, worker) -> SubagentGateway:
    return SubagentGateway(
        hub.worker.normal,
        hub.client,
        subagent_bridge=worker.subagent_bridge(),
        stage_workspace_content=worker.stage_mutation_content,
        apply_workspace_edit=worker.apply_workspace_mutation_sync,
    )


def _start_primary_ws(hub, worker, task_id: str, inputs, tag: str, op_ids: list[str]):
    """启动或续跑主开发会话并物化当前主工作区，返回 (session_id, run_id, binding)。"""
    task = hub.tasks.query(hub.actor, task_id)
    item = next(wi for wi in task.work_items if wi.required)
    existing = next((s for s in hub.agents.summary(hub.actor, task_id).sessions if s.session_kind == "primary"), None)
    extra = {"session_id": existing.session_id, "expected_session_version": existing.version} if existing else {}
    code, run = hub.agents.start(
        hub.actor,
        task_id,
        StartTaskAgentRequest(**guard(task), work_item_id=item.work_item_id, **extra),
        idempotency_key=f"start-primary-{tag}",
    )
    assert code == 202 and run.session_id and run.run_id, run
    with hub.api.normal.connect() as db:
        binding = read_agent_workspace(db, task_id, item.work_item_id)
    assert binding is not None
    accepted = hub.spaces.materialize(
        hub.actor,
        binding.workspace_id,
        MaterializeWorkspaceRequest(**workspace_guard(hub, binding, inputs)),
        idempotency_key=f"mat-primary-{tag}",
    )
    op_ids.append(accepted.body.operation_id)
    execute(hub, worker, accepted)
    return run.session_id, run.run_id, binding


def _stop_session(hub, task_id: str, session_id: str, tag: str, reason: str) -> None:
    code, stopped = hub.agents.stop_session(
        hub.actor,
        task_id,
        session_id,
        StopAgentSessionRequest(**guard(hub.tasks.query(hub.actor, task_id)), reason=reason),
        idempotency_key=f"stop-{tag}",
    )
    assert code == 200 and stopped.state == "stopped", (code, stopped)


def _ap_runtime(hub, worker) -> AutopilotRuntime:
    return AutopilotRuntime(hub.worker.normal, hub.worker.control, hub.client,
                            tasks=TaskApplication(hub.worker.normal, hub.worker.control, hub.client),
                            engineering=worker, agent_runtime=hub.agents)


def _merge_and_verify_round(hub, worker, task_id: str, candidate_id: str, tag: str, op_ids: list[str]):
    entry = queue_for(hub).enqueue(
        hub.actor, task_id, EnqueueMergeRequest(**guard(hub.tasks.query(hub.actor, task_id)), candidate_id=candidate_id),
        idempotency_key=f"enq-{tag}",
    )
    assert worker.merge_operation("merge-prepare-" + entry.attempt_id)["state"] == "awaiting_evidence"
    ap_rt = _ap_runtime(hub, worker)

    def _run_ap(dedupe_key: str) -> str:
        with hub.api.control.connect() as db:
            wf_id = db.scalars(select(autopilot_jobs.c.workflow_id).where(autopilot_jobs.c.dedupe_key == dedupe_key)).one()
        return run_autopilot_job(hub.worker.normal, hub.worker.control, hub.client, wf_id, runtime=ap_rt)["reason_code"]

    assert _run_ap("auto-merge-prepared-" + entry.attempt_id) == "final_check_queued"
    with hub.api.control.connect() as db:
        chk = last_check(db, event_log.c.payload["subject_id"].astext == entry.attempt_id)
    build_wf = lambda wf: SimpleNamespace(get_result=lambda **_: _fast_build(worker, wf.removeprefix("engineering-")))
    with patch.object(hub.client, "retrieve_workflow", build_wf), patch.object(final_verification, "_instance", _serve_site):
        assert execute_check(worker, chk.command_id) == "succeeded"
    with hub.api.control.connect() as db:
        checked = last_check(db, event_log.c.command_id == chk.command_id)
        report = VerificationReport.model_validate(db.scalars(select(event_log.c.payload).where(
            event_log.c.event_type == "verification.reported", event_log.c.event_id == checked.report_id)).one())
    assert _run_ap("auto-after-final-check-" + chk.command_id) == "merge_apply_queued"
    assert worker.merge_operation("merge-apply-" + entry.attempt_id)["state"] == "merged"
    assert _run_ap("auto-after-merge-" + entry.attempt_id) == "human_test_required"
    op_ids.append("merge-apply-" + entry.attempt_id)
    return report


def _run_human_handoff(hub, worker, task_id: str, ws_b: str, inputs, op_ids: list[str]) -> None:
    hub.handoffs.client = hub.client
    cur = status(hub, ws_b)
    taken = hub.handoffs.request(hub.actor, ws_b, WorkspaceHandoffRequest(
        **workspace_guard(hub, cur.binding, inputs), action="takeover", reason="人工核对页面",
        expected_manifest_digest=cur.current_manifest_digest), idempotency_key="scen-b-takeover")
    assert worker.workspace_operation("workspace-handoff-takeover-" + taken.command_id)["ownership"] == "human_owned"
    op_ids.append("workspace-handoff-takeover-" + taken.command_id)
    raw = (hub.directory / "static-site" / PAGE).read_text(encoding="utf-8")
    old_h1 = next(line.strip() for line in raw.splitlines() if "<h1>" in line)
    edit(hub, worker, ws_b, inputs, PAGE, (raw.replace(old_h1, FIRST_H1, 1) + "\n<!-- human-handoff -->\n").encode("utf-8"))
    cur2 = status(hub, ws_b)
    ret = hub.handoffs.request(hub.actor, ws_b, WorkspaceHandoffRequest(
        **workspace_guard(hub, cur2.binding, inputs), action="return", handoff_id=taken.handoff.handoff_id,
        reason="交还改动", expected_manifest_digest=cur2.current_manifest_digest), idempotency_key="scen-b-return")
    assert worker.workspace_operation("workspace-handoff-return-" + ret.command_id)["change_count"] >= 1
    record = hub.handoffs.query(hub.actor, ws_b, taken.handoff.handoff_id)
    assert record.state == "agent_owned" and PAGE in {c.path for c in record.changes}
    task_now = hub.tasks.query(hub.actor, task_id)
    assert task_now.input_status == "needs_review"
    hub.handoffs.confirm_input(hub.actor, ws_b, taken.handoff.handoff_id,
                               WorkspaceHandoffInputConfirmationRequest(**guard(task_now), returned_snapshot=record.returned.snapshot),
                               idempotency_key="scen-b-confirm")
    assert hub.tasks.query(hub.actor, task_id).input_status == "valid"


def _conclude_human_test(hub, task_id: str, report: VerificationReport, *, feedback: str | None, tag: str) -> str:
    tests_app = HumanTestApplication(hub.api.normal, hub.api.control, prepare=None, readiness=None, stop=None,
                                     can_renew=None, create_repair=None, preview_blocker=None, client=hub.client)
    with hub.api.control.begin() as db:
        profile = describe_preview_profile(db, report)
    session = tests_app.start(hub.actor, task_id, StartHumanTestRequest(
        **guard(hub.tasks.query(hub.actor, task_id)), tester_id=hub.actor.principal.subject_id,
        candidate_id=report.candidate_id, test_config_ref=profile.test_config_ref, dataset_ref=profile.dataset_ref,
    ), idempotency_key=f"ht-start-{tag}").session
    decision = HumanTestConclusionRequest(
        **guard(hub.tasks.query(hub.actor, task_id)), expected_session_revision=session.revision,
        conclusion="changes_requested" if feedback else "passed",
        feedback=HumanTestFeedback(summary=feedback) if feedback else None,
    )
    assert tests_app.conclude(hub.actor, session.session_id, decision, idempotency_key=f"ht-end-{tag}").session.conclusion.conclusion == decision.conclusion
    return session.session_id


def _run_round1_subagent_and_handoff(hub, worker, task_id: str, inputs, op_ids: list[str]):
    subagent_gw = _subagent_gateway(hub, worker)
    primary_sid, primary_run_id, main_binding = _start_primary_ws(hub, worker, task_id, inputs, "r1", op_ids)
    ws_main = main_binding.workspace_id

    # 主会话动态派生写代码子 Agent 更新 edition.js，主工作区同步修改 app.js，再通过三方合并汇入主工作区。
    spawned = subagent_gw.spawn(
        primary_run_id,
        "scen-b-spawn-r1",
        AgentSpawnRequest(
            title="版本名写代码子代理",
            goal="更新 site/src/edition.js 导出版本名",
            access_mode="write_isolated",
            writable_globs=(EDITION,),
            base_from="parent_current",
        ),
    )
    assert spawned.get("status") == "spawned", spawned
    child_sid, child_ws = spawned["child_session_id"], spawned["workspace_id"]

    # 子 Agent 仍有未结束 Run 时合并必须被拒绝。
    still_running = subagent_gw.integrate(
        primary_run_id,
        "scen-b-int-busy",
        AgentIntegrateRequest(child_session_id=child_sid),
    )
    assert still_running.get("status") == "rejected" and still_running.get("code") == "subagent_still_running", still_running

    edit(hub, worker, child_ws, inputs, EDITION, b"export default 'v2';\n")
    _stop_session(hub, task_id, child_sid, "child-r1", "子代理完成本地修改")
    edit(hub, worker, ws_main, inputs, APP_JS, b"import e from './edition.js'; console.log(e);\n")

    merged_r1 = subagent_gw.integrate(
        primary_run_id,
        "scen-b-int-r1",
        AgentIntegrateRequest(child_session_id=child_sid),
    )
    assert merged_r1.get("merged") is True and EDITION in merged_r1.get("changed_files", ()), merged_r1

    _stop_session(hub, task_id, primary_sid, "primary-r1", "准备人工接管核对页面")
    _run_human_handoff(hub, worker, task_id, ws_main, inputs, op_ids)
    cand_main = _freeze_ws(hub, worker, ws_main, inputs, "main-r1", op_ids).candidate_id
    return _merge_and_verify_round(hub, worker, task_id, cand_main, "r1", op_ids), list(merged_r1["changed_files"])


def _run_round2_rework_and_complete(hub, worker, task_id: str, inputs, report1: VerificationReport, op_ids: list[str]):
    first_sha = report1.source_ref.revision
    _conclude_human_test(hub, task_id, report1, feedback="请将首页标题更新为返工终版", tag="r1")

    subagent_gw = _subagent_gateway(hub, worker)
    rw_sid, rw_run_id, rw_main = _start_primary_ws(hub, worker, task_id, inputs, "r2", op_ids)
    assert rw_main.base_commit == first_sha

    # 返工轮动态派生的写代码子 Agent 同样基于首轮合入提交创建隔离工作区。
    spawned_r2 = subagent_gw.spawn(
        rw_run_id,
        "scen-b-spawn-r2",
        AgentSpawnRequest(
            title="返工版本名写代码子代理",
            goal="将 site/src/edition.js 更新为返工版本名",
            access_mode="write_isolated",
            writable_globs=(EDITION,),
            base_from="parent_current",
        ),
    )
    assert spawned_r2.get("status") == "spawned", spawned_r2
    child_r2_sid, child_r2_ws = spawned_r2["child_session_id"], spawned_r2["workspace_id"]
    with hub.api.control.connect() as db:
        child_r2_base = db.scalar(select(workspaces_tbl.c.base_commit).where(workspaces_tbl.c.workspace_id == child_r2_ws))
    assert child_r2_base == first_sha, (child_r2_base, first_sha)

    edit(hub, worker, child_r2_ws, inputs, EDITION, b"export default 'v3-rework';\n")
    _stop_session(hub, task_id, child_r2_sid, "child-r2", "返工子代理完成修改")
    merged_r2 = subagent_gw.integrate(
        rw_run_id,
        "scen-b-int-r2",
        AgentIntegrateRequest(child_session_id=child_r2_sid),
    )
    assert merged_r2.get("merged") is True and EDITION in merged_r2.get("changed_files", ()), merged_r2

    raw = (hub.directory / "static-site" / PAGE).read_text(encoding="utf-8")
    old_h1 = next(line.strip() for line in raw.splitlines() if "<h1>" in line)
    edit(hub, worker, rw_main.workspace_id, inputs, PAGE, raw.replace(old_h1, REVISED_H1, 1).encode("utf-8"))
    _stop_session(hub, task_id, rw_sid, "primary-r2", "返工修改完成，准备提交候选")

    snap_rw = _freeze_ws(hub, worker, rw_main.workspace_id, inputs, "main-r2", op_ids)
    assert snap_rw.parent_commit == first_sha
    report2 = _merge_and_verify_round(hub, worker, task_id, snap_rw.candidate_id, "r2", op_ids)
    assert report2.report_id != report1.report_id and report2.source_ref.revision != first_sha
    ht2_id = _conclude_human_test(hub, task_id, report2, feedback=None, tag="r2")

    rework_app = ReworkApplication(hub.api.normal)
    stale = ResolveReworkRequest(**guard(hub.tasks.query(hub.actor, task_id)), issue_id=rework_app.query(hub.actor, task_id)[0]["issue_id"],
                                 verification_report_id=report1.report_id, human_test_session_id=ht2_id)
    try:
        rework_app.resolve(hub.actor, task_id, stale, idempotency_key="scen-b-stale-resolve")
    except TaskBoundaryError as err:
        assert err.code == "rework_verification_not_current", err.code
    else:
        raise AssertionError("尝试复用首轮旧验收报告必须被拒")
    rework_app.resolve(hub.actor, task_id, stale.model_copy(update={"verification_report_id": report2.report_id}), idempotency_key="scen-b-fresh-resolve")
    with hub.api.control.connect() as db:
        ht_wf = db.scalars(select(autopilot_jobs.c.workflow_id).where(
            autopilot_jobs.c.subject_id == task_id, autopilot_jobs.c.action == "task.after_human_test",
            autopilot_jobs.c.dedupe_key.like(f"auto-after-human-test-{ht2_id}%"))).one()
    assert run_autopilot_job(hub.worker.normal, hub.worker.control, hub.client, ht_wf, runtime=_ap_runtime(hub, worker))["state"] == "completed"
    again = hub.tasks.complete(hub.actor, task_id, CompleteTaskRequest(**guard(hub.tasks.query(hub.actor, task_id))), idempotency_key="scen-b-complete-again")
    assert again.status_code == 200 and again.body.outcome == "already_completed"
    with hub.api.control.connect() as db:
        reports_cnt = int(db.scalar(select(func.count()).select_from(task_completion_reports)) or 0)
        ws_base = db.scalar(select(workspaces_tbl.c.base_commit).where(workspaces_tbl.c.workspace_id == rw_main.workspace_id))
    assert reports_cnt == 1 and ws_base == first_sha
    return report2.source_ref.revision, reports_cnt


def run_dev_dependencies_and_rework() -> dict[str, object]:
    """主会话动态子 Agent 合并、人工接管交还、测试退回返工沿用父提交并仅生成 1 份完成报告。"""
    started_mono, started_at, op_ids = time.monotonic(), utc_now_iso(), []
    register_integration_autopilot_handlers()
    with TemporaryDirectory(prefix="ch-e2e-dev-rework-") as root, patch.dict(os.environ, CLOUDHELM_STATE_ROOT=root):
        with isolated_hub(port=pick_free_port()) as source, services(*source) as hub:
            with patch.object(task_fixture, "start", _start_site), task_project(hub) as body, engineering(hub) as worker:
                worker.registry.storage.observe = lambda: None
                worker.resources._configuration = lambda: (SimpleNamespace(executor_instance_id="scen-b-check"), None)
                created = create_project_task(hub.agents, hub.actor, PROJECT, body.model_copy(update={"writable_globs": ("site/**",), "human_test": "required"}), "scen-b-task")
                assert TaskApplication(hub.worker.normal, hub.worker.control, hub.client).run_initial(created.task.command_id).outcome == "ready"
                task_id, inputs = created.task.task_id, created.input_set_ref
                report1, integrated_files = _run_round1_subagent_and_handoff(hub, worker, task_id, inputs, op_ids)
                second_sha, reports_cnt = _run_round2_rework_and_complete(hub, worker, task_id, inputs, report1, op_ids)
                return make_result(group="dev_dependencies_and_rework", title="主会话动态子 Agent 合并、人工接管交还与测试退回返工复测",
                                   started_monotonic=started_mono, started_at=started_at, operation_ids=op_ids,
                                   details={"task_id": task_id, "first_merged_sha": report1.source_ref.revision, "second_merged_sha": second_sha,
                                            "subagent_integrated_files": integrated_files,
                                            "rework_ws_bases_match_first_merge": True, "stale_verification_rejected_code": "rework_verification_not_current",
                                            "completion_reports": reports_cnt})


if __name__ == "__main__":
    print(json.dumps({"dev_streaming_pause": run_dev_streaming_pause(), "dev_dependencies_and_rework": run_dev_dependencies_and_rework()}, ensure_ascii=False, indent=2))
