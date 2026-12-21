"""项目内的 GitHub Actions 查询和操作记录。"""

from typing import Literal

from pydantic import AwareDatetime

from packages.contracts.p0.decision_common import Contract, Identifier, Revision
from packages.contracts.p1.github_actions import (
    API_VERSION, LOOKUP_INTERVAL_SECONDS, MAX_LOOKUPS, REQUEST_TIMEOUT_SECONDS,
    ActionsResult, ActionsRunId, ActionsTarget, CorrelationId,
)

LOOKUP_TIMEOUT = (MAX_LOOKUPS + 1) * REQUEST_TIMEOUT_SECONDS + (MAX_LOOKUPS - 1) * LOOKUP_INTERVAL_SECONDS


class LinkActionsRun(Contract):
    run_id: ActionsRunId


class ActionsRequest(Contract):
    """刷新时使用原操作的目标，请求体为空对象。"""


class ActionsOperation(Contract):
    operation_id: Identifier
    project_id: Identifier
    action: Literal["link", "dispatch"]
    target: ActionsTarget
    correlation_id: CorrelationId | None
    run_id: ActionsRunId | None
    result: ActionsResult | None = None
    created_at: AwareDatetime
    updated_at: AwareDatetime
    revision: Revision = 1
    api_version: str = API_VERSION
    dispatch_limit: int = 1
    dispatch_timeout_seconds: int = LOOKUP_TIMEOUT + 2 * REQUEST_TIMEOUT_SECONDS
    lookup_timeout_seconds: int = LOOKUP_TIMEOUT

    def for_command(self, command_id: Identifier) -> "ActionsCommandResult":
        return ActionsCommandResult(command_id=command_id, **dict(self))


class ActionsCommandResult(ActionsOperation):
    """刷新沿用操作编号，命令编号对应本次请求。"""

    command_id: Identifier


class ActionsOverview(Contract):
    target: ActionsTarget | None
    reason: Literal["ready", "not_configured", "invalid_configuration", "source_mismatch"]
    can_dispatch: bool
    operations: tuple[ActionsOperation, ...]
