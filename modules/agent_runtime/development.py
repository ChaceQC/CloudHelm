"""Development feedback and handoffs on the existing Run and operation chain."""

from collections import deque

from sqlalchemy import select

from modules.common.errors import TaskBoundaryError
from modules.tasks.guards import read_task
from modules.tasks.tables import work_items
from modules.tasks.work_dependencies import submit_work_item_candidate
from modules.workspaces.operations import read_workspace_operation, read_workspace_row
from modules.workspaces.tables import current_workspaces as workspaces, workspace_candidates
from packages.contracts.workspaces.git import CandidateSnapshot, WorkspaceBinding
from .operations import operation_payload_digest, _result_in_uow
from modules.common.text_safety import safe_context_text


class DevelopmentLoop:
    def __init__(self, max_no_progress_calls):
        self.limit = max_no_progress_calls
        self.repeated = 0
        self.calls = 0
        self.seen = set()
        self.feedback = deque(maxlen=4)

    def observe(self, name, arguments, tool_call_id, result):
        digest = operation_payload_digest(result)
        feedback = result
        if name in {"workspace.run_test", "workspace.run_lint", "workspace.http_probe", "sandbox.exec"}:
            feedback = {key: value for key, value in result.items()
                        if key not in {"started_at", "finished_at", "evidence_digest"}}
        elif name == "query_operation":
            feedback = {key: result[key] for key in ("operation_id", "state", "execution_state", "result")}
        elif name == "web.search" and isinstance(result, dict):
            feedback = {
                "status": result.get("status"),
                "code": result.get("code"),
                "query": result.get("query"),
                "urls": [item.get("url") for item in (result.get("results") or ()) if isinstance(item, dict)],
            }
        elif name == "web.fetch" and isinstance(result, dict):
            feedback = {
                "status": result.get("status"),
                "code": result.get("code"),
                "final_url": result.get("final_url") or result.get("url"),
                "status_code": result.get("status_code"),
                "truncated": result.get("truncated"),
                "text_digest": operation_payload_digest(result.get("text", "")),
            }
        fingerprint = operation_payload_digest([name, arguments, feedback])
        self.repeated = self.repeated + 1 if fingerprint in self.seen else 0
        self.seen.add(fingerprint)
        self.calls += 1
        entry = {"tool": name, "tool_call_id": tool_call_id, "result_digest": digest}
        if isinstance(result, dict):
            status = result.get("status") or result.get("state")
            if isinstance(status, str) and status:
                entry["status"] = status
            code = result.get("code")
            if isinstance(code, str) and code:
                entry["code"] = code
        path = None
        if isinstance(result, dict) and isinstance(result.get("path"), str) and result["path"]:
            path = result["path"]
        elif isinstance(arguments, dict) and isinstance(arguments.get("path"), str) and arguments["path"]:
            path = arguments["path"]
        if path:
            entry["path"] = safe_context_text(path)[:256]
        self.feedback.append(entry)

    def stop_reason(self):
        return "agent_no_progress" if self.repeated >= self.limit else None

    def _recent_clues(self) -> str:
        clues = []
        for item in list(self.feedback)[-3:]:
            parts = []
            if item.get("code"):
                parts.append(str(item["code"]))
            elif item.get("status"):
                parts.append(str(item["status"]))
            if item.get("path"):
                parts.append(str(item["path"]))
            label = f"{item['tool']}（{'，'.join(parts)}）" if parts else str(item["tool"])
            if label not in clues:
                clues.append(label)
        return "、".join(clues)

    def _stop_messages(self, stop_reason: str) -> tuple[str, str]:
        clues = self._recent_clues()
        if stop_reason == "agent_no_progress":
            if clues:
                summary = f"连续 {self.repeated} 次工具调用重复返回相同结果，达到无进展上限（{self.limit} 次）后停止；最近调用：{clues}。"
            else:
                summary = f"连续 {self.repeated} 次工具调用未产生新进展，达到上限（{self.limit} 次）后停止。"
            return summary, "请核对最近报错或重复调用的工具及文件路径，调整修改方案后再继续。"
        if stop_reason == "agent_run_cancelled":
            return "本轮开发运行已收到取消请求并在安全边界停止。", "请检查已提交历史与在途操作状态后再决定是否继续。"
        if stop_reason == "agent_run_deadline_exceeded":
            return "本轮开发运行已达到时间上限并停止。", "请查看当前已完成改动，确认后可重新续跑。"
        summary = f"运行因 {stop_reason} 停止；最近调用：{clues}。" if clues else f"运行因 {stop_reason} 在安全边界停止。"
        return summary, "请检查已提交的对话记录、最近工具报错和原操作状态后再决定下一步。"

    def handoff(self, output, stop_reason):
        if output is None and stop_reason is None:
            return None
        if output is None and stop_reason == "agent_output_token_limit":
            return {
                "reason": "agent_output_token_limit",
                "summary": "模型单次思考与输出达到 Token 上限，已保留本轮已完成的工具调用记录，等待自动续跑继续执行。",
                "next_action": "请直接基于已有上下文收敛思考并执行代码修改或提交候选。",
                "candidate_operation_id": None,
                "tool_calls": self.calls, "repeated_feedback_calls": self.repeated,
                "max_no_progress_calls": self.limit, "recent_feedback": list(self.feedback),
            }
        if output is not None:
            summary = safe_context_text(output.summary)
            next_action = safe_context_text(output.next_action)
        else:
            summary, next_action = self._stop_messages(stop_reason)
        return {
            "reason": stop_reason or "agent_" + output.reason,
            "summary": summary,
            "next_action": next_action,
            "candidate_operation_id": output.candidate_operation_id if output else None,
            "tool_calls": self.calls, "repeated_feedback_calls": self.repeated,
            "max_no_progress_calls": self.limit, "recent_feedback": list(self.feedback),
        }


