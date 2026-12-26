"""AUTO-02。临时 PostgreSQL、DBOS 和 Git 跑两轮开发，模拟模型和镜像构建。

从合并提交读取页面，用本机 HTTP 服务代替容器。加 --human-test 验证必需的人工核验。
"""

import argparse
from contextlib import ExitStack, contextmanager
from functools import partial
from http.server import BaseHTTPRequestHandler, HTTPServer
from importlib import import_module
import json
import os
from tempfile import TemporaryDirectory
from threading import Thread
import time
from types import SimpleNamespace
from unittest.mock import patch

from dbos import DBOS
import httpx
from sqlalchemy import select
import yaml

from database.connection import create_engine_from_settings
from modules.agent_runtime import application
from modules.collaboration.application import TaskApplication
from modules.collaboration.rework import ReworkApplication
from modules.collaboration.tables import task_completion_reports, tasks
from modules.integration import final_verification
from modules.integration.human_tests import HumanTestApplication
from modules.integration.merge_builds import read_snapshot_bytes
from modules.integration.merge_tables import merge_queue
from modules.projects.commands import ProjectApplication
from modules.projects.deployment_adoption import create_project_task
from modules.projects.delivery_progress import delivery_progress
from modules.projects.source_tables import project_git_sources
from modules.sandboxes.preview_profiles import describe_preview_profile
from modules.sync.tables import event_log
from modules.workflow.tables import autopilot_jobs
from modules.workspaces.git_objects import managed_repository_slot
from packages.contracts.integration.human_tests import HumanTestConclusionRequest, StartHumanTestRequest
from packages.contracts.integration.verification import VerificationReport
from packages.contracts.projects.settings import (
    DeliveryPolicy,
    ProjectAutomationSettings,
    UpdateProjectAutomationRequest,
)
from packages.contracts.releases.compose import COMPOSE_CONTRACT
from packages.contracts.tasks.requests import CompleteTaskRequest
from packages.contracts.workspaces.git import RegisteredGitSource
import tests.fixtures.task_project as task_fixture
from tests.fixtures.samples.__main__ import git, start
from tests.fixtures.task_project import PROJECT, task_project
from tests.integration.previews.preview_modes_and_review import _fast_build
from tests.fixtures.hub import guard, isolated_hub, services
from tests.fixtures.workspace import engineering
from tests.fixtures.agent_mock import (
    QUEUES, FastDevRouter, _extract_round_state, _sse_tool_call, _target_branch_tip, _task_debug,
)

PAGE = "site/src/index.html"
LOCATION = "观测地点：远离城市灯光的开阔地"


def _start_site(repo):
    # 在导入前给临时项目增加首页内容断言。开发工作项只能修改页面。
    path = repo / "cloudhelm.project.json"
    descriptor = json.loads(path.read_text(encoding="utf-8"))
    descriptor["acceptance"]["http_checks"][0]["body_contains"] = LOCATION
    descriptor["preview"] = {"mode": "none"}
    path.write_text(json.dumps(descriptor, ensure_ascii=False), encoding="utf-8")
    compose = repo / descriptor.get("compose_path", "compose.yaml")
    document = yaml.safe_load(compose.read_text(encoding="utf-8"))
    slots = document.setdefault("x-cloudhelm", {"contract": COMPOSE_CONTRACT})
    slots.setdefault("secret_refs", {})["site_cert"] = {
        "kind": "file", "target": "/run/secrets/site.p12", "services": ["site"],
    }
    compose.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")
    start(repo)


