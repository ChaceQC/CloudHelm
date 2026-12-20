"""提交 ORM 和迁移两个候选，使用最终需求版本组合并进入合并队列。"""

from contextlib import closing

from sqlalchemy import select

from database.uow import UnitOfWork
from modules.agent_runtime.admission import current_run
from modules.agent_runtime.tables import agent_model_requests
from modules.collaboration.revision_inputs import load_revision_assets
from modules.integration.composition_runtime import execute_composition
from modules.integration.merge_queue import MergeQueueApplication
from modules.workflow.engineering_enqueuers import engineering_enqueuer
from modules.workspaces.file_operations import WorkspaceFileService
from packages.contracts.p1.workspace_git import WorkspaceFile, content_digest
from packages.contracts.p1.workspace_requests import (
    MaterializeWorkspaceRequest, MutateWorkspaceFileRequest, SubmitWorkspaceCandidateRequest,
)
from packages.contracts.p2.composition import ComposeCandidatesRequest
from packages.contracts.p2.merge_queue import EnqueueMergeRequest
from packages.contracts.p2.task_agent import CancelAgentRunRequest, StartTaskAgentRequest
from packages.contracts.p2.work_plan import ReviseWorkPlanRequest, SetWorkPlanRequest
from scripts.p4_release_project import COMMIT, guard

PATHS = {"orm": "backend/app/models.py", "migration": "backend/migrations/versions/0003_notes_title.py"}


def edits(base, revised):
    columns = '"title", "id"' if revised else '"title"'
    old = 'Index("ix_notes_updated_at", "updated_at"),'
    orm = base.replace(old, f'{old} Index("ix_notes_title", {columns}),')
    migration = f'''"""Index notes by title."""

from alembic import op

revision = "0003_notes_title"
down_revision = "0002_add_updated_at_index"


def upgrade() -> None:
    op.create_index("ix_notes_title", "notes", [{columns}])


def downgrade() -> None:
    op.drop_index("ix_notes_title", table_name="notes")
'''
    return {
        "orm": (f"在 NoteRecord 中为 {columns} 声明非唯一索引 ix_notes_title。", orm),
        "migration": (f"在 0002 后新增 0003，为 {columns} 建非唯一索引 ix_notes_title。", migration),
    }


def snapshot(task, workspace_id):
    spec = task.spaces.read_spec(task.actor, workspace_id)
    with (
        task.eng.registry.admit(0) as storage,
        task.eng._git(storage, task.project_id) as git,
        closing(WorkspaceFileService(storage.workspace_root, git, lambda _: spec)) as service,
    ):
        status = service.status(spec.materialization_operation_id)
        assert not status.files_truncated and not status.unresolved_operations
        return status


def submit(task, context, content, prior):
    app, actor, tid, engineering, spaces = task.app, task.actor, task.task_id, task.eng, task.spaces
    item = context.work_item_spec
    path, = item.writable_paths
    binding = item.workspace
    wid = binding.workspace_id
    key = item.assignment.key + ("-revised" if prior else "-initial")

    def execute(accepted):
        assert accepted.status_code == 202, accepted.body.code
        op = accepted.body.operation_id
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
    assert (before is None) == (key == "migration-initial")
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
    assert frozen.parent_commit == COMMIT and frozen.manifest_digest == status.current_manifest_digest
    assert spaces.query_candidate(actor, wid, frozen.candidate_id).snapshot == frozen
    return frozen


