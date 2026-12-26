"""DEV-04。用临时 PostgreSQL 和裸仓核对取消、冲突和分支前进后的重验。"""

import os
import subprocess
from types import SimpleNamespace
from unittest.mock import patch

from sqlalchemy import select

from modules.agent_runtime.registration import read_agent_workspace
from modules.collaboration.application import TaskApplication
from modules.collaboration.errors import TaskBoundaryError
from modules.collaboration.tables import task_reference_records
from modules.integration import final_verification, git_merge
from modules.integration.autopilot_handlers import register_integration_autopilot_handlers
from modules.integration.check_execution import execute_check
from modules.integration.git_merge import MergeGitStore
from modules.integration.merge_records import read_entry
from modules.integration.merge_validity import pending_merges
from modules.integration.product_checks import last_check
from modules.projects.deployment_adoption import create_project_task
from modules.projects.deployment_analysis import registered_source
from modules.sync.tables import event_log
from modules.workflow.autopilot import run_autopilot_job
from modules.workflow.tables import autopilot_jobs, workflow_bindings
from modules.workflow.version import CONTROL_WORKFLOW
from modules.workspaces.git_objects import managed_repository_slot
from modules.workspaces.safe_paths import WorkspaceFileError
from packages.contracts.agent.sessions import CancelAgentRunRequest, StartTaskAgentRequest
from packages.contracts.integration.merge_queue import AdvanceMergeRequest, EnqueueMergeRequest
from packages.contracts.tasks.requests import CancelTaskRequest, DeleteTaskRequest, ReconcileTaskRequest
from packages.contracts.workspaces.requests import MaterializeWorkspaceRequest, SubmitWorkspaceCandidateRequest
from tests.integration.collaboration.autopilot_development import _serve_site
from tests.fixtures.samples.__main__ import git
from tests.fixtures.task_project import PROJECT, task_project
from tests.integration.previews.preview_modes_and_review import _fast_build
from tests.fixtures.merge_queue import queue_for, seed_applying
from tests.fixtures.hub import guard, isolated_hub, services
from tests.fixtures.workspace import edit, engineering, execute, status, workspace_guard


def enqueue(hub, worker, request, name):
    actor = hub.actor
    created = create_project_task(hub.agents, actor, PROJECT, request, "create-" + name)
    tasks = TaskApplication(hub.worker.normal, hub.worker.control, hub.client)
    assert tasks.run_initial(created.task.command_id).outcome == "ready"
    task_id, inputs = created.task.task_id, created.input_set_ref
    task = hub.tasks.query(actor, task_id)
    item, = task.work_items
    start_run = StartTaskAgentRequest(**guard(task), work_item_id=item.work_item_id)
    code, run = hub.agents.start(actor, task_id, start_run, idempotency_key="start")
    assert code == 202, run.code
    stop = CancelAgentRunRequest(**guard(hub.tasks.query(actor, task_id)), reason="仅使用本地文件")
    code, result = hub.agents.cancel_run(actor, task_id, run.run_id, stop, idempotency_key="stop")
    assert code == 200, result.code
    with hub.api.normal.connect() as db:
        binding = read_agent_workspace(db, task_id, item.work_item_id)
    workspace = binding.workspace_id
    checkout = MaterializeWorkspaceRequest(**workspace_guard(hub, binding, inputs))
    execute(hub, worker, hub.spaces.materialize(actor, workspace, checkout, idempotency_key="open"))
    edit(hub, worker, workspace, inputs, "site/src/edition.js", f"export default '{name}';\n".encode())
    current = status(hub, workspace)
    freeze = SubmitWorkspaceCandidateRequest(**workspace_guard(hub, current.binding, inputs),
                                             expected_manifest_digest=current.current_manifest_digest)
    saved = execute(hub, worker, hub.spaces.submit_candidate(actor, workspace, freeze, idempotency_key="freeze"))
    enqueue_request = EnqueueMergeRequest(**guard(hub.tasks.query(actor, task_id)),
                                          candidate_id=saved.snapshot.candidate_id)
    entry = queue_for(hub).enqueue(actor, task_id, enqueue_request, idempotency_key="enqueue")
    assert entry.source.target_branch == task.declaration.target_branch
    again = EnqueueMergeRequest(**guard(hub.tasks.query(actor, task_id)), candidate_id=saved.snapshot.candidate_id)
    assert queue_for(hub).enqueue(actor, task_id, again, idempotency_key="enqueue-again").entry_id == entry.entry_id
    return entry