def _has_blocking_rework_for_candidate(connection, task, work_item_id: str, candidate_id: str) -> bool:
    from modules.tasks.rework_records import unresolved_rework

    return any(
        issue.get("severity") == "blocking" and issue.get("candidate_id") == candidate_id
        for issue in unresolved_rework(connection, task, work_item_id=work_item_id)
    )


def resolve_candidate_handoff_in_uow(uow, run, request, handoff, *, task=None) -> bool:
    """Model explanations cannot promote an accepted or stale freeze to a delivery."""
    if handoff["reason"] != "agent_candidate_ready":
        return False
    operation_id = handoff["candidate_operation_id"]
    if isinstance(operation_id, str) and operation_id.startswith("candidate-"):
        workspace_id = request.context.work_item_spec.workspace.workspace_id
        snapshot_json = uow.connection.scalar(select(workspace_candidates.c.snapshot_json).where(
            workspace_candidates.c.candidate_id == operation_id,
            workspace_candidates.c.task_id == request.runtime_input.task_id,
            workspace_candidates.c.work_item_id == request.context.work_item_id,
            workspace_candidates.c.workspace_id == workspace_id,
        ))
        freeze_op = snapshot_json.get("freeze_operation_id") if isinstance(snapshot_json, dict) else None
        if isinstance(freeze_op, str) and freeze_op:
            operation_id = freeze_op
            handoff["candidate_operation_id"] = freeze_op
    intent, _ = read_workspace_operation(uow.connection, operation_id)
    if intent.result.kind != "candidate":
        raise TaskBoundaryError("agent_candidate_operation_required")
    result = _result_in_uow(uow, run["source_command_id"], request, operation_id)
    if result is None:
        raise TaskBoundaryError("agent_candidate_not_ready")
    registration = result["registration"]
    workspace = read_workspace_row(uow.connection, intent.result.workspace_id, for_update=True)
    if (not registration["applicable"] or workspace["binding_json"] != registration["binding_after"]
            or intent.result.workspace_id != request.context.work_item_spec.workspace.workspace_id
            or intent.request.input_set_ref != request.context.input_set_ref
            or intent.request.expected_control_revision != request.runtime_input.expected_task_control_revision
            or intent.request.expected_input_validity_revision != request.runtime_input.expected_input_validity_revision):
        raise TaskBoundaryError("agent_candidate_not_current")
    snapshot = CandidateSnapshot.model_validate(registration["receipt"]["snapshot"])
    item = uow.connection.execute(select(
        work_items.c.state, work_items.c.run_requirements_json,
    ).where(
        work_items.c.task_id == snapshot.binding.task_id,
        work_items.c.work_item_id == snapshot.binding.work_item_id,
    ).with_for_update()).mappings().one_or_none()
    if item is None:
        raise TaskBoundaryError("agent_candidate_not_current")
    requirements = item["run_requirements_json"]
    current_submitted = requirements.get("submitted_candidate_id")
    # 上游更换候选时会清掉下游提交。旧 Run 不能用原冻结记录恢复它。
    if requirements.get("assignment") and current_submitted != snapshot.candidate_id:
        raise TaskBoundaryError("agent_candidate_not_current")
    restored = False
    if item["state"] != "submitted" or current_submitted != snapshot.candidate_id:
        task_row = task if task is not None else read_task(uow.connection, snapshot.binding.task_id)
        if _has_blocking_rework_for_candidate(
            uow.connection, task_row, snapshot.binding.work_item_id, snapshot.candidate_id,
        ):
            raise TaskBoundaryError("agent_candidate_not_current")
        if not submit_work_item_candidate(uow.connection, snapshot):
            raise TaskBoundaryError("agent_candidate_not_current")
        restored = True
    handoff["candidate"] = registration["receipt"]["snapshot"]
    handoff["input_set"] = request.context.input_set_ref.model_dump(mode="json")
    return restored


