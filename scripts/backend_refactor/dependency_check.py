"""DEV-01。用临时 PostgreSQL 和 Git 检查上游改动、迟到的冻结结果和事务回滚。"""

from unittest import TestCase
from unittest.mock import patch

from sqlalchemy import select

from database.uow import DatabaseFailure
from modules.agent_runtime.registration import read_agent_workspace
from modules.collaboration import work_dependencies
from modules.collaboration.application import TaskApplication
from modules.collaboration.errors import TaskBoundaryError
from modules.collaboration.guards import read_task
from modules.collaboration.records import reference_key
from modules.collaboration.tables import work_items
from modules.collaboration.work_item_mutations import update_work_item
from modules.integration.composition_runtime import execute_composition
from modules.integration.merge_validity import merge_composition
from modules.projects.deployment_adoption import create_project_task
from packages.contracts.p1.workspace_requests import MaterializeWorkspaceRequest, SubmitWorkspaceCandidateRequest
from packages.contracts.p2.composition import ComposeCandidatesRequest
from packages.contracts.p2.task_agent import CancelAgentRunRequest, StartTaskAgentRequest
from packages.contracts.p2.work_plan import SetWorkPlanRequest
from scripts.backend_refactor.task_fixture import PROJECT, task_project
from scripts.p4_sessions_fixture import guard, isolated_hub, services
from scripts.p4_sessions_workspace import edit, engineering, execute, status, workspace_guard

EDITION = "site/src/edition.js"
PAGE = "site/src/app.js"


def _freeze(hub, workspace, inputs, key):
    current = status(hub, workspace)
    request = SubmitWorkspaceCandidateRequest(**workspace_guard(hub, current.binding, inputs),
                                              expected_manifest_digest=current.current_manifest_digest)
    result = hub.spaces.submit_candidate(hub.actor, workspace, request, idempotency_key=key)
    assert result.status_code == 202, result.body.code
    return result


def _compose(hub, worker, task_id, candidates, key):
    task = hub.tasks.query(hub.actor, task_id)
    request = ComposeCandidatesRequest(**guard(task), candidate_ids=candidates)
    queued = hub.tasks.compose_candidates(hub.actor, task_id, request, idempotency_key=key)
    assert queued.status_code == 202, queued.body.code
    plan = hub.tasks.query(hub.actor, task_id).latest_composition
    result = execute_composition(worker, plan.operation_id)
    assert result["state"] == "ready", result["code"]
    with hub.api.normal.begin() as db:
        snapshot, _, _, sources = merge_composition(db, read_task(db, task_id))
        assert {item.candidate_id for item in sources.values()} == {*candidates.values(), snapshot.candidate_id}
    return snapshot


def _prepare(hub, worker, request):
    actor = hub.actor
    created = create_project_task(hub.agents, actor, PROJECT, request, "dependency")
    tasks = TaskApplication(hub.worker.normal, hub.worker.control, hub.client)
    assert tasks.run_initial(created.task.command_id).outcome == "ready"
    task_id, inputs = created.task.task_id, created.input_set_ref
    plan = SetWorkPlanRequest(**guard(hub.tasks.query(actor, task_id)), plan={
        "contract": "页面显示 edition.js 导出的版本名",
        "developers": [
            dict(key="a", goal="更新版本名", deliverable="版本名", writable_globs=[EDITION]),
            dict(key="b", goal="显示版本名", deliverable="页面", writable_globs=[PAGE], depends_on=["a"]),
        ],
    })
    saved = hub.tasks.set_work_plan(actor, task_id, plan, idempotency_key="plan")
    assert saved.status_code == 200, saved.body.code
    spaces, candidates = {}, {}
    for key, path, content in (("a", EDITION, b"export default 'v1';\n"),
                               ("b", PAGE, b"import edition from './edition.js'; document.title = edition;\n")):
        task = hub.tasks.query(actor, task_id)
        item = next(item for item in task.work_items if item.assignment.key == key)
        assert item.state == "ready" and item.dependency_candidates == candidates
        start = StartTaskAgentRequest(**guard(task), work_item_id=item.work_item_id)
        code, run = hub.agents.start(actor, task_id, start, idempotency_key="start-" + key)
        assert code == 202, run.code
        cancel = CancelAgentRunRequest(**guard(hub.tasks.query(actor, task_id)), reason="本地编辑工作区")
        code, stopped = hub.agents.cancel_run(actor, task_id, run.run_id, cancel, idempotency_key="stop-" + key)
        assert code == 200, stopped.code
        with hub.api.normal.connect() as db:
            binding = read_agent_workspace(db, task_id, item.work_item_id)
        spaces[key] = binding.workspace_id
        checkout = MaterializeWorkspaceRequest(**workspace_guard(hub, binding, inputs))
        execute(hub, worker, hub.spaces.materialize(actor, spaces[key], checkout, idempotency_key="open-" + key))
        edit(hub, worker, spaces[key], inputs, path, content)
        candidates[key] = execute(hub, worker, _freeze(hub, spaces[key], inputs, key + "-1")).snapshot.candidate_id
    original = _compose(hub, worker, task_id, candidates, "compose-1")

    # 只为检查两列是否同时清空，借用临时项目已有的两个引用模拟旧组合已接受。
    view = hub.tasks.query(actor, task_id)
    with hub.worker.normal.begin() as db:
        task = read_task(db, task_id, for_update=True)
        row = db.execute(select(work_items).where(
            work_items.c.work_item_id == original.binding.work_item_id)).mappings().one()
        update_work_item(db, task, row, state="accepted", accepted_input_set_key=reference_key(PROJECT, inputs),
                         acceptance_evidence_key=reference_key(PROJECT, view.declaration.acceptance_assets_ref))
    return task_id, inputs, spaces, original


