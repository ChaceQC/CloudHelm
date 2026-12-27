"""Read the current collaboration plan and its registered source for one coordination turn."""

from sqlalchemy import select

from modules.collaboration.fact_reads import bounded_rows
from modules.collaboration.facts import read_declaration
from modules.collaboration.interface_proposals import list_interface_proposals
from modules.collaboration.messages import task_messages
from modules.collaboration.rework_records import unresolved_rework
from modules.collaboration.tables import work_items
from modules.collaboration.work_dependencies import current_submissions, waiting_for
from modules.collaboration.writable_paths import read_writable_paths
from modules.workspaces.tables import current_workspaces as workspaces
from packages.contracts.tasks.work_items import WorkItemRequirements


COORDINATOR_INSTRUCTIONS = (
    "你是任务协调者，负责三类工作：初始分工、接口变更提案复核和返工建议。"
    "结合用户需求、基准源码、验收要求和 work_plan 里的最新进度做判断。"
    "查看基准代码请用 code_list_files、code_repo_map、code_search 和 code_read_file（单轮最多并发 8 个只读调用）；"
    "需要看开发者已提交的改动时，用 work_plan.submitted_candidates 里的候选编号调用 peer_diff。"
    "只在确实需要刷新进度时调一次 task_read，不要轮询、不要写代码，也不要代替用户批准。"
    "每轮返回一份 CoordinatorHandoff 后结束，summary 和 next_action 用简洁直白的简体中文写清。\n"
    "1. 初始分工（尚未分工且目标明确）：输出 reason='plan_ready' 与完整 plan，proposal_decision 留空。"
    "contract 写清跨模块接口、数据结构与关键行为；developers 包含 2 到 8 项，每项给出唯一 key、goal、deliverable 和 writable_globs。"
    "writable_globs 必须落在 work_plan.buildable_paths 内且两两不重叠，平台另建 integration，不要占用该名称。"
    "如已有一人开工，首项由原开发者继续并包含全部 written_paths。新增服务、参数或凭据时指定一项同步更新 Compose 声明。"
    "只有明确需要先交代码才填 depends_on，不能循环依赖；可选 budget_limit 合计不超过任务预算。\n"
    "2. 接口变更提案复核（work_plan.interface_proposals 中存在 open 或 reviewing 提案）：优先处理最早的待复核提案，"
    "输出 reason='proposal_decided' 与完整 proposal_decision，plan 留空。"
    "批准（outcome='approved'）时必须给出更新后的完整共享契约 updated_contract、必要的 path_grants 或 path_transfers"
    "（都在项目允许范围内且两两不重叠，不要强行移走其他开发者已写过文件的路径），"
    "并通过 work_item_effects 标明每个开发项需要 modify、recheck 还是 unchanged 及简短指引 guidance，尽量保留未受影响开发项的产出。"
    "不采纳时用 outcome='rejected' 并说明替代做法；涉及破坏性需求分歧或需改写他人已写文件时用 outcome='human_decision_required' 交人工拍板。\n"
    "3. 返工建议或人工拍板（已有分工且无待复核提案）：有明确问题依据时用 reason='rework_suggested' 说明涉及工作项、问题与下一步；"
    "需求不明确或可写范围不足以分工时用 reason='human_decision_required' 列出选项与影响；这两种情况 plan 和 proposal_decision 均留空。"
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
                "key", "deliverable", "writable_globs", "depends_on", "budget_limit", "plan_revision", "transferred_to",
            }) if item.assignment else None,
            "waiting_for": waiting_for(item, submitted),
            "submitted_candidate_id": item.submitted_candidate_id,
            "dependency_candidates": item.dependency_candidates,
        })
    messages, truncated = task_messages(connection, task["task_id"])
    open_proposals = list_interface_proposals(connection, task["task_id"], state="open", limit=8)
    decided_proposals = list_interface_proposals(connection, task["task_id"], state="decided", limit=8)
    submitted_candidates = {
        item.assignment.key: item.submitted_candidate_id
        for item in items
        if item.assignment
        and item.assignment.key != "integration"
        and item.assignment.transferred_to is None
        and item.submitted_candidate_id is not None
    }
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
        "submitted_candidates": submitted_candidates,
        "interface_proposals": [
            proposal.model_dump(mode="json") for proposal in (*open_proposals, *decided_proposals)
        ],
        "rework": [{key: issue[key] for key in (
            "issue_id", "work_item_id", "candidate_id", "state", "severity", "title", "path", "line", "previous_issue_ids",
        )} for issue in unresolved_rework(connection, task)],
    }


def read_coordinator_source(source_loader, source, context):
    """返回基准提交的文件列表概览和显式引用的源码片段，具体文件由协调员按需通过只读代码工具查看。"""
    return source_loader(source, context.baseline_commit, context.source_reads)