class SiteDeveloper(FastDevRouter):
    def respond(self, request):
        body = json.loads(request.content)
        context, results = _extract_round_state(body["messages"])
        if not results or results[-1][0] != "workspace_read_file":
            return super().respond(request)

        page = results[-1][1]
        status = dict(results)["workspace_status"]
        binding = status["binding"]
        # 首次只写标题，收到具体失败检查项后才补全地点。
        feedback = (context.get("human_guidance") or {}).get("message", "")
        title = f"<h1>观星手册</h1><p>{LOCATION}</p>" if "site.home" in feedback else "<h1>观星手册 · 选址</h1>"
        return _sse_tool_call(body["model"], self._next_id("edit"), "workspace_apply_patch", {
            "workspace_id": binding["workspace_id"], "path": PAGE,
            "expected_workspace_revision": binding["workspace_revision"],
            "expected_write_generation": binding["write_generation"],
            "expected_manifest_digest": status["manifest_digest"], "expected_file_digest": page["digest"],
            "old_text": next(line.strip() for line in page["content"].splitlines() if "<h1>" in line),
            "new_text": title,
        })


@contextmanager
def _serve_site(executor, _resources, build, entry, *_):
    snapshot = build.record.fixed_inputs.candidate
    with executor.registry.admit(0) as storage:
        files = read_snapshot_bytes(executor, storage, entry, snapshot)
    routes = {"/": files[PAGE], "/help": files[PAGE], "/app.js": files["site/src/app.js"]}

    class Site(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200 if self.path in routes else 404)
            self.end_headers()
            self.wfile.write(routes.get(self.path, b""))

    with HTTPServer(("127.0.0.1", 0), Site) as server, ExitStack() as stack:
        thread = Thread(target=server.serve_forever, args=(0.05,))
        thread.start()
        stack.callback(thread.join)
        stack.callback(server.shutdown)
        address, port = server.server_address
        target = {"ipv4": address, "port": port}
        instance = SimpleNamespace(ready={"targets": {"site": target}},
                                   prepare_phase=lambda phase: {"phase": phase, "commit": snapshot.candidate_commit})
        yield instance, f"http://{address}:{port}"


@contextmanager
def _worker(fixture, hub):
    runtime = import_module("services.hub-worker.runtime")
    with engineering(hub) as executor, ExitStack() as stack:
        system = create_engine_from_settings(fixture.settings("worker"), purpose="dbos")
        stack.callback(system.dispose)
        executor.registry.storage.observe = lambda: None
        executor._development.registered_readers = lambda binding: ()
        executor.build = partial(_fast_build, executor)
        executor.resources._configuration = lambda: (SimpleNamespace(executor_instance_id="site-check"), None)
        tasks_app = TaskApplication(hub.worker.normal, hub.worker.control, hub.client, build_control=executor)
        agents = application.AgentRuntimeApplication(
            hub.worker.normal, hub.client, control_engine=hub.worker.control,
            source_loader=executor.load_source_context, code_reader=executor.read_source_code,
            workspace_reader=executor.read_workspace_code, workspace_editor=executor.read_workspace_code,
            stage_workspace_content=executor.stage_mutation_content, development_application=executor.development,
        )
        turn = partial(application.run_turn, transport=httpx.MockTransport(SiteDeveloper().respond))
        stack.enter_context(patch.object(application, "run_turn", turn))
        stack.enter_context(patch("modules.workspaces.candidate_freeze._container_ids", lambda: ()))
        stack.enter_context(patch.object(final_verification, "_instance", _serve_site))
        stack.enter_context(patch.multiple(runtime, WORKER_QUEUES=QUEUES, MAINTENANCE_SCHEDULES={}))
        stack.callback(DBOS.destroy, destroy_registry=True, workflow_completion_timeout_sec=5)
        runtime._start_dbos(tasks_app, system, fixture.baseline.installation_id, executor, agents,
                            experimental_parallel_models=False)
        yield


