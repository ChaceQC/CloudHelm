"""AUTO-02。用临时 Hub 和本地裸仓库验证完成报告、推送结果和发布验证的先后顺序。"""

import argparse
from contextlib import nullcontext
from importlib import import_module
import os
import subprocess
from tempfile import TemporaryDirectory
from unittest.mock import patch

from sqlalchemy import select

from modules.collaboration.errors import TaskBoundaryError
from modules.collaboration.tables import tasks
from modules.execution.operation_index import read_operation
from modules.projects.commands import ProjectApplication
from modules.projects.deployment_adoption import create_project_task
from modules.projects.delivery_progress import delivery_progress
from modules.releases import validation as release_validation
from modules.releases.tables import release_validations
from modules.repositories import push_git as source_push_git
from modules.repositories.commands import RepositoryApplication as SourceImportApplication
from modules.sync.tables import event_log
from modules.workflow.engineering_enqueuers import engineering_enqueuer
from modules.workflow.tables import autopilot_jobs
from packages.contracts.projects.settings import (
    DeliveryPolicy,
    ProjectAutomationSettings,
    UpdateProjectAutomationRequest,
)
from packages.contracts.projects.sources import PushGitSourceRequest, UpdateGitPushConfigRequest
import tests.fixtures.task_project as task_fixture
from tests.integration.collaboration.autopilot_development import PAGE, _human_test, _start_site, _wait, _worker
from tests.fixtures.samples.__main__ import git
from tests.integration.delivery.release_preview import check_preview, validation_runner
from tests.fixtures.task_project import PROJECT, task_project
from tests.fixtures.hub import isolated_hub, services
from tests.fixtures.workspace import TemporaryRegistry, engineering
from tests.fixtures.agent_mock import _wait_until


def _submit(hub, app, case):
    site = patch.object(task_fixture, "start", _start_site) if case == "push_first" else nullcontext()
    with site, task_project(hub) as body:
        revision = body.expected_project_revision
        repository_id = body.source_ref.object_id
        if case == "push_first":
            config = app.update_push_config(hub.actor, PROJECT, repository_id, UpdateGitPushConfigRequest(
                expected_project_revision=revision, auto_push_on_merge=True, remote_branch="publish",
            ), idempotency_key="configure")
            revision = config.project_revision
        policy = DeliveryPolicy(release="after_push" if case.startswith("push_") else case)
        updated = ProjectApplication(hub.api.normal).update_automation(
            hub.actor, PROJECT, UpdateProjectAutomationRequest(expected_project_revision=revision,
                automation=ProjectAutomationSettings(delivery_policy=policy)), idempotency_key="policy",
        )
        assert updated.status_code == 200, updated.body.code
        body = body.model_copy(update={"expected_project_revision": updated.body.project.revision,
                                       "human_test": "required" if case == "push_first" else "disabled",
                                       "writable_globs": (PAGE,)})
        return create_project_task(hub.agents, hub.actor, PROJECT, body, "develop"), repository_id


def _manual_push(hub, app, repository_id, branch, *, delivery_id=None):
    request = PushGitSourceRequest(expected_project_revision=app.get_push_config(hub.actor, PROJECT, repository_id).project_revision,
                                   remote_branch=branch, delivery_id=delivery_id)
    registry = import_module("services.dev-runner.engineering_registry")
    with engineering(hub) as executor, patch.object(registry, "EngineeringRegistry", return_value=executor.registry):
        push = app.push_git_repository(hub.actor, PROJECT, repository_id, request, idempotency_key=branch).body
    assert push.outcome == "accepted", push.code
    return hub.client.retrieve_workflow("engineering-" + push.operation_id).get_result(polling_interval_sec=0.1)


