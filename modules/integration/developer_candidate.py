"""核对开发工作区已保存的候选。读取代码不要求有合入目标分支的权限。"""

from sqlalchemy import select
from sqlalchemy.engine import Connection

from modules.collaboration.errors import TaskBoundaryError
from modules.delivery.commands import _candidate
from modules.integration.merge_builds import candidate_source_input_is_current, read_registered_candidate_source
from modules.workspaces.operations import read_workspace_operation
from modules.workspaces.receipts import read_workspace_registration
from modules.workspaces.tables import workspaces
from packages.contracts.p0.engineering_contracts import EngineeringRef
from packages.contracts.p1.workspace_git import CandidateSnapshot, RegisteredGitSource


def read_developer_candidate(
    connection: Connection, task, candidate_id: str,
) -> tuple[CandidateSnapshot, RegisteredGitSource, EngineeringRef]:
    """调用方已锁定任务，并负责核对当前分工、提交的候选编号和操作权限。"""
    if not candidate_id.startswith("candidate-"):
        raise TaskBoundaryError("developer_candidate_not_current")
    snapshot = _candidate(connection, task, candidate_id)
    intent, _ = read_workspace_operation(connection, snapshot.freeze_operation_id)
    inputs = intent.result.input_set_ref
    if (intent.result.kind != "candidate" or intent.result.control_revision != task["control_revision"]
            or intent.result.input_validity_revision != task["input_validity_revision"]
            or not candidate_source_input_is_current(connection, task, inputs)):
        raise TaskBoundaryError("developer_candidate_not_current")
    saved = read_workspace_registration(connection, intent)
    if saved is None or not saved.applicable or saved.receipt.snapshot != snapshot:
        raise TaskBoundaryError("developer_candidate_not_current")
    binding = snapshot.binding
    current = connection.scalar(select(workspaces.c.binding_json).where(
        workspaces.c.workspace_id == binding.workspace_id))
    if current != binding.model_dump(mode="json"):
        raise TaskBoundaryError("developer_candidate_not_current")
    return snapshot, read_registered_candidate_source(connection, binding), inputs