def restore_untouched_candidate_in_uow(uow, task, request) -> bool:
    """Restore submitted state if a follow-up developer run ended without modifying the workspace."""
    if request.policy.role != "developer":
        return False
    item = uow.connection.execute(select(
        work_items.c.work_item_id, work_items.c.state, work_items.c.run_requirements_json,
    ).where(
        work_items.c.task_id == task["task_id"],
        work_items.c.work_item_id == request.context.work_item_id,
    ).with_for_update()).mappings().one_or_none()
    if item is None or item["state"] != "running":
        return False
    submitted_id = (item["run_requirements_json"] or {}).get("submitted_candidate_id")
    if not isinstance(submitted_id, str) or not submitted_id:
        return False
    workspace = uow.connection.execute(select(workspaces).where(
        workspaces.c.task_id == task["task_id"],
        workspaces.c.work_item_id == item["work_item_id"],
    ).with_for_update()).mappings().one_or_none()
    if workspace is None:
        return False
    from modules.workspaces.handoff_gates import active_handoff

    if active_handoff(uow.connection, workspace["workspace_id"]) is not None:
        return False
    cand = uow.connection.execute(select(workspace_candidates.c.snapshot_json).where(
        workspace_candidates.c.candidate_id == submitted_id,
        workspace_candidates.c.task_id == task["task_id"],
        workspace_candidates.c.work_item_id == item["work_item_id"],
        workspace_candidates.c.workspace_id == workspace["workspace_id"],
    )).mappings().one_or_none()
    if cand is None or not cand["snapshot_json"]:
        return False
    snapshot = CandidateSnapshot.model_validate(cand["snapshot_json"])
    if snapshot.binding != WorkspaceBinding.model_validate(workspace["binding_json"]):
        return False
    if _has_blocking_rework_for_candidate(uow.connection, task, item["work_item_id"], snapshot.candidate_id):
        return False
    return submit_work_item_candidate(uow.connection, snapshot)