def check(fixture, hub, case):
    app = SourceImportApplication(hub.api.normal, hub.api.control,
                                  enqueue_operation=engineering_enqueuer(hub.client, "project"))
    created, repository_id = _submit(hub, app, case)
    task_id = created.task.task_id
    remote = hub.directory / "remote.git"
    git(hub.directory, "init", "--quiet", "--bare", str(remote))

    def jobs():
        j = autopilot_jobs.c
        with hub.api.control.connect() as db:
            return db.execute(select(j.source_command_id, j.state, j.reason_code).where(
                j.subject_id == task_id, j.action == "task.after_completed",
            )).all()

    def local_git(args, *, cwd, credential, timeout=120):
        assert args[-2] == "https://example.invalid/handbook.git" and credential is None
        return subprocess.run(["git", *args[:-2], str(remote), args[-1]], cwd=cwd, capture_output=True,
                              encoding="utf-8", umask=0o077, check=True, timeout=timeout)

    def release_finished():
        with hub.api.control.connect() as db:
            row = db.execute(
                select(release_validations)
                .where(
                    release_validations.c.project_id == PROJECT,
                    release_validations.c.task_id == task_id,
                )
                .order_by(release_validations.c.created_at.desc(), release_validations.c.operation_id.desc())
                .limit(1)
            ).mappings().one_or_none()
            if row is None:
                return None
            run = release_validation._row_to_validation(row)
        return run if run.state == "failed" else None

    # after_acceptance 继续走到资源预留和启动检查，其他用例只检查发布顺序。
    validation = validation_runner(fixture, hub) if case == "after_acceptance" else patch.object(
        release_validation, "_execute_local", side_effect=TaskBoundaryError("test_release_failed"))
    with (
        patch.object(TemporaryRegistry, "pin", lambda self: self.admit(0)),
        patch.object(source_push_git, "_run_controlled_git", local_git),
        validation as verify,
        _worker(fixture, hub),
    ):
        if case == "push_first":
            _wait(hub, task_id, human=True)
            _wait_until(lambda: any(item.state == "pushed" for item in app.list_pushes(hub.actor, PROJECT, repository_id).items),
                        label="auto_push")
            assert not jobs()
            _human_test(hub, task_id)
        _wait(hub, task_id)
        report = hub.tasks.report(hub.actor, task_id)
        commit = report.basis.integrated_source_ref.revision
        with hub.api.control.connect() as db:
            event = db.execute(select(event_log.c.event_type, event_log.c.command_id, event_log.c.payload).where(
                event_log.c.aggregate_id == created.delivery_id,
            )).one()
        assert event.command_id == report.completion_command.envelope.command_id
        assert event.payload["completion_report_id"] == report.report_id and event.payload["integrated_commit"] == commit
        assert event.payload["wait_for_push"] == case.startswith("push_")
        if case == "manual":
            assert event.event_type == "delivery.development_completed"
            assert not jobs()
            print("只开发的任务记录完成报告和交付事件，不发起发布。")
            return
        assert event.event_type == "delivery.release_requested"
        if case == "push_last":
            assert not jobs()
            assert _manual_push(hub, app, repository_id, "other")["pushed_commit"] == commit
            assert not jobs()
            progress = delivery_progress(hub.api.control, hub.actor, PROJECT, created.delivery_id)
            assert progress.current.kind == "git_push" and progress.current.reason_code == "git_push_required"
            # 任务完成后，另一次合入已经推进托管分支。任务页仍只推送原交付。
            bare, = (hub.directory / "git").glob("repo-*")
            newer = git(bare, "commit-tree", commit + "^{tree}", "-p", commit, "-m", "后续任务")
            git(bare, "update-ref", "refs/heads/main", newer, commit)
            assert git(bare, "rev-parse", "refs/heads/main") == newer != commit
            invalid = PushGitSourceRequest(
                expected_project_revision=app.get_push_config(hub.actor, PROJECT, repository_id).project_revision,
                delivery_id=created.delivery_id, source_branch="dev",
            )
            rejected = app.push_git_repository(hub.actor, PROJECT, repository_id, invalid, idempotency_key="wrong-branch")
            assert rejected.status_code == 409 and rejected.body.code == "git_push_delivery_mismatch"
            pushed = _manual_push(hub, app, repository_id, "main", delivery_id=created.delivery_id)
            assert pushed["pushed_commit"] == commit
            with engineering(hub) as recovered:
                assert recovered.source_import(pushed["operation_id"]) == pushed
        if case.startswith("push_"):
            target = "publish" if case == "push_first" else "main"
            assert git(remote, "rev-parse", "refs/heads/" + target) == commit
        run = _wait_until(release_finished, timeout=15, label="release", on_timeout=jobs)
        assert run.reason_code == "test_release_failed", run.reason_code
        verify.assert_called_once()
        if case == "after_acceptance":
            assert verify.call_args.args[1] == run.operation_id
        else:
            assert verify.call_args.args[2] == run.operation_id
        with hub.api.control.connect() as db:
            op = read_operation(db, run.operation_id)
            assert op["kind"] == "release_check" and op["owner_kind"] == "project" and op["owner_id"] == PROJECT
            assert op["command_id"] == run.command_id and op["task_id"] == task_id
            assert db.scalars(select(tasks.c.task_id)).all() == [task_id]
        if case == "after_acceptance":
            check_preview(hub, verify.call_args.args[0], run)
        job, = jobs()
        assert job.source_command_id == event.command_id
        assert hub.tasks.query(hub.actor, task_id).state == "completed"
        assert hub.tasks.report(hub.actor, task_id) == report
        print(case, "按完成命令发起一次发布验证，模拟验证失败后任务和报告保持不变。")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("case", choices=("manual", "after_acceptance", "push_first", "push_last"))
    args = parser.parse_args()
    with TemporaryDirectory(prefix="ch-release-") as root, patch.dict(os.environ, CLOUDHELM_STATE_ROOT=root):
        with isolated_hub() as source, services(*source) as hub:
            check(source[0], hub, args.case)
