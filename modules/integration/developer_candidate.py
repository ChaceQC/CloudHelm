"""核对开发工作区已保存的候选。读取代码不要求有合入目标分支的权限。"""

from sqlalchemy import BigInteger, select
from sqlalchemy.engine import Connection

from modules.collaboration.errors import TaskBoundaryError
from modules.collaboration.records import read_registered_reference, reference_key
from modules.collaboration.tables import task_inputs, work_items
from modules.integration.merge_builds import candidate_source_input_is_current, read_registered_candidate_source
from modules.workspaces.operations import read_workspace_operation
from modules.workspaces.queries import read_task_candidate_snapshot
from modules.workspaces.receipts import read_workspace_registration
from modules.workspaces.tables import current_workspaces as workspaces
from packages.contracts.common.references import EngineeringRef
from packages.contracts.workspaces.git import CandidateSnapshot, RegisteredGitSource


def read_developer_candidate(
    connection: Connection, task, candidate_id: str,
) -> tuple[CandidateSnapshot, RegisteredGitSource, EngineeringRef]:
    """调用方已锁定任务，并负责核对当前分工、提交的候选编号和操作权限。"""
    if not candidate_id.startswith("candidate-"):
        raise TaskBoundaryError("developer_candidate_not_current")
    snapshot = read_task_candidate_snapshot(connection, task, candidate_id)
    if snapshot.candidate_kind != "workspace_candidate":
        raise TaskBoundaryError("developer_candidate_not_current")
    intent, _ = read_workspace_operation(connection, snapshot.freeze_operation_id)
    inputs = intent.result.input_set_ref
    if intent.result.kind != "candidate" or intent.result.control_revision != task["control_revision"]:
        raise TaskBoundaryError("developer_candidate_not_current")
    if intent.result.input_validity_revision == task["input_validity_revision"]:
        if not candidate_source_input_is_current(connection, task, inputs):
            raise TaskBoundaryError("developer_candidate_not_current")
    else:
        # 只延续逐轮确认不受影响的开发项。核对原候选绑定的输入和共同代码来源，
        # 组合与验收始终使用当前输入，不沿用旧验收要求。
        requirements = work_items.c.run_requirements_json
        original = task_inputs.alias("original")
        current = connection.scalar(select(task_inputs.c.input_set_key)
            .join(original, (original.c.task_id == task_inputs.c.task_id) & (original.c.source_key == task_inputs.c.source_key))
            .join(work_items, work_items.c.task_id == task_inputs.c.task_id).where(
            task_inputs.c.task_id == task["task_id"],
            task_inputs.c.input_validity_revision == task["input_validity_revision"],
            original.c.input_validity_revision == intent.result.input_validity_revision,
            original.c.input_set_key == reference_key(task["project_id"], inputs),
            work_items.c.work_item_id == snapshot.binding.work_item_id,
            work_items.c.declaration_id == task["declaration_id"], work_items.c.state.in_(("submitted", "accepted")),
            requirements["assignment"]["key"].astext != "integration",
            requirements["submitted_candidate_id"].astext == candidate_id,
            requirements["continued_from"].astext.cast(BigInteger) <= intent.result.input_validity_revision,
            requirements["continued_through"].astext.cast(BigInteger) == task["input_validity_revision"]))
        if not current or task["input_status"] != "valid":
            raise TaskBoundaryError("developer_candidate_not_current")
        inputs = read_registered_reference(connection, task["project_id"], current).reference
    saved = read_workspace_registration(connection, intent)
    if saved is None or not saved.applicable or saved.receipt.snapshot != snapshot:
        raise TaskBoundaryError("developer_candidate_not_current")
    binding = snapshot.binding
    current = connection.scalar(select(workspaces.c.binding_json).where(
        workspaces.c.workspace_id == binding.workspace_id))
    if current != binding.model_dump(mode="json"):
        raise TaskBoundaryError("developer_candidate_not_current")
    return snapshot, read_registered_candidate_source(connection, binding), inputs