def _wait(hub, task_id, *, human=False):
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        with hub.api.control.connect() as db:
            state = db.scalar(select(tasks.c.state).where(tasks.c.task_id == task_id))
            jobs = db.execute(select(autopilot_jobs.c.state, autopilot_jobs.c.reason_code).where(
                autopilot_jobs.c.subject_id == task_id,
            )).all()
        if state == "completed":
            assert not human, "尚未提交人工核验结论，任务已完成"
            return
        if human and ("waiting_user", "human_test_required") in jobs:
            return
        if any(job.state == "failed" or (job.state == "waiting_user" and job.reason_code != "human_test_required")
               for job in jobs):
            break
        time.sleep(0.2)
    raise AssertionError(_task_debug(hub.api.control, task_id))


def _human_test(hub, task_id):
    _wait(hub, task_id, human=True)
    task = hub.tasks.query(hub.actor, task_id)
    assert task.state == "active" and task.completion_report_id is None
    assert task.attention.kind == "human_test"
    with hub.api.control.connect() as db:
        report = VerificationReport.model_validate(db.scalars(select(event_log.c.payload).where(
            event_log.c.event_type == "verification.reported", event_log.c.payload["evidence"]["result"].astext == "passed",
        )).one())
        profile = describe_preview_profile(db, report)
    tests = HumanTestApplication(hub.api.normal, hub.api.control, prepare=None, readiness=None, stop=None,
        can_renew=None, create_repair=None, preview_blocker=None, client=hub.client)
    request = StartHumanTestRequest(**guard(task), tester_id=hub.actor.principal.subject_id,
        candidate_id=report.candidate_id, test_config_ref=profile.test_config_ref, dataset_ref=profile.dataset_ref)
    session = tests.start(hub.actor, task_id, request, idempotency_key="review").session
    assert session.state == "awaiting_human" and session.verification_report_id == report.report_id
    passed = HumanTestConclusionRequest(**guard(hub.tasks.query(hub.actor, task_id)),
        expected_session_revision=session.revision, conclusion="passed")
    tests.conclude(hub.actor, session.session_id, passed, idempotency_key="pass")
    return session.session_id


def _submit(hub, human):
    with patch.object(task_fixture, "start", _start_site), task_project(hub) as body:
        with hub.api.control.connect() as db:
            source = RegisteredGitSource.model_validate(db.scalar(select(project_git_sources.c.source_json)))
        bare = hub.directory / "git" / managed_repository_slot(source)
        assert source.target_branch == "refs/heads/main"
        git(bare, "branch", "delivery", "main")
        policy = DeliveryPolicy(acceptance="required", release="manual", target_branch="delivery")
        settings = ProjectAutomationSettings(delivery_policy=policy)
        change = UpdateProjectAutomationRequest(expected_project_revision=body.expected_project_revision,
                                                 automation=settings)
        updated = ProjectApplication(hub.api.normal).update_automation(
            hub.actor, PROJECT, change, idempotency_key="development-only",
        )
        assert updated.status_code == 200, updated.body.code
        body = body.model_copy(update={"expected_project_revision": updated.body.project.revision,
            "writable_globs": (PAGE,), "human_test": "required" if human else "disabled"})
        return create_project_task(hub.agents, hub.actor, PROJECT, body, "develop"), bare


