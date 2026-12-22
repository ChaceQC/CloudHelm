"""Read the current collaboration plan and its registered source for one coordination turn."""

from sqlalchemy import select

from modules.collaboration.fact_reads import bounded_rows
from modules.collaboration.facts import read_declaration
from modules.collaboration.messages import task_messages
from modules.collaboration.rework_records import unresolved_rework
from modules.collaboration.tables import work_items
from modules.collaboration.work_dependencies import current_submissions, waiting_for
from modules.collaboration.writable_paths import read_writable_paths
from modules.workspaces.tables import workspaces
from packages.contracts.p2.runtime import ContextSourceRead
from packages.contracts.p2.work_item_run import WorkItemRequirements


COORDINATOR_INSTRUCTIONS = (
    "你负责提出分工或返工建议。结合用户要求、基准源码、验收要求和 work_plan 里的进度做判断。"
    "source 是起始提交，不能据此推断候选版本的内容。current_submissions 列出依赖仍然有效的候选。"
    "只在需要核对最新进度时调用一次 task_read。不要轮询、写代码、派发工作或代替用户批准。"
    "返回一份 CoordinatorHandoff 供审核，然后结束本轮。用简体中文写明 summary 和 next_action。"
    "尚未分工且目标明确时用 plan_ready，提供完整的 plan。contract 要写清接口、输入输出和关键行为。"
    "如已有一人开工，第一项由原开发者继续，必须包含 written_paths 的全部文件。按剩余预算给尚未修改的文件增派同事。"
    "developers 包含 2 到 8 项，每项写明唯一的 key、goal、deliverable 和 writable_paths。"
    "每项至少分到一个文件，路径必须逐字取自 work_plan.buildable_paths，其中可以包含待新增的文件。"
    "同一文件只交给一人。平台另建 integration，不要分配该名称。"
    "只有确实需要对方先交代码才填 depends_on，不能循环依赖。可选的 budget_limit 合计不得超过任务预算。"
    "已有分工时用 rework_suggested，说明相关工作项、证据和下一步。没有返工依据时如实说明，不要重排分工。"
    "产品含义不明确或可写文件不足以分工时用 human_decision_required，列出需要用户选择的方案及影响。"
    "后两种情况的 plan 均为空。"
)


def read_work_plan(connection, task):
    """Read the shared interface once and distinguish stale submissions from usable dependencies."""
    from modules.collaboration.work_plan import written_paths
    from .task_summary import _read_budgets

    rows = bounded_rows(connection, select(work_items).where(
        work_items.c.task_id == task["task_id"],
    ).order_by(work_items.c.work_item_id), "work_items_scope_too_large")
    items = [WorkItemRequirements.model_validate(row["run_requirements_json"]) for row in rows]
    submitted = current_submissions(items)
    shared = next((item.assignment for item in items if item.assignment and item.assignment.key == "integration"), None)
    declaration = read_declaration(connection, task)
    budget, _ = _read_budgets(connection, task["task_id"], declaration.budget, {})
    solo = None if shared else connection.scalar(select(workspaces.c.workspace_id).where(
        workspaces.c.task_id == task["task_id"]))
    progress = []
    for row, item in zip(rows, items, strict=True):
        progress.append({
            "work_item_id": row["work_item_id"], "goal": row["goal"], "revision": row["revision"],
            "state": row["state"], "blocked_reason": row["blocked_reason"],
            "assignment": item.assignment.model_dump(mode="json", include={
                "key", "deliverable", "writable_paths", "depends_on", "budget_limit", "plan_revision", "transferred_to",
            }) if item.assignment else None,
            "waiting_for": waiting_for(item, submitted),
            "submitted_candidate_id": item.submitted_candidate_id,
            "dependency_candidates": item.dependency_candidates,
        })
    messages, truncated = task_messages(connection, task["task_id"])
    return {
        "task_id": task["task_id"], "task_version": task["version"], "state": task["state"],
        "recent_messages": [{"from": m.sender_key, "to": m.recipient_key, "question": m.correlation_id,
                             "kind": m.kind, "body": m.body[:256], "state": m.state} for m in messages],
        "messages_truncated": truncated,
        "goal": declaration.goal, "budget": budget.model_dump(mode="json"),
        "written_paths": written_paths(connection, solo) if solo else (),
        "contract": shared.contract if shared else None,
        "contract_revision": shared.contract_revision if shared else None,
        "buildable_paths": read_writable_paths(connection, task["project_id"], declaration),
        "work_items": progress, "current_submissions": submitted,
        "rework": [{key: issue[key] for key in (
            "issue_id", "work_item_id", "candidate_id", "state", "severity", "title", "path", "line", "previous_issue_ids",
        )} for issue in unresolved_rework(connection, task)],
    }


def read_coordinator_source(source_loader, source, context):
    """Use only the pinned manifest's digests for the notes API and its UI callers."""
    overview = source_loader(source, context.baseline_commit, context.source_reads)
    if context.source_reads:
        return overview
    excerpts = {"backend/app/routes.py": 120, "backend/openapi.json": 80,
                "frontend/src/api.ts": 120, "frontend/src/App.tsx": 160}
    reads = tuple(ContextSourceRead(path=entry["path"], digest=entry["digest"], purpose="source",
                                    max_lines=excerpts[entry["path"]])
                  for entry in overview["paths"] if entry["path"] in excerpts)
    return source_loader(source, context.baseline_commit, reads) if reads else overview
