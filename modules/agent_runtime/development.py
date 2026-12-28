"""开发候选版本校验、提交与未改动候选的安全恢复。"""

from sqlalchemy import select

from modules.common.errors import TaskBoundaryError
from modules.tasks.guards import read_task
from modules.tasks.tables import work_items
from modules.tasks.work_dependencies import submit_work_item_candidate
from modules.workspaces.operations import read_workspace_operation, read_workspace_row
from modules.workspaces.tables import current_workspaces as workspaces, workspace_candidates
from packages.contracts.workspaces.git import CandidateSnapshot, WorkspaceBinding
from .operations import _result_in_uow


def _has_blocking_rework_for_candidate(connection, task, work_item_id: str, candidate_id: str) -> bool:
    from modules.tasks.rework_records import unresolved_rework

    return any(
        issue.get("severity") == "blocking" and issue.get("candidate_id") == candidate_id
        for issue in unresolved_rework(connection, task, work_item_id=work_item_id)
    )


def resolve_candidate_handoff_in_uow(uow, run, request, handoff, *, task=None) -> bool:
    """核验已登记的候选冻结操作并提交工作项候选，不以模型文本替代工程记录。"""
    if handoff.get("reason") != "agent_candidate_ready":
        return False
    operation_id = handoff.get("candidate_operation_id")
    if not isinstance(operation_id, str) or not operation_id:
        raise TaskBoundaryError("agent_candidate_operation_required")
    if operation_id.startswith("candidate-"):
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
    """后续开发轮次未改动工作区时，安全恢复原有已提交候选状态。"""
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