def check(fixture, hub, human):
    created, bare = _submit(hub, human)
    task_id = created.task.task_id
    with _worker(fixture, hub):
        session = _human_test(hub, task_id) if human else None
        _wait(hub, task_id)

    with hub.api.control.connect() as db:
        withdrawn, merged = db.execute(select(merge_queue.c.state, merge_queue.c.record_json).order_by(
            merge_queue.c.position,
        )).all()
    assert (withdrawn.state, merged.state) == ("withdrawn", "merged")
    with engineering(hub) as recovered:
        replay = recovered.merge_operation("merge-apply-" + merged.record_json["attempt_id"])
        assert replay == {"entry_id": merged.record_json["entry_id"], "state": "merged"}
    task = hub.tasks.query(hub.actor, task_id)
    report = hub.tasks.report(hub.actor, task_id)
    assert task.ordinary_progress_closed and task.delivery_id == created.delivery_id
    repeated = hub.tasks.complete(hub.actor, task_id, CompleteTaskRequest(**guard(task)), idempotency_key="complete-again")
    assert repeated.status_code == 200 and repeated.body.outcome == "already_completed"
    assert repeated.body.completion_report_id == report.report_id
    item, = task.work_items
    assert item.required and item.state == "accepted"
    with hub.api.control.connect() as db:
        report_id = db.scalars(select(task_completion_reports.c.report_id)).one()
        assert report_id == task.completion_report_id == report.report_id
        assert db.scalars(select(autopilot_jobs.c.action).where(
            autopilot_jobs.c.reason_code == "auto_rework_queued",
        )).one() == "task.after_final_check"
        assert db.scalar(select(autopilot_jobs.c.workflow_id).where(
            autopilot_jobs.c.action == "task.after_completed",
        )) is None
        delivery = db.execute(select(event_log.c.event_type, event_log.c.payload).where(
            event_log.c.aggregate_id == created.delivery_id,
            event_log.c.event_type.in_(("delivery.development_completed", "delivery.release_requested")),
        )).one()
        assert delivery.event_type == "delivery.development_completed"
        assert delivery.payload["completion_report_id"] == report_id
        first, second = (VerificationReport.model_validate(raw) for raw in db.scalars(select(event_log.c.payload).where(
            event_log.c.event_type == "verification.reported",
        ).order_by(event_log.c.created_at)))
        assert db.scalars(select(event_log.c.aggregate_id).where(
            event_log.c.event_type == "integration.merged",
        )).one() == merged.record_json["entry_id"]
    assert first.evidence.result == "failed" and first.failed_check_ids == ("site.home",)
    assert second.evidence.result == "passed" and second.asset_bundle_digest == first.asset_bundle_digest
    assert first.source_ref.revision != second.source_ref.revision
    assert first.build_operation_id != second.build_operation_id
    issue, = ReworkApplication(hub.api.control).query(hub.actor, task_id)
    assert issue["work_item_id"] == item.work_item_id and issue["state"] == "resolved"
    assert issue["check_ids"] == ["site.home"] and first.report_id in {r["object_id"] for r in issue["evidence_refs"]}
    assert issue["resolution"]["verification_report_id"] == second.report_id
    assert issue["resolution"]["human_test_session_id"] == session
    assert merged.record_json["verification_report_id"] == second.report_id
    assert report.basis.input_set_ref == second.evidence.input_set_ref
    assert task.declaration.target_branch == "refs/heads/delivery"
    assert _target_branch_tip(hub.directory / "git", hub.api.control, PROJECT) == task.declaration.source_ref.revision
    tip = git(bare, "rev-parse", task.declaration.target_branch)
    assert report.basis.integrated_source_ref.revision == second.source_ref.revision == tip
    assert delivery.payload["integrated_commit"] == tip
    progress = delivery_progress(hub.api.control, hub.actor, PROJECT, created.delivery_id)
    assert progress.final_result.kind == "task" and progress.configuration.commit == tip
    certificate = next(item for item in progress.configuration.inputs if item.name == "site_cert")
    assert certificate.services == ("site",) and certificate.kind == "secret_file"
    assert certificate.required and certificate.target == "/run/secrets/site.p12"
    if human:
        fact = report.basis.human_test
        assert fact.session_id == session and fact.conclusion == "passed" and fact.authorized_human_conclusion
        print("合入后等待人工核验。测试账号提交通过结论后，Worker 自动完成了任务。")
    print("首页内容验收失败，自动返工后复测通过，只合入一次，生成一份完成报告，未发起发布。", tip)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--human-test", action="store_true")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="ch-auto02-") as root, patch.dict(os.environ, CLOUDHELM_STATE_ROOT=root):
        with isolated_hub() as source, services(*source) as hub:
            check(source[0], hub, args.human_test)
