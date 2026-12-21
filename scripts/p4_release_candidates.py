"""首批任务在启动 Worker 前准备候选，线上修复由运行中的 Worker 处理工程操作。"""

from contextlib import closing
import os
from pathlib import Path
from time import sleep

from sqlalchemy import select

from database.uow import UnitOfWork
from modules.agent_runtime.admission import current_run
from modules.agent_runtime.tables import agent_model_requests, agent_runs
from modules.collaboration.revision_inputs import load_revision_assets
from modules.integration.composition_runtime import execute_composition
from modules.integration.merge_queue import MergeQueueApplication
from modules.projects.reference_assets import load_reference_assets
from modules.workflow.engineering_enqueuers import engineering_enqueuer
from modules.workspaces.file_operations import WorkspaceFileService
from packages.contracts.p1.migration_chain import NOTES_TITLE_PATH
from packages.contracts.p1.workspace_git import WorkspaceFile, content_digest
from packages.contracts.p1.workspace_requests import (
    MaterializeWorkspaceRequest, MutateWorkspaceFileRequest, SubmitWorkspaceCandidateRequest,
)
from packages.contracts.p2.composition import ComposeCandidatesRequest
from packages.contracts.p2.merge_queue import EnqueueMergeRequest
from packages.contracts.p2.task_agent import CancelAgentRunRequest, StartTaskAgentRequest
from packages.contracts.p2.work_plan import ReviseWorkPlanRequest, SetWorkPlanRequest
from scripts.p4_release_project import guard
from scripts.p4_release_versions import ReleaseVersion, edits


def snapshot(task, workspace_id):
    spec = task.spaces.read_spec(task.actor, workspace_id)
    with (
        task.eng.registry.admit(0) as storage,
        task.eng._git(storage, task.project_id, task.task_id) as git,
        closing(WorkspaceFileService(storage.workspace_root, git, lambda _: spec)) as service,
    ):
        status = service.status(spec.materialization_operation_id)
        assert not status.files_truncated and not status.unresolved_operations
        return status


def submit(task, context, content, prior, key):
    app, actor, tid, engineering, spaces = task.app, task.actor, task.task_id, task.eng, task.spaces
    item = context.work_item_spec
    path, = item.writable_paths
    binding = item.workspace
    wid = binding.workspace_id

    def execute(accepted):
        assert accepted.status_code == 202, accepted.body.code
        op = accepted.body.operation_id
        if task.worker_running:
            outcome = task.client.retrieve_workflow("engineering-" + op).get_result()
        else:
            outcome = engineering.workspace_operation(op)
        assert outcome["state"] == "registered", outcome["code"]
        result = spaces.query_operation(actor, wid, op)
        assert result.state == "registered" and result.registration.applicable
        return result.registration.receipt

    def versions(current):
        return dict(**guard(app.query(actor, tid)), input_set_ref=context.input_set_ref,
                    expected_workspace_revision=current.workspace_revision,
                    expected_write_generation=current.write_generation)

    if prior is None:
        checkout = MaterializeWorkspaceRequest(**versions(binding))
        receipt = execute(spaces.materialize(actor, wid, checkout, idempotency_key=key + "-checkout"))
        assert receipt.file_count == 32
    status = snapshot(task, wid)
    if prior:
        assert binding == prior.binding and status.current_manifest_digest == prior.manifest_digest
    before = next((file for file in status.files if file.path == path), None)
    assert (before is None) == (path == NOTES_TITLE_PATH and prior is None)
    replacement = WorkspaceFile(path=path, mode=before.mode if before else "100644",
                                size_bytes=len(content), content_digest=content_digest(content))
    request = MutateWorkspaceFileRequest(**versions(status.binding), action="write", path=path,
        expected_manifest_digest=status.current_manifest_digest, expected_file=before, replacement=replacement)
    assert engineering.stage_mutation_content(content) == replacement.content_digest
    applied = execute(spaces.mutate(actor, wid, request, idempotency_key=key + "-write"))
    assert applied.outcome == "applied" and applied.after_file == replacement
    status = snapshot(task, wid)
    change, = status.changes
    assert change.path == path and change.after == replacement
    request = SubmitWorkspaceCandidateRequest(**versions(status.binding),
                                              expected_manifest_digest=status.current_manifest_digest)
    frozen = execute(spaces.submit_candidate(actor, wid, request, idempotency_key=key + "-submit")).snapshot
    assert frozen.parent_commit == task.base_commit and frozen.manifest_digest == status.current_manifest_digest
    assert spaces.query_candidate(actor, wid, frozen.candidate_id).snapshot == frozen
    return frozen