def check(hub, worker, request):
    task_id, inputs, spaces, original = _prepare(hub, worker, request)
    a, b = spaces["a"], spaces["b"]
    late = _freeze(hub, b, inputs, "b-late").body.operation_id
    # 文件已冻结，登记结果前中断。稍后由 Worker 按原操作编号查询。
    with patch.object(worker.workspaces, "finish_candidate", side_effect=InterruptedError):
        with TestCase().assertRaises(InterruptedError):
            worker.workspace_operation(late)

    def fail_downstream(db, task, row, **values):
        # A 已撤回提交。让 PostgreSQL 在修改下游行时拒绝写入。
        if row["work_item_id"] == original.binding.work_item_id:
            values["state"] = "invalid"
        return update_work_item(db, task, row, **values)

    before = hub.tasks.query(hub.actor, task_id)
    assert any(item.state == "accepted" and item.accepted_input_set_ref == inputs for item in before.work_items)
    with patch.object(work_dependencies, "update_work_item", fail_downstream):
        with TestCase().assertRaisesRegex(DatabaseFailure, "^database_operation_failed$"):
            edit(hub, worker, a, inputs, EDITION, b"export default 'v2';\n")
    after = hub.tasks.query(hub.actor, task_id)
    assert after.version == before.version and after.work_items == before.work_items
    edit(hub, worker, a, inputs, EDITION, b"export default 'v2';\n")
    items = {item.assignment.key: item for item in hub.tasks.query(hub.actor, task_id).work_items}
    assert items["b"].state == "blocked" and items["b"].waiting_for == ("a",)
    assert items["integration"].waiting_for == ("a", "b")
    new_a = execute(hub, worker, _freeze(hub, a, inputs, "a-2")).snapshot.candidate_id
    ready = hub.tasks.query(hub.actor, task_id)
    items = {item.assignment.key: item for item in ready.work_items}
    assert items["b"].state == "ready" and items["b"].dependency_candidates == {"a": new_a}
    assert items["integration"].state == "blocked" and items["integration"].waiting_for == ("b",)
    assert items["b"].submitted_candidate_id is None and items["integration"].submitted_candidate_id is None
    assert worker.workspace_operation(late)["state"] == "registered"
    saved = hub.spaces.query_operation(hub.actor, b, late).registration
    assert not saved.applicable and saved.receipt.snapshot.freeze_operation_id == late
    assert hub.spaces.query_candidate(hub.actor, b, saved.receipt.snapshot.candidate_id).snapshot == saved.receipt.snapshot
    assert hub.tasks.query(hub.actor, task_id).work_items == ready.work_items
    with hub.api.normal.begin() as db:
        assert db.execute(select(work_items.c.accepted_input_set_key, work_items.c.acceptance_evidence_key).where(
            work_items.c.work_item_id == original.binding.work_item_id)).one() == (None, None)
        with TestCase().assertRaisesRegex(TaskBoundaryError, "^merge_inputs_not_current$"):
            merge_composition(db, read_task(db, task_id))
    edit(hub, worker, b, inputs, PAGE, b"import edition from './edition.js'; document.title = 'Site ' + edition;\n")
    new_b = execute(hub, worker, _freeze(hub, b, inputs, "b-2")).snapshot.candidate_id
    current = _compose(hub, worker, task_id, {"a": new_a, "b": new_b}, "compose-2")
    assert current.candidate_commit != original.candidate_commit
    print("下游写入失败后整笔回滚。A 更新后旧组合失效，B 迟到的冻结结果只留档，重新提交后组合成功。")


if __name__ == "__main__":
    with isolated_hub() as source, services(*source) as hub, task_project(hub) as request, engineering(hub) as worker:
        check(hub, worker, request)
