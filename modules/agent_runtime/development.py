"""开发候选版本校验、提交、跨轮自动衔接与未改动候选的安全恢复。"""

from sqlalchemy import select

from modules.builds.queries import build_view, read_build_intent
from modules.builds.tables import build_runs
from modules.common.errors import IdentityError, TaskBoundaryError
from modules.sync.tables import event_log
from modules.tasks.guards import read_task
from modules.tasks.tables import work_items
from modules.tasks.work_dependencies import submit_work_item_candidate
from modules.workspaces.handoff_gates import active_handoff
from modules.workspaces.operations import read_workspace_operation, read_workspace_row
from modules.workspaces.tables import current_workspaces as workspaces, workspace_candidates
from packages.contracts.workspaces.git import CandidateSnapshot, WorkspaceBinding
from .operations import _result_in_uow
from .tables import agent_runs


def _has_blocking_rework_for_candidate(connection, task, work_item_id: str, candidate_id: str) -> bool:
    from modules.tasks.rework_records import unresolved_rework

    return any(
        issue.get("severity") == "blocking" and issue.get("candidate_id") == candidate_id
        for issue in unresolved_rework(connection, task, work_item_id=work_item_id)
    )


def _current_submitted_candidate_snapshot(
    connection, task, item, workspace,
) -> CandidateSnapshot | None:
    """读取当前工作项已提交且与当前工作区绑定一致的候选快照（兼容单/多工作项）。"""
    requirements = item["run_requirements_json"] or {}
    submitted_id = requirements.get("submitted_candidate_id")
    cand = workspace_candidates.c
    if isinstance(submitted_id, str) and submitted_id:
        row = connection.execute(select(cand.snapshot_json).where(
            cand.candidate_id == submitted_id,
            cand.task_id == task["task_id"],
            cand.work_item_id == item["work_item_id"],
            cand.workspace_id == workspace["workspace_id"],
        )).mappings().one_or_none()
    else:
        if requirements.get("assignment"):
            return None
        row = connection.execute(
            select(cand.snapshot_json)
            .join(event_log, event_log.c.event_id == "workspace-receipt-" + cand.created_by_command_id)
            .where(
                cand.task_id == task["task_id"],
                cand.work_item_id == item["work_item_id"],
                cand.workspace_id == workspace["workspace_id"],
                cand.workspace_revision == workspace["workspace_revision"],
                cand.write_generation == workspace["write_generation"],
                event_log.c.payload["applicable"].as_boolean().is_(True),
            )
            .order_by(cand.created_at.desc(), cand.candidate_id.desc())
            .limit(1)
        ).mappings().one_or_none()
    if row is None or not row["snapshot_json"]:
        return None
    snapshot = CandidateSnapshot.model_validate(row["snapshot_json"])
    if snapshot.binding != WorkspaceBinding.model_validate(workspace["binding_json"]):
        return None
    return snapshot


def _latest_candidate_build_allows_promotion(connection, project_id: str, task_id: str, candidate_id: str) -> bool:
    """若本候选发起过本地镜像构建，只有最近一次构建成功才自动推进；未发起构建则放行。"""
    latest_build_op = connection.scalar(
        select(build_runs.c.operation_id).where(
            build_runs.c.project_id == project_id,
            build_runs.c.source_kind == "candidate",
            build_runs.c.task_id == task_id,
            build_runs.c.candidate_id == candidate_id,
        ).order_by(build_runs.c.accepted_at.desc(), build_runs.c.operation_id.desc()).limit(1)
    )
    if latest_build_op is None:
        return True
    try:
        _, build_record = read_build_intent(connection, latest_build_op)
        return build_view(connection, build_record).state == "succeeded"
    except Exception:
        return False