def verify_and_apply(hub, worker, entry):
    def run_job(key):
        with hub.api.control.connect() as db:
            job = db.scalars(select(autopilot_jobs.c.workflow_id).where(autopilot_jobs.c.dedupe_key == key)).one()
        return run_autopilot_job(hub.worker.normal, hub.worker.control, hub.client, job)["reason_code"]

    assert run_job("auto-merge-prepared-" + entry.attempt_id) == "final_check_queued"
    with hub.api.control.connect() as db:
        check = last_check(db, event_log.c.payload["subject_id"].astext == entry.attempt_id)
    # 在当前进程执行构建夹具，验收从集成提交读取页面并通过本机 HTTP 检查。
    def build(workflow):
        return SimpleNamespace(get_result=lambda **_: _fast_build(worker, workflow.removeprefix("engineering-")))

    with patch.object(hub.client, "retrieve_workflow", build), patch.object(final_verification, "_instance", _serve_site):
        result = execute_check(worker, check.command_id)
    with hub.api.control.connect() as db:
        checked = last_check(db, event_log.c.command_id == check.command_id)
    assert result == "succeeded" and checked.report_id, checked.reason_code
    assert run_job("auto-after-final-check-" + check.command_id) == "merge_apply_queued"
    return checked


def check_branch_advance(hub, worker, request, bare):
    register_integration_autopilot_handlers()
    worker.registry.storage.observe = lambda: None
    worker.resources._configuration = lambda: (SimpleNamespace(executor_instance_id="queue-check"), None)
    entry = enqueue(hub, worker, request.model_copy(update={"target_branch": "main"}), "advance")
    queue = queue_for(hub)
    assert worker.merge_operation("merge-prepare-" + entry.attempt_id)["state"] == "awaiting_evidence"
    old = verify_and_apply(hub, worker, entry)
    repo = hub.directory / "static-site"
    git(repo, "commit", "--quiet", "--allow-empty", "-m", "验收后目标分支前进")
    subprocess.run(["git", "fetch", "--quiet", str(repo), "HEAD:refs/heads/main"], cwd=bare, check=True, umask=0o077)
    tip = git(repo, "rev-parse", "HEAD")
    result = worker.merge_operation("merge-apply-" + entry.attempt_id)
    assert result["state"] == "preparing" and result["attempt_id"] != entry.attempt_id
    assert worker.merge_operation("merge-prepare-" + result["attempt_id"])["state"] == "awaiting_evidence"
    fresh = queue.query(hub.actor, entry.entry_id)
    assert fresh.is_head and fresh.attempt.base_commit == tip
    assert not fresh.eligible_report_ids and not fresh.eligible_build_operation_ids
    assert fresh.entry.verification_report_id is None and fresh.entry.build_operation_id is None
    stale = AdvanceMergeRequest(**guard(hub.tasks.query(hub.actor, entry.task_id)), action="merge",
                                attempt_id=fresh.entry.attempt_id, verification_report_id=old.report_id)
    try:
        queue.advance(hub.actor, entry.entry_id, stale, idempotency_key="old-report")
    except TaskBoundaryError as error:
        assert error.code == "verification_not_applicable"
    else:
        raise AssertionError("目标分支前进后仍接受了旧验收报告")
    new = verify_and_apply(hub, worker, fresh.entry)
    assert new.report_id != old.report_id and new.build_operation_id != old.build_operation_id
    assert git(bare, "rev-parse", "main") == tip
    return queue.query(hub.actor, entry.entry_id).entry


