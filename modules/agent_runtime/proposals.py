"""开发与协调会话调用的接口变更提案工具网关。"""

from __future__ import annotations

from typing import Any

from pydantic_ai.exceptions import CallDeferred
from sqlalchemy import select

from database.uow import UnitOfWork
from modules.common.errors import TaskBoundaryError
from modules.tasks.interface_proposals import (
    TERMINAL_PROPOSAL_STATES,
    list_interface_proposals_in_uow,
    read_interface_proposal_in_uow,
    submit_interface_proposal_in_uow,
)
from modules.tasks.tables import work_items
from modules.identity.actors import actor_for_command
from modules.common.errors import IdentityError
from packages.contracts.agent.runtime import RuntimeStartRequest
from packages.contracts.tasks.proposals import (
    AwaitInterfaceProposal,
    ListInterfaceProposals,
    ProposeInterfaceChange,
)
from modules.common.errors import RunDisqualified
from modules.agent_runtime.admission import current_run
from .tool_errors import rejected_response

_PROPOSAL_ERROR_MESSAGES: dict[str, str] = {
    "interface_proposal_requires_multi_dev": "仅多人已分工任务的活跃开发项可以提交接口变更提案。",
    "interface_proposal_proposer_invalid": "当前工作项状态或会话归属不允许提交接口变更提案。",
    "interface_proposal_path_not_allowed": "请求的可写路径超出项目允许范围或命中受保护路径。",
    "interface_proposal_transfer_invalid": "请求转移路径的源工作项或目标工作项无效。",
    "interface_proposal_affected_key_invalid": "affected_keys 包含不属于当前活跃分工的工作项标识。",
    "interface_proposal_conflict": "相同 proposal_key 已对应另一份不同内容的提案，请更换新标识或保持原内容重试。",
    "interface_proposal_not_found": "未找到对应的接口变更提案，请核对 proposal_id。",
    "interface_proposal_too_large": "提案内容体积超出上限，请精简变更说明。",
    "interface_proposal_text_invalid": "提案标题、原因或契约增量内容不能为空。",
    "agent_role_tool_not_allowed": "当前角色不允许调用该接口变更提案工具。",
}


def read_proposal_wait_result_in_uow(
    uow: UnitOfWork,
    request: RuntimeStartRequest,
    proposal_id: str,
) -> dict[str, Any] | None:
    """在调用方事务内读取等待中的提案终态；未裁决时返回 None。"""
    if request.policy.role != "developer":
        raise TaskBoundaryError("agent_role_tool_not_allowed")
    proposal = read_interface_proposal_in_uow(uow, request.runtime_input.task_id, proposal_id)
    if proposal is None:
        raise TaskBoundaryError(
            "interface_proposal_not_found",
            status_code=404,
            details={"proposal_id": proposal_id},
        )
    if proposal.state not in TERMINAL_PROPOSAL_STATES:
        return None
    return proposal.model_dump(mode="json")


class InterfaceProposalGateway:
    """提供给 Agent 工具层提交、等待和查看接口变更提案的网关。"""

    def __init__(self, engine, client) -> None:
        self.engine = engine
        self.client = client

    def submit(self, run_id: str, query: ProposeInterfaceChange) -> dict[str, Any]:
        try:
            with UnitOfWork(self.engine) as uow:
                task, session, run, request, _ = current_run(uow, run_id)
                if request.policy.role != "developer":
                    raise TaskBoundaryError("agent_role_tool_not_allowed")
                work_item = uow.connection.execute(
                    select(work_items)
                    .where(
                        work_items.c.task_id == task["task_id"],
                        work_items.c.work_item_id == request.context.work_item_id,
                    )
                    .with_for_update()
                ).mappings().one_or_none()
                if work_item is None:
                    raise TaskBoundaryError("agent_work_item_not_found", status_code=404)
                actor = actor_for_command(uow, run["source_command_id"])
                return submit_interface_proposal_in_uow(
                    uow, self.client, actor, task, work_item, session, run, query,
                )
        except RunDisqualified:
            raise
        except (TaskBoundaryError, IdentityError) as error:
            return rejected_response(error, message=_PROPOSAL_ERROR_MESSAGES.get(error.code))

    def await_decision(self, run_id: str, query: AwaitInterfaceProposal) -> dict[str, Any]:
        try:
            with UnitOfWork(self.engine) as uow:
                _, _, _, request, _ = current_run(uow, run_id)
                result = read_proposal_wait_result_in_uow(uow, request, query.proposal_id)
        except RunDisqualified:
            raise
        except (TaskBoundaryError, IdentityError) as error:
            return rejected_response(error, message=_PROPOSAL_ERROR_MESSAGES.get(error.code))
        if result is None:
            raise CallDeferred(metadata={"operation_id": query.proposal_id})
        return result

    def list_proposals(self, run_id: str, query: ListInterfaceProposals) -> dict[str, Any]:
        try:
            with UnitOfWork(self.engine) as uow:
                task, _, _, request, _ = current_run(uow, run_id)
                if request.policy.role not in {"developer", "coordinator"}:
                    raise TaskBoundaryError("agent_role_tool_not_allowed")
                proposals = list_interface_proposals_in_uow(
                    uow, task["task_id"], state=query.state, limit=16,
                )
                return {
                    "task_id": task["task_id"],
                    "state": query.state,
                    "proposals": [item.model_dump(mode="json") for item in proposals],
                }
        except RunDisqualified:
            raise
        except (TaskBoundaryError, IdentityError) as error:
            return rejected_response(error, message=_PROPOSAL_ERROR_MESSAGES.get(error.code))