def promote_unannounced_submitted_candidate_in_uow(uow, task, run, request, handoff):
    """跨轮等待（如冻结候选后执行镜像构建）结束且工作区未再修改时，自动衔接为候选就绪。"""
    if (
        request.policy.role != "developer"
        or not isinstance(handoff, dict)
        or handoff.get("reason") != "agent_waiting_input"
        or handoff.get("candidate_operation_id")
    ):
        return handoff
    item = uow.connection.execute(select(
        work_items.c.work_item_id, work_items.c.state, work_items.c.run_requirements_json,
    ).where(
        work_items.c.task_id == task["task_id"],
        work_items.c.work_item_id == request.context.work_item_id,
    ).with_for_update()).mappings().one_or_none()
    if item is None or item["state"] != "submitted":
        return handoff
    workspace = uow.connection.execute(select(workspaces).where(
        workspaces.c.task_id == task["task_id"],
        workspaces.c.work_item_id == item["work_item_id"],
    ).with_for_update()).mappings().one_or_none()
    if (
        workspace is None
        or request.context.work_item_spec is None
        or request.context.work_item_spec.workspace is None
        or workspace["workspace_id"] != request.context.work_item_spec.workspace.workspace_id
        or active_handoff(uow.connection, workspace["workspace_id"]) is not None
    ):
        return handoff
    snapshot = _current_submitted_candidate_snapshot(uow.connection, task, item, workspace)
    if snapshot is None:
        return handoff
    if _has_blocking_rework_for_candidate(uow.connection, task, item["work_item_id"], snapshot.candidate_id):
        return handoff
    already_announced = uow.connection.scalar(select(agent_runs.c.run_id).where(
        agent_runs.c.session_id == request.runtime_input.session_id,
        agent_runs.c.run_id != run["run_id"],
        agent_runs.c.result_json["turn"]["reason_code"].astext == "agent_candidate_ready",
        agent_runs.c.result_json["handoff"]["candidate"]["candidate_id"].astext == snapshot.candidate_id,
    ).limit(1)) is not None
    if already_announced:
        return handoff
    if not _latest_candidate_build_allows_promotion(
        uow.connection, task["project_id"], task["task_id"], snapshot.candidate_id,
    ):
        return handoff
    freeze_op = snapshot.freeze_operation_id
    try:
        intent, _ = read_workspace_operation(uow.connection, freeze_op)
        if intent.result.kind != "candidate":
            return handoff
        result = _result_in_uow(uow, run["source_command_id"], request, freeze_op)
    except (TaskBoundaryError, IdentityError):
        return handoff
    if result is None:
        return handoff
    registration = result["registration"]
    if (
        not registration["applicable"]
        or workspace["binding_json"] != registration["binding_after"]
        or intent.result.workspace_id != request.context.work_item_spec.workspace.workspace_id
        or intent.request.input_set_ref != request.context.input_set_ref
        or intent.request.expected_control_revision != request.runtime_input.expected_task_control_revision
        or intent.request.expected_input_validity_revision != request.runtime_input.expected_input_validity_revision
    ):
        return handoff
    return {
        **handoff,
        "reason": "agent_candidate_ready",
        "next_action": "等待验收与合并队列推进。",
        "candidate_operation_id": freeze_op,
    }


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
    """后续开发轮次未改动工作区时，安全恢复原有已提交候选状态（兼容单/多工作项）。"""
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
    workspace = uow.connection.execute(select(workspaces).where(
        workspaces.c.task_id == task["task_id"],
        workspaces.c.work_item_id == item["work_item_id"],
    ).with_for_update()).mappings().one_or_none()
    if workspace is None or active_handoff(uow.connection, workspace["workspace_id"]) is not None:
        return False
    snapshot = _current_submitted_candidate_snapshot(uow.connection, task, item, workspace)
    if snapshot is None:
        return False
    if not (item["run_requirements_json"] or {}).get("submitted_candidate_id"):
        try:
            intent, _ = read_workspace_operation(uow.connection, snapshot.freeze_operation_id)
        except (TaskBoundaryError, IdentityError):
            return False
        if (
            intent.result.kind != "candidate"
            or intent.result.workspace_id != workspace["workspace_id"]
            or intent.request.input_set_ref != request.context.input_set_ref
            or intent.request.expected_control_revision != task["control_revision"]
            or intent.request.expected_input_validity_revision != task["input_validity_revision"]
        ):
            return False
    if _has_blocking_rework_for_candidate(uow.connection, task, item["work_item_id"], snapshot.candidate_id):
        return False
    return submit_work_item_candidate(uow.connection, snapshot)