def develop(task, assets, files, previous):
    app, actor, tid = task.app, task.actor, task.task_id
    changes = [dict(key=key, goal=goal, action="modify") for key, (goal, _) in files.items()]
    request = ReviseWorkPlanRequest(**guard(app.query(actor, tid)), profile=assets.profile,
        goal=assets.requirement, contract=assets.requirement, changes=changes)
    result = app.revise_work_plan(actor, tid, request, idempotency_key=assets.profile)
    assert result.status_code == 200, result.body.code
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
        start = StartTaskAgentRequest(**guard(app.query(actor, tid)), work_item_id=item.work_item_id, **resume)
        status, queued = task.agents.start(actor, tid, start, idempotency_key=assets.profile + "-" + key)
        assert status == 202 and queued.state == "queued", queued.code
        with UnitOfWork(task.worker.normal) as uow:
            _, _, _, started, _ = current_run(uow, queued.run_id)
        context = started.context
        assert context.work_item_spec.required_check_ids == assets.required_check_ids
        assert context.acceptance_assets_ref == after.declaration.acceptance_assets_ref
        assert inputs in (None, context.input_set_ref)
        inputs = context.input_set_ref
        cancel = CancelAgentRunRequest(**guard(app.query(actor, tid)), reason="只登记会话和工作区，不请求模型。")
        status, stopped = task.agents.cancel_run(actor, tid, queued.run_id, cancel, idempotency_key=queued.run_id + "-stop")
        assert status == 200 and stopped.state == "interrupted", stopped.code
        frozen[key] = submit(task, context, content.encode("utf-8"), previous.get(key))
    print(assets.profile, inputs.object_id, {key: f.candidate_commit for key, f in frozen.items()})
    return frozen, inputs


def prepare(task):
    app, actor, tid = task.app, task.actor, task.task_id
    with task.eng.registry.admit(0) as root, task.eng._git(root, task.project_id) as git:
        source = task.source
        with git.open_commit(source, COMMIT) as (entries, read):
            base = read(next(file for file in entries.files if file.path == PATHS["orm"])).decode("utf-8")
    initial = load_revision_assets("migration-initial")
    files = edits(base, False)
    plan = SetWorkPlanRequest(**guard(app.query(actor, tid)), plan=dict(contract=initial.requirement,
        developers=[dict(key=key, goal=files[key][0], writable_paths=[path], deliverable=path)
                    for key, path in PATHS.items()]))
    saved = app.set_work_plan(actor, tid, plan, idempotency_key="p4-plan")
    assert saved.status_code == 200, saved.body.code
    previous, _ = develop(task, initial, files, {})
    frozen, inputs = develop(task, load_revision_assets("migration-revised"), edits(base, True), previous)
    ids = {key: f.candidate_id for key, f in frozen.items()}
    request = ComposeCandidatesRequest(**guard(app.query(actor, tid)), candidate_ids=ids)
    selected = app.compose_candidates(actor, tid, request, idempotency_key="p4-combine")
    assert selected.status_code == 202, selected.body.code
    composition = app.query(actor, tid).latest_composition
    assert {item.key: item.candidate_id for item in composition.sources} == ids
    assert composition.input_set_ref == inputs
    result = execute_composition(task.eng, composition.operation_id)
    assert result["state"] == "ready", result["code"]
    view = app.query(actor, tid)
    combined = view.latest_composition
    status = snapshot(task, combined.workspace_id)
    assert {c.path for c in status.changes} == set(PATHS.values()) and status.file_count == 33
    merges = MergeQueueApplication(task.pools.normal, task.pools.control,
        enqueue_operation=engineering_enqueuer(task.client, "integration"))
    candidate, = merges.for_task(actor, tid).candidates
    assert candidate.candidate_id == combined.candidate_id and candidate.manifest_digest == status.current_manifest_digest
    queued = merges.enqueue(actor, tid, EnqueueMergeRequest(**guard(view), candidate_id=candidate.candidate_id),
                            idempotency_key="p4-enqueue")
    task.eng.merge_operation("merge-prepare-" + queued.attempt_id)
    current = merges.query(actor, queued.entry_id)
    assert current.entry.state == "awaiting_evidence", current.entry.state
    assert current.attempt.snapshot.manifest_digest == candidate.manifest_digest
    assert current.entry.source_input_set_ref == inputs and current.review is None
    with task.pools.normal.connect() as conn:
        assert conn.scalar(select(agent_model_requests.c.request_record_id)) is None
    print("队首候选", current.attempt.snapshot.candidate_commit, "差异", [(c.path, c.kind) for c in status.changes])
    return current, ids