def develop(task, assets, files, previous, prefix):
    app, actor, tid = task.app, task.actor, task.task_id
    after = app.query(actor, tid)
    items = {item.assignment.key: item for item in after.work_items}
    frozen = {}
    inputs = None
    for key, (_, content) in files.items():
        item = items[key]
        resume = {}
        if previous:
            session = next(s for s in task.agents.summary(actor, tid).sessions if s.session_id == item.owner_session_id)
            resume = dict(session_id=session.session_id, expected_session_version=session.version)
        start = StartTaskAgentRequest(**guard(app.query(actor, tid)), work_item_id=item.work_item_id,
                                      model_config_id="p4-local", model_name="p4-free", **resume)
        operation = prefix + "-" + key
        status, queued = task.agents.start(actor, tid, start, idempotency_key=operation + "-start")
        assert status == 202 and queued.state == "queued", queued.code
        with UnitOfWork(task.worker.normal) as uow:
            _, _, _, started, _ = current_run(uow, queued.run_id)
        context = started.context
        assert context.baseline_commit == task.base_commit == context.work_item_spec.workspace.base_commit
        assert context.work_item_spec.required_check_ids == assets.required_check_ids
        assert context.acceptance_assets_ref == after.declaration.acceptance_assets_ref
        assert inputs in (None, context.input_set_ref)
        inputs = context.input_set_ref
        cancel = CancelAgentRunRequest(**guard(app.query(actor, tid)), reason="只登记会话和工作区，不请求模型。")
        status, stopped = task.agents.cancel_run(actor, tid, queued.run_id, cancel, idempotency_key=queued.run_id + "-stop")
        assert status == 200 and stopped.state == "interrupted", stopped.code
        frozen[key] = submit(task, context, content.encode("utf-8"), previous.get(key), operation)
    print(prefix, inputs.object_id, {key: f.candidate_commit for key, f in frozen.items()})
    return frozen, inputs


def develop_candidates(task, version: ReleaseVersion):
    app, actor, tid = task.app, task.actor, task.task_id
    with task.eng.registry.admit(0) as root, task.eng._git(root, task.project_id, tid) as git:
        with git.open_commit(task.source, task.base_commit) as (entries, read):
            base = {file.path: read(file) for file in entries.files if file.path in version.paths.values()}
    frozen = {}
    for profile in version.profiles:
        prefix = f"p4-{version.key}-{profile or 'reference'}"
        files = edits(version, base, profile)
        if profile is None:
            assets = load_reference_assets(Path.cwd())
            assert len(assets.required_check_ids) == 50
        else:
            assets = load_revision_assets(profile)
        if not frozen:
            plan = SetWorkPlanRequest(**guard(app.query(actor, tid)), plan=dict(
                contract=version.goal if profile is None else assets.requirement,
                developers=[dict(key=key, goal=files[key][0], writable_paths=[path], deliverable=path)
                            for key, path in version.paths.items()]))
            saved = app.set_work_plan(actor, tid, plan, idempotency_key=prefix + "-plan")
            assert saved.status_code == 200, saved.body.code
        if profile is not None:
            changes = [dict(key=key, goal=goal, action="modify") for key, (goal, _) in files.items()]
            view = app.query(actor, tid)
            goal = view.declaration.goal if profile == "body" else assets.requirement
            request = ReviseWorkPlanRequest(**guard(view), profile=profile,
                goal=goal, contract=assets.requirement, changes=changes)
            result = app.revise_work_plan(actor, tid, request, idempotency_key=prefix + "-revise")
            assert result.status_code == 200, result.body.code
        frozen, inputs = develop(task, assets, files, frozen, prefix)
    ids = {key: f.candidate_id for key, f in frozen.items()}
    request = ComposeCandidatesRequest(**guard(app.query(actor, tid)), candidate_ids=ids)
    selected = app.compose_candidates(actor, tid, request, idempotency_key=f"p4-{version.key}-combine")
    assert selected.status_code == 202, selected.body.code
    composition = app.query(actor, tid).latest_composition
    assert {item.key: item.candidate_id for item in composition.sources} == ids
    assert composition.input_set_ref == inputs
    if task.worker_running:
        result = task.client.retrieve_workflow("engineering-" + composition.operation_id).get_result()
    else:
        result = execute_composition(task.eng, composition.operation_id)
    assert result["state"] == "ready", result["code"]
    combined = app.query(actor, tid).latest_composition
    assert combined.base_commit == task.base_commit
    return ids, inputs, combined


def check_model_requests(connection):
    query = select(agent_model_requests.c.request_record_id)
    if os.environ.get("P5_REPAIRS") == "1":
        # 修复期间可能另外核查应急预算。这里只检查给演练工作区登记的配置。
        query = query.join(agent_runs).where(agent_runs.c.start_json["policy"]["model_config_id"].astext == "p4-local")
    assert connection.scalar(query) is None


def enqueue_candidate(task, version: ReleaseVersion, ids, inputs, combined):
    actor, tid = task.actor, task.task_id
    merges = MergeQueueApplication(task.pools.normal, task.pools.control,
        enqueue_operation=engineering_enqueuer(task.client, "integration"))
    candidate, = merges.for_task(actor, tid).candidates
    status = snapshot(task, combined.workspace_id)
    assert {c.path for c in status.changes} == set(version.paths.values())
    assert status.file_count == (33 if NOTES_TITLE_PATH in version.paths.values() else 32)
    assert candidate.candidate_id == combined.candidate_id and candidate.manifest_digest == status.current_manifest_digest
    view = task.app.query(actor, tid)
    queued = merges.enqueue(actor, tid, EnqueueMergeRequest(**guard(view), candidate_id=candidate.candidate_id),
                            idempotency_key=f"p4-{version.key}-enqueue")
    for _ in range(100):
        current = merges.query(actor, queued.entry_id)
        if current.entry.state not in ("queued", "preparing"):
            break
        sleep(1)
    assert current.entry.state == "awaiting_evidence", current.entry.state
    assert current.attempt.candidate_commit == candidate.candidate_commit
    assert current.entry.source_input_set_ref == inputs and current.review is None
    with task.pools.normal.connect() as conn:
        check_model_requests(conn)
    print(version.key, "队首候选", current.attempt.snapshot.candidate_commit,
          "本次改动", [(c.path, c.kind) for c in status.changes])
    return current, ids