def check(hub, worker, request):
    with hub.api.normal.connect() as db:
        source, _ = registered_source(db, PROJECT, request.source_ref)
    bare = hub.directory / "git" / managed_repository_slot(source)
    subprocess.run(["git", "branch", "dev", "main"], cwd=bare, umask=0o077, check=True)
    request = request.model_copy(update={"target_branch": "dev"})
    first, second, third = [enqueue(hub, worker, request, name) for name in ("a", "b", "c")]
    assert first.source.target_branch == "refs/heads/dev"
    queue = queue_for(hub)
    tasks = TaskApplication(hub.worker.normal, hub.worker.control, hub.client)

    def states():
        with hub.api.normal.connect() as db:
            return tuple(read_entry(db, item.entry_id).state for item in (first, second, third))

    def cancel(entry, *, retry=False):
        view = hub.tasks.query(hub.actor, entry.task_id)
        versions = dict(expected_version=view.version, expected_control_revision=view.control_revision)
        if retry:
            result = hub.tasks.reconcile(hub.actor, entry.task_id,
                ReconcileTaskRequest(**versions, purpose="cancellation"), idempotency_key="reconcile")
        else:
            result = hub.tasks.cancel(hub.actor, entry.task_id,
                CancelTaskRequest(**versions, cancel_reason="cancel_merge"), idempotency_key="cancel")
        assert result.status_code == 202, result.body.code
        with hub.api.normal.connect() as db:
            return result.body.command_id, db.scalar(select(workflow_bindings.c.business_id).where(
                workflow_bindings.c.command_id == result.body.command_id,
                workflow_bindings.c.workflow_name == "integration.merge_queue.v1"))

    assert states() == ("preparing", "queued", "queued")
    assert worker.merge_operation("merge-prepare-" + first.attempt_id)["state"] == "awaiting_evidence"
    prepared = queue.query(hub.actor, first.entry_id)
    seed_applying(hub, queue, prepared.entry)
    commit = prepared.attempt.snapshot.candidate_commit
    with worker.registry.admit(0) as storage, worker._git_for_source(storage, first.source) as store:
        assert MergeGitStore(store).apply(first.source, first.attempt_id, prepared.attempt.base_commit, commit) == "merged"
    command, operation = cancel(first)
    with patch.object(MergeGitStore, "query", side_effect=WorkspaceFileError("git_read_timeout")):
        assert worker.merge_operation(operation)["state"] == "unknown"
    assert states() == ("applying", "queued", "queued")
    assert tasks.run_control(command).outcome == "blocked"
    command, operation = cancel(first, retry=True)
    with patch("modules.integration.merge_execution.enqueue_auto_push_after_merge_in_uow") as push:
        assert worker.merge_operation(operation)["state"] == "merged"
        push.assert_not_called()
    assert tasks.run_control(command).outcome == "cancelled"
    with hub.api.normal.connect() as db:
        refs = task_reference_records.c
        assert db.scalar(select(refs.reference_key).where(
            refs.project_id == PROJECT, refs.object_id == source.source_id, refs.revision == commit))
    assert states() == ("merged", "preparing", "queued")
    assert worker.merge_operation("merge-prepare-" + second.attempt_id)["state"] == "conflict"
    delete = DeleteTaskRequest(**guard(hub.tasks.query(hub.actor, second.task_id)))
    blocked = hub.tasks.delete(hub.actor, second.task_id, delete, idempotency_key="delete")
    assert blocked.status_code == 409 and blocked.body.code == "task_has_active_merge_queue"
    command, operation = cancel(second)
    assert operation is None and tasks.run_control(command).outcome == "cancelled"
    assert states() == ("merged", "withdrawn", "preparing")
    delete = DeleteTaskRequest(**guard(hub.tasks.query(hub.actor, second.task_id)))
    assert hub.tasks.delete(hub.actor, second.task_id, delete, idempotency_key="delete-after-cancel").status_code == 200
    command, operation = cancel(third)
    with hub.api.normal.connect() as db:
        assert pending_merges(db, third.task_id)[0].operation_ref.object_id == third.entry_id
        assert db.scalar(select(workflow_bindings.c.workflow_id).where(
            workflow_bindings.c.business_id == "merge-prepare-" + third.attempt_id))
    assert worker.merge_operation(operation)["state"] == "withdrawn"
    assert worker.merge_operation("merge-prepare-" + third.attempt_id)["state"] == "withdrawn"
    assert tasks.run_control(command).outcome == "cancelled"
    assert states() == ("merged", "withdrawn", "withdrawn")
    print("核对前保留队首，已合入只登记提交，冲突阻止删除，取消后自动启动下一项。")

    interrupted = enqueue(hub, worker, request, "interrupted")
    with worker.registry.admit(0) as storage, worker._git_for_source(storage, interrupted.source) as store:
        merge = MergeGitStore(store)
        # 准备意图已写入，模拟进程在读取冲突明细时中断。
        with patch.object(git_merge, "_conflicts", side_effect=WorkspaceFileError("git_read_timeout")):
            try:
                merge.prepare(interrupted.source, interrupted.attempt_id, interrupted.candidate.candidate_commit)
            except WorkspaceFileError as error:
                assert error.code == "git_read_timeout"
        assert merge.query(interrupted.source, interrupted.attempt_id).state == "pending"
    command, operation = cancel(interrupted)
    assert tasks.run_control(command).outcome == "blocked"
    assert worker.merge_operation(operation)["state"] == "withdrawn"
    assert worker.merge_operation("merge-prepare-" + interrupted.attempt_id)["state"] == "withdrawn"
    with hub.api.control.connect() as db:
        resumed = db.scalars(select(workflow_bindings.c.command_id).where(
            workflow_bindings.c.business_id == interrupted.task_id, workflow_bindings.c.workflow_name == CONTROL_WORKFLOW,
            workflow_bindings.c.command_id != command)).one()
    assert tasks.run_control(resumed).outcome == "cancelled"
    print("准备中断后确认分支未写入，撤回队首并自动唤醒先前受阻的取消检查。")

    applying = check_branch_advance(hub, worker, request, bare)
    assert applying.state == "applying"
    command, operation = cancel(applying)
    assert worker.merge_operation("merge-apply-" + applying.attempt_id)["state"] == "withdrawn"
    assert worker.merge_operation(operation)["state"] == "withdrawn"
    assert tasks.run_control(command).outcome == "cancelled"
    assert git(bare, "rev-parse", "main") == git(hub.directory / "static-site", "rev-parse", "HEAD")
    print("分支前进后按新提交重新构建和验收，拒绝旧报告。取消后重送合入消息不会写分支。")


if __name__ == "__main__":
    with (isolated_hub() as source, services(*source) as hub, patch.dict(os.environ, CLOUDHELM_STATE_ROOT=str(hub.directory)),
          task_project(hub) as request, engineering(hub) as worker):
        check(hub, worker, request)
